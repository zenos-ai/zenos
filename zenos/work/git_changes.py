"""zenos.work.git_changes - M6: what changed, from git, no model.

Ported from orggraph 0.2.0's workspace.py:
per-repo file and Python-definition diffs since a base commit, working tree included (so
uncommitted work is seen too). Generic - takes repo paths and names directly, no company-specific
config lookup (that is zenos.connect's job, same split as M2's build vs its CLI).
"""
from __future__ import annotations

import ast
import hashlib
import subprocess
from pathlib import Path
from typing import Union

PathLike = Union[str, Path]


def git(repo_dir: PathLike, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else ""


def head_commit(repo_dir: PathLike) -> str:
    return git(repo_dir, "rev-parse", "HEAD").strip()


def developer(repo_dirs: dict, env_dev: "str | None" = None, env_user: "str | None" = None) -> str:
    """repo_dirs: {name: path}. env_dev overrides everything (e.g. ORGGRAPH_DEV-style config);
    falls back to the first repo's own git user.name, then env_user, then "developer"."""
    if env_dev:
        return env_dev
    for path in repo_dirs.values():
        name = git(path, "config", "user.name").strip()
        if name:
            return name
    if not repo_dirs:  # a folder without git still has a person behind it: this machine's own git name
        name = git(Path.home(), "config", "--global", "user.name").strip()
        if name:
            return name
    return env_user or "developer"


_JS_TEST_SUFFIXES = (".test.ts", ".test.tsx", ".test.js", ".test.jsx", ".spec.ts", ".spec.tsx",
                    ".spec.js", ".spec.jsx")


def is_test_path(rel: str) -> bool:
    """The test runners' own default rules for finding tests (pytest, unittest, Jest/Vitest, Go,
    Maven/Gradle, RSpec): right for any project that kept them. What the project itself says
    comes first where the graph is at hand (zenos.share.labels.is_test)."""
    name = rel.rsplit("/", 1)[-1]
    if name.startswith("test_") or name.endswith("_test.py") or "/tests/" in f"/{rel}":
        return True
    # TS/JS conventions (Mo, 2026-12-08, step 5): *.test.ts(x)/*.spec.ts(x) and friends, or
    # anything under a __tests__ folder (Jest/Vitest's own default).
    # Go's own rule (only *_test.go files are tests) and the Maven/Gradle layout Java uses (src/test/).
    return name.endswith(_JS_TEST_SUFFIXES) or "/__tests__/" in f"/{rel}" or name.endswith("_test.go") \
        or "/src/test/" in f"/{rel}" or name.endswith("_spec.rb") or "/spec/" in f"/{rel}"


_JS_LIKE_EXTENSIONS = ("ts", "tsx", "js", "jsx", "mjs", "cjs", "mts", "cts")
# A test file commonly carries a DIFFERENT extension than its source within the same language -
# a plain .ts implementation's test is often .test.tsx (JSX needed only for the test, e.g.
# rendering), not .test.ts (Mo, 2026-12-10, found checking this generalizes: Hono's own
# src/helper/streaming/sse.ts -> sse.test.tsx missed twice on the real benchmark because the
# original version only ever tried the source file's own extension).
_JS_EXTENSION_FAMILIES = {
    "ts": ("ts", "tsx", "mts", "cts"), "tsx": ("ts", "tsx", "mts", "cts"),
    "mts": ("ts", "tsx", "mts", "cts"), "cts": ("ts", "tsx", "mts", "cts"),
    "js": ("js", "jsx", "mjs", "cjs"), "jsx": ("js", "jsx", "mjs", "cjs"),
    "mjs": ("js", "jsx", "mjs", "cjs"), "cjs": ("js", "jsx", "mjs", "cjs"),
}


def sibling_test_candidates(rel: str) -> set:
    """Candidate test-file paths for a source file rel, by naming convention only - the caller
    (zenos.recommend.scope.find_test_files) checks which ones are real nodes. Generic across any
    language that keeps a test next to its source file, not just Python's own test_x.py/tests/
    mirror (Mo, 2026-12-09, found free-analyzing TS recall: find_test_files' own candidates were
    test_<name>.py/tests/-shaped only, so a TS file's real sibling test - foo.test.ts, foo.spec.ts,
    __tests__/foo.ts - was never looked for at all). Tries every extension in the source's own
    family (ts/tsx/mts/cts, or js/jsx/mjs/cjs), not just its own exact extension."""
    dir_part, _, name = rel.rpartition("/")
    prefix = f"{dir_part}/" if dir_part else ""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        return set()
    candidates = {f"tests/test_{name}", f"tests/{rel}", f"test_{name}", f"{prefix}{stem}_test.{ext}"}
    for family_ext in _JS_EXTENSION_FAMILIES.get(ext, ()):
        candidates |= {f"{prefix}{stem}.test.{family_ext}", f"{prefix}{stem}.spec.{family_ext}",
                       f"{prefix}__tests__/{stem}.{family_ext}"}
    return candidates


def _definitions_reader(rel: str):
    """The function that lists a file's definitions, by its language: the languages the code
    index reads (zenos.build.code for Python, zenos.build.ts_code for TypeScript/JavaScript).
    None for any other language, whose changes are kept at file level."""
    if rel.endswith(".py"):
        return _definitions
    try:
        from zenos.build.ts_code import EXTENSIONS
    except ImportError:
        return None
    ext = Path(rel).suffix
    if ext not in EXTENSIONS:
        return None
    language = "tsx" if ext == ".tsx" else EXTENSIONS[ext]
    return lambda source: _ts_definitions(source, language)


_TS_NAMED = {"function_declaration", "generator_function_declaration", "class_declaration",
             "abstract_class_declaration", "method_definition", "interface_declaration"}
_TS_FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}


def _ts_definitions(source: str, language: str) -> dict:
    """qualname -> (line, hash of its own source) for a TypeScript/JavaScript file: functions,
    classes and their methods, interfaces, and functions assigned to a top-level const. A class
    changes through its own lines outside methods, as for Python."""
    try:
        from zenos.build.ts_code import _parser
        data = source.encode("utf8")
        tree = _parser(language).parse(data)
    except Exception:  # no grammar installed where the hook runs: file-level changes only
        return {}
    out = {}

    def text(node):
        return data[node.start_byte:node.end_byte].decode("utf8", "replace")

    def visit(node, prefix):
        for child in node.children:
            if child.type == "export_statement":
                visit(child, prefix)
            elif child.type in _TS_NAMED and child.child_by_field_name("name") is not None:
                qual = prefix + text(child.child_by_field_name("name"))
                body = child.child_by_field_name("body")
                own = text(child)
                if child.type.endswith("class_declaration") and body is not None:
                    own = qual + "".join(text(m) for m in body.children if m.type != "method_definition")
                out[qual] = (child.start_point[0] + 1, hashlib.sha1(own.encode()).hexdigest())
                if child.type.endswith("class_declaration") and body is not None:
                    visit(body, qual + ".")
            elif child.type in ("lexical_declaration", "variable_declaration") and not prefix:
                for declarator in child.children:
                    value = declarator.child_by_field_name("value") if declarator.type == "variable_declarator" else None
                    name = declarator.child_by_field_name("name") if value is not None else None
                    if value is not None and value.type in _TS_FUNCTION_VALUES and name is not None:
                        out[text(name)] = (child.start_point[0] + 1, hashlib.sha1(text(child).encode()).hexdigest())

    visit(tree.root_node, "")
    return out


def _definitions(source: str) -> dict:
    """qualname -> (line, hash of its own source) for a Python file's functions/methods/classes."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    lines = source.splitlines()
    out = {}

    def visit(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = prefix + node.name
                end = getattr(node, "end_lineno", node.lineno)
                text = "\n".join(lines[node.lineno - 1:end])
                if isinstance(node, ast.ClassDef):
                    # A class changes (for this purpose) only through its own lines outside methods.
                    text = "\n".join(
                        lines[n.lineno - 1] for n in node.body
                        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    ) + node.name
                out[qual] = (node.lineno, hashlib.sha1(text.encode()).hexdigest())
                visit(node.body, qual + ".")

    visit(tree.body, "")
    return out


def snapshot(repo_dirs: dict) -> dict:
    """{"repo/path": [mtime_ns, size]} of every file git reports as changed or new in each repo
    (none for an unchanged file): compared before and after an agent's command, it shows which
    files the command really changed, whatever command it was. None when a repo is not a git
    checkout: its changes cannot be seen this way."""
    import os

    out = {}
    for name, path in repo_dirs.items():
        if git(path, "rev-parse", "--is-inside-work-tree").strip() != "true":
            return None
        listed = git(path, "status", "--porcelain", "--untracked-files=all")
        for line in listed.splitlines():
            rel = line[3:].split(" -> ")[-1].strip().strip('"')
            try:
                st = os.stat(Path(path) / rel)
                out[f"{name}/{rel}"] = [st.st_mtime_ns, st.st_size]
            except OSError:
                out[f"{name}/{rel}"] = None  # deleted
    return out


def changes_since(repo_dirs: dict, base_commits: dict) -> list:
    """[{"repo","path","symbol","line","change","is_test"}, ...] - files and Python definitions
    changed in every repo since its base commit, working tree (including untracked) included.
    change is "added"/"modified"/"removed"; a file-level entry has symbol=None."""
    changes = []
    for name, path in repo_dirs.items():
        base = base_commits.get(name) or "HEAD"
        status = git(path, "diff", "--name-status", base).splitlines()
        untracked = git(path, "ls-files", "--others", "--exclude-standard").splitlines()
        entries = [line.split("\t") for line in status if "\t" in line] + [["A", f] for f in untracked]
        for entry in entries:
            flag, rel = entry[0][0], entry[-1]
            change = {"A": "added", "D": "removed"}.get(flag, "modified")
            changes.append({"repo": name, "path": rel, "symbol": None, "line": None, "change": change,
                            "is_test": is_test_path(rel)})
            read_definitions = _definitions_reader(rel)
            if read_definitions is None:
                continue  # a language without a parser here: the file-level entry above stays
            before = read_definitions(git(path, "show", f"{base}:{rel}")) if flag != "A" else {}
            current = ""
            full = Path(path) / rel
            if full.exists():
                current = full.read_text(encoding="utf8", errors="replace")
            after = read_definitions(current)
            for qual, (line, digest) in after.items():
                if qual not in before:
                    changes.append({"repo": name, "path": rel, "symbol": qual, "line": line, "change": "added"})
                elif before[qual][1] != digest:
                    changes.append({"repo": name, "path": rel, "symbol": qual, "line": line, "change": "modified"})
            for qual in before:
                if qual not in after:
                    changes.append({"repo": name, "path": rel, "symbol": qual, "line": None, "change": "removed"})
    return changes


_SKIP_DIRS = {"node_modules", "__pycache__", "venv", "dist", "build"}
_RECENT_LIMIT = 200


def recent_files(name: str, root: PathLike, since: float) -> list:
    """changes_since()'s file-level shape for a folder that is not a git checkout (a project just
    started): files written after `since` (epoch seconds). There is no earlier version to compare
    with, so no symbols, and a deleted file is not seen."""
    import os

    changes = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS)
        for file in sorted(files):
            full = Path(folder) / file
            try:
                if file.startswith(".") or full.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            rel = full.relative_to(root).as_posix()
            changes.append({"repo": name, "path": rel, "symbol": None, "line": None,
                            "change": "modified", "is_test": is_test_path(rel)})
            if len(changes) >= _RECENT_LIMIT:
                return changes
    return changes


def diff_text(repo_dirs: dict, base_commits: dict, max_chars: int = 4000) -> str:
    """The real unified diff (not just changes_since's own file/symbol summary) since each repo's
    base commit, working tree included - what a Haiku compliance check needs to see to judge
    whether a change actually does what a KPI's rule requires, not just which files it touched.
    Capped at max_chars total, split evenly-ish across repos that have any diff at all."""
    per_repo = {}
    for name, path in repo_dirs.items():
        base = base_commits.get(name) or "HEAD"
        text = git(path, "diff", base)
        if text.strip():
            per_repo[name] = text
    if not per_repo:
        return ""
    budget = max(200, max_chars // len(per_repo))
    parts = []
    for name, text in per_repo.items():
        parts.append(f"--- {name} ---\n{text[:budget]}")
    return "\n\n".join(parts)[:max_chars]
