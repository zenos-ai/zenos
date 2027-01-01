"""zenos public-search - how this project's zenos server searches the public graph.

  zenos public-search                 how it searches now, where, and how many matches it keeps
  zenos public-search auto            search on its own for each new task and prompt, no approval each time
  zenos public-search manual          only when you search (the default)
  zenos public-search off             never contact the public graph
  zenos public-search find "TEXT"     search now; the matches are kept for the agents' hints and R&D

Only a numeric embedding of the text leaves this machine, never the text or the code. Changing
the setting and searching are a person's commands: zenos refuses them from an agent."""
from __future__ import annotations

import argparse

from zenos.connect import status_cli


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="zenos public-search", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=["auto", "manual", "off", "find"])
    parser.add_argument("text", nargs="*", help="what to search for (with find)")
    args = parser.parse_args(argv)
    config = status_cli._config()
    if args.action is None:
        state = status_cli._get(config, "/api/public-search")
        who = f", set by {state['by']}" if state.get("by") else ""
        print(f"Public graph search: {state['mode']}{who}.")
        print(f"Public graph: {state['public_url']}. Matches kept here: {state['kept']} "
              f"(at most {state['kept_at_most']}).")
        return
    if args.action == "find":
        text = " ".join(args.text).strip()
        if not text:
            parser.error('find needs the text to search for, e.g. zenos public-search find "retry a failed upload"')
        result = status_cli._post(config, "/api/public-search/find", {"q": text}, timeout=60)
        if not result["patterns"]:
            print("No matching public patterns.")
        for p in result["patterns"]:
            print(f"- {p['title'] or p['id']} (score {p['score']:.2f})")
        return
    if args.text:
        parser.error(f"{args.action} takes no text")
    state = status_cli._post(config, "/api/public-search/setting",
                             {"mode": args.action, "by": status_cli._who(config)})
    print(f"Public graph search is now {state['mode']}.")
