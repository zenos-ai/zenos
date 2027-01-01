"""zenos.work.board - the team's shared context board, kept in the graph (PLAN.md section 16).

After Agensh (arXiv 2609.26781): agents publish short typed notes -
  OBSERVED       something noticed about how the system behaves
  FACT           something confirmed
  FAIL           an idea tried that did not work (the most valuable: peers skip it)
  CLAIM          "I am working on this" (files or folders), open until the session ends or
                 the session writes its PATCH_SUMMARY
  PATCH_SUMMARY  finished work: files, idea, evidence
  QUESTION       asked of whoever works on its files (PLAN.md section 16, part 4)
  REPLY          an answer to a note, linked to it
  PART           a piece of the goal that one agent claims (PLAN.md section 17, step 1); open
                 until claimed, done with its claimer's PATCH_SUMMARY, open again if the claimer
                 ends without one
  WRONG          a note found to be wrong, linked to it (reply_to): the note is disputed
How far a note is trusted (PLAN.md section 17, 7b part 2): agents write what saves other agents
time, money and mistakes, and every agent working on the same files gets it at once, marked
"unconfirmed" with who wrote it and when. It is confirmed by any of: tests (another session that
was given it changed its files and then its tests passed; a finished part's summary, when the
part's tests passed), a person (who confirms it on the dashboard), or agents (another session
wrote the same thing on the same files on its own). Each confirmation is kept as evidence. A
WRONG makes it "disputed" and it is no longer given out, until new evidence confirms it. Nobody approves each note by hand; rules, objectives, KPIs, publishing and
imports stay with the people.
A claim is first come, first served: one on a part or files that another active session
holds is refused, with the open parts, instead of a collision to negotiate.
Agents talk only through these notes: the graph decides who gets one - a question goes to the
sessions that claimed its files, work on them now or changed them; a reply goes back along its
link to the note's author. No direct messages.
Each note is a Finding node in the private part, linked to the session that wrote it and to
the files it is about, so peers get the notes on what they work on, not the whole log. A
Finding is work-layer data like a checkpoint, never a Knowledge node. No AI call anywhere.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from typing import Optional

from zenos.public.privacy import redact_secrets
from zenos.store.schema import now

KINDS = ("OBSERVED", "FACT", "FAIL", "CLAIM", "PATCH_SUMMARY", "QUESTION", "REPLY", "PART", "WRONG")
TRUSTED_KINDS = ("OBSERVED", "FACT", "FAIL", "PATCH_SUMMARY")  # notes that tell others something
EVIDENCE = {"tests": "confirmed by tests", "person": "confirmed by a person",
            "agents": "confirmed by another agent's own note"}
# Two notes say the same thing when their texts are this close in meaning (MiniLM cosine) - a
# starting value, not measured yet; zenos.connect.context_profile has no say here.
SAME_NOTE_SIMILARITY = 0.85
CLAIM_HOLD_SECONDS = 2 * 3600  # an older claim of a session still open no longer blocks others
TEXT_LIMIT = {"PATCH_SUMMARY": 300}
TEXT_CHARS = 100
DETAIL_CHARS = 2000
MAX_FILES = 12


class BoardError(ValueError):
    pass


class ClaimTaken(BoardError):
    """A claim refused: holders are the open claims it overlaps."""

    def __init__(self, holders: list, parts: list):
        super().__init__("taken")
        self.holders, self.parts = holders, parts


def _clean(text, limit: int) -> str:
    text = " ".join(redact_secrets(str(text or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def norm_file(name: str) -> str:
    """"repo:path", "repo/path", "./repo/path" -> "repo/path"; a folder keeps its trailing "/"."""
    name = str(name or "").strip().lstrip("./")
    if ":" in name and "/" not in name.split(":", 1)[0]:
        name = name.replace(":", "/", 1)
    return name


def overlaps(a: str, b: str) -> bool:
    """Same file, or one is a folder the other is in."""
    a, b = norm_file(a), norm_file(b)
    if not a or not b:
        return False
    return a == b or b.startswith(a.rstrip("/") + "/") or a.startswith(b.rstrip("/") + "/")


def _session(store, session_id) -> dict:
    if not session_id:
        return {}
    row = store.get_node(f"session:{session_id}")
    return json.loads(row["body"] or "{}") if row else {}


def _row(node_id: str, body: dict, created) -> dict:
    return {"id": node_id, **body, "created_at": created.isoformat() if hasattr(created, "isoformat") else created}


def write(store, session_id: Optional[str], kind: str, text: str, detail: str = "", files=None,
          dev: Optional[str] = None, auto: bool = False, reply_to: Optional[str] = None, to=None,
          part: Optional[str] = None, run: Optional[str] = None, extra: Optional[dict] = None) -> dict:
    """A new note. Returns it, and for a CLAIM the open claims of other sessions it overlaps;
    a PATCH_SUMMARY closes the session's own claims on its files (all of them if it names none)."""
    kind = str(kind or "").strip().upper()
    if kind not in KINDS:
        raise BoardError(f"kind must be one of {', '.join(KINDS)}")
    text = _clean(text, TEXT_LIMIT.get(kind, TEXT_CHARS))
    if not text:
        raise BoardError("text is empty")
    files = [f for f in dict.fromkeys(norm_file(f) for f in (files or []) if norm_file(f))][:MAX_FILES]
    parent = get(store, reply_to) if reply_to else None
    if kind in ("REPLY", "WRONG") and parent is None:
        raise BoardError(f"a {kind} needs reply_to: the id of the note it is about")
    if kind == "WRONG" and parent["kind"] not in TRUSTED_KINDS:
        raise BoardError(f"WRONG is for a note that tells something ({', '.join(TRUSTED_KINDS)})")
    if kind == "WRONG" and parent.get("session_id") and parent.get("session_id") == session_id:
        raise BoardError("this is your own note: write a new one instead")
    if reply_to and parent is None:
        raise BoardError(f"no note {reply_to}")
    if parent and not files:
        files = list(parent.get("files") or [])  # a reply is about what the note was about
    piece = get(store, part) if part else None
    if part and (piece is None or piece["kind"] != "PART"):
        raise BoardError(f"no part {part}: board_read lists the open parts")
    if piece and kind not in ("CLAIM", "PATCH_SUMMARY"):
        raise BoardError("part= goes with a CLAIM or a PATCH_SUMMARY")
    if piece and kind == "PATCH_SUMMARY" and piece.get("claimed_by") not in (None, session_id):
        raise BoardError(f"part {piece['id']} is claimed by another agent")
    if piece and piece.get("done"):
        raise BoardError(f"part {piece['id']} is done already: board_read lists the open parts")
    if piece and piece.get("status") in ("checking", "needs tests") and piece.get("finished_by") != session_id:
        raise BoardError(f"part {piece['id']} is finished and waits for its tests; take an open part")
    waiting = waits_for(store, piece) if piece else []
    if waiting:
        raise BoardError(f"part {piece['id']} waits for {', '.join(waiting)} to be done first; take an open part")
    if piece and not files:
        files = list(piece.get("files") or [])
    session = _session(store, session_id)
    run = run or session.get("team_run")
    if kind == "CLAIM":
        holders = [c for c in open_claims(store, exclude_session=session_id, holding_only=True)
                   if (piece and c.get("part") == piece["id"]) or (files and _files_meet(files, c["files"]))]
        if holders:
            raise ClaimTaken(holders, open_parts(store, run))
    body = {"kind": kind, "text": text, "detail": _clean(detail, DETAIL_CHARS), "files": files,
            "session_id": session_id or None, "dev": session.get("dev") or dev, "tool": session.get("tool"),
            "task": session.get("task"), "title": session.get("title"), "auto": bool(auto),
            "agent": session.get("agent_name"), "run": run}
    if kind == "CLAIM":
        body["open"] = True
    if kind == "PART":
        body.update(open=True, claimed_by=None, done=False)
        for key in ("task_id", "depends_on", "symbols", "tests"):
            if extra and extra.get(key):
                body[key] = extra[key]
    if piece:
        body["part"] = piece["id"]
    if parent:
        body["reply_to"] = parent["id"]
    to = [s for s in dict.fromkeys(to or []) if s and s != session_id]
    if parent and parent.get("session_id") and parent["session_id"] != session_id and parent["session_id"] not in to:
        to.insert(0, parent["session_id"])
    if to:
        body["to"] = to[:20]
    node_id = f"finding:{uuid.uuid4().hex[:16]}"
    store.insert_nodes([{"id": node_id, "part": "private", "type": "Finding", "title": f"{kind}: {text}",
                         "body": json.dumps(body), "source": "board", "created_at": now(), "visibility": "normal"}])
    edges = []
    if session_id and session:
        edges.append({"src": f"session:{session_id}", "dst": node_id, "type": "noted", "created_at": now()})
    present = store.node_ids_present([f.replace("/", ":", 1) for f in files if not f.endswith("/")])
    edges += [{"src": node_id, "dst": f, "type": "about", "created_at": now()} for f in sorted(present)]
    if parent:
        edges.append({"src": node_id, "dst": parent["id"], "type": "replies_to", "created_at": now()})
    if piece:
        edges.append({"src": node_id, "dst": piece["id"], "type": "claims", "created_at": now()})
    edges += [{"src": node_id, "dst": f"session:{s}", "type": "addressed_to", "created_at": now()}
              for s in body.get("to") or []]
    if edges:
        store.insert_edges(edges)
    note = _row(node_id, body, now())
    if kind == "WRONG":
        _set(store, parent, disputed_at=str(now()), disputed_by=session_id, dispute=node_id)
    if piece and kind == "CLAIM":
        _set(store, piece, open=False, claimed_by=session_id, claim=node_id, status="claimed",
             agent=_session(store, session_id).get("agent_name"))
    if kind == "PATCH_SUMMARY" and session_id:
        close_claims(store, session_id, files or None, finished=True)
        if piece and not get(store, piece["id"]).get("finished_by"):
            # the summary names the part it finishes (claimed or not): its tests decide it
            _set(store, get(store, piece["id"]), open=False, claimed_by=session_id, status="checking",
                 finished_by=session_id, agent=_session(store, session_id).get("agent_name"))
    return note


def _set(store, note: dict, **changes) -> None:
    body = {k: v for k, v in note.items() if k not in ("id", "created_at", "collisions")}
    body.update(changes)
    store.update_body([(note["id"], json.dumps(body))])


def waits_for(store, piece: dict) -> list:
    """The task ids a part depends on that are not done yet (parts of the same run)."""
    deps = piece.get("depends_on") or []
    if not deps:
        return []
    done = {p.get("task_id") for p in parts(store, piece.get("run")) if p.get("done")}
    return [d for d in deps if d not in done]


def open_parts(store, run: Optional[str] = None) -> list:
    """Parts nobody holds whose dependencies are done, oldest first: the run's own when it has an id."""
    return [n for n in reversed(_all(store, "AND json_extract_string(body, '$.kind') = 'PART'"))
            if n.get("open") and not n.get("done") and (run is None or n.get("run") == run)
            and not waits_for(store, n)]


def parts(store, run: Optional[str] = None) -> list:
    return [n for n in reversed(_all(store, "AND json_extract_string(body, '$.kind') = 'PART'"))
            if run is None or n.get("run") == run]


def _files_meet(mine: list, theirs: list) -> bool:
    return any(overlaps(a, b) for a in mine for b in theirs)


def _all(store, where: str = "", args=()) -> list:
    rows = store.con.execute(
        "SELECT id, body, created_at FROM nodes WHERE type = 'Finding' AND part = 'private' " + where +
        " ORDER BY created_at DESC, id DESC", list(args)).fetchall()
    return [_row(i, json.loads(b or "{}"), c) for i, b, c in rows]


def all_notes(store) -> list:
    """Every note, newest first, closed claims too."""
    return _all(store)


def get(store, finding_id: str) -> Optional[dict]:
    row = store.get_node(finding_id)
    if not row or row.get("type") != "Finding":
        return None
    return _row(finding_id, json.loads(row["body"] or "{}"), row.get("created_at"))


def read(store, limit: int = 30, kinds=None, task: Optional[str] = None) -> list:
    """Newest first; open claims only (a closed claim is history: board_grep still finds it)."""
    kinds = {k.upper() for k in kinds} if kinds else None
    out = []
    for note in _all(store):
        if kinds and note["kind"] not in kinds:
            continue
        if task and note.get("task") and note["task"] != task:
            continue
        if note["kind"] == "CLAIM" and not note.get("open"):
            continue
        out.append(note)
        if len(out) >= limit:
            break
    return out


def grep(store, query: str, limit: int = 30) -> list:
    """Every note ever written, matched case-insensitively: "," is OR, "&" is AND, so
    "a&b,c&d" means (a AND b) OR (c AND d)."""
    groups = [[w.strip().lower() for w in part.split("&") if w.strip()] for part in str(query or "").split(",")]
    groups = [g for g in groups if g]
    if not groups:
        return []
    out = []
    for note in _all(store):
        hay = " ".join([note["kind"], note.get("text", ""), note.get("detail", ""), " ".join(note.get("files") or []),
                        note.get("tool") or "", note.get("title") or ""]).lower()
        if any(all(w in hay for w in group) for group in groups):
            out.append(note)
            if len(out) >= limit:
                break
    return out


def replies(store, note_id: str) -> list:
    """The replies to a note, oldest first."""
    return list(reversed(_all(store, "AND json_extract_string(body, '$.reply_to') = ?", [note_id])))


def open_claims(store, exclude_session: Optional[str] = None, holding_only: bool = False) -> list:
    """Claims still open, of sessions that have not ended. holding_only: only those that still
    block a new claim - written in the last two hours (a session left open does not keep a
    part forever)."""
    since = now() - dt.timedelta(seconds=CLAIM_HOLD_SECONDS)
    out = []
    for note in _all(store, "AND json_extract_string(body, '$.kind') = 'CLAIM'"):
        if not note.get("open") or (exclude_session and note.get("session_id") == exclude_session):
            continue
        if _session(store, note.get("session_id")).get("ended"):
            continue
        if holding_only and dt.datetime.fromisoformat(str(note["created_at"])) < since:
            continue
        out.append(note)
    return out


def close_claims(store, session_id: str, files=None, finished: bool = False) -> int:
    """The session's open claims on these files (all, if files is None) are closed. Their parts
    are done when the session finished them (its PATCH_SUMMARY), open again otherwise."""
    updates, pieces = [], []
    for note in _all(store, "AND json_extract_string(body, '$.kind') = 'CLAIM' "
                            "AND json_extract_string(body, '$.session_id') = ?", [session_id]):
        if note.get("open") and (files is None or not note["files"] or _files_meet(files, note["files"])):
            body = {k: v for k, v in note.items() if k not in ("id", "created_at")}
            body["open"] = False
            body["closed_at"] = now().isoformat()
            updates.append((note["id"], json.dumps(body)))
            if note.get("part"):
                pieces.append(note["part"])
    if updates:
        store.update_body(updates)
    for part_id in pieces:
        piece = get(store, part_id)
        if piece and not piece.get("done"):
            if finished:
                # done only once its tests pass: check_parts decides at the end of the turn
                _set(store, piece, open=False, status="checking", finished_by=session_id)
            elif piece.get("status") not in ("checking", "needs tests"):
                _set(store, piece, open=True, claimed_by=None, status="open")
    return len(updates)


def check_parts(store, session_id: str, result: Optional[dict] = None, ask_once: bool = True) -> list:
    """The parts this session finished are done when its last test run passed, and need tests
    otherwise (PLAN.md section 17, step 4). result: a test run seen live ({"command", "ok"}, after
    the session's last edit) - checked at once; without it, the session's trail at the end of a
    turn (any agent, any language). Returns the parts newly asked to run their tests (each once;
    only at a turn end, when ask_once)."""
    if not session_id:
        return []
    if result is not None:
        resolved, last = result.get("ok"), {"command": result.get("command"), "ok": result.get("ok")}
    else:
        path = store.get_node(f"path:{session_id}")
        body = json.loads(path["body"] or "{}") if path else {}
        resolved = body.get("resolved")
        tests = body.get("tests") or []
        last = {"command": (tests[-1].get("run") or tests[-1].get("command")) if tests else body.get("test_command"),
                "ok": resolved} if tests or body.get("test_command") else None
    ask = []
    for piece in _all(store, "AND json_extract_string(body, '$.kind') = 'PART' "
                             "AND json_extract_string(body, '$.finished_by') = ?", [session_id]):
        if piece.get("done") or piece.get("status") not in ("checking", "needs tests"):
            continue
        if resolved is True:
            _set(store, piece, done=True, open=False, status="done", last_test=last)
            for note in _all(store, "AND json_extract_string(body, '$.kind') = 'PATCH_SUMMARY' "
                                    "AND json_extract_string(body, '$.part') = ?", [piece["id"]]):
                if note.get("session_id") == session_id:  # its summary: confirmed by the part's tests
                    add_evidence(store, note, "tests", session_id)
        elif result is not None and resolved is None:
            continue  # a live run with no readable result decides nothing
        elif not ask_once:
            _set(store, piece, status="needs tests", last_test=last)
        else:
            _set(store, piece, status="needs tests", last_test=last, asked=True)
            if not piece.get("asked"):
                ask.append(get(store, piece["id"]))
    return ask


def add_evidence(store, note: dict, kind: str, by: str) -> dict:
    """Confirms a note with one more piece of evidence (EVIDENCE's kinds), kept on the note."""
    if kind not in EVIDENCE:
        raise BoardError(f"evidence must be one of {', '.join(EVIDENCE)}")
    at = str(now())
    evidence = list(note.get("evidence") or []) + [{"kind": kind, "by": by, "at": at}]
    _set(store, note, confirmed_at=at, confirmed_by=by, evidence=evidence)
    return get(store, note["id"])


def confirm_by_person(store, note_id: str, by: str) -> dict:
    note = get(store, note_id)
    if not note or note.get("kind") not in TRUSTED_KINDS:
        raise BoardError(f"no note {note_id} that tells something")
    return add_evidence(store, note, "person", by)


def agreeing(store, note: dict, model=None) -> list:
    """Notes by other sessions on the same files that say the same thing as this one (each is
    confirmed by the other). Returns the ids confirmed."""
    if note.get("kind") not in TRUSTED_KINDS or not note.get("files"):
        return []
    others = [n for n in _all(store) if n["id"] != note["id"] and n.get("kind") in TRUSTED_KINDS
              and n.get("session_id") != note.get("session_id") and _files_meet(note["files"], n.get("files") or [])]
    if not others:
        return []
    if model is None:
        from zenos.recommend.scope import _embed_model
        model = _embed_model()
    vectors = model.encode([note["text"]] + [n["text"] for n in others], normalize_embeddings=True)
    out = []
    for n, vector in zip(others, vectors[1:]):
        if float(vector @ vectors[0]) >= SAME_NOTE_SIMILARITY:
            add_evidence(store, n, "agents", note.get("session_id") or "an agent")
            add_evidence(store, get(store, note["id"]), "agents", n.get("session_id") or "an agent")
            out.append(n["id"])
    return out


def trust(note: dict) -> Optional[str]:
    """"confirmed", "disputed" or "unconfirmed" for a note that tells something; None otherwise."""
    if note.get("kind") not in TRUSTED_KINDS:
        return None
    confirmed, disputed = note.get("confirmed_at"), note.get("disputed_at")
    if disputed and (not confirmed or str(confirmed) < str(disputed)):
        return "disputed"
    return "confirmed" if confirmed else "unconfirmed"


def confirm(store, session_id: str, given, changed_files) -> list:
    """A session's tests passed after it changed `changed_files`: each note it was given (ids)
    about those files, written by another session, is confirmed. Returns the ids confirmed."""
    changed = [norm_file(f) for f in changed_files or []]
    out = []
    for note_id in dict.fromkeys(given or []):
        note = get(store, note_id)
        if not note or note.get("kind") not in TRUSTED_KINDS or note.get("session_id") == session_id:
            continue
        if not _files_meet(changed, note.get("files") or []) or trust(note) == "confirmed":
            continue
        add_evidence(store, note, "tests", session_id)
        out.append(note_id)
    return out


def release(store, session_id: str) -> list:
    """The agent is gone (its launcher says so). Its parts done by passing tests stay done; the
    others go back to the team: open claims are closed, and parts it finished without a passing
    test run are open again for another agent to finish and test. Returns the reopened parts' ids."""
    check_parts(store, session_id)
    reopened = []
    for n in _all(store, "AND json_extract_string(body, '$.kind') = 'CLAIM' "
                         "AND json_extract_string(body, '$.session_id') = ?", [session_id]):
        if n.get("open") and n.get("part"):
            reopened.append(n["part"])
    close_claims(store, session_id)
    for piece in _all(store, "AND json_extract_string(body, '$.kind') = 'PART' "
                             "AND json_extract_string(body, '$.finished_by') = ?", [session_id]):
        if not piece.get("done") and piece.get("status") in ("checking", "needs tests"):
            _set(store, piece, open=True, claimed_by=None, status="open", asked=False,
                 unconfirmed=f"finished by {piece.get('agent') or 'an agent'} without a passing test run")
            reopened.append(piece["id"])
    return reopened


def work(store, run: str, session_id: str) -> dict:
    """What a team-run agent can do now: parts open to claim, parts it holds (claimed, or finished
    and waiting for its tests), and parts not done yet."""
    pieces = parts(store, run)
    return {"open": len(open_parts(store, run)),
            # waiting for its own test check is not work: the hooks decide it without a turn
            "mine": sum(1 for n in pieces if not n.get("done") and (
                (n.get("status") == "claimed" and n.get("claimed_by") == session_id)
                or (n.get("status") == "needs tests" and n.get("finished_by") == session_id))),
            "left": sum(1 for n in pieces if not n.get("done"))}


def add_cost(store, session_id: str, turn: int, usd: float) -> Optional[str]:
    """A team run's turn cost (sent by the launcher), counted once per turn on the session and on
    the part it held then: the part of its newest claim. Returns that part's id."""
    session = _session(store, session_id)
    if not session:
        return None
    turns = session.get("team_turns") or {}
    if str(turn) in turns:
        return turns[str(turn)].get("part")
    held = next((n["part"] for n in _all(store, "AND json_extract_string(body, '$.kind') = 'CLAIM' "
                                                "AND json_extract_string(body, '$.session_id') = ?", [session_id])
                 if n.get("part")), None)
    usd = round(float(usd), 6)
    turns[str(turn)] = {"usd": usd, "part": held}
    session["team_turns"] = turns
    session["team_cost_usd"] = round(sum(t["usd"] for t in turns.values()), 6)
    store.update_body([(f"session:{session_id}", json.dumps(session))])
    piece = get(store, held) if held else None
    if piece:
        _set(store, piece, cost_usd=round((piece.get("cost_usd") or 0) + usd, 6))
    return held


def credit(store, text: str, session_id: str, within_seconds: int = 300) -> Optional[str]:
    """The hook saw the agent's own board_write call: the note with this text, written in the
    last few minutes and credited to another session (the MCP tool had to guess), is moved to
    the session that really wrote it. Returns the note's id when it moved."""
    session = _session(store, session_id)
    if not session:
        return None
    since = now() - dt.timedelta(seconds=within_seconds)
    want = _clean(text, max(TEXT_LIMIT.values()))
    for note in _all(store, "AND created_at >= ?", [since]):
        if note.get("session_id") == session_id or note.get("text") not in (want, _clean(text, TEXT_CHARS)):
            continue
        body = {k: v for k, v in note.items() if k not in ("id", "created_at", "collisions")}
        old = body.get("session_id")
        body.update(session_id=session_id, dev=session.get("dev") or body.get("dev"), tool=session.get("tool"),
                    task=session.get("task"), title=session.get("title"))
        store.update_body([(note["id"], json.dumps(body))])
        if old:
            store.con.execute("DELETE FROM edges WHERE type = 'noted' AND src = ? AND dst = ?",
                              [f"session:{old}", note["id"]])
        store.insert_edges([{"src": f"session:{session_id}", "dst": note["id"], "type": "noted", "created_at": now()}])
        return note["id"]
    return None


def end_of_session(store, session_id: str, path: Optional[dict] = None) -> Optional[dict]:
    """At session end: close its claims, and draft its PATCH_SUMMARY from what it changed, its
    result and its last test run when it changed files and wrote none itself."""
    close_claims(store, session_id)
    path = path or {}
    files = [norm_file(f) for f in path.get("files") or []]
    if not files or not path.get("outcome"):
        return None
    if any(n.get("session_id") == session_id for n in _all(store, "AND json_extract_string(body, '$.kind') = "
                                                                   "'PATCH_SUMMARY'")):
        return None
    names = ", ".join(f.rsplit("/", 1)[-1] for f in files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
    test = path.get("test_command")
    evidence = (f"{test} {'passed' if path.get('resolved') else 'failed' if path.get('resolved') is False else 'ran'}"
                if test else "no test run seen")
    idea = " ".join(str(path["outcome"]).replace("**", "").replace("`", "").split())
    text = f"files={names} | idea={idea[:160]} | evidence={evidence}"
    return write(store, session_id, "PATCH_SUMMARY", text, detail=str(path["outcome"])[:DETAIL_CHARS],
                 files=files, auto=True)


def relevant(store, session_id: str, files, task: Optional[str], skip=(), limit: int = 5,
             only_new_since=None, wide: bool = True, hide_sessions=()) -> list:
    """The notes a session should see now, best first, none of its own, none already sent:
    claims and failures on the files it works on, other notes on those files, failures and
    open claims on its task, then the task's latest facts and finished work."""
    files = [norm_file(f) for f in files or []]
    ranked = []
    for note in _all(store):
        if note["id"] in skip or (session_id and note.get("session_id") == session_id) \
                or note.get("session_id") in hide_sessions:
            continue
        if note["kind"] == "CLAIM" and (not note.get("open") or _session(store, note.get("session_id")).get("ended")):
            continue
        if note["kind"] == "PART":
            continue  # parts are listed on their own (open_parts), not as news
        if trust(note) == "disputed" and session_id not in (note.get("to") or []):
            continue  # found wrong: no longer given out
        if only_new_since is not None and note["created_at"] < only_new_since:
            continue
        on_mine = bool(files) and _files_meet(files, note.get("files") or [])
        same_task = not task or not note.get("task") or note.get("task") == task
        if session_id in (note.get("to") or []):
            rank = -1  # the graph routed it to this session: a question for it, a reply to it
        elif on_mine:
            rank = 0 if note["kind"] in ("CLAIM", "FAIL") else 1
        elif same_task and note["kind"] in ("FAIL", "CLAIM"):
            rank = 2
        elif same_task and wide:
            rank = 3
        else:
            continue
        ranked.append((rank, note))
    ranked.sort(key=lambda r: r[0])  # stable: newest first inside a rank
    return [n for _, n in ranked[:limit]]


def _ago(created) -> str:
    try:
        then = dt.datetime.fromisoformat(str(created))
    except ValueError:
        return ""
    secs = max(0, (now() - then).total_seconds())
    return "just now" if secs < 60 else f"{int(secs // 60)} min ago" if secs < 3600 else \
        f"{int(secs // 3600)} h ago" if secs < 86400 else f"{int(secs // 86400)} d ago"


def line(note: dict, for_session: Optional[str] = None) -> str:
    who = note.get("tool") or note.get("dev") or "an agent"
    if note.get("agent"):
        who = f"{note['agent']}, {who}"
    if note["kind"] == "PART":
        state = "done" if note.get("done") else "open - claim it with board_write kind=CLAIM part=" + note["id"] \
            if note.get("open") else (note.get("status") if note.get("status") in ("checking", "needs tests") else "claimed")
        if not note.get("done") and note.get("depends_on"):
            state += f"; after {', '.join(note['depends_on'])}"
        files = f"; files: {', '.join(note['files'][:4])}" if note.get("files") else ""
        return f"- [PART {note['id']}] {note['text']} ({state}{files})"
    if note.get("title"):
        who += f', "{_clean(note["title"], 50)}"'
    files = note.get("files") or []
    where = f"; files: {', '.join(files[:4])}" + (f" +{len(files) - 4}" if len(files) > 4 else "") if files else ""
    more = f" (more: board_unfold {note['id']})" if note.get("detail") and note["detail"] != note["text"] else ""
    ask = ""
    if note["kind"] == "QUESTION":
        ask = f" - answer with board_write kind=REPLY reply_to={note['id']}"
        if for_session and for_session in (note.get("to") or []):
            ask = " - asked of you, as you work on these files" + ask
    elif note.get("reply_to"):
        ask = f" (reply to {note['reply_to']})"
    kinds = sorted({e["kind"] for e in note.get("evidence") or []})
    confirmed = "confirmed by " + " and ".join({"tests": "tests", "person": "a person", "agents": "other agents"}[k]
                                                for k in kinds) if kinds else "confirmed"
    state = {"confirmed": confirmed, "unconfirmed": "unconfirmed",
             "disputed": "disputed"}.get(trust(note) or "")
    if state and note["kind"] != "PATCH_SUMMARY":
        ask += f" - if it is wrong, say so: board_write kind=WRONG reply_to={note['id']}" \
            if state == "unconfirmed" else ""
    state = f"; {state}" if state else ""
    return f"- [{note['kind']}] {note['text']} ({who}, {_ago(note['created_at'])}{where}{state}){more}{ask}"


def text(notes: list, heading: str, for_session: Optional[str] = None) -> Optional[str]:
    if not notes:
        return None
    return heading + "\n" + "\n".join(line(n, for_session) for n in notes)
