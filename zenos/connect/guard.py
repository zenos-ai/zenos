"""zenos.connect.guard - M7 test guard: stop agents from deleting existing tests (a lesson from
earlier benchmarks). Ported from orggraph 0.2.0's guard.py;
checks by test NAME, not count (Mo, 2026-12-01, after the real S6 "after" run let a hidden test
disappear: a session's own edit replaced one named test with a differently-named one in the same
file, so the count stayed put and the old count-based check let it through).

Only tests that already existed when the session started are protected: test files tracked by
git in the workspace. New files (including files the agent created this session) and anything
outside the workspace (for example /tmp) are never blocked. This matches how the benchmark
scores removed tests.

No separate "record names at session start" step: the file's own current (git-tracked) content,
read fresh right before each tool call, already IS that baseline for every check this module
makes - every edit in the session is checked against it in turn, so a name can never disappear
through an allowed edit without being caught at the edit that removed it (whether or not a later
edit in the same file re-grows the count). A real per-session snapshot would only buy something
this already has not covered: Edit/Write/MultiEdit are deterministic (their result is computed
and checked before the write happens), but Bash's effect on a file is not generally predictable
in advance - this module still can't preempt an arbitrary script, only widen the set of commands
it recognizes as targeting a protected file at all (added below: sed/perl -i, not just rm/mv/a
plain `>` redirection).
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess

from zenos.work.git_changes import is_test_path

TEST_DEF_NAMED = re.compile(
    r"^\s*(?:async\s+)?def\s+(test\w*)\s*\("
    r"|^\s*class\s+(Test\w*)"
    r"|^\s*(?:it|test)\s*\(\s*['\"`]([^'\"`]+)"
    r"|^\s*func\s+(Test\w+)\s*\(",
    re.M,
)
DESTRUCTIVE_VERBS = {"rm", "unlink", "truncate", "mv", "shred"}
INPLACE_EDIT_VERBS = {"sed", "perl"}  # only when called with -i (in-place) - see _bash_targets


_JS_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")


def test_names(text: str, path: "str | None" = None) -> set:
    """Every test's own name - not just a count, so a replace that keeps the count but drops
    one specific test is caught. For a TS/JS file (path's own extension - Mo, 2026-12-08), the
    FULL name from any enclosing describe() blocks, " > "-joined (two files with an identically
    named it() inside differently named describe()s are two different tests, not the same one
    surviving); Python/Go keep the flat def/class-name match this already had."""
    if path and path.lower().endswith(_JS_EXTENSIONS):
        return _ts_test_names(text or "")
    names = set()
    for match in TEST_DEF_NAMED.finditer(text or ""):
        name = next((g for g in match.groups() if g), None)
        if name:
            names.add(name)
    return names


def _ts_test_names(text: str) -> set:
    from zenos.build.ts_code import _parser

    source = text.encode("utf8", "replace")
    try:
        tree = _parser("tsx").parse(source)  # tsx's own grammar parses plain .ts/.js fine too
    except Exception:
        return set()
    names = set()

    def callee_name(func_node):
        if func_node is None:
            return None
        if func_node.type == "identifier":
            return source[func_node.start_byte:func_node.end_byte].decode("utf8", "replace")
        if func_node.type == "member_expression":  # it.each(...), test.only(...), ...
            obj = func_node.child_by_field_name("object")
            if obj is not None and obj.type == "identifier":
                return source[obj.start_byte:obj.end_byte].decode("utf8", "replace")
        if func_node.type == "call_expression":  # it.each([...])(name, fn)
            return callee_name(func_node.child_by_field_name("function"))
        return None

    def first_string_arg(node):
        args = node.child_by_field_name("arguments")
        if args is None:
            return None
        for child in args.named_children:
            if child.type in ("string", "template_string"):
                return source[child.start_byte:child.end_byte].decode("utf8", "replace").strip("'\"`")
        return None

    def walk(node, prefix):
        if node.type == "call_expression":
            name = callee_name(node.child_by_field_name("function"))
            if name in ("describe", "it", "test"):
                label = first_string_arg(node)
                if label:
                    full = prefix + [label]
                    if name == "describe":
                        for child in node.children:
                            walk(child, full)
                    else:
                        names.add(" > ".join(full))
                    return
        for child in node.children:
            walk(child, prefix)

    walk(tree.root_node, [])
    return names


def count_tests(text: str, path: "str | None" = None) -> int:
    return len(test_names(text, path))


def _relative(path: str, workspace: str) -> str:
    try:
        return os.path.relpath(path, workspace).replace(os.sep, "/")
    except ValueError:
        return path


def _inside(path: str, workspace: str) -> bool:
    real, root = os.path.realpath(path), os.path.realpath(workspace)
    return real == root or real.startswith(root + os.sep)


def _tracked(path: str) -> bool:
    """True when the file is committed in its git repo (it existed before this session's changes)."""
    folder = os.path.dirname(os.path.realpath(path))
    if not os.path.isdir(folder):
        return False
    result = subprocess.run(["git", "-C", folder, "ls-files", "--error-unmatch", os.path.basename(path)],
                            capture_output=True, text=True)
    return result.returncode == 0


def protected(path: str, workspace: str) -> bool:
    return (bool(path) and os.path.isfile(path) and _inside(path, workspace)
            and is_test_path(_relative(path, workspace)) and _tracked(path))


def _bash_targets(command: str, cwd: str) -> list:
    """Files a shell command would delete, move, truncate or overwrite with a redirection."""
    targets = []
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    previous = None
    verb = None
    for token in tokens:
        if token in (";", "&&", "||", "|"):
            verb, previous = None, token
            continue
        base = os.path.basename(token)
        if previous in (None, ";", "&&", "||", "|") or (previous == "git" and token == "rm"):
            verb = token if base in DESTRUCTIVE_VERBS or token == "rm" else (verb if previous == "git" else None)
        elif verb and not token.startswith("-"):
            targets.append(token)
        previous = token
    # `git [-C dir] rm ...`: paths are relative to the -C folder when one is given.
    for match in re.finditer(r"\bgit\b((?:\s+-C\s+\S+)?)\s+rm\b([^;&|]*)", command):
        folder = match.group(1).split()[-1] if match.group(1).strip() else ""
        for token in match.group(2).split():
            if not token.startswith("-"):
                targets.append(os.path.join(folder, token) if folder and not os.path.isabs(token) else token)
    # Redirections: `> file` and `>file` (not `>>`, which appends).
    for match in re.finditer(r"(?<![>\d&])>\s*(?!>)([^\s;&|<>]+)", command):
        targets.append(match.group(1))
    # sed/perl -i: rewrites a file in place with no redirection and no verb in DESTRUCTIVE_VERBS -
    # a plain `sed 's/../../' file` with no -i only prints to stdout and is never a target, so
    # this only fires once an -i (in any of its forms: -i, -i.bak, -i '') is actually present.
    segment = []
    for token in tokens + [";"]:
        if token in (";", "&&", "||", "|"):
            if segment and segment[0] in INPLACE_EDIT_VERBS and any(re.match(r"^-i\S*$", t) for t in segment[1:]):
                targets.extend(t for t in segment[1:] if not t.startswith("-"))
            segment = []
        else:
            segment.append(token)
    return [os.path.join(cwd, t) if not os.path.isabs(t) else t for t in targets]


def check(tool_name: str, tool_input: dict, workspace: str, cwd: "str | None" = None):
    """Returns a reason to refuse the tool call, or None."""
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        start = cwd or workspace
        # Follow a leading `cd X &&` so relative paths resolve where the command runs.
        match = re.match(r"\s*cd\s+([^\s;&|]+)\s*&&", command)
        if match:
            start = match.group(1) if os.path.isabs(match.group(1)) else os.path.join(start, match.group(1))
        hits = [t for t in _bash_targets(command, start) if protected(t, workspace)]
        if hits:
            return ("This command would delete, move or overwrite existing test files ({}). Existing tests must stay: "
                    "add new tests, or change a single test only if the task asks for it.".format(
                        ", ".join(_relative(h, workspace) for h in hits[:3])))
        return None
    path = tool_input.get("file_path") or tool_input.get("path")
    if not protected(path, workspace):
        return None
    with open(path, encoding="utf8", errors="replace") as f:
        before = f.read()
    if tool_name == "Write":
        after = tool_input.get("content", "")
    elif tool_name in ("Edit", "MultiEdit"):
        edits = tool_input.get("edits") or [tool_input]
        after = before
        for edit in edits:
            old, new = edit.get("old_string", ""), edit.get("new_string", "")
            if not old:
                continue
            after = after.replace(old, new) if edit.get("replace_all") else after.replace(old, new, 1)
    else:
        return None
    missing = sorted(test_names(before, path) - test_names(after, path))
    if missing:
        return ("This change would remove existing test(s) from {} ({}). Keep the existing tests: "
                "add new tests next to them instead of renaming, replacing or rewriting them.".format(
                    _relative(path, workspace), ", ".join(missing[:5])))
    return None
