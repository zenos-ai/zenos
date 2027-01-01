"""zenos.work.team - team mode (PLAN.md section 16, part 5): the Agensh cooperation loop as the
way of working for every agent session of a workspace, with the graph as the shared context.

The switch lives in the graph (a Setting node), so every server, hook and dashboard of the
workspace sees one value; only a person sets it (the hooks refuse an agent's command that
would). The protocol text below names no company, repo, language or tool vendor: it is a
generic way of working and may later be published to the public graph (section 16, "What may
be published"). Nothing here calls a model.
"""
from __future__ import annotations

import json
from typing import Optional

from zenos.store.schema import now

SETTING_ID = "setting:team_mode"

PROTOCOL = """Team mode: you are one of several equal agents working on this project at the same time. There is no lead: you choose what to do, do it, and integrate it. The zenos graph is how the team shares what it knows - use its board tools (board_read, board_grep, board_write, board_unfold) and graph_lookup; there are no direct messages.

Loop, until the request is done:
1. Gather context: the request, the team notes you were given, board_read (open claims, failures, facts, finished work) and graph_lookup for the files involved. Do not redo a peer's FACT and do not retry anything recorded as FAIL.
2. Claim: take one open PART of the goal (board_write kind=CLAIM part=<its id>), before you change anything. If the board has no parts yet, split the goal first: a few PART notes, each with the files it touches, so that no two parts share a file; then claim one. Claims are first come, first served: if yours is refused, take another open part - do not negotiate. With no part left, review or test what others finished, or stop.
3. Act: make the change. The moment you establish something a peer could use, board_write it: FACT (confirmed), OBSERVED (behaviour noticed), FAIL (an idea that did not work - the most valuable note). Ask with QUESTION on the files concerned; the graph routes it to whoever claimed, works on or changed them. Answer questions you are given with REPLY and reply_to.
4. Verify: run the project's tests (the test command you were given, from the repo's folder) until your change passes.
5. Integrate: bring in the latest work of the others (pull, rebase or merge as the project does), re-run the tests, and commit. Then board_write kind=PATCH_SUMMARY as "files= | idea= | evidence=" - it closes your claims.
Then go back to 1 for the next part. Keep notes short (100 characters; put the long version in detail). Notes you are given mid-turn are peers' news: a FAIL on what you are doing means stop that, a CLAIM on what you are changing means a collision."""

REMINDER = ("Team mode: this turn changed or ran things but put nothing on the board. Before you stop, "
            "board_write what you established (FACT, OBSERVED or FAIL) or what you finished (PATCH_SUMMARY: "
            "files= | idea= | evidence=), so the other agents can use it. If there is nothing worth sharing, "
            "say so in one line and stop.")


def tests_reminder(pieces: list) -> str:
    names = ", ".join(f"{p['id']} ({p.get('text', '')[:60]})" for p in pieces)
    return (f"Your finished part {names} is not done yet: zenos marks a part done only when its tests pass, and "
            "your last test run did not pass or there was none. Run the tests for the files you changed now; fix "
            "what fails. If you cannot make them pass, write a FAIL note on the board saying why.")


def get_mode(store, default: bool = False) -> dict:
    row = store.get_node(SETTING_ID)
    if not row:
        return {"on": bool(default), "by": None, "at": None, "from": "config"}
    body = json.loads(row["body"] or "{}")
    return {"on": bool(body.get("on")), "by": body.get("by"), "at": body.get("at"), "from": "graph"}


def set_mode(store, on: bool, by: str = "manager") -> dict:
    body = {"on": bool(on), "by": by, "at": now().isoformat()}
    if store.get_node(SETTING_ID):
        store.update_body([(SETTING_ID, json.dumps(body))])
    else:
        store.insert_nodes([{"id": SETTING_ID, "part": "private", "type": "Setting", "title": "Team mode",
                             "body": json.dumps(body), "source": "manage", "created_at": now(),
                             "visibility": "normal"}])
    store.log_audit(by, "team_mode", target=SETTING_ID, details="on" if on else "off")
    return get_mode(store)


def needs_reminder(turn: dict, wrote_note: bool) -> Optional[str]:
    """turn: {"calls", "reminded"} for the turn that is ending. A turn that used tools and wrote
    no note is reminded once; a turn that only answered is not."""
    if turn.get("reminded") or wrote_note or not turn.get("calls"):
        return None
    turn["reminded"] = True
    return REMINDER
