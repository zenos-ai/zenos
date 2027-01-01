"""zenos.public.register_cli - `zenos register`: a username and a fresh API key, once. The key
is stored locally - outside .zns and outside any git-tracked folder, with owner-only file
permissions (Mo, 2026-12-06) - never printed again after this run, never sent anywhere except in
a `zenos push` request.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

CREDENTIALS_NAME = "public_credentials.json"
DEFAULT_PUBLIC_URL = "https://graph.zenos.ai"


def claim_code(claim_hash: str) -> str:
    """The short code shown both in the terminal and on the sign-in page (zenos.public.signin)."""
    return claim_hash[:4].upper() + "-" + claim_hash[4:8].upper()


def credentials_path(zenos_home: "str | Path | None" = None) -> Path:
    from zenos.connect import bootstrap

    home = Path(zenos_home) if zenos_home else bootstrap.DEFAULT_ZENOS_HOME
    return home / CREDENTIALS_NAME


def save_credentials(username: str, api_key: str, public_url: str, zenos_home=None) -> Path:
    cred_path = credentials_path(zenos_home)
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(cred_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as fh:
        json.dump({"username": username, "api_key": api_key, "public_url": public_url}, fh, indent=2)
    os.chmod(cred_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600 - owner read/write only
    return cred_path


def sign_in(public_url: str, nickname=None, *, open_browser=None, post=None, wait=2.0,
            timeout=600.0, sleep=None, echo=print) -> dict:
    """The browser sign-in (zenos.public.signin): returns {"username", "api_key"}."""
    import hashlib
    import secrets
    import time
    import urllib.parse
    import webbrowser

    from zenos.connect import http_client

    post = post or http_client.post
    sleep = sleep or time.sleep
    claim = secrets.token_urlsafe(32)
    claim_hash = hashlib.sha256(claim.encode()).hexdigest()
    query = {"claim_hash": claim_hash}
    if nickname:
        query["nickname"] = nickname
    url = f"{public_url}/signin?{urllib.parse.urlencode(query)}"
    echo(f"Sign in with GitHub or Google in your browser. Check that the page shows the code {claim_code(claim_hash)}.")
    echo(f"If no browser opened, open this address: {url}")
    (open_browser or webbrowser.open)(url)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = post(public_url + "/signin/claim", {"claim": claim})
        if result.get("status") == "signed_in":
            return result
        if "error" in result:
            raise RuntimeError(result["error"])
        sleep(wait)
    raise TimeoutError("no sign-in within 10 minutes; run zenos register again")


def main():
    import argparse

    from zenos.connect import config as config_mod, http_client

    ap = argparse.ArgumentParser(
        description="Get your key for the public graph: sign in with GitHub or Google in your browser; "
                    "zenos saves the key for you.",
        epilog="examples:\n  zenos register\n  zenos register --username your-nickname\n"
               "Signing in again with the same account gives you a new key (the old one stops working).",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--username", default=None, help="The nickname you would like (never an e-mail "
                    "address). Without it you get your GitHub name, or one made for you.")
    ap.add_argument("--public-url", default=None)
    ap.add_argument("--zenos-home", default=None)
    ap.add_argument("--workspace", default=None, help="Workspace whose .zenos.json may set public_url.")
    args = ap.parse_args()
    workspace_config = config_mod.find_config(args.workspace)
    public_url = (args.public_url or config_mod.public_url(workspace_config, DEFAULT_PUBLIC_URL)).rstrip("/")

    try:
        if args.username:
            result = http_client.post(public_url + "/register", {"username": args.username})
            if result.get("signin"):  # the server gives keys through sign-in only
                result = sign_in(public_url, args.username)
        elif http_client.get(public_url + "/healthz").get("signin"):
            result = sign_in(public_url)
        else:
            print("zenos register: this server has no sign-in; give a nickname with --username", file=sys.stderr)
            sys.exit(2)
    except ConnectionError as exc:
        print(f"zenos register: could not reach the public service at {public_url}: {exc}", file=sys.stderr)
        sys.exit(1)
    except (RuntimeError, TimeoutError) as exc:
        print(f"zenos register: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nzenos register: stopped; no key was saved.", file=sys.stderr)
        sys.exit(130)
    if "error" in result:
        print(f"zenos register: {result['error']}", file=sys.stderr)
        sys.exit(1)

    cred_path = save_credentials(result["username"], result["api_key"], public_url, args.zenos_home)
    print(f"Registered as {result['username']!r}.")
    print(f"Key stored at {cred_path} (owner-only permissions) - never in .zns, never in git.")


if __name__ == "__main__":
    main()
