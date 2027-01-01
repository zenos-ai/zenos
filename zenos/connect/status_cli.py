"""zenos status / zenos kpi - the project's state and its objectives and KPIs from a terminal.

Talks to the workspace's zenos server like the hooks do. `zenos kpi add` and `zenos kpi withdraw`
are for people: zenos's own hooks refuse them when an agent tries to run them."""
from __future__ import annotations

import argparse
import os
import sys

from zenos.connect import client
from zenos.connect import config as config_mod
from zenos.work import git_changes


def _config() -> dict:
    config = config_mod.find_config()
    if config is None:
        sys.exit("No zenos workspace here (no .zenos.json in this folder or above). Run `zenos init` first.")
    return config


def _get(config, path, params=None):
    try:
        return client.get(config_mod.server_url(config), path, config, params=params)
    except ConnectionError as exc:
        sys.exit(f"The zenos server at {config_mod.server_url(config)} did not answer: {exc}")


# Linking each part to its files searches the graph: 12 benchmark tasks took 24 s (2026-12-24).
PARTS_TIMEOUT = 300


def _post(config, path, body, timeout: int = 10):
    try:
        from zenos.connect import person
        mine = {"as_person": True} if person.ROUTES.match(path) else {}  # the person's own command
        result = client.post(config_mod.server_url(config), path, body, config, timeout=timeout, **mine)
    except ConnectionError as exc:
        sys.exit(f"The zenos server at {config_mod.server_url(config)} did not answer: {exc}")
    if result and result.get("error"):
        sys.exit(result["error"])
    return result


def dashboard_main(argv=None, open_browser=None):
    """Opens the dashboard as the person: with the person's key, which the browser keeps for that
    tab. The key is never printed."""
    argparse.ArgumentParser(prog="zenos dashboard", description="Open the dashboard as yourself.").parse_args(argv)
    import urllib.parse
    import webbrowser

    from zenos.connect import person
    config = _config()
    url = config_mod.server_url(config) + "/"
    from zenos.connect import team_keys
    member = team_keys.key_for(url)
    value = person.key(create=False)
    if not value:
        print(f"No person key yet (zenos init makes it). The dashboard opens read-only: {url}")
        (open_browser or webbrowser.open)(url + ("#member=" + urllib.parse.quote(member) if member else ""))
        return
    (open_browser or webbrowser.open)(url + "#person=" + urllib.parse.quote(value)
                                      + ("&member=" + urllib.parse.quote(member) if member else ""))
    print(f"Opened {url} in your browser as yourself.")


def status_main(argv=None):
    argparse.ArgumentParser(prog="zenos status", description="Where this project stands.").parse_args(argv)
    config = _config()
    dev = git_changes.developer(config_mod.repo_dirs(config), env_dev=config_mod.dev_override(config))
    url = config_mod.server_url(config)
    print(f"zenos server {url} (dashboard: {url}/)\n")
    print(_get(config, "/status", {"dev": dev})["text"])


def team_main(argv=None):
    """zenos team mode [on|off] - team mode for every agent session of the workspace (PLAN.md
    section 16, part 5). A person's switch: the hooks refuse an agent's command that sets it."""
    parser = argparse.ArgumentParser(prog="zenos team", description="Team mode: agents work as one team through the graph.")
    sub = parser.add_subparsers(dest="action")
    mode = sub.add_parser("mode", help="show team mode, or switch it on or off")
    mode.add_argument("value", nargs="?", choices=["on", "off"])
    run = sub.add_parser("run", help="start N agents on one goal (shows the plan and the cost; runs only with --go)")
    run.add_argument("goal", nargs="?", default="")
    run.add_argument("--turn-cap", type=float, default=None, metavar="USD",
                     help="most one turn may cost (Claude Code's --max-budget-usd); default: the run's cap / (agents x turns)")
    run.add_argument("--tasks", metavar="FILE", help="a tasks file (JSON): each task becomes a part, linked "
                                                     "to its files through the graph")
    run.add_argument("--agents", type=int, default=3)
    run.add_argument("--agent", choices=["claude", "codex"], default="claude")
    run.add_argument("--arm", choices=["team", "crowd", "solo", "bare"], default="team",
                     help="team: team mode on; crowd: N agents, team mode off; solo: one agent; "
                          "bare: N Claude agents without zenos (no hooks, board, briefs or MCP)")
    run.add_argument("--turns", type=int, default=4, help="most turns per agent")
    run.add_argument("--repo", help="the workspace repo to work in (default: the only one; in a workspace of several repos, all of them)")
    run.add_argument("--test", help="the test command, run by the agents and once at the end")
    run.add_argument("--model")
    run.add_argument("--budget", type=float, help="hard cap in dollars for the whole run (Claude Code)")
    run.add_argument("--part", action="append", default=[], metavar='"WHAT :: file1, file2"',
                     help="a piece of the goal for one agent (team arm); repeat for each part")
    run.add_argument("--env-file", help="a .env file to take ANTHROPIC_API_KEY from, for the agents only "
                                        "(never printed or saved)")
    run.add_argument("--relay", action="store_true",
                     help="the tasks one after the other, each by a new agent (with --arm solo or bare): "
                          "measures what the next agent gets from the graph")
    run.add_argument("--isolated", action="store_true",
                     help="a fair comparison: the same Claude Code base in every arm (no settings or tool servers "
                          "of this machine or folder), a new empty configuration for each agent, instruction "
                          "files read-only; the zenos arm adds only zenos's hooks and tools")
    run.add_argument("--forbid", action="append", default=[], metavar="PATH",
                     help="test material the agents must not use (hidden tests, task lists): a use voids the run")
    run.add_argument("--go", action="store_true", help="start it: this spends money")
    stop = sub.add_parser("stop", help="end a running team run's agents now")
    stop.add_argument("run", nargs="?")
    report = sub.add_parser("report", help="measure runs from the graph and compare them")
    report.add_argument("runs", nargs="*")
    args = parser.parse_args(argv)
    if args.action in ("run", "stop", "report"):
        return _team_run_main(args, parser)
    if args.action != "mode":
        parser.print_help()
        return
    config = _config()
    if args.value:
        result = _post(config, "/api/team-mode", {"on": args.value == "on", "by": "terminal"})
    else:
        result = _get(config, "/api/team-mode")
    state = "on" if result["on"] else "off"
    print(f"Team mode is {state}." + (" New sessions get the team protocol; a turn without a board note is "
                                       "asked once to add one." if result["on"] else ""))


def _team_run_main(args, parser):
    """zenos team run | stop | report (PLAN.md section 16, part 7)."""
    from zenos.work import team_run
    if args.action == "stop":
        run_id = args.run or team_run.latest_run()
        if not run_id:
            sys.exit("No team run yet.")
        folder = team_run.run_dir(run_id)
        if not folder.is_dir():
            sys.exit(f"No team run {run_id}.")
        (folder / "STOP").touch()  # first, whatever else fails: no agent starts a turn after this
        try:
            p = team_run.load(run_id)
        except (OSError, ValueError):  # still setting up (rehearsal, 2026-12-24): no agent runs yet
            print(f"Stopped {run_id} while it was starting: no agent will start.")
            return
        print(f"Stopped {team_run.kill(p)} running agent(s) of {run_id}; the others stop after their current turn.")
        return
    config = _config()
    if args.action == "report":
        runs = args.runs or ([team_run.latest_run()] if team_run.latest_run() else [])
        if not runs:
            sys.exit("No team run yet.")
        rows = []
        for run_id in runs:
            p = team_run.load(run_id)
            ids = [s["id"] for s in p.get("sessions") or [] if s.get("id")]
            notes = _get(config, "/board/notes", {"sessions": ",".join(ids)})["notes"] if ids else []
            rows.append(team_run.measure(p, notes))
        print(team_run.report_text(rows))
        return
    repos = config_mod.repo_dirs(config)
    run_repos = None
    if args.repo:
        if args.repo not in repos:
            parser.error(f"--repo must be one of {', '.join(repos) or '(none)'}")
        repo_dir = repos[args.repo]
    elif len(repos) == 1:
        repo_dir = next(iter(repos.values()))
    elif repos:  # several repos: the agents work in the workspace, the branch is made in each repo
        repo_dir, run_repos = config["workspace"], list(repos.values())
    else:
        parser.error("this workspace has no git repo")
    per_turn = _get(config, "/api/team/turn-cost") if args.agent == "claude" else {}
    run_parts, goal = list(args.part), args.goal
    if args.tasks:
        from zenos.work import parts as parts_mod
        try:
            tasks = parts_mod.load_tasks(args.tasks)
        except parts_mod.TasksError as exc:
            sys.exit(str(exc))
        run_parts += team_run.parts_from_tasks(tasks)
        goal = goal or tasks["goal"] or "Do the tasks below."
    if not goal:
        parser.error("give the goal, or a tasks file with --tasks")
    try:
        p = team_run.plan(goal, args.agents, args.agent, args.arm, args.turns, repo_dir, args.test, per_turn,
                          model=args.model, budget_usd=args.budget, parts=run_parts, repos=run_repos,
                          turn_cap_usd=args.turn_cap, relay=args.relay, isolated=args.isolated,
                          forbid=args.forbid)
    except ValueError as exc:
        sys.exit(str(exc))
    keys = {}
    if args.env_file:
        try:
            keys = team_run.read_key_file(args.env_file)
        except OSError as exc:
            sys.exit(f"Cannot read {args.env_file}: {exc.strerror}")
        if not keys:
            sys.exit(f"No ANTHROPIC_API_KEY line in {args.env_file}.")
    if (args.arm == "bare" or args.isolated) and not (keys or os.environ.get("ANTHROPIC_API_KEY")):
        sys.exit("This run needs an API key (--env-file): Claude Code signs in with ANTHROPIC_API_KEY only in bare mode and with a new, empty configuration (--isolated).")
    text = team_run.describe(p)
    notes, problems = team_run.folder_check(repo_dir, args.arm)
    if notes or problems:
        text += "\n" + "\n".join(notes + problems)
    if problems and args.go:
        sys.exit(text + "\nNot started: fix the folder first.")
    if keys:
        text += "\nAgents use ANTHROPIC_API_KEY from " + args.env_file + " (not shown, not saved): billed to that API account."
    print(text.replace("Nothing has run. Add --go to start it.", "Starting.") if args.go else text)
    if not args.go:
        return

    def set_mode(on: bool) -> bool:
        before = _get(config, "/api/team-mode")["on"]
        _post(config, "/api/team-mode", {"on": on, "by": f"team run {p['run']}"})
        return before

    try:
        p = team_run.execute(p, set_mode, extra_env=keys, put_parts=lambda run, parts: _post(
            config, "/board/parts", {"run": run, "parts": parts}, timeout=PARTS_TIMEOUT)["ids"],
            label_runs=lambda runs: _post(config, "/api/team/sessions", {"runs": runs}),
            post_cost=lambda sid, turn, usd: _post(config, "/team/cost", {"session_id": sid, "turn": turn, "usd": usd}),
            has_work=lambda sid: _get(config, "/team/work", {"run": p["run"], "session_id": sid}),
            agent_end=lambda sid: _post(config, "/team/agent_end", {"session_id": sid}))
    except RuntimeError as exc:
        sys.exit(str(exc))
    print(f"\nRun {p['run']} {p['status']}. Branch {p['branch']} holds its commits. Measure it: zenos team report {p['run']}")


def _print_goals(goals: list, kinds: tuple) -> None:
    for goal in goals:
        if goal["type"] not in kinds:
            continue
        serves = f" (serves the KPI {goal['parent']})" if goal["parent"] else ""
        label = "KPI " if goal["type"] == "KPI" else ""
        print(f"{label}{goal['id']}{serves}\n  {goal['text']}")
        if goal["type"] == "KPI":
            served = sum(1 for g in goals if g["parent"] == goal["id"])
            print(f"  - {served} objective(s) serve it" if served else "  - no objective serves it yet")
        for s in goal["sessions"]:
            state = "received" if s["received_at"] else "waiting for its next step"
            print(f"  - {s['tool']}: {s['title'][:60]} - {state}{'' if s['open'] else ' (ended)'}")


def objective_main(argv=None):
    """zenos objective: objectives for the whole project, sent to every agent (Mo, 2027-01-01). On a
    company's server each objective serves one of the company's KPIs (--kpi)."""
    parser = argparse.ArgumentParser(prog="zenos objective",
                                     description="Objectives for the whole project, sent to every agent.")
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("list", help="show them and which sessions have received them (the default)")
    add = sub.add_parser("add", help="add one; every agent gets it at its next step")
    add.add_argument("text")
    add.add_argument("--kpi", metavar="KPI_ID", help="on a company server: the company KPI it serves")
    withdraw = sub.add_parser("withdraw", help="withdraw one; agents that had it are told")
    withdraw.add_argument("id")
    args = parser.parse_args(argv)
    config = _config()
    if args.action == "add":
        result = _post(config, "/api/goals", {"kind": "Objective", "text": args.text, "parent": args.kpi,
                                             "actor": "terminal"})
        print(f"Added {result['id']}. Running agents get it at their next step, new sessions at the start.")
        return
    if args.action == "withdraw":
        _post(config, "/api/goals/withdraw", {"id": args.id, "actor": "terminal"})
        print(f"Withdrawn {args.id}. Agents that had it are told at their next step.")
        return
    goals = _get(config, "/api/goals")["goals"]
    if not any(g["type"] == "Objective" for g in goals):
        print('No objectives yet. Add one: zenos objective add "..."')
        return
    _print_goals(goals, ("Objective",))


def kpi_main(argv=None):
    """zenos kpi: a company server's KPIs, set by its managers; objectives serve them (Mo, 2027-01-01)."""
    parser = argparse.ArgumentParser(prog="zenos kpi", description="A company server's KPIs, set by its managers. "
                                     "Agents get the objectives that serve them (zenos objective add --kpi).")
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("list", help="the KPIs and the objectives that serve them (the default)")
    add = sub.add_parser("add", help="add a KPI (a manager of the company)")
    add.add_argument("text")
    withdraw = sub.add_parser("withdraw", help="withdraw a KPI no objective serves any more (a manager)")
    withdraw.add_argument("id")
    args = parser.parse_args(argv)
    config = _config()
    found = _get(config, "/api/goals")
    if not found.get("company"):
        print("KPIs are set on a company's zenos server. Here, set objectives: zenos objective add \"...\"",
              file=sys.stderr)
        sys.exit(2)
    if args.action == "add":
        result = _post(config, "/api/goals", {"kind": "KPI", "text": args.text, "actor": "terminal"})
        print(f"Added {result['id']}. Objectives can now serve it: zenos objective add \"...\" --kpi {result['id']}")
        return
    if args.action == "withdraw":
        _post(config, "/api/goals/withdraw", {"id": args.id, "actor": "terminal"})
        print(f"Withdrawn {args.id}.")
        return
    if not found["goals"]:
        print('No KPIs yet. A manager adds one: zenos kpi add "..."')
        return
    _print_goals(found["goals"], ("KPI", "Objective"))


def labels_main(argv=None):
    """zenos labels [--guess] - how the graph's files and documents are labelled (PLAN.md
    section 17, 7b). The best labels come from your AI in the chat (ask it to label the graph: it
    uses labels_needed and labels_save). --guess fills the ones with no label at all with zenos's
    own free guess, for when no AI is connected."""
    parser = argparse.ArgumentParser(prog="zenos labels", description=labels_main.__doc__)
    parser.add_argument("--guess", action="store_true", help="zenos's own free guess for nodes with no label")
    args = parser.parse_args(argv)
    config = _config()
    if args.guess:
        result = _post(config, "/api/labels/guess", {}, timeout=PARTS_TIMEOUT)
        print(f"zenos guessed {result['guessed']} label(s); {result['no_area']} had no clear area.")
        found = result["counts"]
    else:
        found = _get(config, "/api/labels/counts")
    print("Files and documents by where their label came from:")
    for source, what in (("user", "a person"), ("agent", "your AI"), ("card", "a paid card"),
                         ("guess", "zenos's guess"), ("none", "no label")):
        print(f"  {what:14} {found.get(source, 0)}")
    proposed = _get(config, "/api/labels/new_areas").get("areas") or []
    if proposed:
        print("Areas your AI proposed because none on the list fit (the public graph's admin can add them):")
        for a in proposed[:10]:
            print(f"  {a['id']} ({a['group']}): {a['text']} - for {len(a['for'])} file(s)")
    if found.get("guess") or found.get("none"):
        print("For better labels, ask your AI in the chat to label the graph (it uses labels_needed and labels_save).")


LESSON_FIELDS = (("problem_kind", "Situation"), ("mechanism", "What worked"), ("principle", "Principle"),
                 ("when_not", "When not"))


def lesson_text(lesson: dict) -> str:
    """A lesson exactly as it would sit in the public graph, every field of it."""
    lines = [f"  {label + ':':13} {lesson[key]}" for key, label in LESSON_FIELDS if lesson.get(key)]
    evidence = lesson.get("evidence") or {}
    said = (["tests passed"] if evidence.get("tests_passed") else []) + (
        [f"seen {evidence['seen']}" + ("" if evidence["seen"] == "once" else " times")] if evidence.get("seen") else []) + (
        ["measured"] if evidence.get("measured") else [])
    lines.append(f"  {'Evidence:':13} {', '.join(said) or 'none'}")
    lines.append(f"  {'Outcome:':13} {lesson.get('outcome', 'unknown')}")
    lines.append(f"  {'Areas:':13} {', '.join(lesson.get('areas') or []) or 'none'}")
    return "\n".join(lines)


def _who(config) -> str:
    repos = config_mod.repo_dirs(config) if config.get("workspace") else {}
    return git_changes.developer(repos, env_dev=config_mod.dev_override(config))



def suggest_lessons_main(argv=None, ask=input):
    """zenos suggest-lessons: the same as zenos publish (one place for everything that may be published)."""
    publish_main(argv, ask=ask)


def _review(config, who, found, ask) -> int:
    """The person's answers on the proposed lessons; returns how many were agreed."""
    agreed = 0
    for n, item in enumerate(found, 1):
        lesson = item["lesson"]
        print(f"\nLesson {n} of {len(found)} (written by {item['written_by']}, {item['at'][:16].replace('T', ' ')})")
        print(lesson_text(lesson))
        if item.get("connects_to"):
            print("  It would connect to these lessons in the public graph:")
            for c in item["connects_to"]:
                print(f"    - {c['title']} (close principle {c['score']:.2f}{', another field' if c['far'] else ''})")
        else:
            print("  It would connect to no lesson in the public graph yet.")
        print("  This is everything that would be published; nothing else of yours goes with it.")
        answer = (ask("Agree, edit, drop or skip? [a/e/d/S] ") or "s").strip().lower()[:1]
        if answer == "d":
            reason = ask("Why (optional): ").strip() or None
            _post(config, "/api/lessons/decide", {"id": item["id"], "answer": "drop", "by": who, "reason": reason})
            print("Dropped: it is not suggested again.")
        elif answer in ("a", "e"):
            body = {"id": item["id"], "answer": "agree", "by": who}
            if answer == "e":
                edited = dict(lesson)
                for key, label in LESSON_FIELDS:
                    new = ask(f"{label} [{lesson.get(key, '')}]: ").strip()
                    if new:
                        edited[key] = new
                print("Your version:\n" + lesson_text(edited))
                if (ask("Agree to this version? [y/N] ") or "").strip().lower() != "y":
                    print("Not agreed; it waits for you.")
                    continue
                body["lesson"] = edited
            _post(config, "/api/lessons/decide", body)
            agreed += 1
            print("Agreed.")
    return agreed


def _credentials():
    import json as _json

    from zenos.public.register_cli import credentials_path
    path = credentials_path(None)
    return _json.loads(path.read_text()) if path.exists() else None


def _send(public_url, creds, lesson, dictionary) -> dict:
    from zenos.connect import http_client
    return http_client.post(public_url + "/push", {"username": creds["username"], "api_key": creds["api_key"],
                                                   "pattern": lesson, "dictionary": dictionary})


def publish_main(argv=None, ask=input, credentials=None, send=None):
    """zenos publish - one place for everything this organisation may publish to the public graph
    (PLAN.md section 17, 7b): what was learned here and has no lesson yet (your AI writes those: ask
    it in the chat to write the lessons), the lessons waiting for you (agree, edit or drop each,
    seeing exactly what would be published and what it would connect to), and the agreed ones,
    which you tick one by one to publish. Nothing leaves without your yes."""
    parser = argparse.ArgumentParser(prog="zenos publish", description=publish_main.__doc__)
    parser.parse_args(argv)
    config = _config()
    who = _who(config)
    found = _get(config, "/api/publish/list")
    counts = ", ".join(f"{len(found[s])} {s}" for s in ("waiting", "proposed", "agreed", "published", "dropped"))
    print(f"To publish: {counts}.")
    if found["waiting"]:
        print(f"{len(found['waiting'])} thing(s) learned here have no lesson written yet. Ask your AI in the chat "
              "to write the lessons (it uses lessons_to_write and lessons_save).")
    if found["proposed"]:
        _review(config, who, found["proposed"], ask)
        found = _get(config, "/api/publish/list")
    ready = found["agreed"]
    if not ready:
        print("No agreed lesson to publish.")
        return
    creds = credentials if credentials is not None else _credentials()
    if not creds:
        print(f"{len(ready)} agreed lesson(s) are ready. To publish, register with the public graph first "
              "(zenos register); they wait for you.")
        return
    named = [n for n in found.get("own_names") or [] if n.lower() in str(creds["username"]).lower()]
    if named:
        print(f"Your public account name {creds['username']!r} would show {named[0]!r} as the contributor of every "
              "lesson: register a neutral name (zenos register). Nothing was sent.")
        return
    public_url = config_mod.public_url(config, creds.get("public_url"))
    sent = 0
    for item in ready:
        print(f"\nAgreed lesson (written by {item['written_by']}, agreed by {item['decided_by']}):")
        print(lesson_text(item["lesson"]))
        if (ask(f"Publish this one as {creds['username']!r}? [y/N] ") or "").strip().lower() != "y":
            print("Not published; it stays agreed.")
            continue
        try:
            result = (send or _send)(public_url, creds, item["lesson"], found["dictionary"])
        except ConnectionError as exc:
            print(f"The public graph at {public_url} did not answer: {exc}. Nothing was sent.")
            return
        if "error" in result:
            print(f"Refused by the public graph: {result['error']} {result.get('problems') or result.get('leaks') or ''}")
            continue
        _post(config, "/api/lessons/published", {"id": item["id"], "public_id": result["id"], "by": who})
        sent += 1
        print(f"Published (id {result['id']}): the public graph's reviewers accept it before other companies see it.")
    print(f"\n{sent} lesson(s) published.")
