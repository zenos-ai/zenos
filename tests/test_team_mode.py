"""Team mode (PLAN.md section 16, part 5): the loop as a protocol, a person's switch, the Stop reminder."""
import json
import re

import pytest

from zenos.connect import hooks
from zenos.connect.server import create_app
from zenos.store.schema import Store
from zenos.work import team


@pytest.fixture
def app_store(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {}}, store)
    yield app, store, app.test_client()
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    store.close()


def start(http, sid):
    return http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "t", "tool": "Codex"}).get_json()["context"] or ""


def test_the_protocol_is_generic_and_names_no_company_or_vendor():
    text = team.PROTOCOL + team.REMINDER
    for word in ("acme", "acme", "oscar", "trading", "python", "pytest", "claude", "codex", "github"):
        assert not re.search(rf"\b{word}\b", text, re.I), word
    for step in ("Gather", "Claim", "Act", "Verify", "Integrate"):
        assert step in text


def test_team_mode_is_off_until_a_person_switches_it_on(app_store):
    app, store, http = app_store
    assert http.get("/api/team-mode").get_json()["on"] is False
    assert "Team mode" not in start(http, "a")
    out = http.post("/api/team-mode", json={"on": True, "by": "terminal"}).get_json()
    assert out["on"] and out["by"] == "terminal" and out["from"] == "graph"
    node = store.get_node(team.SETTING_ID)
    assert node["part"] == "private" and node["type"] == "Setting"
    context = start(http, "b")
    assert context.index("Team mode: you are one of several") < 300  # near the top, never cut
    assert store.con.execute("SELECT count(*) FROM audit_log WHERE action = 'team_mode'").fetchone()[0] == 1


def test_a_turn_that_used_tools_without_a_note_is_asked_once(app_store):
    app, store, http = app_store
    http.post("/api/team-mode", json={"on": True})
    start(http, "a")
    http.post("/prompt", json={"session_id": "a", "prompt": "fix the parser"})
    assert http.post("/team/turn_end", json={"session_id": "a"}).get_json()["text"] is None  # only answered
    http.post("/posttool", json={"session_id": "a", "tool_name": "Bash", "file_ids": []})
    asked = http.post("/team/turn_end", json={"session_id": "a"}).get_json()["text"]
    assert asked == team.REMINDER
    assert http.post("/team/turn_end", json={"session_id": "a"}).get_json()["text"] is None  # once
    # the next turn writes a note: not asked
    http.post("/prompt", json={"session_id": "a", "prompt": "go on"})
    http.post("/posttool", json={"session_id": "a", "tool_name": "Bash", "file_ids": []})
    http.post("/board/write", json={"session_id": "a", "kind": "FACT", "text": "the parser is LL(1)"})
    assert http.post("/team/turn_end", json={"session_id": "a"}).get_json()["text"] is None
    # team mode off: never asked
    http.post("/api/team-mode", json={"on": False})
    http.post("/prompt", json={"session_id": "a", "prompt": "more"})
    http.post("/posttool", json={"session_id": "a", "tool_name": "Bash", "file_ids": []})
    assert http.post("/team/turn_end", json={"session_id": "a"}).get_json()["text"] is None


def test_the_stop_hook_turns_the_reminder_into_a_continuation(monkeypatch, capsys, tmp_path):
    def post(url, body, **k):
        return {"text": team.REMINDER} if url.endswith("/team/turn_end") else {"checked": False}
    monkeypatch.setattr(hooks.client.http_client, "post", post)
    config = {"workspace": str(tmp_path), "server_url": "http://x"}
    hooks.stop({"session_id": "s1"}, config)
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block" and out["reason"] == team.REMINDER
    hooks.stop({"session_id": "s1"}, config, tool="grok_build")  # Grok: never blocks
    assert capsys.readouterr().out == ""


def test_an_agent_may_not_switch_team_mode(app_store):
    for command in ("zenos team mode on", "python -m zenos.__main__ team mode off",
                    "curl -X POST localhost:8787/api/team-mode -d '{\"on\": false}'"):
        assert hooks._sets_goals({"command": command}), command
    for command in ("zenos team mode", "curl localhost:8787/api/team-mode"):  # reading it is fine
        assert not hooks._sets_goals({"command": command}), command
