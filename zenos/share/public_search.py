"""zenos.share.public_search - ask the public graph instead of copying it (Mo, 2027-01-01).

A private server no longer downloads every accepted public pattern. It sends the embedding of
what a task asks for (a list of numbers made on this machine, never the task's text or code) to
the public graph's POST /search and keeps only the patterns that came back, in the same place
and shape the old full copy used (part 'public', type Pattern, source public_mirror:<url>), so
the prompt hints and R&D read them as before, without a network call of their own.

Who decides: a person, with `zenos public-search auto|manual|off`.
  auto    the server searches on its own for each new task and prompt - no approval each time
  manual  (the default) only when a person searches (`zenos public-search find "..."`)
  off     never contacts the public graph
The kept matches are capped (MAX_CACHED); the oldest go first, never one this graph uses."""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from zenos.connect import http_client
from zenos.share import pull_public_patterns as mirror
from zenos.store.schema import now

MODES = ("auto", "manual", "off")
DEFAULT_MODE = "manual"
SETTING_ID = "setting:public_search"
TOP_K = 8            # matches kept per search
MAX_CACHED = 2000    # public patterns kept in the private graph at most
PER_ROUND = 20       # searches one automatic round makes at most
DONE_PREFIX = "public_search_done:"


def get_setting(store) -> dict:
    """{"mode", "by", "at"}: how this private graph searches the public one."""
    row = store.get_node(SETTING_ID)
    body = json.loads(row["body"] or "{}") if row else {}
    mode = body.get("mode") if body.get("mode") in MODES else DEFAULT_MODE
    return {"mode": mode, "by": body.get("by"), "at": body.get("at")}


def set_setting(store, mode: str, by: str) -> dict:
    """A person's choice (the route is person-only)."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    body = json.dumps({"mode": mode, "by": by, "at": now().isoformat()})
    if store.get_node(SETTING_ID):
        store.update_body([(SETTING_ID, body)])
    else:
        store.insert_nodes([{"id": SETTING_ID, "part": "private", "type": "Setting", "title": "Public graph search",
                             "body": body, "source": "manage", "created_at": now(), "visibility": "normal"}])
    store.log_audit(by, "public_search_setting", target=SETTING_ID, details=mode)
    return get_setting(store)


def cached_count(store) -> int:
    return store.con.execute(
        "SELECT count(*) FROM nodes WHERE part = 'public' AND type = 'Pattern' "
        "AND source LIKE 'public_mirror:%'").fetchone()[0]


def _embed(text: str) -> list:
    from zenos.recommend.scope import _embed_model
    return [float(x) for x in _embed_model().encode([text], normalize_embeddings=True)[0]]


def search(store, public_url: str, text: str, *, lock=None, top_k: int = TOP_K, timeout: int = 10) -> dict:
    """{"found", "patterns": [{"id", "title", "score"}]} or {"error"}. The embedding and the
    request run outside lock; only keeping the matches takes it."""
    text = (text or "").strip()
    if not text:
        return {"found": 0, "patterns": []}
    public_url = public_url.rstrip("/")
    try:
        result = http_client.post(public_url + "/search", {
            "embedding": _embed(text), "top_k": top_k, "facet": "problem_kind", "full": True}, timeout=timeout)
    except ConnectionError as exc:
        return {"error": f"the public graph at {public_url} did not answer: {exc}"}
    if not isinstance(result, dict) or result.get("error"):
        return {"error": str(result.get("error")) if isinstance(result, dict) else "no answer from the public graph"}
    if not isinstance(result.get("patterns"), list):
        return {"error": f"the public graph at {public_url} is an older version without whole search matches"}
    patterns = [p for p in result["patterns"] if isinstance(p, dict)]
    try:
        if lock is None:
            keep(store, public_url, patterns)
        else:
            with lock:
                keep(store, public_url, patterns)
    except ValueError as exc:
        return {"error": f"the public graph sent a pattern this graph cannot keep: {exc}"}
    return {"found": len(patterns),
            "patterns": [{"id": p["id"], "title": _lesson(p), "score": p.get("score")} for p in patterns]}


def _lesson(pattern: dict) -> str:
    """What a person reads for a match: its lesson (situation), else its title."""
    body = pattern.get("body") if isinstance(pattern.get("body"), dict) else {}
    return body.get("situation") or pattern.get("title") or pattern["id"]


def keep(store, public_url: str, patterns: list) -> None:
    """Keeps (or refreshes) these matches; then drops the oldest past MAX_CACHED. Caller holds the lock."""
    if not patterns:
        return
    shaped = [{k: p.get(k) for k in ("id", "title", "body", "embedding", "links")} for p in patterns]
    nodes, edges, ids = mirror._changes({"patterns": shaped}, public_url, now())
    con = store.con
    con.execute("BEGIN TRANSACTION")
    try:
        mirror._replace_mirror(store, public_url, nodes, edges, ids, full=False)
        _prune(store)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    from zenos.recommend.scope import invalidate_pattern_embedding_cache
    invalidate_pattern_embedding_cache(store)


def _prune(store, limit: Optional[int] = None) -> int:
    """Drops the least recently found kept patterns past the limit - never one that something in
    this graph links to (an accepted R&D suggestion, an experiment)."""
    limit = MAX_CACHED if limit is None else limit
    # the cache's own edges: its links between public patterns, and the mark of where it came from
    own = f"(source LIKE 'public_mirror:%' OR (type = 'imported_from' AND dst = '{mirror.ORIGIN_MARKER_ID}'))"
    rows = store.con.execute(
        "SELECT id FROM nodes WHERE part = 'public' AND type = 'Pattern' AND source LIKE 'public_mirror:%' "
        f"AND id NOT IN (SELECT src FROM edges WHERE NOT {own}) "
        f"AND id NOT IN (SELECT dst FROM edges WHERE NOT {own}) "
        "ORDER BY created_at DESC, id OFFSET ?", [limit]).fetchall()
    gone = [r[0] for r in rows]
    if gone:
        store.con.execute(f"DELETE FROM edges WHERE src IN (SELECT unnest(?)) AND {own}", [gone])
        store.con.execute("DELETE FROM nodes WHERE id IN (SELECT unnest(?)) AND source LIKE 'public_mirror:%'", [gone])
    return len(gone)


def _done_key(text: str) -> str:
    return DONE_PREFIX + hashlib.sha256(" ".join(text.split()).lower().encode()).hexdigest()[:32]


def search_new(store, public_url: str, texts: list, *, lock, limit: int = PER_ROUND) -> dict:
    """The automatic round: searches each text not searched before (at most limit), and stops at
    the first failure (the public graph down) so the rest wait for the next round."""
    seen, todo = set(), []
    with lock:
        for text in texts:
            text = (text or "").strip()
            key = _done_key(text) if text else None
            if not key or key in seen:
                continue
            seen.add(key)
            if not store.con.execute("SELECT 1 FROM store_meta WHERE key = ?", [key]).fetchone():
                todo.append((key, text))
    searched = found = 0
    for key, text in todo[:limit]:
        result = search(store, public_url, text, lock=lock)
        if "error" in result:
            return {"searched": searched, "found": found, "error": result["error"]}
        searched += 1
        found += result["found"]
        with lock:
            store.con.execute("DELETE FROM store_meta WHERE key = ?", [key])
            store.con.execute("INSERT INTO store_meta VALUES (?, ?)", [key, now().isoformat()])
    return {"searched": searched, "found": found, "waiting": max(0, len(todo) - limit)}
