import gzip
import io
import json
from urllib.parse import urlsplit

import pytest

from zenos.share import pull_public_patterns as pull
from zenos.store.schema import Store

URL = "https://public.example"
A = {"id": "a", "body": {"status": "accepted"}, "title": "first"}
B = dict(A, id="b")


@pytest.fixture
def store(tmp_path):
    db = Store.open(tmp_path / "mirror.duckdb", scope="private")
    yield db
    db.close()


@pytest.fixture
def server(monkeypatch):
    replies, queries, paths = [], [], []

    def request(req, timeout):
        parsed = urlsplit(req.full_url)
        paths.append(parsed.path)
        queries.append(parsed.query)
        assert req.get_header("Accept-encoding") == "gzip"
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        compressed = isinstance(reply, bytes)
        response = io.BytesIO(reply if compressed else json.dumps(reply).encode())
        response.headers = {"Content-Encoding": "gzip"} if compressed else {}
        return response

    monkeypatch.setattr("urllib.request.urlopen", request)
    return replies, queries, paths


def snapshot(db):
    return [db.con.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall()
            for table in ("nodes", "edges", "store_meta")]


def test_initial_and_one_pattern_gzip_delta_after_restart(tmp_path, server):
    replies, queries, paths = server
    replies.extend([{"patterns": [A, B], "version": 0}, gzip.compress(json.dumps(
        {"patterns": [dict(A, title="changed")], "version": 1}).encode())])
    path = tmp_path / "db"
    db = Store.open(path, scope="private")
    try:
        assert pull.sync_public_patterns(db, URL)["synced"] == 2
        before = snapshot(db)
    finally:
        db.close()
    db = Store.open(path, scope="private")
    try:
        assert pull.sync_public_patterns(db, URL)["synced"] == 1
        assert queries == ["since=0", "since=0"]
        assert paths == ["/patterns/changes"] * 2
        rows, edges, _ = snapshot(db)
        assert len(rows) == len(edges) == 2
        assert rows[1] == before[0][1]
        assert db.con.execute("SELECT title FROM nodes WHERE id='a'").fetchone() == ("changed",)
    finally:
        db.close()


def test_tombstone_only_deletes_mirror_and_provenance(store, server):
    replies, queries, paths = server
    store.insert_nodes([{"id": "local", "part": "private", "type": "Pattern"}])
    replies.extend([{"patterns": [A, B], "version": 1},
                    {"patterns": [], "tombstones": ["a", {"id": "local"}], "version": 2},
                    {"patterns": [], "version": 2}])
    for count in (2, 0, 0):
        assert pull.sync_public_patterns(store, URL)["synced"] == count
    assert queries == ["since=0", "since=1", "since=2"]
    assert paths == ["/patterns/changes"] * 3
    assert store.con.execute("SELECT id FROM nodes ORDER BY id").fetchall() == [("b",), ("local",)]
    assert store.con.execute("SELECT src FROM edges").fetchall() == [("b",)]


@pytest.mark.parametrize("bad", [
    TimeoutError("offline"), b"broken gzip", {"error": "unavailable"}, {"version": 3},
    {"patterns": [B, {"id": "invalid"}], "version": 3},
    {"patterns": [], "tombstones": [None], "version": 3},
    {"patterns": [], "version": 1}, {"patterns": [B]},
])
def test_failed_sync_keeps_snapshot_and_retries_cursor(store, server, bad):
    replies, queries, paths = server
    replies.extend([{"patterns": [A], "version": 2}, bad, {"patterns": [], "version": 3}])
    assert pull.sync_public_patterns(store, URL)["synced"] == 1
    before = snapshot(store)
    assert "error" in pull.sync_public_patterns(store, URL)
    assert snapshot(store) == before
    assert pull.sync_public_patterns(store, URL)["synced"] == 0
    assert queries == ["since=0", "since=2", "since=2"]
    assert paths == ["/patterns/changes"] * 3


def test_write_failure_rolls_back_deletion_and_cursor(store, server, monkeypatch):
    replies, queries, paths = server
    delta = {"patterns": [B], "tombstones": ["a"], "version": 2}
    replies.extend([{"patterns": [A], "version": 1}, delta, delta])
    assert pull.sync_public_patterns(store, URL)["synced"] == 1
    before = snapshot(store)

    def fail(*args):
        raise RuntimeError("write failed")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "insert_edges", fail)
        assert pull.sync_public_patterns(store, URL) == {"error": "write failed"}
    assert snapshot(store) == before
    assert pull.sync_public_patterns(store, URL)["synced"] == 1
    assert queries[-2:] == ["since=1"] * 2


def test_current_server_timestamp(store, server):
    replies, queries, paths = server
    replies.extend([{"error": "Not Found"},
                    {"patterns": [A], "synced_at": "2026-12-01T00:00:00"},
                    {"patterns": [B], "synced_at": "2026-12-02T00:00:00"}])
    for _ in range(2):
        assert pull.sync_public_patterns(store, URL)["synced"] == 1
    assert queries == ["since=0", "", "since=2026-12-01T00%3A00%3A00"]
    assert paths == ["/patterns/changes", "/patterns/accepted", "/patterns/accepted"]
    assert len(snapshot(store)[0]) == 2


def test_malformed_timestamp_leaves_no_cursor(store, server):
    replies, queries, paths = server
    replies.extend([{"error": "Not Found"}, {"patterns": [A], "synced_at": "invalid"},
                    {"patterns": [], "version": 0}])
    before = snapshot(store)
    assert "error" in pull.sync_public_patterns(store, URL)
    assert snapshot(store) == before
    assert pull.sync_public_patterns(store, URL)["synced"] == 0
    assert queries == ["since=0", "", "since=0"]


def test_late_snapshot_cannot_replace_newer_sync(store, monkeypatch):
    def late_response(*args, **kwargs):
        monkeypatch.setattr(pull.http_client, "get", lambda *a, **kw: {"patterns": [B], "version": 2})
        assert pull.sync_public_patterns(store, URL)["synced"] == 1
        return {"patterns": [A], "version": 1}

    monkeypatch.setattr(pull.http_client, "get", late_response)
    assert "error" in pull.sync_public_patterns(store, URL)
    assert store.con.execute("SELECT id FROM nodes").fetchall() == [("b",)]
