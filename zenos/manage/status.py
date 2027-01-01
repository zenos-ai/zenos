"""zenos.manage.status - one plain-text answer to "where does this project stand": the project,
the objectives and KPIs in force and who has them, open sessions, and teammates' latest
checkpoints. The terminal (`zenos status`), the agents' zenos command and the MCP status tool all
show this same text. Reads the graph only; no model call."""
from __future__ import annotations

import json

from zenos.manage import goals
from zenos.work import layer

OPEN_LIMIT = 8
TEAM_LIMIT = 6


def _short(text: str, limit: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def status_text(store, org: str, repos: dict, dev: str = "") -> str:
    lines = []
    indexed = []
    for name in repos:
        count = store.con.execute(
            "SELECT COUNT(*) FROM nodes WHERE type = 'CodeEntity' AND json_extract_string(body, '$.repo') = ? "
            "AND json_extract_string(body, '$.kind') = 'module'", [name]).fetchone()[0]
        indexed.append(f"{name} ({count} file{'' if count == 1 else 's'} indexed)")
    lines.append(f"Project {org}: " + (", ".join(indexed) if indexed else "nothing indexed yet") + ".")

    in_force = goals.goal_status(store)
    lines.append("")
    if in_force:
        lines.append(f"Objectives in force ({len(in_force)}):")
        for goal in in_force:
            open_rows = [s for s in goal["sessions"] if s["open"]]
            got = sum(1 for s in open_rows if s["received_at"])
            reach = f"received by {got} of {len(open_rows)} open session(s)" if open_rows else "no agent running"
            under = f", serving the KPI {goal['parent']}" if goal["parent"] else ""
            lines.append(f"- {goal['id']}{under}: {_short(goal['text'], 200)} ({reach})")
    else:
        lines.append("Objectives in force: none.")

    open_sessions = store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Session' AND json_extract_string(body, '$.ended') IS NULL "
        "ORDER BY created_at DESC").fetchall()
    lines.append("")
    lines.append(f"Open sessions ({len(open_sessions)}):" if open_sessions else "Open sessions: none.")
    for sid, body_s in open_sessions[:OPEN_LIMIT]:
        body = json.loads(body_s or "{}")
        session_id = sid.split(":", 1)[1]
        cp = store.con.execute(
            "SELECT body FROM nodes WHERE type = 'Checkpoint' AND json_extract_string(body, '$.session_id') = ? "
            "ORDER BY created_at DESC LIMIT 1", [session_id]).fetchone()
        cp = json.loads(cp[0]) if cp else {}
        where = cp.get("where_text") or "no checkpoint yet"
        files = ", ".join((cp.get("files") or [])[:4])
        who = body.get("dev") or "?"
        lines.append(f"- {body.get('tool') or 'Agent'} ({who}{', you' if who == dev else ''}): "
                     f"{_short(body.get('title') or 'new session', 70)} - {where}" + (f" [{files}]" if files else ""))
    if len(open_sessions) > OPEN_LIMIT:
        lines.append(f"- and {len(open_sessions) - OPEN_LIMIT} more")

    team = layer.team_status(store, exclude_dev=dev or None)[:TEAM_LIMIT]
    if team:
        lines.append("")
        lines.append("Teammates' latest checkpoints:")
        for cp in team:
            lines.append(f"- {cp['dev']} ({cp.get('task') or 'no task'}): {_short(cp.get('where_text') or '', 120)}")
    return "\n".join(lines)
