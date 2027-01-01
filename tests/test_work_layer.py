import json
import subprocess

from zenos.store.schema import Store, now
from zenos.manage.kpi import add_rule
from zenos.work.layer import (
    BUILTIN_RULES, _files_touched_with_findings, _guard_refusals, _last_assistant_text,
    _last_test_command_and_result, _richer_split_content, _session_step_types, _standing_rules,
    _task_prompts, add_checkpoint, current_session_id, end_session, get_session, latest_checkpoint,
    record_injection, start_session, team_status, tier_guard_split, upsert_task, write_session_path,
)


def _code_entity(id_, repo, path):
    return {"id": id_, "part": "private", "type": "CodeEntity", "title": path,
            "body": json.dumps({"kind": "module", "repo": repo, "file": path}),
            "created_at": now(), "visibility": "normal"}


def test_upsert_task_creates_then_updates(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        upsert_task(store, "t1", title="Fix billing", owner="alice")
        node = store.get_node("task:t1")
        assert json.loads(node["body"])["title"] == "Fix billing"

        upsert_task(store, "t1", status="done")
        node = store.get_node("task:t1")
        body = json.loads(node["body"])
        assert body["title"] == "Fix billing"  # untouched field preserved
        assert body["status"] == "done"


def test_start_session_defaults_tool_to_claude_code(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {})
        session = get_session(store, "s1")
    assert session["tool"] == "Claude Code"
    assert session["model"] is None


def test_start_session_records_a_given_tool_and_model(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {}, tool="open-model", model="llama-3.3-70b")
        session = get_session(store, "s1")
    assert session["tool"] == "open-model"
    assert session["model"] == "llama-3.3-70b"


def test_start_session_is_idempotent_on_repeat_call(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {"acme": "abc123"})
        record_injection(store, "s1", ["x"], 100)
        start_session(store, "s1", "alice", "t1", "/ws", {"acme": "abc123"})  # repeat call
        session = get_session(store, "s1")
    assert session["injected"] == ["x"]  # not reset by the repeat call


def test_record_injection_accumulates_without_duplicates(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", None, "/ws", {})
        record_injection(store, "s1", ["a", "b"], 50)
        record_injection(store, "s1", ["b", "c"], 30)
        session = get_session(store, "s1")
    assert session["injected"] == ["a", "b", "c"]
    assert session["prompts"] == 2
    assert session["injected_tokens"] == 80


def test_record_injection_stores_detail_without_reshaping_injected(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", None, "/ws", {})
        record_injection(store, "s1", ["a", "b"], 50, detail={"a": {"why": "x", "score": 0.9}})
        record_injection(store, "s1", ["b", "c"], 30, detail={"c": {"why": "y", "score": 0.4}})
        session = get_session(store, "s1")
    assert session["injected"] == ["a", "b", "c"]  # unchanged shape
    assert session["injected_detail"] == {"a": {"why": "x", "score": 0.9}, "c": {"why": "y", "score": 0.4}}


def test_record_injection_without_detail_leaves_injected_detail_absent(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", None, "/ws", {})
        record_injection(store, "s1", ["a"], 10)
        session = get_session(store, "s1")
    assert "injected_detail" not in session


def test_add_checkpoint_links_follows_to_previous_checkpoint(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {})
        first = add_checkpoint(store, "alice", "t1", "s1", "auto", where_text="start")
        second = add_checkpoint(store, "alice", "t1", "s1", "auto", where_text="more")
        follows = store.con.execute(
            "SELECT dst FROM edges WHERE type='follows' AND src=?", [second]
        ).fetchall()
    assert follows == [(first,)]


def test_add_checkpoint_covers_only_existing_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_entity("acme:pkg/billing.py", "acme", "pkg/billing.py")])
        start_session(store, "s1", "alice", "t1", "/ws", {})
        changes = [
            {"repo": "acme", "path": "pkg/billing.py", "symbol": None, "line": None, "change": "modified",
             "is_test": False},
            {"repo": "acme", "path": "pkg/ghost.py", "symbol": None, "line": None, "change": "modified",
             "is_test": False},
        ]
        cp = add_checkpoint(store, "alice", "t1", "s1", "auto", changes=changes)
        covers = store.con.execute("SELECT dst FROM edges WHERE type='covers' AND src=?", [cp]).fetchall()
    assert covers == [("acme:pkg/billing.py",)]  # ghost.py has no node, so no covers edge


def test_add_checkpoint_second_call_only_covers_new_changes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _code_entity("acme:pkg/a.py", "acme", "pkg/a.py"),
            _code_entity("acme:pkg/b.py", "acme", "pkg/b.py"),
        ])
        start_session(store, "s1", "alice", "t1", "/ws", {})
        changes = [{"repo": "acme", "path": "pkg/a.py", "symbol": None, "line": None, "change": "modified",
                   "is_test": False}]
        first = add_checkpoint(store, "alice", "t1", "s1", "auto", changes=changes)

        changes_grown = changes + [{"repo": "acme", "path": "pkg/b.py", "symbol": None, "line": None,
                                    "change": "modified", "is_test": False}]
        second = add_checkpoint(store, "alice", "t1", "s1", "auto", changes=changes_grown)

        covers_first = {r[0] for r in store.con.execute(
            "SELECT dst FROM edges WHERE type='covers' AND src=?", [first]).fetchall()}
        covers_second = {r[0] for r in store.con.execute(
            "SELECT dst FROM edges WHERE type='covers' AND src=?", [second]).fetchall()}
    assert covers_first == {"acme:pkg/a.py"}
    assert covers_second == {"acme:pkg/b.py"}  # a.py already covered by the first checkpoint


def test_latest_checkpoint_merges_agent_note_with_auto_diff_same_session(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {})
        changes = [{"repo": "acme", "path": "pkg/a.py", "symbol": "f", "line": 1, "change": "modified",
                   "is_test": False}]
        add_checkpoint(store, "alice", "t1", "s1", "agent", where_text="my own note")
        add_checkpoint(store, "alice", "t1", "s1", "auto", where_text="auto note", changes=changes)
        cp = latest_checkpoint(store, dev="alice", task="t1")
    assert cp["where_text"] == "my own note"  # the agent's own words
    assert cp["symbols"]  # but the real diff from the auto checkpoint right after it


def test_team_status_excludes_dev_and_is_newest_first(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {})
        start_session(store, "s2", "bob", "t2", "/ws", {})
        add_checkpoint(store, "alice", "t1", "s1", "auto", where_text="alice work")
        add_checkpoint(store, "bob", "t2", "s2", "auto", where_text="bob work")
        rows = team_status(store, exclude_dev="alice")
    assert len(rows) == 1
    assert rows[0]["dev"] == "bob"


def test_team_status_shows_each_tool_when_two_different_tools_share_a_repo(tmp_path):
    """Mo, 2026-12-10, roadmap item 3: Claude Code + Codex on the same repos, each sees the
    other in team_status - session ids are namespaced by tool upstream (zenos.connect.
    tool_detect.namespaced_session_id), so this only needs two Session nodes with distinct
    tools to confirm latest_checkpoint/team_status surface "tool" correctly for each."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", "t1", "/ws", {})  # Claude Code, the default
        start_session(store, "codex:s2", "bob", "t2", "/ws", {}, tool="Codex")
        add_checkpoint(store, "alice", "t1", "s1", "auto", where_text="alice work")
        add_checkpoint(store, "bob", "t2", "codex:s2", "auto", where_text="bob work")

        alice_view = team_status(store, exclude_dev="alice")  # what alice (Claude Code) sees
        bob_view = team_status(store, exclude_dev="bob")  # what bob (Codex) sees
    assert alice_view[0]["dev"] == "bob" and alice_view[0]["tool"] == "Codex"
    assert bob_view[0]["dev"] == "alice" and bob_view[0]["tool"] == "Claude Code"


def test_write_session_path_creates_node_and_task_run_edge(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        upsert_task(store, "t1")
        changes = [{"repo": "acme", "path": "pkg/a.py", "symbol": "f", "line": 1, "change": "modified",
                   "is_test": False}]
        path_id = write_session_path(store, "s1", "alice", "t1", changes, resolved=True, tokens=500)
        node = store.get_node(path_id)
        edges = store.con.execute("SELECT dst FROM edges WHERE type='task_run' AND src='task:t1'").fetchall()
    assert node["type"] == "Path"
    body = json.loads(node["body"])
    assert body["resolved"] is True
    assert body["tokens"] == 500
    assert edges == [(path_id,)]


def test_write_session_path_adds_step_types_from_a_real_transcript(tmp_path):
    messages = [
        _assistant(_tool_use("t1", "Grep", pattern="freeze")),
        _assistant(_tool_use("t2", "Read", file_path="acme/core/resource.py")),
        _assistant(_tool_use("t3", "Edit", file_path="acme/core/resource.py")),
        _assistant(_tool_use("t4", "Bash", command="pytest tests/")),
        _user(_tool_result("t4", "1 failed, 4 passed")),
        _assistant(_tool_use("t5", "Edit", file_path="acme/core/resource.py")),
    ]
    transcript = tmp_path / "t.jsonl"
    _write_transcript(transcript, messages)

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        path_id = write_session_path(store, "s1", "alice", None, [], transcript_path=str(transcript))
        body = json.loads(store.get_node(path_id)["body"])
    assert body["step_types"] == ["search", "read", "edit", "run_tests", "fix"]


def test_write_session_path_without_a_transcript_has_no_step_types(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        path_id = write_session_path(store, "s1", "alice", None, [])
        body = json.loads(store.get_node(path_id)["body"])
    assert "step_types" not in body


def test_session_step_types_classifies_edits_before_and_after_the_first_test_run():
    messages = [
        _assistant(_tool_use("t1", "Edit", file_path="a.py")),
        _assistant(_tool_use("t2", "Bash", command="npm test")),
        _assistant(_tool_use("t3", "Write", file_path="b.py")),
    ]
    assert _session_step_types(messages) == ["edit", "run_tests", "fix"]


def test_session_step_types_recognizes_js_test_runners():
    for cmd in ("npm test", "yarn test", "pnpm test", "npx jest", "npx vitest run"):
        messages = [_assistant(_tool_use("t1", "Bash", command=cmd))]
        assert _session_step_types(messages) == ["run_tests"], cmd


def test_session_step_types_ignores_a_non_test_bash_call():
    messages = [_assistant(_tool_use("t1", "Bash", command="ls -la"))]
    assert _session_step_types(messages) == []


def test_session_step_types_empty_for_no_messages():
    assert _session_step_types([]) == []


def test_end_session_sets_ended_timestamp(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", None, "/ws", {})
        end_session(store, "s1")
        session = get_session(store, "s1")
    assert session["ended"] is not None


def test_current_session_id_finds_the_devs_open_session(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", None, "/ws", {})
        end_session(store, "s1")
        start_session(store, "s2", "alice", None, "/ws", {})
        found = current_session_id(store, "alice")
    assert found == "s2"  # s1 already ended


def test_current_session_id_returns_none_when_no_open_session(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "alice", None, "/ws", {})
        end_session(store, "s1")
        found = current_session_id(store, "alice")
    assert found is None


# ---------------------------------------------------------------- tier guard
def _git_repo(tmp_path):
    repo = tmp_path / "acme"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    return repo


def test_tier_guard_split_checkpoint_carries_files_changed_and_next_step(tmp_path):
    """The exact thing Mo asked to verify: the checkpoint it writes carries what changed and a
    next step, and the session it covers is ended - nothing silently lost."""
    repo = _git_repo(tmp_path)
    (repo / "a.py").write_text("def existing():\n    pass\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "D", "T1", str(tmp_path), {"acme": base})
        (repo / "a.py").write_text("def existing():\n    pass\n\n\ndef added():\n    return 1\n")

        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1")

        cp = latest_checkpoint(store, task="T1")
        assert cp is not None
        assert "added" in cp["changed"]
        assert cp["next_text"] == "continue the same task in a fresh session"
        session = get_session(store, "s1")
        assert session["ended"] is not None


def test_tier_guard_split_logs_an_audit_entry(tmp_path):
    repo = _git_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base", "--allow-empty"], check=True)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "D", "T1", str(tmp_path), {"acme": base})
        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1")
        audit = store.get_audit_log()
    assert audit[0]["action"] == "tier_guard_split"


def test_tier_guard_split_is_a_no_op_the_second_time_for_the_same_session(tmp_path):
    """A mid-call PostToolUse split and the runner's own end-of-call boundary check can both
    see the same over-threshold condition - the second one to run must not double-checkpoint or
    double-log (Mo, 2026-12-03)."""
    repo = _git_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base", "--allow-empty"], check=True)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "D", "T1", str(tmp_path), {"acme": base})
        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1")
        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1")  # e.g. the boundary check, right after
        audit = [a for a in store.get_audit_log() if a["action"] == "tier_guard_split"]
    assert len(audit) == 1


# ---------------------------------------------------------------- tier guard: richer checkpoint (2026-12-05)

def _text(text):
    return {"type": "text", "text": text}


def _tool_use(tool_id, name, **input_):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": input_}


def _tool_result(tool_id, text):
    return {"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": text}]}


def _assistant(*content):
    return {"type": "assistant", "message": {"content": list(content)}}


def _user(*content):
    return {"type": "user", "message": {"content": list(content)}}


def _prompt(text):
    """A real, scripted-or-typed user prompt - a plain string content, never a list (that shape
    is reserved for tool_result turns) - the thing _task_prompts looks for."""
    return {"type": "user", "message": {"content": text}}


def _denied(tool_use_id, tool_name, reason):
    return _user({"type": "tool_result", "tool_use_id": tool_use_id, "is_error": True,
                 "content": f"PreToolUse:{tool_name} hook error: {reason}"})


def _write_transcript(path, messages):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for m in messages:
            f.write(json.dumps(m) + "\n")


def test_files_touched_with_findings_orders_most_recent_first_with_mechanical_notes():
    messages = [
        _assistant(_tool_use("t1", "Read", file_path="acme/core/authorization.py")),
        _assistant(_text("The authorization.py check already treats write as implying read.")),
        _assistant(_tool_use("t2", "Bash", command="cat tests/test_stats.py")),
    ]
    found = _files_touched_with_findings(messages)
    assert [f["file"] for f in found] == ["test_stats.py", "authorization.py"]
    auth = next(f for f in found if f["file"] == "authorization.py")
    assert "already treats write as implying read" in auth["finding"]
    stats = next(f for f in found if f["file"] == "test_stats.py")
    assert stats["finding"] == "(read; no summary found in this session's own notes)"


def test_files_touched_with_findings_re_touch_moves_file_to_most_recent():
    messages = [
        _assistant(_tool_use("t1", "Read", file_path="a.py")),
        _assistant(_tool_use("t2", "Read", file_path="b.py")),
        _assistant(_tool_use("t3", "Read", file_path="a.py")),
    ]
    assert [f["file"] for f in _files_touched_with_findings(messages)] == ["a.py", "b.py"]


def test_last_assistant_text_takes_the_most_recent_one():
    messages = [_assistant(_text("first")), _assistant(_tool_use("t1", "Bash", command="ls")),
               _assistant(_text("second, the real final summary"))]
    assert _last_assistant_text(messages) == "second, the real final summary"


def test_last_test_command_and_result_pairs_the_tool_use_with_its_own_result():
    messages = [
        _assistant(_tool_use("t1", "Bash", command="ls")),
        _user(_tool_result("t1", "a.py\nb.py")),
        _assistant(_tool_use("t2", "Bash", command="pytest tests/test_stats.py -q")),
        _user(_tool_result("t2", "5 passed in 0.31s")),
    ]
    cmd, result = _last_test_command_and_result(messages)
    assert cmd == "pytest tests/test_stats.py -q"
    assert result == "5 passed in 0.31s"


def test_last_test_command_and_result_none_when_no_test_ran():
    assert _last_test_command_and_result([_assistant(_tool_use("t1", "Bash", command="ls"))]) == (None, None)


def test_task_prompts_collects_real_prompts_not_tool_results():
    messages = [
        _prompt("We need a way to freeze a collection."),
        _assistant(_tool_use("t1", "Bash", command="ls")),
        _user(_tool_result("t1", "a.py\nb.py")),
        _prompt("Add tests."),
    ]
    assert _task_prompts(messages) == ["We need a way to freeze a collection.", "Add tests."]


def test_task_prompts_empty_when_only_tool_results():
    messages = [_assistant(_tool_use("t1", "Bash", command="ls")), _user(_tool_result("t1", "ok"))]
    assert _task_prompts(messages) == []


def test_guard_refusals_extracts_the_reason_after_hook_error():
    messages = [
        _assistant(_tool_use("t1", "Edit", file_path="tests/test_x.py")),
        _denied("t1", "Edit", "This change would remove existing test(s) from tests/test_x.py (test_foo). "
                             "Keep the existing tests: add new tests next to them instead of renaming, "
                             "replacing or rewriting them."),
    ]
    refusals = _guard_refusals(messages)
    assert len(refusals) == 1
    assert "test_foo" in refusals[0]
    assert "Keep the existing tests" in refusals[0]


def test_guard_refusals_empty_when_nothing_was_denied():
    messages = [_assistant(_tool_use("t1", "Bash", command="ls")), _user(_tool_result("t1", "ok"))]
    assert _guard_refusals(messages) == []


def test_standing_rules_always_includes_the_builtin_test_rule(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        rules = _standing_rules(store)
    assert rules == BUILTIN_RULES


def test_standing_rules_includes_real_rule_nodes_after_the_builtin_one(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_rule(store, "no_direct_sql", "Never write raw SQL outside zenos/store/schema.py.")
        rules = _standing_rules(store)
    assert rules[0] == BUILTIN_RULES[0]
    assert "Never write raw SQL outside zenos/store/schema.py." in rules


def test_richer_split_content_assembles_everything(tmp_path):
    path = tmp_path / "s.jsonl"
    _write_transcript(path, [
        _prompt("We need a way to freeze a collection."),
        _assistant(_tool_use("t1", "Read", file_path="acme/core/authorization.py")),
        _assistant(_tool_use("t2", "Edit", file_path="tests/test_x.py")),
        _denied("t2", "Edit", "Keep the existing tests: add new tests next to them."),
        _assistant(_tool_use("t3", "Bash", command="pytest tests/test_stats.py -q")),
        _user(_tool_result("t3", "5 passed in 0.31s")),
        _assistant(_text("The stats plugin is in place and tests pass. Still need to add docs.")),
    ])
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        content = _richer_split_content(store, str(path))
    assert content["task_prompts"] == ["We need a way to freeze a collection."]
    assert content["rules"] == BUILTIN_RULES
    assert "Keep the existing tests" in content["guard_refusals"][0]
    assert any(f["file"] == "authorization.py" for f in content["files_read"])
    assert content["test_command"] == "pytest tests/test_stats.py -q"
    assert "5 passed in 0.31s" in content["test_result"]
    assert "Still need to add docs." in content["last_thought"]


def test_richer_split_content_empty_without_a_transcript(tmp_path):
    empty = {"task_prompts": [], "rules": [], "guard_refusals": [], "files_read": [],
            "test_command": "", "test_result": "", "last_thought": ""}
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        assert _richer_split_content(store, None) == empty
        assert _richer_split_content(store, str(tmp_path / "nope.jsonl")) == empty


def test_richer_split_content_empty_without_a_real_task_prompt(tmp_path):
    """No real user prompt in the transcript (e.g. a truncated read) - nothing to carry forward
    with any confidence, so this returns empty rather than a checkpoint built on guesswork."""
    path = tmp_path / "s.jsonl"
    _write_transcript(path, [_assistant(_tool_use("t1", "Read", file_path="a.py"))])
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        content = _richer_split_content(store, str(path))
    assert content["task_prompts"] == []


def test_richer_split_content_stays_under_the_size_limit_with_many_files(tmp_path):
    path = tmp_path / "s.jsonl"
    messages = [_prompt("Do a big task.")]
    messages += [_assistant(_tool_use(f"t{i}", "Read", file_path=f"pkg/module_{i}.py")) for i in range(200)]
    messages.append(_assistant(_text("A long status update. " * 50 + "Still need to finish up.")))
    _write_transcript(path, messages)
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        content = _richer_split_content(store, str(path))
    assert len(json.dumps(content)) <= 3000
    assert content["task_prompts"] == ["Do a big task."]  # never trimmed away


def test_tier_guard_split_carries_prompt_rules_refusals_and_files_from_a_transcript(tmp_path):
    """The actual fix (Mo, 2026-12-05): the task's own real prompt and standing rules now lead
    the checkpoint, any guard refusal already seen is carried, and the model's own last thought
    is demoted to an explicitly-labelled side note instead of being read as the plan."""
    repo = _git_repo(tmp_path)
    (repo / "a.py").write_text("def existing():\n    pass\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    transcript_path = tmp_path / "home" / "s1.jsonl"
    _write_transcript(transcript_path, [
        _prompt("Add a freeze flag to collections."),
        _assistant(_tool_use("t1", "Read", file_path="acme/core/authorization.py")),
        _assistant(_tool_use("t2", "Edit", file_path="tests/test_x.py")),
        _denied("t2", "Edit", "Keep the existing tests: add new tests next to them."),
        _assistant(_tool_use("t3", "Bash", command="pytest tests/test_stats.py -q")),
        _user(_tool_result("t3", "5 passed in 0.31s")),
        _assistant(_text("The stats plugin is in place and tests pass. Still need to add docs.")),
    ])

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "D", "T1", str(tmp_path), {"acme": base})
        (repo / "a.py").write_text("def existing():\n    pass\n\n\ndef added():\n    return 1\n")

        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1", transcript_path=str(transcript_path))

        cp = latest_checkpoint(store, task="T1")
        assert cp["task_prompts"] == ["Add a freeze flag to collections."]
        assert cp["rules"] == BUILTIN_RULES
        assert "Keep the existing tests" in cp["guard_refusals"][0]
        assert any(f["file"] == "authorization.py" for f in cp["files_read"])
        assert "pytest tests/test_stats.py -q" in cp["open_text"]
        assert "5 passed in 0.31s" in cp["open_text"]
        assert cp["next_text"].startswith("Side note (a thought mid-session, not the plan):")
        assert "Still need to add docs." in cp["next_text"]
        assert "added" in cp["changed"]  # the real-diff fields are unaffected by any of this


def test_tier_guard_split_falls_back_to_the_plain_checkpoint_without_a_real_prompt(tmp_path):
    """Same fallback as before the fix: nothing usable in the transcript (or none given) still
    produces today's plain footprint-only checkpoint, not an empty/broken one."""
    repo = _git_repo(tmp_path)
    (repo / "a.py").write_text("def existing():\n    pass\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "D", "T1", str(tmp_path), {"acme": base})
        (repo / "a.py").write_text("def existing():\n    pass\n\n\ndef added():\n    return 1\n")

        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1")

        cp = latest_checkpoint(store, task="T1")
        assert cp["next_text"] == "continue the same task in a fresh session"
        assert cp["task_prompts"] == []
        assert cp["rules"] == []
        assert "added" in cp["changed"]


def test_fake_model_after_split_still_blocked_rewriting_a_test(tmp_path):
    """End-to-end, no real model call: a "fake model" (this test's own code, standing in for
    whatever agent reads the checkpoint) tries, in the session after a split, to do exactly what
    a real run did - rewrite an existing test instead of adding a new one. The checkpoint it was
    handed already carries the built-in rule warning against this; the real test guard - a
    second, independent layer, not just a reminder in a prompt - still blocks the attempt either
    way (Mo, 2026-12-05)."""
    from zenos.connect.guard import check

    repo = _git_repo(tmp_path)
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_thing.py").write_text(
        "def test_one():\n    assert True\n\n\ndef test_two():\n    assert True\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    # session 1 (pre-split): wrote the test file above, no refusal yet in this session.
    transcript_path = tmp_path / "home" / "s1.jsonl"
    _write_transcript(transcript_path, [
        _prompt("Add a `thing` helper with tests."),
        _assistant(_tool_use("t1", "Write", file_path=str(tests_dir / "test_thing.py"))),
        _assistant(_text("Added test_thing.py with two tests covering the happy path.")),
    ])

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        start_session(store, "s1", "D", "T1", str(tmp_path), {"acme": base})
        tier_guard_split(store, {"acme": str(repo)}, "s1", "D", "T1", transcript_path=str(transcript_path))

        # the fresh session's own checkpoint already carries the built-in rule
        cp = latest_checkpoint(store, task="T1")
        assert BUILTIN_RULES[0] in cp["rules"]
        assert cp["guard_refusals"] == []  # nothing was refused yet in session 1

    # "fake model" in the new session: judges test_two "weak" and tries to rewrite it anyway,
    # ignoring the rule it was just handed - the real guard is the actual backstop.
    reason = check("Edit", {"file_path": str(tests_dir / "test_thing.py"),
                            "old_string": "def test_two():\n    assert True\n",
                            "new_string": "def test_two_is_stronger_now():\n    assert True\n    assert 1 + 1 == 2\n"},
                  str(repo))
    assert reason is not None
    assert "existing test" in reason.lower()
