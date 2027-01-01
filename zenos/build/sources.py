"""zenos.build.sources - an optional sources file at a repo's root, .zenos-sources, saying what to
index. One folder, file or glob per line, "!" in front to leave something out, "#" for comments.
With no include lines everything counts; with no file nothing changes. Read by every file walk
(import, cost estimate), so what is indexed and what is estimated cannot differ."""
from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
from typing import Callable

SOURCES_NAME = ".zenos-sources"


def _matches(rel: str, pattern: str) -> bool:
    folder = pattern.rstrip("/")
    return rel == folder or rel.startswith(folder + "/") or fnmatch(rel, pattern)


def source_filter(repo_root) -> Callable[[Path], bool]:
    """A test for one absolute path under repo_root: True if it should be indexed."""
    root = Path(repo_root)
    path = root / SOURCES_NAME
    lines = [l.strip() for l in path.read_text().splitlines()] if path.is_file() else []
    lines = [l for l in lines if l and not l.startswith("#")]
    exclude = [l[1:].strip() for l in lines if l.startswith("!")]
    include = [l for l in lines if not l.startswith("!")]

    def wanted(file: Path) -> bool:
        rel = file.relative_to(root).as_posix()
        return (not include or any(_matches(rel, p) for p in include)) and \
            not any(_matches(rel, p) for p in exclude)
    return wanted
