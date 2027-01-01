"""zenos.share.pull_public_patterns - C1's own local mirror of accepted public patterns (Mo,
2026-12-13): "a local mirror of accepted public patterns (no per-prompt network call)". Pulls
from zenos.public.server's own GET /patterns/accepted over HTTP, on a schedule the CALLER
controls (a CLI command or hook - see main() below - never from inside build_scope itself, the
same split zenos.connect's own hooks-vs-server design already uses). build_scope only ever reads
the mirrored copy this writes into the private store, so a prompt never waits on the public
service - confirmed by tests/test_c1_public_patterns.py's own "public server down" timing test.

Same provenance shape as zenos.share.pull's own precedent (imported_from edges, version+hash in
the edge's own source field) - that module pulls a matched slice keyed to private nodes that
resemble something public; this one mirrors public Pattern nodes wholesale (nothing in the
private graph "matches" a pattern the way a CodeEntity matches another CodeEntity - patterns are
recommended against a PROMPT, not a stored node), so there is no natural "trigger" node. The edge
goes from the mirrored pattern to a stable marker id ("public_graph:patterns") instead - private
stores (unlike public ones) never check that an edge's own src/dst already exist, so this needs
no node of its own."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Optional

from zenos.connect import http_client
from zenos.public.pattern import LINK_TYPES
from zenos.store.schema import now

PACKAGE_VERSION = "zenos-public-c1"
ORIGIN_MARKER_ID = "public_graph:patterns"


def _content_hash(pattern_id: str, body: dict) -> str:
    canon = json.dumps({"id": pattern_id, "body": body}, sort_keys=True, default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


def sync_public_patterns(private_store, public_url: str, since: Optional[str] = None, timeout: int = 10) -> dict:
    """Resume from the server version, or synced_at for timestamp-only servers.

    An explicit since is a manual partial import and never advances the automatic cursor.
    """
    if private_store.scope != "private":
        raise ValueError("sync_public_patterns writes into a private store; open it with scope='private'")

    public_url = public_url.rstrip("/")
    key = "public_patterns:" + public_url
    con = private_store.con
    try:
        cursor_sql = "SELECT value FROM store_meta WHERE key = ?"
        row = con.execute(cursor_sql, [key]).fetchone()
        cursor = json.loads(row[0]) if row else None
        if since:
            # Preserve the old explicit timestamp import option for operators.
            params = {"since": since}
            endpoint = "/patterns/accepted"
        elif cursor and "since" in cursor:
            # Keep using the timestamp protocol with an older public service until it is upgraded.
            params = cursor
            endpoint = "/patterns/accepted"
        else:
            # A missing cursor means a fresh install. The server treats since=0 as a
            # snapshot; later calls send the durable version cursor.
            params = {"since": (cursor or {}).get("since_version", 0)}
            endpoint = "/patterns/changes"
        try:
            result = http_client.get(public_url + endpoint, params=params, timeout=timeout)
        except ConnectionError as exc:
            if since or endpoint != "/patterns/changes" or "404" not in str(exc):
                raise
            result = {"error": "Not Found"}
        if (not since and endpoint == "/patterns/changes" and isinstance(result, dict)
                and result.get("error") in {"Not Found", "not found"}):
            endpoint = "/patterns/accepted"
            legacy_params = cursor if cursor and "since" in cursor else None
            result = http_client.get(public_url + endpoint, params=legacy_params, timeout=timeout)
        if not isinstance(result, dict) or "error" in result:
            raise ValueError("invalid public pattern response")
        next_cursor = _next_cursor(result, None if since else cursor)
        ts = now()
        nodes, edges, ids = _changes(result, public_url, ts)
        full = not since and (cursor is None or result.get("reset") is True)
        con.execute("BEGIN TRANSACTION")
        try:
            if con.execute(cursor_sql, [key]).fetchone() != row:
                raise ValueError("public pattern cursor changed during pull")
            if full or ids:
                _replace_mirror(private_store, public_url, nodes, edges, ids, full=full)
            if next_cursor and not since:
                con.execute("DELETE FROM store_meta WHERE key = ?", [key])
                con.execute("INSERT INTO store_meta VALUES (?, ?)", [key, json.dumps(next_cursor)])
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    except Exception as exc:
        # A scheduled pull must never raise into a hook.
        return {"error": str(exc)}

    if full or ids:
        from zenos.recommend.scope import invalidate_pattern_embedding_cache
        invalidate_pattern_embedding_cache(private_store)
    return {"synced": len(nodes), "synced_at": result.get("synced_at") or ts.isoformat(),
            "version": result.get("version")}


def _timestamp(value):
    # Python 3.10 expects an explicit offset for UTC.
    return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _next_cursor(result, params):
    if "synced_at" in result:
        stamp = _timestamp(result["synced_at"])
        if params and "since" in params and stamp < _timestamp(params["since"]):
            raise ValueError("stale sync timestamp")
    if "version" in result:
        version = result["version"]
        previous = (params or {}).get("since_version", 0)
        if (type(version) is not int or version < 0
                or (version < previous and result.get("reset") is not True)):
            raise ValueError("invalid or stale public pattern version")
        return {"since_version": version}
    if params and "since_version" in params:
        raise ValueError("missing public pattern version")
    if "synced_at" in result:
        return {"since": result["synced_at"]}
    if params:
        raise ValueError("missing sync timestamp")
    # Older unversioned snapshots can be imported but cannot establish a cursor.
    return None


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


def _changes(result, public_url, ts):
    patterns = result.get("patterns")
    tombstones = result.get("tombstones", result.get("deleted", []))
    if not isinstance(patterns, list) or not isinstance(tombstones, list):
        raise ValueError("invalid public pattern changes")
    ids = set()
    for item in tombstones:
        deleted = item.get("id") if isinstance(item, dict) else item
        if not _valid_id(deleted):
            raise ValueError("invalid tombstone")
        ids.add(deleted)
    node_rows, edge_rows = [], []
    for p in patterns:
        pattern_id, body, embedding = p["id"], p["body"], p.get("embedding")
        if not _valid_id(pattern_id) or pattern_id in ids or not isinstance(body, dict):
            raise ValueError("invalid or conflicting public pattern")
        if p.get("title") is not None and not isinstance(p["title"], str):
            raise ValueError("invalid pattern title")
        if embedding is not None and (not isinstance(embedding, list) or any(
                type(x) not in (float, int) or not math.isfinite(x) for x in embedding)):
            raise ValueError("invalid pattern embedding")
        ids.add(pattern_id)
        content_hash = _content_hash(pattern_id, body)
        node_rows.append({
            "id": pattern_id, "part": "public", "type": "Pattern",
            "title": p.get("title") or pattern_id, "body": json.dumps(body),
            "embedding": embedding, "source": f"public_mirror:{public_url}",
            "created_at": ts, "visibility": "normal",
        })
        for link in p.get("links") or []:
            if not isinstance(link, dict) or link.get("type") not in LINK_TYPES or not _valid_id(link.get("dst")):
                raise ValueError("invalid public pattern link")
            edge_rows.append({
                "src": pattern_id, "dst": link["dst"], "type": link["type"], "score": link.get("score"),
                "why": link.get("why"), "source": f"public_mirror:{public_url}", "confidence": None, "created_at": ts})
        edge_rows.append({
            "src": pattern_id, "dst": ORIGIN_MARKER_ID, "type": "imported_from",
            "score": None, "why": "local mirror of an accepted public pattern",
            "source": f"public_graph@{PACKAGE_VERSION}#{content_hash[:16]}",
            "confidence": None, "created_at": ts,
        })

    return node_rows, edge_rows, list(ids)


def _replace_mirror(store, public_url, nodes, edges, ids, full):
    # A full pull replaces this configured mirror even when its URL changed.
    where = "part = 'public' AND type = 'Pattern' AND source LIKE 'public_mirror:%'"
    args = []
    if not full:
        where += " AND source = ? AND id IN (SELECT unnest(?))"
        args.extend(["public_mirror:" + public_url, ids])
    store.con.execute(
        "DELETE FROM edges WHERE type = 'imported_from' AND dst = ? "
        f"AND src IN (SELECT id FROM nodes WHERE {where})", [ORIGIN_MARKER_ID, *args])
    store.con.execute(
        "DELETE FROM edges WHERE type IN (SELECT unnest(?)) AND source LIKE 'public_mirror:%' "
        f"AND src IN (SELECT id FROM nodes WHERE {where})", [list(LINK_TYPES), *args])
    store.con.execute(f"DELETE FROM nodes WHERE {where}", args)
    if nodes and store.node_ids_present([node["id"] for node in nodes]):
        raise ValueError("pattern id conflicts with an existing node")
    store.insert_nodes(nodes)
    store.insert_edges(edges)


def main():
    import argparse

    from zenos.connect import config as config_mod
    from zenos.store.schema import Store

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--private-store", required=True, help="This organisation's own private "
                    "DuckDB file to mirror accepted patterns into.")
    ap.add_argument("--public-url", default=None, help="The public service's own base URL "
                    "(default: the workspace setting, else https://graph.zenos.ai).")
    ap.add_argument("--since", default=None, help="Only patterns updated after this ISO "
                    "timestamp (default: resume the saved cursor).")
    args = ap.parse_args()
    public_url = args.public_url or config_mod.public_url(config_mod.find_config())

    store = Store.open(args.private_store, scope="private")
    try:
        result = sync_public_patterns(store, public_url, since=args.since)
    finally:
        store.close()
    if "error" in result:
        print(f"zenos public-patterns sync: failed for {public_url}: {result['error']}; "
              "the existing local mirror remains available offline.")
    else:
        cursor = f" (version {result['version']})" if result.get("version") is not None else ""
        print(f"Synced {result['synced']} accepted pattern(s) from {public_url}{cursor} "
              f"at {result['synced_at']}.")


if __name__ == "__main__":
    main()
