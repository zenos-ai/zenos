"""zenos.work.hints - was a "by the way" hint used? (PLAN.md section 14, part 4; Mo, 2026-12-23)

A hint - one "by the way" block about one earlier session's work on one or more files - is watched over the session's next WINDOW tool calls.
No AI call: only what the tool calls themselves show.

Signs that it was not used:
- the agent read one of those files again without changing it, after doing something else in between
  (reading on through a file, call after call, is one read);
- the hint gave the test command, and the agent looked for how to run the tests anyway
  (searched for tests, opened a build or test settings file) or ran its own test command.
Signs that it was used:
- the agent changed a file it was told about;
- it ran the test command it was given (narrowed to one test or not).

Verdict: "ignored" on the first sign of not using it; "used" once every part of the hint
(the file, and the test command if one was given) shows a sign of use; at the end of the
window or the session, "used" if some part did, else "no sign" (the agent did not go near it).
Language-neutral: the test command is compared as it was run, whatever the language.
"""
from __future__ import annotations

import datetime as dt
import re
import shlex
from typing import Optional

WINDOW = 25
MAX_HINTS = 40

# Files that say how a project builds and runs its tests, across ecosystems.
TEST_SETUP_FILES = {
    "package.json", "pyproject.toml", "setup.cfg", "setup.py", "tox.ini", "noxfile.py", "pytest.ini",
    "conftest.py", "Makefile", "makefile", "GNUmakefile", "justfile", "Taskfile.yml", "Cargo.toml",
    "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "Gemfile", "Rakefile",
    "composer.json", "phpunit.xml", "phpunit.xml.dist", "mix.exs", "CMakeLists.txt", "meson.build",
    "deno.json", "jest.config.js", "jest.config.ts", "vitest.config.ts", "vitest.config.js",
    "karma.conf.js", "pubspec.yaml", "Package.swift", "stack.yaml", "dune-project", "build.sbt",
    "Directory.Build.props", ".travis.yml", ".gitlab-ci.yml", "Jenkinsfile",
}
_SETUP_SUFFIXES = (".csproj", ".fsproj", ".cabal", ".gemspec")
_TEST_WORDS = re.compile(r"(?i)\b(?:test|tests|testing|spec|specs|pytest|unittest|jest|vitest|mocha|rspec|"
                         r"phpunit|junit|xunit|nunit|ctest|exunit)\b|test_|_test\b|\.test\.|\.spec\.")


def is_test_setup_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name in TEST_SETUP_FILES or name.endswith(_SETUP_SUFFIXES)
            or "/.github/workflows/" in "/" + path or "/.circleci/" in "/" + path)


def looks_for_tests(kind: str, text: str, files: list) -> bool:
    """A search for tests or how to run them, or a read of a build/test settings file."""
    if kind == "search" and _TEST_WORDS.search(text or ""):
        return True
    return kind in ("read", "search") and any(is_test_setup_file(f) for f in files)


def _words(command: str) -> list:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def same_runner(given: str, ran: str) -> bool:
    """The given command, or it narrowed: "python3 -m unittest" ~ "python3 -m unittest -k x",
    "npm test" ~ "npm test -- cart", "go test ./..." ~ "go test ./cart"."""
    folder = re.compile(r"^\s*(?:cd|pushd)\s+\S+\s*(?:&&|;)\s*")  # where it ran is not how it ran
    a, b = _words(folder.sub("", given)), _words(folder.sub("", ran))
    if not a or not b:
        return False
    head = list(a)
    while len(head) > 1 and (head[-1].startswith("-") or "/" in head[-1] or "." in head[-1].strip(".")
                             or head[-1] == "..."):
        head.pop()  # targets and flags at the end: the runner is what comes before them
    head = [w for w in head if not w.startswith("-")] or head
    ran_words = [w for w in b if not w.startswith("-")]
    return ran_words[:len(head)] == head


def new_hint(files: list, work: dict, where: str, read_now: tuple = (), kind: str = "earlier work",
             item: Optional[str] = None) -> dict:
    """files: "repo/path" the block is about; where: "prompt" (before the agent opened them) or
    "tool" (on its first touch); read_now: the files the call that brought it had just read;
    kind and item: what it was (zenos.work.told) and the graph id it came from."""
    return {"files": list(files), "from_session": work.get("session_id"), "where": where, "kind": kind, "item": item,
            "at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(),
            "test_command": work.get("test_command") or None, "status": "watching", "calls": 0,
            "reads": {f: [1 if f in read_now else 0, False] for f in files},  # file -> [reads, other work since]
            "file_used": False, "test_done": False, "signs": []}


def _sign(hint: dict, good: bool, text: str) -> None:
    if not any(s["text"] == text for s in hint["signs"]):
        hint["signs"].append({"good": good, "text": text})


def observe(hint: dict, step: dict) -> bool:
    """One later tool call of the same session. step: {"files": ["repo/path"], "edited": bool,
    "kinds": ["read"|"edit"|"search"|"test"|"run"], "test": the test command run or None,
    "looks_for_tests": bool}. True when the hint changed."""
    if hint["status"] != "watching":
        return False
    hint["calls"] += 1
    touched = set(step.get("files") or [])
    for file, seen in hint["reads"].items():
        if file in touched and step.get("edited"):
            seen[0], seen[1] = 0, False
            if not hint["file_used"]:
                hint["file_used"] = True
                _sign(hint, True, "changed a file it was told about")
        elif file in touched:
            if seen[0] and seen[1]:
                _sign(hint, False, "read " + file.rsplit("/", 1)[-1] + " again without changing it")
            seen[0] += 1
            seen[1] = False
        elif seen[0]:
            seen[1] = True
    if hint["test_command"] and not hint["test_done"]:
        if step.get("test"):
            hint["test_done"] = True
            if same_runner(hint["test_command"], step["test"]):
                _sign(hint, True, "ran the test command it was given")
            else:
                _sign(hint, False, "ran its own test command instead: " + step["test"][:80])
        elif step.get("looks_for_tests"):
            _sign(hint, False, "looked for how to run the tests anyway")
    _decide(hint, closing=hint["calls"] >= WINDOW)
    return True


def _decide(hint: dict, closing: bool = False) -> None:
    if any(not s["good"] for s in hint["signs"]):
        hint["status"] = "ignored"
        return
    test_ok = not hint["test_command"] or any(s["good"] and "test command" in s["text"] for s in hint["signs"])
    if hint["file_used"] and test_ok:
        hint["status"] = "used"
    elif closing:
        hint["status"] = "used" if any(s["good"] for s in hint["signs"]) else "no sign"


def close(hint: dict) -> None:
    """The session ended (or the window ran out) while the hint was still watched."""
    if hint["status"] == "watching":
        _decide(hint, closing=True)


def counts(hints: list) -> dict:
    out = {"given": len(hints), "used": 0, "ignored": 0, "no sign": 0, "watching": 0}
    for h in hints:
        out[h.get("status", "watching")] = out.get(h.get("status", "watching"), 0) + 1
    return out
