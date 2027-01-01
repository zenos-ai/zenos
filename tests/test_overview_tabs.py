"""The dashboard's friendly overview (2026-12-23): Objectives & KPIs with the agents they
reached, agents with their latest sessions, and live now - with the improvement details kept
under each session, not dropped."""
import datetime as dt
import json

from zenos.connect.server import create_app
from zenos.dashboard import data as dashboard_data
from zenos.manage import goals
from zenos.store.schema import Store
from zenos.work import layer


def _app(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    return create_app({"org": "acme", "repos": {}}, store), store


def test_overview_links_goals_to_agents_and_keeps_the_details(tmp_path):
    app, store = _app(tmp_path)
    client = app.test_client()
    first = goals.add_goal(store, "Objective", "Every public function has a test")
    goals.add_goal(store, "Objective", "Cover the ledger")
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": "ws",
                                        "tool": "claude_code"})
    client.post("/prompt", json={"session_id": "s1", "prompt": "add history to the ledger"})
    client.post("/posttool", json={"session_id": "s1", "tool_name": "Edit", "file_id": "acme:ledger.py"})
    client.post("/checkpoint/auto", json={"session_id": "s1", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "ask", "t": "add history to the ledger", "f": [], "ok": None},
                  {"k": "edit", "t": "edit ledger.py", "f": ["acme/ledger.py"], "ok": None, "w": True},
                  {"k": "test", "t": "pytest -q -> 3 passed", "f": [], "ok": True}],
        "outcome": "History added; tests pass.",
        "tests": [{"command": "pytest -q -> 3 passed", "ok": True, "run": "pytest -q", "repo": "acme"}]}})

    body = client.get("/api/runs/current/overview").get_json()
    assert [g["type"] for g in body["goals"]] == ["Objective", "Objective"]
    assert body["goals"][0]["id"] == first and body["goals"][1]["parent"] is None
    assert all("s1" in g["sessions"] for g in body["goals"])  # both reached the agent
    assert body["agents"] == [{"tool": body["sessions"][0]["tool"], "sessions": ["s1"]}]

    s = body["sessions"][0]
    assert s["status"] == "working" and s["title"] == "add history to the ledger"
    assert s["outcome"] == "History added; tests pass."
    assert s["test"] == {"command": "pytest -q", "ok": True}
    assert s["files_changed"] == ["acme/ledger.py"]
    # live: the request, the edit and the turn end, newest last, in plain words
    assert [e["text"] for e in s["events"]] == ["Got a request: add history to the ledger",
                                                 "Changed ledger.py", "Finished a turn"]
    # the improvement details are all there, for the fold
    d = s["details"]
    assert [step["kind"] for step in d["steps"]] == ["ask", "edit", "test"]
    assert d["how"] == ["edit", "run_tests"] and d["test_command"] == "pytest -q"
    assert d["checkpoints"] and d["hints_given"] == 0
    store.close()


def test_a_quiet_or_ended_session_is_not_live(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    layer.start_session(store, "old", "bob", None, "ws", {})
    layer.start_session(store, "done", "bob", None, "ws", {})
    layer.end_session(store, "done")
    later = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=2)
    body = dashboard_data.agent_overview(store, {}, now=later)
    assert {s["id"]: s["status"] for s in body["sessions"]} == {"old": "open", "done": "finished"}
    # a recent action makes the open one live again; the ended one stays finished
    recent = {"old": [{"at": later.isoformat(), "kind": "tool", "text": "Ran a command", "files": []}],
              "done": [{"at": later.isoformat(), "kind": "tool", "text": "Ran a command", "files": []}]}
    body = dashboard_data.agent_overview(store, recent, now=later)
    assert {s["id"]: s["status"] for s in body["sessions"]} == {"old": "working", "done": "finished"}
    store.close()


def test_two_working_sessions_on_one_file_are_shown(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    layer.start_session(store, "a", "x", None, "ws", {})
    layer.start_session(store, "b", "y", None, "ws", {})
    at = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat()
    live = {sid: [{"at": at, "kind": "tool", "text": "Changed app.go", "files": ["web/app.go"]}] for sid in "ab"}
    body = dashboard_data.agent_overview(store, live)
    assert [o["file"] for o in body["overlaps"]] == ["web/app.go"]
    assert set(body["overlaps"][0]["sessions"]) == {"a", "b"}
    store.close()


def test_live_actions_never_carry_a_secret_and_stay_short(tmp_path):
    app, store = _app(tmp_path)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "s1", "dev": "alice", "workspace": "ws"})
    client.post("/prompt", json={"session_id": "s1", "prompt": "use key sk-ant-api03-" + "A" * 40 + " " + "x" * 400})
    for _ in range(30):
        client.post("/posttool", json={"session_id": "s1", "tool_name": "Bash"})
    events = client.get("/api/runs/current/overview").get_json()["sessions"][0]["events"]
    assert len(events) == 12 and all(e["text"] == "Ran a command" for e in events)
    live = app.extensions["zenos_live_events"]["s1"]
    assert len(live) == 20  # kept short in memory too
    first = json.dumps(live)
    assert "sk-ant-api03" not in first
    store.close()


def test_overview_of_an_unknown_run_is_an_error(tmp_path):
    app, store = _app(tmp_path)
    assert app.test_client().get("/api/runs/nope/overview").status_code == 404
    store.close()


def test_the_page_has_the_four_tabs_and_keeps_every_earlier_section(tmp_path):
    app, store = _app(tmp_path)
    html = app.test_client().get("/").get_data(as_text=True)
    for tab in ("tab-goals", "tab-agents", "tab-live", "tab-graph"):
        assert f'id="{tab}"' in html
    for kept in ("latest-sessions", "latest-breakpoints", "graph-svg", "goal-form", "goal-list", "chat-log",
                 "sketchpad-list", "document-import-form"):
        assert f'id="{kept}"' in html
    script = app.test_client().get("/static/overview.js").get_data(as_text=True)
    for graph in ("goalsGraph", "agentsGraph", "liveGraph", "view-switch"):  # each tab: graph first, list on switch
        assert graph in script
    assert 'href="/static/brand/favicon.svg"' in html
    store.close()


def test_one_agent_whatever_spelling_its_hook_sent(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    layer.start_session(store, "a", "x", None, "ws", {}, tool="codex")
    layer.start_session(store, "b", "x", None, "ws", {}, tool="Codex")
    body = dashboard_data.agent_overview(store, {})
    assert [a["tool"] for a in body["agents"]] == ["Codex"]
    store.close()


def test_overview_shows_the_team_board_with_replies_and_colliding_claims(tmp_path):
    """PLAN.md section 16, part 6."""
    app, store = _app(tmp_path)
    client = app.test_client()
    for sid, tool in (("a", "Codex"), ("b", "Claude Code")):
        client.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "t", "tool": tool})
    claim_a = client.post("/board/write", json={"session_id": "a", "kind": "CLAIM", "text": "stream rows",
                                                "files": ["acme/ledger.py"]}).get_json()["id"]
    store.con.execute("UPDATE nodes SET created_at = created_at - INTERVAL 3 HOUR WHERE id = ?", [claim_a])  # no longer holds
    claim_b = client.post("/board/write", json={"session_id": "b", "kind": "CLAIM", "text": "rework acme",
                                                "files": ["acme/"]}).get_json()["id"]
    asked = client.post("/board/write", json={"session_id": "a", "kind": "QUESTION", "text": "keep the order?",
                                              "files": ["acme/ledger.py"]}).get_json()["id"]
    client.post("/board/write", json={"session_id": "b", "kind": "REPLY", "text": "yes", "reply_to": asked})
    board = dashboard_data.agent_overview(store, {})["board"]
    assert board["team_mode"] is False
    assert board["counts"] == {"CLAIM": 2, "QUESTION": 1, "REPLY": 1}
    [collision] = board["collisions"]
    assert sorted(collision["claims"]) == sorted([claim_a, claim_b]) and collision["files"] == ["acme/"]
    question = next(n for n in board["notes"] if n["id"] == asked)
    assert question["to"] == ["b"] and [r["text"] for r in question["replies"]] == ["yes"]
    layer.end_session(store, "a")  # a closed claim leaves the board view
    board = dashboard_data.agent_overview(store, {})["board"]
    assert [n["id"] for n in board["notes"] if n["kind"] == "CLAIM"] == [claim_b] and board["collisions"] == []
