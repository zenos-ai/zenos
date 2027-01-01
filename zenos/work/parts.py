"""zenos.work.parts - a team run's tasks as parts linked through the graph, and each part's
starting context (PLAN.md section 17, steps 2 and 3).

A tasks file (JSON) lists the work:
  {"goal": "...", "tasks": [{"id": "t1", "text": "...", "depends_on": ["t0"], "files": ["repo/path"]}]}
Each task becomes a PART on the board. Its files are the ones the tasks file names, else the ones
the project's own graph finds for its text (the same search the agents' prompts get) - never
hidden tests or reference solutions, which are not in the graph an agent's project builds.

When an agent claims a part it gets a brief: the part's files and functions, the code linked to
them (callers and callees, also in other repos), the tests that cover them and the command that
ran them, the KPIs and rules that apply, earlier work on those files (never another team run's),
and matching public patterns marked "to review". Budgeted; no model call anywhere.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

BRIEF_CHARS = 3500
# file names that say nothing about what a file holds, in any language
GENERIC_STEMS = {"__init__", "index", "main", "mod", "lib", "utils", "util", "helpers", "helper", "common",
                 "base", "conftest", "setup", "types", "test", "tests", "spec"}
LINK_FILES = 6


class TasksError(ValueError):
    pass


def load_tasks(path) -> dict:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise TasksError(f"cannot read the tasks file {path}: {exc}") from exc
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list) or not tasks:
        raise TasksError('the tasks file needs {"tasks": [{"id": ..., "text": ...}, ...]}')
    ids = set()
    out = []
    for t in tasks:
        if not isinstance(t, dict) or not str(t.get("id") or "").strip() or not str(t.get("text") or "").strip():
            raise TasksError("every task needs an id and a text")
        tid = str(t["id"]).strip()
        if tid in ids:
            raise TasksError(f"task id {tid} is used twice")
        ids.add(tid)
        out.append({"id": tid, "text": " ".join(str(t["text"]).split()),
                    "depends_on": [str(d) for d in t.get("depends_on") or []],
                    "files": [str(f) for f in t.get("files") or []]})
    for t in out:
        missing = [d for d in t["depends_on"] if d not in ids]
        if missing:
            raise TasksError(f"task {t['id']} depends on unknown task(s) {', '.join(missing)}")
    _no_cycle(out)
    return {"goal": " ".join(str(data.get("goal") or "").split()), "tasks": out}


def _no_cycle(tasks: list) -> None:
    deps = {t["id"]: t["depends_on"] for t in tasks}
    state = {}

    def visit(tid, chain):
        if state.get(tid) == "done":
            return
        if state.get(tid) == "open":
            raise TasksError("tasks depend on each other in a circle: " + " -> ".join(chain + [tid]))
        state[tid] = "open"
        for d in deps[tid]:
            visit(d, chain + [tid])
        state[tid] = "done"

    for tid in deps:
        visit(tid, [])


def _node(store, node_id: str) -> Optional[dict]:
    row = store.get_node(node_id)
    if not row:
        return None
    try:
        body = json.loads(row.get("body") or "{}")
    except ValueError:
        body = {}
    return {**row, "body_json": body}


def _file_of(node_id: str) -> str:
    """"repo:path::Class.f" -> "repo:path"."""
    return node_id.split("::", 1)[0]


def link(store, text: str, max_files: int = LINK_FILES) -> dict:
    """The files and functions the graph finds for a task's text: {"files": ["repo/path"] (code,
    best first), "tests": ["repo/path"], "symbols": ["repo:path::name"]}. Test files are kept
    apart: they would otherwise take the places of the code the task changes."""
    from zenos.recommend.scope import build_scope
    result = build_scope(store, text, session_state={}, budget_chars=40000, max_files=max_files * 4)
    files, tests, symbols = [], [], []
    for item in result["items"]:
        node = _node(store, item)
        if not node or node.get("type") != "CodeEntity" or node.get("part") != "private" or ":" not in item:
            continue
        fid = _file_of(item)
        if not _node(store, fid):
            continue
        path = fid.replace(":", "/", 1)
        if _is_test(path):
            if path not in tests:
                tests.append(path)
            continue
        if "::" in item:
            symbols.append(item)
        if path not in files:
            files.append(path)
    return {"files": files[:max_files], "tests": tests[:max_files], "symbols": symbols[:12]}


def _is_test(path: str) -> bool:
    from zenos.work.git_changes import is_test_path

    return is_test_path(path)


def _stem(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name.split(".", 1)[0].lower()


def brief(store, part: dict, session_id: Optional[str] = None, hide=(), test_commands: Optional[dict] = None,
          budget: int = BRIEF_CHARS) -> str:
    """The part's starting context. part: a PART note (files "repo/path", optional symbols)."""
    from zenos.recommend.scope import applies_to
    from zenos.work import board, layer
    files = [board.norm_file(f) for f in part.get("files") or []]
    file_ids = [f.replace("/", ":", 1) for f in files]
    present = set(store.node_ids_present(file_ids)) if file_ids else set()
    matched = list(part.get("symbols") or [])  # what the graph matched to the task: shown first
    symbols = list(matched)
    for fid in file_ids:  # the files' own functions, for links and tests
        if fid in present:
            symbols += [r[0] for r in store.con.execute(
                "SELECT dst FROM edges WHERE src = ? AND type = 'contains' LIMIT 30", [fid]).fetchall()]
    symbols = list(dict.fromkeys(symbols))[:60]

    lines = [f"Starting context for your part from the zenos graph: \"{part.get('text', '')}\". "
             "Start from this; read other files only when it is not enough."]
    if part.get("unconfirmed"):
        lines.append(f"This part was {part['unconfirmed']}: its work may be in the repos already (git log). "
                     "Check it, finish what is missing and run the tests.")

    def add(title, rows):
        rows = [r for r in rows if r]
        if rows:
            lines.append(title + "\n" + "\n".join(f"- {r}" for r in rows))

    # the files and their functions
    by_file = {}
    for sid in matched + [x for x in symbols if x not in matched]:
        names = by_file.setdefault(_file_of(sid).replace(":", "/", 1), [])
        name = sid.split("::")[-1]
        if name not in names:
            names.append(name)
    add("Files the graph links to this part (best first; likely, not certain):",
        [f + (f" - {', '.join(by_file[f][:5])}" + (" …" if len(by_file[f]) > 5 else "") if by_file.get(f) else "")
         + ("" if f.replace("/", ":", 1) in present else " (new file)") for f in files])

    # code linked to it: callers and callees in other files (other repos too)
    mine = set(file_ids)
    linked = {}
    if symbols:
        marks = ",".join("?" * len(symbols))
        for src, dst in store.con.execute(
                f"SELECT src, dst FROM edges WHERE type = 'calls' AND (src IN ({marks}) OR dst IN ({marks}))",
                symbols + symbols).fetchall():
            for a, b, how in ((src, dst, "calls"), (dst, src, "is called by")):
                if a in symbols and ":" in b and _file_of(b) not in mine:
                    linked.setdefault(_file_of(b).replace(":", "/", 1), set()).add(
                        f"{a.split('::')[-1]} {how} {b.split('::')[-1]}")
    tests = list(part.get("tests") or []) + sorted(f for f in linked if _is_test(f))
    add("Linked code (calls across files and repos):",
        [f"{f}: {', '.join(sorted(linked[f])[:3])}" for f in sorted(linked) if not _is_test(f)][:8])

    # tests that cover it: test files calling its functions, or named after its files
    repos = {f.split("/", 1)[0] for f in files if "/" in f}
    stems = {_stem(f) for f in files if not _is_test(f)} - GENERIC_STEMS
    if repos and stems:
        for (fid,) in store.con.execute(
                "SELECT id FROM nodes WHERE type = 'CodeEntity' AND part = 'private' AND id NOT LIKE '%::%' "
                "AND json_extract_string(body, '$.kind') = 'module'").fetchall():
            path = fid.replace(":", "/", 1)
            if path.split("/", 1)[0] in repos and _is_test(path) and _stem(path) not in GENERIC_STEMS \
                    and any(len(s) > 3 and s in _stem(path) for s in stems):
                tests.append(path)
    tests += [f for f in files if _is_test(f)]
    tests = [t for t in tests if _stem(t) not in GENERIC_STEMS]
    commands = test_commands or {}
    run = [f"{r}: {commands[r]}" for r in sorted(repos) if commands.get(r)]
    add("Tests that cover it:", list(dict.fromkeys(tests))[:8] + [f"run with {c}" for c in run])

    # KPIs and rules that apply
    reach = applies_to(store, file_ids + symbols) if file_ids else []
    goals = []
    for gid in reach:
        node = _node(store, gid)
        if node and node.get("type") in ("KPI", "Objective", "Rule", "Skill"):
            goals.append(f"{node['type']} {gid}: {(node['body_json'].get('text') or node.get('title') or '')[:160]}")
    add(("KPIs, objectives" if any(g.startswith("KPI ") for g in goals) else "Objectives") + ", rules and skills that apply:",
        goals[:6])

    # earlier work on these files, never another team run's
    earlier = []
    for f in files[:6]:
        work = layer.earlier_work(store, f, session_id or "", hide=hide)
        if work and work.get("outcome"):
            test = f"; tests: {work['test_command']} {'passed' if work.get('resolved') else 'did not pass'}" \
                if work.get("test_command") else ""
            earlier.append(f"{f}: {work['tool']} {'changed' if work['changed'] else 'read'} it - "
                           f"{' '.join(work['outcome'].split())[:160]}{test}")
    notes = board.relevant(store, session_id, files, None, limit=6, wide=False, hide_sessions=hide)
    earlier += [f"[{n['kind']}] {n['text']}" for n in notes if n["kind"] in ("FAIL", "FACT", "OBSERVED")]
    add("Earlier work on these files:", earlier[:8])

    # public patterns the graph links to the part, to review
    patterns = []
    if symbols or file_ids:
        ids = file_ids + symbols
        marks = ",".join("?" * len(ids))
        for (pid,) in store.con.execute(
                f"SELECT DISTINCT dst FROM edges WHERE src IN ({marks}) AND type IN ('similar', 'test_pattern')", ids).fetchall():
            node = _node(store, pid)
            if node and node.get("part") == "public":
                patterns.append(f"{pid}: {(node.get('title') or '')[:120]} (public pattern - to review)")
    add("Public patterns (to review):", patterns[:3])

    text = "\n\n".join(lines)
    return text if len(text) <= budget else text[:budget - 1] + "…"
