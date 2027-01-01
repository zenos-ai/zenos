"""This person's member keys for company servers (zenos.connect.members), one per server address,
in ~/.zenos/team_keys.json (readable only by them). zenos.connect.http_client sends the right one
with every request to that server, so hooks, the tool server and commands need nothing else.
Standard library only, like http_client."""
from __future__ import annotations

import json
import os
import stat
import urllib.parse
from pathlib import Path
from typing import Optional


def path() -> Path:
    return Path(os.environ.get("ZENOS_HOME") or Path.home() / ".zenos") / "team_keys.json"


def origin(url: str) -> str:
    p = urllib.parse.urlparse(url)
    port = p.port or {"https": 443, "http": 80}.get(p.scheme)
    return f"{p.scheme}://{(p.hostname or '').lower()}:{port}"


def _read() -> dict:
    try:
        return json.loads(path().read_text())
    except (OSError, ValueError):
        return {}


def key_for(url: str) -> Optional[str]:
    if not url:
        return None
    return _read().get(origin(url))


def save(url: str, key: str) -> Path:
    keys = _read()
    keys[origin(url)] = key
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as fh:
        json.dump(keys, fh, indent=2)
    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    return target


def remove(url: str) -> bool:
    keys = _read()
    if keys.pop(origin(url), None) is None:
        return False
    target = path()
    fd = os.open(target, os.O_WRONLY | os.O_TRUNC)
    with os.fdopen(fd, "w") as fh:
        json.dump(keys, fh, indent=2)
    return True
