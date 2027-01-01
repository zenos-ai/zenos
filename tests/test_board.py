"""The team's shared board in the graph (PLAN.md section 16, parts 1-3)."""
import json

import pytest

from zenos.connect import mcp_server
from zenos.connect.server import create_app
from zenos.store.schema import Store, StoreError
from zenos.work import board, layer


@pytest.fixture
def team(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {}}, store)
    http = app.test_client()
    for sid, tool in (("a", "Codex"), ("b", "Claude Code")):
        http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "trading", "tool": tool})
    yield store, app, http
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    store.close()


def write(http, sid, kind, text, **kw):
    return http.post("/board/write", json={"session_id": sid, "kind": kind, "text": text, **kw}).get_json()


def tool(http, sid, files=(), edited=False, name="Bash", **kw):
    return http.post("/posttool", json={"session_id": sid, "tool_name": name, "file_ids": list(files),
                                        "edited": edited, **kw}).get_json()["text"] or ""


def test_notes_are_findings_in_the_private_part_linked_to_session_and_files(team):
    store, app, http = team
    store.insert_nodes([{"id": "trading:ledger.py", "part": "private", "type": "CodeEntity", "title": "ledger.py",
                         "body": "{}", "source": "code"}])
    out = write(http, "a", "fail", "buy() with a float quantity: rounding breaks the totals " + "x" * 200,
                detail="tried Decimal quantize in buy(); totals still off by one cent",
                files=["trading:ledger.py", "./trading/ledger.py"])
    assert out["text"].startswith("Noted as FAIL")
    node = store.get_node(out["id"])
    body = json.loads(node["body"])
    assert node["type"] == "Finding" and node["part"] == "private"
    assert body["kind"] == "FAIL" and len(body["text"]) == 100 and body["files"] == ["trading/ledger.py"]
    assert body["tool"] == "Codex" and body["task"] == "trading"
    edges = set(store.con.execute("SELECT src, type, dst FROM edges WHERE src = ? OR dst = ?", [out["id"], out["id"]]).fetchall())
    assert edges == {("session:a", "noted", out["id"]), (out["id"], "about", "trading:ledger.py")}
    assert http.post("/board/write", json={"session_id": "a", "kind": "Knowledge", "text": "x"}).status_code == 400
    secret = write(http, "a", "FACT", "the key is sk-ant-api03-" + "A" * 40)
    assert "sk-ant-api03" not in store.get_node(secret["id"])["body"]
    with pytest.raises(StoreError):  # private nodes never leave the private part
        board.write(Store.open(":memory:", scope="public"), None, "FACT", "x")


def test_read_grep_and_unfold(team):
    store, app, http = team
    write(http, "a", "FACT", "portfolio values are in cents", files=["trading/portfolio.py"])
    write(http, "b", "OBSERVED", "load_holdings reads the whole file at once")
    out = write(http, "b", "PATCH_SUMMARY", "files=portfolio.py | idea=stream rows | evidence=36 passed",
                detail="long story")
    text = http.get("/board/read").get_json()["text"]
    assert text.index("PATCH_SUMMARY") < text.index("OBSERVED") < text.index("FACT")  # newest first
    assert "board_unfold " + out["id"] in text
    assert [n["kind"] for n in http.get("/board/grep?query=cents%26portfolio,whole%26file").get_json()["notes"]] == [
        "OBSERVED", "FACT"]
    assert http.get("/board/grep?query=cents%26nothing").get_json()["notes"] == []
    assert "long story" in http.get("/board/unfold?id=" + out["id"]).get_json()["text"]
    assert http.get("/board/read?kinds=FACT").get_json()["notes"][0]["kind"] == "FACT"


def test_a_note_is_credited_to_the_session_that_wrote_it(team):
    store, app, http = team
    # the MCP call carries no session: the server guesses the developer's latest open session (b)
    out = http.post("/board/write", json={"dev": "mo", "kind": "FAIL", "text": "pandas is not installed"}).get_json()
    assert json.loads(store.get_node(out["id"])["body"])["session_id"] == "b"
    # the hook of the call that wrote it says it was a
    tool(http, "a", name="mcp__zenos__board_write", board_text="pandas is not installed")
    body = json.loads(store.get_node(out["id"])["body"])
    assert body["session_id"] == "a" and body["tool"] == "Codex"
    assert store.con.execute("SELECT src FROM edges WHERE type = 'noted' AND dst = ?", [out["id"]]).fetchall() == [("session:a",)]


def test_a_fail_reaches_the_peer_at_its_next_call_on_that_file_once(team):
    store, app, http = team
    write(http, "a", "FAIL", "csv.DictReader is too slow for 200k rows", files=["trading/portfolio.py"])
    assert "csv.DictReader" not in tool(http, "a", ["trading:portfolio.py"])  # never its own note
    told = tool(http, "b", ["trading:portfolio.py"])
    # in the handoff on that file, before anything else (Mo, 2026-12-28)
    assert told.startswith("Before you work on trading/portfolio.py") and "Failed: csv.DictReader is too slow" in told
    assert "Codex" in told
    assert "csv.DictReader" not in tool(http, "b", ["trading:portfolio.py"])  # once
    # a later session gets it at its start, and facts of the task at a prompt
    write(http, "a", "FACT", "holdings are sorted by symbol")
    http.post("/session/start", json={"session_id": "c", "dev": "eve", "task": "trading", "tool": "Codex"})
    context = http.post("/session/start", json={"session_id": "c2", "dev": "eve", "task": "trading"}).get_json()["context"]
    assert "Team notes" in context and "[FAIL] csv.DictReader" in context and "[FACT] holdings are sorted" in context
    # a fact on another file is not pushed mid-turn (only failures and claims are), but at a prompt
    write(http, "a", "FACT", "ledger amounts are signed", files=["trading/ledger.py"])
    assert "ledger amounts" not in tool(http, "b", ["trading:portfolio.py"])
    assert "ledger amounts" in (http.post("/prompt", json={"session_id": "b", "prompt": "ok"}).get_json()["text"] or "")


def test_the_first_claim_wins_and_a_claim_closes_at_session_end(team):
    """PLAN.md section 17, step 1: no collision to negotiate - an overlapping claim is refused."""
    store, app, http = team
    first = write(http, "a", "CLAIM", "streaming load_holdings", files=["trading/portfolio.py"])
    assert first["text"].startswith("Noted as CLAIM")
    refused = write(http, "b", "CLAIM", "rework the trading package", files=["trading/"])
    assert refused["refused"] and "Not claimed - taken: Codex" in refused["text"] and "streaming load_holdings" in refused["text"]
    assert len(board.open_claims(store)) == 1  # nothing stored
    # a third session changing a claimed file without a claim of its own is told, once per claim
    http.post("/session/start", json={"session_id": "c", "dev": "eve", "task": "trading", "tool": "Codex"})
    careful = tool(http, "c", ["trading:portfolio.py"], edited=True)
    assert careful.count("Careful:") == 1 and "streaming load_holdings" in careful
    assert "Careful" not in tool(http, "c", ["trading:portfolio.py"], edited=True)
    # a claim older than two hours no longer holds the files
    store.con.execute("UPDATE nodes SET created_at = created_at - INTERVAL 3 HOUR WHERE id = ?", [first["id"]])
    assert write(http, "b", "CLAIM", "rework the trading package", files=["trading/"])["text"].startswith("Noted")
    # the claim ends with the session
    layer.end_session(store, "a")
    assert [c["session_id"] for c in board.open_claims(store)] == ["b"]
    assert not json.loads(store.get_node(first["id"])["body"])["open"]


def test_a_claim_on_files_another_session_works_on_now_is_a_heads_up(team):
    store, app, http = team
    tool(http, "b", ["trading:ledger.py"], edited=True)
    out = write(http, "a", "CLAIM", "fix rounding in ledger", files=["trading/ledger.py"])
    assert "Heads-up: Claude Code is working on trading/ledger.py right now." in out["text"]
    assert "Heads-up: Codex" in tool(http, "b")


def test_patch_summary_closes_claims_and_one_is_drafted_at_session_end(team):
    store, app, http = team
    write(http, "a", "CLAIM", "streaming", files=["trading/portfolio.py"])
    write(http, "a", "PATCH_SUMMARY", "files=portfolio.py | idea=stream | evidence=tests pass", files=["trading/portfolio.py"])
    assert board.open_claims(store) == []
    # b writes none: its session end drafts one from what it changed, its result and its tests
    write(http, "b", "CLAIM", "history page")
    http.post("/checkpoint/auto", json={"session_id": "b", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "ask", "t": "history page"}, {"k": "edit", "t": "edit history.py", "f": ["trading/history.py"], "w": True},
                  {"k": "test", "t": "python3 -m unittest -> 13 passed", "ok": True}],
        "outcome": "Added **history.py**; all 13 tests pass.",
        "tests": [{"command": "python3 -m unittest -> 13 passed", "ok": True, "run": "python3 -m unittest", "repo": "trading"}]}})
    http.post("/checkpoint/auto", json={"session_id": "b", "reason": "session end", "changes": []})
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    [auto] = [n for n in board.read(store, kinds=["PATCH_SUMMARY"]) if n["session_id"] == "b"]
    assert auto["auto"] and auto["files"] == ["trading/history.py"]
    assert auto["text"] == "files=history.py | idea=Added history.py; all 13 tests pass. | evidence=python3 -m unittest passed"
    assert board.open_claims(store) == []


def test_the_mcp_tools_reach_the_board(team, monkeypatch):
    store, app, http = team
    names = [t["name"] for t in mcp_server.TOOLS]
    assert {"board_write", "board_read", "board_grep", "board_unfold"} <= set(names)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "b")
    monkeypatch.setattr(mcp_server.client, "post", lambda url, path, body, config, **k: http.post(path, json=body).get_json())
    monkeypatch.setattr(mcp_server.client, "get", lambda url, path, config, params=None, **k: http.get(path, query_string=params).get_json())
    monkeypatch.setattr(mcp_server.git_changes, "developer", lambda *a, **k: "mo")
    config = {"workspace": "/nowhere", "repos": {}}
    call = lambda name, args: mcp_server.handle(config, {"method": "tools/call", "params": {"name": name, "arguments": args}})
    out = call("board_write", {"kind": "CLAIM", "text": "history page", "files": ["trading/history.py"]})
    assert out["content"][0]["text"].startswith("Noted as CLAIM")
    assert board.read(store)[0]["session_id"] == "b"  # from Claude Code's own session id
    assert "[CLAIM] history page" in call("board_read", {})["content"][0]["text"]
    assert "history page" in call("board_grep", {"query": "history"})["content"][0]["text"]
    bad = call("board_write", {"kind": "TODO", "text": "x"})
    assert "kind must be one of" in bad["content"][0]["text"]


# ---- part 4: agents talk through the graph, no direct messages -------------------------------

def test_a_question_goes_to_whoever_claimed_its_files_and_the_reply_comes_back(team):
    store, app, http = team
    http.post("/session/start", json={"session_id": "c", "dev": "eve", "task": "trading", "tool": "Codex"})
    write(http, "b", "CLAIM", "streaming load_holdings", files=["trading/portfolio.py"])
    asked = write(http, "a", "QUESTION", "does load_holdings keep the input order?", files=["trading/portfolio.py"])
    assert "It reaches Claude Code" in asked["text"]
    note = json.loads(store.get_node(asked["id"])["body"])
    assert note["to"] == ["b"]  # the graph routed it: b claimed the file, c did not
    assert store.con.execute("SELECT dst FROM edges WHERE type = 'addressed_to' AND src = ?", [asked["id"]]).fetchall() == [("session:b",)]
    told = tool(http, "b")  # at its next step, whatever file it is on
    assert "[QUESTION] does load_holdings keep the input order?" in told and "asked of you" in told
    assert f"reply_to={asked['id']}" in told
    assert "input order" not in tool(http, "c")  # c works elsewhere: only at a prompt or start, if at all
    replied = write(http, "b", "REPLY", "yes, rows come out in file order", reply_to=asked["id"])
    body = json.loads(store.get_node(replied["id"])["body"])
    assert body["to"] == ["a"] and body["files"] == ["trading/portfolio.py"]
    back = tool(http, "a")
    assert "[REPLY] yes, rows come out in file order" in back and f"reply to {asked['id']}" in back
    thread = http.get("/board/unfold?id=" + asked["id"]).get_json()
    assert [r["text"] for r in thread["replies"]] == ["yes, rows come out in file order"]
    assert http.post("/board/write", json={"session_id": "b", "kind": "REPLY", "text": "x"}).status_code == 400


def test_a_question_nobody_works_on_goes_to_the_open_sessions_of_the_task(team):
    store, app, http = team
    asked = write(http, "a", "QUESTION", "which python version do we target?")
    assert json.loads(store.get_node(asked["id"])["body"])["to"] == ["b"]
    layer.end_session(store, "b")
    alone = write(http, "a", "QUESTION", "anyone on the history page?")
    assert "No other session is open" in alone["text"]
    assert "to" not in json.loads(store.get_node(alone["id"])["body"])


def test_a_question_skips_open_sessions_idle_for_hours(team):
    store, app, http = team
    tool(http, "b", ["trading:portfolio.py"], edited=True)
    http.post("/session/start", json={"session_id": "old", "dev": "eve", "task": "trading", "tool": "Codex"})
    store.con.execute("UPDATE nodes SET created_at = created_at - INTERVAL 5 HOUR WHERE id = 'session:old'")
    app.extensions["zenos_live_events"].pop("old", None)
    asked = write(http, "a", "QUESTION", "who changed the loader?", files=["trading/portfolio.py"])
    assert json.loads(store.get_node(asked["id"])["body"])["to"] == ["b"]


# ---- section 17, step 1: parts, first claim wins, fixed names ---------------------------------

def test_three_agents_given_three_parts_claim_three_different_parts(team):
    store, app, http = team
    ids = http.post("/board/parts", json={"run": "r1", "parts": [
        {"text": "monthly totals", "files": ["trading/history.py"]},
        {"text": "profile page", "files": ["trading/user_profile.py"]},
        {"text": "command line", "files": ["trading/cli.py"]}]}).get_json()["ids"]
    for i, sid in enumerate(("x1", "x2", "x3")):
        context = http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "trading", "tool": "Claude Code",
                                                    "team_run": "r1", "agent_name": f"agent {i + 1}"}).get_json()["context"]
        assert "Parts of this goal" in context and f"part={ids[0]}" in context
    # all three go for the first part at once: one gets it, the others are shown what is open
    got = [write(http, sid, "CLAIM", "monthly totals", part=ids[0]) for sid in ("x1", "x2", "x3")]
    assert got[0]["text"].startswith("Noted") and got[1]["refused"] and got[2]["refused"]
    assert "agent 1 (Claude Code) holds trading/history.py" in got[1]["text"]
    assert f"[PART {ids[1]}] profile page (open" in got[1]["text"] and ids[0] not in got[1]["text"].split("Open parts:")[1]
    assert write(http, "x2", "CLAIM", "profile page", part=ids[1])["text"].startswith("Noted")
    assert write(http, "x3", "CLAIM", "command line", part=ids[2])["text"].startswith("Noted")
    assert board.open_parts(store, "r1") == []
    held = {c["part"]: c["session_id"] for c in board.open_claims(store)}
    assert held == {ids[0]: "x1", ids[1]: "x2", ids[2]: "x3"}
    assert all(c["agent"] for c in board.open_claims(store))  # every note carries the agent's name
    assert "[CLAIM] monthly totals (agent 1, Claude Code" in http.get("/board/read").get_json()["text"]
    # finished with the PATCH_SUMMARY, done when its tests pass; open again when a claimer ends without one
    write(http, "x1", "PATCH_SUMMARY", "files=history.py | idea=monthly totals | evidence=tests pass", files=["trading/history.py"])
    assert json.loads(store.get_node(ids[0])["body"])["status"] == "checking"
    http.post("/checkpoint/auto", json={"session_id": "x1", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "test", "t": "python3 -m unittest -> ok", "ok": True}], "outcome": "",
        "tests": [{"command": "python3 -m unittest -> ok", "ok": True}]}})
    http.post("/team/turn_end", json={"session_id": "x1"})
    assert json.loads(store.get_node(ids[0])["body"])["done"] is True
    layer.end_session(store, "x2")
    assert [p["id"] for p in board.open_parts(store, "r1")] == [ids[1]]
    assert http.post("/board/write", json={"session_id": "x3", "kind": "CLAIM", "text": "x", "part": "finding:nope"}).status_code == 400


def test_with_no_part_left_a_refused_claim_says_so(team):
    store, app, http = team
    write(http, "a", "CLAIM", "everything", files=["trading/"])
    refused = write(http, "b", "CLAIM", "ledger", files=["trading/ledger.py"])
    assert refused["refused"] and "No open part is left" in refused["text"]
