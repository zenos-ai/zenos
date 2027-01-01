"""zenos.share.own_repos - which public repos are the organisation's own connected ones, so the
public graph never suggests a team's own work back to it (Mo, 2026-12-17).

A connected repo is known by its folder name ("app"), a public pattern by "owner/name", so both are
compared on the bare repo name, case-insensitively. That also covers forks and renamed owners. The
cost is that an unrelated public repo with the same name is hidden too, which is the safe side."""
from __future__ import annotations

from typing import Iterable, Optional


def repo_key(repo: Optional[str]) -> str:
    """"Owner/Name", a git remote URL or a folder name -> "name"."""
    key = (repo or "").strip().rstrip("/").replace(":", "/").rsplit("/", 1)[-1].lower()
    return key[:-4] if key.endswith(".git") else key


def repo_keys(repos: Iterable[str]) -> set:
    return {repo_key(r) for r in repos} - {""}


def remote_repo_keys(repo_dirs: dict) -> set:
    """The names behind each connected folder's own git remotes - a folder may be called something
    else than the repo it was cloned from."""
    from zenos.work.git_changes import git

    urls = [git(path, "config", "--get-regexp", r"^remote\..*\.url$") for path in repo_dirs.values()]
    return repo_keys(line.split(None, 1)[-1] for out in urls for line in out.splitlines() if line.strip())


def own_repo_keys(store) -> set:
    """Every repo whose code this private store holds, plus the remotes the server registered on
    store.own_repo_names."""
    if store.scope != "private":
        return set()
    rows = store.con.execute(
        "SELECT DISTINCT json_extract_string(body, '$.repo') FROM nodes "
        "WHERE type = 'CodeEntity' AND part = 'private'").fetchall()
    return repo_keys(r[0] for r in rows) | set(store.own_repo_names)


def is_own_pattern(body: dict, own: set) -> bool:
    """True if any repo this public node came from (its own, or one merged into it) is ours."""
    sources = [body.get("source_repo"), body.get("repo"), *(body.get("source_repos") or [])]
    return bool(own & repo_keys(s for s in sources if isinstance(s, str)))
