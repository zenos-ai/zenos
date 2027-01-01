import sys

from zenos.store import zns_rebuild
from zenos.store.schema import Store
from zenos.store.zns import export_zns


def test_rebuild_main_end_to_end(tmp_path, monkeypatch, capsys):
    store = Store.open(tmp_path / "live.duckdb", scope="private")
    store.insert_nodes([{
        "id": "a", "part": "private", "type": "Task", "title": "t", "body": '{"text": "x"}',
        "source": "test", "visibility": "normal",
    }])
    zns_dir = tmp_path / "zns"
    export_zns(store, zns_dir)
    store.close()

    target = tmp_path / "rebuilt.duckdb"
    monkeypatch.setattr(sys, "argv", ["zenos rebuild", "--zns", str(zns_dir), "--private", str(target),
                                      "--no-embeddings"])
    zns_rebuild.main()

    out = capsys.readouterr().out
    assert "Rebuilt" in out
    assert "1 node" in out

    rebuilt = Store.open(target, scope="private")
    assert rebuilt.con.execute("SELECT count(*) FROM nodes").fetchone()[0] == 1
    rebuilt.close()


def test_rebuild_main_reports_duplicates_and_exclusions(tmp_path, monkeypatch, capsys):
    zns_dir = tmp_path / "zns"
    (zns_dir / "nodes").mkdir(parents=True)
    import json
    rows = [
        {"id": "a", "part": "private", "type": "Task", "title": "old", "body": {"text": "o"},
         "card": None, "weight": None, "importance": None, "source": "t",
         "created_at": "2026-01-01T00:00:00.000000", "updated_at": "2026-01-01T00:00:00.000000",
         "valid_until": None, "visibility": "normal"},
        {"id": "a", "part": "private", "type": "Task", "title": "new", "body": {"text": "n"},
         "card": None, "weight": None, "importance": None, "source": "t",
         "created_at": "2026-01-01T00:00:00.000000", "updated_at": "2026-01-02T00:00:00.000000",
         "valid_until": None, "visibility": "normal"},
    ]
    (zns_dir / "nodes" / "Task.jsonl").write_text("\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n")

    target = tmp_path / "rebuilt.duckdb"
    monkeypatch.setattr(sys, "argv", ["zenos rebuild", "--zns", str(zns_dir), "--private", str(target),
                                      "--no-embeddings"])
    zns_rebuild.main()
    out = capsys.readouterr().out
    assert "duplicate id 'a'" in out
    assert "discarded 1" in out
