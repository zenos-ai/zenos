"""zenos.connect.client - a self-healing wrapper over zenos.connect.http_client for hooks.py,
mcp_server.py, and any CLI command that reaches zenos.connect.server (Mo, 2026-12-06: "if the
server is not running (e.g. after a reboot), the first hook or CLI call starts it and waits for
ready, instead of failing").

Sits one layer above http_client (which stays a dumb wire client, deliberately stdlib-only - see
its own docstring) because self-healing needs the caller's config (org, zenos_home), which
http_client never sees. A ConnectionError against a LOCAL server (config["zenos_home"] set, and
the url is 127.0.0.1/localhost) almost always means the process just isn't running, not that a
live one is slow - zenos.connect.bootstrap.ensure_server's own /healthz polling already covers
"slow to warm up" by waiting for ready before this would even be called. A workspace connected to
someone else's server (--server-url given explicitly to `zenos init`, so config has no
zenos_home) is left alone: there's nothing local to restart."""
from __future__ import annotations

import urllib.parse
from typing import Optional

from zenos.connect import http_client


def _is_local(url: str) -> bool:
    return urllib.parse.urlparse(url).hostname in ("127.0.0.1", "localhost")


def _self_heal(server_url: str, config: dict) -> bool:
    zenos_home = config.get("zenos_home")
    org = config.get("org")
    if not zenos_home or not org or not _is_local(server_url):
        return False
    from zenos.connect import bootstrap

    port = urllib.parse.urlparse(server_url).port or bootstrap.DEFAULT_PORT
    try:
        bootstrap.ensure_server(org, zenos_home=zenos_home, port=port)
        return True
    except Exception:
        return False


def post(server_url: str, path: str, body: dict, config: dict, timeout: int = 10,
         as_person: bool = False) -> Optional[dict]:
    """as_person: only the person's own commands (zenos.connect.person) - never hooks or the MCP server."""
    extra = {}
    if as_person:
        from zenos.connect import person
        extra = {"extra_headers": person.headers()}
    try:
        return http_client.post(server_url + path, body, timeout=timeout, **extra)
    except ConnectionError:
        if _self_heal(server_url, config):
            return http_client.post(server_url + path, body, timeout=timeout, **extra)
        raise


def get(server_url: str, path: str, config: dict, params: Optional[dict] = None, timeout: int = 10) -> dict:
    try:
        return http_client.get(server_url + path, params=params, timeout=timeout)
    except ConnectionError:
        if _self_heal(server_url, config):
            return http_client.get(server_url + path, params=params, timeout=timeout)
        raise
