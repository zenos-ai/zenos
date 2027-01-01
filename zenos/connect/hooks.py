"""zenos.connect.hooks - Claude Code hook entry points. Ported from orggraph 0.2.0's hooks.py, changed in one way: every hook here is an HTTP
client of zenos.connect.server, never opening the DuckDB store directly (DuckDB allows one writer
process, and agents run in parallel in the demo - orggraph's own hooks called its sqlite work.db
directly, which is fine for sqlite but not for our one-writer DuckDB store).

Each function reads the hook's JSON on stdin (via run()) and answers on stdout - same contract
Claude Code expects from orggraph. "A hook must never break the developer's session" (orggraph's
own rule): run() catches anything and only logs to stderr.
"""
from __future__ import annotations

import json
from typing import Optional
import os
import re
import sys
import time

from zenos.connect import client
from zenos.connect import config as config_mod
from zenos.connect import guard
from zenos.connect import person
from zenos.connect import tool_detect
from zenos.work import git_changes, hints, trail


def _out(event: str, context=None, extra=None, original_result=None):
    """Emit the host-specific hook response while keeping hook handlers shared.

    Antigravity's native hook protocol differs from Claude Code's: context is injected as
    trajectory steps, tool denials use top-level decision/reason, and Stop continues with a
    reason. PostToolUse context is appended to the tool result so its original output survives.
    """
    tool = os.environ.get("ZENOS_TOOL", "claude_code")
    if tool == "antigravity":
        payload = {}
        if context and event in ("SessionStart", "UserPromptSubmit"):
            payload["injectSteps"] = [{"systemMessage": {"systemMessage": context}}]
        elif context and event == "PostToolUse":
            prior = original_result or ""
            payload["overwriteResult"] = (prior + "\n\n" + context).strip()
        if extra:
            decision = extra.get("hookSpecificOutput", {})
            if decision.get("permissionDecision") == "deny":
                payload.update({"decision": "deny",
                                "reason": decision.get("permissionDecisionReason", "")})
            elif event == "Stop" and extra.get("decision") == "block":
                payload.update({"decision": "continue", "reason": extra.get("reason", "")})
        if payload:
            sys.stdout.write(json.dumps(payload))
        return
    payload = {}
    if context:
        payload["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if extra:
        payload.update(extra)
    if payload:
        sys.stdout.write(json.dumps(payload))


HOOK_ERROR_LOG = os.path.join(".zenos", "hook_errors.jsonl")


def _log_hook_failure(workspace: str, event: str, path: str, error: str):
    """Appends one line to <workspace>/.zenos/hook_errors.jsonl - the only record of a failed
    hook call that survives (Claude Code does not surface a hook's own stderr in its own JSON
    result; confirmed empirically - a real hook timeout left that field empty). sync_workspace's
    own git clean wipes this file at the start of each new session (it is untracked, not
    excluded), so whatever has accumulated here by the time a session ends is that session's
    own failures, no delta-tracking needed (Mo, 2026-12-02)."""
    from zenos.store.schema import now

    try:
        log_path = os.path.join(workspace, HOOK_ERROR_LOG)
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a") as f:
            f.write(json.dumps({"time": str(now()), "event": event, "path": path, "error": error}) + "\n")
    except OSError:
        pass  # logging the failure must not itself raise


def _post(url: str, path: str, body: dict, config: dict, event: str, timeout: int = 10):
    try:
        return client.post(url, path, body, config, timeout=timeout)
    except ConnectionError as exc:
        sys.stderr.write(f"zenos hook: server request to {path} failed: {exc}\n")
        workspace = config.get("workspace")
        if workspace:
            _log_hook_failure(workspace, event, path, str(exc))
        return None


def _session_record(config: dict, session_id: str) -> str:
    return os.path.join(config["workspace"], ".zenos", "sessions", re.sub(r"[^A-Za-z0-9_.-]", "_", session_id) + ".json")


def _remember(config: dict, session_id: str, **values):
    """Adds values to this session's start record."""
    path = _session_record(config, session_id)
    try:
        with open(path) as f:
            record = json.load(f)
        record.update(values)
        with open(path, "w") as f:
            json.dump(record, f)
    except (OSError, ValueError):
        pass


def _remember_start(config: dict, session_id: str, base_commits: dict):
    """Keep where this session started beside the real files, once per session."""
    path = _session_record(config, session_id)
    if not session_id or os.path.exists(path):
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ignore = os.path.join(config["workspace"], ".zenos", ".gitignore")
        if not os.path.exists(ignore):
            with open(ignore, "w") as f:
                f.write("*\n")
        with open(path, "w") as f:
            json.dump({"base_commits": base_commits, "started": time.time()}, f)
    except OSError:
        pass


def _local_changes(config: dict, session_id: str):
    """What this session changed, read on the machine the files are on. The server may be in a
    container or on another host, where its own copy of the folder is not the one being edited
    (Mo, 2026-12-21). None when the session's start was never recorded: the server then falls
    back to its own copy, as before."""
    try:
        with open(_session_record(config, session_id)) as f:
            start = json.load(f)
    except (OSError, ValueError):
        return None
    git_repos = config_mod.repo_dirs(config)
    changes = git_changes.changes_since(git_repos, start.get("base_commits") or {})
    for name, folder in (config.get("repos") or {}).items():
        path = os.path.join(config["workspace"], folder)
        if name not in git_repos and os.path.isdir(path):
            changes += git_changes.recent_files(name, path, start.get("started") or 0)
    roots = {name: os.path.join(config["workspace"], folder) for name, folder in (config.get("repos") or {}).items()}
    return [c for c in changes if not _not_work(c["path"], roots.get(c["repo"]))]


# zenos's own files in a project: not the work an agent did.
_ZENOS_OWN_FILES = (".zenos/", ".zenos.json", ".claude/skills/zenos/", ".agents/skills/zenos/")
# Folders tools fill by themselves (caches, installed dependencies), across ecosystems. A project
# usually ignores them in git; when it does not, they are still not an agent's work.
_TOOL_FOLDERS = re.compile(r"(?:^|/)(?:__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.tox|\.venv|"
                           r"node_modules|\.next|\.nuxt|\.turbo|\.parcel-cache|\.gradle|\.dart_tool|"
                           r"\.stack-work)/")


def _not_work(path: str, root=None) -> bool:
    """zenos's own files, files in tool-made folders, and binary files (compiled output of any
    language: .pyc, .class, .o, ...): none of them is what an agent worked on."""
    if path.startswith(_ZENOS_OWN_FILES) or _TOOL_FOLDERS.search(path):
        return True
    if root:
        try:
            with open(os.path.join(root, path), "rb") as f:
                return b"\0" in f.read(8192)
        except OSError:
            return False  # deleted: still a change
    return False


def _local_diff(config: dict, session_id: str) -> str:
    try:
        with open(_session_record(config, session_id)) as f:
            base_commits = json.load(f).get("base_commits") or {}
    except (OSError, ValueError):
        return ""
    return git_changes.diff_text(config_mod.repo_dirs(config), base_commits)


def session_start(data: dict, config: dict, tool: str = "claude_code"):
    url = config_mod.server_url(config)
    repos = config_mod.repo_dirs(config)
    dev = git_changes.developer(repos, env_dev=config_mod.dev_override(config))
    base_commits = {name: git_changes.head_commit(path) for name, path in repos.items()}
    _remember_start(config, data.get("session_id", ""), base_commits)
    result = _post(url, "/session/start", {
        "session_id": data.get("session_id", ""), "dev": dev,
        # Without a task there is no lineage: nothing is handed to the next session and the
        # dashboard has no name to show (Mo, 2026-12-21). The project's own folder is one.
        "task": config.get("task") or os.path.basename(os.path.normpath(config["workspace"])),
        "workspace": config["workspace"], "base_commits": base_commits, "source": data.get("source"),
        "tool": tool_detect.TOOL_DISPLAY_NAMES.get(tool, tool),
        "context_profile": config.get("context_profile"),
        # set by `zenos team run` for its agents (PLAN.md section 17, step 1)
        "team_run": os.environ.get("ZENOS_TEAM_RUN") or None,
        "agent_name": os.environ.get("ZENOS_AGENT_NAME") or None,
    }, config, "SessionStart")
    if result and result.get("test_commands"):
        _remember(config, data.get("session_id", ""), test_commands=result["test_commands"])
    if result:
        context = result.get("context")
        if os.getenv("ZENOS_RD_TOKEN") or config.get("workspace"):
            from zenos.research.agent import briefing
            context = "\n".join(filter(None, [context, briefing(config)]))
        _out("SessionStart", context)
    if not os.environ.get("ZENOS_TEAM_RUN"):  # a run keeps one version from start to end
        try:  # the daily update check: returns at once, the update runs in the background
            from zenos.connect.update import maybe_auto_update
            maybe_auto_update()
        except Exception:
            pass


def prompt_submit(data: dict, config: dict, tool: str = "claude_code"):
    """A no-op on Grok Build (Mo, 2026-12-10): Grok's own UserPromptSubmit can only block, the
    reason is never added to the model's context - this hook's own additionalContext would be
    silently discarded there, so it skips the HTTP call entirely rather than spend it for
    nothing. AGENTS.md tells the agent to call the graph_lookup MCP tool itself instead
    (zenos.connect.adapters.grok_build's own job, not this one)."""
    if tool == "grok_build":
        return
    # Claude Code also sends its own background-task notices through this event. Nobody typed
    # them: they need no scope and must not be saved as the task's prompt (Mo, 2026-12-17).
    if (data.get("prompt") or "").lstrip().startswith(("<task-notification", "[SYSTEM NOTIFICATION")):
        return
    url = config_mod.server_url(config)
    result = _post(url, "/prompt", {"session_id": data.get("session_id", ""), "prompt": data.get("prompt", "")},
                   config, "UserPromptSubmit")
    if result:
        _out("UserPromptSubmit", result.get("text"))


def _local_trail(data: dict, config: dict, tool: str):
    """The session's reasoning trail from its own log, read here because the log is on this
    machine (zenos.work.trail). Only what was written since the last read is parsed; the state is
    kept with the session's start record. None when there is no log or nothing new in it."""
    session_id = data.get("session_id", "")
    record_path = _session_record(config, session_id)
    try:
        with open(record_path) as f:
            record = json.load(f)
    except (OSError, ValueError):
        return None
    log = data.get("transcript_path") or trail.find_log(tool, session_id, cwd=data.get("cwd") or config["workspace"])
    if not log or not os.path.exists(log):
        return None
    state = record.get("trail") or {}
    seen = len(state.get("events") or [])
    commands = [c.get("cmd") if isinstance(c, dict) else c for c in (config.get("test_commands") or {}).values()]
    commands += list((record.get("test_commands") or {}).values())
    try:
        disk = git_changes.snapshot(config_mod.repo_dirs(config))
    except Exception:
        disk = None  # not git checkouts: the command's words are the only guess left
    trail.update(state, log, config["workspace"], config.get("repos") or {}, cwd=data.get("cwd"),
                 test_commands=[c for c in commands if c], disk=disk)
    record["trail"] = state
    try:
        with open(record_path, "w") as f:
            json.dump(record, f)
    except OSError:
        pass
    if len(state["events"]) == seen and seen < trail.KEEP_EVENTS:
        return None
    return trail.summary(state["events"])


def auto_checkpoint(data: dict, config: dict, reason: str, changes=None, tool: str = "claude_code",
                    reasoning=None):
    url = config_mod.server_url(config)
    body = {"session_id": data.get("session_id", ""), "reason": reason,
            "transcript_path": data.get("transcript_path")}
    if changes is None:
        changes = _local_changes(config, body["session_id"])
    if changes is not None:
        body["changes"] = changes
    if reasoning is None:
        reasoning = _local_trail(data, config, tool)
    if reasoning:
        body["trail"] = reasoning
    _post(url, "/checkpoint/auto", body, config, "checkpoint:" + reason)


def stop(data: dict, config: dict, tool: str = "claude_code"):
    """Blocks the agent from finishing when its own diff misses a KPI/Objective it reaches
    (Mo, 2026-12-03). decision:"block" is a real, confirmed field on Stop's own output schema
    (checked against the installed CLI's own hook schema, which maps it internally to
    preventContinuation) - stronger than the softer additionalContext this module uses elsewhere,
    which the agent is free to ignore; a compliance miss should not be optional. check_compliance
    (server-side) only spends anything when the diff actually reaches a KPI/Objective, so a
    session whose diff touches nothing covered costs this hook nothing beyond the one HTTP call.

    On Grok Build (Mo, 2026-12-10): the compliance check still runs server-side (so the miss is
    on record), but decision:"block" is never emitted - Grok's own Stop hook is documented as
    block/log only there, with no confirmed way to turn a miss into a real continuation the way
    Claude Code's and Codex's own Stop hooks do; logged instead, same file a failed HTTP call
    already uses, so the miss is still visible somewhere."""
    url = config_mod.server_url(config)
    body = {"session_id": data.get("session_id", "")}
    changes = _local_changes(config, body["session_id"])
    if changes is not None:
        body["changes"] = changes
        body["diff"] = _local_diff(config, body["session_id"]) if changes else ""
    result = _post(url, "/compliance_check", body, config, "Stop")
    reasoning = _local_trail(data, config, tool)
    if changes or reasoning:
        # Every turn, not only at session end: a session left open would otherwise show no
        # checkpoint at all, and Antigravity has no session-end event (Mo, 2026-12-21). A turn
        # that only answered a question still has reasoning worth keeping (Mo, 2026-12-22).
        auto_checkpoint(data, config, "turn end", changes, tool=tool, reasoning=reasoning)
    if result is not None and not result.get("should_block") and tool != "grok_build":
        # team mode (PLAN.md section 16, part 5): a turn that used tools and wrote no board note
        # is asked once to publish one before it stops
        team = _post(url, "/team/turn_end", {"session_id": body["session_id"]}, config, "Stop")
        if team and team.get("text"):
            _out("Stop", extra={"decision": "block", "reason": team["text"]})
            return
    if result and result.get("should_block"):
        reason = "Compliance miss ({}): {}".format(
            ", ".join(result.get("kpi_ids") or []), result.get("reason") or "")
        if tool == "grok_build":
            workspace = config.get("workspace")
            if workspace:
                _log_hook_failure(workspace, "Stop", "/compliance_check", f"logged, not blocked on grok_build: {reason}")
        else:
            _out("Stop", extra={"decision": "block", "reason": reason})


# An agent may read the project's goals, but only a person sets them (Mo, 2026-12-22). This stops
# the zenos commands and the routes behind them; it is a guard rail, not access control.
# Commands only: an edit that merely contains these words (zenos's own code or docs) is fine.
_PERSON_ROUTES = (r"/api/(?:learn/(?:approve|drop|remove|setting)|labels/correct|notes/[^/\s]+/confirm|lessons/(?:decide|published)"
                  r"|(?:runs/[^/\s]+/)?rd/(?:adopt|accept|reject|decide|experiments/[^/\s]+/(?:accept|reject|prepare|finish)))\b")
_GOAL_WRITE = re.compile(r"\bzenos(?:\.__main__)?\s+(?:kpi|objective)\s+(?:add|withdraw)\b"
                         r"|/api/goals(?:/withdraw)?\b[^\n]*(?:-X\s*POST|--data|-d\s|--json|POST)"
                         r"|(?:-X\s*POST|--data|-d\s|--json)[^\n]*/api/goals"
                         r"|\bzenos(?:\.__main__)?\s+sketchpad\b[^\n]*\b(?:connect|create|accept|reject|archive|replicate|merge|share|moderate|reopen|fork|iterate|budget|objective)\b"
                         r"|/api/research/(?:delegate|review|create|archive|replicate|manage|offer)\b"
                         # team mode is a person's switch too (PLAN.md section 16, part 5)
                         r"|\bzenos(?:\.__main__)?\s+team\s+mode\s+(?:on|off)\b"
                         # and so is starting or stopping a paid team run (part 7)
                         r"|\bzenos(?:\.__main__)?\s+team\s+run\b[^\n]*--go\b"
                         r"|\bzenos(?:\.__main__)?\s+team\s+stop\b"
                         # the dashboard as the person (it carries the person's key: zenos.connect.person)
                         r"|\bzenos(?:\.__main__)?\s+dashboard\b"
                         # and the person's review of lessons for the public graph (step 7b)
                         r"|\bzenos(?:\.__main__)?\s+(?:suggest-lessons|publish)\b"
                         r"|/api/team-mode\b[^\n]*(?:-X\s*POST|--data|-d\s|--json|POST)"
                         r"|(?:-X\s*POST|--data|-d\s|--json)[^\n]*/api/team-mode"
                         # and so are turning notes into skills, publishing one, and R&D's decisions on a
                         # public pattern (PLAN.md section 17, step 7)
                         r"|\bzenos(?:\.__main__)?\s+push\b[^\n]*\s(?:skill|rule):"
                         r"|" + _PERSON_ROUTES + r"[^\n]*(?:-X\s*POST|--data|-d\s|--json|POST)"
                         r"|(?:-X\s*POST|--data|-d\s|--json)[^\n]*" + _PERSON_ROUTES)
_FILE_EDIT_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}


def _sets_goals(tool_input) -> bool:
    """Whether one of the commands in this tool call writes objectives or KPIs. Each command is
    checked on its own: a read of /api/goals next to an unrelated `docker compose up -d` is not a
    write (2026-12-22: the first version read the whole call as one line)."""
    texts = []

    def collect(value):
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
    collect(tool_input or {})
    return any(_GOAL_WRITE.search(part) for text in texts
               for part in re.split(r"\n|;|&&|\|\||\|", text))


def pre_tool_use(data: dict, config: dict):
    if person.touches_key(data.get("tool_input")):
        _out("PreToolUse", extra={"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "That folder holds the user's own key; agents never read or use it."}})
        return
    if data.get("tool_name") not in _FILE_EDIT_TOOLS and _sets_goals(data.get("tool_input")):
        _out("PreToolUse", extra={"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Only the user does this: objectives (and a company's KPIs), team mode and team "
                                        "runs, approving skills from notes, publishing, and R&D's decisions on "
                                        "public patterns, in a terminal or on the dashboard. Tell the user what "
                                        "you would do."}})
        return
    reason = guard.check(data.get("tool_name", ""), data.get("tool_input") or {}, config["workspace"], data.get("cwd"))
    if reason:
        _out("PreToolUse", extra={"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}})


_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$|^(?:\+\+\+|---) (?:[ab]/)?(\S+)", re.M)


def _touched_files(tool_name: str, tool_input, config: dict, cwd=None) -> tuple:
    """(["repo:path", ...], changed?) for the repo files a tool call works on, whatever the tool:
    a shell command (how Codex reads and edits) by its command lines, not the text fed into it;
    a patch by its file headers; a Codex exec script by the commands in it. An editor tool
    (Write, Edit, ...) is named by its own path elsewhere, and the text it writes is not read
    here. Only real files in the workspace's repos count (zenos.work.trail)."""
    if tool_name in _FILE_EDIT_TOOLS - {"apply_patch"} or not isinstance(tool_input, (dict, str)):
        return [], False
    if isinstance(tool_input, str):
        texts = [tool_input]
    else:
        texts = [v for k, v in tool_input.items() if k in ("command", "cmd", "input", "patch") and isinstance(v, str)]
        texts += [" ".join(v) for k, v in tool_input.items() if k in ("command", "cmd") and isinstance(v, list)]
    files = trail._Files(config.get("workspace", ""), config.get("repos") or {}, cwd)
    found, edited = [], False
    for text in texts:
        text = text[:20000]
        if "*** Begin Patch" in text or text.startswith(("--- ", "diff --git")):
            names = [files.name(a or b) for a, b in _PATCH_FILE.findall(text)]
            # a patch adding a file names one that does not exist yet: nothing earlier to tell
            names, changed = [n for n in names if n], True
        else:
            shell, _ = trail._split_heredocs(text)
            names, changed = files.in_text(shell), any(e["k"] == "edit" for e in trail.classify_command(text, files))
        for name in names:
            if name not in found:
                found.append(name)
        edited = edited or (changed and bool(names))
    return [name.replace("/", ":", 1) for name in found], edited


_READ_TOOLS = {"Read", "NotebookRead", "view_image"}
_SEARCH_TOOLS = {"Grep", "Glob", "LS", "grep_search", "file_search", "list_dir"}


def _test_ok(response) -> Optional[bool]:
    """Pass or fail of a test command from the tool's result (Claude Code: stdout/stderr/
    interrupted; others: text), with the runners' own counts and failure lines; None if unknown."""
    if response is None:
        return None
    if isinstance(response, dict):
        text = "\n".join(str(response.get(k) or "") for k in ("stdout", "stderr", "output", "content", "result"))
        code = next((response.get(k) for k in ("exit_code", "exitCode", "returnCode", "return_code")
                     if isinstance(response.get(k), int)), None)
        failed = bool(response.get("interrupted") or response.get("is_error")) or bool(code)
    else:
        text, failed = str(response), False
    if not text.strip() and not failed:
        return None
    ok, _ = trail._result(text[-20000:], failed)
    return ok


def _post_test_result(data: dict, config: dict) -> None:
    """A test run's pass/fail still reaches the server when this call is cut short: a finished
    part is decided by it (PLAN.md section 17, step 4)."""
    tool_input = data.get("tool_input") or {}
    file_ids, edited = _touched_files(data.get("tool_name", ""), tool_input, config, data.get("cwd"))
    step = _call_step(data.get("tool_name", ""), tool_input, config, data.get("cwd"), file_ids, edited)
    if "test" not in step.get("kinds", []):
        return
    step["test_ok"] = _test_ok(data.get("tool_response"))
    _post(config_mod.server_url(config), "/posttool", {"session_id": data.get("session_id", ""), "file_ids": file_ids,
          "edited": edited, "step": step, "tool_name": data.get("tool_name", "")}, config, "PostToolUse")


def _call_step(tool_name: str, tool_input, config: dict, cwd, file_ids: list, edited: bool) -> dict:
    """What a tool call did, for watching the "by the way" hints (PLAN.md section 14, part 4):
    its kinds (read, edit, search, test, run), the test command it ran, and whether it was
    looking for how to run the tests. Only these few words leave the machine, not the command."""
    files = [f.replace(":", "/", 1) for f in file_ids]
    if tool_name in _FILE_EDIT_TOOLS:
        return {"kinds": ["edit"], "test": None, "looks_for_tests": False}
    if tool_name in _READ_TOOLS:
        return {"kinds": ["read"], "test": None, "looks_for_tests": hints.looks_for_tests("read", "", files)}
    if tool_name in _SEARCH_TOOLS:
        text = " ".join(str(v) for k, v in (tool_input or {}).items() if k in ("pattern", "glob", "path", "query")) \
            if isinstance(tool_input, dict) else str(tool_input or "")
        return {"kinds": ["search"], "test": None, "looks_for_tests": hints.looks_for_tests("search", text, files)}
    texts = []
    if isinstance(tool_input, str):
        texts = [tool_input]
    elif isinstance(tool_input, dict):
        texts = [v for k, v in tool_input.items() if k in ("command", "cmd") and isinstance(v, str)]
        texts += [" ".join(v) for k, v in tool_input.items() if k in ("command", "cmd") and isinstance(v, list)]
    if not texts:
        return {"kinds": ["edit" if edited else "run"], "test": None, "looks_for_tests": False}
    where = trail._Files(config.get("workspace", ""), config.get("repos") or {}, cwd)
    kinds, test, looking = [], None, False
    for text in texts:
        for event in trail.classify_command(text[:20000], where):
            kinds.append(event["k"])
            if event["k"] == "test" and event.get("c") and not test:
                test = event["c"][:200]
            looking = looking or hints.looks_for_tests(event["k"], event.get("t", ""), event.get("f") or [])
    return {"kinds": list(dict.fromkeys(kinds)), "test": test, "looks_for_tests": looking and not test}


def _repo_relative_id(path, config: dict):
    """abs or workspace-relative file path -> "repo:relative/path", or None if it is not inside
    any of this workspace's own repo folders."""
    if not path:
        return None
    workspace = config.get("workspace", "")
    abs_path = path if os.path.isabs(path) else os.path.join(workspace, path)
    abs_path = os.path.realpath(abs_path)
    for name, folder in (config.get("repos") or {}).items():
        repo_root = os.path.realpath(os.path.join(workspace, folder))
        if abs_path == repo_root or abs_path.startswith(repo_root + os.sep):
            rel = os.path.relpath(abs_path, repo_root).replace(os.sep, "/")
            return f"{name}:{rel}"
    return None


def _transcript_latest_prompt_size(transcript_path) -> int:
    """The most recent assistant request's own prompt size (input + cache read + cache creation
    tokens) still in this transcript, read live mid-call instead of waiting for the call to
    finish (Mo, 2026-12-03): a PostToolUse hook has no usage figures of its own in its stdin
    payload, but it does get transcript_path, and the transcript is written incrementally as the
    session runs. A thin wrapper over zenos.meter.transcripts.latest_prompt_size (Mo, 2026-12-05):
    one implementation, since zenos.demo.runner's own end-of-call check needs the exact same
    per-request (never cumulative) read."""
    if not transcript_path:
        return 0
    from zenos.meter.transcripts import latest_prompt_size

    return latest_prompt_size(transcript_path)


def post_tool_use(data: dict, config: dict, tool: str = "claude_code"):
    """Delivers a KPI/Skill/Rule the moment the agent reads or edits a covered file, instead of
    waiting for the next prompt (Mo, 2026-12-02: a session that opens straight into a covered
    file with a prompt build_scope's own search does not match should not have to wait for a
    second prompt to see the KPI that applies to the file it is already looking at - PreToolUse/
    PostToolUse both support hookSpecificOutput.additionalContext on this Claude Code version,
    confirmed against the installed CLI's own hook-output schema; PostToolUse is used, not
    PreToolUse, so this fires on a real completed read/edit, never on a tool call that itself
    gets denied).

    Also the tier guard's own mid-call half (Mo, 2026-12-03): most over-tier requests turned out
    to happen WITHIN a call, not at the boundary between calls where the end-of-call check in
    zenos.demo.runner can see them (confirmed on the real item-3/base-run transcripts: for
    T11#0, 10-23 of every session's own over-tier requests were mid-call, only ever 1 at a
    boundary). continue:false + stopReason is a real, confirmed field on every hook's own output
    schema (checked against the installed CLI binary) that aborts the current turn immediately,
    classified as a pause (resumable), not an error - stronger than waiting for Stop, which only
    fires once the agent is already about to finish on its own. Checked before the KPI-delivery
    logic below and regardless of whether file_id resolves, so it still catches a Write/Edit/
    MultiEdit/Read whose own path falls outside every tracked repo.

    The tier guard stays Claude Code only for now (Mo, 2026-12-10, roadmap item 3):
    latest_prompt_size parses a Claude Code transcript's own JSONL shape specifically, so this
    is gated on tool == "claude_code" explicitly, not left to transcript_path happening to be
    falsy for everyone else - Codex's own payload is still unverified and might carry a
    transcript_path-shaped field of its own that this must not try to read as Claude Code's."""
    tier_guard_tokens = config.get("tier_guard_tokens")
    if tool != "claude_code" or os.environ.get("ZENOS_TEAM_RUN"):
        # Not in a team run (benchmark run, 2026-12-24): its launcher resumes the same session each
        # turn and caps every turn's cost itself, so the guard cut each later turn after a few
        # tool calls - many small paid turns, and the test results of those calls never sent.
        tier_guard_tokens = None
    if tier_guard_tokens and _transcript_latest_prompt_size(data.get("transcript_path")) >= tier_guard_tokens:
        url = config_mod.server_url(config)
        body = {"session_id": data.get("session_id", ""), "transcript_path": data.get("transcript_path")}
        changes = _local_changes(config, body["session_id"])
        if changes is not None:
            body["changes"] = changes
        _post(url, "/tier_guard/split", body, config, "PostToolUse-tier-guard")
        _post_test_result(data, config)
        _out("PostToolUse", extra={"continue": False,
                                   "stopReason": "tier guard: continuing the same task in a fresh session"})
        return

    tool_input = data.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("path")
    # Posted without a file too: a goal added meanwhile reaches a running agent here. Short wait
    # then, as this runs after every tool call.
    file_id = _repo_relative_id(path, config)
    file_ids, edited = _touched_files(data.get("tool_name", ""), tool_input, config, data.get("cwd"))
    file_ids = list(dict.fromkeys(([file_id] if file_id else []) + file_ids))[:8]
    url = config_mod.server_url(config)
    step = _call_step(data.get("tool_name", ""), tool_input, config, data.get("cwd"), file_ids, edited)
    if "test" in step.get("kinds", []):
        # whether the test run passed, read from its output the same way the trail reads it, so a
        # finished part can be checked at once (PLAN.md section 17, step 4); only ok/fail leaves
        step["test_ok"] = _test_ok(data.get("tool_response"))
    extra = {}
    if str(data.get("tool_name", "")).endswith("board_write") and isinstance(tool_input, dict):
        # the agent's own note: tells the server which session wrote it (PLAN.md section 16)
        extra["board_text"] = str(tool_input.get("text") or "")[:400]
    result = _post(url, "/posttool", {"session_id": data.get("session_id", ""), "file_id": file_id, **extra,
                                      "file_ids": file_ids, "edited": edited, "step": step,
                                      "tool_name": data.get("tool_name", ""),
                                      "subagent": bool(data.get("agent_id"))}, config, "PostToolUse",
                   timeout=10 if file_ids else 3)
    if result:
        _out("PostToolUse", result.get("text"), original_result=data.get("tool_result"))


def run(event: str):
    try:
        raw = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        raw = {}
    tool = tool_detect.detect_tool(raw)
    data = tool_detect.normalize_payload(raw, tool)
    config = config_mod.find_config((data or raw).get("cwd"))
    if data is None:
        # Unrecognized shape, or no session id at all - never post a request for a session we
        # can't identify (Mo, 2026-12-10). Logged if we at least know the workspace; otherwise
        # there is nowhere safe to log to, so just do nothing, same as "not a zenos workspace".
        if config is not None and config.get("workspace"):
            _log_hook_failure(config["workspace"], event, "(no session id)",
                              f"unrecognized hook payload shape for tool={tool!r}: {sorted(raw.keys())}")
        return
    if config is None:
        return  # Not a zenos workspace: do nothing.
    data["session_id"] = tool_detect.namespaced_session_id(data.get("session_id", ""), tool)
    try:
        if event == "session-start":
            session_start(data, config, tool)
        elif event == "prompt-submit":
            prompt_submit(data, config, tool)
        elif event == "pre-compact":
            auto_checkpoint(data, config, "before compaction", tool=tool)
        elif event == "session-end":
            auto_checkpoint(data, config, "session end", tool=tool)
        elif event == "pre-tool-use":
            pre_tool_use(data, config)
        elif event == "post-tool-use":
            post_tool_use(data, config, tool)
        elif event == "stop":
            stop(data, config, tool)
    except Exception as exc:  # A hook must never break the developer's session.
        sys.stderr.write(f"zenos hook {event} failed: {exc}\n")


if __name__ == "__main__":
    run(sys.argv[1])
