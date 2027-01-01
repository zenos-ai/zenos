"""zenos.connect.init - `zenos init`: connects a workspace to the graph, once. Ported from
orggraph 0.2.0's cli.py cmd_init, writing a
.zenos.json (this workspace's connection: the server's URL and its own repo layout - never a
store path, since zenos.connect.server is the one process that opens it) instead of orggraph's
.orggraph.json (which pointed straight at its own sqlite store).
"""
from __future__ import annotations

import json
import hashlib
import re
import sys
from pathlib import Path
from typing import Optional

DEFAULT_TIER_GUARD_TOKENS = 88_000  # on by default (Mo, 2026-12-06): a fixed per-request trigger
# plus a richer checkpoint (zenos.work.layer) - real guard-on vs. guard-off full sprints on
# today's code: 12/12 tasks finished vs. 10/12, $0.6783 vs. $1.4041, 0% of cost from over-tier
# requests vs. 51.8%, no regression in turns. The earlier (cumulative-trigger, plain-checkpoint)
# version was correctly off by default; this one earned a different answer.

HOOK_EVENTS = {
    "SessionStart": ("session-start", None, 30),
    "UserPromptSubmit": ("prompt-submit", None, 30),
    "PreCompact": ("pre-compact", None, 60),
    "SessionEnd": ("session-end", None, 60),
    # every tool that can read or run something: the person's key folder is refused to all of them
    "PreToolUse": ("pre-tool-use", "Read|Write|Edit|MultiEdit|NotebookEdit|Bash|Grep|Glob", 30),
    "PostToolUse": ("post-tool-use", "Read|Write|Edit|MultiEdit|Bash", 30),
    "Stop": ("stop", None, 60),
}


def register_person_key(server_url: str) -> str:
    """Makes the person's key (zenos.connect.person) and registers it with the server, once."""
    from zenos.connect import http_client, person

    value = person.key()
    try:
        result = http_client.post(server_url + "/api/person/register", {"sha256": person.digest(value)},
                                  extra_headers=person.headers()) or {}
    except ConnectionError as exc:
        return f"warning: the person's key could not be registered ({exc}); run zenos init again"
    if result.get("error") and "already registered" in result["error"]:
        return ("warning: this server already has another person's key: only that person's commands "
                "and dashboard can do the person-only actions")
    return (f"Your person key is in {person.key_path()} (agents are refused that folder): only your "
            f"own zenos commands and `zenos dashboard` can set goals, approve or publish.")


def init_workspace(
    workspace: str, org: str, repos: dict, server_url: str = "http://127.0.0.1:8787",
    dev: Optional[str] = None, python: Optional[str] = None, task: Optional[str] = None,
    tier_guard_tokens: Optional[int] = DEFAULT_TIER_GUARD_TOKENS, zenos_home: Optional[str] = None,
    agents: Optional[list] = None, context_profile: Optional[str] = None,
) -> dict:
    """repos: {name: folder-relative-to-workspace}. Writes .zenos.json, .claude/settings.json
    (hooks) and .mcp.json in workspace. Returns what was written, for a caller that wants to
    print a summary.

    task, if given, is this workspace's current task id - zenos.connect.hooks.session_start()
    already reads config.get("task") to pass along to /session/start (so a dashboard can show
    which task a session belongs to without extra wiring); init_workspace had never written it
    before now (M11's own demo runner is the first caller that re-runs init per task).

    tier_guard_tokens, if truthy, is written the same way - zenos.connect.hooks.post_tool_use()
    reads it from this same workspace config to decide whether/when to stop a call mid-turn. On
    by default (DEFAULT_TIER_GUARD_TOKENS) as of Mo, 2026-12-06 - pass 0 or None explicitly to
    turn it off for a workspace. A caller that needs its own explicit on/off regardless of this
    default (the demo harness's own bench_setup.json, comparing guard-on vs. guard-off runs)
    always passes its own value here, never relies on this default.

    zenos_home, if given, is this machine's own local server's home (zenos.connect.bootstrap) -
    written so a later hook or CLI call that finds the server unreachable (a reboot, a kill) can
    restart it itself (zenos.connect.client's self-heal) instead of just failing. Left unset for
    a workspace connected to someone else's server (--server-url given explicitly) - there is
    nothing local to restart.

    agents, if given (roadmap item 3, Mo, 2026-12-10): which OTHER coding agents to ALSO wire
    this workspace for, from zenos.connect.adapters.AGENT_NAMES ("codex", "antigravity",
    "grok_build" - "claude_code" is always wired, unconditionally, as before this parameter
    existed). Each writes its own hooks config and (Codex/Antigravity) MCP registration;
    Grok Build instead relies on the .mcp.json written below (confirmed to read it as a
    compatibility fallback) and appends an AGENTS.md instruction instead of a hook it cannot
    use. Returned under "agents": {name: {...its own written paths...}}."""
    workspace_path = Path(workspace).resolve()
    python = python or sys.executable
    # -I below: a hook runs inside the workspace, and a plain "-m" would import a folder there
    # named zenos (this project's own checkout, for one) instead of the installed package.

    missing = [name for name, folder in repos.items() if not (workspace_path / folder).is_dir()]

    zenos_config = {"org": org, "server_url": server_url, "repos": repos}
    previous = workspace_path / ".zenos.json"
    if previous.is_file():
        try:
            old = json.loads(previous.read_text())
            if isinstance(old, dict) and isinstance(old.get("public_url"), str):
                zenos_config["public_url"] = old["public_url"]
        except (OSError, ValueError):
            pass
    if context_profile:
        from zenos.connect.context_profile import get_context_policy
        get_context_policy(context_profile)  # fail early on misspellings
        zenos_config["context_profile"] = context_profile
    if dev:
        zenos_config["dev"] = dev
    if task:
        zenos_config["task"] = task
    if tier_guard_tokens:
        zenos_config["tier_guard_tokens"] = tier_guard_tokens
    if zenos_home:
        zenos_config["zenos_home"] = zenos_home
    (workspace_path / ".zenos.json").write_text(json.dumps(zenos_config, indent=2))

    settings_path = workspace_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    hooks = settings.setdefault("hooks", {})
    for event, (name, matcher, timeout) in HOOK_EVENTS.items():
        group = {"hooks": [{"type": "command", "command": f"{python} -I -m zenos.connect.hooks {name}",
                            "timeout": timeout}]}
        if matcher:
            group["matcher"] = matcher
        existing = [g for g in hooks.get(event, []) if "zenos.connect.hooks" not in json.dumps(g)]
        hooks[event] = existing + [group]
    settings["enableAllProjectMcpServers"] = True
    settings_path.write_text(json.dumps(settings, indent=2))

    mcp_path = workspace_path / ".mcp.json"
    mcp = json.loads(mcp_path.read_text()) if mcp_path.exists() else {}
    mcp.setdefault("mcpServers", {})["zenos"] = {
        "type": "stdio", "command": python, "args": ["-I", "-m", "zenos.connect.mcp_server"],
    }
    mcp_path.write_text(json.dumps(mcp, indent=2))
    from zenos.connect.adapters._util import write_claude_skill
    skill_path = write_claude_skill(workspace_path, python)

    agent_results = {}
    for name in agents or []:
        from zenos.connect import adapters
        if name == "claude_code":  # always wired above; naming it is allowed and changes nothing
            continue
        if name not in adapters.WRITERS:
            raise ValueError(f"unknown agent {name!r} - expected one of {adapters.AGENT_NAMES}")
        agent_results[name] = adapters.WRITERS[name](workspace_path, python)

    return {"workspace": str(workspace_path), "zenos_json": str(workspace_path / ".zenos.json"),
            "settings_json": str(settings_path), "mcp_json": str(mcp_path), "claude_skill": str(skill_path), "missing_repos": missing,
            "agents": agent_results}


def main():
    import argparse
    import getpass
    import os

    from zenos.connect import bootstrap

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", default=".")
    ap.add_argument("--org", default=None, help="Defaults to this machine's existing local "
                    "server's org, or the current username on a first run.")
    ap.add_argument("--repos", default=None, help='JSON: {"name": "folder"} - defaults to just '
                    "this --workspace, named after its own folder (works on an empty repo too).")
    ap.add_argument("--server-url", default=None, help="An existing (e.g. shared team) server to "
                    "connect to. Omit this on a single machine - a first `zenos init` there "
                    "starts and owns a local server at http://127.0.0.1:8787, and every later "
                    "`zenos init` on that machine reuses it.")
    ap.add_argument("--port", type=int, default=None, help="Connect to an already-running local or "
                    "Docker Zenos server at http://127.0.0.1:<port>.")
    ap.add_argument("--container-repo-path", default=None, help="Override the Docker project's "
                    "mounted path (defaults to /workspace/project with --port).")
    ap.add_argument("--zenos-home", default=None, help="Where the local server keeps its graph "
                    "(default ~/.zenos). Only used when --server-url is omitted.")
    ap.add_argument("--dev", default=None)
    ap.add_argument("--task", default=None, help="This workspace's current task id. Sessions are "
                    "recorded under it and their prompts are saved on it.")
    ap.add_argument("--tier-guard-tokens", type=int, default=DEFAULT_TIER_GUARD_TOKENS,
                    help="Per-request prompt-size threshold that splits a long call into a "
                         "fresh session with a richer checkpoint (default %(default)s; pass 0 "
                         "to turn off for this workspace).")
    ap.add_argument("--cards", action="store_true", help="After the free code-structure import, "
                    "also offer Haiku cards for this repo: shows the cost estimate and asks "
                    "first, and only runs on your own ANTHROPIC_API_KEY - zenos never uses its "
                    "own key for this.")
    ap.add_argument("--yes", action="store_true", help="With --cards, skip the confirmation "
                    "prompt (still refuses without ANTHROPIC_API_KEY set).")
    ap.add_argument("--agents", default=None, help="Comma-separated, in addition to Claude Code "
                    "(always wired; claude_code may be named too): codex, antigravity, grok_build. Writes each one's own hooks "
                    "config and MCP registration (roadmap item 3).")
    ap.add_argument("--context-profile", choices=["full", "selective-v1"], default=None,
                    help="Context injected into agent prompts; graph data and status/R&D views stay unchanged.")
    args = ap.parse_args()
    agents = [a.strip() for a in args.agents.split(",") if a.strip()] if args.agents else []

    workspace_path = Path(args.workspace).resolve()
    repos = json.loads(args.repos) if args.repos else {workspace_path.name: "."}

    if args.server_url and args.port:
        ap.error("--server-url and --port cannot be combined")
    if args.container_repo_path and not (args.server_url or args.port):
        ap.error("--container-repo-path requires --server-url or --port")
    server_url = args.server_url or (f"http://127.0.0.1:{args.port}" if args.port else None)
    container_repo_path = args.container_repo_path or ("/workspace/project" if args.port else None)
    zenos_home = None
    if server_url is None:
        org = args.org or _existing_local_org(args.zenos_home) or getpass.getuser()
        zenos_home = args.zenos_home or _home_for_org(org)
        port = _local_port_for_org(org, zenos_home)
        repo_name, repo_path = (None, None)
        if repos:
            first_name, first_folder = next(iter(repos.items()))
            repo_name, repo_path = first_name, str((workspace_path / first_folder).resolve())
        boot = bootstrap.ensure_server(org, repo_name, repo_path, zenos_home=zenos_home, port=port)
        server_url = boot["server_url"]
        zenos_home = boot["zenos_home"]
        if boot["started"]:
            print(f"Started the local zenos server at {server_url} ({zenos_home}).")
        if boot["index"]:
            _report_build(boot["index"])
    else:
        org = args.org or getpass.getuser()
        if not args.repos:
            repos = _server_repo_name(server_url, workspace_path) or repos
        repo_name, repo_path = (next(iter(repos.items()))[0], None) if repos else (None, None)
        if container_repo_path and repo_name:
            from zenos.connect import http_client
            indexed = http_client.post(server_url + "/repos", {
                "name": repo_name, "path": container_repo_path,
            }, timeout=bootstrap.INDEX_TIMEOUT)
            _check_same_project(indexed, workspace_path / repos[repo_name], container_repo_path)
            _report_build(indexed)

    result = init_workspace(args.workspace, org, repos, server_url, args.dev, task=args.task,
                            tier_guard_tokens=args.tier_guard_tokens or None, zenos_home=zenos_home,
                            agents=agents, context_profile=args.context_profile)
    for name in result["missing_repos"]:
        print(f"warning: repo folder {name!r} not found in {result['workspace']}", file=sys.stderr)
    print(f"Connected {result['workspace']} to the organisation graph at {server_url}.")
    print(register_person_key(server_url))
    from zenos.research.workspace import initialize
    initialize(result["workspace"], server_url, zenos_home is not None, agents)
    print("Wrote .zenos.json, .claude/settings.json, .mcp.json and the /zenos command.")
    for name, written in result["agents"].items():
        print(f"Also wired for {name}: " + ", ".join(k for k in written if k != "workspace"))
        from zenos.connect.adapters import SETUP_NOTES
        if name in SETUP_NOTES:
            print(f"  One more step for {name}: {SETUP_NOTES[name]}")

    if repo_path:
        _offer_cards(server_url, repo_name, repo_path, run=args.cards, skip_confirm=args.yes,
                    api_key=os.environ.get("ANTHROPIC_API_KEY"))


def _server_repo_name(server_url: str, workspace_path: Path) -> "dict | None":
    """On a company server (zenos.connect.repo_sync), this project under the name the server gives
    the same repository, matched by the repo its git remote points to."""
    from zenos.connect import http_client
    from zenos.share.own_repos import remote_repo_keys

    try:
        listed = http_client.get(server_url + "/api/team/repos").get("repos") or []
    except ConnectionError:
        return None
    if not listed:
        return None
    mine = remote_repo_keys({"here": str(workspace_path)})
    for repo in listed:
        if repo["repo"] in mine:
            return {repo["name"]: "."}
    print(f"warning: this project's git remote is not one of the server's repos "
          f"({', '.join(r['name'] for r in listed)}); its files will not match the server's",
          file=sys.stderr)
    return None


def _check_same_project(indexed: dict, local: Path, container_path: str) -> None:
    """Stop when the container indexed another project: its mount decides what it sees, and
    agents here would be given that other project's files as context (Mo, 2026-12-21)."""
    files = (indexed or {}).get("files") or []
    missing = [f for f in files if not (local / f).exists()]
    if files and len(missing) * 2 > len(files):
        print(f"zenos init: the server's {container_path} is not this project: {len(missing)} of {len(files)} "
              f"files it indexed are not in {local} (for example {missing[0]}).\nStart the container from this "
              "folder with ZENOS_WORKSPACE=\"$PWD\", then run zenos init again. Nothing was connected.",
              file=sys.stderr)
        sys.exit(1)


def _home_for_org(org: str) -> str:
    """Give each local organisation an isolated private store and server process."""
    from zenos.connect import bootstrap

    default_home = bootstrap.DEFAULT_ZENOS_HOME
    current_org = _existing_local_org(str(default_home))
    if not current_org or current_org == org:
        return str(default_home)
    slug = re.sub(r"[^a-z0-9_-]+", "-", org.lower()).strip("-_")[:39] or "org"
    slug += "-" + hashlib.sha256(org.encode("utf-8")).hexdigest()[:8]
    return str(default_home / "orgs" / slug)


def _local_port_for_org(org: str, zenos_home: str) -> int:
    """Reuse an organisation's saved port or reserve a free local port for a new one."""
    import socket

    from zenos.connect import bootstrap

    config_path = Path(zenos_home) / "config.json"
    if config_path.exists():
        try:
            saved = json.loads(config_path.read_text())
            if saved.get("org") == org and saved.get("server_port"):
                return int(saved["server_port"])
        except (ValueError, OSError):
            pass
    if Path(zenos_home) == bootstrap.DEFAULT_ZENOS_HOME:
        return bootstrap.DEFAULT_PORT
    for port in range(8788, 8888):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("No free local Zenos port found in 8788-8887")


def _report_build(index: dict) -> None:
    code, docs = index.get("code") or {}, index.get("docs") or {}
    code_bits = ", ".join(f"{code[k]} {k}" for k in ("module", "class", "function", "method") if code.get(k))
    print(f"Indexed {index['name']} (free, code structure): {code_bits or 'nothing found'}"
          + (f", {code['edges']} edges" if code.get("edges") else "")
          + (f"; {docs['Document']} doc sections" if docs.get("Document") else ""))


def _offer_cards(server_url: str, repo_name: str, repo_path: str, run: bool, skip_confirm: bool,
                 api_key: Optional[str]) -> None:
    """Haiku cards (paid) for the just-connected repo. Always shows the free estimate; only ever
    runs the real, paid call with --cards, a real ANTHROPIC_API_KEY in the environment (never a
    key zenos itself holds), and (unless --yes) an explicit "y" at the prompt."""
    from zenos.build.cost_estimate import estimate_code_file_cards, estimate_document_cards

    code_est = estimate_code_file_cards({repo_name: repo_path})
    doc_est = estimate_document_cards({repo_name: repo_path})
    total = code_est["cost"] + doc_est["cost"]
    print(f"Haiku cards for {repo_name}: {code_est['items']} code files + {doc_est['items']} doc "
          f"sections, estimated ${total:.4f}.")

    if not run:
        print("Skipped (pass --cards to generate, with your own ANTHROPIC_API_KEY set).")
        return
    if not api_key:
        print("Skipped: --cards needs ANTHROPIC_API_KEY in your environment (your own key - "
              "zenos never uses its own).")
        return
    if not skip_confirm and input(f"Generate {code_est['items'] + doc_est['items']} cards for "
                                  f"${total:.4f} on your own key? [y/N] ").strip().lower() != "y":
        print("Skipped.")
        return

    from zenos.connect import http_client
    result = http_client.post(server_url + f"/repos/{repo_name}/cards", {"api_key": api_key},
                              timeout=4 * 3600)  # a batch, not an ordinary request
    print(f"Haiku cards: real cost ${result['real_cost']:.4f} "
          f"({result['code']['items'] + result['docs']['items']} items).")


def _existing_local_org(zenos_home: Optional[str]) -> Optional[str]:
    from zenos.connect import bootstrap

    home = Path(zenos_home) if zenos_home else bootstrap.DEFAULT_ZENOS_HOME
    config_path = home / "config.json"
    if not config_path.exists():
        return None
    try:
        return json.loads(config_path.read_text()).get("org")
    except (json.JSONDecodeError, OSError):
        return None


if __name__ == "__main__":
    main()
