"""zenos.connect.person - what only a person does, and the key that shows a request comes from one.

Some actions are a person's: objectives and KPIs, team mode and team runs, approving notes as
skills, confirming notes, correcting labels, publishing, and R&D's decisions. The person's key is
a random secret in their home folder (outside every project). The person's own zenos commands and
the dashboard opened with `zenos dashboard` send it; the server, once a key is registered, refuses
those actions without it.

Agents run as the same computer user, so they could read the file. zenos's check before every
tool call (all connected tools: Claude Code, Codex, Antigravity, Grok Build) refuses any call
that names the key's folder, and the old check on the commands' own words stays as well. That is
a strong rail, not a lock: an agent that hides the path (encodes it, builds it piece by piece)
gets past it - only running agents as another computer user closes that.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from pathlib import Path
from typing import Optional

HEADER = "X-Zenos-Person"
META_KEY = "person_key_sha256"

# POST routes only a person may call, on the private server.
ROUTES = re.compile(
    r"^/api/(?:goals(?:/withdraw)?|team-mode|public-search/(?:setting|find)|learn/(?:approve|drop|remove|setting)|labels/correct"
    r"|notes/[^/]+/confirm|lessons/(?:decide|published)|(?:runs/[^/]+/)?rd/(?:adopt|accept|reject|decide|experiments/[^/]+/(?:accept|reject|prepare|finish)))$")


def home() -> Path:
    return Path(os.environ.get("ZENOS_PERSON_HOME") or Path.home() / ".zenos" / "person")


def key_path() -> Path:
    return home() / "key"


def key(create: bool = True) -> Optional[str]:
    """The person's key, made on first use (readable by this computer user only)."""
    path = key_path()
    try:
        return path.read_text().strip() or None
    except OSError:
        if not create:
            return None
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    value = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    return value


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def headers() -> dict:
    value = key(create=False)
    return {HEADER: value} if value else {}


def _strings(value) -> list:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def touches_key(tool_input) -> bool:
    """Whether a tool call names the key's folder (any tool: a file read, a search, a shell
    command), or a pattern under zenos's home folder that could match it."""
    folder = str(home())
    near = re.compile(r"\.zenos[/\\]+(?:person\b|[^\s'\"]*[*?\[{])", re.I)
    for text in _strings(tool_input):
        if folder in text or near.search(text) or "ZENOS_PERSON_HOME" in text:
            return True
    return False
