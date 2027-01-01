"""zenos.public.privacy - the privacy check `zenos push` runs before showing its preview, and
zenos.public.server runs again before accepting a push (Mo, 2026-12-06: "same check client-side
... and server-side", never trust the client alone). Same function, same four checks, on both
sides - the only difference is where the dictionary came from: the client builds it fresh from
the organisation's own private graph (zenos.connect.server's own /privacy_dictionary, which
never leaves that server except into this one check); the server receives the same terms inside
the one push request that needs them, uses them once, never stores them.

The dictionary check is a flat word-boundary regex over every term, which is fine for the sizes
an MVP pilot sees (thousands of identifiers) but would need a trie/Aho-Corasick for a real
company's full graph - noted, not built, since nothing here has hit that scale yet.
"""
from __future__ import annotations

import re

_PATH_RE = re.compile(r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,6}\b")
_EMAIL_RE = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+")
_URL_RE = re.compile(r"https?://\S+")
# Common API/token key prefixes (Anthropic, AWS, GitHub, Slack, ...) - a generic secret-shaped
# run of base62/underscore/hyphen characters right after one of these is flagged regardless of
# which provider it's actually for.
_SECRET_RE = re.compile(r"\b(?:sk-|AKIA|ghp_|gho_|xox[baprs]-|AIza)[A-Za-z0-9_\-]{8,}\b")


def redact_secrets(text: str) -> str:
    """text with anything shaped like an API key blanked out - for text a person typed or a tool
    printed that is about to be stored."""
    return _SECRET_RE.sub("[secret removed]", text)


def find_leaks(text: str, dictionary: "list | None" = None) -> list:
    """[{"kind": "path"|"email"|"url"|"secret"|"internal_name", "match": str}, ...] - every
    occurrence found, not deduplicated (a caller that only wants a yes/no should use is_clean)."""
    findings = []
    for kind, pattern in (("path", _PATH_RE), ("email", _EMAIL_RE), ("url", _URL_RE), ("secret", _SECRET_RE)):
        findings.extend({"kind": kind, "match": m.group(0)} for m in pattern.finditer(text))
    terms = [t for t in (dictionary or []) if t]
    if terms:
        term_re = re.compile(r"\b(" + "|".join(re.escape(t) for t in terms) + r")\b")
        findings.extend({"kind": "internal_name", "match": m.group(0)} for m in term_re.finditer(text))
    return findings


def is_clean(text: str, dictionary: "list | None" = None) -> bool:
    return not find_leaks(text, dictionary)


# Mo, 2026-12-07: "drop dictionary words that are also common in the public graph (same
# document-frequency rule as the R&D matching), keep real identifiers". Same SHAPE of rule as
# zenos.recommend.scope._too_common (a pool-size floor, then a frequency ratio) - different
# constants, measured, not copied: _too_common's own 0.2 is tuned for a few-hundred-node company
# pool; checked against the real public graph (72,261 CodeEntity/Document titles), even a
# thoroughly generic word like "utils" only reaches ~1.7% of titles ("client" ~0.7%, "readme"
# ~0.8%, "create" ~0.3%) - 0.2 would never fire there, so this rule uses a ratio sized to that
# pool's own actual distribution instead. A genuinely company-specific term like a product name
# measured two orders of magnitude rarer (~0.02%) in the same check, confirming the two groups
# really do separate at this scale.
_PUBLIC_COMMON_POOL_FLOOR = 1000
_PUBLIC_COMMON_RATIO = 0.001


def _public_title_word_doc_freq(public_store) -> "tuple[dict, int]":
    from zenos.recommend.textutil import words_of

    rows = public_store.con.execute(
        "SELECT title FROM nodes WHERE type IN ('CodeEntity', 'Document') AND title IS NOT NULL"
    ).fetchall()
    freq: dict = {}
    for (title,) in rows:
        for w in set(words_of(title)):
            freq[w] = freq.get(w, 0) + 1
    return freq, len(rows)


def filter_common_dictionary_terms(terms: list, public_store) -> list:
    """Drops a dictionary term that is, on its own, a single plain word (not a path, not a
    multi-word identifier - words_of(term) resolves to exactly one word) and that word is common
    across the public graph's own titles - "client", "settings", "utils", "README" and the like.
    A multi-word or compound identifier (e.g. "_compute_internal_billing_total") is never
    touched here, regardless of how common any one of its own parts might be - only the exact
    bare-word case this was written for."""
    from zenos.recommend.textutil import words_of

    freq, total = _public_title_word_doc_freq(public_store)
    if total <= _PUBLIC_COMMON_POOL_FLOOR:
        return list(terms)

    kept = []
    for term in terms:
        words = set(words_of(term))
        if len(words) == 1:
            (word,) = words
            if freq.get(word, 0) > total * _PUBLIC_COMMON_RATIO:
                continue
        kept.append(term)
    return kept


# ---- names from the whole private graph, and text that leads back to one private node ----

_NAME_KEYS = ("dev", "by", "repo", "file", "agent_name", "author", "owner", "person")
_SPLIT = re.compile(r"::|[/\\]")


def private_names(store, config: "dict | None" = None) -> list:
    """Every name the organisation's private graph holds, whatever the node's type: short titles
    (files, functions, documents, tasks, people, teams), the parts of node ids and paths, and
    the people and places named in node bodies (who wrote it, which repo or file). Sentences
    are not names; a public-common single word is dropped later (filter_common_dictionary_terms)."""
    import json

    found = set()

    def add(value):
        value = str(value or "").strip()
        if 2 < len(value) <= 80 and len(value.split()) <= 3:
            found.add(value)

    for node_id, node_type, title, body_s in store.con.execute(
            "SELECT id, type, title, body FROM nodes WHERE part = 'private'").fetchall():
        if node_type in ("CodeEntity", "Document"):
            # a function `count` or a section "Counting" is an ordinary word, not a name: code and
            # documents name themselves with what makes them theirs (OrderTotals, retry_upload, form.py)
            if not re.fullmatch(r"[A-Za-z][a-z]*", str(title or "")):
                add(title)
        elif not re.fullmatch(r"[a-z]+", str(title or "")):
            add(title)  # a one-word lowercase title of a task or a note ("tests") is a common word
        tail = node_id.split(":", 1)[-1]
        for piece in _SPLIT.split(tail):  # a plain lowercase word ("tests", "src") is a folder, not a name
            if not re.fullmatch(r"[a-z]+", piece):
                add(piece)
                stem = piece.rsplit(".", 1)[0] if "." in piece else ""
                add(stem if not re.fullmatch(r"[a-z]+", stem) else None)
        try:
            body = json.loads(body_s or "{}")
        except (TypeError, ValueError):
            body = {}
        if isinstance(body, dict):
            for key in _NAME_KEYS:
                value = body.get(key)
                for item in (value if isinstance(value, list) else [value]):
                    if not isinstance(item, str):
                        continue
                    pieces = _SPLIT.split(item)
                    if len(pieces) == 1:
                        add(item.split(" (")[0])  # a person or a repo: "ann (agent)" -> "ann"
                        continue
                    for piece in pieces:  # a path: its folders named like plain words are not names
                        if not re.fullmatch(r"[a-z]+", piece):
                            add(piece)
                            stem = piece.rsplit(".", 1)[0] if "." in piece else ""
                            add(stem if not re.fullmatch(r"[a-z]+", stem) else None)
    for name in (config or {}).get("repos") or {}:
        add(name)
    add((config or {}).get("org"))
    return sorted(found)


# Text "leads back" to one private node when it is this close to that node's own description and
# clearly closer to it than to any other: a reader who sees the published text could tell which
# file of the company it is about. Starting values; zenos.share.measure gives them per graph.
LEAD_MIN = 0.75
LEAD_GAP = 0.1


def lead_back(text: str, store, model=None, min_similarity: "float | None" = None,
              gap: "float | None" = None) -> "str | None":
    """The id of the one private node the text points to, or None."""
    ids, matrix = [], None
    for node_type in ("CodeEntity", "Document"):
        found_ids, found = store.get_embeddings(node_type, part="private")
        if len(found_ids):
            import numpy as np
            ids += list(found_ids)
            matrix = found if matrix is None else np.vstack([matrix, found])
    if matrix is None or len(ids) < 2:
        return None
    if model is None:
        from zenos.recommend.scope import _embed_model
        model = _embed_model()
    vector = model.encode([text], normalize_embeddings=True)[0]
    import numpy as np
    norms = np.linalg.norm(matrix, axis=1) * (np.linalg.norm(vector) or 1.0)
    sims = (matrix @ vector) / np.where(norms == 0, 1.0, norms)
    order = np.argsort(-sims)
    best, second = float(sims[order[0]]), float(sims[order[1]])
    if best >= (LEAD_MIN if min_similarity is None else min_similarity) and best - second >= (LEAD_GAP if gap is None else gap):
        return ids[int(order[0])]
    return None
