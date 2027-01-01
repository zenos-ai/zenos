"""zenos.connect.http_client - the tiny HTTP client hooks.py and mcp_server.py use to reach
zenos.connect.server. Stdlib only (urllib), deliberately not the `requests` library: every hook
call is a fresh "python -m zenos.connect.hooks <event>" subprocess, so its own import cost is
pure overhead on top of the actual request - `import requests` alone measured ~120ms of process
startup against a ~30ms bare interpreter, nearly the entire gap against Phase 12's own 70-95ms
hook-latency figure (orggraph's hooks called its sqlite store in-process, no HTTP library at
all). `urllib.request` is already loaded by the interpreter's own startup path, so it costs
nothing extra here.
"""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional


def _read_error_body(exc: urllib.error.HTTPError) -> Optional[dict]:
    """A 4xx HTTPError (the server understood the request and is deliberately refusing it) still
    carries a body - every endpoint in this codebase that returns one of those returns
    jsonify({"error": ...}, code), so that body is more useful to a caller than a bare
    ConnectionError (Mo, 2026-12-06: zenos push needs the actual {"error", "leaks"} a 400 from
    /push carries, not just "something went wrong"). A 5xx (something broke server-side, the
    body isn't a reliable "no") still raises, same as always - so does a 4xx whose body isn't
    JSON."""
    if not (400 <= exc.code < 500):
        return None
    try:
        return json.loads(exc.read())
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None


def _member_key(url: str) -> Optional[str]:
    """This person's key for a company server they joined (zenos.connect.team_keys)."""
    from zenos.connect import team_keys
    return team_keys.key_for(url)


def post(url: str, body: dict, timeout: int = 10, *, bearer: Optional[str] = None,
         extra_headers: Optional[dict] = None) -> Optional[dict]:
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json", **(extra_headers or {})}
    bearer = bearer or _member_key(url)
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = _read_error_body(exc)
        if body is not None:
            return body
        raise ConnectionError(str(exc)) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ConnectionError(str(exc)) from exc


def get(url: str, params: Optional[dict] = None, timeout: int = 10, *, bearer: Optional[str] = None) -> dict:
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    headers = {"Accept-Encoding": "gzip"}
    bearer = bearer or _member_key(url)
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip" or data.startswith(b"\x1f\x8b"):
                data = gzip.decompress(data)
            return json.loads(data)
    except urllib.error.HTTPError as exc:
        body = _read_error_body(exc)
        if body is not None:
            return body
        raise ConnectionError(str(exc)) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ConnectionError(str(exc)) from exc
