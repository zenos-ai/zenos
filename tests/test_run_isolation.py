"""A benchmark run never learns from another run (PLAN.md section 17, step 2): its agents do not
get other runs' checkpoints, results, notes, hints or requests; work outside the runs stays."""
import json

import pytest

from zenos.connect.server import create_app
from zenos.store.schema import Store
from zenos.work import layer, team_run


@pytest.fixture
def app_store(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    store.insert_nodes([{"id": "trading:ledger.py", "part": "private", "type": "CodeEntity", "title": "ledger.py",
                         "body": "{}", "source": "code"}])
    app = create_app({"org": "acme", "repos": {}}, store)
    yield app, store, app.test_client()
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    store.close()


def start(http, sid, run=None):
    return http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "trading", "tool": "Claude Code",
                                             "team_run": run, "agent_name": "agent 1" if run else None}).get_json()["context"] or ""


def work(http, app, sid, outcome):
    http.post("/prompt", json={"session_id": sid, "prompt": "add the average buy price to the ledger"})
    http.post("/board/write", json={"session_id": sid, "kind": "FACT", "text": f"{outcome} (note)", "files": ["trading/ledger.py"]})
    http.post("/checkpoint/auto", json={"session_id": sid, "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "edit", "t": "edit ledger.py", "f": ["trading/ledger.py"], "w": True},
                  {"k": "test", "t": "python3 -m unittest -> 9 passed", "ok": True}],
        "outcome": outcome,
        "tests": [{"command": "python3 -m unittest -> 9 passed", "ok": True, "run": "python3 -m unittest", "repo": "trading"}]}})
    http.post("/checkpoint/auto", json={"session_id": sid, "reason": "session end", "changes": []})
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()


def test_a_run_does_not_learn_from_another_run_but_keeps_the_project_history(app_store):
    app, store, http = app_store
    start(http, "before")
    work(http, app, "before", "Ledger rounding fixed before the benchmark")
    start(http, "r1-a", run="r1")
    work(http, app, "r1-a", "Average buy price done in commit f2948fb")
    context = start(http, "r2-a", run="r2")
    assert "f2948fb" not in context and "Average buy price done" not in context
    assert "Ledger rounding fixed before the benchmark" in context  # the project's own history stays
    assert layer.hidden_sessions(store, "r2-a") == {"r1-a"}
    told = http.post("/posttool", json={"session_id": "r2-a", "tool_name": "Read", "file_ids": ["trading:ledger.py"]}).get_json()["text"] or ""
    assert "f2948fb" not in told and "Average buy price done" not in told
    # outside the runs, everything is still there
    normal = start(http, "later")
    assert "Average buy price done in commit f2948fb" in normal
    assert layer.hidden_sessions(store, "later") == set()


def test_earlier_runs_sessions_are_labelled_once(app_store):
    app, store, http = app_store
    start(http, "old-1")
    start(http, "old-2", run="kept")
    out = http.post("/api/team/sessions", json={"runs": {"r0": ["old-1", "old-2", "nope"]}}).get_json()
    assert out == {"labelled": 1}
    assert layer.get_session(store, "old-1")["team_run"] == "r0" and layer.get_session(store, "old-2")["team_run"] == "kept"


def test_agents_are_told_to_stay_on_their_starting_commit(tmp_path):
    p = team_run.plan("goal", 3, "claude", "team", 2, str(tmp_path), "true", {"usd": 0.5, "source": "x"})
    assert "do not merge, cherry-pick, check out or read other branches" in team_run.first_prompt(p, 0)
