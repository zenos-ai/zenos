"""zenos.share.pull - M4: import a public slice into a private file by similarity to the
company's own nodes.

Path is the primary thing pulled - it's the tested-path recommendation unit PLAN.md M5 actually
uses ("the closest successful Path nodes"), and AgentRun's own data is already a strict subset of
its Path's body (both come from the same run; paths.parquet is the richer superset, per Phase
13's extract_paths.py) - so AgentRun is never pulled as its own node. CodeEntity matches are the
entry point ("the link to tasks/PRs"): used to find Tasks/PRs via changed/tests edges, whose
Paths (task_run edges) are what actually fill most of the slice. Only file-level private
CodeEntity nodes (body.kind == "module") are matched against the public pool - function/class
nodes stay in the private graph for exact locations (M5 ranking item 1) but a bare signature with
no docstring matches on name coincidence (confirmed in the S2 hand-check), so they're not used
for cross-part lookup.

Per-type budgets, not one shared cap, so Path is never starved by CodeEntity/Task matches eating
the whole budget first. Within the Path budget, every resolved=True candidate found anywhere in
the match set is imported before any unresolved one (a single global pass, not per-task) - M5
only ever recommends resolved paths, so this maximises how many of the limited slots are usable.

Task/PR/Path from the company's own repos are never imported (zenos.share.own_repos: the repos in
the private graph, plus own_repos if given) - the "don't import your own future" rule, with no
date comparison (the public graph has no date field yet).

Patents are excluded entirely - no similar edges, never matched, never pulled (analogies are a
separate, optional S6 feature behind its own gate).

The public store is only ever read here. Nothing is written back to it - "private nodes never
leave the private part" by construction (there's nothing in this module that calls insert_nodes
or insert_edges on a public-scope Store).
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from zenos.link.similar import chunked_topk
from zenos.share.own_repos import is_own_pattern, own_repo_keys, repo_keys
from zenos.store.schema import NODE_COLUMNS, now

PACKAGE_VERSION = "zenos-public-s1"

DEFAULT_TOP_K = 5
DEFAULT_MIN_SCORE = 0.45
# CodeEntity is mainly the link to tasks/PRs, not the point of the slice - kept small on purpose.
# Path is the primary target and gets the largest budget so it's never starved.
DEFAULT_BUDGETS = {"CodeEntity": 30, "Task": 60, "PR": 20, "Path": 200}

_EXCLUDED_TYPES = {"Patent", "AgentRun"}


def _content_hash(node_row: dict) -> str:
    canon = json.dumps(
        {"id": node_row["id"], "type": node_row["type"], "title": node_row["title"],
         "body": node_row.get("body"), "card": node_row.get("card")},
        sort_keys=True, default=str,
    )
    return hashlib.sha256(canon.encode()).hexdigest()


def _fetch_node(public_store, node_id: str) -> Optional[dict]:
    rows = public_store.con.execute(
        f"SELECT {', '.join(NODE_COLUMNS)} FROM nodes WHERE id = ?", [node_id]
    ).fetchall()
    return dict(zip(NODE_COLUMNS, rows[0])) if rows else None


def _file_level_embeddings(store, part: str):
    """Like Store.get_embeddings("CodeEntity", part=part) but restricted to file-level nodes
    (body.kind == "module", or no "kind" key at all - true of every public CodeEntity, which
    has no function/class granularity to begin with)."""
    import numpy as np

    rows = store.con.execute(
        "SELECT id, body, embedding FROM nodes WHERE type = 'CodeEntity' AND part = ? "
        "AND embedding IS NOT NULL",
        [part],
    ).fetchall()
    ids, vectors = [], []
    for id_, body_s, embedding in rows:
        body = json.loads(body_s) if body_s else {}
        if body.get("kind", "module") == "module":
            ids.append(id_)
            vectors.append(embedding)
    if not ids:
        return ids, np.zeros((0, 0), dtype="float32")
    return ids, np.array(vectors, dtype="float32")


def _tasks_of_file(public_store, file_id: str):
    """[task_id, ...] linked to a matched CodeEntity by changed or tests edges."""
    return [r[0] for r in public_store.con.execute(
        "SELECT DISTINCT src FROM edges WHERE dst = ? AND type IN ('changed', 'tests')", [file_id]
    ).fetchall()]


def _paths_of_task(public_store, task_id: str):
    """[(path_id, resolved), ...] for a task's Paths (task_run edges)."""
    rows = public_store.con.execute(
        """
        SELECT n.id, n.body FROM edges e JOIN nodes n ON n.id = e.dst
        WHERE e.src = ? AND e.type = 'task_run' AND n.type = 'Path'
        """,
        [task_id],
    ).fetchall()
    out = []
    for path_id, body_s in rows:
        resolved = bool(json.loads(body_s).get("resolved")) if body_s else False
        out.append((path_id, resolved))
    return out


def pull_slice(
    private_store, public_store, node_types=("CodeEntity",),
    top_k: int = DEFAULT_TOP_K, min_score: float = DEFAULT_MIN_SCORE,
    budgets: Optional[dict] = None, own_repos: Optional[set] = None,
) -> dict:
    """Pulls a public slice into private_store. Returns {"by_type": {...}, "total": n}."""
    if private_store.scope != "private":
        raise ValueError("pull_slice writes into a private store; open it with scope='private'")
    if public_store.scope != "public":
        raise ValueError("pull_slice reads from a public store; open it with scope='public'")

    remaining = dict(DEFAULT_BUDGETS if budgets is None else budgets)
    already = {r[0] for r in private_store.con.execute("SELECT id FROM nodes").fetchall()}
    own_repos = own_repo_keys(private_store) | repo_keys(own_repos or [])
    ts = now()
    imported_rows, edge_rows, imported_ids = [], [], set()

    def try_import(node_id, trigger_id, why, score):
        if node_id in already or node_id in imported_ids:
            return
        row = _fetch_node(public_store, node_id)
        if row is None or row["type"] in _EXCLUDED_TYPES or remaining.get(row["type"], 0) <= 0:
            return
        if row["type"] in ("Task", "PR", "Path") and own_repos:
            body = json.loads(row["body"]) if row["body"] else {}
            if is_own_pattern(body, own_repos):
                return
        imported_rows.append(row)
        imported_ids.add(node_id)
        remaining[row["type"]] -= 1
        edge_rows.append({
            "src": trigger_id, "dst": node_id, "type": "imported_from",
            "score": score, "why": why,
            "source": f"public_graph@{PACKAGE_VERSION}#{_content_hash(row)[:16]}",
            "confidence": score, "created_at": ts,
        })

    # ---- pass 1: gather candidates (CodeEntity matches ranked, Task/PR, Path with resolved flag)
    code_entity_candidates = []        # (pub_id, trigger_id, score)
    task_candidates = {}               # task_id -> (trigger_id, why)  (first trigger wins)
    path_candidates = {}               # path_id -> (trigger_id, task_id, resolved)

    for node_type in node_types:
        if node_type in _EXCLUDED_TYPES:
            continue
        if node_type == "CodeEntity":
            priv_ids, priv_matrix = _file_level_embeddings(private_store, "private")
            pub_ids, pub_matrix = _file_level_embeddings(public_store, "public")
        else:
            priv_ids, priv_matrix = private_store.get_embeddings(node_type, part="private")
            pub_ids, pub_matrix = public_store.get_embeddings(node_type, part="public")

        for priv_id, pub_id, score in chunked_topk(priv_ids, priv_matrix, pub_ids, pub_matrix, top_k, min_score):
            if node_type == "CodeEntity":
                code_entity_candidates.append((pub_id, priv_id, score))
                for task_id in _tasks_of_file(public_store, pub_id):
                    task_candidates.setdefault(task_id, (priv_id, f"changed/tested matched file {pub_id}"))
                    for path_id, resolved in _paths_of_task(public_store, task_id):
                        path_candidates.setdefault(path_id, (priv_id, task_id, resolved))
            else:
                task_candidates.setdefault(pub_id, (priv_id, f"direct match, cosine={score:.3f}"))

    # ---- pass 2: import in priority order
    for pub_id, trigger_id, score in sorted(code_entity_candidates, key=lambda x: -x[2]):
        try_import(pub_id, trigger_id, f"direct match, cosine={score:.3f}", score)

    for task_id, (trigger_id, why) in task_candidates.items():
        try_import(task_id, trigger_id, why, None)

    for path_id, (trigger_id, task_id, resolved) in sorted(
        path_candidates.items(), key=lambda kv: not kv[1][2]  # resolved=True first, globally
    ):
        try_import(path_id, trigger_id, f"path of task {task_id} (resolved={resolved})", None)

    private_store.insert_nodes(imported_rows)
    private_store.insert_edges(edge_rows)

    by_type = {}
    for row in imported_rows:
        by_type[row["type"]] = by_type.get(row["type"], 0) + 1
    return {"by_type": by_type, "total": len(imported_rows)}
