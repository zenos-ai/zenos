"""zenos.manage.rd_explain - what an R&D suggestion means for us, for its card (free, no model call).

For each suggestion (Mo, 2026-12-27: "as similar problem it's not clear what exactly is the issue
and what it adds to the graph"):
- helps_with: the part of our work it matched (one task of a prompt, rd_patterns.work_parts);
- shared: the distinctive words both sides use: a word found in GENERIC_SHARE or more of the
  public patterns here ("return", "list", "response") says nothing about this match;
- weak: True, with why, when its score is below this graph's typical best match - the median,
  over our work parts, of each part's best score against all the public patterns here (measured
  per graph, not a fixed number; typical_best gives it) - or when it shares fewer than
  MIN_SHARED distinctive words with the work it matched;
- source: where the pattern comes from, in words (the kind of change and, for a change in a
  public open-source project, which project; its areas, goal, whether tests confirmed it, how
  often it was seen, who contributed it). A lesson someone published stays without names;
- hidden: True when it shares no distinctive word at all with the work it matched - its score
  comes from everyday words alone, so the dashboard keeps it out of the list (Mo, 2026-12-27);
- if_accepted: the files of ours it would apply to and the exact text our agents would be told.
  Accept and Try in an experiment use these same files (planned_files).
"""
from __future__ import annotations

import re
import statistics
from collections import Counter

from zenos.manage import rd_adoption, rd_patterns

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,}")
MAX_SHARED = 4
MAX_FILES = 3
MIN_SHARED = 2
GENERIC_SHARE = 0.01  # of the public patterns here

SOURCE_KINDS = {"real_pr": "a merged change in a public project", "lesson": "a lesson others wrote and a person agreed",
                "issue": "a resolved issue in a public project", "synthetic": "an example written for zenos",
                "synthetic_bug": "an example bug written for zenos"}
OUTCOMES = {"resolved": "confirmed by tests", "unresolved": "an attempt that did not resolve it",
            "unknown": "not yet confirmed by tests", None: "not yet confirmed by tests"}


def _words(text: str) -> set:
    return {w.lower().rstrip("s") for w in _WORD.findall(text or "")}


_GENERIC: dict = {}


def _pattern_word_counts(store) -> tuple:
    """(Counter of words over the public patterns' problems and mechanisms, how many patterns),
    kept per store until the pattern count changes."""
    from zenos.recommend.scope import _pattern_facet_cache
    meta = _pattern_facet_cache(store)["meta"]
    key = (id(store), len(meta))
    if key not in _GENERIC:
        _GENERIC.clear()
        _GENERIC[key] = (Counter(w for m in meta.values() for w in _words(" ".join(filter(None, [
            m["body"].get("problem_kind"), m["body"].get("mechanism")])))), max(1, len(meta)))
    return _GENERIC[key]


def shared_words(store, ours: str, theirs: str) -> list:
    """Words in both texts that are distinctive (in under GENERIC_SHARE of the public patterns),
    rarest first."""
    counts, total = _pattern_word_counts(store)
    both = [w for w in _words(ours) & _words(theirs) if counts[w] < max(2, GENERIC_SHARE * total)]
    return sorted(both, key=lambda w: (counts[w], w))[:MAX_SHARED]


def typical_best(store, work_texts: list) -> float:
    """The median, over our work parts, of each part's best score against the public patterns."""
    from zenos.recommend.scope import _embed_model, _pattern_facet_cache
    cache = _pattern_facet_cache(store)
    if not cache["problem_ids"] or not work_texts:
        return 0.0
    vectors = _embed_model().encode(work_texts, normalize_embeddings=True)
    return round(float(statistics.median((vectors @ cache["problem_matrix"].T).max(axis=1))), 4)


def planned_files(private_store, helps_with: str, problem: str) -> list:
    """The files of ours a suggestion would apply to: the closest to the work it helps with."""
    from zenos.manage.rd_adopt import suggest_files
    named = [f["file"] for f in suggest_files(private_store, " ".join(filter(None, [helps_with, problem])), top_k=10)]
    if not named:
        return []
    found = {i for i, in private_store.con.execute(
        "SELECT id FROM nodes WHERE part = 'private' AND type IN ('CodeEntity', 'Document') "
        "AND id IN (SELECT unnest(?))", [named]).fetchall()}
    return [f for f in dict.fromkeys(named) if f in found][:MAX_FILES]


def source_text(card: dict, body: dict) -> list:
    """Where the pattern comes from, as lines a person reads."""
    kind = SOURCE_KINDS.get(card.get("source_kind") or body.get("kind"), "a public pattern")
    if (card.get("source_kind") or body.get("source_kind")) == "real_pr" and body.get("source_repo"):
        kind = f"a merged change in the public project {body['source_repo']}"
    about = ", ".join(a for a in body.get("areas") or [] if a != "other")
    first = kind + (f" · about {about}" if about else "") + (f" · goal: {body['goal']}" if body.get("goal") else "")
    seen = body.get("evidence_count") or 1
    second = " · ".join([OUTCOMES.get(card.get("outcome"), str(card.get("outcome"))),
                         "seen once" if seen == 1 else f"seen {seen} times"]
                        + ([f"from {', '.join(card['contributors'])}"] if card.get("contributors") else []))
    return [first, second]


def explain(private_store, store, suggestions: list) -> list:
    """The suggestions with helps_with, shared, weak, typical_best, source and if_accepted added."""
    import json
    from zenos.manage.rd_adopt import MARK, skill_text
    if not suggestions:
        return suggestions
    work = [t["text"] for t in rd_patterns._company_work_texts(private_store)]
    typical = typical_best(store, work)
    env = rd_adoption.environment(private_store)
    out = []
    for s in suggestions:
        node = store.get_node(s["id"]) or {}
        body = json.loads(node.get("body") or "{}")
        helps = s.get("matched_text") or ""
        theirs = " ".join(filter(None, [s.get("situation") or s.get("problem_kind"), s.get("mechanism"),
                                        s.get("principle")]))
        files = planned_files(private_store, helps, s.get("problem_kind") or "")
        shared = shared_words(store, helps, theirs)
        why_weak = ([f"its score is below this graph's typical best match ({typical:.2f})"]
                    if s.get("score", 0) < typical else []) + \
                   ([f"it shares {len(shared) or 'no'} distinctive word{'' if len(shared) == 1 else 's'} with this work"]
                    if len(shared) < MIN_SHARED else [])
        out.append({**s, "helps_with": helps, "shared": shared, "weak": bool(why_weak), "hidden": not shared,
                    "why_weak": "; ".join(why_weak), "typical_best": typical,
                    "source": source_text(s, body),
                    "if_accepted": {"files": files, "text": f"{MARK} (<you>): {skill_text(body)}"}})
        out[-1].update(rd_adoption.recommend(out[-1], body, env))
    return out
