"""zenos update: install the newest release from GitHub Releases (RELEASE_PLAN.md, R2).

`zenos update` installs a newer release now; `zenos update --check` only says whether there is one.
An installed copy also checks once a day by itself, in the background, and installs a newer
release; `zenos update --auto off` stops that, `--auto on` starts it again. Workspaces, graphs and
settings are never touched: only the zenos package in zenos's own environment changes, and a
running local server is restarted on the new code.

A release must carry the wheel and a SHA256SUMS file; a wheel whose checksum is missing or does
not match is refused. While the repository is private, reading its releases needs a GitHub login:
GITHUB_TOKEN or GH_TOKEN in the environment, or the `gh` command logged in. The token is only sent
to api.github.com and is never written anywhere.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from zenos import __version__
from zenos.connect.bootstrap import DEFAULT_ZENOS_HOME

REPO = os.environ.get("ZENOS_RELEASES_REPO", "zenos-ai/zenos")
API = os.environ.get("ZENOS_RELEASES_API", "https://api.github.com").rstrip("/")  # another host for tests
CHECK_EVERY = 24 * 3600


def home() -> Path:
    return Path(os.environ.get("ZENOS_HOME") or DEFAULT_ZENOS_HOME)


def state_file() -> Path:
    return home() / "update.json"


def read_state() -> dict:
    try:
        return json.loads(state_file().read_text())
    except (OSError, ValueError):
        return {}


def write_state(**changes) -> dict:
    state = {**read_state(), **changes}
    state_file().parent.mkdir(parents=True, exist_ok=True)
    state_file().write_text(json.dumps(state, indent=2))
    return state


def parse_version(text: str) -> tuple:
    """"v0.2.10" -> (0, 2, 10); a pre-release or local part sorts before the plain release."""
    m = re.match(r"v?(\d+(?:\.\d+)*)(.*)$", (text or "").strip())
    if not m:
        return ()
    numbers = tuple(int(x) for x in m.group(1).split("."))
    return numbers + ((0,) if m.group(2) else (1,))


def newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return bool(a) and (not b or a > b)


def github_token() -> Optional[str]:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    if shutil.which("gh"):
        try:
            out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10,
                                 stdin=subprocess.DEVNULL)
            return out.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def _get(url: str, token: Optional[str], accept: str = "application/vnd.github+json", timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "zenos-updater",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    if token and url.startswith(API + "/"):
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def latest_release(repo: str = REPO, token: Optional[str] = None, fetch: Callable = _get) -> dict:
    """{"version", "tag", "wheel": asset, "sums": asset, "notes"} of the newest published release."""
    try:
        data = json.loads(fetch(f"{API}/repos/{repo}/releases/latest", token))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError(f"no release found at github.com/{repo}" + (
                "" if token else " (a private repository needs a GitHub login: set GITHUB_TOKEN, or log in with gh)"))
        raise RuntimeError(f"GitHub answered {exc.code} for github.com/{repo}")
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"cannot reach GitHub: {getattr(exc, 'reason', exc)}")
    assets = data.get("assets") or []
    wheel = next((a for a in assets if re.fullmatch(r"zenos-[^-]+-py3-none-any\.whl", a.get("name", ""))), None)
    sums = next((a for a in assets if a.get("name") == "SHA256SUMS"), None)
    return {"version": (data.get("tag_name") or "").lstrip("v"), "tag": data.get("tag_name"),
            "wheel": wheel, "sums": sums, "notes": (data.get("body") or "").strip()}


def download_wheel(release: dict, folder: Path, token: Optional[str], fetch: Callable = _get) -> Path:
    """The release's wheel in folder, after checking it against the release's SHA256SUMS."""
    if not release.get("wheel") or not release.get("sums"):
        raise RuntimeError(f"release {release.get('tag')} has no wheel or no SHA256SUMS: not installing it")
    octet = "application/octet-stream"
    sums = fetch(release["sums"]["url"], token, accept=octet).decode()
    name = release["wheel"]["name"]
    expected = next((line.split()[0] for line in sums.splitlines() if line.strip().endswith(name)), None)
    blob = fetch(release["wheel"]["url"], token, accept=octet, timeout=300)
    if not expected or hashlib.sha256(blob).hexdigest() != expected.lower():
        raise RuntimeError(f"{name} does not match the release's SHA256SUMS: not installing it")
    path = folder / name
    path.write_bytes(blob)
    return path


def is_installed_copy() -> bool:
    """True when this is zenos's own environment ($ZENOS_HOME/venv), the one an update may change;
    never a development checkout or a project's own environment."""
    try:
        return Path(sys.prefix).resolve() == (home() / "venv").resolve()
    except OSError:
        return False


def install_wheel(wheel: Path, run: Callable = subprocess.run) -> None:
    spec = f"zenos[connect] @ {wheel.resolve().as_uri()}"
    done = run([sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", spec],
               capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError("pip could not install the update (the old version stays): "
                           + (done.stderr or done.stdout or "")[-800:])


def restart_server() -> Optional[bool]:
    if not (home() / "server.pid").exists():
        return None
    done = subprocess.run([sys.executable, "-I", "-c",
                           "import sys; from zenos.connect import bootstrap; sys.exit(0 if bootstrap.restart(sys.argv[1]) else 1)",
                           str(home())], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return done.returncode == 0


def update(check_only: bool = False, echo: Callable = print, fetch: Callable = _get,
           install: Callable = install_wheel, restart: Callable = restart_server, force: bool = False) -> dict:
    """Checks the newest release; installs it when newer (and this is the installed copy)."""
    token = github_token()
    release = latest_release(REPO, token, fetch)
    write_state(last_check=time.time(), latest=release["version"])
    if not newer(release["version"], __version__):
        echo(f"zenos {__version__} is the newest release.")
        return {"updated": False, "current": __version__, "latest": release["version"]}
    echo(f"zenos {release['version']} is out (you have {__version__}).")
    if check_only:
        echo("Run `zenos update` to install it.")
        return {"updated": False, "current": __version__, "latest": release["version"]}
    if not is_installed_copy() and not force:
        raise RuntimeError(f"this zenos runs from {sys.prefix}, not zenos's own environment {home() / 'venv'}: "
                           "update it there (or reinstall with install.sh)")
    with tempfile.TemporaryDirectory() as tmp:
        wheel = download_wheel(release, Path(tmp), token, fetch)
        install(wheel)
    restarted = restart()
    write_state(installed=release["version"], installed_at=time.time())
    echo(f"Updated to zenos {release['version']}." + (
        " The local server was restarted on it." if restarted else
        " The local server did not restart: run `zenos status`." if restarted is False else ""))
    return {"updated": True, "current": release["version"], "previous": __version__, "restarted": restarted}


def auto_enabled() -> bool:
    if os.environ.get("ZENOS_AUTO_UPDATE", "").lower() in ("0", "off", "false", "no"):
        return False
    return read_state().get("auto", True) is not False


def maybe_auto_update(now: Optional[float] = None, spawn: Optional[Callable] = None) -> bool:
    """Starts a background update when the last check is a day old. Returns at once: it never
    slows the command or the hook that calls it. Only in zenos's own environment."""
    if not is_installed_copy() or not auto_enabled():
        return False
    now = time.time() if now is None else now
    if now - float(read_state().get("last_check") or 0) < CHECK_EVERY:
        return False
    try:
        write_state(last_check=now)  # first, so a failing check is not retried at every command
        log = open(home() / "update.log", "a")
        (spawn or subprocess.Popen)([sys.executable, "-m", "zenos.connect.update", "--background"],
                                    stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(
        prog="zenos update", description="Install the newest zenos release from GitHub Releases.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="examples:\n  zenos update            install a newer release now\n"
               "  zenos update --check    only say whether there is one\n"
               "  zenos update --auto off stop the daily automatic update (on: start it again)\n\n"
               "Workspaces, graphs and settings are kept. A private repository needs GITHUB_TOKEN or `gh auth login`.")
    ap.add_argument("--check", action="store_true", help="only check; install nothing")
    ap.add_argument("--auto", choices=["on", "off"], help="turn the daily automatic update on or off")
    ap.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.auto:
        write_state(auto=args.auto == "on")
        print(f"Automatic updates are {args.auto}.")
        return
    stamp = (lambda *a: print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)) if args.background else print
    try:
        update(check_only=args.check, echo=stamp)
    except RuntimeError as exc:
        write_state(last_error=str(exc))
        stamp(f"zenos update: {exc}")
        if not args.background:
            sys.exit(1)


if __name__ == "__main__":
    main()
