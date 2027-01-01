"""zenos.build.code - M2: a Python repo's own code -> private CodeEntity nodes, no model.

File-level nodes (kind="module") use the module's own docstring; function/class/method nodes use
zenos.build.ast_facts's signature/docstring/facts. Both kinds also carry "literals" - string
constants that look like URL paths/endpoints, generic AST shape matching only (zenos.recommend's
scope search uses these for exact endpoint anchors). `contains` edges link file -> top-level
definitions and class -> methods; `imports` edges link file -> imported dotted names (not
resolved to another node - informational only, same convention as the Phase 11 cg_edges this
mirrors).

`calls` edges (same-file by bare name, self/cls within the same file's class, cross-file through
import aliases - including a package's own re-exports, followed recursively - plus orggraph's
"rare attribute name" fallback: an attribute call whose name is distinctive enough to belong to
only 1-2 definitions in the whole repo is attributed to them even with no resolvable base, e.g.
`client.get_records()` with no visible import tying `client` to the Client class) resolve a
repo-wide def index in a second pass, after every file's own definitions are known. This is not
just for call-graph browsing: zenos.recommend.search's central-module ranking counts cross-file
`calls` fan-in the same way orggraph's own build.py does, and on the benchmark that fallback
turned out to be most of it - a module's main class being *instantiated and called into*
everywhere (e.g. Client(...) then client.get_records()) is almost all of its fan-in; imports and
directly-resolvable calls alone drastically under-count it. Self/cls calls through inheritance (a
subclass calling a base class's method) are not ported - the fallback above covers most of what
that would have added here.

Generic over any Python repo; which company it's for is the caller's business (a sources file
under examples/<company>/, never named here).
"""
from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Iterable, Union

from zenos.build.ast_facts import calls_of, extract_defs, extract_module, import_aliases
from zenos.build.sources import source_filter
from zenos.store.schema import Store, now

PathLike = Union[str, Path]

_SKIP_DIRS = {".git", ".tox", ".venv", "venv", "node_modules", "__pycache__", ".eggs", "build", "dist"}
# Generic Python/web vocabulary too common to mean anything on its own - orggraph build.py's own
# GENERIC_NAMES, used to gate the "rare attribute name" calls fallback below.
_GENERIC_NAMES = {
    "get", "set", "put", "post", "patch", "delete", "update", "create", "add", "remove", "run", "main",
    "init", "load", "dump", "read", "write", "open", "close", "start", "stop", "call", "send", "items",
    "keys", "values", "append", "extend", "copy", "format", "join", "split", "data", "name", "id",
    "info", "error", "warning", "debug", "request", "response", "result", "value", "type", "list",
    "dict", "str", "int", "len", "setup", "teardown", "setUp", "tearDown", "self", "cls", "test",
}


def _is_test_path(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or "/tests/" in f"/{rel}"


def _iter_python_files(repo_root: Path) -> Iterable[Path]:
    wanted = source_filter(repo_root)
    for path in sorted(repo_root.rglob("*.py")):
        parts = path.relative_to(repo_root).parts
        if any(p in _SKIP_DIRS for p in parts) or "migrations" in parts or not wanted(path):
            continue
        yield path


def _package_dirs(repo_root: Path) -> set:
    """Folders (relative to repo_root) that contain their own __init__.py - i.e. are themselves
    Python packages. Used by _module_dotted to find each file's real dotted import path without
    knowing the repo's own layout ahead of time (flat, or a src/ wrapper - src/ has no __init__.py
    of its own, so the walk in _module_dotted stops there and correctly leaves it out)."""
    dirs = set()
    for path in repo_root.rglob("__init__.py"):
        parts = path.relative_to(repo_root).parts
        if any(p in _SKIP_DIRS for p in parts) or "migrations" in parts:
            continue
        dirs.add("/".join(parts[:-1]))
    return dirs


def _module_dotted(rel: str, package_dirs: set) -> str:
    """dir/file.py -> dir.file - the real Python dotted import path (no repo prefix), ported
    from orggraph build.py's module_name(): walk up from the file while each containing folder is
    itself a package (has its own __init__.py); stop at the first folder that isn't one (e.g. a
    src/ layout wrapper). A package's own __init__.py -> its own folder's dotted name."""
    parts = rel[:-3].split("/") if rel.endswith(".py") else rel.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    folders = rel.split("/")[:-1]
    start = len(folders)
    while start > 0 and "/".join(folders[:start]) in package_dirs:
        start -= 1
    tail = parts[start:]
    return ".".join(tail) if tail else (parts[-1] if parts else "")


def import_repo(repo_root: PathLike, store: Store, repo_name: str, lock=None) -> dict:
    """Imports every .py file under repo_root into store (scope='private'). Returns counts by
    kind plus "edges" and "skipped_syntax_error".

    lock, if given, is held only around the final store writes, not the walk/parse above them -
    zenos.connect.server's own live /repos endpoint passes its request-serializing lock here so
    a slow import (a new repo, running on its own thread) never holds up another session's own
    store writes for the whole walk, only for the brief moment it actually writes."""
    if store.scope != "private":
        raise ValueError("import_repo writes private nodes; open the store with scope='private'")
    repo_root = Path(repo_root)
    ts = now()
    node_rows, edge_rows = [], []
    counts = {"module": 0, "class": 0, "function": 0, "method": 0, "skipped_syntax_error": 0}
    package_dirs = _package_dirs(repo_root)

    def_index = {}         # dotted qualname (module, or module.Class[.method]) -> node id, repo-wide
    aliases_by_module = {}  # module_dotted -> {local_alias: dotted_target}, for re-export follow-through
    files_info = []        # (file_id, rel, defs, containers, module_dotted) - for the calls pass
    name_index = {}        # bare def name -> [node id, ...], non-test only, repo-wide

    for path in _iter_python_files(repo_root):
        rel = str(path.relative_to(repo_root))
        try:
            source = path.read_text(errors="replace")
            module_info = extract_module(source)
            defs = extract_defs(source)
        except SyntaxError:
            counts["skipped_syntax_error"] += 1
            continue

        file_id = f"{repo_name}:{rel}"
        module_dotted = _module_dotted(rel, package_dirs)
        is_package = rel.endswith("/__init__.py") or rel == "__init__.py"
        is_test = _is_test_path(rel)
        aliases = import_aliases(source, module_dotted, is_package)
        node_rows.append({
            "id": file_id, "part": "private", "type": "CodeEntity", "title": rel,
            "body": json.dumps({"kind": "module", "repo": repo_name, "file": rel,
                                 "doc": module_info["summary"],
                                 "literals": module_info["literals"] or None}),
            "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
        })
        counts["module"] += 1
        def_index[module_dotted] = file_id
        for name in module_info["imports"]:
            edge_rows.append({
                "src": file_id, "dst": name, "type": "imports",
                "why": f"import in {rel}", "source": f"build:{repo_name}", "created_at": ts,
            })

        containers = {}  # qualname -> node id, so a child's contains edge finds its parent
        for qual, info in defs.items():
            node_id = f"{file_id}::{qual}"
            parts = qual.split(".")
            is_class = info["signature"].startswith("class ")
            kind = "class" if is_class else ("method" if info.get("is_method") else "function")
            counts[kind] += 1
            node_rows.append({
                "id": node_id, "part": "private", "type": "CodeEntity", "title": parts[-1],
                "body": json.dumps({
                    "kind": kind, "repo": repo_name, "file": rel,
                    "signature": info["signature"], "doc": info["summary"],
                    "facts": info["facts"] or None, "literals": info["literals"] or None,
                }),
                "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
            })
            containers[qual] = node_id
            def_index[f"{module_dotted}.{qual}" if module_dotted else qual] = node_id
            if not is_test:
                name_index.setdefault(parts[-1], []).append(node_id)
            parent = file_id if len(parts) == 1 else containers.get(".".join(parts[:-1]), file_id)
            edge_rows.append({
                "src": parent, "dst": node_id, "type": "contains",
                "why": f"defined in {rel}", "source": f"build:{repo_name}", "created_at": ts,
            })
        aliases_by_module[module_dotted] = aliases
        files_info.append((file_id, rel, defs, containers, module_dotted))

    def resolve_dotted(dotted: str, depth: int = 0):
        """A dotted name -> node id, following package re-exports (e.g. a package's __init__.py
        re-exporting a class defined in one of its own submodules) up to a small depth."""
        if not dotted or depth > 3:
            return None
        if dotted in def_index:
            return def_index[dotted]
        if "." not in dotted:
            return None
        package, tail = dotted.rsplit(".", 1)
        module_aliases = aliases_by_module.get(package)
        if module_aliases and tail in module_aliases and module_aliases[tail] != dotted:
            return resolve_dotted(module_aliases[tail], depth + 1)
        return None

    for file_id, rel, defs, containers, module_dotted in files_info:
        aliases = aliases_by_module[module_dotted]
        for qual, info in defs.items():
            node_id = f"{file_id}::{qual}"
            class_name = qual.rsplit(".", 1)[0] if info.get("is_method") else None
            for kind, base, name in info.get("calls") or []:
                target = None
                if kind == "name":
                    target = containers.get(name)
                    if target is None and name in aliases:
                        target = resolve_dotted(aliases[name])
                elif kind == "attr" and base in ("self", "cls") and class_name:
                    target = containers.get(f"{class_name}.{name}")
                elif kind == "attr" and base in aliases:
                    target = resolve_dotted(f"{aliases[base]}.{name}")
                targets = [target] if target else []
                if not targets and kind == "attr" and name not in _GENERIC_NAMES and len(name) >= 5:
                    # The base isn't resolvable (a local variable, not an import or self/cls) -
                    # but a distinctive enough method/function name almost always means only one
                    # thing in this repo, so attribute it there anyway (ported from orggraph
                    # build.py's link_code: the dominant source of a class's cross-file fan-in is
                    # calling INTO its instances, e.g. client.get_records(), not importing it).
                    candidates = name_index.get(name, [])
                    if 1 <= len(candidates) <= 2:
                        targets = candidates
                for target in targets:
                    if not target or target == node_id:
                        continue
                    edge_rows.append({
                        "src": node_id, "dst": target, "type": "calls",
                        "why": f"call in {rel}", "source": f"build:{repo_name}", "created_at": ts,
                    })

    # Repo node (M8's own attachment coverage needs a real top level above "file" to collapse
    # to, per PLAN.md's contains hierarchy "repo > file > class > function") - one per repo,
    # contains-edges to every one of its own file-level nodes.
    repo_id = f"repo:{repo_name}"
    node_rows.append({
        "id": repo_id, "part": "private", "type": "CodeEntity", "title": repo_name,
        "body": json.dumps({"kind": "repo", "repo": repo_name}),
        "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
    })
    for file_id, *_ in files_info:
        edge_rows.append({
            "src": repo_id, "dst": file_id, "type": "contains",
            "why": f"file in {repo_name}", "source": f"build:{repo_name}", "created_at": ts,
        })
    counts["repo"] = 1

    with lock or nullcontext():
        store.insert_nodes(node_rows)
        store.insert_edges(edge_rows)
    counts["edges"] = len(edge_rows)
    return counts
