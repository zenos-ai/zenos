"""zenos command line: `zenos <command> ...` (also `python -m zenos <command> ...`).

Each command's own module keeps its own argparse, so `python -m zenos.connect.hooks <event>` and
the like keep working as the exact commands `zenos init` writes into the agents' settings; this is
the front door: one table of commands, each with what it does and examples (RELEASE_PLAN.md, R2).
"""
from __future__ import annotations

import importlib
import sys

GUIDE = "https://github.com/zenos-ai/zenos/blob/main/docs/USER_GUIDE.md"

# name: (group, module, function, how it takes its arguments, what it does, examples)
# how: "argv" = function(rest); "sys" = sys.argv set, function(); "hook" = function(rest[0]); "none" = function()
COMMANDS = {
    "init": ("Start", "zenos.connect.init", "main", "sys", "connect this project (or a folder of repos) to zenos",
             ["zenos init", "zenos init --org acme"]),
    "join": ("Start", "zenos.connect.team_cli", "join_main", "argv",
             "join your company's zenos server with your member key",
             ["zenos join https://zenos.your-company.example"]),
    "status": ("Start", "zenos.connect.status_cli", "status_main", "argv", "what the graph knows about this project",
               ["zenos status"]),
    "dashboard": ("Start", "zenos.connect.status_cli", "dashboard_main", "argv", "open the dashboard in your browser",
                  ["zenos dashboard"]),
    "import": ("Your graph", "zenos.connect.import_doc", "main", "sys",
               "add a document (Markdown, text, PDF, Word, HTML) to the private graph",
               ["zenos import docs/architecture.md", "zenos import spec.pdf --provider none"]),
    "export": ("Your graph", "zenos.connect.export_cli", "main", "sys", "write the private graph to .zns files",
               ["zenos export"]),
    "rebuild": ("Your graph", "zenos.store.zns_rebuild", "main", "sys", "rebuild a private graph from .zns files",
                ["zenos rebuild --zns ./zns --private ~/.zenos/private.duckdb"]),
    "labels": ("Your graph", "zenos.connect.status_cli", "labels_main", "argv", "label the project's files by subject area",
               ["zenos labels", "zenos labels --guess"]),
    "objective": ("Team", "zenos.connect.status_cli", "objective_main", "argv",
                  "objectives for the whole project, sent to every agent",
                  ["zenos objective list", "zenos objective add \"Every public function has a test\""]),
    "kpi": ("Team", "zenos.connect.status_cli", "kpi_main", "argv",
            "a company server's KPIs, set by its managers; objectives serve them",
            ["zenos kpi list", "zenos kpi add \"p95 checkout under 300 ms\""]),
    "members": ("Team", "zenos.connect.team_cli", "members_main", "argv",
                "add or remove the members of a company server (its administrator)",
                ["zenos members list", "zenos members add alice"]),
    "team": ("Team", "zenos.connect.status_cli", "team_main", "argv", "team mode and team runs of several agents",
             ["zenos team mode", "zenos team report"]),
    "publish": ("Share", "zenos.connect.status_cli", "publish_main", "argv",
                "review lessons from your work and publish the ones you agree to", ["zenos publish"]),
    "suggest-lessons": ("Share", "zenos.connect.status_cli", "publish_main", "argv", "the same as publish", []),
    "public-search": ("Share", "zenos.connect.public_search_cli", "main", "argv",
                      "search the public graph: on its own, only when you ask, or never",
                      ["zenos public-search", "zenos public-search auto", "zenos public-search find \"retry a failed upload\""]),
    "register": ("Share", "zenos.public.register_cli", "main", "sys", "get a key for the public graph",
                 ["zenos register", "zenos register --username your-nickname"]),
    "key": ("Share", "zenos.public.key_cli", "main", "sys", "rotate or revoke your public graph key",
            ["zenos key rotate", "zenos key revoke"]),
    "push": ("Share", "zenos.public.push_cli", "main", "sys", "send one agreed pattern to the public graph",
             ["zenos push path:SESSION-ID"]),
    "sketchpad": ("Research", "zenos.research.cli", "main", "argv",
                  "research sketchpads: join one, claim work, record results, review and adopt findings",
                  ["zenos sketchpad --help", "zenos sketchpad list"]),
    "update": ("Zenos", "zenos.connect.update", "main", "argv", "install the newest zenos release",
               ["zenos update", "zenos update --check", "zenos update --auto off"]),
    "version": ("Zenos", None, None, "none", "show the installed version", ["zenos version"]),
    "help": ("Zenos", None, None, "none", "this list, or one command's help and examples", ["zenos help import"]),
    "serve": ("Servers", "zenos.connect.server", "main", "sys", "run a private zenos server (zenos init starts yours)",
              ["zenos serve --config server.json --port 8787"]),
    "publicserve": ("Servers", "zenos.public.server", "main", "sys", "run a public graph server",
                    ["zenos publicserve --store public.duckdb --port 8989"]),
    "hook": ("Internal", "zenos.connect.hooks", "run", "hook", "called by the agents' hooks; not for direct use", []),
    "mcp": ("Internal", "zenos.connect.mcp_server", "serve", "none", "the agents' tool server; not for direct use", []),
}
# commands that start nothing long and are not called by agents: they may start the daily update check
_CHECKS_FOR_UPDATES = {"init", "join", "members", "status", "dashboard", "public-search", "import", "export", "labels", "objective", "kpi", "team", "publish",
                       "suggest-lessons", "register", "key", "push"}


def available(name: str) -> bool:
    """A command whose code ships in this install (the open source part has no public server)."""
    import importlib.util
    module = COMMANDS[name][1]
    try:
        return module is None or importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def version() -> str:
    from zenos import __version__
    return __version__


def overview() -> str:
    lines = [f"zenos {version()}: one graph for all of a team's coding agents.", "",
             "usage: zenos <command> [options]", "", "Commands:", ""]
    groups = {}
    for name, (group, *_rest) in COMMANDS.items():
        if group != "Internal" and name != "suggest-lessons" and available(name):
            groups.setdefault(group, []).append(name)
    for group, names in groups.items():
        lines.append(f"{group}:")
        lines += [f"  {n:<13} {COMMANDS[n][4]}" for n in names]
        lines.append("")
    lines += ["zenos help <command>   what a command does, its options and examples",
              f"User guide: {GUIDE}"]
    return "\n".join(lines)


def command_help(name: str) -> str:
    group, module, function, how, what, examples = COMMANDS[name]
    text = [f"zenos {name}: {what}"]
    if examples:
        text += ["", "examples:"] + [f"  {e}" for e in examples]
    return "\n".join(text)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(overview())
        return
    command, rest = argv[0], argv[1:]
    if command in ("--version", "version"):
        print(f"zenos {version()}")
        return
    if command == "help":
        if not rest:
            print(overview())
        elif rest[0] in COMMANDS and available(rest[0]):
            print(command_help(rest[0]))
            if COMMANDS[rest[0]][1]:
                print()
                sys.stdout.flush()
                try:
                    main([rest[0], "--help"])
                except SystemExit:
                    pass
        else:
            print(f"No command {rest[0]!r}.\n\n{overview()}", file=sys.stderr)
            sys.exit(2)
        return
    if command not in COMMANDS or COMMANDS[command][1] is None or not available(command):
        print(f"Unknown command {command!r}.\n\n{overview()}", file=sys.stderr)
        sys.exit(2)
    if command in _CHECKS_FOR_UPDATES and not {"-h", "--help"} & set(rest):
        try:
            from zenos.connect.update import maybe_auto_update
            maybe_auto_update()
        except Exception:  # an update check never stops the command
            pass
    group, module, function, how, what, examples = COMMANDS[command]
    target = getattr(importlib.import_module(module), function)
    if how == "argv":
        target(rest)
    elif how == "sys":
        sys.argv = [f"zenos {command}"] + rest
        target()
    elif how == "hook":
        target(rest[0])
    else:
        target()


if __name__ == "__main__":
    main()
