import datetime as dt

import pytest

from zenos.store.schema import Store, StoreError


def _node(id, part, type="Knowledge", title="t", **kw):
    row = {"id": id, "part": part, "type": type, "title": title, "created_at": dt.datetime.now()}
    row.update(kw)
    return row


def test_open_creates_tables(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        assert store.count_nodes() == 0
        assert store.count_edges() == 0


def test_scope_recorded_and_checked(tmp_path):
    path = tmp_path / "s.duckdb"
    with Store.open(path, scope="public"):
        pass
    with pytest.raises(StoreError):
        Store.open(path, scope="private")


def test_invalid_scope_rejected(tmp_path):
    with pytest.raises(StoreError):
        Store.open(tmp_path / "s.duckdb", scope="nope")


def test_insert_and_count_round_trip(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("A1", "private", type="Checkpoint"),
            _node("A2", "private", type="Knowledge"),
        ])
        store.insert_edges([
            {"src": "A2", "dst": "A1", "type": "covers", "created_at": dt.datetime.now()},
        ])
        assert store.count_nodes() == 2
        assert store.count_nodes("Checkpoint") == 1
        assert store.count_edges("covers") == 1
        assert store.node_type_counts() == {"Checkpoint": 1, "Knowledge": 1}
        assert store.part_counts() == {"private": 2}


def test_public_store_rejects_private_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        with pytest.raises(StoreError):
            store.insert_nodes([_node("P1", "private")])
        # nothing should have been written
        assert store.count_nodes() == 0


def test_public_store_rejects_mixed_batch(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        with pytest.raises(StoreError):
            store.insert_nodes([_node("P1", "public"), _node("P2", "private")])
        assert store.count_nodes() == 0
