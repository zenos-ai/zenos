import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from zenos.connect.server import create_app
from zenos.research.board import Board
from zenos.research.graph import read
from zenos.store.schema import Store


def test_simultaneous_requests_and_retries(tmp_path, monkeypatch):
    tokens = {name: secrets.token_urlsafe() for name in ("one", "two", "three", "outside")}
    monkeypatch.setenv("ZENOS_RD_SESSIONS", json.dumps({v: k for k, v in tokens.items()}))
    with Store.open(tmp_path / "test.duckdb", "private") as store:
        app = create_app(dict(org="test", repos={}, zenos_home=str(tmp_path)), store)
        names = ["one", "two", "three"]
        pad = Board(store).create("owner", "Goal", "Measure", "Check", ["One", "Two"], members=names)
        barrier = Barrier(len(names))

        def send(name, action="next"):
            return app.test_client().post("/api/research/" + action, json={"key": pad},
                                          headers={"Authorization": "Bearer " + tokens[name]})

        def request_work(name):
            assert send(name, "join").status_code == 200
            barrier.wait(timeout=10)
            return send(name).get_json()

        assert send("one").status_code == 400
        assert send("outside").status_code == 400
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = dict(zip(names, pool.map(request_work, names)))
        assert sorted(r["status"] for r in results.values()) == ["claimed", "claimed", "in_progress"]
        assert len({r["task"] for r in results.values() if "task" in r}) == 2
        for name, item in results.items():
            if "task" in item:
                again = send(name).get_json()
                assert again["status"] == "resumed" and again["task"] == item["task"]
        assert len(read(store, "ResearchAssignment", parent=pad)) == 2


def test_expiry_review_rejection_and_independent_check(tmp_path):
    with Store.open(tmp_path / "test.duckdb", "private") as store:
        now = [1]
        board = Board(store, lambda: now[0])
        key = board.create("owner", "Goal", "Measure", "Target", ["One"], members=["a", "b"])

        def take(actor, session):
            return board.next_task(actor, key, dict(agent=actor, session=session))

        task = take("a", "first")["task"]
        assert take("a", "second")["status"] == "in_progress"
        now[0] += 3600
        assert take("b", "second")["task"] == task
        report = dict(kind="Finding", approach="Batch", baseline="100", result="10", evidence="Trace",
                      limitations="Synthetic", lesson="Group reads")
        with pytest.raises(ValueError):
            board.submit("a", key, task, report, "first")
        proposal = board.submit("b", key, task, report, "second")
        assert take("a", "first")["status"] == "awaiting_review"
        board.decide("owner", key, proposal, False, "Retry")
        assert take("b", "second")["task"] == task
        proposal = board.submit("b", key, task, report, "second")
        result = board.decide("owner", key, proposal, True, "Reviewed")
        assert take("a", "first")["status"] == "complete"
        repeat = board.replicate("owner", key, result)
        assert take("b", "second")["status"] == "different_contributor_required"
        selected = take("a", "first")
        assert selected["task"] == repeat and selected["findings"][0]["id"] == result
