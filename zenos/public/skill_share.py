"""zenos.public.skill_share - which of this organisation's Skills and Rules may become lessons for
the public graph, and this organisation's own names (PLAN.md section 17, step 7).

A Skill or Rule a person approved is published only as a lesson (zenos.manage.lesson_suggest):
the user's AI writes it in general words ("Before a release, run the database migrations on a copy
of production first"), the scan there refuses this organisation's names, and the person agrees
before anything leaves (zenos publish). A skill that came from the public graph is never offered
back as this organisation's own.
"""
from __future__ import annotations

import json
import re
from collections import Counter

KINDS = ("Skill", "Rule")


def publishable(store) -> list:
    """Approved Skills and Rules of the private part, newest first, each with whether it was
    already published ("published_as": the public id, or None)."""
    rows = store.con.execute(
        "SELECT id, type, title, body FROM nodes WHERE part = 'private' AND type IN ('Skill', 'Rule') "
        "ORDER BY created_at DESC").fetchall()
    out = []
    for node_id, kind, title, body_s in rows:
        body = json.loads(body_s or "{}")
        if body.get("origin") == "public_graph":
            continue  # came from the public graph: never sent back as this organisation's own
        out.append({"id": node_id, "kind": kind, "title": title, "text": body.get("text") or "",
                    "published_as": body.get("published_as")})
    return out


def names(config: dict) -> list:
    """The organisation's own names: its org and repo names, and each repo name's parts that are
    a name rather than a common word (a part shared by two or more repos, e.g. the product name
    in "product-client" and "product-admin")."""
    found = {str(config.get("org") or "").strip()} | {str(r) for r in (config.get("repos") or {})}
    parts = Counter(p for r in (config.get("repos") or {}) for p in set(re.split(r"[-_.]", str(r).lower())) if len(p) > 2)
    found |= {p for p, n in parts.items() if n >= 2}
    return sorted(n for n in found if n and len(n) > 2)


def push_dictionary(dictionary: list, own_names: list) -> list:
    """The dictionary sent with the push, so the public service's own repeat of the scan also
    catches the names in other cases."""
    variants = {v for n in own_names for v in (n, n.lower(), n.upper(), n.title(), n.capitalize())}
    return sorted(set(dictionary) | variants)
