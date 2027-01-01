"""zenos.work.told - what agents are told, by kind, and whether they use it (Mo, 2026-12-28).

The graph is the source of truth: every message zenos watches (zenos.work.hints) is kept on its
Session node with its kind and its verdict (used, ignored, no sign), and everything here is
counted from those nodes - no side file, no hand-made list of what works.

A kind agents ignore more often than they use it - with 95% confidence (the upper end of the
Wilson interval of its use rate among the messages judged used or ignored is under one half) - is
held back: told at most once per session, so it keeps being measured and comes back by itself
once agents start using it. What the person set (rules, KPIs, objectives) is never held back, and
neither are skills: an unused skill is for the person to remove (the Skills tab).
"""
from __future__ import annotations

import json
import math
from typing import Optional

from zenos.work import board

EARLIER_WORK = "earlier work"
NOTE_KINDS = {"PATCH_SUMMARY": "what worked", "FAIL": "what failed", "FACT": "fact", "OBSERVED": "observation"}
TRIED = "what was tried"  # a solution whose tests have not passed (yet)
HOLDABLE = {EARLIER_WORK, TRIED, *NOTE_KINDS.values()}
Z = 1.96  # 95%
STATES = ("used", "ignored", "no sign", "watching")


def note_kind(note: dict) -> Optional[str]:
    """The kind of a board note that tells something about the work; None for coordination notes."""
    return NOTE_KINDS.get(str(note.get("kind") or ""))


def kind_of(store, item_id: str) -> str:
    """The kind of one told item, from the graph node it came from."""
    if item_id.startswith("btw:"):
        return EARLIER_WORK
    if item_id.startswith("note:"):
        note = board.get(store, item_id[5:]) or {}
        return note_kind(note) or str(note.get("kind") or "note").lower()
    node = store.get_node(item_id)
    return (node["type"] if node else item_id.split(":", 1)[0]).lower()


def use_by_kind(store) -> dict:
    """{kind: {"given", "used", "ignored", "no sign", "watching", "use_rate"}} over every session
    in the graph (hints still on the session, and those already folded into its counts)."""
    out = {}
    rows = store.con.execute("SELECT body FROM nodes WHERE type = 'Session' AND part = 'private'").fetchall()
    for (body_s,) in rows:
        body = json.loads(body_s or "{}")
        for hint in body.get("hints") or []:
            row = out.setdefault(hint.get("kind") or EARLIER_WORK, dict.fromkeys(("given",) + STATES, 0))
            row["given"] += 1
            row[hint.get("status") if hint.get("status") in STATES else "watching"] += 1
        for kind, counted in (body.get("told_done") or {}).items():
            row = out.setdefault(kind, dict.fromkeys(("given",) + STATES, 0))
            for key, n in counted.items():
                if key in row:
                    row[key] += n
                    row["given"] += n
    for row in out.values():
        judged = row["used"] + row["ignored"]
        row["use_rate"] = round(row["used"] / judged, 3) if judged else None
    return out


def upper(used: int, judged: int) -> float:
    """The upper end of the 95% Wilson interval of used / judged."""
    if judged == 0:
        return 1.0
    p = used / judged
    centre = p + Z * Z / (2 * judged)
    margin = Z * math.sqrt(p * (1 - p) / judged + Z * Z / (4 * judged * judged))
    return (centre + margin) / (1 + Z * Z / judged)


def held_back(store, stats: Optional[dict] = None) -> dict:
    """{kind: why} for the kinds agents measurably ignore."""
    stats = use_by_kind(store) if stats is None else stats
    out = {}
    for kind, row in stats.items():
        judged = row["used"] + row["ignored"]
        if kind in HOLDABLE and judged and upper(row["used"], judged) < 0.5:
            out[kind] = f"used {row['used']} of {judged} times it was judged"
    return out


def allow(kind: Optional[str], held: dict, sent: set) -> bool:
    """Tell it? Always, unless its kind is held back and this session was already told one."""
    if not kind or kind not in held:
        return True
    key = f"held:{kind}"
    if key in sent:
        return False
    sent.add(key)
    return True
