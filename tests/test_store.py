import json

from zenos.store.schema import Store, now


def _node(id_, title="x", body=None):
    return {"id": id_, "part": "private", "type": "Session", "title": title,
            "body": json.dumps(body or {}), "created_at": now(), "visibility": "normal"}


def test_get_node_returns_none_for_missing_id(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        assert store.get_node("nope") is None


def test_get_node_returns_row_as_dict(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("session:1", body={"dev": "alice"})])
        node = store.get_node("session:1")
    assert node["id"] == "session:1"
    assert json.loads(node["body"])["dev"] == "alice"


def test_update_body_replaces_body_in_place(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("session:1", body={"dev": "alice"})])
        store.update_body([("session:1", json.dumps({"dev": "alice", "ended": "now"}))])
        node = store.get_node("session:1")
    assert json.loads(node["body"]) == {"dev": "alice", "ended": "now"}


def test_update_body_with_no_items_is_a_noop(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("session:1", body={"dev": "alice"})])
        store.update_body([])
        node = store.get_node("session:1")
    assert json.loads(node["body"]) == {"dev": "alice"}


def test_log_audit_and_get_audit_log_newest_first(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.log_audit("alice", "kpi_added", target="kpi:sales", details="increase sales")
        store.log_audit("bob", "checkpoint_saved", target="checkpoint:1", details="stopped here")
        rows = store.get_audit_log()
    assert [r["action"] for r in rows] == ["checkpoint_saved", "kpi_added"]
    assert rows[1]["actor"] == "alice"
    assert rows[1]["details"] == "increase sales"


def test_get_audit_log_respects_limit(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        for i in range(5):
            store.log_audit("alice", f"action{i}")
        rows = store.get_audit_log(limit=2)
    assert len(rows) == 2


def test_get_audit_log_empty_store_returns_empty_list(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        assert store.get_audit_log() == []


def _code_node(id_, repo, part="private", type_="CodeEntity"):
    return {"id": id_, "part": part, "type": type_, "title": id_,
            "body": json.dumps({"repo": repo}), "created_at": now(), "visibility": "normal"}


def test_delete_repo_removes_only_that_repos_code_and_document_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _code_node("acme:a.py", "acme"),
            _code_node("acme:doc#0", "acme", type_="Document"),
            _code_node("other:b.py", "other"),
        ])
        removed = store.delete_repo("acme")
        remaining = {r[0] for r in store.con.execute("SELECT id FROM nodes").fetchall()}
    assert removed == 2
    assert remaining == {"other:b.py"}


def test_delete_repo_also_removes_edges_touching_the_deleted_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py", "acme"), _code_node("other:b.py", "other")])
        store.insert_edges([{"src": "acme:a.py", "dst": "other:b.py", "type": "imports", "created_at": now()}])
        store.delete_repo("acme")
        edges = store.con.execute("SELECT src, dst FROM edges").fetchall()
    assert edges == []


def test_delete_repo_leaves_other_node_types_alone(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py", "acme"), _node("session:1")])
        store.delete_repo("acme")
        remaining = {r[0] for r in store.con.execute("SELECT id FROM nodes").fetchall()}
    assert remaining == {"session:1"}


def test_delete_repo_returns_zero_for_an_unknown_repo(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        assert store.delete_repo("nope") == 0


def test_delete_repo_keeps_applies_to_edges_into_the_deleted_repo(tmp_path):
    """A KPI's attachment must survive a reindex of the repo it points into - the real bug a
    reindex uncovered (Mo, 2026-12-01): delete_repo used to drop every edge touching the repo's
    nodes, including manager-authored applies_to edges, silently losing the whole attachment."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py::f", "acme"), _node("kpi:x")])
        store.insert_edges([{"src": "kpi:x", "dst": "acme:a.py::f", "type": "applies_to", "created_at": now()}])
        store.delete_repo("acme")
        edges = store.con.execute("SELECT src, dst, type FROM edges").fetchall()
    assert edges == [("kpi:x", "acme:a.py::f", "applies_to")]


def test_delete_repo_keeps_parent_edges_into_the_deleted_repo(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py::f", "acme"), _node("objective:x")])
        store.insert_edges([{"src": "objective:x", "dst": "acme:a.py::f", "type": "parent", "created_at": now()}])
        store.delete_repo("acme")
        edges = store.con.execute("SELECT src, dst, type FROM edges").fetchall()
    assert edges == [("objective:x", "acme:a.py::f", "parent")]


def test_delete_repo_still_drops_other_edge_types_into_the_deleted_repo(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py", "acme"), _code_node("other:b.py", "other")])
        store.insert_edges([{"src": "acme:a.py", "dst": "other:b.py", "type": "imports", "created_at": now()}])
        store.delete_repo("acme")
        edges = store.con.execute("SELECT src, dst FROM edges").fetchall()
    assert edges == []


def test_find_orphaned_applies_to_lists_edges_whose_target_node_is_gone(tmp_path):
    """delete_repo keeps applies_to/parent edges even when their target node is removed and not
    recreated (a function renamed or deleted) - find_orphaned_applies_to is how the manager finds
    those to resolve, instead of them disappearing without a trace."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py::f", "acme"), _node("kpi:x")])
        store.insert_edges([{"src": "kpi:x", "dst": "acme:a.py::f", "type": "applies_to", "created_at": now()}])
        store.delete_repo("acme")  # the edge survives; the node it points to is now gone
        orphaned = store.find_orphaned_applies_to()
    assert orphaned == [("kpi:x", "acme:a.py::f", "applies_to")]


def test_find_orphaned_applies_to_excludes_edges_whose_target_still_exists(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node("acme:a.py::f", "acme"), _node("kpi:x")])
        store.insert_edges([{"src": "kpi:x", "dst": "acme:a.py::f", "type": "applies_to", "created_at": now()}])
        assert store.find_orphaned_applies_to() == []
