import io
import json

from zenos.connect import hooks


def test_session_start_posts_dev_and_base_commits_and_prints_context(monkeypatch, capsys, tmp_path):
    captured = {}

    def fake_post(url, body, timeout=10):
        captured["url"] = url
        captured["body"] = body
        return {"context": "hello alice"}

    monkeypatch.setattr(hooks.client.http_client, "post", fake_post)
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x",
              "context_profile": "selective-v1"}
    hooks.session_start({"session_id": "s1"}, config)
    out = capsys.readouterr().out
    assert captured["url"] == "http://x/session/start"
    assert captured["body"]["dev"]  # some developer name was resolved
    assert captured["body"]["context_profile"] == "selective-v1"
    assert "hello alice" in out


def test_session_start_prints_nothing_when_context_is_none(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {"context": None})
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x"}
    hooks.session_start({"session_id": "s1"}, config)
    assert capsys.readouterr().out == ""


def test_session_start_logs_and_continues_when_the_server_is_unreachable(monkeypatch, capsys, tmp_path):
    def raising_post(*a, **k):
        raise ConnectionError("no route to host")

    monkeypatch.setattr(hooks.client.http_client, "post", raising_post)
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x"}
    hooks.session_start({"session_id": "s1"}, config)  # must not raise
    assert "no route to host" in capsys.readouterr().err


def test_a_failed_post_is_logged_to_the_workspaces_own_hook_error_file(monkeypatch, tmp_path):
    """Claude Code does not surface a hook's own stderr in its JSON result (confirmed on a real
    timeout) - the workspace-local log file is the only record a post-session scan can read back
    (Mo, 2026-12-02)."""
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("timed out")))
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x"}
    hooks.session_start({"session_id": "s1"}, config)
    log_path = tmp_path / ".zenos" / "hook_errors.jsonl"
    assert log_path.exists()
    entry = json.loads(log_path.read_text().strip().splitlines()[-1])
    assert entry["event"] == "SessionStart"
    assert "timed out" in entry["error"]


def test_a_successful_post_logs_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {"context": "hi"})
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x"}
    hooks.session_start({"session_id": "s1"}, config)
    assert not (tmp_path / ".zenos" / "hook_errors.jsonl").exists()


def test_prompt_submit_prints_scope_text(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {"text": "scope here", "items": ["x"]})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.prompt_submit({"session_id": "s1", "prompt": "do it"}, config)
    assert "scope here" in capsys.readouterr().out


def test_auto_checkpoint_session_end_includes_the_transcript_path(monkeypatch, tmp_path):
    """Mo, 2026-12-08: write_session_path needs this to record step_types - SessionEnd's own
    hook input already carries it, the same field post_tool_use already reads for tier_guard."""
    captured = {}
    monkeypatch.setattr(hooks.client.http_client, "post",
                        lambda url, body, timeout=10: captured.update(body) or {})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.auto_checkpoint({"session_id": "s1", "transcript_path": "/path/to/t.jsonl"}, config, "session end")
    assert captured["transcript_path"] == "/path/to/t.jsonl"
    assert captured["reason"] == "session end"


def test_stop_blocks_on_a_compliance_miss(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {
        "checked": True, "compliant": False, "should_block": True,
        "reason": "missing storage_cost log", "kpi_ids": ["kpi:storage"]})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config)
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block"
    assert "missing storage_cost log" in out["reason"]
    assert "kpi:storage" in out["reason"]


def test_stop_prints_nothing_when_compliant(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {
        "checked": True, "compliant": True, "should_block": False, "reason": "ok", "kpi_ids": ["kpi:storage"]})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config)
    assert capsys.readouterr().out == ""


def test_stop_prints_nothing_when_nothing_was_checked(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {"checked": False})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config)
    assert capsys.readouterr().out == ""


def test_stop_prints_nothing_on_a_second_miss_in_the_same_session(monkeypatch, capsys, tmp_path):
    """should_block is the server's own call (capped at one per session) - the hook must act on
    it, not re-derive "should I block" from compliant on its own."""
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {
        "checked": True, "compliant": False, "should_block": False,
        "reason": "still missing the log", "kpi_ids": ["kpi:storage"]})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config)
    assert capsys.readouterr().out == ""


def test_run_dispatches_stop(monkeypatch):
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: {"workspace": "/tmp"})
    called = {}
    monkeypatch.setattr(hooks, "stop", lambda data, config, tool="claude_code": called.setdefault("ran", True))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    hooks.run("stop")
    assert called.get("ran")


def test_pre_tool_use_denies_when_guard_blocks(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.guard, "check", lambda *a, **k: "would remove a test")
    config = {"workspace": str(tmp_path)}
    hooks.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": "rm x"}}, config)
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "would remove a test" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_pre_tool_use_prints_nothing_when_guard_allows(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.guard, "check", lambda *a, **k: None)
    config = {"workspace": str(tmp_path)}
    hooks.pre_tool_use({"tool_name": "Write", "tool_input": {}}, config)
    assert capsys.readouterr().out == ""


def test_repo_relative_id_resolves_a_file_inside_a_repo_folder(tmp_path):
    (tmp_path / "acme" / "pkg").mkdir(parents=True)
    config = {"workspace": str(tmp_path), "repos": {"acme": "acme"}}
    path = str(tmp_path / "acme" / "pkg" / "billing.py")
    assert hooks._repo_relative_id(path, config) == "acme:pkg/billing.py"


def test_repo_relative_id_returns_none_outside_any_repo_folder(tmp_path):
    config = {"workspace": str(tmp_path), "repos": {"acme": "acme"}}
    assert hooks._repo_relative_id(str(tmp_path / "other" / "x.py"), config) is None


def test_repo_relative_id_returns_none_for_no_path(tmp_path):
    config = {"workspace": str(tmp_path), "repos": {"acme": "acme"}}
    assert hooks._repo_relative_id(None, config) is None


def test_post_tool_use_posts_the_touched_files_repo_relative_id(monkeypatch, capsys, tmp_path):
    (tmp_path / "acme" / "pkg").mkdir(parents=True)
    captured = {}

    def fake_post(url, body, timeout=10):
        captured["url"], captured["body"] = url, body
        return {"text": "kpi:storage"}

    monkeypatch.setattr(hooks.client.http_client, "post", fake_post)
    config = {"workspace": str(tmp_path), "repos": {"acme": "acme"}, "server_url": "http://x"}
    path = str(tmp_path / "acme" / "pkg" / "billing.py")
    hooks.post_tool_use({"session_id": "s1", "tool_name": "Edit", "tool_input": {"file_path": path}}, config)
    assert captured["url"] == "http://x/posttool"
    assert captured["body"]["file_id"] == "acme:pkg/billing.py"
    assert "kpi:storage" in capsys.readouterr().out


def test_post_tool_use_names_no_file_for_one_outside_any_repo(monkeypatch, capsys, tmp_path):
    """It still asks the server, for a project goal added meanwhile (Mo, 2026-12-21)."""
    posted = []
    monkeypatch.setattr(hooks.client.http_client, "post", lambda url, body, **k: posted.append(body) or {"text": None})
    config = {"workspace": str(tmp_path), "repos": {"acme": "acme"}, "server_url": "http://x"}
    hooks.post_tool_use({"session_id": "s1", "tool_name": "Edit",
                        "tool_input": {"file_path": "/elsewhere/x.py"}}, config)
    assert [b["file_id"] for b in posted] == [None]
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------- tier guard (mid-call)
def _write_transcript(path, prompt_size):
    import json as _json
    with open(path, "w") as f:
        f.write(_json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        f.write(_json.dumps({"type": "assistant", "message": {
            "model": "claude-haiku-5-5",
            "usage": {"input_tokens": 0, "cache_read_input_tokens": prompt_size, "cache_creation_input_tokens": 0,
                      "output_tokens": 10},
        }}) + "\n")


def test_transcript_latest_prompt_size_reads_the_last_assistant_usage(tmp_path):
    path = tmp_path / "t.jsonl"
    _write_transcript(path, 95000)
    assert hooks._transcript_latest_prompt_size(str(path)) == 95000


def test_transcript_latest_prompt_size_zero_for_missing_file(tmp_path):
    assert hooks._transcript_latest_prompt_size(str(tmp_path / "nope.jsonl")) == 0


def test_transcript_latest_prompt_size_zero_for_no_path():
    assert hooks._transcript_latest_prompt_size(None) == 0


def test_post_tool_use_stops_the_call_when_near_the_tier_guard_threshold(monkeypatch, capsys, tmp_path):
    transcript = tmp_path / "t.jsonl"
    _write_transcript(transcript, 95000)
    captured = {}

    def fake_post(url, body, timeout=10):
        captured["url"], captured["body"] = url, body
        return {"ok": True}

    monkeypatch.setattr(hooks.client.http_client, "post", fake_post)
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x", "tier_guard_tokens": 90000}
    hooks.post_tool_use({"session_id": "s1", "tool_name": "Edit", "tool_input": {},
                        "transcript_path": str(transcript)}, config)
    out = json.loads(capsys.readouterr().out)
    assert out["continue"] is False
    assert "tier guard" in out["stopReason"]
    assert captured["url"] == "http://x/tier_guard/split"
    assert captured["body"]["session_id"] == "s1"


def test_post_tool_use_tier_guard_stays_claude_code_only(monkeypatch, capsys, tmp_path):
    """Mo, 2026-12-10, roadmap item 3: latest_prompt_size parses a Claude Code transcript's own
    JSONL shape - gated on tool explicitly, not left to another tool's own payload happening to
    have no transcript_path (Codex's own shape is still unverified and might)."""
    transcript = tmp_path / "t.jsonl"
    _write_transcript(transcript, 95000)  # would trip the guard for Claude Code
    posted = []
    monkeypatch.setattr(hooks.client.http_client, "post", lambda url, *a, **k: (posted.append(url), {"ok": True})[1])
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x", "tier_guard_tokens": 90000}
    hooks.post_tool_use({"session_id": "s1", "tool_name": "Edit", "tool_input": {},
                        "transcript_path": str(transcript)}, config, tool="codex")
    assert capsys.readouterr().out == ""
    assert posted == ["http://x/posttool"]  # never /tier_guard/split


def test_post_tool_use_does_not_stop_when_below_the_threshold(monkeypatch, capsys, tmp_path):
    transcript = tmp_path / "t.jsonl"
    _write_transcript(transcript, 50000)
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {"text": None})
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x", "tier_guard_tokens": 90000}
    hooks.post_tool_use({"session_id": "s1", "tool_name": "Edit", "tool_input": {},
                        "transcript_path": str(transcript)}, config)
    assert capsys.readouterr().out == ""


def test_post_tool_use_ignores_tier_guard_when_unset(monkeypatch, capsys, tmp_path):
    """Off by default: no tier_guard_tokens in config means this check never runs, even with a
    huge transcript - a baseline comparison run must behave exactly as it always did."""
    transcript = tmp_path / "t.jsonl"
    _write_transcript(transcript, 999999)
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {"text": None})
    config = {"workspace": str(tmp_path), "repos": {}, "server_url": "http://x"}
    hooks.post_tool_use({"session_id": "s1", "tool_name": "Edit", "tool_input": {},
                        "transcript_path": str(transcript)}, config)
    assert capsys.readouterr().out == ""


def test_run_dispatches_post_tool_use(monkeypatch):
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: {"workspace": "/tmp"})
    called = {}
    monkeypatch.setattr(hooks, "post_tool_use", lambda data, config, tool="claude_code": called.setdefault("ran", True))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    hooks.run("post-tool-use")
    assert called.get("ran")


def test_run_does_nothing_outside_a_zenos_workspace(monkeypatch, capsys):
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: None)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    hooks.run("session-start")
    assert capsys.readouterr().out == ""


def test_run_never_raises_even_if_a_hook_handler_breaks(monkeypatch, capsys):
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: {"workspace": "/tmp"})

    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(hooks, "session_start", broken)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    hooks.run("session-start")  # must not raise
    assert "boom" in capsys.readouterr().err


# ------------------------------------------------------------- Grok Build's own payload shape

def test_run_handles_claude_codes_own_hook_config_called_with_a_grok_shaped_payload(monkeypatch, tmp_path):
    """Mo, 2026-12-10, roadmap item 3: Grok Build also replays Claude Code's own
    .claude/settings.json hooks verbatim, with its own camelCase payload (sessionId, toolName,
    toolInput, hookEventName, workspaceRoot) and no transcript_path - this must work, not crash,
    and record the session under a namespaced id, never Claude Code's own bare one."""
    for key in list(__import__("os").environ):
        if key.startswith("GROK_") or key == "ZENOS_TOOL":
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GROK_SESSION_ID", "g1")  # a real Grok session sets this
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: {"workspace": str(tmp_path), "repos": {}})
    captured = {}

    def fake_post(url, body, timeout=10):
        captured["body"] = body
        return {"context": "hi"}

    monkeypatch.setattr(hooks.client.http_client, "post", fake_post)
    grok_payload = {"sessionId": "g1", "toolName": "Write", "toolInput": {"file_path": "a.py"},
                   "hookEventName": "SessionStart", "workspaceRoot": str(tmp_path)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(grok_payload)))
    hooks.run("session-start")  # must not raise
    assert captured["body"]["session_id"] == "grok_build:g1"
    assert captured["body"]["tool"] == "Grok Build"


def test_run_logs_an_unrecognized_payload_shape_without_crashing(monkeypatch, tmp_path):
    for key in list(__import__("os").environ):
        if key.startswith("GROK_") or key == "ZENOS_TOOL":
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: {"workspace": str(tmp_path), "repos": {}})
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"somethingElseEntirely": True})))
    hooks.run("session-start")  # must not raise, must not post anything
    log_path = tmp_path / ".zenos" / "hook_errors.jsonl"
    assert log_path.exists()
    entry = json.loads(log_path.read_text().strip().splitlines()[-1])
    assert "unrecognized" in entry["error"]


def test_run_never_posts_for_a_payload_missing_any_session_id(monkeypatch, tmp_path):
    posted = []
    monkeypatch.setattr(hooks.config_mod, "find_config", lambda *a, **k: {"workspace": str(tmp_path), "repos": {}})
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: posted.append(1))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_name": "Write"})))
    hooks.run("session-start")
    assert posted == []


def test_prompt_submit_is_a_no_op_on_grok_build(monkeypatch, tmp_path):
    posted = []
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: posted.append(1))
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.prompt_submit({"session_id": "s1", "prompt": "fix the bug"}, config, tool="grok_build")
    assert posted == []


def test_prompt_submit_still_posts_for_claude_code(monkeypatch, tmp_path):
    posted = []
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: (posted.append(1), {"text": None})[1])
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.prompt_submit({"session_id": "s1", "prompt": "fix the bug"}, config, tool="claude_code")
    assert posted == [1]


def test_stop_only_logs_on_grok_build_never_blocks(monkeypatch, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {
        "checked": True, "compliant": False, "should_block": True,
        "reason": "missing the log", "kpi_ids": ["kpi:storage"]})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config, tool="grok_build")
    log_path = tmp_path / ".zenos" / "hook_errors.jsonl"
    assert log_path.exists()
    entry = json.loads(log_path.read_text().strip().splitlines()[-1])
    assert "logged, not blocked" in entry["error"]


def test_stop_still_blocks_for_claude_code(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(hooks.client.http_client, "post", lambda *a, **k: {
        "checked": True, "compliant": False, "should_block": True,
        "reason": "missing the log", "kpi_ids": ["kpi:storage"]})
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config, tool="claude_code")
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block"
