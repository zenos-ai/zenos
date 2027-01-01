"""Objectives for the whole project reach every agent, running ones included (Mo, 2026-12-21). On a
person's own server there are objectives only, and the word KPI is not used (Mo, 2027-01-01); a
company's KPIs are in test_company_kpis.py."""
import json
from datetime import timedelta

import pytest

from zenos.connect import hooks
from zenos.connect.server import create_app
from zenos.manage import attach
from zenos.store.schema import Store, now

TEXT = "Every public function has a test."


@pytest.fixture
def z(tmp_path, monkeypatch):
    def no_model(*a, **k):
        raise AssertionError("a goal must not start a model call")
    monkeypatch.setattr(attach, "check_compliance", no_model)
    monkeypatch.setattr(attach, "propose_attachment", no_model)
    store = Store.open(tmp_path / "p.duckdb", scope="private")
    config = {"org": "acme", "repos": {"app": str(tmp_path)}}

    class Z:
        def __init__(self):
            self.store, self.client = store, create_app(config, store).test_client()

        def restart(self):
            self.client = create_app(config, store).test_client()

        def post(self, path, **body):
            return self.client.post(path, json=body).get_json()

        def start(self, sid, tool="Codex", **more):
            return self.post("/session/start", session_id=sid, dev="d", task="t", tool=tool, **more)["context"]

        def add(self, text=TEXT, **more):
            return self.post("/api/goals", text=text, **more)

        def step(self, sid, **more):
            return self.post("/posttool", session_id=sid, tool_name="Bash", **more)["text"]

        def goals(self):
            return self.client.get("/api/goals").get_json()["goals"]
    yield Z()
    store.close()


def test_a_goal_reaches_two_running_agents_once_each_with_its_text(z):
    z.start("codex:1")
    z.start("c1", tool="Claude Code")
    assert z.step("codex:1") is None
    z.add()
    assert [s["received_at"] for s in z.goals()[0]["sessions"]] == [None, None]
    assert TEXT in z.step("codex:1")  # no file: Codex works through shell commands
    assert z.step("codex:1") is None
    assert TEXT in z.post("/prompt", session_id="c1", prompt="go on")["text"]
    assert z.step("c1", file_id="app:new_file.py") is None
    assert {s["tool"] for s in z.goals()[0]["sessions"] if s["received_at"]} == {"Codex", "Claude Code"}


def test_new_and_compacted_sessions_start_with_it_and_a_restart_does_not_repeat_it(z):
    z.add()
    assert TEXT in z.start("s1")
    z.restart()
    assert z.step("s1") is None
    assert z.start("s1", source="resume") is None
    assert TEXT in z.start("s1", source="compact")


def test_a_subagent_does_not_use_up_the_delivery(z):
    z.start("s1")
    z.add()
    assert z.step("s1", subagent=True) is None
    assert TEXT in z.step("s1")


def test_withdrawing_tells_only_the_sessions_that_had_it(z):
    z.start("had")
    goal = z.add()["id"]
    z.step("had")
    z.start("late", source="startup")
    z.post("/api/goals/withdraw", id=goal)
    assert z.goals() == []
    text = z.step("had")
    assert "No longer applies" in text and TEXT in text
    assert z.step("had") is None
    assert z.start("after") and TEXT not in z.start("after2")
    assert z.post("/api/goals/withdraw", id=goal)["error"]


def test_a_person_on_their_own_server_sets_objectives_and_never_sees_the_word_kpi(z):
    first = z.add()["id"]
    assert first.startswith("objective:") and z.add()["id"] != first  # same words, still its own objective
    listed = z.client.get("/api/goals").get_json()
    assert listed["company"] is False and listed["manager"] is False
    assert [g["type"] for g in listed["goals"]] == ["Objective", "Objective"]
    refused = z.add(kind="KPI")
    assert refused["error"].startswith("here you set objectives") and "company" in refused["error"]
    assert z.add(parent=first)["error"]
    for bad in ({"text": " "}, {"kind": "Rule"}, {"text": "x" * 1001}):
        assert z.add(**bad)["error"]
    legacy = z.client.post("/api/kpi", json={"kind": "KPI", "id": "old", "text": "x"})
    assert legacy.status_code == 400
    told = z.start("s1")
    assert "Objectives set for this project" in told and "KPI" not in told
    status = z.client.get("/status").get_json()["text"]
    assert "Objectives in force (2)" in status and "KPI" not in status
    shown = z.client.get("/api/runs/current/graph/knowledge").get_json()
    assert first in {n["id"] for n in shown["nodes"]}


def test_abandoned_sessions_are_not_waited_for(z):
    z.start("old")
    z.store.con.execute("UPDATE nodes SET created_at = ? WHERE id = 'session:old'", [now() - timedelta(days=3)])
    z.start("new")
    z.add()
    assert [s["session_id"] for s in z.goals()[0]["sessions"]] == ["new"]


@pytest.mark.parametrize("payload,expected", [
    ({"tool_name": "exec", "tool_input": {"input": "ls"}}, {"file_id": None, "subagent": False}),
    ({"tool_name": "Read", "tool_input": {"file_path": "a.py"}, "agent_id": "x"}, {"file_id": "app:a.py", "subagent": True}),
])
def test_the_hook_asks_after_every_tool_call(tmp_path, monkeypatch, payload, expected):
    sent, printed = [], []
    monkeypatch.setattr(hooks, "_post", lambda url, path, body, *a, **k: sent.append(body) or {"text": TEXT})
    monkeypatch.setattr(hooks, "_out", lambda event, text=None, **k: printed.append(text))
    hooks.post_tool_use({"session_id": "codex:1", **payload},
                        {"workspace": str(tmp_path), "repos": {"app": "."}}, "codex")
    assert {k: sent[0][k] for k in expected} == expected and printed == [TEXT]
