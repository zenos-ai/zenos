"""zenos.build.any_code - one import for a repo's code, whatever its languages.

Python (zenos.build.code), TypeScript/JavaScript (zenos.build.ts_code), Java and Go
(zenos.build.tree_code) are read with their structure: types, functions, imports and calls. Every
other text file of the repo still becomes a file node (no structure), so it can be found, linked
and labelled by the user's AI like any other file; documents stay with zenos.build.docs.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Union

from zenos.build import ts_code, tree_code
from zenos.build.code import _SKIP_DIRS, import_repo
from zenos.build.sources import source_filter
from zenos.store.schema import Store, now

PathLike = Union[str, Path]

DOC_SUFFIXES = (".md", ".markdown", ".rst")  # zenos.build.docs reads these
MAX_PLAIN_BYTES = 1_000_000  # a larger file is data, not code a person or an agent reads
_STRUCTURED = {".py"} | set(ts_code.EXTENSIONS) | set(tree_code.EXTENSIONS)


def _is_text(path: Path) -> bool:
    try:
        if path.stat().st_size > MAX_PLAIN_BYTES:
            return False
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    if b"\0" in head:
        return False
    try:
        head.decode("utf8")
    except UnicodeDecodeError as exc:
        return exc.start > len(head) - 4  # cut inside a character at the end is still text
    return True


def _candidates(root: Path) -> list:
    """The repo's files: what git tracks plus new files it does not ignore (so build output and
    caches are left out), or every file when the folder is not a git checkout."""
    import subprocess

    try:
        listed = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"],
                                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        listed = None
    if listed is not None and listed.returncode == 0:
        return sorted(root / line for line in set(listed.stdout.splitlines()) if line)
    return sorted(root.rglob("*"))


def plain_files(repo_root: PathLike) -> list:
    """The repo's other text files (relative paths): no parser here reads their structure."""
    root = Path(repo_root)
    wanted = source_filter(root)
    out = []
    for path in _candidates(root):
        rel = path.relative_to(root)
        if not path.is_file() or any(p in _SKIP_DIRS or p.startswith(".") for p in rel.parts):
            continue
        if path.suffix in _STRUCTURED or path.suffix.lower() in DOC_SUFFIXES or path.name.endswith(".d.ts"):
            continue
        if wanted(path) and _is_text(path):
            out.append(rel.as_posix())
    return out


def import_code(repo_root: PathLike, store: Store, repo_name: str, lock=None) -> dict:
    """Every code file of the repo into store (scope='private'). Counts per kind, summed over
    languages, plus "plain": files kept without structure, and "languages"."""
    counts = import_repo(repo_root, store, repo_name, lock=lock)
    counts["languages"] = ["python"] if counts.get("module") else []
    for name, importer in (("ts/js", ts_code.import_repo_js), ("java/go", tree_code.import_repo_tree)):
        more = importer(repo_root, store, repo_name, lock=lock, with_repo_node=False)
        if more.get("module"):
            counts["languages"].append(name)
        for key, value in more.items():
            if isinstance(value, int) and key != "repo":
                counts[key] = counts.get(key, 0) + value
    ts = now()
    rels = plain_files(repo_root)
    nodes = [{"id": f"{repo_name}:{rel}", "part": "private", "type": "CodeEntity", "title": rel,
              "body": json.dumps({"kind": "module", "repo": repo_name, "file": rel,
                                  "language": Path(rel).suffix.lstrip(".").lower() or Path(rel).name}),
              "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal"} for rel in rels]
    edges = [{"src": f"repo:{repo_name}", "dst": f"{repo_name}:{rel}", "type": "contains",
              "why": f"file in {repo_name}", "source": f"build:{repo_name}", "created_at": ts} for rel in rels]
    from contextlib import nullcontext
    with lock or nullcontext():
        store.insert_nodes(nodes)
        store.insert_edges(edges)
    counts["plain"] = len(rels)
    counts["module"] = counts.get("module", 0) + len(rels)
    counts["edges"] = counts.get("edges", 0) + len(edges)
    return counts
