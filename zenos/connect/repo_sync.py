"""A company server's own copies of the team's repositories (RELEASE_PLAN.md, R4).

The server config's "repo_sources" ({name: git address}) lists them; each is cloned into the
folder its "repos" entry names, pulled every "repo_pull_interval_seconds" (default 3600), and its
code and documents are read into the graph again when its commit changed. Agents' own changes
reach the graph from their hooks, as before; this keeps the server's picture of the shared
branches current.

A private repository needs a read-only token in ZENOS_GIT_TOKEN (the server's environment): git
gets it through GIT_ASKPASS from that variable, so it is never written to disk, into the address
or into a log.
"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

HEAD_KEY = "repo_head:"


def parse_sources(text: str) -> dict:
    """"backend=https://github.com/acme/backend.git, web=git@github.com:acme/web.git" -> dict."""
    out = {}
    for part in (text or "").replace("\n", ",").split(","):
        if "=" in part:
            name, url = part.split("=", 1)
            if name.strip() and url.strip():
                out[name.strip()] = url.strip()
    return out


def _askpass() -> str:
    """A script that prints $ZENOS_GIT_TOKEN for git's password prompt (it holds no token)."""
    path = Path(tempfile.gettempdir()) / "zenos-git-askpass.sh"
    if not path.exists():
        path.write_text('#!/bin/sh\ncase "$1" in Username*) echo "${ZENOS_GIT_USERNAME:-x-access-token}" ;; '
                        '*) echo "$ZENOS_GIT_TOKEN" ;; esac\n')
        path.chmod(stat.S_IRWXU)
    return str(path)


def git_env() -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if os.environ.get("ZENOS_GIT_TOKEN"):
        env["GIT_ASKPASS"] = _askpass()
    return env


def _git(args, cwd=None, timeout=600) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, env=git_env(), capture_output=True, text=True, timeout=timeout)


def head(path) -> str:
    out = _git(["rev-parse", "HEAD"], cwd=path)
    return out.stdout.strip() if out.returncode == 0 else ""


def fetch(name: str, url: str, path) -> dict:
    """Clone when missing, else fast-forward to the remote's branch. Never prints the token:
    git's own error text is reduced to its first line."""
    path = Path(path)
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        out = _git(["clone", "--quiet", url, str(path)])
    else:
        out = _git(["pull", "--quiet", "--ff-only"], cwd=path)
    if out.returncode != 0:
        first = (out.stderr.strip().splitlines() or ["git failed"])[0][:200]
        return {"name": name, "ok": False, "error": first}
    return {"name": name, "ok": True, "head": head(path)}


def sync_once(config: dict, store, lock, index_repo, log=None) -> list:
    """Fetch every source; read a repo into the graph again when its commit changed."""
    results = []
    for name, url in (config.get("repo_sources") or {}).items():
        path = config["repos"].get(name)
        if not path:
            continue
        result = fetch(name, url, path)
        if result["ok"]:
            with lock:
                row = store.con.execute("SELECT value FROM store_meta WHERE key = ?", [HEAD_KEY + name]).fetchone()
            if not row or row[0] != result["head"]:
                index_repo(name, path)
                with lock:
                    store.con.execute("DELETE FROM store_meta WHERE key = ?", [HEAD_KEY + name])
                    store.con.execute("INSERT INTO store_meta VALUES (?, ?)", [HEAD_KEY + name, result["head"]])
                result["indexed"] = True
        if log:
            log(result)
        results.append(result)
    return results


def start(config: dict, store, lock, index_repo, log=None):
    """Sync now, then every repo_pull_interval_seconds, on a background thread."""
    if not config.get("repo_sources"):
        return None
    every = max(60, int(config.get("repo_pull_interval_seconds", 3600)))
    stop = threading.Event()

    def loop():
        while True:
            try:
                sync_once(config, store, lock, index_repo, log)
            except Exception as exc:  # the next round tries again
                if log:
                    log({"ok": False, "error": type(exc).__name__})
            if stop.wait(every):
                return

    threading.Thread(target=loop, daemon=True, name="zenos-repo-sync").start()
    return stop
