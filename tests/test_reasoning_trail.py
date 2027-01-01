"""The reasoning trail of a session, read from the agent's own log on the user's machine, kept on
its checkpoint, shown on the graph and handed to the next session (Mo, 2026-12-22: the graph had
sessions, checkpoints and files, but not why or what was learned)."""
import json
import subprocess

import pytest

from zenos.connect import hooks
from zenos.connect.server import create_app
from zenos.store.schema import Store
from zenos.work import layer, trail


def claude_log(path, cwd):
    rows = [
        {"type": "user", "message": {"content": "Add history.py that sums trades. Amounts are integer cents."}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "I'll read the ledger first."},
            {"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": f"{cwd}/ledger.py"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": "def buy..."}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "ledger.buy already checks quantities, so history can reuse it."},
            {"type": "tool_use", "id": "b", "name": "Bash", "input": {
                "command": "cat > history.py <<'E'\nimport unittest  # not a test run\nE\npython3 -m pytest -q"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b", "content": "3 passed in 0.1s"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent chatter"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Added history.py; it reuses ledger.buy. 3 tests pass."}]}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def codex_log(path):
    def item(payload):
        return json.dumps({"type": "response_item", "payload": payload}) + "\n"
    js = ('text((await tools.mcp__zenos__graph_lookup({query:"load_holdings"})).content);'
          'text((await tools.exec_command({cmd:"cat portfolio.py"})).output)')
    edit = "text(await tools.exec_command({cmd:`python3 - <<'PY'\nPath('portfolio.py').write_text(s)\nPY\npython3 -m unittest`}))"
    path.write_text("".join([
        item({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "zenos context"}]}),
        item({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions"}]}),
        item({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Make load_holdings stream."}]}),
        item({"type": "custom_tool_call", "call_id": "1", "name": "exec", "input": js}),
        item({"type": "custom_tool_call_output", "call_id": "1", "output": '{"exit_code":0}'}),
        item({"type": "message", "role": "assistant", "content": [{"type": "output_text",
              "text": "The loader holds the whole file in memory; I'll decode one row at a time."}]}),
        item({"type": "custom_tool_call", "call_id": "2", "name": "exec", "input": edit}),
        item({"type": "custom_tool_call_output", "call_id": "2", "output": 'Ran 11 tests\\n\\nOK {"exit_code":0}'}),
        item({"type": "message", "role": "assistant", "content": [{"type": "output_text",
              "text": "load_holdings now streams rows; peak 23 MB, 11 tests pass."}]}),
    ]))


@pytest.fixture
def project(tmp_path):
    work = tmp_path / "trading"
    work.mkdir()
    for name in ("ledger.py", "portfolio.py", "history.py"):
        (work / name).write_text("x = 1\n")
    return work


def kinds(events):
    return [(e["k"], e["ok"]) for e in events]


def test_claude_log_gives_the_steps_reasoning_and_result(project, tmp_path):
    claude_log(tmp_path / "c.jsonl", project)
    state = trail.update({}, str(tmp_path / "c.jsonl"), str(project), {"trading": "."})
    assert kinds(state["events"]) == [("ask", None), ("note", None), ("read", True), ("note", None),
                                      ("edit", True), ("test", True), ("answer", None)]
    s = trail.summary(state["events"])
    assert s["outcome"].startswith("Added history.py")
    assert s["files_read"] == [{"file": "trading/ledger.py",
                                "finding": "ledger.buy already checks quantities, so history can reuse it."}]
    assert s["tests"] == [{"command": "python3 -m pytest -q -> 3 passed", "ok": True,
                           "run": "python3 -m pytest -q", "repo": "trading"}]
    assert "subagent chatter" not in json.dumps(s)


def test_codex_log_gives_the_same_shape(project, tmp_path):
    codex_log(tmp_path / "x.jsonl")
    state = trail.update({}, str(tmp_path / "x.jsonl"), str(project), {"trading": "."}, cwd=str(project))
    assert kinds(state["events"]) == [("ask", None), ("lookup", None), ("read", True), ("note", None),
                                      ("edit", True), ("test", True), ("answer", None)]
    assert state["events"][4]["f"] == ["trading/portfolio.py"]
    assert trail.summary(state["events"])["tests"][0]["command"].endswith("-> 11 run")


def test_only_new_complete_lines_are_read(project, tmp_path):
    log = tmp_path / "c.jsonl"
    claude_log(log, project)
    full = log.read_text()
    log.write_text(full[:full.index("\n", 400) + 1] + full[full.index("\n", 400) + 1:][:30])  # half a line
    state = trail.update({}, str(log), str(project), {"trading": "."})
    first = len(state["events"])
    log.write_text(full)
    trail.update(state, str(log), str(project), {"trading": "."})
    assert first < len(state["events"]) == 7 and state["offset"] == len(full.encode())
    trail.update(state, str(log), str(project), {"trading": "."})
    assert len(state["events"]) == 7


@pytest.mark.parametrize("command,expected", [
    ("python3 -m pytest -q", ["test"]),
    ("cat > test_x.py <<'E'\ndef test_a(): pass  # pytest\nE", ["edit"]),
    ("sed -n 1,40p portfolio.py", ["read"]),
    ("rg load_holdings", ["search"]),
    ("python3 - <<'PY'\nimport resource\nPY", ["run"]),
    ("python3 - <<'PY'\nPath('a.py').write_text(s)\nPY\nnpm test", ["edit", "test"]),
])
def test_commands_are_classified_by_their_shell_lines(project, command, expected):
    files = trail._Files(str(project), {"trading": "."})
    assert [e["k"] for e in trail.classify_command(command, files)] == expected


def test_a_damaged_or_hostile_trail_is_cleaned():
    assert layer.clean_trail("nope") is None
    assert layer.clean_trail({"steps": [{"k": "rm -rf", "t": "x"}]}) is None
    cleaned = layer.clean_trail({"steps": [{"k": "note", "t": "key sk-ant-api03-" + "a" * 40, "f": "x", "ok": "yes"}],
                                 "outcome": "y" * 5000, "files_read": [{"file": "a/b.py", "finding": 3}]})
    assert "sk-ant-api03" not in json.dumps(cleaned) and cleaned["steps"][0]["f"] == []
    assert cleaned["steps"][0]["ok"] is None and len(cleaned["outcome"]) == 900


@pytest.fixture
def served(tmp_path, project, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    store = Store.open(tmp_path / "p.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {"trading": str(project)}}, store)
    http = app.test_client()
    http.post("/repos", json={"name": "trading", "path": str(project)})
    monkeypatch.setattr(hooks, "_post", lambda url, path, body, *a, **k: http.post(path, json=body).get_json())
    monkeypatch.setattr(hooks, "_out", lambda *a, **k: None)
    yield store, app, http, {"workspace": str(project), "repos": {"trading": "."}, "task": "trading"}
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    store.close()


def test_a_session_end_to_end_reaches_graph_handoff_and_lookup(served, project, tmp_path):
    store, app, http, config = served
    log = tmp_path / "s1.jsonl"
    data = {"session_id": "s1", "transcript_path": str(log), "cwd": str(project)}
    http.post("/api/goals", json={"text": "Peak memory under 40 MB."})
    hooks.session_start(data, config, "claude_code")
    claude_log(log, project)
    (project / "history.py").write_text("def summarise():\n    return 1\n")
    hooks.stop(data, config, "claude_code")
    cp = layer.latest_checkpoint(store, task="trading")
    assert cp["outcome"].startswith("Added history.py") and len(cp["trail"]) == 7
    assert store.con.execute("SELECT count(*) FROM edges WHERE type = 'read' AND dst = 'trading:ledger.py'").fetchone()[0] == 1
    hooks.stop(data, config, "claude_code")  # nothing new: no second read edge, same checkpoint
    assert store.con.execute("SELECT count(*) FROM edges WHERE type = 'read'").fetchone()[0] == 1

    nxt = http.post("/session/start", json={"session_id": "s2", "dev": "d", "task": "trading"}).get_json()["context"]
    assert "Result: Added history.py; it reuses ledger.buy" in nxt and "Reasoning on the way" in nxt
    assert "Last test run: python3 -m pytest -q -> 3 passed (passed)" in nxt
    assert "Already read: trading/ledger.py (ledger.buy already checks" in nxt
    looked = http.get("/graph_lookup?query=history").get_json()["text"]
    assert "Earlier work on these files" in looked and "trading/history.py" in looked

    graph = http.get("/api/runs/current/graph/knowledge").get_json()
    steps = [n for n in graph["nodes"] if n["type"] == "Step"]
    assert "Tested: 3 passed, passed" in [s["label"] for s in steps] and "Read: ledger.py" in [s["label"] for s in steps]
    assert [s["kind"] for s in steps] == ["ask", "note", "read", "note", "edit", "test", "answer"]
    edges = {(e["src"].split(":")[0], e["type"], e["dst"]) for e in graph["edges"]}
    assert ("checkpoint", "read", "file:trading/ledger.py") in edges
    assert "Files: trading/ledger.py" in next(s["detail"] for s in steps if s["kind"] == "read")
    assert any(t == "received" and d.startswith("objective:") for s, t, d in edges)


def test_a_question_only_turn_still_keeps_its_reasoning(served, project, tmp_path):
    store, app, http, config = served
    log = tmp_path / "q.jsonl"
    log.write_text(json.dumps({"type": "user", "message": {"content": "What did we decide about cents?"}}) + "\n" +
                   json.dumps({"type": "assistant", "message": {"content": [
                       {"type": "text", "text": "Amounts are integer cents everywhere."}]}}) + "\n")
    data = {"session_id": "q1", "transcript_path": str(log), "cwd": str(project)}
    hooks.session_start(data, config, "claude_code")
    hooks.stop(data, config, "claude_code")
    assert layer.latest_checkpoint(store, task="trading")["outcome"] == "Amounts are integer cents everywhere."


def test_imported_sections_show_as_documents(served):
    store, app, http, config = served
    graph = http.get("/api/runs/current/graph/knowledge").get_json()
    assert "Reasoning" not in {n["type"] for n in graph["nodes"]}


def test_two_agents_on_one_task_both_hand_over_their_result(served, project, tmp_path):
    store, app, http, config = served
    for sid, tool, text in (("codex:1", "Codex", "load_holdings streams rows now."),
                            ("c2", "Claude Code", "history.py added; 13 tests pass.")):
        http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "trading", "tool": tool})
        http.post("/checkpoint/auto", json={"session_id": sid, "reason": "session end", "changes": [],
                                            "trail": {"steps": [{"k": "answer", "t": text}], "outcome": text}})
    text = http.post("/session/start", json={"session_id": "s3", "dev": "mo", "task": "trading"}).get_json()["context"]
    assert "history.py added" in text and "Codex" in text and "load_holdings streams rows now." in text


def test_zenos_own_files_are_not_counted_as_work(tmp_path):
    work = tmp_path / "w"
    for path in (".agents/skills/zenos/SKILL.md", ".claude/skills/zenos/SKILL.md", "__pycache__/app.cpython-313.pyc", "app.py"):
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("x")
    config = {"workspace": str(work), "repos": {"app": "."}}
    hooks._remember_start(config, "s", {})
    import os, time
    for path in (".agents/skills/zenos/SKILL.md", "__pycache__/app.cpython-313.pyc", "app.py"):
        os.utime(work / path, (time.time() + 5, time.time() + 5))
    assert [c["path"] for c in hooks._local_changes(config, "s")] == ["app.py"]


def test_a_log_is_found_only_by_its_exact_session_id(tmp_path, monkeypatch):
    day = tmp_path / ".codex/sessions/2026/12/22"
    day.mkdir(parents=True)
    (day / "rollout-2026-12-22T11-41-46-01a29d20-dbcd-73d1-942c-e443fe153241.jsonl").write_text("")
    monkeypatch.setenv("ZENOS_AGENT_LOGS_HOME", str(tmp_path))
    assert trail.find_log("codex", "codex:1") is None
    assert trail.find_log("codex", "codex:e443fe153241") is None
    assert trail.find_log("codex", "codex:01a29d20-dbcd-73d1-942c-e443fe153241").endswith("153241.jsonl")


def test_a_model_missing_from_the_price_table_shows_no_cost_and_breaks_nothing(tmp_path):
    from zenos.dashboard import data
    from zenos.meter.transcripts import session_cost
    folder = tmp_path / ".claude/projects/-w"
    folder.mkdir(parents=True)
    row = {"type": "assistant", "sessionId": "u1", "requestId": "r1", "message": {
        "id": "m1", "model": "claude-unknown-9", "usage": {"input_tokens": 10, "output_tokens": 5}}}
    (folder / "u1.jsonl").write_text(json.dumps(row) + "\n")
    with pytest.raises(KeyError):
        session_cost(tmp_path, "u1")  # spending caps stay strict
    loose = session_cost(tmp_path, "u1", strict=False)
    assert loose["unpriced_requests"] == 1 and loose["unpriced_models"] == ["claude-unknown-9"]
    store = Store.open(tmp_path / "p.duckdb", scope="private")
    layer.start_session(store, "u1", dev="d", task="t", workspace=str(tmp_path), base_commits={})
    assert data.savings_summary(store, str(tmp_path), baseline_usd=5.0)["totals"] == {
        "after_usd": None, "unpriced_sessions": 1}
    assert data.run_sessions(store, str(tmp_path))[0]["cost_usd"] is None
    store.close()


def test_a_long_trail_is_drawn_folded_and_keeps_its_question():
    from zenos.dashboard import data
    trail = ([{"k": "ask", "t": "Make it stream", "f": [], "ok": None}] +
             [{"k": "edit", "t": "python3 - <<PY", "f": ["r/a.py"], "ok": True}] * 4 +
             [{"k": "test", "t": f"pytest {i}", "f": [], "ok": True} for i in range(20)])
    drawn = data._drawn_steps(trail)
    assert drawn[0]["t"] == "Make it stream" and len(drawn) == data.GRAPH_STEPS
    busy = (trail[:1] + [{"k": "read", "t": "cat a.py", "f": ["r/a.py"], "ok": True}] +
            [{"k": "run", "t": f"ls {i}", "f": [], "ok": True} for i in range(20)] + trail[1:2])
    assert [s["k"] for s in data._drawn_steps(busy)][:2] == ["ask", "read"]
    assert data._drawn_steps(busy)[-1]["k"] == "edit"
    folded = data._drawn_steps(trail[:6])
    assert [data._step_label(s) for s in folded] == ["Asked: Make it stream", "Changed: a.py ×4", "Tested: passed"]


def test_the_zenos_command_is_a_status_question_not_the_task(project, tmp_path):
    rows = [
        {"type": "user", "message": {"content": "<command-message>zenos</command-message>\n<command-name>/zenos</command-name>\n<command-args>which KPIs?</command-args>"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "zenos status: 1 KPI in force"}]}},
        {"type": "user", "message": {"content": "Add a user profile page"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Added user_profile.py."}]}},
    ]
    log = tmp_path / "z.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s = trail.summary(trail.update({}, str(log), str(project), {"trading": "."})["events"])
    assert [(e["k"], e["t"]) for e in s["steps"]] == [
        ("status", "/zenos which KPIs?"), ("ask", "Add a user profile page"), ("answer", "Added user_profile.py.")]
    assert s["outcome"] == "Added user_profile.py."


def test_a_failure_line_counts_when_the_summary_was_cut_off():
    assert trail._result("test_a ... ok\nFAIL: test_b (t.T.test_b)\n---\n</persisted-output>", False)[0] is False
    assert trail._result("FAILED tests/test_x.py::test_y - assert 1", False)[0] is False
    assert trail._result("Ran 3 tests\n\nOK", False)[0] is True


def test_the_zenos_command_does_not_name_the_session_or_join_the_task(served):
    store, app, http, config = served
    http.post("/api/goals", json={"text": "Peak memory under 40 MB."})
    http.post("/session/start", json={"session_id": "z1", "dev": "mo", "task": "trading", "tool": "Claude Code"})
    reply = http.post("/prompt", json={"session_id": "z1", "prompt": "/zenos which KPIs?"}).get_json()
    assert reply["items"] == []
    assert layer.get_session(store, "z1").get("title") is None
    http.post("/prompt", json={"session_id": "z1", "prompt": "Add a user profile page"})
    assert layer.get_session(store, "z1")["title"] == "Add a user profile page"
    text = http.post("/session/start", json={"session_id": "z2", "dev": "mo", "task": "trading"}).get_json()["context"]
    assert "Add a user profile page" in text and "/zenos" not in text and "Peak memory under 40 MB." in text


def test_a_session_named_by_the_command_before_is_renamed_by_its_trail(served):
    store, app, http, config = served
    http.post("/session/start", json={"session_id": "z3", "dev": "mo", "task": "trading"})
    session = layer.get_session(store, "z3")
    store.update_body([("session:z3", json.dumps({**session, "title": "/zenos which KPIs?"}))])
    http.post("/checkpoint/auto", json={"session_id": "z3", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "status", "t": "/zenos which KPIs?"}, {"k": "ask", "t": "Add a user profile page"}],
        "outcome": ""}})
    assert layer.get_session(store, "z3")["title"] == "Add a user profile page"


def test_the_trail_fills_the_session_path_and_session_end_keeps_it(served, project, tmp_path):
    from zenos.public.pattern import generate_pattern
    store, app, http, config = served
    log = tmp_path / "p1.jsonl"
    data = {"session_id": "p1", "transcript_path": str(log), "cwd": str(project)}
    hooks.session_start(data, config, "claude_code")
    claude_log(log, project)
    (project / "history.py").write_text("def summarise():\n    return 1\n")
    hooks.stop(data, config, "claude_code")  # a turn end: the session is still open
    path = json.loads(store.get_node("path:p1")["body"])
    assert path["step_types"] == ["read", "edit", "run_tests"]
    assert path["files_read"] == ["trading/ledger.py"] and "trading/history.py" in path["files"]
    assert path["test_command"] == "python3 -m pytest -q" and path["resolved"] is True
    assert path["outcome"].startswith("Added history.py") and path["tool"] == "Claude Code"
    assert store.con.execute("SELECT count(*) FROM edges WHERE type = 'task_run' AND dst = 'path:p1'").fetchone()[0] == 1

    hooks.auto_checkpoint(data, config, "session end", tool="claude_code")
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    ended = json.loads(store.get_node("path:p1")["body"])
    assert ended["step_types"] == path["step_types"] and ended["resolved"] is True
    assert ended["test_command"] == "python3 -m pytest -q" and "tests_touched" in ended
    assert store.con.execute("SELECT count(*) FROM edges WHERE type = 'task_run' AND dst = 'path:p1'").fetchone()[0] == 1
    pattern = json.dumps(generate_pattern(store, "path:p1"))
    assert "ledger" not in pattern and "history" not in pattern and "pytest" not in pattern


def test_a_failed_last_run_makes_the_path_unresolved(served):
    store, app, http, config = served
    http.post("/session/start", json={"session_id": "p2", "dev": "mo", "task": "trading"})
    steps = [{"k": "ask", "t": "fix it"}, {"k": "edit", "t": "x", "f": ["trading/a.py"]},
             {"k": "test", "t": "pytest -> 1 failed", "ok": False}, {"k": "edit", "t": "y", "f": ["trading/a.py"]}]
    http.post("/checkpoint/auto", json={"session_id": "p2", "reason": "turn end", "changes": [], "trail": {
        "steps": steps, "outcome": "", "tests": [{"command": "pytest -> 1 failed", "ok": False}]}})
    path = json.loads(store.get_node("path:p2")["body"])
    assert path["step_types"] == ["edit", "run_tests", "fix"]
    assert path["resolved"] is False and path["test_command"] is None


def test_a_side_check_in_a_temporary_folder_does_not_decide_the_result(served):
    store, app, http, config = served
    http.post("/session/start", json={"session_id": "p3", "dev": "mo", "task": "trading"})
    tests = [{"command": "python3 -m unittest -> 36 run", "ok": True},
             {"command": "S=/private/tmp/x && cp a.py $S && python3 -m unittest", "ok": False}]
    http.post("/checkpoint/auto", json={"session_id": "p3", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "ask", "t": "add locking"}] + [{"k": "test", "t": t["command"], "ok": t["ok"]} for t in tests],
        "outcome": "done", "tests": tests}})
    path = json.loads(store.get_node("path:p3")["body"])
    assert path["resolved"] is True and path["test_command"] == "python3 -m unittest"


@pytest.mark.parametrize("shell,expected", [
    ("python3 -m unittest 2>&1 | tail -25 | cut -c1-400", ("python3 -m unittest", "trading")),
    ("python3 -m unittest; git diff --check; git status --short", ("python3 -m unittest", "trading")),
    ("PYTHONPATH=. python3 /tmp/x.py && python3 -m pytest -q tests/ > /dev/null", ("python3 -m pytest -q tests/", "trading")),
    ("cd sub && npm test", ("cd sub && npm test", "trading")),
    ("cd /tmp/copy && python3 -m unittest", (None, None)),
    ("ls", (None, None)),
])
def test_the_test_command_and_its_repo_are_read_from_the_shell_line(project, shell, expected):
    (project / "sub").mkdir()
    assert trail.test_run(shell, trail._Files(str(project), {"trading": "."})) == expected


def test_the_test_command_is_learned_and_offered_to_the_next_sessions(served, project, tmp_path):
    store, app, http, config = served
    log = tmp_path / "t1.jsonl"
    data = {"session_id": "t1", "transcript_path": str(log), "cwd": str(project)}
    hooks.session_start(data, config, "claude_code")
    claude_log(log, project)
    hooks.stop(data, config, "claude_code")
    assert json.loads(store.get_node("path:t1")["body"])["test_commands"] == {"trading": "python3 -m pytest -q"}
    assert layer.learned_test_commands(store) == {
        "trading": {"cmd": "python3 -m pytest -q", "sessions": 1, "learned": True}}

    text = http.post("/session/start", json={"session_id": "t2", "dev": "bob", "task": "trading"}).get_json()["context"]
    assert "- trading: python3 -m pytest -q  (passed in 1 earlier session(s))" in text
    scope = http.post("/prompt", json={"session_id": "t2", "prompt": "change ledger.py buy"}).get_json()["text"]
    assert "[test command, passed in 1 earlier session(s)] trading: python3 -m pytest -q" in scope
    again = http.post("/prompt", json={"session_id": "t2", "prompt": "change ledger.py sell"}).get_json()["text"] or ""
    assert "test command" not in again  # sent once per session


def test_a_test_command_set_by_hand_wins_over_a_learned_one(tmp_path, project):
    store = Store.open(tmp_path / "h.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {"trading": str(project)},
                      "test_commands": {"trading": {"cmd": "make check", "verified": True}}}, store)
    http = app.test_client()
    http.post("/session/start", json={"session_id": "h1", "dev": "mo", "task": "trading"})
    http.post("/checkpoint/auto", json={"session_id": "h1", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "test", "t": "pytest", "ok": True}], "outcome": "",
        "tests": [{"command": "pytest", "ok": True, "run": "pytest", "repo": "trading"}]}})
    text = http.post("/session/start", json={"session_id": "h2", "dev": "mo", "task": "trading"}).get_json()["context"]
    assert "- trading: make check" in text and "- trading: pytest" not in text
    store.close()


@pytest.mark.parametrize("output,ok", [
    ("===== 3 passed in 0.12s =====", True),
    ("FAILED tests/test_a.py::test_b - assert 1 == 2\n==== 1 failed, 2 passed in 0.2s ====", False),
    ("Ran 21 tests in 0.1s\n\nOK", True),
    ("FAIL: test_b (t.T.test_b)\n...", False),
    ("Tests:       1 failed, 3 passed, 4 total", False),               # Jest
    ("Tests:       4 passed, 4 total", True),
    (" Test Files  1 passed (1)\n      Tests  4 passed (4)", True),     # Vitest
    ("  3 passing (20ms)\n  1 failing", False),                         # Mocha
    ("--- FAIL: TestSum (0.00s)\nFAIL\texample.com/m\t0.01s", False),   # Go
    ("ok  \texample.com/m\t0.01s", True),
    ("test result: ok. 3 passed; 0 failed; 0 ignored", True),           # Cargo
    ("test result: FAILED. 2 passed; 1 failed; 0 ignored", False),
    ("Tests run: 5, Failures: 0, Errors: 0, Skipped: 0\nBUILD SUCCESS", True),  # Maven
    ("Tests run: 5, Failures: 1, Errors: 0, Skipped: 0\nBUILD FAILURE", False),
    ("3 tests completed, 1 failed\nBUILD FAILED in 2s", False),          # Gradle
    ("Passed!  - Failed:     0, Passed:     4, Skipped:     0", True),  # .NET
    ("Failed!  - Failed:     1, Passed:     3, Skipped:     0", False),
    ("4 examples, 0 failures", True),                                   # RSpec
    ("4 examples, 1 failure", False),
    ("4 runs, 6 assertions, 1 failures, 0 errors, 0 skips", False),     # Minitest
    ("OK (4 tests, 5 assertions)", True),                               # PHPUnit
    ("FAILURES!\nTests: 4, Assertions: 5, Failures: 1.", False),
    ("Executed 4 tests, with 1 failure (0 unexpected)", False),         # Swift
    ("75% tests passed, 1 tests failed out of 4", False),               # CTest
    ("4 tests, 0 failures", True),                                      # ExUnit
    ("+3 -1: Some tests failed.", False),                               # Dart
    ("ok | 3 passed | 0 failed (20ms)", True),                          # Deno
    ("FAILED | 3 passed | 1 failed (20ms)", False),
])
def test_test_results_are_read_for_every_common_runner(output, ok):
    assert trail._result(output, False)[0] is ok


@pytest.mark.parametrize("command", [
    "npm test", "pnpm run test:unit", "bun test", "deno test -A", "npx vitest run", "go test ./...",
    "cargo test", "cargo nextest run", "./mvnw -q verify", "./gradlew test", "dotnet test", "swift test",
    "ctest --output-on-failure", "bazel test //...", "bundle exec rspec", "vendor/bin/phpunit",
    "mix test", "flutter test", "sbt test", "make check", "python3 -m pytest -q",
])
def test_test_runners_of_every_common_ecosystem_are_recognised(project, command):
    assert [e["k"] for e in trail.classify_command(command, trail._Files(str(project), {"trading": "."}))] == ["test"]
    assert trail.test_run(command, trail._Files(str(project), {"trading": "."}))[1] == "trading"


def test_scripts_that_write_files_count_as_edits_in_any_language(project):
    files = trail._Files(str(project), {"trading": "."})
    for script in ("node - <<'JS'\nrequire('fs').writeFileSync('a.js', s)\nJS",
                   "ruby - <<'RB'\nFile.write('a.rb', s)\nRB",
                   "go run - <<'GO'\nos.WriteFile(\"a.go\", b, 0644)\nGO",
                   "php <<'PHP'\n<?php file_put_contents('a.php', $s);\nPHP"):
        assert trail.classify_command(script, files)[0]["k"] == "edit"


def test_files_of_any_language_are_named_when_they_exist(project):
    for name in ("Main.scala", "app.ex", "main.dart", "init.lua", "build.gradle.kts"):
        (project / name).write_text("x")
    assert trail._Files(str(project), {"trading": "."}).in_text(
        "cat Main.scala app.ex main.dart init.lua build.gradle.kts nothere.scala") == [
        "trading/Main.scala", "trading/app.ex", "trading/main.dart", "trading/init.lua", "trading/build.gradle.kts"]


def test_compiled_output_and_tool_folders_of_any_language_are_not_work(tmp_path):
    (tmp_path / "Main.class").write_bytes(b"\xca\xfe\xba\xbe\0\0")
    (tmp_path / "Main.java").write_text("class Main {}")
    assert hooks._not_work("Main.class", str(tmp_path)) and not hooks._not_work("Main.java", str(tmp_path))
    assert hooks._not_work("web/node_modules/x/index.js") and hooks._not_work(".gradle/7.0/x.bin")
    assert not hooks._not_work("deleted.go", str(tmp_path))


def test_files_are_found_in_any_tool_call_by_what_it_works_on(project):
    config = {"workspace": str(project), "repos": {"trading": "."}}
    touched = hooks._touched_files
    assert touched("Bash", {"command": "cat portfolio.py | head -40"}, config) == (["trading:portfolio.py"], False)
    assert touched("Bash", {"command": "sed -i 's/a/b/' ledger.py && go test ./..."}, config) == (["trading:ledger.py"], True)
    assert touched("Bash", {"command": "cat > notes.txt <<'E'\nsee ledger.py\nE"}, config) == ([], False)
    assert touched("exec", {"input": 'text(await tools.exec_command({cmd:"cat portfolio.py"}))'}, config)[0] == [
        "trading:portfolio.py"]
    patch = "*** Begin Patch\n*** Update File: ledger.py\n@@\n-x\n+y  # see portfolio.py\n*** End Patch"
    assert touched("apply_patch", {"input": patch}, config) == (["trading:ledger.py"], True)
    assert touched("Write", {"file_path": str(project / "a.md"), "content": "see ledger.py"}, config) == ([], False)


def test_by_the_way_tells_the_next_agent_about_earlier_work_on_a_file_once(served, project, tmp_path):
    store, app, http, config = served
    for args in (["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "start"]):
        subprocess.run(["git"] + args, cwd=project, check=True)
    log = tmp_path / "w1.jsonl"
    data = {"session_id": "w1", "transcript_path": str(log), "cwd": str(project)}
    hooks.session_start(data, config, "claude_code")
    claude_log(log, project)
    hooks.stop(data, config, "claude_code")  # still open

    http.post("/session/start", json={"session_id": "w2", "dev": "bob", "task": "trading", "tool": "Codex"})
    told = http.post("/posttool", json={"session_id": "w2", "file_ids": ["trading:ledger.py"],
                                        "tool_name": "exec"}).get_json()["text"]
    assert "By the way - earlier work: Claude Code" in told
    assert "still working on it now; read trading/ledger.py without changing it." in told
    assert "Steps: read -> edit -> run_tests." in told
    assert "Last test run: python3 -m pytest -q (passed)." in told
    assert "Noted on reading trading/ledger.py: ledger.buy already checks quantities" in told
    again = http.post("/posttool", json={"session_id": "w2", "file_ids": ["trading:ledger.py"],
                                         "tool_name": "exec"}).get_json()["text"] or ""
    assert "By the way" not in again
    mine = http.post("/posttool", json={"session_id": "w1", "file_ids": ["trading:ledger.py"],
                                        "tool_name": "Read"}).get_json()["text"] or ""
    assert "By the way" not in mine  # never told about its own work

    http.post("/session/start", json={"session_id": "w3", "dev": "eve", "task": "trading"})
    before = http.post("/prompt", json={"session_id": "w3", "prompt": "change buy in ledger.py"}).get_json()["text"]
    assert "read trading/ledger.py without changing it" in before
    session = layer.get_session(store, "w3")
    assert "btw:trading/ledger.py" in session["injected"]


def test_a_session_that_changed_the_file_comes_before_one_that_only_read_it(served):
    store, app, http, config = served
    for sid, steps in (("c1", [{"k": "edit", "t": "edit ledger.py", "f": ["trading/ledger.py"], "w": True},
                               {"k": "edit", "t": "cp portfolio.py /tmp/x", "f": ["trading/portfolio.py"]}]),
                       ("r1", [{"k": "read", "t": "cat ledger.py", "f": ["trading/ledger.py"]}])):
        http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "trading"})
        http.post("/checkpoint/auto", json={"session_id": sid, "reason": "turn end", "changes": [], "trail": {
            "steps": [{"k": "ask", "t": f"work {sid}"}] + steps, "outcome": f"done {sid}",
            "files_read": [{"file": "trading/ledger.py", "finding": ""}] if sid == "r1" else []}})
    work = layer.earlier_work(store, "trading/ledger.py", "new")
    assert work["session_id"] == "c1" and work["changed"]
    assert json.loads(store.get_node("path:c1")["body"])["files"] == ["trading/ledger.py"]  # not the copy
    text = layer.by_the_way_text([work, {**work, "file": "trading/portfolio.py", "changed": False}])
    assert text.count("By the way") == 1 and text.count("Steps:") == 1
    assert "changed trading/ledger.py; read trading/portfolio.py without changing it" in text


def _git(folder, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=folder, check=True,
                   capture_output=True)


def test_changes_in_a_git_worktree_are_seen(tmp_path):
    from zenos.connect import config as config_mod
    from zenos.work import git_changes
    main = tmp_path / "main"
    main.mkdir()
    (main / "app.go").write_text("package main\n")
    _git(main, "init", "-q")
    _git(main, "add", ".")
    _git(main, "commit", "-qm", "start")
    _git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    (tmp_path / "wt" / "app.go").write_text("package main\n\nfunc main() {}\n")
    dirs = config_mod.repo_dirs({"workspace": str(tmp_path / "wt"), "repos": {"app": "."}})
    assert list(dirs) == ["app"]
    changes = git_changes.changes_since(dirs, {"app": git_changes.head_commit(str(main))})
    assert [(c["path"], c["change"]) for c in changes] == [("app.go", "modified")]  # file level for Go


def test_function_level_changes_for_typescript_like_python(tmp_path):
    from zenos.work import git_changes
    repo = tmp_path / "web"
    repo.mkdir()
    (repo / "cart.ts").write_text(
        "export function total(items: number[]) { return items.length; }\n"
        "export const tax = (n: number) => n * 0.2;\n"
        "class Cart {\n  add(x: number) { return x; }\n  remove(x: number) { return x; }\n}\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "start")
    (repo / "cart.ts").write_text(
        "export function total(items: number[]) { return items.reduce((a, b) => a + b, 0); }\n"
        "export const tax = (n: number) => n * 0.2;\n"
        "class Cart {\n  add(x: number) { return x; }\n  clear() { return 0; }\n}\n")
    changes = git_changes.changes_since({"web": str(repo)}, {"web": "HEAD"})
    symbols = {(c["symbol"], c["change"]) for c in changes if c["symbol"]}
    assert symbols == {("total", "modified"), ("Cart.clear", "added"), ("Cart.remove", "removed")}


# ---- PLAN.md section 14, part 4: was each "by the way" used? ---------------------------------

def _earlier_session(served, project, tmp_path):
    store, app, http, config = served
    for args in (["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "start"]):
        subprocess.run(["git"] + args, cwd=project, check=True)
    log = tmp_path / "w1.jsonl"
    data = {"session_id": "w1", "transcript_path": str(log), "cwd": str(project)}
    hooks.session_start(data, config, "claude_code")
    claude_log(log, project)
    hooks.stop(data, config, "claude_code")


def _call(config, project, sid, tool, tool_input):
    hooks.post_tool_use({"session_id": sid, "tool_name": tool, "tool_input": tool_input, "cwd": str(project)},
                        config, "claude_code")


def _hints(store, sid):
    return layer.get_session(store, sid).get("hints") or []


def test_a_hint_is_used_when_the_agent_changes_the_file_and_runs_the_given_tests(served, project, tmp_path):
    store, app, http, config = served
    _earlier_session(served, project, tmp_path)
    http.post("/session/start", json={"session_id": "u1", "dev": "bob", "task": "trading", "tool": "Codex"})
    _call(config, project, "u1", "Bash", {"command": "cat ledger.py"})  # brings the hint
    [hint] = _hints(store, "u1")
    assert hint["files"] == ["trading/ledger.py"] and hint["where"] == "tool" and hint["status"] == "watching"
    assert hint["test_command"] == "python3 -m pytest -q" and hint["from_session"] == "w1"
    _call(config, project, "u1", "Edit", {"file_path": str(project / "ledger.py")})
    assert _hints(store, "u1")[0]["status"] == "watching"  # the test command not used yet
    _call(config, project, "u1", "Bash", {"command": "python3 -m pytest -q -k buy 2>&1 | tail -3"})
    hint = _hints(store, "u1")[0]
    assert hint["status"] == "used"
    assert [s["text"] for s in hint["signs"]] == ["changed a file it was told about", "ran the test command it was given"]


def test_a_hint_is_not_used_when_the_agent_reads_the_file_again_or_looks_for_tests(served, project, tmp_path):
    store, app, http, config = served
    _earlier_session(served, project, tmp_path)
    http.post("/session/start", json={"session_id": "n1", "dev": "eve", "task": "trading"})
    http.post("/prompt", json={"session_id": "n1", "prompt": "change buy in ledger.py"})
    assert _hints(store, "n1")[0]["where"] == "prompt"
    _call(config, project, "n1", "Bash", {"command": "sed -n 1,40p ledger.py"})
    _call(config, project, "n1", "Bash", {"command": "sed -n 41,80p ledger.py"})  # reading on: one read
    assert _hints(store, "n1")[0]["status"] == "watching"
    _call(config, project, "n1", "Bash", {"command": "cat portfolio.py"})
    _call(config, project, "n1", "Read", {"file_path": str(project / "ledger.py")})  # back again, unchanged
    hint = _hints(store, "n1")[0]
    assert hint["status"] == "ignored"
    assert hint["signs"] == [{"good": False, "text": "read ledger.py again without changing it"}]

    http.post("/session/start", json={"session_id": "n2", "dev": "eve", "task": "trading"})
    http.post("/prompt", json={"session_id": "n2", "prompt": "change buy in ledger.py"})
    _call(config, project, "n2", "Grep", {"pattern": "def test_", "path": str(project)})
    assert _hints(store, "n2")[0]["signs"] == [{"good": False, "text": "looked for how to run the tests anyway"}]


def test_a_hint_with_no_sign_is_closed_at_session_end_and_counted(served, project, tmp_path):
    store, app, http, config = served
    _earlier_session(served, project, tmp_path)
    http.post("/session/start", json={"session_id": "q1", "dev": "eve", "task": "trading"})
    http.post("/prompt", json={"session_id": "q1", "prompt": "change buy in ledger.py"})
    _call(config, project, "q1", "Bash", {"command": "ls"})
    http.post("/checkpoint/auto", json={"session_id": "q1", "reason": "session end", "changes": []})
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    assert _hints(store, "q1")[0]["status"] == "no sign"
    overview = http.get("/api/runs/current/overview").get_json()
    q1 = next(s for s in overview["sessions"] if s["id"] == "q1")
    assert q1["details"]["hint_counts"]["no sign"] == 1 and q1["details"]["hints"][0]["files"] == ["trading/ledger.py"]
    assert overview["hint_counts"]["given"] >= 1


def test_hint_rules_across_languages():
    from zenos.work import hints
    work = {"session_id": "e", "test_command": "cd web && npm test"}
    h = hints.new_hint(["web/cart.ts"], work, "prompt")
    hints.observe(h, {"files": [], "kinds": ["run"], "test": "npm test -- cart", "looks_for_tests": False})
    hints.observe(h, {"files": ["web/cart.ts"], "edited": True, "kinds": ["edit"]})
    assert h["status"] == "used"
    h = hints.new_hint(["svc/main.go"], {"test_command": "go test ./..."}, "prompt")
    hints.observe(h, {"files": [], "kinds": ["test"], "test": "make check"})
    assert h["status"] == "ignored" and h["signs"][0]["text"].startswith("ran its own test command instead")
    h = hints.new_hint(["lib/a.rb"], {}, "prompt")  # no test command given: the file alone decides
    for _ in range(hints.WINDOW):
        hints.observe(h, {"files": [], "kinds": ["run"]})
    assert h["status"] == "no sign" and h["calls"] == hints.WINDOW
    assert all(hints.is_test_setup_file(f) for f in ("web/package.json", "svc/go.mod", "app/pom.xml", "x/Cargo.toml",
                                                     "api/Api.csproj", "r/.github/workflows/ci.yml", "e/mix.exs"))
    assert not hints.is_test_setup_file("web/cart.ts")
    assert hints.looks_for_tests("search", "rg -n describe\\( --glob '*.spec.ts'", [])
    assert not hints.looks_for_tests("search", "rg -n load_holdings", [])


def test_the_hook_sends_only_the_kind_of_each_call(served, project):
    store, app, http, config = served
    (project / "pyproject.toml").write_text("[project]\n")
    step = hooks._call_step("Bash", {"command": "cat pyproject.toml"}, config, str(project), ["trading:pyproject.toml"], False)
    assert step == {"kinds": ["read"], "test": None, "looks_for_tests": True}
    step = hooks._call_step("Bash", {"command": "export TOKEN=abc && python3 -m pytest -q"}, config, str(project), [], False)
    assert step["kinds"] == ["test"] and step["test"] == "python3 -m pytest -q"  # the command, not the rest
    assert hooks._call_step("Edit", {"file_path": "x"}, config, str(project), [], True)["kinds"] == ["edit"]


def test_one_block_is_one_hint_and_every_watched_hint_is_checked():
    from zenos.work import hints
    one = hints.new_hint(["t/portfolio.py", "t/test_portfolio.py"], {"test_command": "python3 -m unittest"}, "prompt")
    two = hints.new_hint(["t/ledger.py"], {"test_command": "python3 -m unittest"}, "prompt")
    for step in ({"files": ["t/portfolio.py"]}, {"files": ["t/ledger.py"]}, {"files": ["t/portfolio.py"]}):
        for h in (one, two):
            hints.observe(h, step)
    assert one["status"] == "ignored" and one["signs"][0]["text"] == "read portfolio.py again without changing it"
    assert two["status"] == "watching" and two["calls"] == 3


def _git_project(project):
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "add", "."], check=True)
    subprocess.run(["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start"],
                   check=True)


def _bash(log, call_id, command, output="", is_error=False):
    with open(log, "a") as f:
        f.write(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}]}}) + "\n")
        f.write(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": output, "is_error": is_error}]}}) + "\n")


def test_an_edit_is_what_a_command_really_changed_on_disk(project, tmp_path):
    from zenos.work import git_changes
    _git_project(project)
    log, repos = tmp_path / "s.jsonl", {"trading": "."}
    state = trail.update({}, str(log), str(project), repos, disk=git_changes.snapshot({"trading": str(project)}))

    # a command whose words look like no edit at all, yet it changed a file
    _bash(log, "a", "make fmt")
    (project / "ledger.py").write_text("x = 2\n")
    trail.update(state, str(log), str(project), repos, disk=git_changes.snapshot({"trading": str(project)}))
    assert [(e["k"], e["f"]) for e in state["events"]] == [("edit", ["trading/ledger.py"]), ("run", [])]

    # words that look like an edit (a redirect) that changed nothing in the repos
    _bash(log, "b", "echo hi > /dev/null; cp ledger.py /tmp/elsewhere.py")
    trail.update(state, str(log), str(project), repos, disk=git_changes.snapshot({"trading": str(project)}))
    assert [e["k"] for e in state["events"][2:]] == ["run"]

    # no git checkout to compare: the words stay, marked as a guess
    guessed = trail.classify_command("sed -i s/1/2/ ledger.py", trail._Files(str(project), repos))
    assert guessed[0]["k"] == "edit" and guessed[0]["g"]
    assert git_changes.snapshot({"x": str(tmp_path / "not_git")}) is None


def test_a_test_run_is_the_projects_own_test_command_whatever_its_name(project):
    files = trail._Files(str(project), {"trading": "."})
    own = ["cd trading && ./scripts/check.sh --fast <test id>"]
    events = trail.classify_command("cd trading && ./scripts/check.sh --fast ledger", files, own)
    assert [e["k"] for e in events] == ["test"] and not events[0].get("g")
    assert [e["k"] for e in trail.classify_command("./scripts/other.sh", files, own)] == ["run"]
    # the same runner from another interpreter path or version is the same command
    own = [".venv/bin/python3.13 -m pytest -q <test file or test id>"]
    assert not trail.classify_command("python -m pytest tests/test_x.py", files, own)[0].get("g")
    # with no project command known, a common runner's name is only a guess, and marked so
    assert trail.classify_command("python -m pytest", files)[0]["g"] is True
