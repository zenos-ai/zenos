"""zenos.manage.learn - from notes to skills (PLAN.md section 17, step 7).

Agents leave notes on the board while they work. Some of them hold knowledge another agent can
reuse: how a part was solved once its tests passed, a failure and what fixed it, a technical
fact about the code. candidates() finds those notes - one agent's note is enough when its tests
confirm it - and drops the notes that only coordinate the team ("agent 3 claimed T9").

How a candidate enters the private graph is the company's choice (Mo, 2026-12-28), a setting
only a person changes: by default one confirmed by tests is added on its own (add_tested); with
"approve first" a person approves it. Either way it becomes a Skill or a Rule applied to the files
the notes were about, so zenos hands it to every agent that works on them. A person can drop a
candidate (it is not proposed again) and remove any skill already in the graph (remove; it is not
added again). Agents never approve, remove or change the setting: the hooks refuse an agent's
command that does (zenos.connect.hooks), as for KPIs and team mode.

Nothing here leaves the private part. Publishing a generic version is a separate step that a
person agrees to (the To publish list, zenos.manage.lesson_suggest).
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Optional

from zenos.store.schema import now
from zenos.work import board

# Notes that only coordinate the team: who holds what, who goes first, what was committed.
_SOURCE_KINDS = ("PATCH_SUMMARY", "FAIL", "FACT", "OBSERVED")


def _field(text: str, name: str) -> str:
    m = re.search(rf"(?:^|\|)\s*{name}=([^|]*)", text or "")
    return m.group(1).strip() if m else ""


def _files(note: dict) -> list:
    files = note.get("files") or []
    return [str(f) for f in files if f] if isinstance(files, list) else []


_LABEL = re.compile(r"^\s*[^\s:]+(?:\s+[^\s:]+){0,2}:\s+")  # a short label before a colon ("T5:", "T12 wizard half:")


def _unlabelled(text: str) -> str:
    """The text without a short leading label: what was done, not which task number it was."""
    rest = _LABEL.sub("", text or "", count=1)
    return rest if len(rest) >= 12 else (text or "")


def _known_files(store) -> list:
    """Every code or document file of the graph, written repo/path (as agents' notes write them)."""
    rows = store.con.execute("SELECT DISTINCT split_part(id, '::', 1) FROM nodes WHERE part = 'private' "
                             "AND type IN ('CodeEntity', 'Document')").fetchall()
    return sorted({f.split("#", 1)[0].replace(":", "/", 1) for f, in rows if ":" in f})


def named_files(named: str, known: list, likely: list) -> list:
    """The files a note says it changed, resolved against the graph's own files (repo/path).
    Notes write them as a repo name followed by that repo's files ("a plugin repo stats.py,
    views/*.py; acme plugins/stats.py"): a repo name sets where the names after it are looked
    up, until the next repo name or ";". A name fits a file whose path ends with it (a glob
    matches the path); when it fits several, the ones the task was expected to touch are kept,
    and a name that still fits more than three says nothing and is skipped."""
    import fnmatch
    repos = {f.split("/", 1)[0] for f in known}
    found, scope = [], None
    for chunk in re.split(r"(;)", named or ""):
        if chunk == ";":
            scope = None
            continue
        for token in re.split(r"[,\s]+", chunk):
            token = token.strip("`'\"()[].").removeprefix("./")
            if token in repos:
                scope = token
                continue
            if not token or ("." not in token and "/" not in token):
                continue
            pool = [f for f in known if scope is None or f.startswith(scope + "/")]
            if "*" in token:
                fits = [f for f in pool if fnmatch.fnmatch(f, "*/" + token) and f in likely]
            else:
                fits = [f for f in pool if f == token or f.endswith("/" + token)]
            if len(fits) > 1:
                fits = [f for f in fits if f in likely] or fits
            if 0 < len(fits) <= 3:
                found += fits
    return list(dict.fromkeys(found))


def test_names(command: str) -> list:
    """What a test command ran, without the interpreter or local paths: its test file and folder
    arguments ("tests/test_frozen.py"), or [] when it names none."""
    return [t.rstrip(".") for t in (command or "").split() if not t.startswith(("-", "/")) and "test" in t.lower()
            and ("/" in t or "." in t or "::" in t)]


def _cid(kind: str, evidence: list) -> str:
    return "candidate:" + hashlib.sha256((kind + "|" + "|".join(sorted(evidence))).encode()).hexdigest()[:16]


SETTING_ID = "setting:skills_from_notes"
AUTO_BY = "zenos (confirmed by tests)"
_STATES = {"candidate_approved": "approved", "candidate_dropped": "dropped", "skill_removed": "removed"}


def _decided(store) -> dict:
    """{candidate id: "approved" | "dropped" | "removed"} from the audit trail (append-only; the
    last decision counts)."""
    rows = store.con.execute(
        "SELECT action, target FROM audit_log WHERE action IN ('candidate_approved', 'candidate_dropped', "
        "'skill_removed') ORDER BY created_at").fetchall()
    return {target: _STATES[action] for action, target in rows}


def get_setting(store) -> dict:
    """{"auto": bool, "by", "at"}: auto (the default) adds a candidate confirmed by tests to the
    graph on its own; otherwise a person approves each one first."""
    row = store.get_node(SETTING_ID)
    body = json.loads(row["body"] or "{}") if row else {}
    return {"auto": bool(body.get("auto", True)), "by": body.get("by"), "at": body.get("at")}


def set_setting(store, auto: bool, by: str) -> dict:
    body = json.dumps({"auto": bool(auto), "by": by, "at": now().isoformat()})
    if store.get_node(SETTING_ID):
        store.update_body([(SETTING_ID, body)])
    else:
        store.insert_nodes([{"id": SETTING_ID, "part": "private", "type": "Setting", "title": "Skills from notes",
                             "body": body, "source": "manage", "created_at": now(), "visibility": "normal"}])
    store.log_audit(by, "skills_setting", target=SETTING_ID, details="auto" if auto else "approve first")
    return get_setting(store)


def add_tested(store, model=None) -> list:
    """With the auto setting: every new candidate confirmed by tests becomes a Skill or Rule now.
    Returns the node ids added (none with "approve first")."""
    if not get_setting(store)["auto"]:
        return []
    return [approve(store, c["id"], actor=AUTO_BY, _found=c) for c in candidates(store, model=model) if c["confirmed"]]


def in_graph(store) -> list:
    """The Skills and Rules learned from notes that agents are given now, newest first."""
    rows = store.con.execute(
        "SELECT id, type, title, body, created_at FROM nodes WHERE part = 'private' AND type IN ('Skill', 'Rule') "
        "AND json_extract_string(body, '$.origin') = 'notes' ORDER BY created_at DESC").fetchall()
    out = []
    for nid, kind, title, body_s, created in rows:
        b = json.loads(body_s or "{}")
        out.append({"id": nid, "kind": kind, "title": title, "text": b.get("text"), "files": b.get("files") or [],
                    "confirmed": bool(b.get("confirmed_by_tests")), "added_by": b.get("approved_by"),
                    "automatic": b.get("approved_by") == AUTO_BY, "at": str(created)[:19]})
    return out


def remove(store, node_id: str, actor: str) -> None:
    """A person takes a skill learned from notes out of the graph: agents are no longer given it,
    and it is not added again. Its notes stay on the board."""
    if not any(s["id"] == node_id for s in in_graph(store)):
        raise ValueError(f"no skill from notes {node_id}")
    store.con.execute("DELETE FROM edges WHERE src = ? OR dst = ?", [node_id, node_id])
    store.con.execute("DELETE FROM nodes WHERE id = ?", [node_id])
    store.log_audit(actor, "skill_removed", target="candidate:" + node_id.split(":", 1)[1],
                    details=json.dumps({"node": node_id}))


def _passed_after(store, files: list, since) -> Optional[dict]:
    """A solution on those files, written after `since`, whose part's tests passed (the fix confirmed)."""
    parts = {p["id"]: p for p in board.parts(store)}
    for note in board.all_notes(store):
        piece = parts.get(note.get("part") or "")
        if (note.get("kind") == "PATCH_SUMMARY" and piece and piece.get("done")
                and set(_files(note)) & set(files) and str(note.get("created_at")) >= str(since)):
            return note
    return None


def candidates(store, include_decided: bool = False, model=None) -> list:
    """Candidate Skills and Rules from the board, best first: confirmed by tests before unconfirmed,
    then the most recent. Each: {"id", "kind" (Skill|Rule), "title", "text", "files",
    "evidence" (note ids), "confirmed" (bool), "why", "status" (new|approved|dropped)}. A note
    about who does what (coordination, sorted by meaning: zenos.share.meaning) is not a skill."""
    parts = {p["id"]: p for p in board.parts(store)}
    decided = _decided(store)
    known = _known_files(store)
    out, about_code = [], []
    for note in board.all_notes(store):
        kind = note.get("kind")
        if kind not in _SOURCE_KINDS:
            continue
        text = str(note.get("text") or "")
        files = _files(note)
        if board.trust(note) == "disputed":
            continue  # found wrong by another agent
        if kind == "PATCH_SUMMARY":
            piece = parts.get(note.get("part") or "")
            idea = _field(text, "idea")
            if not piece or not piece.get("done") or not idea:
                continue  # only a solution its tests confirmed
            idea = _unlabelled(idea)
            title = _unlabelled(str(piece.get("text") or "")).split(". ")[0][:120]
            evidence = [note["id"], piece["id"]]
            likely = sorted(set(files) | set(_files(piece)))
            tests = test_names((piece.get("last_test") or {}).get("command"))
            out.append({"kind": "Skill", "title": f"How it was done: {title}", "task": title, "text": idea,
                        "files": named_files(_field(text, "files"), known, likely) or likely,
                        "evidence": evidence, "confirmed": True, "tests": tests,
                        "said": _field(text, "evidence"),
                        "why": "a solution whose tests passed" + (f" ({', '.join(tests)})" if tests else ""),
                        "created_at": note.get("created_at")})
        elif kind == "FAIL":
            fixed = _passed_after(store, files, note.get("created_at")) if files else None
            out.append({"kind": "Rule", "title": "Watch out: " + text[:100], "text": text
                        + (f" (fixed later, tests passed: {_field(fixed.get('text', ''), 'idea')[:100]})" if fixed else ""),
                        "files": files, "evidence": [note["id"]] + ([fixed["id"]] if fixed else []),
                        "confirmed": bool(fixed), "why": "a failure later fixed and tested" if fixed else "a failure",
                        "created_at": note.get("created_at")})
        elif files:
            about_code.append({"kind": "Skill", "title": text[:100], "text": text + (f" {note.get('detail')}" if note.get("detail") else ""),
                        "files": files, "evidence": [note["id"]], "confirmed": board.trust(note) == "confirmed",
                        "why": f"a {kind.lower()} about the code" + (", confirmed by another agent's tests"
                                                                       if board.trust(note) == "confirmed" else ""),
                        "created_at": note.get("created_at")})
    if about_code:
        from zenos.share import meaning
        coordination = meaning.is_kind([c["title"] for c in about_code], "coordination", model)
        out += [c for c, team in zip(about_code, coordination) if not team]
    merged = {}
    for c in out:  # the same text noted by several sessions: one candidate, more evidence
        key = (c["kind"], re.sub(r"\W+", " ", c["text"].lower()).strip())
        if key in merged:
            m = merged[key]
            m["evidence"] = sorted(set(m["evidence"]) | set(c["evidence"]))
            m["files"] = sorted(set(m["files"]) | set(c["files"]))
            m["confirmed"] = m["confirmed"] or c["confirmed"]
            m["why"] += " (noted more than once)" if "more than once" not in m["why"] else ""
        else:
            merged[key] = c
    result = []
    for c in merged.values():
        c["id"] = _cid(c["kind"], c["evidence"])
        c["status"] = decided.get(c["id"], "new")
        if include_decided or c["status"] == "new":
            result.append(c)
    result.sort(key=lambda c: str(c["created_at"] or ""), reverse=True)
    return sorted(result, key=lambda c: not c["confirmed"])  # stable: confirmed first, newest first


def _file_nodes(store, files: list) -> list:
    """The graph's nodes for those files ("repo/path" -> "repo:path"), when they exist."""
    want = []
    for f in files:
        repo, _, rest = f.partition("/")
        if rest:
            want.append(f"{repo}:{rest}")
    present = store.node_ids_present(want) if want else []
    return sorted(present)


def approve(store, candidate_id: str, actor: str, text: Optional[str] = None, title: Optional[str] = None,
            _found: Optional[dict] = None) -> str:
    """A candidate becomes a Skill or Rule of the private graph (a person's approval, or add_tested):
    applied to its files, so every agent touching them gets it; its notes stay linked as evidence.
    Returns the node id."""
    match = _found or next((c for c in candidates(store, include_decided=True) if c["id"] == candidate_id), None)
    if match is None:
        raise ValueError(f"no candidate {candidate_id}")
    if match["status"] != "new":
        raise ValueError(f"{candidate_id} was already {match['status']}")
    node_id = f"{match['kind'].lower()}:{candidate_id.split(':', 1)[1]}"
    body = {"text": text or match["text"], "areas": [], "agents": [], "node_types": [],
            "learned_from": match["evidence"], "confirmed_by_tests": match["confirmed"], "files": match["files"],
            "origin": "notes", "approved_by": actor}
    ts = now()
    store.insert_nodes([{"id": node_id, "part": "private", "type": match["kind"], "title": title or match["title"],
                         "body": json.dumps(body), "source": "manage", "created_at": ts, "visibility": "normal"}])
    edges = [{"src": node_id, "dst": f, "type": "applies_to", "created_at": ts} for f in _file_nodes(store, match["files"])]
    edges += [{"src": node_id, "dst": e, "type": "learned_from", "created_at": ts} for e in match["evidence"]]
    store.insert_edges(edges)
    store.log_audit(actor, "candidate_approved", target=candidate_id, details=json.dumps({"node": node_id}))
    return node_id


def drop(store, candidate_id: str, actor: str) -> None:
    if not any(c["id"] == candidate_id for c in candidates(store)):
        raise ValueError(f"no new candidate {candidate_id}")
    store.log_audit(actor, "candidate_dropped", target=candidate_id)
