"""zenos.connect.server - M7: the one process that opens the company's private DuckDB store for
writing. Hooks and MCP tools (zenos.connect.hooks/mcp) are thin HTTP clients, never opening the
store themselves - DuckDB allows one writer process, and agents run in parallel in the demo, so
nothing else may open it directly. These same endpoints are "the same API over HTTP" PLAN.md
promises other models (no Claude-Code-specific shape); S5's dashboard reads this same server.

    python -m zenos.connect.server --config company_server.json [--port 8787]

company_server.json: {"org": ..., "private": "var/x.duckdb", "public": "var/public.duckdb",
"repos": {name: path}, "test_commands": {name: {"cmd": "...", "verified": true}},
"claude_home": "optional, defaults to the real ~/.claude - where M9's meter reads this company's
own session transcripts for the dashboard's savings panel", "savings_baseline_usd": "optional,
company data - the same task's own cost without zenos (M9's 'before'); omitted means the savings
panel shows the 'after' cost only, no comparison", "savings_baseline_range_usd": "optional, [low,
high] - the full spread savings_baseline_usd was picked from, shown alongside it so one picked
run is never presented as the whole story"} - the server's own config, separate from the
lightweight per-workspace .zenos.json zenos.connect.config reads (that one only needs this
server's URL, never a store path).
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

from flask import Flask, jsonify, request, send_from_directory

from zenos.connect.context_profile import get_context_policy
from zenos.connect.sketchpads import install_routes as install_sketchpad_routes
from zenos.build.any_code import import_code
from zenos.connect import config as config_mod
from zenos.connect import members, person
from zenos.build.docs import document_text, import_doc_text, import_docs
from zenos.build.graph_import import _delete_earlier_import, estimate_import, estimate_text, generate_graph, \
    store_graph, validate_import_graph
from zenos.store.zns import export_zns
from zenos.dashboard import data as dashboard_data
from zenos.dashboard import runs
from zenos.manage import attach, chat, goals, learn, status
from zenos.manage import rd_explain, rd_patterns
from zenos.manage.kpi import add_kpi, add_objective, add_rule, add_skill, draft_kpi_from_text, link_applies_to
from zenos.recommend.scope import applies_to, build_scope, embed_model_ready, exact_locations, \
    filter_patterns_by_facet, invalidate_pattern_embedding_cache, rank_patterns_by_mechanism, warm_embed_model
from zenos.recommend.search import build_index, search
from zenos.share.own_repos import remote_repo_keys
from zenos.share.pull import pull_slice
from zenos.public.privacy import redact_secrets
from zenos.store.schema import Store
from zenos.work import git_changes, layer
from zenos.work import board
from zenos.work import parts as parts_mod
from zenos.work import team as team_mod
from zenos.work import hints as hints_mod
from zenos.work import told

_AREA_MATCHED_ADD_BY_KIND = {"Skill": add_skill, "Rule": add_rule}
EDIT_TOOL_NAMES = {"Write", "Edit", "MultiEdit"}
_STATIC_DIR = Path(__file__).resolve().parent.parent / "dashboard" / "static"


def load_server_config(path) -> dict:
    path = Path(path)
    config = json.loads(path.read_text())
    base = path.parent.resolve()
    config["repos"] = {name: str((base / folder).resolve()) for name, folder in config.get("repos", {}).items()}
    for key in ("private", "public", "claude_home"):
        if config.get(key):
            config[key] = str((base / config[key]).resolve())
    config = runs.resolve_dashboard_runs(config, base)
    return config


def _checkpoint_text(cp: dict, title: str, policy: Optional[dict] = None) -> str:
    policy = policy or get_context_policy(None)
    author_text = "written by the agent" if cp.get("author") == "agent" else "recorded automatically from the code changes"
    lines = [f"{title} ({author_text}" + (f", task {cp['task']}" if cp.get("task") else "") + "):"]
    # Priority order (Mo, 2026-12-05): the task's own prompt(s) first - what to actually do -
    # then standing rules - what never to do - then any guard refusal already seen, before the
    # existing where/changed/open/next/files fields.
    task_prompts = cp.get("task_prompts") or []
    prompt_limit = policy.get("checkpoint_task_prompts_limit")
    if prompt_limit and len(task_prompts) > prompt_limit:
        task_prompts = [task_prompts[0], task_prompts[-1]]
    if task_prompts:
        lines.append("- Task: " + " / ".join(task_prompts))
    # The agent's own reasoning and result (zenos.work.trail): what it concluded, what it found on
    # the way, and whether the tests passed - so the next session need not work it out again.
    if cp.get("outcome"):
        lines.append("- Result: " + cp["outcome"])
    notes = [s["t"] for s in cp.get("trail") or [] if s.get("k") == "note"][-3:]
    if notes:
        lines.append("- Reasoning on the way: " + " | ".join(n[:240] for n in notes))
    tests = cp.get("tests") or []
    if tests:
        last = tests[-1]
        state = "passed" if last.get("ok") else "failed" if last.get("ok") is False else "result unknown"
        lines.append(f"- Last test run: {last.get('command')} ({state})")
    rules = cp.get("rules") or []
    if rules:
        lines.append("- Rules: " + "; ".join(rules))
    guard_refusals = cp.get("guard_refusals") or []
    if guard_refusals:
        lines.append("- Already refused here: " + "; ".join(guard_refusals))
    status_fields = (("Where", "where_text"), ("Changed", "changed"),
                     ("Open", "open_text"), ("Next", "next_text"))
    if not policy.get("checkpoint_include_last_thought", True):
        # Keep test evidence ahead of descriptive detail that can be recovered from the diff.
        status_fields = (("Open", "open_text"), ("Where", "where_text"),
                         ("Changed", "changed"), ("Next", "next_text"))
    for label, field in status_fields:
        if (field == "next_text" and not policy.get("checkpoint_include_last_thought", True)
                and str(cp.get(field) or "").startswith("Side note (a thought mid-session, not the plan):")):
            continue
        if cp.get(field):
            lines.append(f"- {label}: {cp[field]}")
    files = cp.get("files") or []
    if files:
        lines.append("- Files: " + ", ".join(files[:12]))
    files_read = cp.get("files_read") or []
    read_limit = policy.get("checkpoint_files_read_limit")
    if read_limit:
        files_read = files_read[:read_limit]
    if files_read:
        lines.append("- Already read: " + "; ".join(f"{f['file']} ({f['finding']})" if f.get("finding") else f["file"]
                                                    for f in files_read[:12]))
    text = "\n".join(lines)
    checkpoint_limit = policy.get("checkpoint_rich_limit")
    if checkpoint_limit and len(text) > checkpoint_limit:
        text = text[:checkpoint_limit]
    return text


def _client_changes(data: dict) -> Optional[list]:
    """The changes a hook read beside the real files; None when it sent none, so the caller
    falls back to this server's own copy of the repos."""
    changes = data.get("changes")
    if not isinstance(changes, list):
        return None
    return [{"repo": str(c["repo"]), "path": str(c["path"]), "symbol": c.get("symbol"),
             "line": c.get("line"), "change": str(c.get("change") or "modified"),
             "is_test": bool(c.get("is_test"))}
            for c in changes if isinstance(c, dict) and c.get("repo") and c.get("path")]


def _team_line(cp: dict, dev: str) -> str:
    who = cp["dev"] + (" (you)" if cp["dev"] == dev else "")
    tool_suffix = f" [{cp['tool']}]" if cp.get("tool") and cp["tool"] != "Claude Code" else ""
    text = f"{who}{tool_suffix} ({cp.get('task') or 'no task'}): {cp.get('where_text') or ''}"
    symbols = cp.get("symbols") or []
    if symbols:
        text += "; changed " + ", ".join(symbols[:5])
    return "- " + text[:300]


def _public_search_loop(private_store, lock, config: dict, interval_seconds: int, app):
    """In automatic mode, searches the public graph for each new prompt and task of this graph and
    keeps only what it finds (zenos.share.public_search, Mo, 2027-01-01) - it replaced copying
    every public pattern. Prompts are queued by /prompt and wake this loop; it never runs on a
    prompt's own request, so a prompt never waits on the public graph."""
    from zenos.manage.rd_patterns import _company_work_texts
    from zenos.share import area_list, public_search

    queue, wake = app.extensions["zenos_public_search_queue"], app.extensions["zenos_public_search_wake"]
    public_url = config_mod.public_url(config)
    while True:
        wake.wait(interval_seconds)
        wake.clear()
        with lock:
            mode = public_search.get_setting(private_store)["mode"]
        if mode != "auto":
            queue.clear()
            continue
        texts = []
        while queue:
            texts.append(queue.popleft())
        with lock:
            texts += [t["text"] for t in _company_work_texts(private_store)]
        result = public_search.search_new(private_store, public_url, texts, lock=lock)
        if "error" in result:
            app.logger.warning("public graph search failed: %s", result["error"])
        elif result["searched"]:
            app.logger.info("searched the public graph %s time(s), %s match(es) kept",
                            result["searched"], result["found"])
        with lock:
            areas = area_list.sync(private_store, public_url)
        if "error" in areas:
            app.logger.warning("area list sync failed: %s", areas["error"])


def create_app(config: dict, private_store: Store, public_store: Optional[Store] = None) -> Flask:
    app = Flask(__name__, static_folder=str(_STATIC_DIR), static_url_path="/static")
    context_policy = get_context_policy(config.get("context_profile"), config.get("settings"))
    session_context_policies: dict = {}
    lock = threading.Lock()
    app.extensions["zenos_store_lock"] = lock
    members.install(app, private_store, lock, config)  # a company server: every request needs a member key

    def add_tested_skills() -> None:
        """Caller holds the lock. With the company's auto setting, notes confirmed by tests become
        skills now (zenos.manage.learn.add_tested); a failure here never breaks an agent's call."""
        try:
            added = learn.add_tested(private_store)
            if added:
                app.logger.info("added %d skill(s) confirmed by tests", len(added))
        except Exception as exc:  # noqa: BLE001
            app.logger.warning("adding tested skills failed: %s", exc)

    def _person_meta_key() -> str:
        """One person key per member on a company server; one for the server otherwise."""
        member = members.current()
        return f"{person.META_KEY}:{member}" if member else person.META_KEY

    def _person_sha() -> Optional[str]:
        row = private_store.con.execute("SELECT value FROM store_meta WHERE key = ?", [_person_meta_key()]).fetchone()
        return row[0] if row else None

    @app.before_request
    def only_a_person():
        """A person's actions need the person's key once one is registered (zenos.connect.person)."""
        if request.method != "POST" or not person.ROUTES.match(request.path):
            return None
        with lock:
            expected = _person_sha()
        given = request.headers.get(person.HEADER) or ""
        if expected and not (given and person.digest(given) == expected):
            return jsonify({"error": "Only the user does this, from their own zenos command or the dashboard "
                                     "opened with `zenos dashboard`."}), 403
        return None

    @app.post("/api/person/register")
    def person_register_route():
        """Registers the person's key (its hash): once, or again with the current key to change it."""
        given = request.headers.get(person.HEADER) or ""
        new = str((request.get_json(force=True) or {}).get("sha256") or "")
        if len(new) != 64:
            return jsonify({"error": "sha256 of the new key is required"}), 400
        with lock:
            current = _person_sha()
            if current and person.digest(given) != current:
                return jsonify({"error": "a key is already registered; send it to change it"}), 403
            private_store.con.execute("DELETE FROM store_meta WHERE key = ?", [_person_meta_key()])
            private_store.con.execute("INSERT INTO store_meta VALUES (?, ?)", [_person_meta_key(), new])
            private_store.log_audit(members.current() or "person", "person_key_registered")
        return jsonify({"ok": True})

    @app.after_request
    def disable_dashboard_api_cache(response):
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    install_sketchpad_routes(app, private_store, lock, config, public_store)
    from zenos.research.connect import install as install_research
    install_research(app, private_store, lock, json.loads(os.environ.get("ZENOS_RD_SESSIONS") or "{}"), _person_sha)
    session_states: dict = {}
    test_commands = dict(config.get("test_commands") or {})
    private_store.own_repo_names = remote_repo_keys(config.get("repos") or {})
    run_registry = runs.RunRegistry(config, default_store=private_store)
    app.extensions["zenos_run_registry"] = run_registry
    # /checkpoint/auto's own session-end background threads (Mo, 2026-12-14) - a real caller
    # never needs these (they're daemon threads, fire-and-forget by design), but a test that
    # wants to assert on their own result needs a handle to join before checking the store -
    # kept here rather than a bare module global so each create_app() call gets its own list.
    app.extensions["zenos_session_end_threads"] = []

    def _run_claude_home(run: dict) -> Optional[str]:
        if run.get("claude_home"):
            return run["claude_home"]
        if run["id"] == "current" and not config.get("dashboard_runs"):
            return config.get("claude_home") or str(Path.home())
        return None

    # What each session did last, for the dashboard's "Live now" (Mo, 2026-12-23): every tool
    # call, prompt and checkpoint already reaches this server; the latest few per session are
    # kept in memory only (nothing extra in the graph; gone after a restart).
    live_events: dict = {}
    app.extensions["zenos_live_events"] = live_events
    tool_words = {"Bash": "Ran a command", "exec": "Ran a command", "exec_command": "Ran a command",
                  "shell": "Ran a command", "Grep": "Searched the code", "Glob": "Searched the code",
                  "WebFetch": "Looked something up online", "WebSearch": "Looked something up online",
                  "Task": "Started a helper agent", "Agent": "Started a helper agent",
                  "mcp__zenos__graph_lookup": "Asked the graph", "ToolSearch": "Loaded a tool"}

    def note_live(session_id: str, kind: str, text: str, files=None, helper: bool = False) -> None:
        events = live_events.setdefault(session_id, [])
        events.append({"at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(),
                       "kind": kind, "text": (text + (" (helper agent)" if helper else ""))[:160],
                       "files": [f.replace(":", "/", 1) for f in files or []][:6]})
        del events[:-20]

    def tool_text(tool_name: str, files: list, edited: bool) -> str:
        if files:
            names = ", ".join(f.split(":", 1)[-1].rsplit("/", 1)[-1] for f in files[:3])
            return ("Changed " if edited or tool_name in EDIT_TOOL_NAMES else "Read ") + names
        return tool_words.get(tool_name) or (f"Used {tool_name}" if tool_name else "Worked")

    def by_the_way(session_id: str, files: list, state: dict, where: str = "prompt",
                   read_now: tuple = ()) -> tuple:
        """(text, ids): once per file per session, what the graph knows about earlier work on it
        (PLAN.md section 14, part 3; Mo, 2026-12-28): first the team's handoff - what worked and
        the test that proved it, what was tried, what failed, facts - then the latest other
        session's steps there. files: "repo/path". At most earlier_work_per_prompt files at a
        time; kinds agents measurably ignore are held back (zenos.work.told). Under the lock."""
        sent, works, handoffs, ids, hints = state["sent"], [], [], [], []
        hide = layer.hidden_sessions(private_store, session_id)
        held = None
        for file in dict.fromkeys(files):
            key = f"btw:{file}"
            if key in sent or len(ids) >= context_policy["earlier_work_per_prompt"]:
                continue
            held = told.held_back(private_store) if held is None else held
            told_notes = {k[5:] for k in sent if k.startswith("note:")}
            known = layer.handoff(private_store, file, session_id, hide=hide, skip=told_notes, held=held, sent=sent)
            work = layer.earlier_work(private_store, file, session_id, hide=hide)
            if work and not told.allow(told.EARLIER_WORK, held, sent):
                work = None
            if not (known or work):
                continue
            sent.add(key)
            ids.append(key)
            if known:
                handoffs.append(known)
                for group in ("worked", "tried", "failed", "facts"):
                    for e in known[group]:
                        note_key = f"note:{e['note']['id']}"
                        if note_key not in sent:
                            sent.add(note_key)
                            ids.append(note_key)
                            hints.append(hints_mod.new_hint([file], {"session_id": e["note"].get("session_id"),
                                                                     "test_command": e["test"]},
                                                            where, read_now, kind=e["kind"], item=e["note"]["id"]))
            if work:
                works.append(work)
        text = "\n".join(t for t in (layer.handoff_text(handoffs) if handoffs else None,
                                     layer.by_the_way_text(works) if works else None) if t) or None
        if ids:
            layer.record_injection(private_store, session_id, ids, len(text) // 4,
                                   detail={i: {"why": "earlier work on this file", "score": None} for i in ids})
            # each one watched over the next tool calls: was it used? (part 4)
            blocks = {}
            for w in works:  # one hint per block: one earlier session and its files, as the text says
                blocks.setdefault(w["session_id"], []).append(w)
            hints += [hints_mod.new_hint([w["file"] for w in group], group[0], where, read_now, kind=told.EARLIER_WORK,
                                         item=f"path:{group[0]['session_id']}") for group in blocks.values()]
            layer.add_hints(private_store, session_id, hints)
            state["watching_hints"] = True
        return text, ids

    # ---- the team's shared board (PLAN.md section 16, parts 1-3) ----------------------------
    def _note_files(state: dict, files) -> list:
        """The files this session works on: what its requests pointed to and its tool calls touched."""
        mine = state.setdefault("files", [])
        for f in files or []:
            f = board.norm_file(f)
            if f and f not in mine:
                mine.append(f)
        del mine[:-40]
        return mine

    def team_notes(session_id: str, state: dict, files, limit: int, heading: str, wide: bool = True):
        """Peers' notes this session has not seen, best first (called under the lock)."""
        task = (layer.get_session(private_store, session_id) or {}).get("task")
        sent = state["sent"]
        notes = board.relevant(private_store, session_id, files, task, limit=limit, wide=wide,
                               skip={k[5:] for k in sent if k.startswith("note:")},
                               hide_sessions=layer.hidden_sessions(private_store, session_id))
        if notes:  # a kind agents measurably ignore is held back (zenos.work.told)
            held = told.held_back(private_store)
            notes = [n for n in notes if told.allow(told.note_kind(n), held, sent)]
        if not notes:
            return None
        ids = [f"note:{n['id']}" for n in notes]
        sent.update(ids)
        text = board.text(notes, heading, for_session=session_id)
        layer.record_injection(private_store, session_id, ids, len(text) // 4,
                               detail={i: {"why": "team note", "score": None} for i in ids})
        watched = [hints_mod.new_hint(list(n.get("files") or []), {"session_id": n.get("session_id")}, "note", (),
                                      kind=told.note_kind(n), item=n["id"])
                   for n in notes if told.note_kind(n) and n.get("files")]
        if watched:
            layer.add_hints(private_store, session_id, watched)
            state["watching_hints"] = True
        return text

    def tell(session_id: str, text: str) -> None:
        """A notice for another session, delivered at its next tool call or prompt."""
        _session_state(session_id).setdefault("notices", []).append(text)

    def take_notices(state: dict):
        notices = state.pop("notices", [])
        return "\n".join(notices) if notices else None

    def _who(session_id: str) -> str:
        s = layer.get_session(private_store, session_id) or {}
        if s.get("agent_name"):
            return f"{s['agent_name']} ({s.get('tool') or 'an agent'})"
        return f"{s.get('tool') or 'an agent'}" + (f', "{s.get("title")}"' if s.get("title") else "")

    def working_on(files: list, exclude: str) -> dict:
        """Other sessions that touched these files in the last 10 minutes: {session: [files]}."""
        since = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                 - dt.timedelta(seconds=dashboard_data.LIVE_SECONDS)).isoformat()
        out = {}
        for sid, events in live_events.items():
            if sid == exclude:
                continue
            hit = sorted({f for e in events if e["at"] >= since for f in e.get("files") or []
                          if any(board.overlaps(f, mine) for mine in files)})
            if hit:
                out[sid] = hit
        return out

    QUESTION_ACTIVE_SECONDS = 2 * 3600

    def open_sessions(task, exclude: str, active_seconds: int = QUESTION_ACTIVE_SECONDS) -> list:
        """Open sessions of the task active lately (started, checkpointed or seen calling a tool
        in the last two hours): a session idle for longer would only see a question if it is
        picked up again, and the board keeps it for that."""
        since = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(seconds=active_seconds)
        last = {}
        for (sid, at) in private_store.con.execute(
                "SELECT json_extract_string(body, '$.session_id'), max(created_at) FROM nodes "
                "WHERE type = 'Checkpoint' GROUP BY 1").fetchall():
            last[sid] = at
        out = []
        for node_id, body, created in private_store.con.execute(
                "SELECT id, body, created_at FROM nodes WHERE type = 'Session' ORDER BY created_at DESC LIMIT 200").fetchall():
            b = json.loads(body or "{}")
            sid = node_id.split(":", 1)[1]
            if sid == exclude or b.get("ended") or (task and b.get("task") and b.get("task") != task):
                continue
            seen = [t for t in (created, last.get(sid)) if t is not None]
            events = live_events.get(sid) or []
            if events:
                seen.append(dt.datetime.fromisoformat(events[-1]["at"]))
            if seen and max(seen) >= since:
                out.append(sid)
        return out

    def question_for(session_id: str, files: list) -> list:
        """Who a question goes to, by the graph: sessions that claimed its files, work on them
        now, or changed them and are still open; with no files or nobody there, the task's
        open sessions (called under the lock)."""
        task = (layer.get_session(private_store, session_id) or {}).get("task")
        to = []
        if files:
            to += [c["session_id"] for c in board.open_claims(private_store, exclude_session=session_id)
                   if any(board.overlaps(f, c2) for f in files for c2 in c["files"])]
            to += list(working_on(files, session_id))
            still_open = set(open_sessions(task, session_id))
            for (body,) in private_store.con.execute("SELECT body FROM nodes WHERE type = 'Path' AND part = 'private'").fetchall():
                path = json.loads(body or "{}")
                if path.get("session_id") in still_open and any(
                        board.overlaps(f, p) for f in files for p in (path.get("files") or []) + (path.get("files_read") or [])):
                    to.append(path["session_id"])
        if not to:
            to = open_sessions(task, session_id)
        return [s for s in dict.fromkeys(to) if s and s != session_id]

    def known_test_commands(session_id: Optional[str] = None) -> dict:
        """Set by hand, else learned; for a session, only those usable in its own workspace."""
        workspace = (layer.get_session(private_store, session_id) or {}).get("workspace") if session_id else None
        return {**layer.learned_test_commands(private_store, workspace), **test_commands}

    def _session_state(session_id: str) -> dict:
        state = session_states.get(session_id)
        if state is None:
            # Commands set by hand win; the others are learned from earlier sessions' passing
            # runs (PLAN.md section 14, part 2), read once when the session is first seen.
            state = session_states.setdefault(session_id, {
                "sent": set(), "test_commands": known_test_commands(session_id), "compliance_blocks": 0})
        if not state["sent"]:
            # Resume dedup across a server restart: seed "sent" from what M6 already recorded as
            # injected for this session, so a restart does not re-send everything from scratch.
            session = layer.get_session(private_store, session_id)
            if session:
                state["sent"] = set(session.get("injected", []))
        return state

    @app.post("/session/start")
    def session_start():
        data = request.get_json(force=True)
        session_id, dev, task = data["session_id"], data["dev"], data.get("task")
        try:
            policy = get_context_policy(data.get("context_profile") or config.get("context_profile"),
                                        config.get("settings"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        with lock:
            session_context_policies[session_id] = policy
            known = layer.get_session(private_store, session_id) is not None
            research = app.extensions.get("research_sessions", {}).get(session_id, {})
            if research and research["agent"] != dev:
                return jsonify(error="Wrong research session"), 403
            layer.start_session(private_store, session_id, dev, task, data.get("workspace", ""),
                                data.get("base_commits", {}), tool=research.get("client", data.get("tool", "Claude Code")),
                                model=research.get("model", data.get("model")))
            team_run_id = str(data.get("team_run") or "")[:80] or None
            if team_run_id or data.get("agent_name"):
                s = layer.get_session(private_store, session_id) or {}
                s.update(team_run=team_run_id, agent_name=str(data.get("agent_name") or "")[:40] or None)
                private_store.update_body([(f"session:{session_id}", json.dumps(s))])
            # orggraph's own finding: SessionStart fires again on a continued ("resume"/
            # "startup") call - the context is already in that conversation, so skip it; only a
            # real "compact" source needs the context resent.
            if known and data.get("source") in ("resume", "startup"):
                return jsonify({"context": None})
            project_goals = goals.deliver(private_store, session_id, resend=True)
            hide = layer.hidden_sessions(private_store, session_id)
            own = layer.latest_checkpoint(private_store, dev=dev, task=task, hide=hide)
            team = layer.team_status(private_store, exclude_dev=dev, hide=hide)[:policy["team_status_limit"]]
            rules = layer.organisation_rules(private_store)
            team_on = team_mod.get_mode(private_store)["on"]
            run_parts = board.parts(private_store, team_run_id) if team_run_id else []
            # a team-run agent gets its goal in its own prompt; the task's earlier requests are
            # other runs' prompts (PLAN.md section 17, step 2)
            requests = layer.earlier_requests(private_store, task, policy["earlier_requests_chars"],
                                              skip=(own or {}).get("task_prompts") or []) \
                if task and not team_run_id else ""
            others = layer.task_results(private_store, task, skip=(own or {}).get("session_id"),
                                        exclude=session_id, hide=hide) if task else []
            runs = known_test_commands(session_id)
            notes = team_notes(session_id, _session_state(session_id), [], policy["notes_at_start"],
                               "Team notes (shared board: claims, failures, facts and finished work by other "
                               "sessions; use them, do not redo a FAIL):")

        parts = [f"Organisation graph ({config.get('org', 'organisation')}). You are {dev}" +
                (f", working on task {task}" if task else "") + "."]
        if team_on:
            parts.append(team_mod.PROTOCOL)
        if run_parts:
            parts.append("Parts of this goal (claim an open one; a part or file someone holds is refused):\n" +
                         "\n".join(board.line(p) for p in run_parts))
        if project_goals:
            parts.append(project_goals)
        if rules:  # ahead of the checkpoint, so the length cut below can never reach them
            parts.append("Standing rules:\n" + "\n".join(f"- {r}" for r in rules))
        if requests:
            parts.append("Already asked for on this task, oldest first. Rules and decisions in it still "
                         "apply; the work itself may be done:\n" + requests)
        if own:
            own = {**own, "rules": [r for r in own.get("rules") or [] if r not in rules]}
            parts.append(_checkpoint_text(own, "Your last checkpoint", policy))
        if others:
            parts.append("Other recent results on this task (each agent's own final answer):\n" + "\n".join(
                f"- {r['tool']}, \"{r['title']}\": {r['outcome']}" for r in others))
        if runs:
            parts.append("Test commands (run from the repo's folder; no need to look for them):\n" + "\n".join(
                f"- {repo}: {cmd['cmd']}" + ("" if not cmd.get("learned") else
                                             f"  (passed in {cmd.get('sessions', 1)} earlier session(s))")
                for repo, cmd in sorted(runs.items())))
        if notes:
            parts.append(notes)
        if team:
            parts.append("Team status (latest checkpoint of each teammate):\n" +
                         "\n".join(_team_line(cp, dev) for cp in team))
        if data.get("source") == "compact":
            parts.append("The conversation was compacted: rely on the checkpoint above for where the work stands.")
        text = "\n\n".join(p for p in parts if p)
        session_budget = config.get("session_context_budget_chars", policy["session_context_budget_chars"])
        if len(text) > session_budget:
            text = text[:session_budget]
        # the project's own test commands: the hooks tell a test run from any other command by them
        commands = {repo: c.get("cmd") for repo, c in known_test_commands(session_id).items() if c.get("cmd")}
        return jsonify({"context": text, "test_commands": commands})

    @app.post("/prompt")
    def prompt_submit():
        data = request.get_json(force=True)
        session_id, prompt = data["session_id"], data.get("prompt", "")
        note_live(session_id, "prompt", "Got a request: " + " ".join(redact_secrets(prompt).split())[:120])
        state = _session_state(session_id)
        state["turn"] = {"calls": 0}
        if layer.is_zenos_command(prompt):
            # The user asking zenos itself: the status is already in the answer. Objectives and
            # KPIs are still delivered; nothing is searched, and it is not a request of the task.
            with lock:
                layer.name_session(private_store, session_id, prompt)
                new_goals = goals.deliver(private_store, session_id)
            return jsonify({"text": new_goals or None, "items": []})
        with lock:
            queue_public_search(prompt)
            policy = session_context_policies.get(session_id, context_policy)
            state["hidden_sessions"] = layer.hidden_sessions(private_store, session_id)
            result = build_scope(private_store, prompt, session_state=state,
                                 budget_chars=policy["scope_budget_chars"],
                                 max_files=policy["scope_max_files"],
                                 strict_budget=policy["strict_scope_budget"],
                                 prioritize_requirements=policy["prioritize_requirements"])
            layer.record_injection(private_store, session_id, result["items"], len(result["text"]) // 4,
                                   detail=result.get("item_info"))
            # The files this request points to: what earlier sessions did there, before the
            # agent opens them.
            pointed = [i.split("::", 1)[0] for i in result["items"] if ":" in i]
            files = [i.replace(":", "/", 1) for i in dict.fromkeys(pointed)
                     if i in private_store.node_ids_present([i])]
            earlier, _ = by_the_way(session_id, files, state)
            notes = "\n".join(t for t in (take_notices(state), team_notes(
                session_id, state, _note_files(state, files), policy["notes_per_prompt"],
                "Team notes on this:")) if t) or None
            layer.name_session(private_store, session_id, prompt)
            new_goals = goals.deliver(private_store, session_id)
            task = (layer.get_session(private_store, session_id) or {}).get("task")
            if task:
                layer.record_task_prompt(private_store, task, prompt)
        text = "\n\n".join(t for t in (new_goals, earlier, result["text"], notes) if t)
        return jsonify({"text": text or None, "items": result["items"]})

    @app.post("/posttool")
    def post_tool_use_route():
        """Delivers a KPI/Skill/Rule the moment the agent reads or edits a covered file, not
        just on the next prompt (Mo, 2026-12-02) - the file was actually touched by a real tool
        call, which is a stronger signal than any text match, so this never applies build_scope's
        own _has_real_reason gate; it only dedups against the same per-session "sent" set /prompt
        already uses, so a file already surfaced (by either path) is not repeated.

        One bypass of that dedup (Mo, 2026-12-03): a KPI or Objective (not Skill/Rule - those
        stay fully deduped) is re-delivered every time the agent actually EDITS (Write/Edit/
        MultiEdit, not Read) a node it reaches, even if it was already sent earlier this session -
        a compliance reminder at the moment of change matters on its own, independent of whether
        the agent has already seen the rule once before.

        Project goals (zenos.manage.goals) come first and need no file: this is how a goal added
        while an agent is working reaches it before its turn ends. Not to a subagent - it shares
        the session id, and the main agent would never see what only the subagent was told."""
        data = request.get_json(force=True)
        session_id = data["session_id"]
        # Every repo file the tool call touched (a shell command or a patch can name several);
        # file_id alone is what older hooks send.
        file_ids = [f for f in dict.fromkeys((data.get("file_ids") or []) + [data.get("file_id")])
                    if isinstance(f, str) and ":" in f][:8]
        tool_name = data.get("tool_name", "")
        if not data.get("subagent"):
            turn = _session_state(session_id).setdefault("turn", {"calls": 0})
            turn["calls"] = turn.get("calls", 0) + 1
            if tool_name.endswith(("board_write",)):
                turn["noted"] = True
        note_live(session_id, "tool", tool_text(tool_name, file_ids, bool(data.get("edited"))), file_ids,
                  helper=bool(data.get("subagent")))
        new_goals = None
        step = data.get("step")
        if isinstance(step, dict) and not data.get("subagent"):
            # a finished part is decided by the first test run after the agent's last edit
            st = _session_state(session_id)
            if tool_name in EDIT_TOOL_NAMES or data.get("edited"):
                st["last_edit_at"] = time.time()
                changed = st.setdefault("changed_files", [])
                changed += [f.replace(":", "/", 1) for f in file_ids if f.replace(":", "/", 1) not in changed]
            if step.get("test_ok") is not None:
                st["live_test"] = {"command": str(step.get("test") or "tests")[:200], "ok": bool(step["test_ok"]),
                                   "at": time.time()}
                with lock:
                    board.check_parts(private_store, session_id, result=st["live_test"], ask_once=False)
                    if step["test_ok"] and st.get("changed_files"):  # the notes it was given held up
                        board.confirm(private_store, session_id, [k[5:] for k in st["sent"] if k.startswith("note:")],
                                      st["changed_files"])
                    if step["test_ok"]:
                        add_tested_skills()
        if isinstance(step, dict):
            # the hints given before this call: did this call use them? (a helper agent's calls
            # count, they work for the same session)
            state = _session_state(session_id)
            if state.get("watching_hints", True):
                with lock:
                    state["watching_hints"] = layer.watch_hints(private_store, session_id, {
                        "files": [f.replace(":", "/", 1) for f in file_ids],
                        "edited": tool_name in EDIT_TOOL_NAMES or bool(data.get("edited")),
                        "kinds": [str(k) for k in step.get("kinds") or []][:6],
                        "test": str(step["test"])[:200] if step.get("test") else None,
                        "looks_for_tests": bool(step.get("looks_for_tests"))})
        if tool_name.endswith("board_write") and data.get("board_text"):
            with lock:  # the MCP tool guessed the session; this call says which it was
                board.credit(private_store, str(data["board_text"]), session_id)
        team = earlier = None
        if not data.get("subagent"):
            with lock:
                new_goals = goals.deliver(private_store, session_id)
                if file_ids:  # the handoff on these files first, so its notes are not sent again as team notes
                    touched_edit = tool_name in EDIT_TOOL_NAMES or bool(data.get("edited"))
                    earlier = by_the_way(session_id, [f.replace(":", "/", 1) for f in file_ids], _session_state(session_id),
                                         where="tool", read_now=() if touched_edit else
                                         tuple(f.replace(":", "/", 1) for f in file_ids))[0]
                team = posttool_team(session_id, file_ids, tool_name in EDIT_TOOL_NAMES or bool(data.get("edited")))
        if not file_ids:
            return jsonify({"text": "\n\n".join(t for t in (new_goals, team) if t) or None})
        state = _session_state(session_id)
        sent = state["sent"]
        with lock:
            loc_ids = [loc_id for file_id in file_ids for loc_id, _, _ in exact_locations(private_store, file_id)]
            found = applies_to(private_store, file_ids + loc_ids, hide=layer.hidden_sessions(private_store, session_id))
            is_edit = tool_name in EDIT_TOOL_NAMES or bool(data.get("edited"))
            new, reminders = [], []
            for f in found:
                if f not in sent:
                    new.append(f)
                    continue
                if is_edit:
                    node = private_store.get_node(f)
                    if node and node["type"] in ("KPI", "Objective"):
                        reminders.append(f)
            lines = []
            for f in new:  # a skill or rule is only of use with its text (PLAN.md section 17, step 7)
                node = private_store.get_node(f) if f.split(":", 1)[0] in ("skill", "rule") else None
                said = (json.loads(node["body"] or "{}").get("text") or node.get("title") or "")[:500] if node else ""
                lines.append(f"[applies to touched file] {f}" + (f": {said}" if said else ""))
            if not data.get("subagent"):
                from zenos.research.integration import recommend
                for key, _, line in recommend(private_store, files=file_ids + loc_ids):
                    if key not in sent:
                        new.append(key)
                        lines.append(line)
            lines += [f"[{(private_store.get_node(f) or {}).get('type', 'Objective')} reminder - editing a covered node] {f}"
                      for f in reminders]
            if not data.get("subagent"):
                lines += label_requests(state, file_ids)
            if lines:
                sent.update(new)
                text = "\n".join(lines)
                detail = {f: {"why": f"applies to touched file {', '.join(file_ids)}", "score": None} for f in new}
                layer.record_injection(private_store, session_id, new, len(text) // 4, detail=detail)
                touched = [f.replace(":", "/", 1) for f in file_ids]
                watched = [hints_mod.new_hint(touched, {}, "tool", () if is_edit else tuple(touched),
                                              kind=f.split(":", 1)[0], item=f)
                           for f in new if f.split(":", 1)[0] in ("skill", "rule")]
                if watched and not data.get("subagent"):
                    layer.add_hints(private_store, session_id, watched)
                    state["watching_hints"] = True
            else:
                text = None
        return jsonify({"text": "\n\n".join(t for t in (new_goals, earlier, text, team) if t) or None})

    def label_requests(state: dict, file_ids: list) -> list:
        """A file this session just used that has no label from an AI or a person yet: ask the
        agent, which has read it, for one (once a file, at most label_asks_per_session a session)."""
        from zenos.share import labels
        asked = state.setdefault("label_asked", set())
        limit = context_policy["label_asks_per_session"]
        if len(asked) >= limit:
            return []
        out = []
        for f in labels.needing(private_store, "agent", ids=[f for f in file_ids if f not in asked]):
            if len(asked) >= limit:
                break
            asked.add(f)
            out.append(f"[no label yet] {f}: once you know what it does, call labels_save with one sentence in "
                       f"general words (no names) and 1-3 areas - it helps every agent find it.")
        return out

    def posttool_team(session_id: str, file_ids: list, is_edit: bool):
        """After a tool call (under the lock): notices for this session, a claim by another open
        session on a file it is changing (once per claim), and peers' new claims and failures
        on its files or task."""
        state = _session_state(session_id)
        files = [f.replace(":", "/", 1) for f in file_ids]
        mine = _note_files(state, files)
        lines = [take_notices(state)]
        if is_edit and files:
            for claim in board.open_claims(private_store, exclude_session=session_id):
                key = f"claimseen:{claim['id']}"
                if key in state["sent"] or not any(board.overlaps(f, c) for f in files for c in claim["files"]):
                    continue
                state["sent"].add(key)
                state["sent"].add(f"note:{claim['id']}")
                lines.append(f"Careful: {_who(claim['session_id'])} claimed {', '.join(claim['files'][:4])} "
                             f"(\"{claim['text']}\"). You are changing it too: agree on who does what, or take "
                             f"another part.")
        lines.append(team_notes(session_id, state, mine, context_policy["notes_per_tool_call"], "New team notes:",
                                wide=False))
        return "\n".join(l for l in lines if l) or None

    # ---- board API, behind the MCP tools ----------------------------------------------------
    @app.post("/board/write")
    def board_write_route():
        data = request.get_json(force=True)
        with lock:
            session_id = data.get("session_id") or layer.current_session_id(private_store, data.get("dev", "")) or None
            kind = str(data.get("kind", "")).strip().upper()
            files = [board.norm_file(f) for f in data.get("files") or []]
            to = question_for(session_id, files) if kind == "QUESTION" else None
            try:
                note = board.write(private_store, session_id, kind, data.get("text", ""), data.get("detail", ""),
                                   files, dev=data.get("dev"), reply_to=data.get("reply_to") or None, to=to,
                                   part=data.get("part") or None)
            except board.ClaimTaken as exc:
                held = "; ".join(f"{_who(c['session_id'])} holds {', '.join(c['files'][:4]) or 'its part'} "
                                 f"(\"{c['text']}\")" for c in exc.holders[:3])
                free = "\n".join(board.line(p) for p in exc.parts[:8])
                return jsonify({"refused": True, "text": f"Not claimed - taken: {held}. Take another part." +
                                (f"\nOpen parts:\n{free}" if free else " No open part is left: help by "
                                 "reviewing or testing what others finished, or stop.")})
            except board.BoardError as exc:
                return jsonify({"error": str(exc)}), 400
            lines = [f"Noted as {note['kind']} ({note['id']})."]
            if note["kind"] in board.TRUSTED_KINDS and note["kind"] != "PATCH_SUMMARY":
                same = board.agreeing(private_store, note)  # another agent found the same on its own
                if same:
                    lines.append(f"Another agent noted the same ({', '.join(same)}): both are now confirmed.")
                    add_tested_skills()
            if note["kind"] == "PATCH_SUMMARY" and session_id:
                # the tests it ran after its last edit decide its finished part now, not at turn end
                live = _session_state(session_id).get("live_test")
                if live and live["at"] >= _session_state(session_id).get("last_edit_at", 0):
                    board.check_parts(private_store, session_id, result=live, ask_once=False)
                add_tested_skills()
                lines += [f"Part {p['id']} ({p.get('text', '')[:40]}): {p.get('status')}"
                          + (" - your tests passed; it is done." if p.get("done") else
                             " - run the tests of the files you changed; it is done when they pass." )
                          for p in board.parts(private_store) if p.get("finished_by") == session_id
                          and p.get("status") in ("checking", "needs tests", "done") and p.get("run")]
            if note.get("part") and session_id and note["kind"] == "CLAIM":
                # the claimed part's starting context from the graph (section 17, step 3)
                piece = board.get(private_store, note["part"])
                brief = parts_mod.brief(private_store, piece, session_id,
                                        hide=layer.hidden_sessions(private_store, session_id),
                                        test_commands=known_test_commands(session_id))
                lines.append(brief)
                record = f"brief:{piece['id']}"
                _session_state(session_id)["sent"].add(record)
                layer.record_injection(private_store, session_id, [record], len(brief) // 4,
                                       detail={record: {"why": "part brief", "score": None}})
            if note.get("to"):
                lines.append("It reaches " + ", ".join(_who(s) for s in note["to"][:5]) +
                             (f" and {len(note['to']) - 5} more" if len(note["to"]) > 5 else "") +
                             " at their next step; replies come back to you the same way.")
            elif kind == "QUESTION":
                lines.append("No other session is open on this now; it stays on the board for the next one.")
            if note["kind"] == "CLAIM" and session_id:
                state = _session_state(session_id)
                state["sent"].add(f"note:{note['id']}")
                for other in note.get("collisions", []):
                    state["sent"].add(f"note:{other['id']}")
                    lines.append(f"Collision: {_who(other['session_id'])} already claimed "
                                 f"{', '.join(other['files'][:4])} (\"{other['text']}\"). Agree on a split or take "
                                 f"another part.")
                    tell(other["session_id"], f"Collision: {_who(session_id)} just claimed "
                                              f"{', '.join(note['files'][:4])} (\"{note['text']}\"), which overlaps your "
                                              f"claim \"{other['text']}\". Agree on a split or take another part.")
                claimed_by = {c["session_id"] for c in note.get("collisions", [])}
                for sid, hit in working_on(note["files"], session_id).items():
                    if sid in claimed_by:
                        continue
                    lines.append(f"Heads-up: {_who(sid)} is working on {', '.join(hit[:4])} right now.")
                    tell(sid, f"Heads-up: {_who(session_id)} just claimed {', '.join(hit[:4])} "
                              f"(\"{note['text']}\"), which you are working on now.")
            elif session_id:
                _session_state(session_id)["sent"].add(f"note:{note['id']}")
            if session_id:
                _session_state(session_id).setdefault("turn", {"calls": 0})["noted"] = True
        return jsonify({"id": note["id"], "text": "\n".join(lines)})

    # ---- team runs (PLAN.md section 16, part 7) ---------------------------------------------
    @app.get("/api/team/turn-cost")
    def team_turn_cost_route():
        """What one prompt of a Claude Code session cost here lately: the median of cost / prompts
        over the graph's latest Claude Code sessions with priced transcripts. Free (reads files)."""
        from zenos.meter.transcripts import session_cost
        from zenos.work import team_run
        home = config.get("claude_home") or str(Path.home())
        with lock:
            rows = private_store.con.execute(
                "SELECT id, body FROM nodes WHERE type = 'Session' ORDER BY created_at DESC LIMIT 40").fetchall()
        per_turn = []
        for node_id, body in rows:
            b = json.loads(body or "{}")
            asked = b.get("asked") or 0
            if "claude" not in str(b.get("tool") or "claude code").lower() or not asked:
                continue
            cost = session_cost(home, node_id.split(":", 1)[1], strict=False)
            if cost.get("requests") and not cost.get("unpriced_requests"):
                per_turn.append(cost["cost_usd"] / asked)
        usd = team_run.median_turn_cost(per_turn)
        return jsonify({"usd": usd, "sessions": len(per_turn),
                        "source": f"median of {len(per_turn)} recent Claude Code session(s) in this graph" if usd else None})

    @app.post("/api/team/sessions")
    def team_sessions_route():
        """Label the sessions of earlier team runs with their run (sessions that started before
        runs were recorded), so a benchmark run does not learn from them. Never relabels, and never
        labels a session made the project's past on purpose (zenos.work.history: was_team_run)."""
        runs = request.get_json(force=True).get("runs") or {}
        labelled = 0
        with lock:
            for run_id, ids in list(runs.items())[:200]:
                for sid in (ids or [])[:50]:
                    s = layer.get_session(private_store, str(sid))
                    if s is not None and not s.get("team_run") and not s.get("was_team_run"):
                        s["team_run"] = str(run_id)[:80]
                        private_store.update_body([(f"session:{sid}", json.dumps(s))])
                        labelled += 1
        return jsonify({"labelled": labelled})

    @app.get("/board/notes")
    def board_notes_route():
        """Every note the given sessions wrote, oldest first, closed claims too (for a run's report)."""
        sessions = {s for s in (request.args.get("sessions") or "").split(",") if s}
        with lock:
            notes = [n for n in board.all_notes(private_store) if n.get("session_id") in sessions]
        return jsonify({"notes": list(reversed(notes))})

    # ---- team mode (PLAN.md section 16, part 5) ---------------------------------------------
    @app.post("/team/turn_end")
    def team_turn_end_route():
        """The Stop hook asks: with team mode on, a turn that used tools and put nothing on the
        board is asked once to publish a note before it stops."""
        session_id = request.get_json(force=True).get("session_id", "")
        with lock:
            # a finished part is done only when the tests pass (section 17, step 4): asked once
            ask = board.check_parts(private_store, session_id)
            if ask:
                return jsonify({"text": team_mod.tests_reminder(ask)})
            if not team_mod.get_mode(private_store)["on"]:
                return jsonify({"text": None})
            turn = _session_state(session_id).setdefault("turn", {"calls": 0})
            return jsonify({"text": team_mod.needs_reminder(turn, bool(turn.get("noted")))})

    @app.post("/team/agent_end")
    def team_agent_end_route():
        """The launcher: this agent is gone; its parts not confirmed by tests go back to the team."""
        session_id = str(request.get_json(force=True).get("session_id") or "")
        with lock:
            return jsonify({"reopened": board.release(private_store, session_id) if session_id else []})

    @app.get("/team/work")
    def team_work_route():
        with lock:
            return jsonify(board.work(private_store, request.args.get("run", ""), request.args.get("session_id", "")))

    @app.post("/team/cost")
    def team_cost_route():
        """The launcher's cost of one agent turn: kept on the session and on the part it held."""
        data = request.get_json(force=True)
        try:
            usd, turn = float(data.get("usd")), int(data.get("turn"))
        except (TypeError, ValueError):
            return jsonify({"error": "usd and turn are numbers"}), 400
        if usd < 0 or usd > 1000:
            return jsonify({"error": "usd is out of range"}), 400
        with lock:
            part = board.add_cost(private_store, str(data.get("session_id") or ""), turn, usd)
        return jsonify({"part": part})

    @app.get("/api/team-mode")
    def team_mode_get():
        with lock:
            return jsonify(team_mod.get_mode(private_store))

    @app.post("/api/team-mode")
    def team_mode_set():
        """A person's switch (zenos team mode on|off); the hooks refuse an agent's command."""
        data = request.get_json(force=True)
        with lock:
            return jsonify(team_mod.set_mode(private_store, bool(data.get("on")), by=str(data.get("by") or "manager")[:80]))

    @app.post("/board/parts")
    def board_parts_route():
        """The parts of a team run's goal, given by the person who starts it (zenos team run --part)."""
        data = request.get_json(force=True)
        run = str(data.get("run") or "")[:80] or None
        made = []
        with lock:
            by_task = {}
            for piece in (data.get("parts") or [])[:60]:
                files, symbols, tests = list(piece.get("files") or []), [], []
                if not files:  # the graph finds what the task touches (PLAN.md section 17, step 2)
                    found = parts_mod.link(private_store, piece.get("text", ""))
                    files, symbols, tests = found["files"], found["symbols"], found["tests"]
                # a task builds on the parts it depends on: their files are its files too
                own = list(files)
                for dep in piece.get("depends_on") or []:
                    files += [f for f in by_task.get(dep, [])[:4] if f not in files]
                by_task[piece.get("task_id")] = own
                text = (f"{piece['task_id']}: " if piece.get("task_id") else "") + str(piece.get("text", ""))
                try:
                    made.append(board.write(private_store, None, "PART", text[:300], files=files, run=run,
                                            extra={"task_id": piece.get("task_id"), "symbols": symbols, "tests": tests,
                                                   "depends_on": piece.get("depends_on") or []})["id"])
                except board.BoardError as exc:
                    return jsonify({"error": str(exc)}), 400
        return jsonify({"ids": made})

    @app.get("/board/brief")
    def board_brief_route():
        """A part's starting context, as its claimer gets it."""
        with lock:
            piece = board.get(private_store, request.args.get("id", ""))
            if not piece or piece["kind"] != "PART":
                return jsonify({"error": "no such part"}), 404
            sid = request.args.get("session_id") or None
            text = parts_mod.brief(private_store, piece, sid, hide=layer.hidden_sessions(private_store, sid) if sid else (),
                                   test_commands=known_test_commands(sid))
        return jsonify({"text": text})

    @app.get("/board/read")
    def board_read_route():
        kinds = [k for k in (request.args.get("kinds") or "").split(",") if k.strip()]
        with lock:
            notes = board.read(private_store, limit=min(int(request.args.get("limit") or 30), 200), kinds=kinds)
        return jsonify({"notes": notes, "text": board.text(notes, "Board (newest first):") or "The board is empty."})

    @app.get("/board/grep")
    def board_grep_route():
        with lock:
            notes = board.grep(private_store, request.args.get("query", ""),
                               limit=min(int(request.args.get("limit") or 30), 200))
        return jsonify({"notes": notes, "text": board.text(notes, "Matching notes (newest first):") or "No note matches."})

    @app.get("/board/unfold")
    def board_unfold_route():
        with lock:
            note = board.get(private_store, request.args.get("id", ""))
        if note is None:
            return jsonify({"error": "no such note"}), 404
        with lock:
            answers = board.replies(private_store, note["id"])
        text = board.line(note) + ("\n\n" + note["detail"] if note.get("detail") else "")
        if answers:
            text += "\n\nReplies:\n" + "\n".join(board.line(r) for r in answers)
        return jsonify({"note": note, "replies": answers, "text": text})

    @app.post("/tier_guard/split")
    def tier_guard_split_route():
        """The mid-call counterpart of zenos.demo.runner's own end-of-call tier guard check
        (Mo, 2026-12-03): a PostToolUse hook that sees its own transcript nearing
        tier_guard_tokens calls this before telling Claude Code to stop the turn, so the
        checkpoint it hands the next (fresh) session is saved first, not after. Free - no model
        call, just the same checkpoint+end_session layer.tier_guard_split already does for the
        boundary case."""
        data = request.get_json(force=True)
        session_id = data["session_id"]
        with lock:
            session = layer.get_session(private_store, session_id) or {}
            dev = session.get("dev") or data.get("dev", "developer")
            task = session.get("task")
            layer.tier_guard_split(private_store, config["repos"], session_id, dev, task,
                                   transcript_path=data.get("transcript_path"),
                                   changes=_client_changes(data))
        return jsonify({"ok": True})

    @app.post("/compliance_check")
    def compliance_check_route():
        """Free unless the session's own diff actually reaches a KPI/Objective (the same
        applies_to reach everything else uses): then one logged Haiku call
        (attach.check_compliance) judges the real diff against that KPI's own rule text. A miss
        is logged to the audit trail (the existing panel - no new dashboard code needed) every
        time, but should_block (what the Stop hook actually acts on) is only ever true once per
        session - a second miss in the same session is shown on the dashboard and the agent is
        let finish instead of being blocked again indefinitely (Mo, 2026-12-03)."""
        data = request.get_json(force=True)
        session_id = data["session_id"]
        state = _session_state(session_id)
        with lock:
            session = layer.get_session(private_store, session_id) or {}
            dev = session.get("dev") or data.get("dev", "developer")
            base_commits = session.get("base_commits") or {}
            changes = _client_changes(data)
            if changes is None:
                changes = git_changes.changes_since(config["repos"], base_commits)
            if not changes:
                return jsonify({"checked": False})
            scope_ids = []
            for c in changes:
                file_id = "{}:{}".format(c["repo"], c["path"])
                scope_ids.append(file_id)
                if c.get("symbol"):
                    scope_ids.append("{}::{}".format(file_id, c["symbol"]))
            found = applies_to(private_store, scope_ids)
            kpi_ids = [f for f in found if (private_store.get_node(f) or {}).get("type") in ("KPI", "Objective")]
            if not kpi_ids:
                return jsonify({"checked": False})
            kpi_texts = []
            for kid in kpi_ids:
                node = private_store.get_node(kid)
                body = json.loads(node["body"]) if node and node.get("body") else {}
                if body.get("text"):
                    kpi_texts.append("{}: {}".format(kid, body["text"]))
            kpi_text = "\n".join(kpi_texts)
            diff = str(data["diff"])[:4000] if data.get("diff") is not None else \
                git_changes.diff_text(config["repos"], base_commits)
        log_path = config.get("haiku_log_path") or (str(Path(config["private"]).with_suffix("")) +
                                                     ".compliance_calls.jsonl" if config.get("private") else None)
        result = attach.check_compliance(kpi_text, diff, log_path=log_path)
        should_block = False
        target = f"{session_id}|{','.join(kpi_ids)}"
        if not result["compliant"]:
            with lock:
                private_store.log_audit(dev, "kpi_compliance_miss", target=target, details=result["reason"])
            if state["compliance_blocks"] < 1:
                state["compliance_blocks"] += 1
                should_block = True
        else:
            with lock:
                private_store.log_audit(dev, "kpi_compliance_pass", target=target, details=result["reason"])
        return jsonify({"checked": True, "compliant": result["compliant"], "should_block": should_block,
                        "reason": result["reason"], "kpi_ids": kpi_ids})

    @app.post("/checkpoint/auto")
    def checkpoint_auto():
        data = request.get_json(force=True)
        session_id = data["session_id"]
        reason = data.get("reason", "checkpoint")
        note_live(session_id, "checkpoint", {"turn end": "Finished a turn", "session end": "Ended the session",
                                             "before compaction": "Saved its place before compacting"}
                  .get(reason, "Saved a checkpoint"))
        with lock:
            session = layer.get_session(private_store, session_id) or {}
            dev = session.get("dev") or data.get("dev", "developer")
            task = session.get("task") or data.get("task")
            base_commits = session.get("base_commits") or {}
            changes = _client_changes(data)
            if changes is None:
                changes = git_changes.changes_since(config["repos"], base_commits)
            files = sorted({c["repo"] + "/" + c["path"] for c in changes})
            symbols = [f"{c['change']} {c['symbol']}" for c in changes if c.get("symbol")]
            tests = sorted({c["repo"] + "/" + c["path"] for c in changes if c.get("is_test")})
            where = f"{reason}: {len(files)} file(s) changed"
            changed_text = "; ".join(symbols[:15]) if symbols else \
                ("files: " + ", ".join(files[:8]) if files else "no code changes")
            open_text = ("tests touched: " + ", ".join(tests[:6])) if tests else ""
            at_turn_end = reason == "turn end"
            if at_turn_end:
                where = f"session in progress: {len(files)} file(s) changed"
            cp_id = layer.update_turn_checkpoint(private_store, session_id, where, changed_text, open_text,
                                                 changes, still_open=at_turn_end)
            if cp_id is None:
                cp_id = layer.add_checkpoint(private_store, dev, task, session_id, "auto", where,
                                             changed_text, open_text, "", changes)
                if at_turn_end:
                    layer.mark_turn_checkpoint(private_store, cp_id)
            reasoning = layer.clean_trail(data.get("trail"))
            if reasoning:
                layer.set_trail(private_store, cp_id, reasoning)
            private_store.log_audit(dev, "checkpoint_saved", target=cp_id, details=where)
        if reason == "session end":
            # Mo, 2026-12-14 (Codex's own SessionEnd hook timeout, clamped to 3s - its own hard
            # max): write_session_path's own transcript read and a full export_zns can both run
            # long on a real session/store - too long to make the HOOK's own request wait for,
            # which would just get the hook process killed mid-call. The checkpoint itself (the
            # part the hook actually needs confirmed) is already saved and returned above; this
            # part is handed to the server to finish on its own, same split as hooks-vs-server
            # already uses everywhere else - the hook's own hand-off is "tell the server the
            # session ended," not "wait for everything that implies."
            def _finish_session_end():
                with lock:
                    layer.write_session_path(private_store, session_id, dev, task, changes, resolved=None,
                                             transcript_path=data.get("transcript_path"))
                    layer.end_session(private_store, session_id)
                    path = private_store.get_node(f"path:{session_id}")
                    board.end_of_session(private_store, session_id, json.loads(path["body"]) if path else None)
                    if config.get("zns_dir"):
                        export_zns(private_store, config["zns_dir"])
            thread = threading.Thread(target=_finish_session_end, daemon=True)
            app.extensions["zenos_session_end_threads"].append(thread)
            thread.start()
        return jsonify({"checkpoint_id": cp_id})

    @app.post("/checkpoint/manual")
    def checkpoint_manual():
        data = request.get_json(force=True)
        session_id = data.get("session_id", "")
        with lock:
            session = layer.get_session(private_store, session_id) or {}
            dev = session.get("dev") or data.get("dev", "developer")
            task = session.get("task") or data.get("task")
            cp_id = layer.add_checkpoint(private_store, dev, task, session_id, "agent",
                                         data.get("where", ""), data.get("changed", ""),
                                         data.get("open", ""), data.get("next", ""))
            private_store.log_audit(dev, "checkpoint_saved", target=cp_id, details=data.get("where", ""))
        return jsonify({"checkpoint_id": cp_id})

    @app.get("/session/current")
    def session_current():
        dev = request.args.get("dev", "")
        with lock:
            session_id = layer.current_session_id(private_store, dev)
        return jsonify({"session_id": session_id})

    @app.get("/status")
    def status_route():
        with lock:
            text = status.status_text(private_store, config.get("org", "organisation"),
                                      config.get("repos") or {}, dev=request.args.get("dev", ""))
        return jsonify({"text": text})

    @app.get("/team_status")
    def team_status_route():
        exclude_dev = request.args.get("exclude_dev")
        with lock:
            rows = layer.team_status(private_store, exclude_dev=exclude_dev)
        if not rows:
            return jsonify({"text": "No checkpoints yet."})
        lines = []
        for cp in rows[:12]:
            tool_suffix = f" [{cp['tool']}]" if cp.get("tool") and cp["tool"] != "Claude Code" else ""
            line = f"- {cp['dev']}{tool_suffix} [{cp.get('task') or '-'}]: {cp.get('where_text') or ''}"
            if cp.get("changed"):
                line += f"; changed {cp['changed'][:200]}"
            lines.append(line)
        return jsonify({"text": "\n".join(lines)})

    @app.get("/graph_lookup")
    def graph_lookup_route():
        query = request.args.get("query", "")
        limit = int(request.args.get("limit") or 8)
        with lock:
            index = build_index(private_store)
            hits, _ = search(index, query, limit=60)
        code = [h for h in hits if h["kind"] != "section" and not h["is_test"]][:limit]
        docs = [h for h in hits if h["kind"] == "section"][:3]
        lines = []
        for node in code:
            label = node.get("qualname") or node["name"]
            line = f"- {node['repo']}/{node['path']}  {node['kind']} {label}"
            if node.get("note"):
                line += f"  [{node['note']}]"
            lines.append(line)
        for doc in docs:
            lines.append(f"- {doc['repo']}/{doc['path']}  \"{doc['name']}\"")
        with lock:
            earlier = layer.recent_work_on(private_store, [f"{n['repo']}/{n['path']}" for n in code])
            from zenos.research.merge import lookup
            findings = lookup(private_store, query)
        for item in findings:
            lines.append(f"- Verified company research: {item['lesson'][:240]} "
                         f"(Limits: {item['limitations'][:160]})")
        if earlier:
            lines.append("Earlier work on these files (read this before re-reading the code):")
            lines += [f"- {w['file']}: {w['session']} - {w['outcome']}" for w in earlier]
        text = "\n".join(lines) if lines else f"Nothing found for {query!r}."
        return jsonify({"text": text})

    @app.post("/task")
    def task_route():
        data = request.get_json(force=True)
        with lock:
            node_id = layer.upsert_task(private_store, data["id"], title=data.get("title"),
                                        description=data.get("description"), owner=data.get("owner"),
                                        status=data.get("status"))
        return jsonify({"id": node_id})

    @app.post("/api/kpi")
    def add_kpi_route():
        """Adds a KPI, Objective, Skill or Rule (M8) once and logs it to the audit trail - the
        dashboard's own "add one" form posts here. Skill/Rule also get link_applies_to's own
        area/node_type matching immediately, same as before. KPI/Objective attachment is a
        separate, confirmed step (/api/kpi/candidates, /api/kpi/propose, /api/kpi/confirm) -
        nothing about "where it applies" is written by this route."""
        data = request.get_json(force=True)
        kind = data.get("kind", "KPI")
        actor = data.get("actor", "manager")
        if kind in ("KPI", "Objective") and not members.required(config):
            return jsonify({"error": "here you set objectives (the Objectives tab, or zenos objective); KPIs are "
                                     "set by the managers of a company's zenos server"}), 400
        if kind == "KPI" and not members.is_manager():
            return jsonify({"error": "only a manager of this company sets its KPIs"}), 403
        with lock:
            if kind == "KPI":
                node_id = add_kpi(private_store, data["id"], data["text"], title=data.get("title"))
            elif kind == "Objective":
                if not data.get("kpi_id"):
                    return jsonify({"error": "an Objective needs a kpi_id"}), 400
                node_id = add_objective(private_store, data["id"], data["kpi_id"], data["text"],
                                        title=data.get("title"), author=data.get("author"))
            elif kind in _AREA_MATCHED_ADD_BY_KIND:
                add_fn = _AREA_MATCHED_ADD_BY_KIND[kind]
                node_id = add_fn(private_store, data["id"], data["text"], title=data.get("title"),
                                 areas=data.get("areas"), agents=data.get("agents"), node_types=data.get("node_types"))
                link_applies_to(private_store)
            else:
                return jsonify({"error": f"unknown kind {kind!r}, must be one of "
                                         f"KPI, Objective, {', '.join(_AREA_MATCHED_ADD_BY_KIND)}"}), 400
            private_store.log_audit(actor, f"{kind.lower()}_added", target=node_id, details=data["text"])
        return jsonify({"id": node_id})

    @app.get("/api/goals")
    def goals_route():
        company = members.required(config)
        with lock:
            return jsonify({"goals": goals.goal_status(private_store, company=company), "company": company,
                            "manager": company and members.is_manager()})

    @app.post("/api/goals")
    def add_goal_route():
        """An objective for the whole project (on a company server also a KPI, by a manager): free,
        and every session gets the objectives."""
        data = request.get_json(force=True)
        try:
            with lock:
                goal_id = goals.add_goal(private_store, data.get("kind", "Objective"), data.get("text", ""),
                                         parent=data.get("parent"),
                                         actor=members.current() or data.get("actor", "manager"),
                                         company=members.required(config), manager=members.is_manager())
        except goals.NotAllowed as exc:
            return jsonify({"error": str(exc)}), 403
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"id": goal_id})

    @app.post("/api/goals/withdraw")
    def withdraw_goal_route():
        data = request.get_json(force=True)
        company = members.required(config)
        try:
            with lock:
                found = goals.withdraw_goal(private_store, data.get("id", ""),
                                            actor=members.current() or data.get("actor", "manager"),
                                            manager=not company or members.is_manager())
        except goals.NotAllowed as exc:
            return jsonify({"error": str(exc)}), 403
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True}) if found else (jsonify({"error": "no such objective"}), 404)

    # ---- labels: what each file and document does, in general words (PLAN.md section 17, 7b) ----
    @app.get("/api/labels/needed")
    def labels_needed_route():
        """Free: the instructions and the context the user's AI needs to label nodes that have no
        label from an AI or a person yet (ids= limits it to those nodes)."""
        from zenos.share import labels
        ids = [i for i in (request.args.get("ids") or "").split(",") if i] or None
        with lock:
            return jsonify(labels.work_for_ai(private_store, ids=ids, limit=int(request.args.get("limit") or 20)))

    def _save_labels(source: str):
        from zenos.public.skill_share import names
        from zenos.share import labels
        data = request.get_json(force=True)
        if not isinstance(data.get("labels"), list) or not data.get("by"):
            return jsonify({"error": "labels (a list) and by are required"}), 400
        with lock:
            return jsonify(labels.save(private_store, data["labels"], by=str(data["by"]), source=source,
                                       own_names=names(config)))

    @app.post("/api/labels/save")
    def labels_save_route():
        """The user's AI's labels (source "agent"): kept unless a person's label is there."""
        return _save_labels("agent")

    @app.post("/api/labels/correct")
    def labels_correct_route():
        """A person's label (source "user"), the strongest; zenos's hooks refuse it from an agent."""
        return _save_labels("user")

    @app.post("/api/labels/guess")
    def labels_guess_route():
        """Free: zenos's own guess for nodes with no label at all (no AI connected)."""
        from zenos.share import labels
        with lock:
            measured = labels.calibrate(private_store, public_store)  # this graph's own thresholds first
            found = labels.guess(private_store, public_store)
            return jsonify({**found, "counts": labels.counts(private_store), "thresholds": measured})

    @app.get("/api/labels/new_areas")
    def labels_new_areas_route():
        from zenos.share import labels
        with lock:
            return jsonify({"areas": labels.new_areas(private_store)})

    @app.get("/api/labels/counts")
    def labels_counts_route():
        from zenos.share import labels
        with lock:
            return jsonify(labels.counts(private_store))

    @app.get("/api/learn/candidates")
    def learn_candidates_route():
        """Free: notes that could become Skills or Rules (PLAN.md section 17, step 7), best first."""
        with lock:
            add_tested_skills()
            found = learn.candidates(private_store, include_decided=request.args.get("all") == "1")
        return jsonify({"candidates": found})

    @app.get("/api/learn/skills")
    def learn_skills_route():
        """The skills learned from notes that agents are given now, and how they get there."""
        with lock:
            add_tested_skills()
            return jsonify({"skills": learn.in_graph(private_store), "setting": learn.get_setting(private_store)})

    from collections import deque

    from zenos.share import public_search
    app.extensions["zenos_public_search_queue"] = deque(maxlen=50)
    app.extensions["zenos_public_search_wake"] = threading.Event()

    def queue_public_search(text: str) -> None:
        """Automatic mode: the background loop searches the public graph for this text. Caller holds the lock."""
        if text and public_search.get_setting(private_store)["mode"] == "auto":
            app.extensions["zenos_public_search_queue"].append(text)
            app.extensions["zenos_public_search_wake"].set()

    @app.get("/api/public-search")
    def public_search_get():
        """How this graph searches the public graph, where, and how many matches it keeps."""
        with lock:
            setting = public_search.get_setting(private_store)
            kept = public_search.cached_count(private_store)
        return jsonify({**setting, "public_url": config_mod.public_url(config), "kept": kept,
                        "kept_at_most": public_search.MAX_CACHED})

    @app.post("/api/public-search/setting")
    def public_search_set():
        """A person's choice: auto (search on its own), manual (only when a person searches) or off."""
        data = request.get_json(force=True)
        if not data.get("by") or data.get("mode") not in public_search.MODES:
            return jsonify({"error": "mode (auto, manual or off) and by (who decides) are required"}), 400
        with lock:
            setting = public_search.set_setting(private_store, data["mode"], by=str(data["by"])[:80])
        app.extensions["zenos_public_search_wake"].set()
        return jsonify(setting)

    @app.post("/api/public-search/find")
    def public_search_find():
        """A person searches the public graph now; the matches are kept for the hints and R&D."""
        text = str((request.get_json(force=True) or {}).get("q") or "").strip()
        if not text:
            return jsonify({"error": "q (what to search for) is required"}), 400
        with lock:
            mode = public_search.get_setting(private_store)["mode"]
        if mode == "off":
            return jsonify({"error": "searching the public graph is off (zenos public-search manual turns it on)"}), 409
        return jsonify(public_search.search(private_store, config_mod.public_url(config), text, lock=lock))

    @app.get("/api/learn/setting")
    def learn_setting_get():
        with lock:
            return jsonify(learn.get_setting(private_store))

    @app.post("/api/learn/setting")
    def learn_setting_set():
        """A person's choice: skills confirmed by tests are added on their own, or approved first."""
        data = request.get_json(force=True)
        if not data.get("by") or "auto" not in data:
            return jsonify({"error": "auto and by (who decides) are required"}), 400
        with lock:
            setting = learn.set_setting(private_store, bool(data["auto"]), by=str(data["by"])[:80])
            add_tested_skills()
        return jsonify(setting)

    @app.post("/api/learn/remove")
    def learn_remove_route():
        """A person's step: a skill learned from notes leaves the graph and is not added again."""
        data = request.get_json(force=True)
        if not data.get("id") or not data.get("by"):
            return jsonify({"error": "id and by (who removes it) are required"}), 400
        try:
            with lock:
                learn.remove(private_store, data["id"], actor=str(data["by"])[:80])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True})

    @app.post("/api/learn/approve")
    def learn_approve_route():
        """A person's step: the candidate becomes a Skill or Rule applied to its files."""
        data = request.get_json(force=True)
        if not data.get("id") or not data.get("by"):
            return jsonify({"error": "id and by (who approves) are required"}), 400
        try:
            with lock:
                node = learn.approve(private_store, data["id"], actor=data["by"], text=data.get("text") or None,
                                     title=data.get("title") or None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"node": node})

    @app.post("/api/notes/<path:note_id>/confirm")
    def note_confirm_route(note_id):
        """A person confirms an agent's note (zenos's hooks refuse it from an agent)."""
        data = request.get_json(force=True) if request.data else {}
        if not data.get("by"):
            return jsonify({"error": "by (who confirms it) is required"}), 400
        try:
            with lock:
                note = board.confirm_by_person(private_store, note_id, str(data["by"]))
                add_tested_skills()
        except board.BoardError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"note": note})

    @app.post("/api/learn/drop")
    def learn_drop_route():
        data = request.get_json(force=True)
        if not data.get("id") or not data.get("by"):
            return jsonify({"error": "id and by (who drops it) are required"}), 400
        try:
            with lock:
                learn.drop(private_store, data["id"], actor=data["by"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True})

    @app.post("/api/kpi/draft")
    def kpi_draft_route():
        """Free, no model call: a mechanical draft (id/title, text kept verbatim) from a
        manager's own plain-language sentence - the Manager view's chat input also drafts a new
        KPI/Objective this way, for confirmation before /api/kpi ever writes it (Mo, 2026-12-03)."""
        data = request.get_json(force=True)
        return jsonify(draft_kpi_from_text(data.get("text", ""), kind=data.get("kind", "KPI")))

    @app.post("/api/kpi/candidates")
    def kpi_candidates_route():
        """Free: the candidate pool and pre-send cost estimate for /api/kpi/propose - nothing is
        spent here."""
        data = request.get_json(force=True)
        with lock:
            candidates = attach.gather_candidates(private_store, data["text"])
            estimate = attach.estimate_propose_cost(private_store, candidates)
        return jsonify({"candidates": [{"id": nid, "why": why} for nid, why in candidates.items()],
                        "estimate_usd": estimate["cost_usd"]})

    @app.post("/api/kpi/propose")
    def kpi_propose_route():
        """Paid: one live Haiku call (logged) picks the relevant candidates with a short reason
        each. Writes nothing to the graph - /api/kpi/confirm is the manager's own approval step."""
        data = request.get_json(force=True)
        log_path = config.get("haiku_log_path") or (str(Path(config["private"]).with_suffix("")) +
                                                     ".attach_calls.jsonl" if config.get("private") else None)
        with lock:
            result = attach.propose_attachment(private_store, data["text"], log_path=log_path)
        return jsonify(result)

    @app.post("/api/kpi/confirm")
    def kpi_confirm_route():
        """The manager's own approval: writes the applies_to edges cover_targets() computes for
        the confirmed picks, and logs the action to the audit trail."""
        data = request.get_json(force=True)
        actor = data.get("actor", "manager")
        threshold = data.get("threshold", attach.DEFAULT_COVERAGE_THRESHOLD)
        with lock:
            result = attach.confirm_attachment(private_store, data["kpi_id"], data["picks"],
                                               threshold=threshold, actor=actor)
        return jsonify(result)

    @app.get("/api/kpi/overview")
    def kpi_overview_route():
        with lock:
            return jsonify({"items": dashboard_data.kpi_overview(private_store)})

    @app.get("/api/kpi/orphaned")
    def kpi_orphaned_route():
        with lock:
            return jsonify({"items": dashboard_data.orphaned_attachments(private_store)})

    @app.post("/api/slice/import")
    def import_slice_route():
        """Pulls a public slice into the private store (M4) and logs it to the audit trail."""
        if public_store is None:
            return jsonify({"error": "no public store configured"}), 400
        data = request.get_json(force=True) if request.data else {}
        actor = data.get("actor", "manager")
        with lock:
            result = pull_slice(private_store, public_store, own_repos=set(data.get("own_repos") or []))
            private_store.log_audit(actor, "slice_imported", details=json.dumps(result))
        return jsonify(result)

    @app.get("/api/audit")
    def audit_log_route():
        limit = int(request.args.get("limit") or 100)
        with lock:
            rows = private_store.get_audit_log(limit=limit)
        return jsonify({"entries": [
            {**r, "created_at": r["created_at"].isoformat() if r["created_at"] else None} for r in rows
        ]})

    @app.get("/api/graph/overview")
    def graph_overview_route():
        with lock:
            return jsonify(dashboard_data.graph_overview(private_store, public_store))

    @app.get("/api/public/explorer")
    def public_explorer_route():
        """The public graph's own explorer (demo video scene 2/11, Mo, 2026-12-11) - real
        counts and real PR clusters from the public store directly, not a per-company view
        (see dashboard_data.public_explorer's own docstring on why this is a different surface
        from the rest of this dashboard's own public-store privacy boundary)."""
        query = request.args.get("query")
        with lock:
            return jsonify(dashboard_data.public_explorer(public_store, query))

    @app.get("/api/graph/children")
    def graph_children_route():
        node_id = request.args.get("id", "")
        with lock:
            return jsonify({"children": dashboard_data.graph_children(private_store, node_id)})

    @app.get("/api/agents")
    def agents_route():
        with lock:
            return jsonify({"agents": dashboard_data.open_agents(private_store)})

    @app.get("/api/team_status")
    def team_status_json_route():
        with lock:
            return jsonify({"team": dashboard_data.team_status_rows(private_store)})

    @app.get("/api/savings")
    def savings_route():
        claude_home = config.get("claude_home") or str(Path.home())
        baseline = config.get("savings_baseline_usd")
        baseline_range = config.get("savings_baseline_range_usd")
        with lock:
            return jsonify(dashboard_data.savings_summary(private_store, claude_home, baseline, baseline_range))

    @app.get("/api/experiments")
    def experiments_route():
        private_path = config.get("private")
        experiments = dashboard_data.experiments(Path(private_path).parent) if private_path else []
        return jsonify({"experiments": experiments})

    @app.get("/api/project")
    def project_route():
        """Which organisation and projects this server indexed, with an example file each, so an
        index of the wrong folder is visible on the dashboard."""
        repos = []
        with lock:
            for name in config.get("repos") or {}:
                files = [r[0].split(":", 1)[1] for r in private_store.con.execute(
                    "SELECT id FROM nodes WHERE type = 'CodeEntity' AND starts_with(id, ?) AND "
                    "json_extract_string(body, '$.kind') = 'module' ORDER BY id", [name + ":"]).fetchall()]
                repos.append({"name": name, "files": len(files), "examples": files[:3]})
        return jsonify({"org": config.get("org", ""), "repos": repos})

    @app.get("/classic/")
    def classic_dashboard():
        return send_from_directory(_STATIC_DIR / "classic", "index.html")

    @app.get("/api/runs")
    def runs_list_route():
        return jsonify({"runs": runs.list_runs(config)})

    @app.get("/api/runs/<run_id>/agents")
    def run_agents_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None:
            return jsonify({"error": f"unknown run {run_id!r}"}), 404
        with lock:
            if run["kind"] == "transcripts":
                home = run_registry.transcripts_home(run_id)
                return jsonify({"sessions": dashboard_data.transcripts_sessions(home)})
            store = run_registry.get_store(run_id)
            finished = dashboard_data.read_finished_tasks(run.get("path")) if run.get("path") else None
            return jsonify({"sessions": dashboard_data.run_sessions(store, _run_claude_home(run),
                                                                    finished_tasks=finished)})

    @app.get("/api/runs/<run_id>/graph")
    def run_graph_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None:
            return jsonify({"error": f"unknown run {run_id!r}"}), 404
        if run["kind"] != "graph":
            return jsonify({"nodes": [], "edges": [], "session_order": {}, "public_counts": {},
                            "note": "no graph recorded for this run (before zenos)"})
        with lock:
            store = run_registry.get_store(run_id)
            return jsonify(dashboard_data.reasoning_graph(store, public_store))

    @app.get("/api/runs/<run_id>/overview")
    def run_overview_route(run_id):
        """The friendly tabs: objectives and KPIs, agents and their sessions, live now."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": f"unknown graph run {run_id!r}"}), 404
        with lock:
            store = run_registry.get_store(run_id)
            live = {sid: list(events) for sid, events in live_events.items()} if store is private_store else {}
            return jsonify(dashboard_data.agent_overview(store, live))

    @app.get("/api/runs/<run_id>/graph/knowledge")
    def run_knowledge_graph_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": f"unknown graph run {run_id!r}"}), 404
        with lock:
            store = run_registry.get_store(run_id)
            return jsonify(dashboard_data.knowledge_graph(store, public_store))

    @app.get("/api/runs/<run_id>/graph/focus")
    def run_graph_focus_route(run_id):
        """Focus + context (Mo, 2026-12-04): one node (default "run:overview") with its own
        direct neighbours, and everything else collapsed into group nodes - the drill-down's
        only graph endpoint now; /graph above stays for whoever still wants the whole blob."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": f"unknown graph run {run_id!r}"}), 404
        node = request.args.get("node", "run:overview")
        with lock:
            store = run_registry.get_store(run_id)
            focus = dashboard_data.graph_focus(store, public_store, node)
        if focus is None:
            return jsonify({"error": f"unknown focus {node!r}"}), 404
        return jsonify(focus)

    @app.get("/api/runs/<run_id>/session/<session_id>")
    def run_session_detail_route(run_id, session_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": f"unknown graph run {run_id!r}"}), 404
        with lock:
            store = run_registry.get_store(run_id)
            finished = dashboard_data.read_finished_tasks(run.get("path")) if run.get("path") else None
            detail = dashboard_data.session_detail(store, session_id, _run_claude_home(run),
                                                   finished_tasks=finished)
        if detail is None:
            return jsonify({"error": f"unknown session {session_id!r}"}), 404
        return jsonify(detail)

    @app.get("/api/runs/<run_id>/imported_slice")
    def run_imported_slice_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"items": []})
        with lock:
            store = run_registry.get_store(run_id)
            return jsonify({"items": dashboard_data.imported_slice_recommended(
                store, own_repos=set(config.get("repos", {}).keys()))})

    @app.get("/api/runs/<run_id>/manager")
    def run_manager_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"kpi_tree": [], "agents": [], "coverage_map": [], "orphaned": []})
        with lock:
            store = run_registry.get_store(run_id)
            finished = dashboard_data.read_finished_tasks(run.get("path")) if run.get("path") else None
            return jsonify(dashboard_data.manager_overview(store, _run_claude_home(run), finished_tasks=finished))

    @app.get("/api/runs/<run_id>/savings")
    def run_savings_route(run_id):
        """Manager-view only (Mo, 2026-12-04): per session, this run's own real cost ("after")
        against the company's configured baseline ("before", e.g. base repeat 3) - one run each,
        never presented as a measured saving."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"sessions": [], "totals": {"after_usd": 0.0}})
        baseline = config.get("savings_baseline_usd")
        baseline_range = config.get("savings_baseline_range_usd")
        with lock:
            store = run_registry.get_store(run_id)
            return jsonify(dashboard_data.savings_summary(store, _run_claude_home(run), baseline, baseline_range))

    @app.get("/api/runs/<run_id>/coders")
    def run_coders_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"lanes": [], "overlaps": [], "handoffs": []})
        with lock:
            store = run_registry.get_store(run_id)
            finished = dashboard_data.read_finished_tasks(run.get("path")) if run.get("path") else None
            return jsonify(dashboard_data.coders_lanes(store, _run_claude_home(run), finished_tasks=finished))

    @app.get("/api/runs/<run_id>/rd/patterns")
    def run_rd_patterns_route(run_id):
        """Free: ranks public Task/PR patterns by card-embedding similarity to the company's own
        work. Patents are never considered here (zenos.manage.rd_patterns, §3's own R&D view)."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph" or public_store is None:
            return jsonify({"patterns": []})
        with lock:
            store = run_registry.get_store(run_id)
            patterns = rd_patterns.rank_patterns(store, public_store)
        return jsonify({"patterns": patterns})

    @app.get("/api/runs/<run_id>/rd/pattern_clusters")
    def run_rd_pattern_clusters_route(run_id):
        """Free: C1 Pattern nodes from the local public mirror, clustered into themes
        (zenos.manage.rd_patterns.pattern_clusters) - replaces the pre-C1 Task/PR experiment
        candidate pool for this view (Mo, 2026-12-17). No paid call - the per-theme Haiku card
        text (generate_experiment_cards) stays out of scope; each theme gets a free summary
        instead."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"themes": []})
        with lock:
            store = run_registry.get_store(run_id)
            themes = rd_patterns.pattern_clusters(store)
        return jsonify({"themes": themes})

    @app.get("/api/runs/<run_id>/rd/same_approach")
    def run_rd_same_approach_route(run_id):
        """Free: "Same approach elsewhere" - locally-mirrored Pattern nodes ranked by PROBLEM_
        KIND similarity to the team's own current work (Mo, 2026-12-17: a task in progress has
        no mechanism yet - matching against public problem_kind instead, labelled "similar
        problem"), real-before-synthetic then resolved-before-unresolved. Optional task_type/
        goal query params pre-filter by exact match when the R&D view's own filter chips have
        one active."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"patterns": []})
        task_type = request.args.get("task_type") or None
        goal = request.args.get("goal") or None
        with lock:
            store = run_registry.get_store(run_id)
            patterns = rd_explain.explain(store, store, rd_patterns.same_approach_elsewhere(
                store, store, task_type=task_type, goal=goal))
        return jsonify({"patterns": patterns})

    @app.get("/api/runs/<run_id>/rd/related_fields")
    def run_rd_related_fields_route(run_id):
        """Free: "Related approaches in other fields" - the same problem_kind matching as /rd/
        same_approach (Mo, 2026-12-17), domain-excluded, worded exactly "a related approach,
        different domain" (the verdict-classifier gate failed at 7/10 last round - this view
        never claims a stronger relationship than that calibration supports). Same optional
        task_type/goal query params as /rd/same_approach."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"patterns": []})
        task_type = request.args.get("task_type") or None
        goal = request.args.get("goal") or None
        with lock:
            store = run_registry.get_store(run_id)
            patterns = rd_explain.explain(store, store, rd_patterns.related_approaches_other_fields(
                store, store, task_type=task_type, goal=goal))
        return jsonify({"patterns": patterns})

    @app.get("/api/runs/<run_id>/rd/search")
    def run_rd_search_route(run_id):
        """Free: the R&D view's own search box - free text -> embedded -> matched against
        mechanism (Mo, 2026-12-17), no domain filter, no auto-populated query."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"patterns": []})
        query = request.args.get("q", "")
        with lock:
            store = run_registry.get_store(run_id)
            patterns = rank_patterns_by_mechanism(store, query)
        return jsonify({"patterns": patterns})

    @app.get("/api/runs/<run_id>/rd/filter")
    def run_rd_filter_route(run_id):
        """Free: filter chips - task_type/goal/change_kind, exact-match, no threshold
        (zenos.recommend.scope.filter_patterns_by_facet, Mo, 2026-12-17)."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"pattern_ids": []})
        facet, value = request.args.get("facet", ""), request.args.get("value", "")
        if not facet or not value:
            return jsonify({"pattern_ids": []})
        with lock:
            store = run_registry.get_store(run_id)
            try:
                pattern_ids = filter_patterns_by_facet(store, facet, value)
            except ValueError:
                return jsonify({"error": f"unknown facet {facet!r}"}), 400
        return jsonify({"pattern_ids": pattern_ids})

    @app.get("/api/runs/<run_id>/rd/pattern/<pattern_id>")
    def run_rd_pattern_detail_route(run_id, pattern_id):
        """Free: one pattern's own full card fields (problem_kind/mechanism/approach/outcome/
        source_kind/contributors/version), the graph-focus lookup (Mo, 2026-12-17: now also
        works for a C1 Pattern node, not just Task/PR)."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph" or public_store is None:
            return jsonify({"error": "unknown run"}), 404
        with lock:
            store = run_registry.get_store(run_id)
            detail = rd_patterns.pattern_detail(store, pattern_id)
        if detail is None:
            return jsonify({"error": "unknown pattern"}), 404
        return jsonify(detail)

    @app.post("/api/runs/<run_id>/rd/accept")
    def run_rd_accept_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph" or public_store is None:
            return jsonify({"error": "accept needs a graph run and a public store"}), 400
        data = request.get_json(force=True)
        actor = data.get("actor", "manager")
        with lock:
            store = run_registry.get_store(run_id)
            result = rd_patterns.accept_pattern(store, public_store, data["pattern"], actor=actor)
        return jsonify(result)

    @app.post("/api/runs/<run_id>/rd/reject")
    def run_rd_reject_route(run_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True)
        with lock:
            store = run_registry.get_store(run_id)
            rd_patterns.reject_pattern(store, data["pattern_id"], actor=data.get("actor", "manager"))
        return jsonify({"ok": True})

    def _rd_experiments_log_path():
        return config.get("haiku_log_path") or (str(Path(config["private"]).with_suffix("")) +
                                                ".rd_experiment_calls.jsonl" if config.get("private") else None)

    def _rd_experiments_store_path(run):
        return run.get("path") or config.get("private")

    @app.get("/api/runs/<run_id>/rd/experiments")
    def run_rd_experiments_route(run_id):
        """Free: reads EXISTING Experiment proposals for this run - never regenerated on a page
        load (Mo, 2026-12-04's R&D redesign). ?status=proposed|accepted|rejected|superseded to
        filter."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"experiments": []})
        status = request.args.get("status")
        with lock:
            store = run_registry.get_store(run_id)
            experiments = rd_patterns.list_experiments(store, public_store, status=status)
        return jsonify({"experiments": experiments})

    @app.get("/api/runs/<run_id>/rd/experiments/<experiment_id>/evidence")
    def run_rd_experiment_evidence_route(run_id, experiment_id):
        """Free: the full evidence list for one experiment (the "show all" beyond the top-3
        preview list_experiments already returns)."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph" or public_store is None:
            return jsonify({"evidence": []})
        with lock:
            store = run_registry.get_store(run_id)
            evidence = rd_patterns.experiment_evidence(store, public_store, experiment_id)
        return jsonify({"evidence": evidence})

    @app.post("/api/runs/<run_id>/rd/experiments/refresh/estimate")
    def run_rd_experiments_refresh_estimate_route(run_id):
        """Free: runs the free matching/clustering pipeline and prices the paid card-generation
        step it would need - shown before the actual (paid) refresh, same estimate-then-go
        pattern as everywhere else Haiku is called live."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph" or public_store is None:
            return jsonify({"themes": 0, "per_call_cost_usd": 0.0, "total_cost_usd": 0.0})
        with lock:
            store = run_registry.get_store(run_id)
            candidates = rd_patterns.rank_experiment_candidates(store, public_store)
            themes = rd_patterns.cluster_into_themes(candidates)
        return jsonify(rd_patterns.estimate_experiment_cards_cost(themes))

    @app.post("/api/runs/<run_id>/rd/experiments/refresh")
    def run_rd_experiments_refresh_route(run_id):
        """The explicit, paid regeneration behind the R&D view's "Refresh" button: one logged
        Haiku call per theme, capped at $0.05 total by default. Prior "proposed" experiments are
        marked "superseded" first."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph" or public_store is None:
            return jsonify({"error": "refresh needs a graph run and a public store"}), 400
        data = request.get_json(force=True) if request.data else {}
        cap_usd = data.get("cap_usd", 0.05)
        actor = data.get("actor", "manager")
        with lock:
            store = run_registry.get_store(run_id)
            result = rd_patterns.refresh_experiments(store, public_store, log_path=_rd_experiments_log_path(),
                                                      cap_usd=cap_usd, actor=actor)
        return jsonify(result)

    @app.post("/api/runs/<run_id>/rd/experiments/<experiment_id>/prepare")
    def run_rd_experiment_prepare_route(run_id, experiment_id):
        """Free: "Prepare experiment" - a graph copy, an Objective node (optional parent KPI),
        and a ready agent prompt. Running the experiment is a separate, later, paid step."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True) if request.data else {}
        with lock:
            store = run_registry.get_store(run_id)
            result = rd_patterns.prepare_experiment(store, _rd_experiments_store_path(run), experiment_id,
                                                     kpi_id=data.get("kpi_id"), actor=data.get("actor", "manager"))
        if result is None:
            return jsonify({"error": "unknown experiment"}), 404
        return jsonify(result)

    @app.post("/api/runs/<run_id>/rd/experiments/<experiment_id>/accept")
    def run_rd_experiment_accept_route(run_id, experiment_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True) if request.data else {}
        with lock:
            store = run_registry.get_store(run_id)
            ok = rd_patterns.accept_experiment(store, experiment_id, actor=data.get("actor", "manager"))
        if not ok:
            return jsonify({"error": "unknown experiment"}), 404
        return jsonify({"ok": True})

    @app.post("/api/runs/<run_id>/rd/experiments/<experiment_id>/reject")
    def run_rd_experiment_reject_route(run_id, experiment_id):
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True) if request.data else {}
        with lock:
            store = run_registry.get_store(run_id)
            ok = rd_patterns.reject_experiment(store, experiment_id, actor=data.get("actor", "manager"))
        if not ok:
            return jsonify({"error": "unknown experiment"}), 404
        return jsonify({"ok": True})

    @app.post("/api/runs/<run_id>/rd/experiment_from_pattern")
    def run_rd_experiment_from_pattern_route(run_id):
        """Free: one R&D-view suggestion becomes an Experiment proposal, with the task of ours it
        was suggested for and the files to try it in (rd_adopt.experiment_from_pattern)."""
        from zenos.manage import rd_adopt
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True)
        if not (data.get("pattern") or {}).get("id"):
            return jsonify({"error": "pattern is required"}), 400
        try:
            with lock:
                store = run_registry.get_store(run_id)
                exp_id = rd_adopt.experiment_from_pattern(store, store, data["pattern"], actor=data.get("actor", "manager"))
                body = json.loads(store.get_node(exp_id)["body"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"experiment_id": exp_id, "areas_files": body.get("areas_files") or [],
                        "matched_task": body.get("matched_task")})

    @app.post("/api/runs/<run_id>/rd/decide")
    def run_rd_decide_route(run_id):
        """A person's decision on one R&D suggestion (Mo, 2026-12-27): accept (it becomes a Skill on
        the files named, or the ones it was suggested for), reject (not suggested again), or
        experiment (a temporary graph, a copy of ours with the suggestion in it, and a ready prompt
        for agents to try it there; nothing changes for our agents)."""
        from zenos.manage import rd_adopt
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True)
        pattern, answer, by = data.get("pattern") or {}, data.get("answer"), data.get("by")
        if not pattern.get("id") or answer not in ("accept", "reject", "experiment") or not by:
            return jsonify({"error": "pattern, answer (accept, reject or experiment) and by are required"}), 400
        try:
            with lock:
                store = run_registry.get_store(run_id)
                if answer == "accept":
                    result = rd_adopt.accept_now(store, pattern, actor=by, files=data.get("files") or None)
                elif answer == "reject":
                    rd_adopt.reject_now(store, pattern["id"], actor=by)
                    result = {"ok": True}
                else:
                    result = rd_adopt.start_experiment(store, _rd_experiments_store_path(run), pattern, actor=by,
                                                       files=data.get("files") or None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.get("/api/runs/<run_id>/rd/trying")
    def run_rd_trying_route(run_id):
        """The experiments being tried: their temporary graph, prompt and files, waiting for R&D."""
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"experiments": []})
        with lock:
            store = run_registry.get_store(run_id)
            rows = store.con.execute("SELECT id, title, body FROM nodes WHERE type = 'Experiment' "
                                     "AND json_extract_string(body, '$.stage') = 'trying'").fetchall()
        out = []
        for exp_id, title, body_s in rows:
            body = json.loads(body_s or "{}")
            out.append({"id": exp_id, "name": body.get("name") or title, "pattern_id": body.get("pattern_id"),
                        "agent_prompt": body.get("agent_prompt"), "graph_copy_path": body.get("graph_copy_path"),
                        "files": body.get("trial_files") or []})
        return jsonify({"experiments": out})

    @app.post("/api/runs/<run_id>/rd/experiments/<experiment_id>/finish")
    def run_rd_experiment_finish_route(run_id, experiment_id):
        """A person's decision after an experiment: accept brings only what the experiment added
        into our graph and adopts the suggestion as a Skill; reject deletes the temporary graph."""
        from zenos.manage import rd_adopt
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True)
        if data.get("answer") not in ("accept", "reject") or not data.get("by"):
            return jsonify({"error": "answer (accept or reject) and by are required"}), 400
        try:
            with lock:
                store = run_registry.get_store(run_id)
                result = rd_adopt.finish_experiment(store, experiment_id, data["answer"], actor=data["by"],
                                                    files=data.get("files") or None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.post("/api/runs/<run_id>/rd/adopt")
    def run_rd_adopt_route(run_id):
        """A person's step, only for an accepted experiment: its public pattern becomes a Skill of
        this graph, applied to the files named, with its provenance (rd_adopt.adopt)."""
        from zenos.manage import rd_adopt
        run = run_registry.run_config(run_id)
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "unknown graph run"}), 400
        data = request.get_json(force=True)
        if not data.get("experiment_id") or not data.get("by"):
            return jsonify({"error": "experiment_id and by (who adopts it) are required"}), 400
        try:
            with lock:
                store = run_registry.get_store(run_id)
                skill = rd_adopt.adopt(store, store, data["experiment_id"], actor=data["by"],
                                       files=data.get("files") or [], text=data.get("text") or None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"skill": skill})

    @app.post("/api/chat/estimate")
    def chat_estimate_route():
        data = request.get_json(force=True)
        run = run_registry.run_config(data.get("run_id", ""))
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "chat needs a graph run"}), 400
        question = data.get("question", "")
        with lock:
            store = run_registry.get_store(data["run_id"])
            finished = dashboard_data.read_finished_tasks(run.get("path")) if run.get("path") else None
            context = dashboard_data.chat_summary_context(store, _run_claude_home(run),
                                                           finished_tasks=finished, question=question,
                                                           public_store=public_store)
        grounding_text = chat.assemble_grounding(context)
        return jsonify(chat.estimate_chat_cost(question, grounding_text))

    @app.post("/api/chat/ask")
    def chat_ask_route():
        """One live claude-haiku-5-5 call, capped at $0.01/question (refused server-side if the
        estimate exceeds the cap, before any call is made), logged to its own jsonl next to the
        other Haiku call logs."""
        data = request.get_json(force=True)
        run = run_registry.run_config(data.get("run_id", ""))
        if run is None or run["kind"] != "graph":
            return jsonify({"error": "chat needs a graph run"}), 400
        question = data.get("question", "")
        with lock:
            store = run_registry.get_store(data["run_id"])
            finished = dashboard_data.read_finished_tasks(run.get("path")) if run.get("path") else None
            context = dashboard_data.chat_summary_context(store, _run_claude_home(run),
                                                           finished_tasks=finished, question=question,
                                                           public_store=public_store)
        log_path = config.get("haiku_log_path") or (str(Path(config["private"]).with_suffix("")) +
                                                     ".chat_calls.jsonl" if config.get("private") else None)
        result = chat.ask_progress(question, context, log_path=log_path)
        return jsonify(result)

    @app.post("/repos")
    def add_repo_route():
        """zenos.connect.bootstrap's live alternative to restarting the server when `zenos init`
        connects a new repo on a machine that already has one running (Mo, 2026-12-06): updates
        this already-running process's own config["repos"] in memory (the caller is responsible
        for persisting it to config.json, for a future restart to pick up - see bootstrap.py),
        then imports the repo's code structure and docs. The walk/parse runs on this request's
        own thread, unlocked - only the brief store writes (clearing any earlier import of this
        same repo, then the two final inserts inside import_repo/import_docs) take `lock`, so a
        concurrent session in another repo is never blocked for the whole import, only for each
        of those moments. Clearing first matters even on a repo's first-ever registration here:
        `zenos init` reconnecting the same repo (no code change needed, just re-run) must update
        in place, not double every node - no PRIMARY KEY is declared on nodes (Store.delete_repo's
        own docstring)."""
        data = request.get_json(force=True)
        name, path = data["name"], data["path"]
        if config.get("repo_sources"):  # a company server reads only its own copies
            return jsonify({"error": "this server keeps its own copies of the team's repos; "
                                     "its administrator adds a repo in its settings"}), 409
        config["repos"][name] = path
        config_path = app.extensions.get("zenos_config_path")
        if config_path:
            try:
                Path(config_path).write_text(json.dumps(config, indent=2))
            except OSError as exc:
                app.logger.warning("could not persist registered repo %s: %s", name, exc)
        return jsonify(index_repo(name, path))

    def index_repo(name: str, path: str) -> dict:
        """Reads one repo's code and documents into the graph again (the old import is replaced)."""
        with lock:
            private_store.delete_repo(name)
        code_counts = import_code(path, private_store, name, lock=lock)
        doc_counts = import_docs(path, private_store, name, lock=lock)
        remotes = remote_repo_keys({name: path})
        with lock:  # this repo's own public patterns drop out of every suggestion from here on
            private_store.own_repo_names |= remotes
            invalidate_pattern_embedding_cache(private_store)
            modules = [r[0].split(":", 1)[1] for r in private_store.con.execute(
                "SELECT id FROM nodes WHERE type = 'CodeEntity' AND starts_with(id, ?) "
                "AND json_extract_string(body, '$.kind') = 'module' ORDER BY id LIMIT 200", [name + ":"]).fetchall()]
        return {"name": name, "code": code_counts, "docs": doc_counts, "files": modules}

    app.extensions["zenos_index_repo"] = index_repo

    @app.post("/api/team/backup")
    def team_backup_route():
        """The team administrator's backup now (members.install checks the token)."""
        from zenos.store import backup
        root = config.get("backup_dir") or os.environ.get("ZENOS_BACKUP_DIR")
        if not members.required(config) or not root:
            return jsonify({"error": "backups need a company server with ZENOS_BACKUP_DIR set"}), 400
        with lock:
            path = backup.backup(private_store, root, int(os.environ.get("ZENOS_BACKUP_KEEP", "14")))
        return jsonify({"status": "backed_up", "backup": path.name})

    @app.post("/repos/<name>/cards")
    def repo_cards_route(name):
        """Haiku cards for one repo, paid - never on zenos's own key. api_key must be in the
        request body (the caller's own, e.g. from the user's own ANTHROPIC_API_KEY - zenos init
        shows the free cost_estimate and asks before ever calling this); refused otherwise.
        hard_stop (default $0.50) is checked against the real pre-send estimate before anything
        is submitted, same as zenos.build.run_cards' own CLI. Only the item lookup and the final
        card write take `lock` - the submit/wait/collect calls to Anthropic, the slow part, do
        not, so another session's own store writes are never blocked by this."""
        from zenos.build.haiku_cards import docs_prompt, files_prompt
        from zenos.build.run_cards import code_items, document_items, run_part

        data = request.get_json(force=True)
        api_key = data.get("api_key")
        if not api_key:
            return jsonify({"error": "api_key is required - zenos never uses its own key for this"}), 400
        repo_path = config["repos"].get(name)
        if not repo_path:
            return jsonify({"error": f"repo {name!r} is not connected"}), 404
        hard_stop = data.get("hard_stop", 0.50)

        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        log_path = f"{config.get('private') or 'private'}.haiku_calls.jsonl"  # same convention as run_cards' CLI

        with lock:
            code = code_items(private_store, {name: repo_path})
            docs = document_items(private_store, repo=name)
        code_result = run_part(client, private_store, code, files_prompt(private_store), "codefiles", log_path,
                               0.0, hard_stop, lock=lock)
        docs_result = run_part(client, private_store, docs, docs_prompt(private_store), "docsections", log_path,
                               code_result["real_cost"], hard_stop, lock=lock)
        return jsonify({"code": code_result, "docs": docs_result,
                        "real_cost": code_result["real_cost"] + docs_result["real_cost"]})

    @app.post("/import_doc")
    def import_doc_route():
        """Build a private graph from a document, using a graph supplied by a client-side agent
        or the AI provider configured for this private server."""
        data = request.get_json(force=True)
        filename = str(data.get("filename") or "document.md")
        content = data.get("content")
        if data.get("content_base64") is not None:
            try:
                raw = base64.b64decode(data["content_base64"], validate=True)
            except (ValueError, TypeError):
                return jsonify({"error": "document upload is not valid base64"}), 400
            if len(raw) > 5 * 1024 * 1024:
                return jsonify({"error": "document upload exceeds the 5 MB limit"}), 413
            try:
                content = document_text(filename, raw)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        if content is None and data.get("path"):
            # Compatibility for existing clients that can share the server filesystem.
            path = Path(data["path"])
            if not path.is_file():
                return jsonify({"error": "document is not readable by the private server"}), 400
            filename, content = path.name, document_text(path.name, path.read_bytes())
        if not isinstance(content, str) or not content.strip():
            return jsonify({"error": "document content is empty or missing"}), 400
        source_ref = str(data.get("source_ref") or data.get("path") or filename)
        if data.get("provider") == "none":  # free: the sections as they are, no model call
            with lock:
                _delete_earlier_import(private_store, source_ref)
                stored = import_doc_text(filename, content, private_store, import_id=source_ref,
                                         file_ref=source_ref)
            return jsonify({"documents": len(stored["ids"]), "Document": len(stored["ids"])})
        settings = dict(config.get("import_ai") or {})
        if config.get("private"):
            settings.setdefault("log_path", config["private"] + ".haiku_calls.jsonl")
        requested_provider = data.get("provider")
        if requested_provider == "server":
            requested_provider = None
        settings["provider"] = requested_provider or os.environ.get("ZENOS_IMPORT_PROVIDER") or settings.get("provider") or ""
        # A browser-supplied key is used only for this request and is never logged or persisted.
        if isinstance(data.get("api_key"), str):
            settings["api_key"] = data["api_key"]
        if data.get("estimate_only"):
            estimate = estimate_import(filename, content, settings["provider"], settings.get("model"))
            return jsonify({**estimate, "text": estimate_text(estimate)})
        if data.get("graph") is None:
            try:
                graph = generate_graph(filename, content, settings)
            except (ValueError, RuntimeError, OSError) as exc:
                return jsonify({"error": str(exc)}), 400
        else:
            try:
                graph = validate_import_graph(data["graph"], filename, content)
            except (ValueError, TypeError) as exc:
                return jsonify({"error": str(exc)}), 400
        try:
            with lock:
                result = store_graph(private_store, filename, content, graph, source_ref)
        except (ValueError, RuntimeError) as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.get("/api/import/settings")
    def import_settings_route():
        settings = config.get("import_ai") or {}
        provider = os.environ.get("ZENOS_IMPORT_PROVIDER") or settings.get("provider") or ""
        return jsonify({"provider": provider, "model": settings.get("model") or "",
                        "configured": bool(provider)})

    @app.post("/export")
    def export_route():
        """`zenos export`, on demand (Mo, 2026-12-06) - the same export every session end
        already triggers automatically (/checkpoint/auto, reason "session end"). zns_dir
        defaults to config["zns_dir"] (set by zenos.connect.bootstrap on a workspace's local
        server); the request body may override it."""
        data = request.get_json(force=True) if request.data else {}
        zns_dir = data.get("zns_dir") or config.get("zns_dir")
        if not zns_dir:
            return jsonify({"error": "no zns_dir configured for this server"}), 400
        with lock:
            result = export_zns(private_store, zns_dir)
        return jsonify(result)

    @app.get("/privacy_dictionary")
    def privacy_dictionary_route():
        """`zenos push`'s own client-side privacy check dictionary (Mo, 2026-12-06): this
        organisation's own repo names plus every CodeEntity/Document title (file paths,
        function/class/method names - import_repo/import_docs's own title convention) - never
        leaves this server except into this one check, run locally before any preview is shown;
        the public service only ever receives whatever terms zenos push already decided to send
        along with one push request, to repeat the same check, never a standing copy of this.

        Dropped before returning (Mo, 2026-12-07, found via a free check on ~50 real sessions):
        any bare term that's also common across the public graph's own titles ("client",
        "settings", "utils", "README" and the like) - zenos.public.privacy.
        filter_common_dictionary_terms, only when a public store is configured for this server;
        real identifiers are kept regardless."""
        return jsonify({"terms": _privacy_terms()})

    def _privacy_terms() -> list:
        from zenos.public.privacy import private_names
        with lock:
            terms = private_names(private_store, config)  # every name in the private graph, any node type
        if public_store is not None:
            from zenos.public.privacy import filter_common_dictionary_terms
            terms = filter_common_dictionary_terms(terms, public_store)
        return terms

    def _lead_back(text: str):
        from zenos.public.privacy import lead_back
        try:
            return lead_back(text, private_store)
        except Exception:  # no embedding model here: the name checks still run
            return None

    def _lesson_model():
        from zenos.recommend.scope import _embed_model
        try:
            return _embed_model()
        except Exception:  # no embedding model here: no links shown, the name checks still run
            return None

    def _known_areas():
        from zenos.share import area_list
        return area_list.ids(private_store)

    @app.get("/api/lessons/to_write")
    def lessons_to_write_route():
        """Free: what this organisation learned that may become a lesson for the public graph
        (approved skills and rules, notes confirmed by tests or a person), and how to write one."""
        from zenos.manage import lesson_suggest
        model = _lesson_model()
        with lock:
            return jsonify(lesson_suggest.to_write(private_store, model=model))

    @app.post("/api/lessons/written")
    def lessons_written_route():
        """The user's AI's general lessons: each one that passes the scan becomes a proposal.
        Nothing leaves: the person sees each one whole and agrees, edits or drops it."""
        from zenos.manage import lesson_suggest
        from zenos.public import skill_share
        data = request.get_json(force=True)
        if not isinstance(data.get("items"), list) or not data.get("by"):
            return jsonify({"error": "items (a list) and by are required"}), 400
        terms, areas, model = _privacy_terms(), _known_areas(), _lesson_model()
        with lock:
            return jsonify(lesson_suggest.save_written(
                private_store, data["items"], terms, skill_share.names(config), str(data["by"]),
                lead=_lead_back, known_areas=areas, model=model))

    @app.get("/api/lessons/review")
    def lessons_review_route():
        """Free: the proposals waiting for the person, exactly as they would be published, with what
        each would connect to in the public graph."""
        from zenos.manage import lesson_suggest
        model = _lesson_model()
        with lock:
            return jsonify({"lessons": lesson_suggest.to_review(private_store, model=model)})

    @app.get("/api/publish/list")
    def publish_list_route():
        """Free: everything that could go to the public graph, in one list, by state (waiting for
        the user's AI, proposed, agreed, published, dropped), and the dictionary the public service
        repeats its privacy scan with."""
        from zenos.manage import lesson_suggest
        from zenos.public import skill_share
        model, terms = _lesson_model(), _privacy_terms()
        with lock:
            found = lesson_suggest.listing(private_store, model=model)
        own = skill_share.names(config)
        return jsonify({**found, "dictionary": skill_share.push_dictionary(terms, own), "own_names": own})

    @app.post("/api/lessons/published")
    def lessons_published_route():
        """A person's step, after the public service took an agreed lesson: its public id."""
        from zenos.manage import lesson_suggest
        data = request.get_json(force=True)
        if not data.get("id") or not data.get("public_id") or not data.get("by"):
            return jsonify({"error": "id, public_id and by are required"}), 400
        try:
            with lock:
                found = lesson_suggest.record_published(private_store, data["id"], str(data["public_id"]),
                                                        str(data["by"]))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"proposal": found})

    @app.post("/api/lessons/decide")
    def lessons_decide_route():
        """A person's step: agree (as shown, or as the person edited it) or drop a proposed lesson."""
        from zenos.manage import lesson_suggest
        from zenos.public import skill_share
        data = request.get_json(force=True)
        if not data.get("id") or not data.get("by") or data.get("answer") not in ("agree", "drop"):
            return jsonify({"error": "id, by and answer (agree or drop) are required"}), 400
        terms, areas = _privacy_terms(), _known_areas()
        try:
            with lock:
                found = lesson_suggest.decide(
                    private_store, data["id"], data["answer"], str(data["by"]), lesson=data.get("lesson"),
                    dictionary=terms, own_names=skill_share.names(config), lead=_lead_back,
                    known_areas=areas, reason=data.get("reason"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"proposal": found})

    @app.get("/generate_pattern")
    def generate_pattern_route():
        """`zenos push`'s free (no model call) pattern generation, server-side because it needs
        this store open - zenos.public.pattern.generate_pattern is the whole implementation,
        this just exposes it. Also returns the free cost estimate for the optional LLM-assisted
        description (zenos push adds that itself, client-side, on the user's own key - see
        zenos.public.pattern.add_llm_description)."""
        from zenos.public.pattern import estimate_pattern_llm_cost, generate_pattern

        path_id = request.args.get("path_id")
        task_id = request.args.get("task_id")
        if not path_id:
            return jsonify({"error": "path_id is required"}), 400
        try:
            with lock:
                pattern = generate_pattern(private_store, path_id, task_id)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"pattern": pattern, "llm_estimate": estimate_pattern_llm_cost(pattern)})

    @app.get("/healthz")
    def healthz():
        """ready: false until the embed model backing build_scope has actually loaded - a caller
        (ZenosServer's own startup, or anything else that wants to avoid the first /prompt call
        paying a cold-load cost past its own HTTP timeout) waits on this before sending traffic
        (Mo, 2026-12-02)."""
        return jsonify({"ok": True, "ready": embed_model_ready()})

    @app.get("/")
    def dashboard_index():
        return send_from_directory(_STATIC_DIR, "index.html")

    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()

    config = load_server_config(args.config)
    private_store = Store.open(config["private"], scope="private")
    public_store = Store.open(config["public"], scope="public", read_only=True) if config.get("public") else None
    app = create_app(config, private_store, public_store)
    app.extensions["zenos_config_path"] = str(Path(args.config).resolve())
    # Off its own thread so startup (and a caller like zenos.connect.bootstrap polling /healthz)
    # isn't blocked on it - but it still starts here, not only in the demo harness's own
    # ZenosServer, so a real zenos-init'd server doesn't repeat the cold-load-inside-a-live-
    # /prompt-call timeout this was first fixed for (Mo, 2026-12-02).
    threading.Thread(target=warm_embed_model, daemon=True).start()
    interval = max(30, int(config.get("public_search_interval_seconds", 60)))
    threading.Thread(target=_public_search_loop,
                     args=(private_store, app.extensions["zenos_store_lock"], config, interval, app),
                     daemon=True).start()
    lock = app.extensions["zenos_store_lock"]
    if members.required(config):
        import logging
        app.logger.setLevel(logging.INFO)  # a company server's log shows pulls and backups
    if config.get("repo_sources"):
        from zenos.connect import repo_sync
        repo_sync.start(config, private_store, lock, app.extensions["zenos_index_repo"],
                        log=lambda r: (app.logger.info if r.get("ok") else app.logger.warning)(
                            json.dumps({"event": "repo_sync", **r})))
    if members.required(config):
        from zenos.store import backup
        backup.start_schedule(private_store, lock, app.logger)
    try:
        if members.required(config):  # a company server, reached by the team through a proxy
            from waitress import serve
            from werkzeug.middleware.proxy_fix import ProxyFix
            app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
            serve(app, host=args.host, port=args.port, threads=max(4, int(os.environ.get("ZENOS_HTTP_THREADS", "16"))),
                  channel_timeout=int(os.environ.get("ZENOS_HTTP_TIMEOUT", "900")), _quiet=True)
        else:
            app.run(host=args.host, port=args.port, threaded=True)
    finally:
        app.extensions["zenos_run_registry"].close()
        private_store.close()
        if public_store:
            public_store.close()


if __name__ == "__main__":
    main()
