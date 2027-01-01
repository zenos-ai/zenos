"""zenos.connect.bootstrap - `zenos init`'s "first run on a machine" step: starts the one local
zenos server that holds the organisation's (or solo developer's) graph and every repo connected
to it (MVP_STATUS_AND_PLAN.md section 8, "Item 2 design"). zenos.connect.server is the real,
separate OS process this starts - never the in-process werkzeug server zenos.demo.runner uses for
benchmark sprints, which exists only to avoid a subprocess per session in that harness.

ensure_server() is idempotent and the only entry point: given an org name and one repo to
register, it starts the server if none is running at the given port, reuses it if one already is.
A newly added repo on an already-running server is registered live, through the server's own
/repos endpoint (Mo, 2026-12-06: must not restart - a session already running against another
repo must keep running) - the server picks up config.json's repos only at startup, so this also
writes it to disk first, for a future restart to see the same repo without re-registering it."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

DEFAULT_ZENOS_HOME = Path.home() / ".zenos"
DEFAULT_PORT = 8787
INDEX_TIMEOUT = 1800  # a first index of a real repo takes longer than an ordinary request's 10 s


def _config_path(zenos_home: Path) -> Path:
    return zenos_home / "config.json"


def _pid_path(zenos_home: Path) -> Path:
    return zenos_home / "server.pid"


def _log_path(zenos_home: Path) -> Path:
    return zenos_home / "server.log"


def is_listening(server_url: str, timeout: float = 1.0) -> bool:
    """True if anything answers /healthz at all - a server process is up, whether or not its
    embed model has finished loading yet. What ensure_server checks to decide whether a server
    needs starting; is_ready is the stronger, slower-to-flip condition used to wait before
    actually sending traffic."""
    try:
        with urllib.request.urlopen(server_url + "/healthz", timeout=timeout):
            return True
    except Exception:
        return False


def is_ready(server_url: str, timeout: float = 1.0) -> bool:
    """True once the server is not just listening but ready - its embed model has finished
    loading (zenos.connect.server warms it on its own thread at startup), so the first real
    /prompt call it serves never pays that cold-load cost itself."""
    try:
        with urllib.request.urlopen(server_url + "/healthz", timeout=timeout) as resp:
            return json.loads(resp.read()).get("ready", False)
    except Exception:
        return False


def _wait_ready(server_url: str, timeout: float = 60) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_ready(server_url):
            return
        time.sleep(0.5)
    raise RuntimeError(f"zenos server at {server_url} never became ready within {timeout}s "
                        f"(see its log for why)")


def _read_pid(zenos_home: Path) -> Optional[int]:
    pid_path = _pid_path(zenos_home)
    if not pid_path.exists():
        return None
    try:
        return int(pid_path.read_text().strip())
    except ValueError:
        return None


def stop_server(zenos_home: Path) -> None:
    """Stops a server this module started, if its pid file names a live process. A no-op if
    nothing is running - safe to call before every start."""
    pid = _read_pid(zenos_home)
    pid_path = _pid_path(zenos_home)
    if pid is None:
        return
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            time.sleep(0.25)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
    except ProcessLookupError:
        pass
    pid_path.unlink(missing_ok=True)


def start_server(zenos_home: Path, port: int = DEFAULT_PORT, python: Optional[str] = None,
                 ready_timeout: float = 300) -> None:
    """Starts zenos.connect.server as its own detached process, pointed at
    zenos_home/config.json, and waits for it to answer /healthz. Does not check whether one is
    already running - callers go through ensure_server() for that.

    ready_timeout defaults generously (5 minutes): a genuinely first run on a machine has the
    embed model's one-time download (the MiniLM onnx weights, tens of MB) on this same wait, and
    that can be slow on a bad connection - every later start reuses the cache and is quick."""
    python = python or sys.executable
    config_path = _config_path(zenos_home)
    log_path = _log_path(zenos_home)
    server_url = f"http://127.0.0.1:{port}"
    with open(log_path, "ab") as log_file:
        kwargs = {"cwd": str(zenos_home), "stdout": log_file, "stderr": log_file, "stdin": subprocess.DEVNULL}
        if sys.platform != "win32":
            kwargs["start_new_session"] = True  # survives the `zenos init` process exiting
        proc = subprocess.Popen(
            [python, "-m", "zenos.connect.server", "--config", str(config_path), "--port", str(port)],
            **kwargs,
        )
    _pid_path(zenos_home).write_text(str(proc.pid))
    try:
        _wait_ready(server_url, timeout=ready_timeout)
    except RuntimeError:
        raise RuntimeError(f"zenos server failed to start - see {log_path}") from None


def ensure_server(
    org: str, repo_name: Optional[str] = None, repo_path: Optional[str] = None,
    zenos_home: Optional[str] = None, port: int = DEFAULT_PORT, python: Optional[str] = None,
) -> dict:
    """The one thing `zenos init` calls before init_workspace(). Creates zenos_home (default
    ~/.zenos) and its config.json on first use, starts the server if it isn't already answering
    at this port, and registers repo_name -> repo_path (an absolute path) if given and not
    already there - live, through /repos, if the server was already running (never a restart:
    another session may be using it); written to config.json either way, for a future restart.

    Returns {"server_url", "zenos_home", "started": bool, "repo_added": bool, "index": dict or
    None (the new repo's own code/docs counts, whenever repo_added - the server never indexes a
    repo on its own, whether this call started it fresh or found it already running, so this
    always asks for it through /repos once the server is ready either way)}."""
    home = Path(zenos_home) if zenos_home else DEFAULT_ZENOS_HOME
    home.mkdir(parents=True, exist_ok=True)
    server_url = f"http://127.0.0.1:{port}"

    config_path = _config_path(home)
    if config_path.exists():
        config = json.loads(config_path.read_text())
    else:
        config = {"org": org, "private": "private.duckdb", "repos": {}, "zns_dir": str(home / "zns")}
    config["server_port"] = port

    repo_added = False
    if repo_name:
        existing = config.setdefault("repos", {})
        if existing.get(repo_name) != repo_path:
            existing[repo_name] = repo_path
            repo_added = True
    config_path.write_text(json.dumps(config, indent=2))

    if config.get("zns_dir"):
        from zenos.store import zns
        zns.ensure_gitattributes(config["zns_dir"])

    listening = is_listening(server_url)
    started = False
    if not listening:
        stop_server(home)  # clears a stale pid file left by a process that's already gone
        start_server(home, port=port, python=python)
        started = True
    else:
        _wait_ready(server_url)

    index = None
    if repo_added:
        from zenos.connect import http_client
        try:
            index = http_client.post(server_url + "/repos", {"name": repo_name, "path": repo_path},
                                     timeout=INDEX_TIMEOUT)
        except ConnectionError:
            # Not left registered without an index: the next `zenos init` must try again.
            del config["repos"][repo_name]
            config_path.write_text(json.dumps(config, indent=2))
            raise

    return {"server_url": server_url, "zenos_home": str(home), "started": started,
            "repo_added": repo_added, "index": index}


def restart(zenos_home: Optional[str] = None, port: int = DEFAULT_PORT) -> bool:
    """Restarts the server a pid file in zenos_home names, with this interpreter - what install.sh
    runs after an upgrade, since a running process keeps the code it started with. False (and
    nothing happens) if this home has no server running."""
    home = Path(zenos_home) if zenos_home else DEFAULT_ZENOS_HOME
    pid = _read_pid(home)
    if pid is None or not is_listening(f"http://127.0.0.1:{port}"):
        return False
    stop_server(home)
    start_server(home, port=port)
    return True
