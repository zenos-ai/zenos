"""zenos.connect.config - find a workspace's connection to its zenos server (client side only).

Ported from orggraph 0.2.0's workspace.py find_config(), generalized: the private/public DuckDB
stores stay server-side (zenos.connect.server is the one writer); a hook or MCP client only ever
needs this server's URL and the workspace's own repo layout (for git-diff checkpoints), never a
store path.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

CONFIG_NAME = ".zenos.json"
DEFAULT_PUBLIC_URL = "https://graph.zenos.ai"


def find_config(start: Optional[str] = None) -> Optional[dict]:
    """Walks up from start (or ZENOS_WORKSPACE / CLAUDE_PROJECT_DIR / cwd) looking for
    .zenos.json. Returns its contents plus "workspace" (the directory it was found in), or None."""
    candidates = [os.environ.get("ZENOS_WORKSPACE"), os.environ.get("CLAUDE_PROJECT_DIR"), start, os.getcwd()]
    for base in candidates:
        if not base:
            continue
        path = Path(base).resolve()
        while True:
            config_path = path / CONFIG_NAME
            if config_path.exists():
                data = json.loads(config_path.read_text())
                data["workspace"] = str(path)
                return data
            if path.parent == path:
                break
            path = path.parent
    return None


def server_url(config: dict) -> str:
    return os.environ.get("ZENOS_SERVER_URL") or config.get("server_url") or "http://127.0.0.1:8787"


def public_url(config: Optional[dict] = None, default: Optional[str] = None) -> str:
    """Public graph URL: explicit environment override, workspace config, then the hosted public graph."""
    value = (os.environ.get("ZENOS_PUBLIC_URL") or (config or {}).get("public_url")
             or default or DEFAULT_PUBLIC_URL)
    return value.rstrip("/")


def dev_override(config: dict) -> Optional[str]:
    """An explicit developer-name override, if any - takes priority over git's own user.name
    (zenos.work.git_changes.developer's own fallback order)."""
    return os.environ.get("ZENOS_DEV") or config.get("dev")


def repo_dirs(config: dict) -> dict:
    """{name: absolute path} for every repo folder in this workspace that is actually a git
    checkout. .git is a folder in a plain clone and a file in a git worktree or a submodule
    (2026-12-22: a worktree was taken for a folder without git, and its changes were missed)."""
    workspace = config["workspace"]
    out = {}
    for name, folder in (config.get("repos") or {}).items():
        path = Path(workspace) / folder
        if (path / ".git").exists():
            out[name] = str(path)
    return out
