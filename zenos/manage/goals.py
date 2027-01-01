"""zenos.manage.goals - objectives for the whole project, delivered to every agent.

Who sets what (Mo, 2027-01-01): a person on their own server (not a company's) sets objectives
only; the word KPI is not used there. On a company's server (members required) its managers set the
KPIs, and anyone sets objectives, each serving one of those KPIs. Agents get the objectives, each
with the KPI it serves; a KPI on its own is not sent.

A KPI attached to files (zenos.manage.attach) reaches an agent only through those files. A
project goal applies to all work: every session gets its full text once, at its next contact with
the server (session start, prompt, or the end of any tool call), so a session that is already
running gets it too. Which goals a session has received is kept on the session itself, so a
server restart neither repeats nor loses one. No model call anywhere here.
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Optional

from zenos.manage.kpi import add_kpi, add_objective, draft_kpi_from_text
from zenos.store.schema import now
from zenos.work import layer

KINDS = ("KPI", "Objective")
MAX_TEXT_CHARS = 1000
RECENT_HOURS = 24


class NotAllowed(ValueError):
    """The person may not do this here (a KPI by someone who is not a company manager)."""


def project_goals(store) -> list:
    """[{"id", "type", "title", "text", "parent", "created_at"}], oldest first."""
    rows = store.con.execute(
        "SELECT id, type, title, json_extract_string(body, '$.text'), created_at FROM nodes "
        "WHERE type IN ('KPI', 'Objective') AND json_extract_string(body, '$.scope') = 'project' "
        "ORDER BY created_at, id").fetchall()
    if not rows:
        return []
    parents = dict(store.con.execute("SELECT src, dst FROM edges WHERE type = 'parent'").fetchall())
    return [{"id": r[0], "type": r[1], "title": r[2], "text": r[3], "parent": parents.get(r[0]),
             "created_at": r[4]} for r in rows]


def _is_kpi(store, node_id) -> bool:
    node = store.get_node(node_id) if node_id else None
    return bool(node) and node["type"] == "KPI" and \
        json.loads(node["body"] or "{}").get("scope") == "project"


def add_goal(store, kind: str, text: str, parent: Optional[str] = None, actor: str = "manager",
             company: bool = False, manager: bool = False) -> str:
    """company: this is a company's server; manager: the person is one of its managers."""
    text = " ".join((text or "").split())
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}, must be an Objective" + (" or a KPI" if company else ""))
    if not company and (kind == "KPI" or parent):
        raise ValueError("here you set objectives; KPIs are set by the managers of a company's zenos server")
    if kind == "KPI" and not manager:
        raise NotAllowed("only a manager of this company sets its KPIs")
    if company and kind == "Objective" and not _is_kpi(store, parent):
        raise ValueError("on a company server an objective serves one of its KPIs: choose the KPI"
                         + ("" if any(g["type"] == "KPI" for g in project_goals(store))
                            else " (there is none yet: ask a manager to add one)"))
    if not text:
        raise ValueError("write the goal first")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"keep it under {MAX_TEXT_CHARS} characters: every agent reads all of it")
    draft = draft_kpi_from_text(text, kind=kind)
    slug, n = draft["id"], 2
    while store.get_node(f"{kind.lower()}:{slug}"):
        slug, n = f"{draft['id']}_{n}", n + 1
    if kind == "KPI":
        node_id = add_kpi(store, slug, text, title=draft["title"])
    else:
        node_id = add_objective(store, slug, parent, text, title=draft["title"], author=actor)
    body = json.loads(store.get_node(node_id)["body"])
    store.update_body([(node_id, json.dumps({**body, "scope": "project"}))])
    store.log_audit(actor, f"{kind.lower()}_added", target=node_id, details=text)
    return node_id


def withdraw_goal(store, goal_id: str, actor: str = "manager", manager: bool = True) -> bool:
    """Removes the goal; deliver() then tells each session that had received it. The audit trail
    keeps its text. A KPI: only a manager, and only once no objective serves it."""
    goals = project_goals(store)
    goal = next((g for g in goals if g["id"] == goal_id), None)
    if goal is None:
        return False
    if goal["type"] == "KPI":
        if not manager:
            raise NotAllowed("only a manager of this company withdraws its KPIs")
        serving = [g for g in goals if g["parent"] == goal_id]
        if serving:
            raise ValueError(f"{len(serving)} objective(s) serve this KPI: withdraw them first")
    store.con.execute("DELETE FROM edges WHERE src = ? OR dst = ?", [goal_id, goal_id])
    store.con.execute("DELETE FROM nodes WHERE id = ?", [goal_id])
    store.log_audit(actor, f"{goal['type'].lower()}_withdrawn", target=goal_id, details=goal["text"])
    return True


def deliver(store, session_id: str, resend: bool = False) -> Optional[str]:
    """The text this session has not had yet, now marked as received; None when it is up to date.
    resend: the conversation was compacted, so everything is sent again."""
    session = layer.get_session(store, session_id)
    if session is None:
        return None
    every = project_goals(store)
    kpis = {g["id"]: g for g in every if g["type"] == "KPI"}
    current = [g for g in every if g["type"] == "Objective"]  # a KPI reaches agents through its objectives
    received = session.get("goals") or {}
    fresh = [g for g in current if resend or g["id"] not in received]
    gone = {gid: g for gid, g in received.items() if gid not in {c["id"] for c in every}}
    if not fresh and not gone:
        return None
    parts = []
    if fresh:
        parts.append("Objectives set for this project. They apply to all work here from now on, "
                     "including the task in progress:\n" + "\n".join(
                         f"- {g['text']}" + (f" (it serves the company KPI: {kpis[g['parent']]['text']})"
                                             if g["parent"] in kpis else "") for g in fresh))
    if gone:
        parts.append("No longer applies (withdrawn):\n" + "\n".join(f"- {g['text']}" for g in gone.values()))
    stamp = now().isoformat()
    session["goals"] = {gid: g for gid, g in received.items() if gid not in gone}
    session["goals"].update({g["id"]: {"text": g["text"], "at": stamp} for g in fresh})
    store.update_body([(f"session:{session_id}", json.dumps(session))])
    return "\n\n".join(parts)


def goal_status(store, company: bool = False) -> list:
    """Each project objective (and, on a company server, KPI) with the sessions that received it,
    and the open ones still to get it (at their next step). An open session older than a day counts
    as abandoned unless it has it. A KPI is not sent itself: its sessions are empty."""
    since = now() - timedelta(hours=RECENT_HOURS)
    sessions = [(sid, created, json.loads(body or "{}")) for sid, created, body in store.con.execute(
        "SELECT id, created_at, body FROM nodes WHERE type = 'Session' ORDER BY created_at DESC").fetchall()]
    out = []
    for goal in project_goals(store):
        if goal["type"] == "KPI" and not company:
            continue
        rows = []
        for sid, created, body in sessions if goal["type"] == "Objective" else ():
            got = (body.get("goals") or {}).get(goal["id"])
            if got is None and (body.get("ended") or created < since):
                continue
            rows.append({"session_id": sid.split(":", 1)[1], "tool": body.get("tool") or "Agent",
                         "title": body.get("title") or "New session", "open": not body.get("ended"),
                         "received_at": got["at"] if got else None})
        out.append({**goal, "created_at": goal["created_at"].isoformat(), "sessions": rows})
    return out
