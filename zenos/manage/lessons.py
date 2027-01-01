"""zenos.manage.lessons - the private graph's record of lessons proposed for the public graph
(PLAN.md section 17, step 7a).

A LessonProposal node is private. It holds the lesson exactly as it would be published, links
("learned_from") to the private nodes it was made from, and its status with every change: who,
when, why. Statuses: proposed -> agreed -> published, or dropped at any point before published.
The same sources are never proposed twice (a dropped proposal stays, so it is not offered again).
Only a person agrees, publishes or drops (the hooks refuse an agent's command).
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from zenos.public import lesson as lesson_shape
from zenos.store.schema import now

TYPE = "LessonProposal"
NEXT = {"proposed": ("agreed", "dropped"), "agreed": ("published", "dropped"), "published": (), "dropped": ()}


def _id(sources: list) -> str:
    return "lesson_proposal:" + hashlib.sha256("|".join(sorted(set(sources))).encode()).hexdigest()[:16]


def _read(store, proposal_id: str) -> Optional[dict]:
    node = store.get_node(proposal_id)
    if node is None or node.get("type") != TYPE:
        return None
    return {"id": proposal_id, **json.loads(node.get("body") or "{}")}


def already_proposed(store, sources: list) -> bool:
    return store.get_node(_id(sources)) is not None


def propose(store, lesson: dict, sources: list, by: str = "zenos") -> str:
    """Records a proposal (status "proposed") for the lesson made from these private nodes.
    Returns its id; the same sources give the same id, and an existing proposal is left as it is."""
    sources = sorted(set(sources))
    if not sources:
        raise ValueError("a lesson is proposed from at least one node of the graph")
    problems = lesson_shape.validate(lesson)
    if problems:
        raise ValueError("not a valid lesson: " + "; ".join(problems))
    missing = sorted(set(sources) - store.node_ids_present(sources))
    if missing:
        raise ValueError(f"not in this graph: {', '.join(missing)}")
    proposal_id = _id(sources)
    if store.get_node(proposal_id) is not None:
        return proposal_id
    ts = now()
    body = {"lesson": lesson, "sources": sources, "status": "proposed",
            "history": [{"status": "proposed", "by": by, "at": ts.isoformat()}]}
    store.insert_nodes([{"id": proposal_id, "part": "private", "type": TYPE, "title": lesson["problem_kind"][:200],
                         "body": json.dumps(body), "source": "lessons", "created_at": ts, "visibility": "normal"}])
    store.insert_edges([{"src": proposal_id, "dst": s, "type": "learned_from", "created_at": ts} for s in sources])
    store.log_audit(by, "lesson_proposed", target=proposal_id)
    return proposal_id


def decide(store, proposal_id: str, status: str, by: str, reason: Optional[str] = None,
           lesson: Optional[dict] = None, public_id: Optional[str] = None) -> dict:
    """Moves a proposal on. agreed may carry the lesson as the person edited it: what is then
    published is exactly that. published needs the public id it got."""
    found = _read(store, proposal_id)
    if found is None:
        raise ValueError(f"no lesson proposal {proposal_id}")
    if status not in NEXT.get(found["status"], ()):
        raise ValueError(f"{proposal_id} is {found['status']}: it cannot become {status}")
    if not by:
        raise ValueError("who decides is required")
    if lesson is not None:
        if status != "agreed":
            raise ValueError("the lesson can only change when it is agreed")
        problems = lesson_shape.validate(lesson)
        if problems:
            raise ValueError("not a valid lesson: " + "; ".join(problems))
        found["lesson"] = lesson
    if status == "published" and not public_id:
        raise ValueError("a published lesson needs its public id")
    entry = {"status": status, "by": by, "at": now().isoformat()}
    if reason:
        entry["reason"] = reason
    if public_id:
        entry["public_id"] = public_id
        found["public_id"] = public_id
    found["status"] = status
    found["history"].append(entry)
    body = {k: v for k, v in found.items() if k != "id"}
    store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), proposal_id])
    store.log_audit(by, f"lesson_{status}", target=proposal_id, details=reason or public_id)
    return found


def proposals(store, status: Optional[str] = None) -> list:
    rows = store.con.execute(f"SELECT id FROM nodes WHERE type = '{TYPE}' AND part = 'private' ORDER BY created_at").fetchall()
    found = [_read(store, i) for i, in rows]
    return [p for p in found if status is None or p["status"] == status]


def imports(store) -> list:
    """Every lesson or pattern taken in from the public graph, with its source and who accepted it."""
    rows = store.con.execute(
        "SELECT n.id, n.body, e.dst, e.source, e.created_at FROM nodes n JOIN edges e ON e.src = n.id "
        "AND e.type = 'imported_from' WHERE n.part = 'private' ORDER BY e.created_at").fetchall()
    out = []
    for node_id, body_s, public_id, source, at in rows:
        body = json.loads(body_s or "{}")
        out.append({"node": node_id, "public_id": public_id, "source": source, "at": str(at),
                    "accepted_by": body.get("accepted_by"), "from": (body.get("provenance") or {}).get("from")})
    return out
