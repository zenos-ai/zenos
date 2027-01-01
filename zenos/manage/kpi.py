"""zenos.manage.kpi - M8: add a KPI, Objective, skill or rule.

Skill/Rule: unchanged - added once, matched to scope by area/node_type criteria on their own
body, kept current by link_applies_to() (a rerunnable linking step, same shape as M3's
similar_within, so one added once keeps reaching nodes that did not exist yet when it was added).

KPI/Objective: Mo's 2026-12-01 redesign replaces area/node_type matching with minimal-edge,
high-precision attachment (zenos.manage.attach: gather_candidates -> propose_attachment (Haiku
picks, logged) -> confirm_attachment (a manager's own approval writes the applies_to edges and
the audit entry)) - add_kpi() and add_objective() here only ever create the bare node; nothing
about "where it applies" lives in its own body anymore. An Objective is a developer's own child
goal under one KPI (a "parent" edge) - zenos.recommend.scope's applies_to() (M5) walks a matched
node's own contains-ancestors for both signals (Skill/Rule's direct edges, KPI/Objective's
attachment edges) and brings an Objective's own parent KPI along whenever the Objective itself
is reached.

Generic - no company-specific text here; the benchmark company's own KPI/rule texts are explicitly deferred to
S6 for Mo's approval (PLAN.md section 12).
"""
from __future__ import annotations

import json
from typing import Optional

from zenos.recommend.search import query_terms
from zenos.recommend.textutil import words_of
from zenos.store.schema import now

MANAGED_TYPES = ("KPI", "Skill", "Rule")
AREA_MATCHED_TYPES = ("Skill", "Rule")  # KPI moved to attach.py's own propose/confirm flow
NEGATION_WORDS = {"stop", "reduce", "decrease", "remove", "disable", "skip", "drop", "avoid",
                  "without", "no", "not", "never", "instead", "revert", "undo", "lower", "cut"}


def draft_kpi_from_text(text: str, kind: str = "KPI") -> dict:
    """{"kind", "id", "title", "text"} - a free, mechanical draft from a manager's own
    plain-language sentence (Mo, 2026-12-03's "add a KPI/objective in plain language through the
    chat"): no model call, no paraphrasing - the sentence becomes the KPI's own text verbatim
    (never rewritten, so nothing is invented), and the id/title are slugified from its first few
    words. The caller shows this draft for confirmation before ever calling add_kpi/add_objective
    - this function itself writes nothing."""
    import re

    words = re.findall(r"[A-Za-z0-9]+", text)[:6]
    slug = "_".join(w.lower() for w in words) or "goal"
    title = " ".join(w.capitalize() if w.islower() else w for w in words) or text[:40]
    return {"kind": kind, "id": slug[:40], "title": title[:80], "text": text.strip()}


def _add(store, kind: str, item_id: str, title: Optional[str], text: str,
        areas=None, agents=None, node_types=None) -> str:
    node_id = f"{kind.lower()}:{item_id}"
    body = {"text": text, "areas": list(areas or []), "agents": list(agents or []),
            "node_types": list(node_types or [])}
    store.insert_nodes([{
        "id": node_id, "part": "private", "type": kind, "title": title or item_id,
        "body": json.dumps(body), "source": "manage", "created_at": now(), "visibility": "normal",
    }])
    return node_id


def add_kpi(store, kpi_id: str, text: str, title=None) -> str:
    """Creates the bare KPI node only - attachment is zenos.manage.attach's own job now."""
    return _add(store, "KPI", kpi_id, title, text)


def add_objective(store, objective_id: str, kpi_id: Optional[str], text: str, title=None, author=None) -> str:
    """A developer's own child goal under one KPI - a "parent" edge, not a copy of the KPI's own
    text. Attachment is also zenos.manage.attach's job (an Objective is covered the same way a
    KPI is). kpi_id is optional (Mo, 2026-12-04): an R&D experiment's own Objective doesn't
    always map to an existing company KPI - skip the parent edge rather than force one."""
    node_id = f"objective:{objective_id}"
    body = {"text": text, "author": author}
    store.insert_nodes([{
        "id": node_id, "part": "private", "type": "Objective", "title": title or objective_id,
        "body": json.dumps(body), "source": "manage", "created_at": now(), "visibility": "normal",
    }])
    if kpi_id:
        store.insert_edges([{"src": node_id, "dst": kpi_id, "type": "parent",
                            "why": "objective of " + kpi_id, "source": "manage", "created_at": now()}])
    return node_id


def add_skill(store, skill_id: str, text: str, title=None, areas=None, agents=None, node_types=None) -> str:
    return _add(store, "Skill", skill_id, title, text, areas, agents, node_types)


def add_rule(store, rule_id: str, text: str, title=None, areas=None, agents=None, node_types=None) -> str:
    return _add(store, "Rule", rule_id, title, text, areas, agents, node_types)


def link_applies_to(store) -> int:
    """Rerunnable, idempotent: links every Skill/Rule's applies_to edges to every node whose
    type is in its own node_types, or whose card areas intersect its own areas. KPI/Objective are
    deliberately excluded - their own attachment is zenos.manage.attach's propose/confirm flow,
    not area/node_type matching. Returns the number of new edges added (0 on a repeat call once
    everything already matches)."""
    managers = store.con.execute(
        f"SELECT id, body FROM nodes WHERE type IN {AREA_MATCHED_TYPES} AND part = 'private'"
    ).fetchall()
    if not managers:
        return 0
    existing = {(src, dst) for src, dst in store.con.execute(
        "SELECT src, dst FROM edges WHERE type = 'applies_to'"
    ).fetchall()}
    candidates = store.con.execute(
        f"SELECT id, type, card FROM nodes WHERE part = 'private' AND type NOT IN {MANAGED_TYPES}"
    ).fetchall()

    edge_rows = []
    ts = now()
    for manager_id, body_s in managers:
        body = json.loads(body_s) if body_s else {}
        areas = set(body.get("areas") or [])
        node_types = set(body.get("node_types") or [])
        if not areas and not node_types:
            continue
        for node_id, node_type, card_s in candidates:
            if (manager_id, node_id) in existing:
                continue
            card = json.loads(card_s) if card_s else {}
            node_areas = set(card.get("areas") or [])
            if (node_types and node_type in node_types) or (areas and areas & node_areas):
                edge_rows.append({"src": manager_id, "dst": node_id, "type": "applies_to",
                                  "why": "area/type match", "source": "manage", "created_at": ts})
                existing.add((manager_id, node_id))
    if edge_rows:
        store.insert_edges(edge_rows)
    return len(edge_rows)


def find_conflicts(store, proposal_text: str, top_k: int = 5) -> list:
    """[(kpi_or_rule_id, text, shared_terms), ...] - KPIs/Rules whose own words appear in the
    proposal alongside a negation/reduction word (the proposal wants to stop/reduce/remove
    something a KPI or rule names). This flags for a person to check; it does not decide whether
    there is a real conflict."""
    proposal_words = set(words_of(proposal_text))
    if not proposal_words & NEGATION_WORDS:
        return []
    rows = store.con.execute(
        "SELECT id, body FROM nodes WHERE type IN ('KPI', 'Rule') AND part = 'private'"
    ).fetchall()
    out = []
    for node_id, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        text = body.get("text", "")
        shared = sorted(set(query_terms(text)) & proposal_words)
        if shared:
            out.append((node_id, text, shared))
    out.sort(key=lambda r: -len(r[2]))
    return out[:top_k]
