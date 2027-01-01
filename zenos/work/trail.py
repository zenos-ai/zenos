"""zenos.work.trail - the reasoning trail of an agent session, read from its own log.

What the agent was asked, the notes it wrote between steps (its reasoning in its own words), what
it read, searched, changed, ran and tested and whether that worked, and its final answer. Read on
the machine the log is on (the hooks run there; a server in a container cannot see the log), only
the part written since the last read, and mechanically: no model call. Claude Code and Codex logs.

An event is {"k": kind, "t": text, "f": [files], "ok": True|False|None}. Kinds: ask, note, answer,
read, search, lookup, edit, test, run, tool.
"""
from __future__ import annotations

import glob
import json
import os
import re
from typing import Optional

NOTE_CHARS = 300
ANSWER_CHARS = 900
STEP_CHARS = 160
KEEP_EVENTS = 200
SEND_EVENTS = 60
# Any word that looks like a path with a file extension; _Files keeps only real files in the
# workspace's repos, so no list of languages is needed.
FILE_RE = re.compile(r"[\w./-]+\.[A-Za-z][\w-]{0,9}\b")
# Test runners of the common ecosystems, by how they are started (no project's own names).
TEST_RE = re.compile(r"\b(pytest|py\.test|unittest|tox|nox|(?:npm|yarn|pnpm|bun) (?:run )?test[\w:-]*|jest|vitest|"
                     r"mocha|ava|karma|playwright test|cypress run|deno test|bun test|go test|cargo (?:test|nextest)|"
                     r"(?:mvn|mvnw) (?:\S+ )*(?:test|verify)|gradlew? (?:\S+ )*(?:test|check)|sbt (?:\S+ )*test|"
                     r"dotnet test|swift test|xcodebuild (?:\S+ )*test|ctest|bazel test|make (?:test|check)|"
                     r"rspec|rake test|rails test|minitest|phpunit|pest|mix test|flutter test|dart test|"
                     r"lein test|stack test|cabal test|busted|R CMD check|julia .*runtests)\b")
EDIT_RE = re.compile(r"(?:^|[^\w>&2])>{1,2}\s*[\w./-]+|\bsed\s+-i|\bperl\s+-p?i|\btee\b|write_text\(|"
                     r"\.write\(|apply_patch|\bmv\b|\bcp\b|\brm\b|\btouch\b|\bmkdir\b")
SEARCH_RE = re.compile(r"^\s*(?:rg|grep|ag|ack|git\s+grep|find)\b")
READ_RE = re.compile(r"^\s*(?:cat|head|tail|less|more|nl|bat|wc|ls|tree|stat|file|sed\s+-n|awk|"
                     r"git\s+(?:show|diff|log|status|blame))\b")
# How test runners report results: counts ("3 passed, 1 failed", "Tests run: 5, Failures: 1",
# "4 examples, 1 failure", "Ran 21 tests") and failure lines that carry no count ("--- FAIL:",
# "BUILD FAILURE", "FAILURES!"). Read when the exit code is lost behind a pipe (| tail).
RESULT_RE = re.compile(r"\b(\d+)\s+(passed|passing|pass|ok|failed|failing|fail|failures?|errors?|broken)\b"
                       r"|\b(Failures|Errors|Failed|Passed|Tests run|Ran|Executed)\s*:?\s*(\d+)", re.I)
SKIP_PROMPT = ("<command-message>", "<local-command", "Caveat:", "[SYSTEM NOTIFICATION", "<task-notification",
               "<system-reminder", "Base directory for this skill", "# AGENTS.md", "<environment_context",
               "<skill>", "<user_instructions", "<INSTRUCTIONS", "<turn_aborted")


def _short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _first_line(text, limit=STEP_CHARS):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return _short(lines[0] if lines else "", limit)


class _Files:
    """Turns paths an agent mentioned into the "repo/path" names zenos uses for files; only real
    files inside the workspace's repos count."""

    def __init__(self, workspace: str, repos: dict, cwd: Optional[str] = None):
        self.roots = [(name, os.path.realpath(os.path.join(workspace, folder))) for name, folder in repos.items()]
        self.base = cwd or workspace

    def name(self, path: str) -> Optional[str]:
        if not path:
            return None
        full = os.path.realpath(path if os.path.isabs(path) else os.path.join(self.base, path))
        for repo, root in self.roots:
            if full.startswith(root + os.sep) and os.path.isfile(full):
                return repo + "/" + os.path.relpath(full, root).replace(os.sep, "/")
        return None

    def repo_of_dir(self, folder: str) -> Optional[tuple]:
        """(repo, folder inside it) for a folder in one of the workspace's repos, else None."""
        full = os.path.realpath(folder if os.path.isabs(folder) else os.path.join(self.base, folder))
        for repo, root in sorted(self.roots, key=lambda r: -len(r[1])):
            if full == root or full.startswith(root + os.sep):
                inside = os.path.relpath(full, root).replace(os.sep, "/")
                return repo, "" if inside == "." else inside
        return None

    def in_text(self, text: str) -> list:
        found = []
        for token in FILE_RE.findall(text or ""):
            name = self.name(token)
            if name and name not in found:
                found.append(name)
        return found[:8]


# A script fed through a heredoc that writes files, in the common languages' own words.
WRITES_RE = re.compile(r"write_text\(|write_bytes\(|\.write\(|open\([^)]*['\"][wa]b?\+?['\"]|writeFile(?:Sync)?\("
                       r"|createWriteStream\(|File\.write\(|File\.open\([^)]*['\"][wa]|file_put_contents\("
                       r"|os\.WriteFile\(|ioutil\.WriteFile\(|fs::write\(|Files\.write(?:String)?\(|File\.Write"
                       r"|Deno\.writeTextFile|Bun\.write\(")
_HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?")


def _split_heredocs(command: str) -> tuple:
    """(the shell lines, the text fed to commands through heredocs)."""
    shell, bodies, end = [], [], None
    for line in command.splitlines():
        if end is not None:
            if line.strip() == end:
                end = None
            else:
                bodies.append(line)
            continue
        shell.append(line)
        opened = _HEREDOC.search(line)
        if opened:
            end = opened.group(1)
    return "\n".join(shell), "\n".join(bodies)


_SEGMENT = re.compile(r"\n|;|&&|\|\||(?<![|>])\|(?!\|)")
_NOISE = re.compile(r"\s+\d?>&\d|\s+\d?>\s*/dev/null|\s+2>\s*\S+")


def test_run(shell: str, files: _Files, test_commands=()) -> tuple:
    """(the test command alone, the repo it ran in) from a shell line: "cd shop && python3 -m
    unittest -q 2>&1 | tail -5; git status" -> ("python3 -m unittest -q", "shop"). The folder
    follows cd; a run inside a repo's subfolder keeps a cd to it. (None, None) when unclear."""
    folder = files.base
    for part in _SEGMENT.split(shell):
        part = part.strip()
        moved = re.match(r"cd\s+(\S+)$", part)
        if moved:
            target = os.path.expanduser(moved.group(1).strip("'\""))
            folder = target if os.path.isabs(target) else os.path.join(folder, target)
            continue
        if _known_test(part, test_commands) or TEST_RE.search(part):
            where = files.repo_of_dir(folder)
            if where is None:
                return None, None
            command = " ".join(_NOISE.sub("", part).split())
            return (f"cd {where[1]} && {command}" if where[1] else command), where[0]
    return None, None


def _runner(command: str) -> list:
    """The words that start a test command, without its folder, options or targets:
    "cd shop && .venv/bin/python3.13 -m pytest -q <test id>" -> ["python", "-m", "pytest"]."""
    words = []
    for word in re.split(r"&&|;", command)[-1].split():
        if "=" in word and not words:
            continue  # VAR=value before the command
        if word.startswith("<") or (word.startswith("-") and words[-1:] != ["-m"] and word != "-m"):
            break
        base = os.path.basename(word)
        words.append(re.sub(r"^(python|node|ruby|php|perl)[\d.]*$", r"\1", base) if not words else word)
        if len(words) == 4:
            break
    return words


def _known_test(segment: str, test_commands) -> bool:
    words = _runner(segment)
    return any(r and words[:len(r)] == r for r in (_runner(c) for c in test_commands or ()))


def classify_command(command: str, files: _Files, test_commands=()) -> list:
    """One command can write a file and then run the tests: an event for each. A test is a run
    of one of the project's own test commands (test_commands); without one known, the common
    runners' names are a guess, marked "g". Edits are what the command really changed on disk
    (update() compares the repos before and after); the command's words are only a guess, kept
    when no such comparison is there."""
    shell, written = _split_heredocs(command)
    first = shell.strip().splitlines()[0] if shell.strip() else ""
    segments = [s.strip() for s in _SEGMENT.split(shell) if s.strip()]
    known = next((s for s in segments if _known_test(s, test_commands)), None)
    guessed = None if known else next((l for l in shell.splitlines() if TEST_RE.search(l)), None)
    edits = bool(EDIT_RE.search(shell) or WRITES_RE.search(written))
    named = files.in_text(shell)
    events = []
    if edits:
        events.append({"k": "edit", "t": _first_line(command), "f": named + [f for f in files.in_text(written)
                                                                              if f not in named][:8], "ok": None, "g": True})
    if known or guessed:
        run, repo = test_run(shell, files, test_commands)
        event = {"k": "test", "t": _first_line(known or guessed), "f": [], "ok": None}
        if guessed:
            event["g"] = True
        if run:
            event.update(c=run, r=repo)
        events.append(event)
    if not events:
        kind = "search" if SEARCH_RE.match(first) else "read" if READ_RE.match(first) else "run"
        events.append({"k": kind, "t": _first_line(command), "f": named, "ok": None})
    for event in events:
        event["sh"] = True
    return events


_FAIL_WORDS = {"failed", "failing", "fail", "failure", "failures", "error", "errors", "broken"}
_PASS_WORDS = {"passed", "passing", "pass", "ok"}


def _result(text: str, failed: bool) -> tuple:
    """(ok, summary) from a command's output: failed when a runner reports a failure count above
    zero or a failure line, whichever ecosystem it is; the summary is the last counts seen."""
    text = (text or "").replace("\\n", "\n")
    counts = []
    for n, word, label, m in RESULT_RE.findall(text):
        if n:
            counts.append((int(n), word.lower()))
        else:
            label = label.lower()
            word = ("failed" if label in ("failures", "failed") else "errors" if label == "errors" else
                    "passed" if label == "passed" else "run")
            counts.append((int(m), word))
    shown = [(n, w) for n, w in counts if w in _FAIL_WORDS | _PASS_WORDS | {"run"}][-3:]
    summary = ", ".join(f"{n} {'passed' if w in _PASS_WORDS else 'failed' if w in _FAIL_WORDS else w}"
                        for n, w in shown)
    if any(n and w in _FAIL_WORDS for n, w in counts) or TEST_FAILURE_RE.search(text):
        failed = True  # a failure count or line: the summary may be cut off a long output
    return (not failed), summary


# Failure lines with no count, one per runner family: unittest, pytest, Go, Cargo, Jest/Vitest,
# Maven, Gradle, .NET, PHPUnit, Dart/Flutter, Deno, Swift, CTest.
TEST_FAILURE_RE = re.compile(
    r"^(?:FAIL|ERROR): test\w*|^FAILED \S+::|^--- FAIL:|^FAIL\t|^FAIL\s+\S+\.(?:[jt]sx?|mjs)\b"
    r"|test result: FAILED|BUILD FAILURE|BUILD FAILED|^Failed!\s+-|^FAILURES!|Some tests failed"
    r"|^FAILED\s*\||with \d*[1-9]\d* failures?|\d*[1-9]\d* tests? failed out of", re.M)
ZENOS_COMMAND_RE = re.compile(r"^\s*[/$]zenos(?:\s|$)")


def _prompt(text: str) -> Optional[str]:
    text = (text or "").strip()
    if text.startswith("<command-name>") or "<command-name>" in text[:200]:
        name = re.search(r"<command-name>(.*?)</command-name>", text)
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        return _short(((name.group(1) if name else "") + " " + (args.group(1) if args else "")).strip(), NOTE_CHARS)
    if not text or text.startswith(SKIP_PROMPT):
        return None
    return _short(text, NOTE_CHARS)


# ---------------------------------------------------------------- Claude Code
def _claude_events(rows: list, files: _Files, pending: dict, test_commands=()) -> list:
    events = []
    for row in rows:
        if row.get("type") not in ("user", "assistant") or row.get("isSidechain") or row.get("isMeta"):
            continue
        content = (row.get("message") or {}).get("content")
        if row["type"] == "user":
            if isinstance(content, str):
                prompt = _prompt(content)
                if prompt:
                    events.append({"k": "ask", "t": prompt, "f": [], "ok": None})
                continue
            for block in content or []:
                if block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                    body = block.get("content")
                    text = body if isinstance(body, str) else " ".join(
                        b.get("text", "") for b in body or [] if isinstance(b, dict))
                    for event in pending.pop(block["tool_use_id"]):
                        event["ok"], summary = _result(text if event["k"] == "test" else "", bool(block.get("is_error")))
                        if event["k"] == "test" and summary:
                            event["t"] = _short(f"{event['t']} -> {summary}", STEP_CHARS)
                elif block.get("type") == "text" and not any(b.get("type") == "tool_result" for b in content):
                    prompt = _prompt(block.get("text"))
                    if prompt:
                        events.append({"k": "ask", "t": prompt, "f": [], "ok": None})
            continue
        for block in content or []:
            kind = block.get("type")
            if kind == "text" and block.get("text", "").strip():
                events.append({"k": "note", "t": _short(block["text"], ANSWER_CHARS), "f": [], "ok": None})
            elif kind == "tool_use":
                called = _claude_tool(block.get("name", ""), block.get("input") or {}, files, test_commands)
                called = called if isinstance(called, list) else [called]
                events.extend(called)
                pending[block.get("id")] = called
    return events


def _claude_tool(name: str, args: dict, files: _Files, test_commands=()) -> dict:
    path = args.get("file_path") or args.get("notebook_path") or args.get("path")
    if name == "Read":
        return {"k": "read", "t": _short(path, STEP_CHARS), "f": [f for f in [files.name(path)] if f], "ok": None}
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        # "w": the file named is the one written (a shell command may only name a file it copies)
        return {"k": "edit", "t": f"{name.lower()} {_short(path, STEP_CHARS)}", "f": [f for f in [files.name(path)] if f],
                "ok": None, "w": True}
    if name in ("Grep", "Glob"):
        return {"k": "search", "t": _short(args.get("pattern") or "", STEP_CHARS), "f": [], "ok": None}
    if name == "Bash":
        return classify_command(args.get("command") or "", files, test_commands)  # a list
    if name.endswith("graph_lookup"):
        return {"k": "lookup", "t": _short(args.get("query") or "", STEP_CHARS), "f": [], "ok": None}
    return {"k": "tool", "t": name.split("__")[-1], "f": [], "ok": None}


# ---------------------------------------------------------------- Codex
_JS_COMMAND = re.compile(r"exec_command\(\{\s*cmd\s*:\s*(`(?:\\.|[^`])*`|\"(?:\\.|[^\"])*\"|'(?:\\.|[^'])*')", re.S)
_JS_TOOL = re.compile(r"tools\.([A-Za-z_][\w]*)\(")
_JS_QUERY = re.compile(r"query\s*:\s*(`[^`]*`|\"[^\"]*\"|'[^']*')")
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)
_EXIT = re.compile(r'"?exit_code"?\s*[:=]\s*(-?\d+)|Process exited with code (-?\d+)|Exit code: (-?\d+)')


def _js_string(literal: str) -> str:
    inner = literal[1:-1]
    return inner.encode().decode("unicode_escape", errors="replace") if literal[0] != "`" else inner


def _codex_call(payload: dict, files: _Files, test_commands=()) -> list:
    name, text = payload.get("name") or "", payload.get("input") or payload.get("arguments") or ""
    if name == "apply_patch" or "*** Begin Patch" in text:
        changed = [f for f in (files.name(p.strip()) for p in _PATCH_FILE.findall(text)) if f]
        return [{"k": "edit", "t": "patch " + ", ".join(changed or ["files"]), "f": changed, "ok": None, "w": True}]
    if name in ("shell", "exec_command", "local_shell", "container.exec"):
        try:
            args = json.loads(text) if isinstance(text, str) else text
        except ValueError:
            args = {"cmd": text}
        command = args.get("cmd") or args.get("command") or ""
        return classify_command(" ".join(command) if isinstance(command, list) else str(command), files, test_commands)
    events = []
    for match in re.finditer(r"(?:tools\.)?([A-Za-z_]\w*)\(", text):
        tool = match.group(1)
        if tool == "exec_command":
            command = _JS_COMMAND.match(text, match.start(1))
            if command:
                events.extend(classify_command(_js_string(command.group(1)), files, test_commands))
        elif match.group(0).startswith("tools."):
            if tool.endswith("graph_lookup"):
                query = _JS_QUERY.search(text, match.end())
                events.append({"k": "lookup", "t": _short(query.group(1)[1:-1] if query else "", STEP_CHARS),
                               "f": [], "ok": None})
            elif "zenos" in tool:
                events.append({"k": "tool", "t": tool.split("__")[-1], "f": [], "ok": None})
    return events


def _codex_events(rows: list, files: _Files, pending: dict, test_commands=()) -> list:
    events = []
    for row in rows:
        payload = row.get("payload") or {}
        kind = payload.get("type")
        if row.get("type") == "response_item" and kind == "message":
            text = "\n".join(c.get("text", "") for c in payload.get("content") or [] if isinstance(c, dict))
            if payload.get("role") == "user":
                prompt = _prompt(text)
                if prompt:
                    events.append({"k": "ask", "t": prompt, "f": [], "ok": None})
            elif payload.get("role") == "assistant" and text.strip():
                events.append({"k": "note", "t": _short(text, ANSWER_CHARS), "f": [], "ok": None})
        elif row.get("type") == "response_item" and kind in ("custom_tool_call", "function_call", "local_shell_call"):
            called = _codex_call(payload, files, test_commands)
            events.extend(called)
            if called:
                pending[payload.get("call_id")] = called
        elif row.get("type") == "response_item" and kind in ("custom_tool_call_output", "function_call_output"):
            called = pending.pop(payload.get("call_id"), None)
            if not called:
                continue
            output = payload.get("output")
            text = output if isinstance(output, str) else json.dumps(output)
            codes = [int(next(g for g in m if g)) for m in _EXIT.findall(text)]
            commands = [e for e in called if e["k"] in ("read", "search", "edit", "test", "run")]
            for i, event in enumerate(commands):
                # an edit and a test from one command share its exit code
                failed = any(c != 0 for c in codes) if len(codes) < len(commands) else codes[i] != 0
                if not codes:
                    failed = "Error" in text[:200]
                event["ok"], summary = _result(text if event["k"] == "test" else "", failed)
                if event["k"] == "test" and summary:
                    event["t"] = _short(f"{event['t']} -> {summary}", STEP_CHARS)
    return events


# ---------------------------------------------------------------- reading
def find_log(tool: str, session_id: str, cwd: Optional[str] = None, home: Optional[str] = None) -> Optional[str]:
    """The session's own log when the hook payload did not name one."""
    home = home or os.environ.get("ZENOS_AGENT_LOGS_HOME") or os.path.expanduser("~")
    raw_id = session_id.split(":", 1)[1] if ":" in session_id else session_id
    if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", raw_id):
        return None  # only a real session id; never a pattern that could match someone else's log
    if tool == "codex":
        found = sorted(glob.glob(os.path.join(home, ".codex", "sessions", "*", "*", "*", f"rollout-*-{raw_id}.jsonl")))
        return found[-1] if found else None
    if tool == "claude_code" and cwd:
        path = os.path.join(home, ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd)),
                            raw_id + ".jsonl")
        return path if os.path.exists(path) else None
    return None


def read_new(path: str, offset: int = 0) -> tuple:
    """(rows, offset after the last complete line) - a line still being written is left for the
    next read."""
    rows = []
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return rows, offset
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows, offset + end


def _changed_on_disk(before: dict, after: dict) -> list:
    return sorted(k for k in set(before) | set(after) if before.get(k, "absent") != after.get(k, "absent"))


def _edits_from_disk(new: list, changed: list) -> list:
    """The edits of the new shell commands, from what really changed on disk since the last read
    (changed: "repo/path" names); files an edit tool already reported are left to it. The guessed
    edits are dropped. With one shell command in the read, the changed files are its own."""
    told = {f for e in new if e.get("w") for f in e.get("f") or []}
    kept = []
    for e in new:
        if e["k"] == "edit" and e.get("g"):
            if any(o is not e and o.get("t") == e["t"] and o.get("sh") for o in new):
                continue  # the same command is also a test: that event stays
            e = {**e, "k": "run"}  # what it did is decided below, by the files
            e.pop("g")
        kept.append(e)
    commands = [e for e in kept if e.get("sh")]
    left = [f for f in changed if f not in told]
    if not left or not commands:
        return kept
    last = commands[-1]
    edit = {"k": "edit", "t": last["t"], "f": left[:8], "ok": last["ok"], "w": True, "sh": True}
    if len({e["t"] for e in commands}) > 1:
        edit["t"] = "shell commands"  # several since the last read: which one is not known
    kept.insert(kept.index(last), edit)
    return kept


def update(state: dict, path: str, workspace: str, repos: dict, cwd: Optional[str] = None,
           test_commands=(), disk: Optional[dict] = None) -> dict:
    """state: what an earlier read left ({"path", "offset", "events", "pending"}), updated in place
    with everything written since. test_commands: the project's own. disk: the repos' changed
    files now (git_changes.snapshot); compared with the last read's, it decides shell edits."""
    if state.get("path") != path:
        state.clear()
        state.update(path=path, offset=0, events=[], pending={})
    rows, state["offset"] = read_new(path, state["offset"])
    files = _Files(workspace, repos, cwd)
    is_codex = any("payload" in r for r in rows[:20])
    pending = {}  # results arrive with their calls, almost always in the same read
    new = (_codex_events if is_codex else _claude_events)(rows, files, pending, test_commands)
    if disk is not None and state.get("disk") is not None:
        new = _edits_from_disk(new, _changed_on_disk(state["disk"], disk))
    if disk is not None:
        state["disk"] = disk
    state["events"] = _zenos_questions((state.get("events") or []) + new)
    _mark_answers(state["events"])
    del state["events"][:-KEEP_EVENTS]
    return state


def _zenos_questions(events: list) -> list:
    """The user's zenos command (/zenos, $zenos) asks zenos, not the agent for work: a "status"
    step, and its printout until the next request is not the agent's reasoning or result."""
    out, in_status = [], False
    for event in events:
        if event["k"] in ("ask", "status"):
            in_status = bool(ZENOS_COMMAND_RE.match(event["t"]))
            event["k"] = "status" if in_status else "ask"
        elif in_status and event["k"] in ("note", "answer"):
            continue
        out.append(event)
    return out


def _mark_answers(events: list) -> None:
    """The last note before the next request (or the end) is the answer to that request."""
    last_note = None
    for i, event in enumerate(events):
        if event["k"] in ("ask", "status") and last_note is not None:
            events[last_note]["k"] = "answer"
            last_note = None
        elif event["k"] in ("note", "answer"):
            if event["k"] == "answer":
                event["k"] = "note"
            last_note = i
        elif event["k"] not in ("note", "answer", "ask", "status") and last_note is not None:
            last_note = None
    if last_note is not None:
        events[last_note]["k"] = "answer"


def summary(events: list) -> dict:
    """What a checkpoint keeps: the steps (latest SEND_EVENTS), the outcome (the last answer),
    each file read with what the agent noted next, and the tests run with their result."""
    files_read, tests, last_read = {}, [], []
    for event in events:
        if event["k"] in ("read", "search"):
            last_read = [f for f in event["f"] if f not in files_read]
            for f in last_read:
                files_read[f] = ""
        elif event["k"] in ("note", "answer") and last_read:
            for f in last_read:
                files_read[f] = _short(event["t"], 200)
            last_read = []
        elif event["k"] == "test":
            tests.append({"command": event["t"], "ok": event["ok"], "run": event.get("c"), "repo": event.get("r")})
            last_read = []
        elif event["k"] in ("edit", "run"):
            last_read = []
    answers = [e["t"] for e in events if e["k"] == "answer"]
    steps = [{**e, "t": _short(e["t"], NOTE_CHARS if e["k"] in ("note", "ask", "status") else
                               ANSWER_CHARS if e["k"] == "answer" else STEP_CHARS)} for e in events[-SEND_EVENTS:]]
    return {"steps": steps, "outcome": answers[-1] if answers else "",
            "files_read": [{"file": f, "finding": note} for f, note in list(files_read.items())[:20]],
            "tests": tests[-6:]}
