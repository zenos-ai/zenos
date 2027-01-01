"""zenos.work.layer - M6: tasks, sessions, checkpoints, team status, the session's own Path node.

Ported from orggraph 0.2.0's work.py, moved from its
own relational SQLite file onto the M1 graph store (private part): Task/Session/Checkpoint are
node types the M1 schema already defines, and graph_state.py's "covers"/"follows" edge semantics
(a checkpoint `follows` the previous one for the same dev+task, and `covers` the nodes changed
since then) replace work.py's flat JSON text columns with real graph edges - PLAN.md explicitly
calls for the graph_state.py checkpoint chain here, not a second relational store next to M1.

Checkpoints are automatic (git changes, zenos.work.git_changes) with the agent's own note merged
in, same as orggraph: the latest checkpoint for a dev+task prefers an "agent"-authored one, but
borrows the files/symbols from an "auto" one written right after it in the same session (the
agent's note plus the real diff). A Session tracks its own `covered` set - the symbol/file keys
already linked by a `covers` edge from one of its earlier checkpoints - so a second checkpoint in
the same session only covers what changed since the first one, not the whole session again.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from typing import Optional

from zenos.public.privacy import redact_secrets
from zenos.store.schema import now
from zenos.work import git_changes

CHECKPOINT_COVERS_LIMIT = 40
CHECKPOINT_RICH_LIMIT = 3000  # chars ("Cap 3 KB", Mo 2026-12-05) - bounds the richer split
# content (task prompts, rules, guard refusals, files read, last test, last thought) carried
# forward from a transcript; the existing where/changed/files/symbols fields (derived from the
# real git diff) are unaffected.
_READ_FILE_RE = re.compile(r'(?:^|[\s"\'(])((?:[\w.\-]+/)*[\w.\-]+\.(?:py|rst|toml|cfg|ini|yaml|yml|json|txt|in|md|sh))\b')


def _change_key(change: dict) -> str:
    base = f"{change['repo']}/{change['path']}"
    return f"{base}::{change['symbol']}" if change.get("symbol") else base


def upsert_task(store, task_id: str, title=None, description=None, owner=None, status=None) -> str:
    node_id = f"task:{task_id}"
    existing = store.get_node(node_id)
    if existing is None:
        body = {"title": title, "description": description, "owner": owner, "status": status or "open"}
        store.insert_nodes([{
            "id": node_id, "part": "private", "type": "Task", "title": title or task_id,
            "body": json.dumps(body), "source": "work", "created_at": now(), "visibility": "normal",
        }])
    else:
        body = json.loads(existing["body"]) if existing["body"] else {}
        for key, value in (("title", title), ("description", description), ("owner", owner), ("status", status)):
            if value is not None:
                body[key] = value
        store.update_body([(node_id, json.dumps(body))])
    return node_id


_ZENOS_COMMAND = re.compile(r"^\s*[/$]zenos(?:\s|$)")


def is_zenos_command(prompt: str) -> bool:
    """The user's own zenos command inside the agent (/zenos in Claude Code, $zenos in Codex): a
    question to zenos about the project, not work. It must not name a session or be kept as
    something the task asked for (Mo, 2026-12-22: a session started with /zenos was listed as
    "/zenos which KPIs ar there ?" instead of the feature it built)."""
    return bool(_ZENOS_COMMAND.match(prompt or ""))


def record_task_prompt(store, task_id: str, prompt: str) -> None:
    """Saves the real prompt on its Task node (body["prompts"], in order, exact repeats skipped;
    Mo, 2026-12-17) - the first one is what the task asked for, and what the R&D view matches on
    (zenos.manage.rd_patterns._company_work_texts). Private, like the Task itself."""
    prompt = redact_secrets((prompt or "").strip())  # a pasted key must never reach the store
    if not prompt:
        return
    node = store.get_node(upsert_task(store, task_id))
    body = json.loads(node["body"]) if node["body"] else {}
    prompts = body.setdefault("prompts", [])
    if prompt not in prompts:
        prompts.append(prompt)
        store.update_body([(node["id"], json.dumps(body))])




def earlier_requests(store, task_id: str, budget_chars: int, skip=(), model=None) -> str:
    """What the user already asked for on this task, for a session that starts without that
    conversation (Mo, 2026-12-21: rules given in the first session never reached the next one).
    Everything, word for word, while it fits. Otherwise the newest requests, and from the older
    ones only the sentences that set a rule or a decision (by meaning: zenos.share.meaning, the
    local embeddings). Free: no model call reads or rewrites it."""
    node = store.get_node(f"task:{task_id}")
    prompts = [p for p in (json.loads(node["body"] or "{}").get("prompts") or [] if node else [])
               if p not in skip and not p.startswith("<")  # "<...": a tool's own message, not the user's
               and not is_zenos_command(p)]
    lines = [f"- {' '.join(p.split())}" for p in prompts]
    if sum(len(line) + 1 for line in lines) <= budget_chars:
        return "\n".join(lines)
    recent, used = [], 0
    for line in reversed(lines):  # the newest get at most half of the room, long pastes are cut
        line = line if len(line) <= 600 else line[:600] + " ..."
        if used + len(line) + 1 > budget_chars // 2:
            break
        recent.insert(0, line)
        used += len(line) + 1
    older = []
    for prompt in reversed(prompts[:len(prompts) - len(recent)]):
        for sentence in reversed(re.split(r"(?<=[.!?])\s+|\n+", prompt)):
            line = "- " + " ".join(sentence.split())
            if 12 < len(line) <= 500 and line not in older:
                older.append(line)
    from zenos.share import meaning
    standing = dict(zip(older, meaning.is_kind([line[2:] for line in older], "standing_rule", model)))
    rules = []
    for line in older:  # newest first, as long as they fit
        if not standing[line]:
            continue
        if used + len(line) + 1 > budget_chars:
            break
        rules.insert(0, line)
        used += len(line) + 1
    return "\n".join(rules + recent)


def start_session(store, session_id: str, dev: str, task: Optional[str], workspace: str, base_commits: dict,
                  tool: str = "Claude Code", model: Optional[str] = None) -> str:
    """Idempotent: a repeat call for a session already known (Claude Code's own "resume"/
    "startup" re-fire of SessionStart) does not reset its state.

    tool/model (Mo, 2026-12-03): which coding agent and model drove this session - the Coders
    view's own lane header. Defaults to "Claude Code" (every session today is one), so an
    existing caller that never passes these keeps working unchanged; a caller using a different
    tool (the open-model HTTP path, or a future Codex/Cursor/Antigravity connector) passes its
    own values - same HTTP API, PLAN.md's own promise, not a Claude-Code-specific field."""
    node_id = f"session:{session_id}"
    if store.get_node(node_id) is None:
        body = {"dev": dev, "task": task, "workspace": workspace, "base_commits": base_commits,
                "ended": None, "injected": [], "prompts": 0, "injected_tokens": 0, "covered": [],
                "tool": tool, "model": model}
        store.insert_nodes([{
            "id": node_id, "part": "private", "type": "Session", "title": f"{dev} {session_id}",
            "body": json.dumps(body), "source": "work", "created_at": now(), "visibility": "normal",
        }])
    if task:
        upsert_task(store, task, owner=dev, status="in_progress")
    return node_id


def get_session(store, session_id: str) -> Optional[dict]:
    node = store.get_node(f"session:{session_id}")
    if node is None:
        return None
    return json.loads(node["body"]) if node["body"] else {}


def name_session(store, session_id: str, prompt: str) -> None:
    """The first prompt names the session (body["title"]) and every prompt is counted
    (body["asked"]), so it can be recognised even with no task, transcript or checkpoint."""
    session = get_session(store, session_id)
    text = " ".join(redact_secrets(prompt or "").split())
    if session is None or not text:
        return
    session["asked"] = session.get("asked", 0) + 1
    if not is_zenos_command(text) and (not session.get("title") or is_zenos_command(session["title"])):
        session["title"] = text if len(text) <= 80 else text[:79] + "…"
    store.update_body([(f"session:{session_id}", json.dumps(session))])


def record_injection(store, session_id: str, keys: list, tokens: int, detail: Optional[dict] = None):
    """detail, if given: {item_id: {"why": str, "score": float|None}} - the dashboard's own
    "recommended context" panel needs a reason and score per item after the fact, not just the
    bare id list build_scope's own recall logic uses (Mo, 2026-12-03). Stored separately
    (session["injected_detail"]) so "injected" itself - the plain id list every existing caller
    and test already depends on - is never reshaped. Merged, not replaced: an id injected again
    later (e.g. re-sent on edit) keeps its most recent reason/score."""
    node_id = f"session:{session_id}"
    session = get_session(store, session_id) or {}
    injected = session.get("injected", [])
    injected.extend(k for k in keys if k not in injected)
    session["injected"] = injected
    session["prompts"] = session.get("prompts", 0) + 1
    session["injected_tokens"] = session.get("injected_tokens", 0) + tokens
    if detail:
        injected_detail = session.get("injected_detail", {})
        injected_detail.update(detail)
        session["injected_detail"] = injected_detail
    store.update_body([(node_id, json.dumps(session))])


def add_hints(store, session_id: str, new: list) -> None:
    """Hints just given to this session, to be watched (PLAN.md section 14, part 4)."""
    from zenos.work import hints as hints_mod
    session = get_session(store, session_id)
    if session is None or not new:
        return
    hints = (session.get("hints") or []) + new
    while len(hints) > hints_mod.MAX_HINTS:  # the oldest judged one goes, its verdict kept in the counts
        old = next((h for h in hints if h.get("status") != "watching"), hints[0])
        hints.remove(old)
        done = session.setdefault("told_done", {}).setdefault(old.get("kind") or "earlier work", {})
        done[old.get("status") or "watching"] = done.get(old.get("status") or "watching", 0) + 1
    session["hints"] = hints
    store.update_body([(f"session:{session_id}", json.dumps(session))])


def watch_hints(store, session_id: str, step: dict) -> bool:
    """One tool call of the session against its hints still watched. True while any is."""
    from zenos.work import hints as hints_mod
    session = get_session(store, session_id)
    hints = (session or {}).get("hints") or []
    watching = [h for h in hints if h.get("status") == "watching"]
    if not watching:
        return False
    if [hints_mod.observe(h, step) for h in watching]:  # every one, not just the first
        store.update_body([(f"session:{session_id}", json.dumps(session))])
    return any(h.get("status") == "watching" for h in hints)


def end_session(store, session_id: str):
    from zenos.work import hints as hints_mod
    session = get_session(store, session_id)
    if session is None:
        return
    for hint in session.get("hints") or []:
        hints_mod.close(hint)
    from zenos.work import board
    board.close_claims(store, session_id)
    session["ended"] = now().isoformat()
    store.update_body([(f"session:{session_id}", json.dumps(session))])


def current_session_id(store, dev: str) -> Optional[str]:
    """The dev's own most recently started session that has not ended yet - how
    zenos.connect.mcp_server's save_checkpoint finds which session to attach a checkpoint to
    (an MCP tool call carries no session_id of its own, unlike a Claude Code hook event)."""
    row = store.con.execute(
        "SELECT id FROM nodes WHERE type = 'Session' AND json_extract_string(body, '$.dev') = ? "
        "AND json_extract_string(body, '$.ended') IS NULL ORDER BY created_at DESC LIMIT 1",
        [dev],
    ).fetchone()
    return row[0].split(":", 1)[1] if row else None


def _latest_checkpoint_id(store, dev: str, task: Optional[str]) -> Optional[str]:
    where = "type = 'Checkpoint' AND json_extract_string(body, '$.dev') = ?"
    params = [dev]
    if task:
        where += " AND json_extract_string(body, '$.task') = ?"
        params.append(task)
    row = store.con.execute(
        f"SELECT id FROM nodes WHERE {where} ORDER BY created_at DESC LIMIT 1", params
    ).fetchone()
    return row[0] if row else None


def add_checkpoint(
    store, dev: str, task: Optional[str], session_id: str, author: str,
    where_text: str = "", changed: str = "", open_text: str = "", next_text: str = "",
    changes: Optional[list] = None, files_read: Optional[list] = None,
    task_prompts: Optional[list] = None, rules: Optional[list] = None, guard_refusals: Optional[list] = None,
) -> str:
    """changes: the full list of zenos.work.git_changes.changes_since() entries since the
    session started - this function itself dedupes against the session's own `covered` set, so
    passing the same full list at every checkpoint in a session is correct (the second checkpoint
    still only covers what changed since the first). files_read, task_prompts, rules,
    guard_refusals (Mo, 2026-12-05): tier_guard_split's own richer checkpoint - files this
    session looked at (not necessarily changed) each with a short note, the task's own verbatim
    prompt(s), standing rules (built-in plus the graph's own Rule nodes), and any PreToolUse
    guard denials already seen in this session - all carried forward from its own transcript.
    Every other caller leaves these empty, same body shape as before."""
    changes = changes or []
    session = get_session(store, session_id) or {}
    covered = set(session.get("covered", []))
    new_changes = [c for c in changes if _change_key(c) not in covered]

    previous = _latest_checkpoint_id(store, dev, task)  # must run before this checkpoint's own insert

    node_id = f"checkpoint:{uuid.uuid4().hex[:16]}"
    files = sorted({c["repo"] + "/" + c["path"] for c in changes})
    symbols = [f"{c['change']} {c['symbol']}" for c in new_changes if c.get("symbol")]
    body = {"dev": dev, "task": task, "session_id": session_id, "author": author,
            "where_text": where_text, "changed": changed, "open_text": open_text, "next_text": next_text,
            "files": files, "symbols": symbols, "files_read": files_read or [],
            "task_prompts": task_prompts or [], "rules": rules or [], "guard_refusals": guard_refusals or []}
    ts = now()
    store.insert_nodes([{
        "id": node_id, "part": "private", "type": "Checkpoint", "title": where_text or node_id,
        "body": json.dumps(body), "source": f"work:{author}", "created_at": ts, "visibility": "normal",
    }])

    edge_rows = []
    if previous:
        edge_rows.append({"src": node_id, "dst": previous, "type": "follows",
                          "why": "same dev/task lineage", "source": "work", "created_at": ts})
    limited = new_changes[:CHECKPOINT_COVERS_LIMIT]
    target_ids = [f"{c['repo']}:{c['path']}" + (f"::{c['symbol']}" if c.get("symbol") else "") for c in limited]
    present = store.node_ids_present(target_ids)
    for change, target_id in zip(limited, target_ids):
        if target_id in present:
            edge_rows.append({"src": node_id, "dst": target_id, "type": "covers",
                              "why": f"{change['change']} since the last checkpoint", "source": "work",
                              "created_at": ts})
    if edge_rows:
        store.insert_edges(edge_rows)

    covered |= {_change_key(c) for c in new_changes}
    session["covered"] = sorted(covered)
    store.update_body([(f"session:{session_id}", json.dumps(session))])
    return node_id


def update_turn_checkpoint(store, session_id: str, where_text: str, changed: str, open_text: str,
                           changes: list, still_open: bool = True) -> Optional[str]:
    """Bring this session's own "turn end" checkpoint up to date instead of adding one per turn.
    Returns its id, or None when the session has none or something newer (the agent's own note,
    a compaction) came after it - then the caller adds a new checkpoint."""
    row = store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Checkpoint' AND "
        "json_extract_string(body, '$.session_id') = ? ORDER BY created_at DESC LIMIT 1", [session_id]
    ).fetchone()
    body = json.loads(row[1]) if row else {}
    if not body.get("open_turn"):
        return None
    session = get_session(store, session_id) or {}
    covered = set(session.get("covered", []))
    new_changes = [c for c in changes if _change_key(c) not in covered]
    body.update(where_text=where_text, changed=changed, open_text=open_text, open_turn=still_open,
                files=sorted({c["repo"] + "/" + c["path"] for c in changes}),
                symbols=body["symbols"] + [f"{c['change']} {c['symbol']}" for c in new_changes if c.get("symbol")])
    store.update_body([(row[0], json.dumps(body))])
    store.con.execute("UPDATE nodes SET title = ? WHERE id = ?", [where_text, row[0]])
    limited = new_changes[:CHECKPOINT_COVERS_LIMIT]
    targets = [f"{c['repo']}:{c['path']}" + (f"::{c['symbol']}" if c.get("symbol") else "") for c in limited]
    present = store.node_ids_present(targets)
    store.insert_edges([{"src": row[0], "dst": t, "type": "covers", "why": f"{c['change']} in this session",
                         "source": "work", "created_at": now()} for c, t in zip(limited, targets) if t in present])
    session["covered"] = sorted(covered | {_change_key(c) for c in new_changes})
    store.update_body([(f"session:{session_id}", json.dumps(session))])
    return row[0]


def task_results(store, task: str, skip: Optional[str] = None, exclude: Optional[str] = None,
                 limit: int = 4, chars: int = 400, hide=()) -> list:
    """The latest result of each recent session on this task, other than the one already handed
    over in full: two agents on one task each leave a result, and the next session needs both."""
    rows = store.con.execute(
        "SELECT body FROM nodes WHERE type = 'Checkpoint' AND json_extract_string(body, '$.task') = ? "
        "AND json_extract_string(body, '$.outcome') <> '' ORDER BY created_at DESC LIMIT 50", [task]).fetchall()
    out, seen = [], {skip, exclude} | set(hide)
    for (body_s,) in rows:
        body = json.loads(body_s)
        if body.get("session_id") in seen:
            continue
        seen.add(body.get("session_id"))
        session = get_session(store, body.get("session_id") or "") or {}
        outcome = body["outcome"]
        out.append({"tool": session.get("tool") or "Agent", "title": (session.get("title") or "")[:80],
                    "outcome": outcome if len(outcome) <= chars else outcome[:chars - 1] + "…"})
        if len(out) >= limit:
            break
    return out


def recent_work_on(store, files: list, limit: int = 3) -> list:
    """The latest finished result on each of these files: [{"file", "session", "outcome"}], so an
    agent looking a file up learns what was last done to it and why, newest first, one per file."""
    wanted = list(dict.fromkeys(files))
    if not wanted:
        return []
    rows = store.con.execute(
        "SELECT body FROM nodes WHERE type = 'Checkpoint' AND json_extract_string(body, '$.outcome') <> '' "
        "ORDER BY created_at DESC LIMIT 200").fetchall()
    out, seen = [], set()
    for (body_s,) in rows:
        body = json.loads(body_s)
        touched = set(body.get("files") or []) | {r.get("file") for r in body.get("files_read") or []}
        for file in wanted:
            if file in touched and file not in seen and file in set(body.get("files") or []):
                session = get_session(store, body.get("session_id") or "") or {}
                out.append({"file": file, "session": f"{session.get('tool') or 'an agent'}, "
                            f"\"{(session.get('title') or body.get('task') or '')[:80]}\"",
                            "outcome": body["outcome"][:300]})
                seen.add(file)
        if len(out) >= limit:
            break
    return out


TRAIL_KINDS = {"status", "ask", "note", "answer", "read", "search", "lookup", "edit", "test", "run", "tool"}


def clean_trail(raw) -> Optional[dict]:
    """A hook's reasoning trail (zenos.work.trail.summary), checked field by field: it comes over
    HTTP, so nothing in it is trusted to be the right shape or size, and secrets are removed."""
    if not isinstance(raw, dict):
        return None

    def text(value, limit):
        return redact_secrets(" ".join(str(value or "").split()))[:limit]

    def files(value):
        return [text(f, 200) for f in (value if isinstance(value, list) else [])[:8] if isinstance(f, str)]

    def ok(value):
        return value if isinstance(value, bool) else None
    steps = [{"k": s["k"], "t": text(s.get("t"), 900), "f": files(s.get("f")), "ok": ok(s.get("ok")),
              **({"w": True} if s.get("w") is True else {})}
             for s in (raw.get("steps") if isinstance(raw.get("steps"), list) else [])[-80:]
             if isinstance(s, dict) and s.get("k") in TRAIL_KINDS]
    read = [{"file": text(r.get("file"), 200), "finding": text(r.get("finding"), 200)}
            for r in (raw.get("files_read") if isinstance(raw.get("files_read"), list) else [])[:20]
            if isinstance(r, dict) and r.get("file")]
    tests = [{"command": text(t.get("command"), 200), "ok": ok(t.get("ok")),
              "run": text(t.get("run"), 200) or None, "repo": text(t.get("repo"), 100) or None}
             for t in (raw.get("tests") if isinstance(raw.get("tests"), list) else [])[-6:] if isinstance(t, dict)]
    if not steps:
        return None
    return {"steps": steps, "outcome": text(raw.get("outcome"), 900), "files_read": read, "tests": tests}


def set_trail(store, checkpoint_id: str, reasoning: dict) -> None:
    """Keeps the session's reasoning trail on its checkpoint, and links the checkpoint to the
    indexed files the agent read, so the graph shows where it looked as well as what it changed."""
    body = json.loads(store.get_node(checkpoint_id)["body"])
    session = get_session(store, body.get("session_id") or "")
    first_ask = next((s["t"] for s in reasoning["steps"] if s["k"] == "ask"), None)
    if session is not None and first_ask and (not session.get("title") or is_zenos_command(session["title"])):
        # a session named by a zenos command before that was skipped: name it by its real request
        session["title"] = first_ask if len(first_ask) <= 80 else first_ask[:79] + "…"
        store.update_body([(f"session:{body['session_id']}", json.dumps(session))])
    body.update(trail=reasoning["steps"], outcome=reasoning["outcome"], tests=reasoning["tests"],
                files_read=reasoning["files_read"] or body.get("files_read") or [])
    store.update_body([(checkpoint_id, json.dumps(body))])
    targets = [r["file"].replace("/", ":", 1) for r in reasoning["files_read"]]
    present = store.node_ids_present(targets)
    linked = {r[0] for r in store.con.execute(
        "SELECT dst FROM edges WHERE src = ? AND type = 'read'", [checkpoint_id]).fetchall()}
    store.insert_edges([{"src": checkpoint_id, "dst": t, "type": "read", "why": "the agent read it",
                         "source": "work", "created_at": now()} for t in targets if t in present and t not in linked])
    fill_session_path(store, body.get("session_id") or "", body, reasoning)


# The trail's kinds in the words public agent paths use (zenos.public.pattern), so this team's
# own paths and imported public ones can be compared and turned into patterns the same way.
# The operating systems' temporary folders (macOS, Linux, Windows).
_TEMP_PLACE = re.compile(r"/tmp/|/private/tmp|/var/folders/|\bmktemp\b|\$\{?TMPDIR|%TEMP%|\$env:TEMP"
                         r"|AppData[\\/]Local[\\/]Temp|New-TemporaryFile", re.I)
_PATH_WORD = {"search": "search", "lookup": "search", "read": "read", "edit": "edit", "test": "run_tests"}


def trail_step_types(steps: list) -> list:
    """search/read/edit/run_tests/fix in order; an edit after the first test run is a "fix"."""
    out, tested = [], False
    for step in steps:
        word = _PATH_WORD.get(step.get("k"))
        if word == "run_tests":
            tested = True
        elif word == "edit" and tested:
            word = "fix"
        if word:
            out.append(word)
    return out


def fill_session_path(store, session_id: str, checkpoint: dict, reasoning: dict) -> Optional[str]:
    """The session's Path, filled from its reasoning trail at every checkpoint (PLAN.md section 14,
    part 1): steps, files read and changed, the test command that passed, whether the last test
    run passed (resolved) and the result. The trail comes from the hooks, so this works for any
    agent, for a server in a container, and for a session still open; session end only adds to it."""
    if not session_id or not reasoning.get("steps"):
        return None
    node_id = f"path:{session_id}"
    existing = store.get_node(node_id)
    body = json.loads(existing["body"]) if existing and existing.get("body") else {"session_id": session_id}
    session = get_session(store, session_id) or {}
    tests = reasoning.get("tests") or []
    # A run in a temporary folder is a side check (a copy with a feature switched off to prove the
    # tests catch it, say): it is kept in the steps but does not decide whether the work passed.
    main = [t for t in tests if not _TEMP_PLACE.search(t.get("command") or "")]
    passed = [t.get("run") or t["command"].split(" -> ", 1)[0] for t in main if t.get("ok")]
    runs = dict(body.get("test_commands") or {})
    for t in main:
        if t.get("ok") and t.get("run") and t.get("repo"):
            runs[t["repo"]] = t["run"]
    body.update(
        dev=body.get("dev") or session.get("dev"), task=body.get("task") or checkpoint.get("task") or session.get("task"),
        tool=session.get("tool"), title=session.get("title"),
        # changed: what git saw, and the files an editor tool or a patch wrote (sure of the
        # target, unlike a shell command that may only copy a file somewhere)
        files=sorted(set(body.get("files") or []) | set(checkpoint.get("files") or [])
                     | {f for step in reasoning["steps"] if step.get("w") for f in step.get("f") or []}),
        files_read=[r["file"] for r in reasoning.get("files_read") or []],
        findings={**(body.get("findings") or {}),
                  **{r["file"]: r["finding"] for r in reasoning.get("files_read") or [] if r.get("finding")}},
        step_types=trail_step_types(reasoning["steps"]), steps=reasoning["steps"][-80:], tests=tests,
        test_command=passed[-1] if passed else body.get("test_command"), test_commands=runs,
        resolved=main[-1].get("ok") if main else body.get("resolved"),
        outcome=reasoning.get("outcome") or body.get("outcome") or "", updated=now().isoformat())
    if existing:
        store.update_body([(node_id, json.dumps(body))])
    else:
        store.insert_nodes([{"id": node_id, "part": "private", "type": "Path", "title": f"session {session_id}",
                             "body": json.dumps(body), "source": f"work:session:{session_id}",
                             "created_at": now(), "visibility": "normal"}])
    _link_task_run(store, body.get("task"), node_id)
    return node_id


def hidden_sessions(store, session_id: str) -> set:
    """The sessions a team-run session must not learn from (PLAN.md section 17, step 2): those of
    other team runs, so one benchmark run never starts from another's answer. Work from before or
    outside the runs stays visible, the same for every arm. Empty for a session not in a run."""
    me = get_session(store, session_id) or {}
    if not me.get("team_run"):
        return set()
    rows = store.con.execute(
        "SELECT id FROM nodes WHERE type = 'Session' AND json_extract_string(body, '$.team_run') IS NOT NULL "
        "AND json_extract_string(body, '$.team_run') <> ?", [me["team_run"]]).fetchall()
    return {r[0].split(":", 1)[1] for r in rows}


def earlier_work(store, file: str, session_id: str, hide=()) -> Optional[dict]:
    """The latest other session's work on this file ("repo/path"), from the sessions' Paths
    (PLAN.md section 14, part 3): who, whether it is still open, whether it changed the file or
    only read it, its steps, its last project test run and result, and what it noted on reading
    the file. None when no other session touched it."""
    rows = store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Path' AND part = 'private' AND body LIKE ? "
        "ORDER BY json_extract_string(body, '$.updated') DESC NULLS LAST LIMIT 20",
        ["%" + json.dumps(file)[1:-1] + "%"]).fetchall()
    best = None  # the latest session that changed the file; else the latest that read it
    for node_id, body_s in rows:
        body = json.loads(body_s)
        other = body.get("session_id") or node_id.split(":", 1)[1]
        changed, read = file in (body.get("files") or []), file in (body.get("files_read") or [])
        if other == session_id or other in hide or not (changed or read) or not body.get("step_types"):
            continue
        if changed:
            best = (node_id, body, other, changed)
            break
        best = best or (node_id, body, other, changed)
    if best is None:
        return None
    node_id, body, other, changed = best
    session = get_session(store, other) or {}
    return {"file": file, "session_id": other, "tool": session.get("tool") or body.get("tool") or "An agent",
            "dev": session.get("dev") or body.get("dev"), "open": not session.get("ended"),
            "title": session.get("title") or body.get("title") or "", "changed": changed,
            "steps": body["step_types"], "test_command": body.get("test_command"),
            "resolved": body.get("resolved"), "outcome": body.get("outcome") or "",
            "finding": (body.get("findings") or {}).get(file, "")}


_FIELD = re.compile(r"(?:^|\|)\s*idea=([^|]*)")


def handoff(store, file: str, session_id: str, hide=(), skip=(), held: Optional[dict] = None,
            sent: Optional[set] = None) -> Optional[dict]:
    """What the team already knows about this file ("repo/path"), from the graph's own records
    (Mo, 2026-12-28): solutions whose tests passed, with the test that proved them; solutions tried
    whose tests have not passed; failures; facts and observations - newest first, from other
    sessions, not disputed, not in `skip` (note ids already told). held/sent: kinds held back
    (zenos.work.told) and this session's sent set. None when the graph knows nothing."""
    from zenos.work import board, told
    parts = {p["id"]: p for p in board.parts(store)}
    found = {"worked": [], "tried": [], "failed": [], "facts": []}
    for note in board.all_notes(store):
        kind = told.note_kind(note)
        if (not kind or note["id"] in skip or note.get("session_id") == session_id or note.get("session_id") in hide
                or board.trust(note) == "disputed" or not board._files_meet([file], note.get("files") or [])):
            continue
        if note["kind"] == "PATCH_SUMMARY":
            match = _FIELD.search(note.get("text") or "")
            idea = (match.group(1) if match else note.get("text") or "").strip()
            piece = parts.get(note.get("part") or "") or {}
            test = (piece.get("last_test") or {}).get("command")
            group = "worked" if piece.get("done") else "tried"
            entry = {"note": note, "kind": kind if group == "worked" else told.TRIED, "text": idea, "test": test}
        else:
            group = "failed" if note["kind"] == "FAIL" else "facts"
            entry = {"note": note, "kind": kind, "text": note.get("text") or "", "test": None}
        if idea_cap(group, found) and told.allow(entry["kind"], held or {}, sent if sent is not None else set()):
            found[group].append(entry)
    if not any(found.values()):
        return None
    return {"file": file, **found}


def idea_cap(group: str, found: dict) -> bool:
    return len(found[group]) < {"worked": 2, "tried": 1, "failed": 2, "facts": 2}[group]


def handoff_text(items: list) -> str:
    """"Before you work on ...": one block per file, each note said once."""
    from zenos.work import board

    def cut(text, limit):
        text = " ".join(str(text).split())
        return text if len(text) <= limit else text[:limit - 1] + "…"

    def who(note):
        name = note.get("agent") or note.get("tool") or note.get("dev") or "an agent"
        return f"{name}, {board._ago(note['created_at'])}".rstrip(", ")

    out, said = [], set()
    for item in items:
        lines = []
        for group, label in (("worked", "Worked"), ("tried", "Tried, tests not passed yet"),
                             ("failed", "Failed"), ("facts", "Fact")):
            for e in item[group]:
                if e["note"]["id"] in said:
                    continue
                said.add(e["note"]["id"])
                proof = f" - tests passed: {cut(e['test'], 80)}" if group == "worked" and e["test"] else ""
                state = board.trust(e["note"]) if group in ("failed", "facts") else None
                trust = {"confirmed": "; confirmed", "unconfirmed": "; unconfirmed - if it is wrong, say so: "
                         f"board_write kind=WRONG reply_to={e['note']['id']}"}.get(state or "", "")
                lines.append(f"  {label}: {cut(e['text'], 180)}{proof} ({who(e['note'])}{trust}).")
        if lines:
            out.append(f"Before you work on {item['file']} - what the team already knows:\n" + "\n".join(lines))
    return "\n".join(out)


def _steps_line(steps: list) -> str:
    """read, edit, run_tests, fix, fix, run_tests -> "read -> edit -> run_tests -> fix x2 -> run_tests"."""
    out = []
    for word in steps:
        if out and out[-1][0] == word:
            out[-1][1] += 1
        else:
            out.append([word, 1])
    shown = [w if n == 1 else f"{w} x{n}" for w, n in out]
    return " -> ".join(shown if len(shown) <= 12 else shown[:4] + ["..."] + shown[-6:])


def by_the_way_text(works: list) -> str:
    """A few lines for an agent about to work on files another session already worked on: one
    block per session, its files named once, its steps and result said once."""
    def cut(text, limit):
        text = " ".join(str(text).split())
        return text if len(text) <= limit else text[:limit - 1] + "…"
    blocks = {}
    for work in works:
        blocks.setdefault(work["session_id"], []).append(work)
    out = []
    for group in blocks.values():
        work = group[0]
        who = f"{work['tool']}" + (f" ({work['dev']})" if work.get("dev") else "")
        when = "still working on it now" if work["open"] else "finished"
        changed = [w["file"] for w in group if w["changed"]]
        read = [w["file"] for w in group if not w["changed"]]
        did = "; ".join(p for p in (f"changed {', '.join(changed)}" if changed else "",
                                    f"read {', '.join(read)} without changing it" if read else "") if p)
        lines = [f"By the way - earlier work: {who}, \"{cut(work['title'], 80)}\", {when}; {did}.",
                 f"  Steps: {_steps_line(work['steps'])}."]
        if work.get("test_command"):
            state = {True: "passed", False: "failed"}.get(work.get("resolved"), "result unknown")
            lines.append(f"  Last test run: {work['test_command']} ({state}).")
        for w in group:
            if w.get("finding"):
                lines.append(f"  Noted on reading {w['file']}: {cut(w['finding'], 160)}")
        if work.get("outcome"):
            lines.append(f"  Result: {cut(work['outcome'], 200)}")
        out.append("\n".join(lines))
    return "\n".join(out)


_ABS_PATH = re.compile(r"(?:^|[\s=:'\"(])(/[^\s'\"]+|[A-Za-z]:[\\/][^\s'\"]+|~/[^\s'\"]*)")


def _usable_in(command: str, learned_in: str, workspace: Optional[str]) -> bool:
    """A learned command fits another workspace only when it names no absolute path: a program or
    folder path belongs to the place it was learned in (another folder, another machine), and an
    agent elsewhere may be unable or not allowed to run it (Mo, 2026-12-30)."""
    if not workspace or not learned_in or os.path.normpath(learned_in) == os.path.normpath(workspace):
        return True
    return not _ABS_PATH.search(command)


def learned_test_commands(store, workspace: Optional[str] = None) -> dict:
    """{repo: {"cmd", "sessions", "learned": True}}: per repo, the test command of the latest
    session whose project test run passed there, and how many sessions it passed in (PLAN.md
    section 14, part 2). With a workspace, a command learned in another workspace is left out when
    it names an absolute path. Read from the sessions' Paths; nothing runs."""
    rows = store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Path' AND part = 'private' "
        "AND json_extract_string(body, '$.test_commands') IS NOT NULL "
        "ORDER BY json_extract_string(body, '$.updated') DESC NULLS LAST").fetchall()
    places = {}
    if workspace:
        places = {r[0].split(":", 1)[1]: r[1] or "" for r in store.con.execute(
            "SELECT id, json_extract_string(body, '$.workspace') FROM nodes WHERE type = 'Session'").fetchall()}
    out = {}
    for node_id, body_s in rows:
        body = json.loads(body_s)
        learned_in = places.get(body.get("session_id") or node_id.split(":", 1)[1], "")
        for repo, command in (body.get("test_commands") or {}).items():
            if not _usable_in(command, learned_in, workspace):
                continue
            entry = out.setdefault(repo, {"cmd": command, "sessions": 0, "learned": True})
            entry["sessions"] += entry["cmd"] == command
    return out


def _link_task_run(store, task: Optional[str], node_id: str) -> None:
    if task and not store.con.execute("SELECT 1 FROM edges WHERE src = ? AND dst = ? AND type = 'task_run'",
                                      [f"task:{task}", node_id]).fetchone():
        store.insert_edges([{"src": f"task:{task}", "dst": node_id, "type": "task_run",
                             "why": "this session's own path", "source": "work", "created_at": now()}])


def mark_turn_checkpoint(store, checkpoint_id: str) -> None:
    body = json.loads(store.get_node(checkpoint_id)["body"])
    body["open_turn"] = True
    store.update_body([(checkpoint_id, json.dumps(body))])


def latest_checkpoint(store, dev: Optional[str] = None, task: Optional[str] = None, hide=()) -> Optional[dict]:
    """The latest checkpoint for a dev or task, agent note merged with the automatic one written
    right after it in the same session (the real diff behind the agent's own words)."""
    where = []
    params = []
    if task:
        where.append("json_extract_string(body, '$.task') = ?")
        params.append(task)
    elif dev:
        where.append("json_extract_string(body, '$.dev') = ?")
        params.append(dev)
    if hide:
        where.append("coalesce(json_extract_string(body, '$.session_id'), '') NOT IN (" + ",".join("?" * len(hide)) + ")")
        params.extend(sorted(hide))
    clause = ("WHERE type = 'Checkpoint' AND " + " AND ".join(where)) if where else "WHERE type = 'Checkpoint'"
    rows = store.con.execute(
        f"SELECT id, body FROM nodes {clause} ORDER BY created_at DESC LIMIT 2", params
    ).fetchall()
    if not rows:
        return None
    parsed = [json.loads(b) for _, b in rows]
    if len(parsed) == 2 and parsed[0]["session_id"] == parsed[1]["session_id"] \
            and parsed[0]["author"] == "auto" and parsed[1]["author"] == "agent":
        result = dict(parsed[1])
        result["files"], result["symbols"] = parsed[0]["files"], parsed[0]["symbols"]
    else:
        result = parsed[0]
    # Which tool drove this (Mo, 2026-12-10, roadmap item 3): team_status and session_start's own
    # "your last checkpoint" text both go through here, so this is the one place that needs it -
    # a Checkpoint's own body has no "tool" field, only its session_id, so look up the Session.
    session = get_session(store, result["session_id"])
    result["tool"] = (session or {}).get("tool", "Claude Code")
    return result


def team_status(store, exclude_dev: Optional[str] = None, hide=()) -> list:
    """Latest checkpoint of every (dev, task) pair, newest first."""
    rows = store.con.execute(
        "SELECT json_extract_string(body, '$.dev') AS dev, json_extract_string(body, '$.task') AS task, "
        "MAX(created_at) AS last FROM nodes WHERE type = 'Checkpoint' GROUP BY dev, task ORDER BY last DESC"
    ).fetchall()
    out = []
    for dev, task, _ in rows:
        if exclude_dev and dev == exclude_dev:
            continue
        cp = latest_checkpoint(store, dev=dev, task=task, hide=hide)
        if cp:
            out.append(cp)
    return out


def write_session_path(store, session_id: str, dev: str, task: Optional[str], changes: list,
                       resolved: Optional[bool] = None, tokens: Optional[int] = None,
                       transcript_path: Optional[str] = None) -> str:
    """One Path node per session (M1: "an ordered reasoning path... outcome") - the company's own
    native path, distinct from an imported public one (zenos.share.pull never touches it).

    transcript_path, if given, adds step_types (Mo, 2026-12-08): search/read/edit/run_tests/fix,
    in order, from this session's own transcript - no model call, mechanical only, same shape as
    the public graph's own imported example paths (body.events) zenos.public.pattern.
    generate_pattern already knows how to read. Without it (no transcript, or step extraction
    found nothing), generate_pattern still falls back to this body's own files/tests_touched
    counts - the gap this closes is that that fallback carries no order and nothing between
    "touched" and "tested"."""
    node_id = f"path:{session_id}"
    files = sorted({c["repo"] + "/" + c["path"] for c in changes})
    symbols = sorted({c["symbol"] for c in changes if c.get("symbol")})
    tests = sorted({c["repo"] + "/" + c["path"] for c in changes if c.get("is_test")})
    existing = store.get_node(node_id)
    if existing:
        # Filled from the trail at the checkpoints already (fill_session_path): add, never undo.
        body = json.loads(existing["body"] or "{}")
        body.update(dev=body.get("dev") or dev, task=body.get("task") or task,
                    files=sorted(set(body.get("files") or []) | set(files)), symbols=symbols,
                    tests_touched=tests, resolved=body.get("resolved") if resolved is None else resolved,
                    tokens=tokens if tokens is not None else body.get("tokens"))
    else:
        body = {"session_id": session_id, "dev": dev, "task": task, "files": files, "symbols": symbols,
                "tests_touched": tests, "resolved": resolved, "tokens": tokens}
    if transcript_path and not body.get("step_types"):
        step_types = _session_step_types(_load_transcript(transcript_path))
        if step_types:
            body["step_types"] = step_types
    if existing:
        store.update_body([(node_id, json.dumps(body))])
    else:
        store.insert_nodes([{
            "id": node_id, "part": "private", "type": "Path", "title": f"session {session_id}",
            "body": json.dumps(body), "source": f"work:session:{session_id}", "created_at": now(),
            "visibility": "normal",
        }])
    _link_task_run(store, task, node_id)
    return node_id


def _load_transcript(path) -> list:
    try:
        with open(path, errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


_SEARCH_TOOLS = {"Grep", "Glob", "WebSearch"}
_EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
_TEST_RUN_MARKERS = ("pytest", "npm test", "npm run test", "yarn test", "pnpm test", "jest", "vitest")


def _session_step_types(messages: list) -> list:
    """search/read/edit/run_tests/fix, in order, mechanical only - no model call (Mo,
    2026-12-08). An edit before this session's own first test run is "edit" (building); an edit
    after it is "fix" (something the test run found) - the same real distinction the public
    graph's own imported example paths draw between a first pass and an edit_failed/edit retry,
    without needing to parse pass/fail out of arbitrary test output to draw it."""
    steps = []
    seen_test_run = False
    for m in messages:
        if m.get("type") != "assistant":
            continue
        for c in m.get("message", {}).get("content") or []:
            if not isinstance(c, dict) or c.get("type") != "tool_use":
                continue
            name, inp = c.get("name"), c.get("input") or {}
            if name in _SEARCH_TOOLS:
                steps.append("search")
            elif name == "Read":
                steps.append("read")
            elif name == "Bash":
                if any(marker in (inp.get("command") or "").lower() for marker in _TEST_RUN_MARKERS):
                    steps.append("run_tests")
                    seen_test_run = True
            elif name in _EDIT_TOOLS:
                steps.append("fix" if seen_test_run else "edit")
    return steps


def _files_touched_with_findings(messages: list) -> list:
    """[{"file", "finding"}, ...] most-recently-touched first, deduped by file - every file this
    session's own Read/Edit/Write/Grep/Bash calls actually looked at (not just changed), each
    with a short one-line note pulled mechanically from this session's own prose: the first
    sentence anywhere in its own assistant text that names the file. Never invented, never a
    model call - (Mo, 2026-12-05) the same "found by text overlap" shape zenos.manage.rd_patterns'
    own _reason() already uses for a different kind of finding."""
    texts, order = [], []
    for m in messages:
        if m.get("type") != "assistant":
            continue
        for c in m.get("message", {}).get("content") or []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text":
                texts.append(c.get("text") or "")
                continue
            if c.get("type") != "tool_use":
                continue
            name, inp = c.get("name"), c.get("input") or {}
            found = set()
            if name in ("Read", "Edit", "Write", "MultiEdit"):
                fp = inp.get("file_path")
                if fp:
                    found.add(os.path.basename(fp))
            elif name == "Grep":
                path = inp.get("path")
                if path and "." in os.path.basename(path):
                    found.add(os.path.basename(path))
            elif name == "Bash":
                for mobj in _READ_FILE_RE.finditer(inp.get("command") or ""):
                    found.add(os.path.basename(mobj.group(1)))
            for f in found:
                if f in order:
                    order.remove(f)
                order.append(f)  # re-touching a file moves it to the most-recent end
    full_text = " ".join(texts)
    sentences = re.split(r'(?<=[.!?])\s+|\n+', full_text)
    out = []
    for f in reversed(order):
        finding = next((s.strip()[:100] for s in sentences if f in s), None)
        out.append({"file": f, "finding": finding or "(read; no summary found in this session's own notes)"})
    return out


def _last_assistant_text(messages: list) -> str:
    """The most recent assistant text block - for a mid-call split this transcript ends right
    after the tool call that triggered it, so this is naturally "the last assistant text before
    the cut"; for an end-of-call split it is simply the session's own final summary. Same
    function, same meaning, in both cases (Mo, 2026-12-05)."""
    last = ""
    for m in messages:
        if m.get("type") != "assistant":
            continue
        for c in m.get("message", {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
                last = c["text"]
    return last


def _last_test_command_and_result(messages: list) -> tuple:
    last_cmd, last_result, pending_id = None, None, None
    for m in messages:
        if m.get("type") == "assistant":
            for c in m.get("message", {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Bash":
                    cmd = (c.get("input") or {}).get("command") or ""
                    if "pytest" in cmd:
                        last_cmd, pending_id = cmd, c.get("id")
        elif m.get("type") == "user" and pending_id:
            for c in m.get("message", {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") == pending_id:
                    content = c.get("content")
                    text = ("".join(x.get("text", "") for x in content if isinstance(x, dict))
                           if isinstance(content, list) else str(content or ""))
                    last_result, pending_id = text, None
    return last_cmd, last_result


BUILTIN_RULES = [
    "Keep existing tests as-is: add new tests next to them, never rename, replace, or rewrite "
    "one, even if it looks weak or outdated.",
]


def _task_prompts(messages: list) -> list:
    """Every real user-authored prompt in this session's own transcript, verbatim, in order -
    never a tool_result (also logged as a "user" message) and never empty. Works the same
    whether the prompt came from a scripted benchmark or a real developer typing into Claude
    Code, since both are just ordinary user turns in the transcript (Mo, 2026-12-05) - carried
    first and never trimmed away, since it is the one thing in the checkpoint that is actually
    the task, not a guess at it."""
    prompts = []
    for m in messages:
        if m.get("type") != "user":
            continue
        content = m.get("message", {}).get("content")
        if isinstance(content, str):
            if content.strip():
                prompts.append(content.strip())
        elif isinstance(content, list):
            if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
                continue
            text = " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
            if text.strip():
                prompts.append(text.strip())
    return prompts


def _guard_refusals(messages: list) -> list:
    """Every PreToolUse hook denial reason already seen in this session's own transcript (the
    test guard today, any other PreToolUse hook tomorrow - Claude Code logs every one the same
    way: "...hook error: <reason>") - so a fresh session after a split knows what was already
    tried and blocked here, not just that a rule exists in the abstract (Mo, 2026-12-05)."""
    refusals = []
    for m in messages:
        if m.get("type") != "user":
            continue
        content = m.get("message", {}).get("content")
        if not isinstance(content, list):
            continue
        for c in content:
            if not (isinstance(c, dict) and c.get("type") == "tool_result"):
                continue
            text = c.get("content")
            text = text if isinstance(text, str) else str(text or "")
            if "hook error:" in text:
                refusals.append(text.split("hook error:", 1)[1].strip())
    return refusals


def organisation_rules(store) -> list:
    """The text of every Rule that names no area, agent or node type, oldest first: these apply to
    all work, so a new session gets them up front. A narrower Rule still arrives with the files it
    covers (zenos.recommend.scope.applies_to)."""
    rows = store.con.execute(
        "SELECT body FROM nodes WHERE type = 'Rule' AND part = 'private' ORDER BY created_at, id").fetchall()
    bodies = [json.loads(b) for (b,) in rows if b]
    return [b["text"] for b in bodies
            if b.get("text") and not (b.get("areas") or b.get("agents") or b.get("node_types"))]


def _standing_rules(store) -> list:
    """Built-in rules (behavior the harness itself enforces, not company-specific) plus every
    real Rule node in the graph - carried into a split's own checkpoint so a fresh session has
    standing constraints it cannot re-derive from the code alone. Found on a real run (Mo,
    2026-12-05): a session that split mid-task re-judged an existing test as "weak" and tried to
    rewrite it - something the session that first wrote the test never did, because it still
    remembered writing it. The built-in rule is listed first; none is ever trimmed away."""
    rules = list(BUILTIN_RULES)
    rows = store.con.execute("SELECT body FROM nodes WHERE type = 'Rule'").fetchall()
    for (body_s,) in rows:
        body = json.loads(body_s) if body_s else {}
        text = body.get("text")
        if text:
            rules.append(text)
    return rules


def _richer_split_content(store, transcript_path) -> dict:
    """{"task_prompts", "rules", "guard_refusals", "files_read", "test_command", "test_result",
    "last_thought"} carried forward from the session's own transcript and the graph's own
    standing rules, trimmed to CHECKPOINT_RICH_LIMIT chars total - or empty with nothing to
    read. Priority when trimming, highest first (Mo, 2026-12-05): the task's own prompt(s) -
    what to actually do, never trimmed; standing rules - what never to do, never trimmed
    either (Mo, 2026-12-17: rules must survive a split); guard refusals already seen here; files read + the last test; the model's own last
    thought - trimmed first, and carried only as a labelled side note, never as the plan (the
    bug a real run found: a stale mid-thought about an unrelated flaky test, read as "the
    plan," nearly sent the next session down the wrong path - it still correctly re-oriented
    from the real prompt and the diff, but the thought should never have outranked those)."""
    empty = {"task_prompts": [], "rules": [], "guard_refusals": [], "files_read": [],
             "test_command": "", "test_result": "", "last_thought": ""}
    if not transcript_path:
        return empty
    messages = _load_transcript(transcript_path)
    if not messages:
        return empty

    task_prompts = _task_prompts(messages)
    if not task_prompts:
        return empty
    test_cmd, test_result = _last_test_command_and_result(messages)
    content = {
        "task_prompts": task_prompts, "rules": _standing_rules(store),
        "guard_refusals": _guard_refusals(messages), "files_read": _files_touched_with_findings(messages),
        "test_command": (test_cmd or "").strip(), "test_result": (test_result or "").strip()[-200:],
        "last_thought": _last_assistant_text(messages).strip(),
    }
    content["task_prompts"] = [redact_secrets(p) for p in content["task_prompts"]]
    for key in ("test_command", "test_result", "last_thought"):
        content[key] = redact_secrets(content[key])

    def _size():
        return len(json.dumps(content))

    while _size() > CHECKPOINT_RICH_LIMIT and len(content["last_thought"]) > 200:
        content["last_thought"] = content["last_thought"][:len(content["last_thought"]) - 200]
    if _size() > CHECKPOINT_RICH_LIMIT:
        content["last_thought"] = ""
    while _size() > CHECKPOINT_RICH_LIMIT and content["files_read"]:
        content["files_read"].pop()  # drop the least-recently-touched file first
    while _size() > CHECKPOINT_RICH_LIMIT and content["guard_refusals"]:
        content["guard_refusals"].pop()
    return content


def tier_guard_split(store, repos: dict, session_id: str, dev: str, task, transcript_path=None,
                     changes: Optional[list] = None) -> None:
    """Saves a checkpoint and ends the current session_id, so whoever drives the next call
    (zenos.demo.runner's own boundary check, or zenos.connect.server's mid-call route) starts a
    brand-new session instead of resuming - a KPI/Skill/Rule hint is one thing an agent can act
    on; this is purely a cost lever (Mo, 2026-12-03), off unless asked for, so it never changes a
    baseline comparison run that didn't ask for it.

    transcript_path (Mo, 2026-12-05): when given, the checkpoint carries forward real content
    from the session's own transcript instead of a generic placeholder - files already read (each
    with a one-line finding), the plan and exact next step (the model's own last text before the
    cut), and the last test command and result. Found on real guarded-run logs: every call that
    split had already run a test and written a substantive status right before being cut off, but
    none of it reached the next session - it had to re-derive all of it from scratch. Without a
    transcript (not given, or unreadable), falls back to today's plain footprint-only checkpoint.

    The "starts from the checkpoint + scope" part needs nothing new: zenos.connect.server's own
    /session/start already sends a brand-new session the dev's own latest_checkpoint (where the
    task stands) alongside build_scope's usual first-prompt scope - this function only has to
    make sure that checkpoint is fresh (saved right now, not whenever the next automatic one
    would have fired) before the session id it covers is dropped. Lives here, not in
    zenos.demo.runner, so zenos.connect.server (a lower layer than the demo harness) can call it
    too, for a mid-call split a PostToolUse hook triggers.

    A no-op if this exact session_id already has its own tier_guard checkpoint: a mid-call
    PostToolUse split and the runner's own end-of-call boundary check both look at the same
    "are we over the threshold" condition on the same still-elevated usage, so the boundary
    check can legitimately fire right after a mid-call split already handled it - this must not
    double-checkpoint or double-log. Checking session["ended"] instead would be wrong: a plain
    one-shot `claude -p` call fires its own SessionEnd (hence end_session) the moment the process
    exits regardless of whether anything will --resume it later (confirmed empirically - a
    session the max-turns check later --resumes successfully was already "ended" by then too),
    so by the time any caller here could check it, it is already true for an unrelated reason."""
    already = store.con.execute(
        "SELECT 1 FROM nodes WHERE type = 'Checkpoint' AND json_extract_string(body, '$.session_id') = ? "
        "AND json_extract_string(body, '$.author') = 'tier_guard' LIMIT 1", [session_id]
    ).fetchone()
    if already:
        return
    session = get_session(store, session_id) or {}
    base_commits = session.get("base_commits") or {}
    if changes is None:  # a client that did not read its own files: use this server's copy
        changes = git_changes.changes_since(repos, base_commits)
    files = sorted({c["repo"] + "/" + c["path"] for c in changes})
    symbols = [f"{c['change']} {c['symbol']}" for c in changes if c.get("symbol")]
    where = "tier guard: continuing the same task in a fresh session ({} file(s) changed)".format(len(files))
    changed_text = "; ".join(symbols[:15]) if symbols else \
        ("files: " + ", ".join(files[:8]) if files else "no code changes")
    rich = _richer_split_content(store, transcript_path)
    open_text = f"last test: {rich['test_command']} -> {rich['test_result']}" if rich["test_command"] else ""
    next_text = (f"Side note (a thought mid-session, not the plan): {rich['last_thought']}"
                if rich["last_thought"] else "continue the same task in a fresh session")
    add_checkpoint(store, dev, task, session_id, "tier_guard", where, changed_text, open_text, next_text,
                   changes, files_read=rich["files_read"], task_prompts=rich["task_prompts"],
                   rules=rich["rules"], guard_refusals=rich["guard_refusals"])
    store.log_audit(dev, "tier_guard_split", target="session:" + session_id, details=where)
    end_session(store, session_id)
