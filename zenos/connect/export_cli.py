"""zenos.connect.export_cli - `zenos export`: writes .zns on demand (the server already does
this automatically at session end). A thin client of zenos.connect.server's /export - the server
is the one process that has the private DuckDB file open, so export runs there, not here.
"""
from __future__ import annotations

import sys


def main():
    import argparse

    from zenos.connect import client, config as config_mod

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", default=None, help="Defaults to walking up from the current "
                    "directory to find .zenos.json (same as `zenos init` connected).")
    ap.add_argument("--zns-dir", default=None, help="Overrides the server's own configured "
                    "zns_dir for this one export.")
    args = ap.parse_args()

    config = config_mod.find_config(args.workspace)
    if config is None:
        print("zenos export: no .zenos.json found - run `zenos init` in this workspace first", file=sys.stderr)
        sys.exit(1)

    server_url = config_mod.server_url(config)
    body = {"zns_dir": args.zns_dir} if args.zns_dir else {}
    try:
        result = client.post(server_url, "/export", body, config)
    except ConnectionError as exc:
        print(f"zenos export: could not reach the zenos server at {server_url}: {exc}", file=sys.stderr)
        sys.exit(1)
    if "error" in result:
        print(f"zenos export: {result['error']}", file=sys.stderr)
        sys.exit(1)

    print(f"Exported {result['nodes']} node(s), {result['edges']} edge(s)"
          + (f", {len(result['deleted'])} deletion(s) recorded" if result.get("deleted") else "") + ".")


if __name__ == "__main__":
    main()
