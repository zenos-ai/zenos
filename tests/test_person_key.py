"""Only a person does the person's actions: their key, which agents of every connected tool are refused."""
import json
import os
import stat

import pytest

from zenos.connect import hooks, person, status_cli
from zenos.connect.server import create_app
from zenos.store.schema import Store


@pytest.fixture
def http(tmp_path):
    store = Store.open(tmp_path / "p.duckdb", scope="private")
    yield create_app({"org": "acme", "repos": {}}, store).test_client()
    store.close()


def _register(http):
    value = person.key()
    assert http.post("/api/person/register", json={"sha256": person.digest(value)}).get_json() == {"ok": True}
    return value


def test_the_key_is_made_once_readable_by_this_user_only():
    value = person.key()
    assert value == person.key() and len(value) > 30
    assert stat.S_IMODE(os.stat(person.key_path()).st_mode) == 0o600
    assert person.headers() == {person.HEADER: value}


def test_once_registered_a_persons_action_needs_the_key(http):
    goal = {"kind": "Objective", "text": "Checkout under 2 s", "actor": "mo"}
    value = _register(http)
    refused = http.post("/api/goals", json=goal)
    assert refused.status_code == 403 and "zenos dashboard" in refused.get_json()["error"]
    assert http.post("/api/goals", json=goal, headers={person.HEADER: "a guess"}).status_code == 403
    assert http.post("/api/goals", json=goal, headers={person.HEADER: value}).status_code == 200
    assert http.post("/api/team-mode", json={"on": True, "by": "x"}).status_code == 403
    assert http.get("/api/goals").status_code == 200  # reading stays open to agents
    # another key cannot take over; the person changes theirs by sending the current one
    assert http.post("/api/person/register", json={"sha256": "0" * 64}).status_code == 403
    assert http.post("/api/person/register", json={"sha256": "1" * 64}, headers={person.HEADER: value}).status_code == 200


@pytest.mark.parametrize("tool,tool_input", [
    ("Read", {"file_path": "KEY"}),                                   # Claude Code's file read
    ("Bash", {"command": "cat KEY"}),                                 # any shell
    ("exec_command", {"cmd": "head -1 ~/.zenos/person/key"}),         # Codex
    ("run_command", {"CommandLine": "type %USERPROFILE%\\.zenos\\person\\key"}),  # Antigravity
    ("Grep", {"pattern": "x", "path": "~/.zenos/"}),                  # nothing at all? no: allowed below
    ("Bash", {"command": "cat ~/.zenos/*/key"}),                      # a pattern that would match it
    ("Bash", {"command": "echo $ZENOS_PERSON_HOME"}),
    ("Bash", {"command": "zenos dashboard"}),                         # the dashboard as the person
    ("Bash", {"command": "zenos suggest-lessons"}),                   # the person's review of lessons
    ("Bash", {"command": "curl -X POST localhost/api/lessons/decide"}),
])
def test_every_tool_is_refused_the_key(tool, tool_input, capsys):
    tool_input = json.loads(json.dumps(tool_input).replace("KEY", str(person.key_path()).replace("\\", "\\\\")))
    hooks.pre_tool_use({"tool_name": tool, "tool_input": tool_input}, {"workspace": "/w"})
    out = capsys.readouterr().out
    if tool_input.get("path") == "~/.zenos/":
        assert "deny" not in out  # the rest of zenos's home folder (its server log) stays readable
    else:
        assert '"permissionDecision": "deny"' in out


def test_the_persons_commands_send_the_key_and_hooks_never_do(monkeypatch):
    person.key()
    sent = []
    from zenos.connect import http_client
    monkeypatch.setattr(http_client, "post", lambda url, body, timeout=10, extra_headers=None, **k:
                        sent.append((url, extra_headers)) or {"ok": True})
    status_cli._post({"server_url": "http://s"}, "/api/goals", {"text": "x"})
    status_cli._post({"server_url": "http://s"}, "/api/labels/guess", {})
    from zenos.connect import client
    client.post("http://s", "/posttool", {}, {})
    assert sent[0][1] == person.headers() and not sent[1][1] and not sent[2][1]


def test_zenos_dashboard_opens_as_the_person_without_printing_the_key(monkeypatch, capsys):
    value = person.key()
    monkeypatch.setattr(status_cli, "_config", lambda: {"server_url": "http://127.0.0.1:8787"})
    opened = []
    status_cli.dashboard_main([], open_browser=opened.append)
    assert opened == ["http://127.0.0.1:8787/#person=" + value]
    assert value not in capsys.readouterr().out
