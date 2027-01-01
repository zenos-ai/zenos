"""Rotate or revoke this install's public graph API key."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path


def _write_private(path: Path, data: dict) -> None:
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(data, indent=2) + "\n")
    os.replace(temp, path)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def main():
    import argparse

    from zenos.connect import config as config_mod, http_client
    from zenos.public.register_cli import credentials_path

    ap = argparse.ArgumentParser(prog="zenos key")
    ap.add_argument("action", choices=("rotate", "revoke"))
    ap.add_argument("--zenos-home", default=None)
    ap.add_argument("--public-url", default=None)
    args = ap.parse_args()
    path = credentials_path(args.zenos_home)
    if not path.exists():
        ap.error(f"no public graph credentials found at {path}")
    creds = json.loads(path.read_text())
    config = config_mod.find_config()
    url = args.public_url or config_mod.public_url(config, creds.get("public_url"))
    try:
        result = http_client.post(url + "/account/" + args.action,
                                  {"username": creds["username"], "api_key": creds["api_key"]})
    except ConnectionError as exc:
        print(f"zenos key: could not reach {url}: {exc}", file=sys.stderr)
        raise SystemExit(1)
    if "error" in result:
        print(f"zenos key: {result['error']}", file=sys.stderr)
        raise SystemExit(1)
    if args.action == "rotate":
        creds["api_key"] = result["api_key"]
        creds["public_url"] = url
        _write_private(path, creds)
        print("Public graph API key rotated and saved with owner-only permissions.")
    else:
        path.unlink()
        print("Public graph API key revoked and local credentials removed.")


if __name__ == "__main__":
    main()
