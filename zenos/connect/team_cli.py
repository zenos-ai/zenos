"""`zenos join` (a team member) and `zenos members` (the team's administrator) for a company server
(zenos.connect.members)."""
from __future__ import annotations

import argparse
import getpass
import os
import sys


def join_main(argv=None, read_key=None):
    ap = argparse.ArgumentParser(
        prog="zenos join", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Join your company's zenos server with the member key your administrator gave you. "
                    "The key is kept in ~/.zenos/team_keys.json, readable only by you.",
        epilog="examples:\n  zenos join https://zenos.your-company.example\n"
               "then, in each project folder:\n  zenos init --server-url https://zenos.your-company.example")
    ap.add_argument("server_url", help="the server's address")
    args = ap.parse_args(argv)
    from zenos.connect import http_client, team_keys

    url = args.server_url.rstrip("/")
    key = (read_key or (lambda: getpass.getpass("Member key (it is not shown as you type): ")))().strip()
    if not key:
        print("zenos join: no key given", file=sys.stderr)
        sys.exit(2)
    try:
        who = http_client.get(url + "/api/team/whoami", bearer=key)
    except ConnectionError as exc:
        print(f"zenos join: could not reach {url}: {exc}", file=sys.stderr)
        sys.exit(1)
    if not who.get("member"):
        print(f"zenos join: {who.get('error') or 'the server did not accept this key'}", file=sys.stderr)
        sys.exit(1)
    team_keys.save(url, key)
    print(f"Joined {url} as {who['member']}.")
    print(f"Next, in each project folder: zenos init --server-url {url}")


def members_main(argv=None):
    ap = argparse.ArgumentParser(
        prog="zenos members", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Add or remove the members of your company's zenos server (the administrator only: "
                    "needs ZENOS_TEAM_ADMIN_TOKEN in the environment).",
        epilog="examples:\n  zenos members list --server-url https://zenos.your-company.example\n"
               "  zenos members add alice --server-url https://zenos.your-company.example\n"
               "  zenos members add alice --new-key     (a new key for alice; her old one stops working)\n"
               "  zenos members add bo --manager        (a manager sets the company's KPIs)\n"
               "  zenos members role alice manager      (or member)\n"
               "  zenos members remove alice\n"
               "On the server itself the address defaults to http://127.0.0.1:8787.")
    sub = ap.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add", help="add a member and print their key once")
    add.add_argument("name")
    add.add_argument("--new-key", action="store_true", help="a new key for an existing member")
    add.add_argument("--manager", action="store_true", help="a manager: sets the company's KPIs")
    role = sub.add_parser("role", help="make a member a manager (sets the company's KPIs) or a member")
    role.add_argument("name")
    role.add_argument("role", choices=("manager", "member"))
    sub.add_parser("remove", help="remove a member; their key stops working").add_argument("name")
    sub.add_parser("list", help="the members")
    for p in (ap, *sub.choices.values()):
        p.add_argument("--server-url", default=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    from zenos.connect import http_client

    url = getattr(args, "server_url", None) or os.environ.get("ZENOS_SERVER_URL") or "http://127.0.0.1:8787"
    url = url.rstrip("/")
    token = os.environ.get("ZENOS_TEAM_ADMIN_TOKEN")
    if not token:
        print("zenos members: set ZENOS_TEAM_ADMIN_TOKEN to the server's administrator token", file=sys.stderr)
        sys.exit(2)
    try:
        if args.action == "list":
            result = http_client.get(url + "/api/team/members", bearer=token)
        elif args.action == "add":
            result = http_client.post(url + "/api/team/members/add", {"name": args.name, "replace": args.new_key,
                                                                      "manager": args.manager}, bearer=token)
        elif args.action == "role":
            result = http_client.post(url + "/api/team/members/role", {"name": args.name, "role": args.role},
                                      bearer=token)
        else:
            result = http_client.post(url + "/api/team/members/remove", {"name": args.name}, bearer=token)
    except ConnectionError as exc:
        print(f"zenos members: could not reach {url}: {exc}", file=sys.stderr)
        sys.exit(1)
    if result.get("error"):
        print(f"zenos members: {result['error']}", file=sys.stderr)
        sys.exit(1)
    if args.action == "list":
        for m in result["members"]:
            print(f"{m['name']}  ({m.get('role') or 'member'}, since {m['since']})")
        print(f"{len(result['members'])} member(s)")
    elif args.action == "add":
        print(f"{result['name']}'s key (shown once; send it privately):\n\n  {result['key']}\n")
        print(f"They run: zenos join {url}")
        if result.get("role") == "manager":
            print("As a manager they set the company's KPIs.")
    elif args.action == "role":
        print(f"{result['name']} is now a {result['role']}.")
    else:
        print(f"Removed {result['name']}; their key no longer works.")
