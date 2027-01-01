"""zenos.store.zns - the .zns format (MVP_STATUS_AND_PLAN.md section 8, "Item 2 design"): a
versioned, deterministic text mirror of the graph a company's DuckDB store holds, meant to live
in a local folder or a GitHub repo - DuckDB stays a rebuildable local cache, never committed.

export_zns(store, zns_dir) writes it; rebuild_zns(zns_dir, store) reads it back into a store
(fresh or not - either way, every id this run produces replaces whatever that id held before).
Both are pure store/filesystem functions, no HTTP - zenos.connect.server's /export and /rebuild
routes are thin callers (the single-writer rule still applies: only the server process opens a
company's real DuckDB file for writing, so these run there, not in a separate CLI process, except
the explicit disaster-recovery case where the DuckDB file is simply gone and there is nothing to
conflict with).

Format (Mo, 2026-12-06, revised same day - no timestamps/zenos version per file, since that would
make an unchanged graph produce different bytes on every export):
  <zns_dir>/manifest.json           {"zns_version": 1} - the only versioning; sort_keys, so it
                                     is the same one line every time.
  <zns_dir>/.gitattributes          "*.jsonl merge=union" - zenos writes it, never commits it;
                                     zenos init writes it too, for a workspace whose org has no
                                     .zns yet.
  <zns_dir>/nodes/<Type>.jsonl       one JSON object per line, sorted by id - most types.
  <zns_dir>/nodes/<Type>/<repo>.jsonl   sharded per repo instead, for a type with more rows than
                                     SHARD_THRESHOLD (CodeEntity/Document, on any real company).
                                     A node whose body carries no "repo" (zenos import's own
                                     standalone docs) shards under "_none".
  <zns_dir>/edges/<type>.jsonl       one JSON object per line, sorted by (src, dst).
  <zns_dir>/deleted.jsonl            {"id": ..., "deleted_at": ...} per node id this folder used
                                     to have and the store no longer does - append-only, never
                                     rewritten, so two branches' own deletions both survive a git
                                     union merge of this file. rebuild_zns excludes every id in
                                     here even if a stale copy of it still sits in a type file
                                     (the scenario a union merge creates when only one branch saw
                                     the deletion) - deletion always wins over a surviving line,
                                     by design; this never asks whether some other branch edited
                                     that id more recently.

Every node/edge row carries updated_at now (zenos.store.schema's own migration) - on a git union
merge, two branches that each wrote their own version of the same id both survive as two lines in
the merged file; rebuild_zns keeps the newer updated_at and reports every id this happened to, so
the discarded version is never silently lost from view, only from the rebuilt store.

Deliberately not covered here: edges have no single id to key deletions on (zenos.store.schema's
own edges table has none either), so edges are a full snapshot every export, with no deleted.jsonl
of their own - a removed edge simply stops appearing in the next export, same as every node/edge
export was before this (git still shows that line disappearing from the diff).
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Optional

from zenos.store.schema import EDGE_COLUMNS, NODE_COLUMNS, Store, now

ZNS_VERSION = 1
MANIFEST_NAME = "manifest.json"
DELETED_NAME = "deleted.jsonl"
GITATTRIBUTES_NAME = ".gitattributes"
GITATTRIBUTES_CONTENT = "*.jsonl merge=union\n"

SHARD_THRESHOLD = 500  # a type with more rows than this shards one file per repo (CodeEntity/Document)
_FLOAT_COLUMNS = ("score", "weight", "importance", "confidence")
_TS_COLUMNS = ("created_at", "updated_at", "valid_until")
_JSON_COLUMNS = ("body", "card")
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"  # always microseconds - never let a 0-microsecond value drop them


def _fmt_ts(value: Optional[dt.datetime]) -> Optional[str]:
    return value.strftime(_TS_FORMAT) if value is not None else None


def _parse_ts(value: Optional[str]) -> Optional[dt.datetime]:
    return dt.datetime.strptime(value, _TS_FORMAT) if value is not None else None


def _fmt_float(value: Optional[float]) -> Optional[float]:
    return round(value, 6) if value is not None else None


def _row_to_zns(row: dict, columns: list) -> dict:
    """A DB row dict (as fetched, one key per column) -> a JSON-ready dict for one .zns line.
    embedding is dropped (recomputed on rebuild); body/card are parsed into nested objects, not
    left as JSON-in-a-string, so sort_keys normalizes their own key order too and a diff of a
    real change reads as a real change, not an escaped-string blob."""
    out = {}
    for col in columns:
        if col == "embedding":
            continue
        value = row.get(col)
        if col in _TS_COLUMNS:
            out[col] = _fmt_ts(value)
        elif col in _FLOAT_COLUMNS:
            out[col] = _fmt_float(value)
        elif col in _JSON_COLUMNS:
            out[col] = json.loads(value) if value is not None else None
        else:
            out[col] = value
    return out


def _zns_to_row(obj: dict, columns: list) -> dict:
    row = {}
    for col in columns:
        if col == "embedding":
            continue
        value = obj.get(col)
        if col in _TS_COLUMNS:
            row[col] = _parse_ts(value)
        elif col in _JSON_COLUMNS:
            row[col] = json.dumps(value, sort_keys=True) if value is not None else None
        else:
            row[col] = value
    return row


def _write_jsonl(path: Path, objs: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(obj, sort_keys=True, ensure_ascii=False) for obj in objs]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _read_jsonl(path: Path) -> list:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def ensure_gitattributes(zns_dir: "str | Path") -> bool:
    """Writes <zns_dir>/.gitattributes if it doesn't exist yet. Returns True if it wrote one.
    `zenos init`'s own bootstrap calls this - the file enables the union merge driver deleted.jsonl
    and every node/edge file depend on, and the user still has to `git add`/commit it themselves
    (zenos never commits to git)."""
    path = Path(zns_dir) / GITATTRIBUTES_NAME
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(GITATTRIBUTES_CONTENT, encoding="utf-8")
    return True


def _node_shard_key(zns_obj: dict) -> str:
    body = zns_obj.get("body") or {}
    return body.get("repo") or "_none"


def export_zns(store: Store, zns_dir: "str | Path") -> dict:
    """Writes the store's current nodes/edges to zns_dir, deterministically - exporting an
    unchanged store twice produces byte-identical files. Diffs against what zns_dir already has
    on disk (from a previous export) to find node ids that disappeared, appending them to
    deleted.jsonl; any type/shard file left with no rows is removed, not left empty, so git shows
    the loss as a deleted file, not a silent blank one.

    Returns {"nodes": n, "edges": n, "deleted": [ids newly recorded], "files": [paths written]}."""
    zns_dir = Path(zns_dir)
    zns_dir.mkdir(parents=True, exist_ok=True)
    nodes_dir, edges_dir = zns_dir / "nodes", zns_dir / "edges"

    before_ids = set()
    before_files = set(nodes_dir.rglob("*.jsonl")) if nodes_dir.exists() else set()
    for path in before_files:
        before_ids |= {obj["id"] for obj in _read_jsonl(path)}
    before_edge_files = set(edges_dir.rglob("*.jsonl")) if edges_dir.exists() else set()

    (zns_dir / MANIFEST_NAME).write_text(
        json.dumps({"zns_version": ZNS_VERSION}, sort_keys=True) + "\n", encoding="utf-8")
    ensure_gitattributes(zns_dir)

    node_rows = store.con.execute(
        f"SELECT {', '.join(NODE_COLUMNS)} FROM nodes ORDER BY id"
    ).fetchall()
    node_objs = [_row_to_zns(dict(zip(NODE_COLUMNS, r)), NODE_COLUMNS) for r in node_rows]

    by_type: dict = {}
    for obj in node_objs:
        by_type.setdefault(obj["type"], []).append(obj)

    written_files = set()
    after_ids = set()
    for node_type, objs in by_type.items():
        after_ids |= {o["id"] for o in objs}
        if len(objs) > SHARD_THRESHOLD:
            by_shard: dict = {}
            for obj in objs:
                by_shard.setdefault(_node_shard_key(obj), []).append(obj)
            for shard, shard_objs in by_shard.items():
                path = nodes_dir / node_type / f"{shard}.jsonl"
                _write_jsonl(path, sorted(shard_objs, key=lambda o: o["id"]))
                written_files.add(path)
        else:
            path = nodes_dir / f"{node_type}.jsonl"
            _write_jsonl(path, sorted(objs, key=lambda o: o["id"]))
            written_files.add(path)

    for stale in before_files - written_files:
        stale.unlink()
        _prune_empty_dirs(stale.parent, nodes_dir)

    newly_deleted = sorted(before_ids - after_ids)
    if newly_deleted:
        deleted_path = zns_dir / DELETED_NAME
        ts = _fmt_ts(now())
        with open(deleted_path, "a", encoding="utf-8") as f:
            for node_id in newly_deleted:
                f.write(json.dumps({"id": node_id, "deleted_at": ts}, sort_keys=True) + "\n")

    edge_rows = store.con.execute(
        f"SELECT {', '.join(EDGE_COLUMNS)} FROM edges ORDER BY src, dst, type"
    ).fetchall()
    edge_objs = [_row_to_zns(dict(zip(EDGE_COLUMNS, r)), EDGE_COLUMNS) for r in edge_rows]
    by_edge_type: dict = {}
    for obj in edge_objs:
        by_edge_type.setdefault(obj["type"], []).append(obj)
    written_edge_files = set()
    for edge_type, objs in by_edge_type.items():
        path = edges_dir / f"{edge_type}.jsonl"
        _write_jsonl(path, sorted(objs, key=lambda o: (o["src"], o["dst"])))
        written_edge_files.add(path)
    for stale in before_edge_files - written_edge_files:
        stale.unlink()

    return {"nodes": len(node_objs), "edges": len(edge_objs), "deleted": newly_deleted,
            "files": sorted(str(p.relative_to(zns_dir)) for p in written_files | written_edge_files)}


def _prune_empty_dirs(start: Path, stop_at: Path) -> None:
    current = start
    while current != stop_at and current.exists() and not any(current.iterdir()):
        empty = current
        current = current.parent
        empty.rmdir()


def rebuild_zns(zns_dir: "str | Path", store: Store, recompute_embeddings: bool = True) -> dict:
    """Reads zns_dir back into store - every id this run finds replaces whatever that id already
    held in store (so this also works on a store that already has other data, not only a fresh
    one). Node ids listed in deleted.jsonl are excluded even if a stale copy still sits in a type
    file. A node id with more than one surviving line (a union merge of two branches that each
    wrote their own version) keeps the one with the newer updated_at; every such id is reported,
    not just resolved silently.

    Returns {"nodes": n inserted, "edges": n inserted, "duplicates": [{"id", "kept_updated_at",
    "discarded": n}], "deleted_excluded": n}. Recomputes embeddings for every node this leaves
    without one (zenos.link.embed.fill_missing_embeddings, via the same local onnxruntime model
    zenos.recommend.scope uses - free, no key, deterministic, so a plain rebuild's own recall
    against the same tasks matches the pre-export store exactly) unless recompute_embeddings is
    False (tests that only care about node/edge fidelity skip this to stay fast)."""
    zns_dir = Path(zns_dir)
    deleted_ids = {obj["id"] for obj in _read_jsonl(zns_dir / DELETED_NAME)}

    nodes_dir = zns_dir / "nodes"
    raw_by_id: dict = {}
    for path in sorted(nodes_dir.rglob("*.jsonl")) if nodes_dir.exists() else []:
        for obj in _read_jsonl(path):
            raw_by_id.setdefault(obj["id"], []).append(obj)

    duplicates = []
    final_node_rows = []
    deleted_excluded = 0
    for node_id, versions in raw_by_id.items():
        if node_id in deleted_ids:
            deleted_excluded += 1
            continue
        if len(versions) > 1:
            versions = sorted(versions, key=lambda o: o.get("updated_at") or "")
            duplicates.append({"id": node_id, "kept_updated_at": versions[-1].get("updated_at"),
                               "discarded": len(versions) - 1})
        final_node_rows.append(_zns_to_row(versions[-1], NODE_COLUMNS))

    edges_dir = zns_dir / "edges"
    final_edge_rows = []
    for path in sorted(edges_dir.rglob("*.jsonl")) if edges_dir.exists() else []:
        for obj in _read_jsonl(path):
            final_edge_rows.append(_zns_to_row(obj, EDGE_COLUMNS))

    store.insert_nodes(final_node_rows)
    store.insert_edges(final_edge_rows)

    if recompute_embeddings:
        from zenos.link.embed import fill_missing_embeddings
        from zenos.recommend.scope import _embed_model

        fill_missing_embeddings(store, _embed_model())

    return {"nodes": len(final_node_rows), "edges": len(final_edge_rows),
            "duplicates": duplicates, "deleted_excluded": deleted_excluded}
