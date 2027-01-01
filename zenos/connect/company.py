"""Start a company's zenos server from its environment (RELEASE_PLAN.md, R4; deploy/company).

    python -m zenos.connect.company --data /data

Settings, all from the environment:
  ZENOS_ORG                 the organisation's name
  ZENOS_REPOS               the team's repositories, "name=git address" separated by commas
  ZENOS_GIT_TOKEN           a read-only token when those repositories are private (never stored)
  ZENOS_PUBLIC_URL          the public graph to learn from (optional)
  ZENOS_TEAM_ADMIN_TOKEN    the administrator's token for adding members and backups
  ZENOS_REPO_PULL_MINUTES   how often the repositories are pulled (default 60)

<data>/server.json is written on the first start and brought in line with these settings at
every start (other values in it are kept); the graph is <data>/private.duckdb, the repositories'
copies <data>/repos/<name>. Every request needs a member's key (zenos.connect.members).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from zenos.connect.repo_sync import parse_sources


def write_config(data_dir) -> Path:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "server.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    org = os.environ.get("ZENOS_ORG") or config.get("org")
    if not org:
        raise SystemExit("zenos company server: set ZENOS_ORG to the organisation's name")
    sources = parse_sources(os.environ.get("ZENOS_REPOS", "")) or config.get("repo_sources") or {}
    config.update({
        "org": org, "private": config.get("private") or "private.duckdb", "members_required": True,
        "repo_sources": sources, "repos": {name: f"repos/{name}" for name in sources},
        "repo_pull_interval_seconds": max(1, int(os.environ.get("ZENOS_REPO_PULL_MINUTES", "60"))) * 60,
    })
    if os.environ.get("ZENOS_PUBLIC_URL"):
        config["public_url"] = os.environ["ZENOS_PUBLIC_URL"]
    path.write_text(json.dumps(config, indent=2))
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="/data")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args(argv)
    if not os.environ.get("ZENOS_TEAM_ADMIN_TOKEN"):
        print("zenos company server: ZENOS_TEAM_ADMIN_TOKEN is not set; nobody can add members", file=sys.stderr)
    path = write_config(args.data)
    from zenos.connect import server
    sys.argv = ["zenos serve", "--config", str(path), "--host", args.host, "--port", str(args.port)]
    server.main()


if __name__ == "__main__":
    main()
