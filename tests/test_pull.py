import hashlib
import json

import numpy as np
import pytest

from zenos.share.pull import pull_slice
from zenos.store.schema import Store, now

DIM = 4


def _vec(i):
    v = np.zeros(DIM, dtype="float32")
    v[i] = 1.0
    return v.tolist()


def _build_public(path):
    ts = now()
    with Store.open(path, scope="public") as pub:
        pub.insert_nodes([
            {"id": "pub:file_a", "part": "public", "type": "CodeEntity", "title": "file_a",
             "body": json.dumps({"repo": "r", "role": "source"}), "created_at": ts},
            {"id": "pub:unrelated", "part": "public", "type": "CodeEntity", "title": "unrelated",
             "body": json.dumps({"repo": "r", "role": "source"}), "created_at": ts},
            {"id": "pub:task1", "part": "public", "type": "Task", "title": "task1",
             "body": json.dumps({"text": "fix bug", "repo": "r"}), "created_at": ts},
            {"id": "pub:run1", "part": "public", "type": "AgentRun", "title": "run1",
             "body": json.dumps({"task_id": "pub:task1"}), "created_at": ts},
            {"id": "pub:path_unresolved", "part": "public", "type": "Path", "title": "p1",
             "body": json.dumps({"instance_id": "pub:task1", "resolved": False, "repo": "r"}), "created_at": ts},
            {"id": "pub:path_resolved", "part": "public", "type": "Path", "title": "p2",
             "body": json.dumps({"instance_id": "pub:task1", "resolved": True, "repo": "r"}), "created_at": ts},
            {"id": "pub:pat1", "part": "public", "type": "Patent", "title": "pat1",
             "body": json.dumps({"purpose": "x", "function": "y"}),
             "embedding": _vec(0), "created_at": ts},
        ])
        pub.insert_edges([
            {"src": "pub:task1", "dst": "pub:file_a", "type": "changed", "created_at": ts},
            {"src": "pub:task1", "dst": "pub:run1", "type": "task_run", "created_at": ts},
            {"src": "pub:task1", "dst": "pub:path_unresolved", "type": "task_run", "created_at": ts},
            {"src": "pub:task1", "dst": "pub:path_resolved", "type": "task_run", "created_at": ts},
        ])
        pub.update_embeddings([("pub:file_a", _vec(0)), ("pub:unrelated", _vec(3))])
    return path


def _build_private(path):
    with Store.open(path, scope="private") as priv:
        priv.insert_nodes([
            {"id": "priv:myfile", "part": "private", "type": "CodeEntity", "title": "myfile",
             "body": json.dumps({}), "created_at": now()},
        ])
        priv.update_embeddings([("priv:myfile", _vec(0))])  # identical to pub:file_a
    return path


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_pull_slice_pulls_path_not_agentrun(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    before_hash = _sha256(pub_path)

    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, top_k=5, min_score=0.9)

    assert _sha256(pub_path) == before_hash  # public store is read-only, untouched
    assert result["by_type"] == {"CodeEntity": 1, "Task": 1, "Path": 2}
    assert "AgentRun" not in result["by_type"]
    assert result["total"] == 4

    with Store.open(priv_path, scope="private", read_only=True) as priv:
        ids = {r[0] for r in priv.con.execute("SELECT id FROM nodes").fetchall()}
        assert {"pub:file_a", "pub:task1", "pub:path_unresolved", "pub:path_resolved"} <= ids
        assert "pub:run1" not in ids  # AgentRun never pulled as its own node
        assert "pub:unrelated" not in ids
        assert "pub:pat1" not in ids  # Patent excluded

        edges = priv.con.execute(
            "SELECT src, dst, type, source FROM edges WHERE type = 'imported_from'"
        ).fetchall()
        assert len(edges) == 4
        for src, dst, type_, source in edges:
            assert src == "priv:myfile"
            assert type_ == "imported_from"
            assert source.startswith("public_graph@")


def test_pull_slice_prefers_resolved_path_under_a_tight_budget(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, top_k=5, min_score=0.9,
                             budgets={"CodeEntity": 30, "Task": 60, "PR": 20, "Path": 1})
    assert result["by_type"]["Path"] == 1
    with Store.open(priv_path, scope="private", read_only=True) as priv:
        ids = {r[0] for r in priv.con.execute("SELECT id FROM nodes WHERE type='Path'").fetchall()}
        assert ids == {"pub:path_resolved"}  # the one slot went to the resolved path


def test_pull_slice_path_budget_is_never_starved_by_task_budget(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        # Task budget of 0 must not prevent Path from being pulled - CodeEntity is just the link.
        result = pull_slice(priv, pub, top_k=5, min_score=0.9,
                             budgets={"CodeEntity": 30, "Task": 0, "PR": 20, "Path": 200})
    assert "Task" not in result["by_type"]
    assert result["by_type"]["Path"] == 2


def test_pull_slice_is_idempotent(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        pull_slice(priv, pub, top_k=5, min_score=0.9)
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, top_k=5, min_score=0.9)
    assert result["total"] == 0


def test_pull_slice_never_matches_patents_even_if_requested(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, node_types=("CodeEntity", "Patent"), top_k=5, min_score=0.9)
    assert "Patent" not in result["by_type"]


def test_pull_slice_requires_matching_scopes(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        with pytest.raises(ValueError):
            pull_slice(pub, priv)  # swapped


def test_pull_slice_excludes_own_repos(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = _build_private(tmp_path / "private.duckdb")
    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, top_k=5, min_score=0.9, own_repos={"r"})
    # pub:task1, pub:path_resolved, pub:path_unresolved are all repo "r" - the company's own
    assert "Task" not in result["by_type"]
    assert "Path" not in result["by_type"]
    assert result["by_type"] == {"CodeEntity": 1}  # the file match itself isn't repo-filtered


def test_pull_slice_resolved_first_is_global_not_per_task(tmp_path):
    ts = now()
    pub_path = tmp_path / "public.duckdb"
    with Store.open(pub_path, scope="public") as pub:
        pub.insert_nodes([
            {"id": "pub:file_a", "part": "public", "type": "CodeEntity", "title": "file_a",
             "body": json.dumps({"repo": "r"}), "created_at": ts},
            {"id": "pub:task_unresolved_only", "part": "public", "type": "Task", "title": "t1",
             "body": json.dumps({"text": "x"}), "created_at": ts},
            {"id": "pub:task_resolved_too", "part": "public", "type": "Task", "title": "t2",
             "body": json.dumps({"text": "x"}), "created_at": ts},
            {"id": "pub:path_u", "part": "public", "type": "Path", "title": "pu",
             "body": json.dumps({"resolved": False}), "created_at": ts},
            {"id": "pub:path_r", "part": "public", "type": "Path", "title": "pr",
             "body": json.dumps({"resolved": True}), "created_at": ts},
        ])
        # task_unresolved_only is discovered first (inserted/edged first) but has no resolved path
        pub.insert_edges([
            {"src": "pub:task_unresolved_only", "dst": "pub:file_a", "type": "changed", "created_at": ts},
            {"src": "pub:task_resolved_too", "dst": "pub:file_a", "type": "changed", "created_at": ts},
            {"src": "pub:task_unresolved_only", "dst": "pub:path_u", "type": "task_run", "created_at": ts},
            {"src": "pub:task_resolved_too", "dst": "pub:path_r", "type": "task_run", "created_at": ts},
        ])
        pub.update_embeddings([("pub:file_a", _vec(0))])
    priv_path = _build_private(tmp_path / "private.duckdb")

    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, top_k=5, min_score=0.9,
                             budgets={"CodeEntity": 30, "Task": 60, "PR": 20, "Path": 1})
    assert result["by_type"]["Path"] == 1
    with Store.open(priv_path, scope="private", read_only=True) as priv:
        ids = {r[0] for r in priv.con.execute("SELECT id FROM nodes WHERE type='Path'").fetchall()}
        assert ids == {"pub:path_r"}  # the resolved one, even though its task was discovered 2nd


def test_pull_slice_ignores_function_level_private_nodes(tmp_path):
    pub_path = _build_public(tmp_path / "public.duckdb")
    priv_path = tmp_path / "private.duckdb"
    with Store.open(priv_path, scope="private") as priv:
        priv.insert_nodes([
            {"id": "priv:myfile.py::helper", "part": "private", "type": "CodeEntity", "title": "helper",
             "body": json.dumps({"kind": "function", "signature": "def helper()"}), "created_at": now()},
        ])
        priv.update_embeddings([("priv:myfile.py::helper", _vec(0))])  # identical to pub:file_a

    with Store.open(priv_path, scope="private") as priv, \
         Store.open(pub_path, scope="public", read_only=True) as pub:
        result = pull_slice(priv, pub, top_k=5, min_score=0.9)
    assert result["total"] == 0  # the function-level node is never used for cross-part lookup
