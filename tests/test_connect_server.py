import json
import subprocess

from zenos.connect import server as server_module
from zenos.connect.server import create_app, load_server_config
from zenos.store.schema import Store, now


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(tmp_path, name="acme"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev One")
    (repo / "pkg").mkdir()
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _app_and_store(tmp_path, repos=None):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {name: str(path) for name, path in (repos or {}).items()}}
    app = create_app(config, store)
    return app, store


def _manager_client(tmp_path):
    """A company server and a client signed in as one of its managers: KPIs are a company's, set by
    its managers (Mo, 2027-01-01)."""
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {}, "members_required": True, "team_admin_token": "admin"}, store)
    client = app.test_client()
    key = client.post("/api/team/members/add", json={"name": "maya", "manager": True},
                      headers={"Authorization": "Bearer admin"}).get_json()["key"]
    client.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + key
    store.con.execute("DELETE FROM audit_log")  # the member's own entry is not what these tests count
    return client, store


def test_load_server_config_resolves_repos_and_stores_relative_to_the_config_file(tmp_path):
    (tmp_path / "acme_repo").mkdir()
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "x.duckdb").write_text("")
    config_path = tmp_path / "server_config.json"
    config_path.write_text(json.dumps({
        "org": "acme", "private": "var/x.duckdb", "public": "var/x.duckdb",
        "repos": {"acme": "acme_repo"},
    }))
    config = load_server_config(config_path)
    assert config["repos"]["acme"] == str((tmp_path / "acme_repo").resolve())
    assert config["private"] == str((tmp_path / "var" / "x.duckdb").resolve())
    assert config["public"] == str((tmp_path / "var" / "x.duckdb").resolve())


def test_session_start_new_session_returns_context(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    resp = client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                                "workspace": str(tmp_path), "base_commits": {}})
    assert resp.status_code == 200
    assert resp.get_json()["context"]  # at least the "you are alice" intro line
    store.close()


def test_session_start_skips_context_on_resume_of_known_session(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    body = {"session_id": "s1", "dev": "alice", "task": "t1", "workspace": str(tmp_path), "base_commits": {}}
    client.post("/session/start", json=body)
    resp = client.post("/session/start", json={**body, "source": "resume"})
    assert resp.get_json()["context"] is None
    store.close()


def test_session_start_resends_context_after_compact(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    body = {"session_id": "s1", "dev": "alice", "task": "t1", "workspace": str(tmp_path), "base_commits": {}}
    client.post("/session/start", json=body)
    resp = client.post("/session/start", json={**body, "source": "compact"})
    assert resp.get_json()["context"]
    store.close()


def test_session_start_context_includes_files_already_read_from_a_tier_guard_checkpoint(tmp_path):
    from zenos.work.layer import BUILTIN_RULES, add_checkpoint

    app, store = _app_and_store(tmp_path)
    add_checkpoint(store, "alice", "t1", "s0", "tier_guard", "tier guard: continuing", "2 symbols changed",
                   "last test: pytest tests/test_x.py -q -> 3 passed",
                   "Side note (a thought mid-session, not the plan): still need to add docs.", [],
                   files_read=[{"file": "authorization.py", "finding": "write already implies read"}],
                   task_prompts=["Add a freeze flag to collections."], rules=BUILTIN_RULES,
                   guard_refusals=["Keep the existing tests: add new tests next to them."])
    client = app.test_client()
    resp = client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                               "workspace": str(tmp_path), "base_commits": {}})
    text = resp.get_json()["context"]
    assert "Task: Add a freeze flag to collections." in text
    assert "Rules: " + BUILTIN_RULES[0] in text
    assert "Already refused here: Keep the existing tests" in text
    assert "Already read: authorization.py (write already implies read)" in text
    assert "Side note (a thought mid-session, not the plan): still need to add docs." in text
    store.close()


def test_prompt_returns_scope_text_and_dedupes_within_a_session(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py",
                            "doc": "handles invoice currency rounding"}),
        "created_at": now(), "visibility": "normal",
    }])
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": str(tmp_path),
                                        "base_commits": {}})
    first = client.post("/prompt", json={"session_id": "s1", "prompt": "fix invoice currency rounding"})
    second = client.post("/prompt", json={"session_id": "s1", "prompt": "fix invoice currency rounding"})
    assert first.get_json()["items"]
    assert second.get_json()["items"] == []  # same prompt, already sent
    store.close()


def test_prompt_dedup_survives_several_repeated_calls_in_one_session(tmp_path):
    """Mo, 2026-12-10, roadmap item 3: Antigravity's own PreInvocation (the closest equivalent to
    UserPromptSubmit there) fires on every model call, not once per real user turn - several
    calls can land for what a person would call one turn. This is the same dedup mechanism
    test_prompt_returns_scope_text_and_dedupes_within_a_session already proves for two calls;
    here it's three, with the session_states dict surviving across all of them (an in-memory
    dict keyed by session_id, held by the long-running server process, outliving each hook's own
    short-lived subprocess - confirmed by just reusing the same Flask test client across calls,
    the same way three real hook invocations would all reach the same running server)."""
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py",
                            "doc": "handles invoice currency rounding"}),
        "created_at": now(), "visibility": "normal",
    }])
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": str(tmp_path),
                                        "base_commits": {}, "tool": "Antigravity"})
    first = client.post("/prompt", json={"session_id": "s1", "prompt": "fix invoice currency rounding"})
    second = client.post("/prompt", json={"session_id": "s1", "prompt": "fix invoice currency rounding"})
    third = client.post("/prompt", json={"session_id": "s1", "prompt": "fix invoice currency rounding"})
    assert first.get_json()["items"]
    assert second.get_json()["items"] == []
    assert third.get_json()["items"] == []  # still nothing new on the third repeated call
    store.close()


def test_posttool_delivers_a_kpi_attached_to_the_touched_file(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py"}),
        "created_at": now(), "visibility": "normal",
    }])
    kpi_id = "kpi:storage"
    store.insert_nodes([{"id": kpi_id, "part": "private", "type": "KPI", "title": "storage",
                         "body": json.dumps({"text": "..."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": kpi_id, "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()}])
    client = app.test_client()
    resp = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py"})
    assert kpi_id in resp.get_json()["text"]
    store.close()


def test_posttool_dedupes_against_the_same_session_as_prompt(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py"}),
        "created_at": now(), "visibility": "normal",
    }])
    kpi_id = "kpi:storage"
    store.insert_nodes([{"id": kpi_id, "part": "private", "type": "KPI", "title": "storage",
                         "body": json.dumps({"text": "..."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": kpi_id, "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()}])
    client = app.test_client()
    first = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py"})
    second = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py"})
    assert kpi_id in first.get_json()["text"]
    assert second.get_json()["text"] is None
    store.close()


def test_posttool_with_no_file_id_returns_no_text(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/posttool", json={"session_id": "s1"})
    assert resp.get_json()["text"] is None


def _kpi_and_file(store, kpi_id="kpi:storage"):
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py"}),
        "created_at": now(), "visibility": "normal",
    }, {"id": kpi_id, "part": "private", "type": "KPI", "title": "storage",
        "body": json.dumps({"text": "..."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": kpi_id, "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()}])


def test_posttool_re_delivers_a_kpi_on_edit_even_if_already_sent(tmp_path):
    app, store = _app_and_store(tmp_path)
    _kpi_and_file(store)
    client = app.test_client()
    client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Read"})
    resp = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Edit"})
    assert "kpi:storage" in resp.get_json()["text"]
    store.close()


def test_posttool_does_not_re_deliver_on_a_second_read(tmp_path):
    app, store = _app_and_store(tmp_path)
    _kpi_and_file(store)
    client = app.test_client()
    client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Read"})
    resp = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Read"})
    assert resp.get_json()["text"] is None
    store.close()


def test_posttool_edit_does_not_re_deliver_a_skill_or_rule(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py"}),
        "created_at": now(), "visibility": "normal",
    }, {"id": "skill:x", "part": "private", "type": "Skill", "title": "x",
        "body": json.dumps({"text": "..."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": "skill:x", "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()}])
    client = app.test_client()
    client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Read"})
    resp = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Edit"})
    assert resp.get_json()["text"] is None
    store.close()


def test_posttool_edit_reminder_does_not_itself_loop_on_the_next_read(tmp_path):
    """The bypass re-delivers on edit - it does not turn into its own spam loop: once the
    reminder has gone out for this edit, a plain Read of the same file right after does not
    resend it again (the general dedup governs every touch that is not itself an edit)."""
    app, store = _app_and_store(tmp_path)
    _kpi_and_file(store)
    client = app.test_client()
    client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Read"})
    client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Edit"})
    resp = client.post("/posttool", json={"session_id": "s1", "file_id": "acme:pkg/billing.py", "tool_name": "Read"})
    assert resp.get_json()["text"] is None
    store.close()
    store.close()


def test_tier_guard_split_route_writes_a_checkpoint_and_ends_the_session(tmp_path):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n\ndef added():\n    return 1\n")
    resp = client.post("/tier_guard/split", json={"session_id": "s1"})
    assert resp.get_json() == {"ok": True}
    from zenos.work.layer import get_session, latest_checkpoint
    cp = latest_checkpoint(store, task="t1")
    assert cp is not None
    assert "added" in cp["changed"]
    assert get_session(store, "s1")["ended"] is not None
    store.close()


def test_checkpoint_auto_detects_git_changes_and_writes_checkpoint(tmp_path):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n\ndef added():\n    return 1\n")
    resp = client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "before compaction"})
    cp_id = resp.get_json()["checkpoint_id"]
    node = store.get_node(cp_id)
    assert node["type"] == "Checkpoint"
    body = json.loads(node["body"])
    assert any("added" in s for s in body["symbols"])
    store.close()


def _join_session_end_threads(app, timeout=5):
    """Mo, 2026-12-14: /checkpoint/auto's own "session end" work (a transcript read, a full
    .zns export) runs in a background thread now, so the hook's own request returns well inside
    Codex's 3s SessionEnd timeout - a test asserting on that work's own result has to wait for
    it first, there's no other signal that it finished."""
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join(timeout=timeout)


def test_checkpoint_auto_session_end_writes_path_and_ends_session(tmp_path):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "session end"})
    _join_session_end_threads(app)
    path_node = store.get_node("path:s1")
    assert path_node is not None
    from zenos.work.layer import get_session
    session = get_session(store, "s1")
    assert session["ended"] is not None
    store.close()


def test_checkpoint_auto_session_end_records_step_types_from_the_transcript(tmp_path):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})

    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}]}}) + "\n"
    )
    client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "session end",
                                          "transcript_path": str(transcript)})
    _join_session_end_threads(app)
    body = json.loads(store.get_node("path:s1")["body"])
    assert body["step_types"] == ["read"]
    store.close()


def test_checkpoint_auto_session_end_exports_zns_when_configured(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {}, "zns_dir": str(tmp_path / "zns")}
    app = create_app(config, store)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": str(tmp_path)})
    client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "session end"})
    _join_session_end_threads(app)

    assert (tmp_path / "zns" / "manifest.json").exists()
    assert (tmp_path / "zns" / "nodes" / "Checkpoint.jsonl").exists()
    store.close()


def test_checkpoint_auto_session_end_returns_fast_even_with_a_slow_transcript(tmp_path):
    """Mo, 2026-12-14: Codex's own SessionEnd hook timeout is clamped to 3s - the slow part
    (write_session_path's own transcript read, a full export_zns) must never make the hook's
    own request wait anywhere near that. A deliberately large transcript stands in for "slow
    enough to matter" without needing a real multi-hour session's own file."""
    import time

    app, store = _app_and_store(tmp_path, repos={"acme": tmp_path})
    config = {"org": "acme", "repos": {"acme": str(tmp_path)}, "zns_dir": str(tmp_path / "zns")}
    app = create_app(config, store)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": str(tmp_path)})

    transcript = tmp_path / "big.jsonl"
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}]}})
    transcript.write_text((line + "\n") * 20_000)  # big enough to take real, measurable time to parse

    start = time.monotonic()
    resp = client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "session end",
                                                  "transcript_path": str(transcript)})
    elapsed = time.monotonic() - start
    assert resp.status_code == 200
    assert elapsed < 1.0, f"the hook's own request took {elapsed:.2f}s - the slow work was not handed off"
    _join_session_end_threads(app)  # let the background work finish before the store closes
    store.close()


def test_checkpoint_auto_session_end_skips_export_without_zns_dir_configured(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": str(tmp_path)})
    resp = client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "session end"})
    assert resp.status_code == 200
    _join_session_end_threads(app)  # before closing the store below, not because this assertion needs it
    assert not (tmp_path / "zns").exists()
    store.close()


# --------------------------------------------------------------------------- /export (step 3)

def test_export_route_writes_zns_using_configured_zns_dir(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {}, "zns_dir": str(tmp_path / "zns")}
    app = create_app(config, store)
    store.insert_nodes([{"id": "a", "part": "private", "type": "Task", "title": "t",
                         "body": json.dumps({"text": "x"}), "source": "test", "created_at": now(),
                         "visibility": "normal"}])

    resp = app.test_client().post("/export", json={})
    data = resp.get_json()
    assert data["nodes"] == 1
    assert (tmp_path / "zns" / "nodes" / "Task.jsonl").exists()
    store.close()


def test_export_route_accepts_an_override_zns_dir(tmp_path):
    app, store = _app_and_store(tmp_path)  # no zns_dir in config at all
    resp = app.test_client().post("/export", json={"zns_dir": str(tmp_path / "custom")})
    assert resp.status_code == 200
    assert (tmp_path / "custom" / "manifest.json").exists()
    store.close()


def test_export_route_refuses_without_any_zns_dir(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/export", json={})
    assert resp.status_code == 400
    store.close()


# ---------------------------------------------------------- /privacy_dictionary (zenos push, step 4)

def test_privacy_dictionary_route_includes_repo_names_and_code_titles(tmp_path):
    repo = _init_repo(tmp_path, "widgets")
    app, store = _app_and_store(tmp_path, repos={"widgets": repo})
    store.insert_nodes([{"id": "widgets:pkg/mod.py::_internal_helper", "part": "private", "type": "CodeEntity",
                         "title": "_internal_helper", "body": json.dumps({"repo": "widgets"}),
                         "source": "test", "created_at": now(), "visibility": "normal"}])
    resp = app.test_client().get("/privacy_dictionary")
    terms = resp.get_json()["terms"]
    assert "widgets" in terms
    assert "_internal_helper" in terms
    store.close()


def test_privacy_dictionary_route_filters_common_terms_when_a_public_store_is_configured(tmp_path, monkeypatch):
    from zenos.public import privacy as privacy_module

    monkeypatch.setattr(privacy_module, "_PUBLIC_COMMON_POOL_FLOOR", 1)
    monkeypatch.setattr(privacy_module, "_PUBLIC_COMMON_RATIO", 0.01)

    private_path, public_path = tmp_path / "s.duckdb", tmp_path / "pub.duckdb"
    private_store = Store.open(private_path, scope="private")
    private_store.insert_nodes([
        {"id": "widgets:pkg/utils.py::utils", "part": "private", "type": "CodeEntity", "title": "utils",
         "body": json.dumps({"repo": "widgets"}), "source": "test", "created_at": now(), "visibility": "normal"},
    ])
    public_store = Store.open(public_path, scope="public")
    public_store.insert_nodes([{"id": f"public:common:{i}", "part": "public", "type": "CodeEntity",
                               "title": "utils", "body": "{}", "source": "test", "created_at": now(),
                               "visibility": "normal"} for i in range(20)])
    public_store.close()
    public_store = Store.open(public_path, scope="public", read_only=True)

    config = {"org": "acme", "repos": {}, "private": str(private_path), "public": str(public_path)}
    app = create_app(config, private_store, public_store)

    resp = app.test_client().get("/privacy_dictionary")
    terms = resp.get_json()["terms"]
    assert "utils" not in terms
    private_store.close()
    public_store.close()


def test_public_explorer_route_clusters_and_searches(tmp_path):
    private_path, public_path = tmp_path / "s.duckdb", tmp_path / "pub.duckdb"
    private_store = Store.open(private_path, scope="private")
    public_store = Store.open(public_path, scope="public")
    public_store.insert_nodes([{
        "id": "pub:pr1", "part": "public", "type": "PR", "title": "pub:pr1",
        "body": json.dumps({"repo": "acme/widget", "kind": "pr", "text": "fix the date parser"}),
        "card": json.dumps({"intent": "bug", "areas": ["date/time"], "concepts": ["date parsing"]}),
        "created_at": now(), "visibility": "normal",
    }])
    public_store.close()
    public_store = Store.open(public_path, scope="public", read_only=True)
    config = {"org": "acme", "repos": {}, "private": str(private_path), "public": str(public_path)}
    app = create_app(config, private_store, public_store)

    resp = app.test_client().get("/api/public/explorer")
    data = resp.get_json()
    assert data["counts"]["PR"] == 1
    assert data["clusters"][0]["area"] == "date/time"

    opened = app.test_client().get("/api/public/explorer", query_string={"query": "date parsing bug"}).get_json()
    assert opened["opened"]["area"] == "date/time"
    private_store.close()
    public_store.close()


def test_generate_pattern_route_returns_the_free_pattern_and_an_llm_estimate(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{"id": "path:s1", "part": "private", "type": "Path", "title": "s1",
                         "body": json.dumps({"files": ["a.py"], "tests_touched": [], "resolved": True}),
                         "source": "test", "created_at": now(), "visibility": "normal"}])
    resp = app.test_client().get("/generate_pattern", query_string={"path_id": "path:s1"})
    data = resp.get_json()
    assert data["pattern"]["outcome"] == "resolved"
    assert data["llm_estimate"]["cost"] > 0
    store.close()


def test_generate_pattern_route_404s_for_an_unknown_path(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/generate_pattern", query_string={"path_id": "path:nope"})
    assert resp.status_code == 400
    store.close()


def test_compliance_check_skipped_when_diff_touches_no_covered_node(tmp_path):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n\ndef unrelated():\n    return 1\n")
    resp = client.post("/compliance_check", json={"session_id": "s1"})
    assert resp.get_json() == {"checked": False}
    store.close()


def test_compliance_check_skipped_when_nothing_changed(tmp_path):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    resp = client.post("/compliance_check", json={"session_id": "s1"})
    assert resp.get_json() == {"checked": False}
    store.close()


def test_compliance_check_calls_haiku_and_reports_a_miss(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    store.insert_nodes([{
        "id": "acme:pkg/mod.py", "part": "private", "type": "CodeEntity", "title": "pkg/mod.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/mod.py"}),
        "created_at": now(), "visibility": "normal",
    }, {"id": "kpi:storage", "part": "private", "type": "KPI", "title": "storage",
        "body": json.dumps({"text": "Keep storage cost low."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": "kpi:storage", "dst": "acme:pkg/mod.py", "type": "applies_to", "created_at": now()}])
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n\ndef deletes_file():\n    return 1\n")

    monkeypatch.setattr(server_module.attach, "check_compliance",
                        lambda kpi_text, diff, log_path=None, client=None: {
                            "compliant": False, "reason": "missing storage_cost log",
                            "estimate_usd": 0.001, "cost_usd": 0.001, "truncated": False,
                        })
    resp = client.post("/compliance_check", json={"session_id": "s1"})
    data = resp.get_json()
    assert data["checked"] is True
    assert data["compliant"] is False
    assert data["should_block"] is True
    assert data["kpi_ids"] == ["kpi:storage"]
    audit = store.get_audit_log()
    assert audit[0]["action"] == "kpi_compliance_miss"
    assert "missing storage_cost log" in audit[0]["details"]
    store.close()


def test_compliance_check_does_not_block_a_second_miss_in_the_same_session(tmp_path, monkeypatch):
    """At most one Stop block per session (Mo, 2026-12-03): a second miss is still logged to the
    audit trail (the manager sees every one), but should_block stays false past the first so the
    agent is let finish instead of being blocked indefinitely."""
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    store.insert_nodes([{
        "id": "acme:pkg/mod.py", "part": "private", "type": "CodeEntity", "title": "pkg/mod.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/mod.py"}),
        "created_at": now(), "visibility": "normal",
    }, {"id": "kpi:storage", "part": "private", "type": "KPI", "title": "storage",
        "body": json.dumps({"text": "Keep storage cost low."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": "kpi:storage", "dst": "acme:pkg/mod.py", "type": "applies_to", "created_at": now()}])
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n\ndef deletes_file():\n    return 1\n")

    monkeypatch.setattr(server_module.attach, "check_compliance",
                        lambda kpi_text, diff, log_path=None, client=None: {
                            "compliant": False, "reason": "missing storage_cost log",
                            "estimate_usd": 0.001, "cost_usd": 0.001, "truncated": False,
                        })
    first = client.post("/compliance_check", json={"session_id": "s1"}).get_json()
    second = client.post("/compliance_check", json={"session_id": "s1"}).get_json()
    assert first["should_block"] is True
    assert second["should_block"] is False
    assert second["compliant"] is False  # still reported accurately, just not re-blocked
    audit = store.get_audit_log()
    assert len([a for a in audit if a["action"] == "kpi_compliance_miss"]) == 2  # both shown on the dashboard
    store.close()


def test_compliance_check_reports_a_pass_and_logs_it_session_scoped(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    store.insert_nodes([{
        "id": "acme:pkg/mod.py", "part": "private", "type": "CodeEntity", "title": "pkg/mod.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/mod.py"}),
        "created_at": now(), "visibility": "normal",
    }, {"id": "kpi:storage", "part": "private", "type": "KPI", "title": "storage",
        "body": json.dumps({"text": "Keep storage cost low."}), "created_at": now(), "visibility": "normal"}])
    store.insert_edges([{"src": "kpi:storage", "dst": "acme:pkg/mod.py", "type": "applies_to", "created_at": now()}])
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {"acme": head}})
    (repo / "pkg" / "mod.py").write_text("def existing():\n    pass\n\ndef logs_cost():\n    return 1\n")

    monkeypatch.setattr(server_module.attach, "check_compliance",
                        lambda kpi_text, diff, log_path=None, client=None: {
                            "compliant": True, "reason": "logs byte count",
                            "estimate_usd": 0.001, "cost_usd": 0.001, "truncated": False,
                        })
    resp = client.post("/compliance_check", json={"session_id": "s1"})
    assert resp.get_json()["compliant"] is True
    entries = store.get_audit_log()
    assert len(entries) == 1
    assert entries[0]["action"] == "kpi_compliance_pass"
    assert entries[0]["target"] == "s1|kpi:storage"
    store.close()


def test_checkpoint_manual_records_agent_note(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {}})
    resp = client.post("/checkpoint/manual", json={"session_id": "s1", "where": "my own note"})
    node = store.get_node(resp.get_json()["checkpoint_id"])
    assert json.loads(node["body"])["where_text"] == "my own note"
    store.close()


def test_session_current_finds_the_devs_open_session(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": str(tmp_path),
                                        "base_commits": {}})
    resp = client.get("/session/current?dev=alice")
    assert resp.get_json()["session_id"] == "s1"
    store.close()


def test_team_status_excludes_requesting_dev(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {}})
    client.post("/session/start", json={"session_id": "s2", "dev": "bob", "task": "t2",
                                        "workspace": str(tmp_path), "base_commits": {}})
    client.post("/checkpoint/manual", json={"session_id": "s1", "where": "alice work"})
    client.post("/checkpoint/manual", json={"session_id": "s2", "where": "bob work"})
    resp = client.get("/team_status?exclude_dev=alice")
    text = resp.get_json()["text"]
    assert "bob" in text
    assert "alice" not in text
    store.close()


def test_team_status_text_shows_a_non_claude_code_tool(tmp_path):
    """Mo, 2026-12-10, roadmap item 3: Claude Code + Codex on the same repos, each sees the
    other in team_status - Codex's own tool label should appear so a Claude Code teammate can
    tell what they're looking at; Claude Code's own default stays unlabelled (the common case,
    not worth cluttering every line with "[Claude Code]")."""
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "t1",
                                        "workspace": str(tmp_path), "base_commits": {}})
    client.post("/session/start", json={"session_id": "codex:s2", "dev": "bob", "task": "t2",
                                        "workspace": str(tmp_path), "base_commits": {}, "tool": "Codex"})
    client.post("/checkpoint/manual", json={"session_id": "s1", "where": "alice work"})
    client.post("/checkpoint/manual", json={"session_id": "codex:s2", "where": "bob work"})
    resp = client.get("/team_status?exclude_dev=alice")
    text = resp.get_json()["text"]
    assert "[Codex]" in text
    store.close()


def test_graph_lookup_finds_a_matching_file(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "pkg/billing.py",
        "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py",
                            "doc": "handles invoice currency rounding"}),
        "created_at": now(), "visibility": "normal",
    }])
    resp = app.test_client().get("/graph_lookup?query=invoice+currency+rounding")
    assert "billing.py" in resp.get_json()["text"]
    store.close()


def test_graph_lookup_reports_nothing_found(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/graph_lookup?query=zzyzxnomatch")
    assert "Nothing found" in resp.get_json()["text"]
    store.close()


def test_task_upserts_a_task_node(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    resp = client.post("/task", json={"id": "t1", "title": "Fix billing", "owner": "alice"})
    node = store.get_node(resp.get_json()["id"])
    assert json.loads(node["body"])["title"] == "Fix billing"
    store.close()


def test_healthz(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/healthz")
    data = resp.get_json()
    assert data["ok"] is True
    assert data["ready"] in (True, False)  # false until something has warmed the embed model
    store.close()


def test_add_kpi_creates_node_and_logs_audit(tmp_path):
    client, store = _manager_client(tmp_path)
    resp = client.post("/api/kpi", json={"kind": "KPI", "id": "kpi:sales", "text": "Increase sales",
                                         "actor": "mo", "areas": ["sales"]})
    node_id = resp.get_json()["id"]
    node = store.get_node(node_id)
    assert node["type"] == "KPI"
    entries = store.get_audit_log()
    assert entries[0]["action"] == "kpi_added"
    assert entries[0]["actor"] == "mo"
    assert entries[0]["target"] == node_id
    assert entries[0]["details"] == "Increase sales"
    store.close()


def test_add_kpi_defaults_kind_and_actor(tmp_path):
    client, store = _manager_client(tmp_path)
    resp = client.post("/api/kpi", json={"id": "kpi:x", "text": "some KPI"})
    node = store.get_node(resp.get_json()["id"])
    assert node["type"] == "KPI"
    assert store.get_audit_log()[0]["actor"] == "manager"
    store.close()


def test_add_kpi_rejects_unknown_kind(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    resp = client.post("/api/kpi", json={"kind": "Nonsense", "id": "x", "text": "y"})
    assert resp.status_code == 400
    assert "unknown kind" in resp.get_json()["error"]
    assert store.get_audit_log() == []
    store.close()


def test_add_objective_creates_node_with_parent_edge_and_logs_audit(tmp_path):
    client, store = _manager_client(tmp_path)
    kpi_id = client.post("/api/kpi", json={"kind": "KPI", "id": "sales", "text": "Increase sales"}).get_json()["id"]
    resp = client.post("/api/kpi", json={"kind": "Objective", "id": "faster-checkout", "kpi_id": kpi_id,
                                         "text": "Make checkout faster", "author": "dev1"})
    node_id = resp.get_json()["id"]
    node = store.get_node(node_id)
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type='parent'").fetchall()
    assert node["type"] == "Objective"
    assert edges == [(node_id, kpi_id)]
    assert store.get_audit_log()[0]["action"] == "objective_added"
    store.close()


def test_add_objective_requires_a_kpi_id(tmp_path):
    client, store = _manager_client(tmp_path)
    resp = client.post("/api/kpi", json={"kind": "Objective", "id": "x", "text": "y"})
    assert resp.status_code == 400
    store.close()


def test_a_persons_own_server_has_no_kpis_and_a_company_member_sets_none(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/api/kpi", json={"kind": "KPI", "id": "sales", "text": "Increase sales"})
    assert resp.status_code == 400 and "company" in resp.get_json()["error"]
    store.close()
    (tmp_path / "c").mkdir()
    client, store = _manager_client(tmp_path / "c")
    key = client.post("/api/team/members/add", json={"name": "sam"},
                      headers={"Authorization": "Bearer admin"}).get_json()["key"]
    resp = client.post("/api/kpi", json={"kind": "KPI", "id": "sales", "text": "Increase sales"},
                       headers={"Authorization": "Bearer " + key})
    assert resp.status_code == 403
    store.close()


def test_kpi_candidates_route_is_free_and_returns_an_estimate(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([{
        "id": "acme:f.py::save_file", "part": "private", "type": "CodeEntity", "title": "save_file",
        "body": json.dumps({"kind": "function", "repo": "acme", "file": "f.py",
                            "facts": {"effects": ["storage.create"]}}),
        "created_at": now(), "visibility": "normal",
    }])
    resp = app.test_client().post("/api/kpi/candidates", json={"text": "Keep storage cost low."})
    data = resp.get_json()
    assert any(c["id"] == "acme:f.py::save_file" for c in data["candidates"])
    assert data["estimate_usd"] < 0.01
    store.close()


def test_kpi_overview_route_lists_kpis_with_their_covered_nodes(tmp_path):
    client, store = _manager_client(tmp_path)
    kpi_id = client.post("/api/kpi", json={"kind": "KPI", "id": "sales", "text": "Increase sales"}).get_json()["id"]
    resp = client.get("/api/kpi/overview")
    items = resp.get_json()["items"]
    assert items == [{"id": kpi_id, "type": "KPI", "title": "sales", "text": "Increase sales",
                      "parent": None, "covered": [], "agents": []}]
    store.close()


def test_kpi_orphaned_route_lists_edges_whose_target_node_is_gone(tmp_path):
    client, store = _manager_client(tmp_path)
    kpi_id = client.post("/api/kpi", json={"kind": "KPI", "id": "sales", "text": "Increase sales"}).get_json()["id"]
    store.insert_nodes([{
        "id": "acme:f.py::save_file", "part": "private", "type": "CodeEntity", "title": "save_file",
        "body": json.dumps({"kind": "function", "repo": "acme", "file": "f.py"}),
        "created_at": now(), "visibility": "normal",
    }])
    store.insert_edges([{"src": kpi_id, "dst": "acme:f.py::save_file", "type": "applies_to", "created_at": now()}])
    store.delete_repo("acme")
    resp = client.get("/api/kpi/orphaned")
    items = resp.get_json()["items"]
    assert items == [{"src": kpi_id, "src_title": "sales", "dst": "acme:f.py::save_file", "type": "applies_to"}]
    store.close()


def test_kpi_confirm_route_writes_edges_and_audit(tmp_path):
    client, store = _manager_client(tmp_path)
    kpi_id = client.post("/api/kpi", json={"kind": "KPI", "id": "sales", "text": "Increase sales"}).get_json()["id"]
    store.insert_nodes([{
        "id": "acme:f.py::save_file", "part": "private", "type": "CodeEntity", "title": "save_file",
        "body": json.dumps({"kind": "function", "repo": "acme", "file": "f.py"}),
        "created_at": now(), "visibility": "normal",
    }])
    resp = client.post("/api/kpi/confirm", json={"kpi_id": kpi_id, "actor": "mo",
                                                 "picks": [{"id": "acme:f.py::save_file", "reason": "writes storage"}]})
    data = resp.get_json()
    edges = store.con.execute("SELECT src, dst, type FROM edges WHERE type='applies_to'").fetchall()
    assert data["edges_used"] == 1
    assert edges == [(kpi_id, "acme:f.py::save_file", "applies_to")]
    assert store.get_audit_log()[0]["action"] == "kpi_attached"
    store.close()


def test_import_slice_without_public_store_returns_400(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    resp = client.post("/api/slice/import", json={})
    assert resp.status_code == 400
    assert "no public store configured" in resp.get_json()["error"]
    store.close()


def test_import_slice_with_public_store_runs_and_logs_audit(tmp_path):
    private_store = Store.open(tmp_path / "priv.duckdb", scope="private")
    public_store = Store.open(tmp_path / "pub.duckdb", scope="public")
    config = {"org": "acme", "repos": {}}
    app = create_app(config, private_store, public_store)
    client = app.test_client()
    resp = client.post("/api/slice/import", json={"actor": "mo", "own_repos": ["acme/repo"]})
    assert resp.get_json() == {"by_type": {}, "total": 0}
    entries = private_store.get_audit_log()
    assert entries[0]["action"] == "slice_imported"
    assert entries[0]["actor"] == "mo"
    assert json.loads(entries[0]["details"]) == {"by_type": {}, "total": 0}
    private_store.close()
    public_store.close()


def test_import_slice_accepts_empty_body(tmp_path):
    private_store = Store.open(tmp_path / "priv.duckdb", scope="private")
    public_store = Store.open(tmp_path / "pub.duckdb", scope="public")
    app = create_app({"org": "acme", "repos": {}}, private_store, public_store)
    resp = app.test_client().post("/api/slice/import")
    assert resp.status_code == 200
    assert private_store.get_audit_log()[0]["actor"] == "manager"
    private_store.close()
    public_store.close()


def test_audit_log_route_returns_entries_newest_first_with_iso_timestamps(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/api/kpi", json={"kind": "Rule", "id": "rule:1", "text": "No deletes"})
    client.post("/api/kpi", json={"kind": "Skill", "id": "skill:1", "text": "Write tests"})
    resp = client.get("/api/audit")
    entries = resp.get_json()["entries"]
    assert [e["action"] for e in entries] == ["skill_added", "rule_added"]
    assert isinstance(entries[0]["created_at"], str)
    assert "T" in entries[0]["created_at"]
    store.close()


def test_audit_log_route_respects_limit(tmp_path):
    client, store = _manager_client(tmp_path)
    for i in range(3):
        client.post("/api/kpi", json={"kind": "KPI", "id": f"kpi:{i}", "text": "x"})
    resp = client.get("/api/audit?limit=2")
    assert len(resp.get_json()["entries"]) == 2
    store.close()


def test_graph_overview_route_returns_files_and_public_counts_none_without_public_store(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/graph/overview")
    data = resp.get_json()
    assert data["files"] == []
    assert data["public_counts"] is None
    store.close()


def test_graph_children_route(tmp_path):
    app, store = _app_and_store(tmp_path)
    store.insert_nodes([
        {"id": "f1", "part": "private", "type": "CodeEntity", "title": "a.py",
         "body": json.dumps({"kind": "module"}), "created_at": now(), "visibility": "normal"},
        {"id": "f1::foo", "part": "private", "type": "CodeEntity", "title": "foo",
         "body": json.dumps({"kind": "function"}), "created_at": now(), "visibility": "normal"},
    ])
    store.insert_edges([{"src": "f1", "dst": "f1::foo", "type": "contains", "created_at": now()}])
    resp = app.test_client().get("/api/graph/children?id=f1")
    assert [c["title"] for c in resp.get_json()["children"]] == ["foo"]
    store.close()


def test_agents_route_lists_open_sessions(tmp_path):
    repo = _init_repo(tmp_path)
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": "ws"})
    resp = client.get("/api/agents")
    assert resp.get_json()["agents"][0]["dev"] == "alice"
    store.close()


def test_team_status_json_route(tmp_path):
    repo = _init_repo(tmp_path)
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": "ws"})
    client.post("/checkpoint/manual", json={"session_id": "s1", "where": "working"})
    resp = client.get("/api/team_status")
    assert resp.get_json()["team"][0]["dev"] == "alice"
    store.close()


def test_savings_route_without_baseline(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/savings")
    data = resp.get_json()
    assert data["sessions"] == []
    assert data["totals"] == {"after_usd": 0.0}
    store.close()


def test_savings_route_reports_configured_baseline_and_range(tmp_path):
    """before_usd is the baseline itself (one whole-run total), not multiplied by how many
    sessions exist - the bug this replaced (Mo, 2026-12-04) only passed this exact test before
    because it used zero sessions, so "baseline * session_count" looked like 0.0 either way."""
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {}, "savings_baseline_usd": 0.6858,
              "savings_baseline_range_usd": [0.5669, 0.9899]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/savings")
    totals = resp.get_json()["totals"]
    assert totals["before_usd"] == 0.6858
    assert totals["baseline_range_usd"] == [0.5669, 0.9899]
    store.close()


def test_experiments_route_lists_sibling_duckdb_files(tmp_path):
    (tmp_path / "copy.duckdb").write_text("")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {}, "private": str(tmp_path / "s.duckdb")}
    app = create_app(config, store)
    resp = app.test_client().get("/api/experiments")
    assert sorted(resp.get_json()["experiments"]) == ["copy.duckdb", "s.duckdb"]
    store.close()


def test_experiments_route_empty_without_configured_private_path(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/experiments")
    assert resp.get_json()["experiments"] == []
    store.close()


def test_dashboard_index_serves_html(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/")
    assert resp.status_code == 200
    assert b"<title>Zenos" in resp.data
    store.close()


def test_dashboard_static_serves_js(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/static/app.js")
    assert resp.status_code == 200
    store.close()


def test_checkpoint_auto_and_manual_log_audit_entries(tmp_path):
    repo = _init_repo(tmp_path)
    app, store = _app_and_store(tmp_path, repos={"acme": repo})
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": "ws"})
    client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "idle"})
    client.post("/checkpoint/manual", json={"session_id": "s1", "where": "working on billing"})
    actions = [e["action"] for e in store.get_audit_log()]
    assert actions.count("checkpoint_saved") == 2
    store.close()


# ---------------------------------------------------------------- chosen-run dashboard routes

def test_runs_list_route_falls_back_to_a_single_current_run_from_private(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/runs")
    assert resp.get_json()["runs"] == [{"id": "current", "label": "current", "kind": "graph"}]
    store.close()


def test_runs_list_route_reports_configured_dashboard_runs(tmp_path):
    other_path = tmp_path / "other.duckdb"
    Store.open(other_path, scope="private").close()
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "r1", "label": "Run one", "kind": "graph", "path": str(other_path)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs")
    assert resp.get_json()["runs"] == [{"id": "r1", "label": "Run one", "kind": "graph"}]
    store.close()


def test_run_agents_route_uses_the_live_private_store_for_current(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    client.post("/checkpoint/manual", json={"session_id": "s1", "where": "done"})
    resp = client.get("/api/runs/current/agents")
    sessions = resp.get_json()["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["dev"] == "alice"
    assert len(sessions[0]["checkpoints"]) == 1
    store.close()


def test_run_agents_route_unknown_run_is_404(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/runs/nope/agents")
    assert resp.status_code == 404
    store.close()


def test_run_agents_route_for_a_transcripts_run_has_no_checkpoints(tmp_path):
    home = tmp_path / "home"
    proj = home / ".claude" / "projects" / "-ws"
    proj.mkdir(parents=True)
    (proj / "s1.jsonl").write_text(json.dumps({
        "type": "assistant", "message": {"id": "m1", "model": "claude-haiku-5-5",
                                         "usage": {"input_tokens": 10, "output_tokens": 10}},
    }) + "\n")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "before", "label": "Before", "kind": "transcripts", "path": str(home)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs/before/agents")
    sessions = resp.get_json()["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["checkpoints"] == []
    store.close()


def test_run_graph_route_returns_nodes_for_the_current_run(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    client.post("/checkpoint/manual", json={"session_id": "s1", "where": "done"})
    resp = client.get("/api/runs/current/graph")
    data = resp.get_json()
    assert any(n["type"] == "Checkpoint" for n in data["nodes"])
    store.close()


def test_run_graph_route_for_a_transcripts_run_has_no_graph(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "before", "label": "Before", "kind": "transcripts", "path": str(tmp_path)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs/before/graph")
    assert resp.get_json()["nodes"] == []
    assert "note" in resp.get_json()
    store.close()


def test_run_graph_focus_route_defaults_to_overview(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    resp = client.get("/api/runs/current/graph/focus")
    data = resp.get_json()
    assert data["focus"]["id"] == "run:overview"
    assert any(g["id"] == "group:sessions" and g["count"] == 1 for g in data["groups"])
    store.close()


def test_run_graph_focus_route_on_a_specific_node(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    resp = client.get("/api/runs/current/graph/focus?node=agent:alice")
    assert resp.get_json()["focus"] == {"id": "agent:alice", "type": "Agent", "label": "alice"}
    store.close()


def test_run_graph_focus_route_unknown_node_is_404(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/runs/current/graph/focus?node=session:nope")
    assert resp.status_code == 404
    store.close()


def test_run_graph_focus_route_rejects_a_non_graph_run(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "before", "label": "Before", "kind": "transcripts", "path": str(tmp_path)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs/before/graph/focus")
    assert resp.status_code == 404
    store.close()


def test_run_session_detail_route(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    resp = client.get("/api/runs/current/session/s1")
    assert resp.get_json()["dev"] == "alice"
    store.close()


def test_run_session_detail_route_unknown_session_is_404(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/runs/current/session/nope")
    assert resp.status_code == 404
    store.close()


def test_run_imported_slice_route_excludes_configured_own_repos(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    store.insert_nodes([{"id": "pub:x.py", "part": "public", "type": "CodeEntity", "title": "x.py",
                         "body": json.dumps({"repo": "acme"}), "created_at": now(), "visibility": "normal"}])
    config = {"org": "acme", "repos": {"acme": "/some/path"}}
    app = create_app(config, store)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    from zenos.work import layer
    layer.record_injection(store, "s1", ["pub:x.py"], 10, detail={"pub:x.py": {"why": "m", "score": 0.5}})
    resp = client.get("/api/runs/current/imported_slice")
    assert resp.get_json()["items"] == []  # "acme" is a configured own_repo
    store.close()


def test_chat_estimate_route_is_free_and_returns_a_cost(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    resp = client.post("/api/chat/estimate", json={"run_id": "current", "question": "progress?"})
    data = resp.get_json()
    assert data["cost_usd"] > 0
    store.close()


def test_chat_estimate_route_rejects_a_non_graph_run(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "before", "label": "Before", "kind": "transcripts", "path": str(tmp_path)}]}
    app = create_app(config, store)
    resp = app.test_client().post("/api/chat/estimate", json={"run_id": "before", "question": "x"})
    assert resp.status_code == 400
    store.close()


def test_chat_ask_route_is_capped_and_logged(tmp_path, monkeypatch):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})

    from unittest.mock import MagicMock

    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 100
    fake_response.usage.output_tokens = 20
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text=json.dumps(
        {"answer": "alice is on T1.", "citations": ["session:s1"]}))]
    fake_client.messages.create.return_value = fake_response

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda: fake_client)

    resp = client.post("/api/chat/ask", json={"run_id": "current", "question": "What is alice doing?"})
    data = resp.get_json()
    assert data["answer"] == "alice is on T1."
    assert data["citations"] == ["session:s1"]
    store.close()


# ---------------------------------------------------------------- v3 views (Manager/Coders/R&D)

def test_run_manager_route_returns_kpi_tree_agents_and_coverage(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    resp = client.get("/api/runs/current/manager")
    data = resp.get_json()
    assert data["agents"][0]["dev"] == "alice"
    assert data["kpi_tree"] == []
    assert data["coverage_map"] == []
    store.close()


def test_run_savings_route_computes_before_after_for_the_chosen_run(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    other_path = tmp_path / "other.duckdb"
    Store.open(other_path, scope="private").close()
    config = {"org": "acme", "repos": {}, "savings_baseline_usd": 0.5,
              "dashboard_runs": [{"id": "r1", "label": "R1", "kind": "graph", "path": str(other_path)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs/r1/savings")
    data = resp.get_json()
    assert data["sessions"] == []
    assert data["totals"]["after_usd"] == 0.0
    store.close()


def test_run_savings_route_rejects_a_non_graph_run(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "before", "label": "Before", "kind": "transcripts", "path": str(tmp_path)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs/before/savings")
    assert resp.get_json() == {"sessions": [], "totals": {"after_usd": 0.0}}
    store.close()


def test_run_manager_route_for_a_transcripts_run_is_empty(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    config = {"org": "acme", "repos": {},
              "dashboard_runs": [{"id": "before", "label": "Before", "kind": "transcripts", "path": str(tmp_path)}]}
    app = create_app(config, store)
    resp = app.test_client().get("/api/runs/before/manager")
    assert resp.get_json() == {"kpi_tree": [], "agents": [], "coverage_map": [], "orphaned": []}
    store.close()


def test_run_coders_route_returns_lanes(tmp_path):
    app, store = _app_and_store(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "task": "T1", "workspace": "ws"})
    resp = client.get("/api/runs/current/coders")
    data = resp.get_json()
    assert data["lanes"][0]["dev"] == "alice"
    store.close()


def test_run_rd_patterns_route_empty_without_a_public_store(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/runs/current/rd/patterns")
    assert resp.get_json() == {"patterns": []}
    store.close()




def test_run_rd_accept_route_requires_a_public_store(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/api/runs/current/rd/accept",
                                  json={"pattern": {"id": "x", "score": 0.5, "reason": "r", "paths": [], "tests": []}})
    assert resp.status_code == 400
    store.close()


def test_kpi_draft_route_keeps_text_verbatim_and_slugifies_an_id(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/api/kpi/draft",
                                  json={"text": "Keep attachment storage cost low and logged."})
    data = resp.get_json()
    assert data["text"] == "Keep attachment storage cost low and logged."
    assert data["id"] == "keep_attachment_storage_cost_low_and"
    assert data["kind"] == "KPI"
    store.close()


def test_run_rd_reject_route_logs_audit(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/api/runs/current/rd/reject", json={"pattern_id": "x", "actor": "mo"})
    assert resp.get_json() == {"ok": True}
    actions = [e["action"] for e in store.get_audit_log()]
    assert "pattern_rejected" in actions
    store.close()


# ---------------------------------------------------------------- R&D experiments (v4, 2026-12-04)

def _public_pattern(id_, type_, title, repo, card, text_for_embedding):
    from zenos.recommend.scope import _embed_model

    vec = _embed_model().encode([text_for_embedding], normalize_embeddings=True)[0].tolist()
    return {"id": id_, "part": "public", "type": type_, "title": title,
            "body": json.dumps({"repo": repo}), "card": json.dumps(card), "embedding": vec,
            "created_at": now(), "visibility": "normal"}


def _app_with_public(tmp_path):
    private_path = tmp_path / "s.duckdb"
    public_path = tmp_path / "pub.duckdb"
    private_store = Store.open(private_path, scope="private")
    public_store = Store.open(public_path, scope="public")
    public_store.insert_nodes([
        _public_pattern("acme__x.1", "PR", "Fix bucket deletion bug", "other/x",
                        {"areas": ["storage"], "concepts": ["bucket deletion"], "symbols": []},
                        "fix attachment storage cleanup bug deleting orphaned bucket files"),
    ])
    public_store.close()
    public_store = Store.open(public_path, scope="public", read_only=True)
    config = {"org": "acme", "repos": {}, "private": str(private_path), "public": str(public_path)}
    app = create_app(config, private_store, public_store)
    return app, private_store, public_store


def _seed_company_task(private_store):
    private_store.con.execute(
        "INSERT INTO nodes (id, part, type, title, body, created_at, visibility) VALUES (?,?,?,?,?,?,?)",
        ["task:t1", "private", "Task", "Fix attachment error",
         json.dumps({"description": "fix attachment storage cleanup bug deleting orphaned bucket files"}),
         now(), "normal"],
    )


def test_run_rd_experiments_route_empty_without_a_graph_run(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().get("/api/runs/current/rd/experiments")
    assert resp.get_json() == {"experiments": []}
    store.close()


def test_run_rd_experiments_route_lists_persisted_experiments_free(tmp_path):
    from zenos.manage import rd_patterns as rd

    app, private_store, public_store = _app_with_public(tmp_path)
    card = {"name": "Retry bucket deletes", "idea": "i", "how_to_test": "h", "risk": "r",
            "evidence": [{"id": "acme__x.1", "score": 0.5, "reason": "shared terms: bucket"}]}
    rd.save_experiment(private_store, card)
    resp = app.test_client().get("/api/runs/current/rd/experiments")
    data = resp.get_json()["experiments"]
    assert len(data) == 1
    assert data[0]["name"] == "Retry bucket deletes"
    assert data[0]["evidence_preview"][0]["title"] == "Fix bucket deletion bug"
    private_store.close()
    public_store.close()


def test_run_rd_experiment_evidence_route_returns_full_list(tmp_path):
    from zenos.manage import rd_patterns as rd

    app, private_store, public_store = _app_with_public(tmp_path)
    card = {"name": "X", "idea": "i", "how_to_test": "h", "risk": "r",
            "evidence": [{"id": "acme__x.1", "score": 0.5, "reason": "shared terms: bucket"}]}
    exp_id = rd.save_experiment(private_store, card)
    resp = app.test_client().get(f"/api/runs/current/rd/experiments/{exp_id}/evidence")
    data = resp.get_json()["evidence"]
    assert len(data) == 1 and data[0]["title"] == "Fix bucket deletion bug"
    private_store.close()
    public_store.close()


def test_run_rd_experiments_refresh_estimate_route_is_free(tmp_path):
    app, private_store, public_store = _app_with_public(tmp_path)
    _seed_company_task(private_store)
    resp = app.test_client().post("/api/runs/current/rd/experiments/refresh/estimate")
    data = resp.get_json()
    assert "themes" in data and "total_cost_usd" in data
    private_store.close()
    public_store.close()


def test_run_rd_experiments_refresh_route_requires_a_public_store(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/api/runs/current/rd/experiments/refresh")
    assert resp.status_code == 400
    store.close()


def test_run_rd_experiments_refresh_route_calls_haiku_and_creates_experiments(tmp_path, monkeypatch):
    app, private_store, public_store = _app_with_public(tmp_path)
    _seed_company_task(private_store)

    def fake_generate(themes, log_path=None, client=None, cap_usd=0.05):
        return {"cards": {t["theme_id"]: {"name": "Retry cleanup", "idea": "i", "how_to_test": "h",
                                          "risk": "r", "evidence": []}
                          for t in themes},
                "calls_made": len(themes), "cost_usd": 0.001 * len(themes), "skipped": []}

    monkeypatch.setattr(server_module.rd_patterns, "generate_experiment_cards", fake_generate)

    resp = app.test_client().post("/api/runs/current/rd/experiments/refresh", json={"actor": "mo"})
    data = resp.get_json()
    assert len(data["created"]) >= 1

    listed = app.test_client().get("/api/runs/current/rd/experiments").get_json()["experiments"]
    assert len(listed) == len(data["created"])
    assert listed[0]["name"] == "Retry cleanup"
    private_store.close()
    public_store.close()


def test_run_rd_experiment_prepare_accept_reject_routes(tmp_path):
    from pathlib import Path as _Path

    from zenos.manage import rd_patterns as rd

    app, private_store, public_store = _app_with_public(tmp_path)
    exp_id = rd.save_experiment(private_store, {"name": "X", "idea": "i", "how_to_test": "h",
                                                "risk": "r", "evidence": []})

    client = app.test_client()
    resp = client.post(f"/api/runs/current/rd/experiments/{exp_id}/prepare")
    data = resp.get_json()
    assert _Path(data["graph_copy_path"]).exists()
    assert data["objective_id"].startswith("objective:")

    resp = client.post(f"/api/runs/current/rd/experiments/{exp_id}/accept", json={"actor": "mo"})
    assert resp.get_json() == {"ok": True}

    resp = client.post("/api/runs/current/rd/experiments/experiment:nope/reject")
    assert resp.status_code == 404
    private_store.close()
    public_store.close()


# ---------------------------------------------------------------- /repos (Mo, 2026-12-06: fix 1)

def test_add_repo_route_registers_and_indexes_the_repo(tmp_path):
    app, store = _app_and_store(tmp_path)
    repo = _init_repo(tmp_path, "widgets")
    (tmp_path / "widgets" / "README.md").write_text("# Widgets\n\nDoes widget things.\n")

    resp = app.test_client().post("/repos", json={"name": "widgets", "path": str(repo)})
    data = resp.get_json()
    assert data["code"]["module"] == 1
    assert data["docs"]["Document"] >= 1

    rows = store.con.execute("SELECT count(*) FROM nodes WHERE type = 'CodeEntity'").fetchone()
    assert rows[0] > 0
    store.close()


def test_add_repo_route_reregistering_the_same_repo_does_not_duplicate_nodes(tmp_path):
    app, store = _app_and_store(tmp_path)
    repo = _init_repo(tmp_path, "widgets")

    client = app.test_client()
    client.post("/repos", json={"name": "widgets", "path": str(repo)})
    before = store.con.execute("SELECT count(*) FROM nodes WHERE type = 'CodeEntity'").fetchone()[0]

    client.post("/repos", json={"name": "widgets", "path": str(repo)})
    after = store.con.execute("SELECT count(*) FROM nodes WHERE type = 'CodeEntity'").fetchone()[0]

    assert after == before
    store.close()


def test_add_repo_route_does_not_block_a_session_in_another_repo(tmp_path, monkeypatch):
    """The literal scenario Mo asked for: a session active in repo A must keep running while
    repo B is added. import_repo is faked here to spend its time BEFORE taking the lock (as the
    real one does - see import_repo's own docstring), so a correct /repos route never holds up
    a concurrent /team_status call against the shared store for the whole fake import."""
    import threading
    import time

    from zenos.connect import server as server_module

    app, store = _app_and_store(tmp_path, repos={"a": tmp_path / "a"})
    started = threading.Event()

    def slow_import_repo(path, store_, name, lock=None):
        started.set()
        time.sleep(0.3)  # the slow part - unlocked, exactly like the real parse/walk
        with lock:
            time.sleep(0.01)  # the brief real write
        return {"module": 0, "class": 0, "function": 0, "method": 0, "skipped_syntax_error": 0, "edges": 0}

    monkeypatch.setattr(server_module, "import_code", slow_import_repo)
    monkeypatch.setattr(server_module, "import_docs", lambda *a, **k: {"Document": 0})

    client = app.test_client()
    results = {}

    def add_repo_b():
        results["resp"] = client.post("/repos", json={"name": "b", "path": "/x/b"})

    thread = threading.Thread(target=add_repo_b)
    thread.start()
    started.wait(timeout=5)

    start = time.time()
    status = client.get("/team_status")
    elapsed = time.time() - start
    thread.join(timeout=5)

    assert status.status_code == 200
    assert elapsed < 0.2  # not blocked for the 0.3s the fake import spends unlocked
    assert results["resp"].status_code == 200
    store.close()


# ------------------------------------------------------------- /repos/<name>/cards (fix 3: gated)

def test_repo_cards_route_requires_an_api_key(tmp_path):
    app, store = _app_and_store(tmp_path, repos={"widgets": tmp_path / "widgets"})
    resp = app.test_client().post("/repos/widgets/cards", json={})
    assert resp.status_code == 400
    store.close()


def test_repo_cards_route_refuses_an_unknown_repo(tmp_path):
    app, store = _app_and_store(tmp_path)
    resp = app.test_client().post("/repos/nope/cards", json={"api_key": "sk-test"})
    assert resp.status_code == 404
    store.close()


def test_repo_cards_route_never_falls_back_to_a_server_side_key(tmp_path, monkeypatch):
    """The whole point of fix 3: this route must construct its own Anthropic client from the
    request's own api_key, never from the server process's own environment."""
    import zenos.build.run_cards as run_cards_module

    app, store = _app_and_store(tmp_path, repos={"widgets": tmp_path / "widgets"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-server-side-should-never-be-used")
    seen_keys = []

    class _FakeAnthropic:
        def __init__(self, api_key=None):
            seen_keys.append(api_key)

    monkeypatch.setattr("anthropic.Anthropic", _FakeAnthropic)
    monkeypatch.setattr(run_cards_module, "code_items", lambda store_, repos: [])
    monkeypatch.setattr(run_cards_module, "document_items", lambda store_, repo=None: [])

    resp = app.test_client().post("/repos/widgets/cards", json={"api_key": "sk-the-users-own-key"})
    assert resp.status_code == 200
    assert seen_keys == ["sk-the-users-own-key"]
    store.close()


def test_repo_cards_route_never_writes_the_api_key_to_disk(tmp_path, monkeypatch):
    """Mo, 2026-12-06 (a): the user's own key must never reach a log, the audit trail, or any
    node/edge the graph later serializes (.zns, once it exists) - checked here against the real
    Haiku call log file (submit_batch's own real logging, the one part of this route that writes
    before any network call) and the store's audit_log and nodes tables."""
    import zenos.build.run_cards as run_cards_module

    private_path = tmp_path / "s.duckdb"
    store = Store.open(private_path, scope="private")
    config = {"org": "acme", "private": str(private_path), "repos": {"widgets": str(tmp_path / "widgets")}}
    app = create_app(config, store)
    the_key = "sk-the-users-own-secret-key"

    class _FakeClient:
        class messages:
            class batches:
                @staticmethod
                def create(requests):
                    return type("Batch", (), {"id": "batch_1"})()

    monkeypatch.setattr("anthropic.Anthropic", lambda api_key=None: _FakeClient())
    monkeypatch.setattr(run_cards_module, "code_items", lambda store_, repos: [("widgets:a.py", "some outline")])
    monkeypatch.setattr(run_cards_module, "document_items", lambda store_, repo=None: [])
    monkeypatch.setattr(run_cards_module, "wait_for_batch", lambda client, batch_id: None)
    monkeypatch.setattr(run_cards_module, "collect_results", lambda client, batch_id, requests_by_id, log_path: {
        "cards": {}, "real_input_tokens": 10, "real_output_tokens": 5, "real_cost": 0.001,
        "n_parsed": 0, "n_failed": 0,
    })

    resp = app.test_client().post("/repos/widgets/cards", json={"api_key": the_key})
    assert resp.status_code == 200

    log_path = tmp_path / "s.duckdb.haiku_calls.jsonl"
    assert log_path.exists()  # submit_batch really did write its own log entries
    assert the_key not in log_path.read_text()

    audit_rows = store.get_audit_log()
    assert all(the_key not in str(row) for row in audit_rows)

    node_rows = store.con.execute("SELECT title, body, card FROM nodes").fetchall()
    assert all(the_key not in str(row) for row in node_rows)
    store.close()


def test_repo_cards_route_only_touches_this_repos_own_documents(tmp_path, monkeypatch):
    import zenos.build.run_cards as run_cards_module

    app, store = _app_and_store(tmp_path, repos={"widgets": tmp_path / "widgets"})
    store.insert_nodes([
        {"id": "widgets:a.md#0", "part": "private", "type": "Document", "title": "a",
         "body": json.dumps({"repo": "widgets", "file": "a.md", "section": 0, "text": "widgets doc"}),
         "source": "build:widgets", "created_at": now(), "visibility": "normal"},
        {"id": "other:b.md#0", "part": "private", "type": "Document", "title": "b",
         "body": json.dumps({"repo": "other", "file": "b.md", "section": 0, "text": "other doc"}),
         "source": "build:other", "created_at": now(), "visibility": "normal"},
    ])
    monkeypatch.setattr("anthropic.Anthropic", lambda api_key=None: object())
    monkeypatch.setattr(run_cards_module, "code_items", lambda store_, repos: [])
    seen_items = []
    monkeypatch.setattr(run_cards_module, "run_part", lambda client, store_, items, *a, **k:
                        (seen_items.extend(items), {"items": len(items), "real_cost": 0.0})[1])

    resp = app.test_client().post("/repos/widgets/cards", json={"api_key": "sk-test"})
    assert resp.status_code == 200
    doc_ids = [item[0] for item in seen_items]
    assert "widgets:a.md#0" in doc_ids
    assert "other:b.md#0" not in doc_ids
    store.close()


# --------------------------------------------------------------------------- /import_doc (step 2)

def test_import_doc_route_writes_document_nodes(tmp_path):
    app, store = _app_and_store(tmp_path)
    md = tmp_path / "notes.md"
    md.write_text("# A Title\n\nSome text.\n")

    resp = app.test_client().post("/import_doc", json={"path": str(md), "provider": "none"})
    assert resp.get_json()["Document"] == 1
    rows = store.con.execute("SELECT title FROM nodes WHERE type = 'Document'").fetchall()
    assert rows == [("A Title",)]
    store.close()


def test_import_doc_route_refuses_a_non_markdown_file(tmp_path):
    app, store = _app_and_store(tmp_path)
    other = tmp_path / "notes.txt"
    other.write_text("hello")

    resp = app.test_client().post("/import_doc", json={"path": str(other)})
    assert resp.status_code == 400
    store.close()
