"""zenos.work.team_run - start N agent sessions on one goal, and measure the run (PLAN.md
section 16, part 7).

`zenos team run` plans a run, prints the stop steps and the cost estimate, and does nothing
that costs money without --go. With --go it puts the repo on a new branch zenos-team/<run>,
sets team mode for the arm, and runs each agent non-interactively (Claude Code `-p` with a
spending cap per turn, or `codex exec` in its workspace-write sandbox) turn after turn, in the
same folder, until the agent says TEAM-DONE, its turns run out, or the run is stopped. Each turn's
reported usage is kept in the run's file; `zenos team report` adds what the graph knows (notes,
claims that collided, failures repeated by another agent) and the final test run.

No permission bypass: Claude Code accepts edits and may run only git, the test command and the
zenos tools; Codex stays in its sandbox. Arms: team (N agents, team mode on), crowd (N agents,
team mode off), solo (1 agent, team mode off). All arms keep the zenos hooks.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import os
import re
import shlex
import signal
import statistics
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from zenos.work import isolate

DONE = "TEAM-DONE"
ARMS = ("team", "crowd", "solo", "bare")  # bare: the same agents without zenos (PLAN.md section 17, step 5)
AGENTS = ("claude", "codex")
DEFAULT_TURN_USD = 0.60  # an assumption, said to be one, when the graph has no priced turns
RUNS_HOME = Path(os.environ.get("ZENOS_TEAM_RUNS", Path.home() / ".zenos" / "team-runs"))


KEY_NAMES = ("ANTHROPIC_API_KEY",)


def read_key_file(path) -> dict:
    """Only the API key lines of a .env file, for the agents' environment; never printed or saved."""
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].strip()
        name, sep, value = line.partition("=")
        if sep and name.strip() in KEY_NAMES:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if value:
                out[name.strip()] = value
    return out


def child_env(extra: Optional[dict], run_id: str) -> dict:
    """The agent's environment: this machine's, without the variables of a Claude Code session
    that may have started the run (a nested agent would take its session for its own), plus
    the key file's key."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_PID"))}
    env.update(extra or {})
    if run_id is None:  # a bare agent: nothing of zenos
        return {k: v for k, v in env.items() if not k.startswith("ZENOS_")}
    env["ZENOS_TEAM_RUN"] = run_id
    return env


def _clean(text: str, keep: int) -> str:
    from zenos.public.privacy import redact_secrets
    return redact_secrets(str(text or ""))[-keep:]


def run_dir(run_id: str) -> Path:
    return RUNS_HOME / run_id


def new_run_id(arm: str) -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{arm}"


def plan(goal: str, agents: int, agent: str, arm: str, turns: int, repo_dir: str, test: Optional[str],
         per_turn: dict, model: Optional[str] = None, budget_usd: Optional[float] = None, parts=None,
         repos: Optional[list] = None, turn_cap_usd: Optional[float] = None, relay: bool = False,
         isolated: bool = False, forbid: Optional[list] = None) -> dict:
    """repo_dir: the folder the agents work in. repos: the git repos in it that get the run's
    branch (default: repo_dir itself); a workspace of several repos gives them all."""
    """per_turn: {"usd": float or None, "source": text} from the graph (or the assumption)."""
    if arm not in ARMS:
        raise ValueError(f"arm must be one of {', '.join(ARMS)}")
    if agent not in AGENTS:
        raise ValueError(f"agent must be one of {', '.join(AGENTS)}")
    if arm == "bare" and agent != "claude":
        raise ValueError("--arm bare runs Claude Code only: it is the agent with a confirmed switch "
                         "(--bare --strict-mcp-config) that turns every hook and MCP server off")
    if isolated and agent != "claude":
        raise ValueError("--isolated runs Claude Code: it is the agent whose settings, tool servers and "
                         "configuration folder can be given explicitly for each agent")
    parts = [x if isinstance(x, dict) else parse_part(x) for x in parts or []]
    if relay and not parts:
        raise ValueError("--relay runs the tasks one after the other, each by a new agent: give the tasks "
                         "(--tasks or --part)")
    agents = 1 if arm == "solo" or relay else max(1, int(agents)) if arm == "bare" else max(2, int(agents))
    turns = max(1, int(turns))
    run_id = new_run_id(arm + ("-relay" if relay else ""))
    usd = per_turn.get("usd")
    runs_of = len(parts) if relay else agents  # in a relay each task is one new agent with up to `turns` turns
    estimate = None if agent == "codex" else round(runs_of * turns * (usd if usd is not None else DEFAULT_TURN_USD), 2)
    cap = budget_usd if budget_usd is not None else (round(estimate * 1.5, 2) if estimate is not None else None)
    return {"run": run_id, "goal": goal, "arm": arm, "agent": agent, "agents": agents, "turns": turns,
            "repo_dir": str(repo_dir), "repos": [str(r) for r in repos or [repo_dir]], "branch": f"{'team-run' if arm == 'bare' else 'zenos-team'}/{run_id}", "test": test, "model": model,
            "per_turn_usd": usd if usd is not None else (None if agent == "codex" else DEFAULT_TURN_USD),
            "per_turn_source": per_turn.get("source") if usd is not None else "an assumption: no priced turn in this graph",
            "estimate_usd": estimate, "budget_usd": cap,
            "turn_cap_usd": turn_cap_usd if turn_cap_usd is not None else
            round(cap / (runs_of * turns), 2) if cap is not None else None,
            "parts": order_parts(parts) if relay else parts, "relay": bool(relay), "sessions": [],
            "isolated": bool(isolated), "forbid": [str(f) for f in forbid or []],
            "status": "planned"}


def order_parts(parts: list) -> list:
    """The tasks in an order that keeps every task after the ones it depends on (the file's order otherwise)."""
    done, out, left = set(), [], list(parts)
    while left:
        ready = [x for x in left if all(d in done for d in x.get("depends_on") or [])] or left[:1]
        for x in ready[:1]:
            out.append(x)
            left.remove(x)
            done.add(x.get("task_id") or x.get("text"))
    return out


def relay_prompt(p: dict, part: dict, part_id: Optional[str] = None) -> str:
    """A relay's task for a new agent: earlier agents did the tasks before it, on this branch.
    part_id: the task's part on the zenos board (team arm)."""
    files = f" Files it is about: {', '.join(part['files'][:8])}." if part.get("files") else ""
    if part_id:
        files += (f" It is part {part_id} on the zenos board: claim it first (board_write kind=CLAIM part={part_id}); "
                  f"when it is done write board_write kind=PATCH_SUMMARY part={part_id} as \"files= | idea= | evidence=\". "
                  f"It is done when its tests pass after your last change.")
    task = (f"{part['task_id']}: " if part.get("task_id") else "") + part["text"]
    where = ""
    if len(_repos(p)) > 1:
        names = [os.path.relpath(r, p["repo_dir"]) for r in _repos(p)]
        where = f" The folders {', '.join(names)} are separate git repos: commit in the repo of the files you changed."
    return (f"{p['goal']}\n\nYou are the next agent on this project: earlier agents did other tasks, one after the "
            f"other, and committed them on the branch {p['branch']}.{where} Your task is only this one:\n{task}\n"
            f"{files} Commit only the files you changed (git add <those files>; git commit); never reset, stash, rebase "
            f"or switch branches. Test command: {p['test'] or 'the project tests'}. When your task is done and the "
            f"tests pass, end your reply with {DONE} on its own line.")


RELAY_NEXT = f"Continue with your task. When it is done and the tests pass, end your reply with {DONE} on its own line."


def parts_from_tasks(tasks: dict) -> list:
    """A tasks file's tasks (zenos.work.parts.load_tasks) as the run's parts."""
    return [{"task_id": t["id"], "text": t["text"], "depends_on": t["depends_on"], "files": t["files"]}
            for t in tasks["tasks"]]


def parse_part(text: str) -> dict:
    """"Monthly totals in history.py :: history.py, test_history.py" -> text and files."""
    what, _, files = str(text).partition("::")
    return {"text": what.strip(), "files": [f.strip() for f in files.split(",") if f.strip()]}


def stop_steps(p: dict) -> str:
    return (f"To stop the run: Ctrl-C here; or from another terminal `zenos team stop {p['run']}` (ends every agent "
            f"now); or `touch {run_dir(p['run']) / 'STOP'}` (each agent stops after its current turn).")


def folder_check(repo_dir: str, arm: str, python: str = sys.executable) -> tuple:
    """Before a paid run: the folder's settings that can end an agent's turn, and what works
    against the run (benchmark run, 2026-12-24: the folder's tier guard cut every turn short).
    Returns (lines to show, problems that stop the run)."""
    lines, problems = [], []
    if arm != "team":
        return lines, problems
    try:
        guard = json.loads((Path(repo_dir) / ".zenos.json").read_text()).get("tier_guard_tokens")
    except (OSError, ValueError):
        guard = None
    if guard:
        lines.append(f"This folder's tier guard ({guard} tokens) is off for the run's agents: the launcher caps each turn.")
    try:
        hooks = json.loads((Path(repo_dir) / ".claude" / "settings.json").read_text()).get("hooks") or {}
    except (OSError, ValueError):
        hooks = {}
    for event, groups in hooks.items():
        for group in groups or []:
            for hook in group.get("hooks") or []:
                command = str(hook.get("command") or "")
                if "zenos" not in command:
                    lines.append(f"A {event} hook that is not zenos's may end turns: {command[:80]}")
                elif "zenos.connect.hooks" in command and command.split()[0] != python:
                    problems.append(f"The folder's {event} hook runs another zenos ({command.split()[0]}), not this "
                                    f"one ({python}): run zenos init there again.")
    return lines, list(dict.fromkeys(problems))


def describe(p: dict) -> str:
    lines = [stop_steps(p), "",
             (f"Relay {p['run']}: {len(p['parts'])} tasks one after the other, each by a new {p['agent']} agent, arm "
              f"{p['arm']} " if p.get("relay") else
              f"Team run {p['run']}: {p['agents']} {p['agent']} agent(s), arm {p['arm']} ")
             + ("(without zenos: no hooks, board, briefs or MCP), " if p["arm"] == "bare" else
                f"(team mode {'on' if p['arm'] == 'team' else 'off'}), ") + f"up to {p['turns']} turn(s) each.",
             f"Goal: {p['goal']}", f"Folder: {p['repo_dir']} on a new branch {p['branch']}"
             + (f" in each of its {len(_repos(p))} repos." if len(_repos(p)) > 1 else "."),
             f"Test at the end: {p['test'] or '(none given)'}"]
    if p.get("parts") and p["arm"] == "team":
        if any(x.get("task_id") for x in p["parts"]):  # a tasks file: its ids (the texts are in the prompt)
            lines.append(f"Parts on the board, one agent each: {len(p['parts'])} tasks ("
                         + ", ".join(x["task_id"] + (f" after {'+'.join(x['depends_on'])}" if x.get("depends_on") else "")
                                     for x in p["parts"]) + "), linked to their files through the graph.")
        else:
            lines.append("Parts on the board, one agent each: " + "; ".join(
                x["text"] + (f" ({', '.join(x['files'])})" if x["files"] else "") for x in p["parts"]))
    if p["agent"] == "codex":
        lines.append("Cost: Codex is billed to its own plan and zenos has no price for it; its tokens are reported after "
                     "each turn and in the report.")
    else:
        lines.append(f"Cost estimate: {len(p['parts']) if p.get('relay') else p['agents']}"
                     f"{' tasks' if p.get('relay') else ''} x {p['turns']} turns x ${p['per_turn_usd']:.2f} a turn "
                     f"({p['per_turn_source']}) = about ${p['estimate_usd']:.2f}. Hard cap: ${p['budget_usd']:.2f} "
                     f"in all, ${p['turn_cap_usd']:.2f} a turn (Claude Code's --max-budget-usd).")
    if p.get("isolated"):
        lines.append("Same base in every arm: no settings or tool servers of this machine or folder, a new empty "
                     "configuration folder for each agent" + ("; zenos's hooks and tools given explicitly"
                                                              if p["arm"] != "bare" else "; no zenos") + ".")
        lines.append("Instruction files (CLAUDE.md, AGENTS.md, .claude/ and the like) are read-only during the run; "
                     "a change voids it" + (", and so does any use of: " + ", ".join(p["forbid"]) if p.get("forbid") else "") + ".")
    lines.append("Nothing has run. Add --go to start it.")
    return "\n".join(lines)


def first_prompt(p: dict, index: int) -> str:
    who = ("You are the only agent on this goal." if p["agents"] == 1 else
           f"You are agent {index + 1} of {p['agents']} working on this goal at the same time, in this same folder.")
    if any(x.get("task_id") for x in p.get("parts") or []):
        who += " The tasks:\n" + "\n".join(
            f"- {x['task_id']}: {x['text']}" + (f" (after {', '.join(x['depends_on'])})" if x.get("depends_on") else "")
            for x in p["parts"]) + "\n"
    if p.get("parts") and p["arm"] == "team":
        who += (" The goal is split into parts on the zenos board (board_read lists them): claim one open part "
                "(board_write kind=CLAIM part=<id>), finish it, run its tests, write a PATCH_SUMMARY with part=<id>, "
                "then take another. A part is done when its tests pass after your last change.")
    where = ""
    if len(_repos(p)) > 1:
        names = [os.path.relpath(r, p["repo_dir"]) for r in _repos(p)]
        where = (f" The folders {', '.join(names)} are separate git repos, each on that branch: commit in the repo "
                 f"of the files you changed (git -C <repo> ...).")
    return (f"{p['goal']}\n\n{who} Everyone works on the branch {p['branch']}{where}: commit only the files you changed "
            f"(git add <those files>; git commit), and never reset, stash, rebase, switch branches or undo others' "
            f"changes. Start from the current commit: do not merge, cherry-pick, check out or read other branches "
            f"or commits. Test command: {p['test'] or 'the project tests'}. {wait_rule(p)}When the whole goal is done and the tests pass, "
            f"end your reply with {DONE} on its own line.")


WAIT_RULE = ("If what you could do next waits for another agent's work, end your turn now and say so: never sleep, "
             "poll or retry in a loop - you get a new turn when there is something for you.")
NEXT_PROMPT = (f"Continue with the next part of the goal. If the whole goal is done and the tests pass, end your reply "
               f"with {DONE} on its own line.")


def wait_rule(p: dict) -> str:
    """Only the team arm's launcher waits for free while a part is blocked (has_work): there an
    agent should end its turn. Any other arm starts the next turn at once, so this rule would make
    its agents spend turns waiting (bare benchmark run, 2026-12-24: an agent used all 30 turns so)."""
    return WAIT_RULE + " " if p.get("arm") == "team" else ""


def next_prompt(p: dict) -> str:
    return NEXT_PROMPT.replace("goal. ", "goal. " + wait_rule(p), 1)


def command(p: dict, prompt: str, session: dict, first: bool) -> list:
    if p["agent"] == "claude":
        bare = p["arm"] == "bare"
        allowed = ["Bash(git:*)"] + ([] if bare else ["mcp__zenos"])
        if p.get("test"):
            allowed.append(f"Bash({' '.join(shlex.split(p['test'])[:2])}:*)")
        argv = ["claude", "-p", prompt, "--output-format", "json", "--permission-mode", "acceptEdits",
                "--allowedTools", *allowed]
        if p.get("isolated"):  # the same base in every arm; zenos's hooks and tools given explicitly
            argv += isolate.claude_args(p["arm"], p["repo_dir"])
        elif bare:  # no hooks, no CLAUDE.md, no MCP servers: no zenos at all
            argv += ["--bare", "--strict-mcp-config"]
        argv += ["--session-id", session["id"]] if first else ["--resume", session["id"]]
        if p.get("turn_cap_usd"):
            argv += ["--max-budget-usd", f"{p['turn_cap_usd']:.2f}"]
        if p.get("model"):
            argv += ["--model", p["model"]]
        return argv
    if first:
        argv = ["codex", "exec", "--json", "--sandbox", "workspace-write", "-C", p["repo_dir"]]
    else:
        argv = ["codex", "exec", "resume", "--json"]
    if p.get("model"):
        argv += ["-m", p["model"]]
    return argv + ([] if first else [session["id"]]) + [prompt]


def parse_output(agent: str, out: str) -> dict:
    """{"session", "text", "cost_usd", "input_tokens", "output_tokens"} from one turn's output."""
    res = {"session": None, "text": "", "cost_usd": None, "input_tokens": None, "output_tokens": None}
    if agent == "claude":
        try:
            data = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        except (ValueError, IndexError):
            return {**res, "text": out[-2000:]}
        usage = data.get("usage") or {}
        return {"session": data.get("session_id"), "text": str(data.get("result") or ""),
                "cost_usd": data.get("total_cost_usd"),
                "input_tokens": sum(usage.get(k, 0) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                                  "cache_creation_input_tokens")) if usage else None,
                "output_tokens": usage.get("output_tokens") if usage else None}
    texts = []
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "thread.started":
            res["session"] = ev.get("thread_id")
        elif ev.get("type") == "turn.completed":
            usage = ev.get("usage") or {}
            res["input_tokens"] = (res["input_tokens"] or 0) + (usage.get("input_tokens") or 0)
            res["output_tokens"] = (res["output_tokens"] or 0) + (usage.get("output_tokens") or 0)
        elif ev.get("type") == "item.completed" and (ev.get("item") or {}).get("type") == "agent_message":
            texts.append(str(ev["item"].get("text") or ""))
    res["text"] = texts[-1] if texts else ""
    return res


def said_done(text: str) -> bool:
    return any(line.strip() == DONE for line in str(text).splitlines())


def save(p: dict) -> None:
    folder = run_dir(p["run"])
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "run.json.tmp"
    tmp.write_text(json.dumps(p, indent=1))
    tmp.replace(folder / "run.json")


def load(run_id: str) -> dict:
    return json.loads((run_dir(run_id) / "run.json").read_text())


def known_runs() -> dict:
    """{run: [session ids]} of every run on this machine."""
    out = {}
    for d in sorted(RUNS_HOME.glob("*")) if RUNS_HOME.exists() else []:
        try:
            p = json.loads((d / "run.json").read_text())
        except (OSError, ValueError):
            continue
        out[p["run"]] = [s["id"] for s in p.get("sessions") or [] if s.get("id")]
    return out


def latest_run() -> Optional[str]:
    runs = sorted(d.name for d in RUNS_HOME.glob("*") if (d / "run.json").exists()) if RUNS_HOME.exists() else []
    return runs[-1] if runs else None


def _git(repo: str, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)


def _repos(p: dict) -> list:
    return p.get("repos") or [p["repo_dir"]]


def prepare_branch(p: dict) -> None:
    """The run's branch in every repo of the run; nothing switches unless every repo is clean."""
    for repo in _repos(p):
        if _git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip():
            raise RuntimeError(f"{repo} has uncommitted changes: commit or stash them first, the agents "
                               f"commit on a branch of their own.")
    p["start_commits"] = {repo: _git(repo, "rev-parse", "HEAD").stdout.strip() for repo in _repos(p)}
    for repo in _repos(p):
        made = _git(repo, "switch", "-c", p["branch"])
        if made.returncode:
            raise RuntimeError(f"{repo}: {made.stderr.strip()}")


def execute(p: dict, set_team_mode: Callable[[bool], bool], runner: Callable = subprocess.Popen,
            echo: Callable[[str], None] = print, poll_seconds: float = 1.0, extra_env: Optional[dict] = None,
            put_parts: Optional[Callable[[str, list], list]] = None,
            label_runs: Optional[Callable[[dict], object]] = None,
            post_cost: Optional[Callable[[str, int, float], object]] = None,
            has_work: Optional[Callable[[str], dict]] = None,
            agent_end: Optional[Callable[[str], object]] = None, wait_seconds: float = 15.0) -> dict:
    """Runs the planned run. set_team_mode(on) sets it and returns the value it had before.
    has_work(session) -> {"open", "mine", "left"}: the team arm's parts (open to claim, held by this
    agent, not done); an agent with nothing to do waits instead of spending turns. agent_end(session):
    the agent is gone, so its unconfirmed parts go back to the others."""
    p["status"], p["started"] = "running", dt.datetime.now().isoformat()
    folder = run_dir(p["run"])
    folder.mkdir(parents=True, exist_ok=True)
    save(p)  # at once: a stop during the setup (branches, parts on the board) finds the run
    if p.get("isolated"):
        missing = isolate.missing_setup(p["arm"], p["repo_dir"])
        if missing:
            raise RuntimeError("the zenos arm needs zenos's hooks and tool server in its folder (zenos init): "
                               + ", ".join(missing))
    prepare_branch(p)
    restore, instructions = [], None
    if p.get("isolated"):
        instructions = isolate.instruction_snapshot(p["repo_dir"])
        restore = isolate.lock(p["repo_dir"])
    if label_runs:
        label_runs({r: ids for r, ids in known_runs().items() if r != p["run"]})  # earlier runs' sessions, so this run does not learn from them
    before = set_team_mode(p["arm"] == "team")
    if p.get("parts") and put_parts and p["arm"] == "team":
        p["part_ids"] = put_parts(p["run"], p["parts"])
    relay = bool(p.get("relay"))
    p["sessions"] = [{"index": i, "id": str(uuid.uuid4()) if p["agent"] == "claude" else None, "turns": [],
                      "done": False, "pid": None, **({"part": p["parts"][i].get("task_id") or p["parts"][i]["text"][:60]}
                                                      if relay else {})}
                     for i in range(len(p["parts"]) if relay else p["agents"])]
    lock = threading.Lock()
    spent = {"usd": 0.0}
    stop = threading.Event()
    save(p)

    alive = {"n": p["agents"], "waiting": 0}

    def idle(s) -> bool:
        """True when the agent has nothing to do now; waits while other agents may open a part.
        Returns True to stop the agent (nothing left for it), False to go on with a turn."""
        if not has_work or p["arm"] != "team" or not p.get("part_ids") or not s["id"]:
            return False
        waiting = False
        try:
            while not stop.is_set() and not (folder / "STOP").exists():
                try:
                    work = has_work(s["id"])
                except Exception:  # noqa: BLE001 - no answer: go on as without zenos
                    return False
                if work.get("open") or work.get("mine"):
                    return False
                with lock:
                    if not waiting:
                        alive["waiting"] += 1
                        waiting = True
                    # every agent still running is waiting too: nobody can open a part any more
                    stuck = alive["waiting"] >= alive["n"]
                if not work.get("left") or stuck:
                    echo(f"agent {s['index'] + 1}: no part left to take; stopping.")
                    return True
                time.sleep(wait_seconds)
            return True
        finally:
            if waiting:
                with lock:
                    alive["waiting"] -= 1

    def repo_state() -> tuple:
        """What another agent's work changes: each repo's commit and its uncommitted changes."""
        return tuple((_git(r, "rev-parse", "HEAD").stdout, _git(r, "status", "--porcelain").stdout) for r in _repos(p))

    def held_back(s, unchanged: bool) -> bool:
        """Without the graph (any arm but team): after a turn that changed nothing in the repos, the
        agent is waiting for the others, so the launcher holds its next turn until the repos change
        instead of paying for turns that only look again (bare benchmark run, 2026-12-24: 82 such turns
        in 10 minutes). No zenos in this: only git. Returns True to stop the agent: every agent still
        running is waiting too, so nothing will change any more."""
        if p["arm"] == "team" or p["agents"] < 2 or not unchanged:  # alone, it waits for nobody
            return False
        seen, waiting = repo_state(), False
        try:
            while not stop.is_set() and not (folder / "STOP").exists():
                with lock:
                    if not waiting:
                        alive["waiting"] += 1
                        waiting = True
                    stuck = alive["waiting"] >= alive["n"]
                if stuck:
                    echo(f"agent {s['index'] + 1}: every agent is waiting and nothing changes; stopping.")
                    return True
                time.sleep(wait_seconds)
                if repo_state() != seen:
                    return False
            return True
        finally:
            if waiting:
                with lock:
                    alive["waiting"] -= 1

    def agent_loop(s):
        try:
            run_agent(s)
        finally:
            with lock:
                alive["n"] -= 1
            if agent_end and s["id"] and p["arm"] == "team":
                try:  # its parts not confirmed by tests go back to the others
                    agent_end(s["id"])
                except Exception:  # noqa: BLE001
                    pass

    def run_agent(s):
        for turn in range(p["turns"]):
            if stop.is_set() or (folder / "STOP").exists():
                return
            if turn and idle(s):
                return
            if p.get("budget_usd") is not None and spent["usd"] >= p["budget_usd"]:
                echo(f"agent {s['index'] + 1}: the run's cap of ${p['budget_usd']:.2f} is reached; stopping.")
                return
            if relay:
                ids = p.get("part_ids") or []
                prompt = relay_prompt(p, p["parts"][s["index"]], ids[s["index"]] if s["index"] < len(ids) else None) \
                    if turn == 0 else RELAY_NEXT
            else:
                prompt = first_prompt(p, s["index"]) if turn == 0 else next_prompt(p)
            started, before_turn = time.time(), repo_state() if p["arm"] != "team" else None
            env = child_env(extra_env, None) if p["arm"] == "bare" else \
                {**child_env(extra_env, p["run"]), "ZENOS_AGENT_NAME": f"agent {s['index'] + 1}"}
            if p.get("isolated"):  # a new, empty configuration of its own: no memory, nothing of another agent
                s.setdefault("config_dir", str(isolate.config_dir(folder, s["index"], s["id"])))
                env["CLAUDE_CONFIG_DIR"] = s["config_dir"]
            proc = runner(command(p, prompt, s, turn == 0), cwd=p["repo_dir"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                          env=env)
            with lock:
                s["pid"] = proc.pid
                save(p)
            out, err = proc.communicate()
            got = parse_output(p["agent"], out or "")
            # Claude Code reports the session's running total on a resumed turn: the turn's own cost
            # is the change (2026-12-24: summing the totals counted one agent's $1.25 as $7.9).
            total = got["cost_usd"]
            if total is not None and p["agent"] == "claude":
                got["cost_usd"] = round(max(total - s.get("session_usd", 0.0), 0.0), 6)
                s["session_usd"] = total
            # A turn Claude Code ended itself (its result came back, e.g. at --max-budget-usd) is a
            # turn, not the agent's end; only a turn with no result (killed, crashed) ends the agent.
            ended_itself = bool(got["session"]) and total is not None
            with lock:
                s["pid"] = None
                if got["session"] and not s["id"]:
                    s["id"] = got["session"]
                s["turns"].append({"seconds": round(time.time() - started, 1), "exit": proc.returncode,
                                   "cost_usd": got["cost_usd"], "session_usd": total, "input_tokens": got["input_tokens"],
                                   "output_tokens": got["output_tokens"], "said": _clean(got["text"], 400),
                                   "error": _clean(err or out, 400) if proc.returncode else None})
                spent["usd"] += got["cost_usd"] or 0.0
                save(p)
            if post_cost and s["id"] and got["cost_usd"] is not None and p["arm"] != "bare":
                try:  # the turn's cost on the graph, for the manager view (section 17, step 4)
                    post_cost(s["id"], turn, got["cost_usd"])
                except Exception:  # noqa: BLE001 - the run goes on; its own file keeps the cost
                    pass
            echo(f"agent {s['index'] + 1} turn {turn + 1}: exit {proc.returncode}"
                 + (f", ${got['cost_usd']:.2f}" if got["cost_usd"] is not None else "")
                 + (f", {got['output_tokens']} output tokens" if got["output_tokens"] is not None else ""))
            if (proc.returncode and not ended_itself) or not s["id"]:
                return
            if said_done(got["text"]):
                s["done"] = True
                return
            if p["arm"] != "team" and held_back(s, repo_state() == before_turn):
                return

    threads = [threading.Thread(target=agent_loop, args=(s,), daemon=True) for s in p["sessions"]]
    try:
        for t in threads:
            t.start()
            while relay and t.is_alive():  # a relay: the next agent starts when this one has ended
                time.sleep(poll_seconds)
            if relay and (stop.is_set() or (folder / "STOP").exists()):
                break
        while any(t.is_alive() for t in threads):
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        stop.set()
        kill(p)
        p["status"] = "stopped"
    finally:
        set_team_mode(before)
        isolate.unlock(restore)
    p["ended"] = dt.datetime.now().isoformat()
    if p.get("isolated"):
        p["instructions"] = isolate.compare(instructions, isolate.instruction_snapshot(p["repo_dir"]))
        p["forbidden_uses"] = isolate.forbidden_uses([s["config_dir"] for s in p["sessions"] if s.get("config_dir")],
                                                     p.get("forbid"))
        p["void"] = ([f"instruction files changed: {p['instructions']}"] if any(p["instructions"].values()) else []) \
            + ([f"agents used the test material: {p['forbidden_uses'][:5]}"] if p["forbidden_uses"] else [])
        for reason in p["void"]:
            echo("THIS RUN IS VOID: " + reason)
    if p["status"] == "running":
        p["status"] = "stopped" if (folder / "STOP").exists() else "finished"
    save(p)
    if p.get("test"):
        p["final_test"] = final_test(p["test"], p["repo_dir"])
        save(p)
    return p


FINAL_TEST_SECONDS = 1800


def final_test(command: str, cwd: str, seconds: float = FINAL_TEST_SECONDS) -> dict:
    """The run's test at the end. Never the terminal's input, in its own process group (benchmark run,
    2026-12-24: a test read the terminal of a run started in the background, and the shell
    suspended the whole run), and a time limit: a hung test is a failed one."""
    proc = subprocess.Popen(command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=seconds)
        return {"exit": proc.returncode, "tail": _clean(out or "", 1500)}
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the test's own group: its servers and workers too
        except OSError:
            pass
        out, _ = proc.communicate()
        return {"exit": None, "timed_out": True,
                "tail": _clean((out or "") + f"\n(no result after {int(seconds)} s: stopped)", 1500)}


def kill(p: dict) -> int:
    n = 0
    for s in p.get("sessions") or []:
        if s.get("pid"):
            try:
                os.killpg(s["pid"], signal.SIGTERM)
                n += 1
            except (ProcessLookupError, PermissionError):
                pass
    return n


# ---- measure ---------------------------------------------------------------------------------
def _words(text: str) -> set:
    return set(re.findall(r"[a-z0-9_]{3,}", str(text).lower()))


def repeated_failures(fails: list) -> int:
    """A FAIL whose idea another session had already recorded as failed (same files, most words
    in common): the work the board is there to save."""
    from zenos.work.board import overlaps
    n = 0
    for i, f in enumerate(fails):
        for g in fails[:i]:
            if g["session_id"] == f["session_id"]:
                continue
            same_files = not f["files"] or not g["files"] or any(overlaps(a, b) for a in f["files"] for b in g["files"])
            a, b = _words(f["text"]), _words(g["text"])
            if same_files and a and b and len(a & b) / len(a | b) >= 0.5:
                n += 1
                break
    return n


def measure(p: dict, notes: list) -> dict:
    """notes: every board note written by the run's sessions, oldest first (closed claims too)."""
    from zenos.work.board import overlaps
    turns = [t for s in p.get("sessions") or [] for t in s["turns"]]
    costs = [t["cost_usd"] for t in turns if t.get("cost_usd") is not None]
    out_tokens = [t["output_tokens"] for t in turns if t.get("output_tokens") is not None]
    started = dt.datetime.fromisoformat(p["started"]) if p.get("started") else None
    ended = dt.datetime.fromisoformat(p["ended"]) if p.get("ended") else None
    kinds = {}
    for n in notes:
        kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
    claims = [n for n in notes if n["kind"] == "CLAIM"]
    collided = sum(1 for i, a in enumerate(claims) for b in claims[:i]
                   if a["session_id"] != b["session_id"] and any(overlaps(x, y) for x in a["files"] for y in b["files"]))
    return {"run": p["run"], "arm": p["arm"], "agent": p["agent"], "agents": p["agents"], "status": p["status"],
            "minutes": round((ended - started).total_seconds() / 60, 1) if started and ended else None,
            "turns": len(turns), "said_done": sum(1 for s in p.get("sessions") or [] if s.get("done")),
            "cost_usd": round(sum(costs), 2) if costs and len(costs) == len(turns) else None,
            "output_tokens": sum(out_tokens) if out_tokens else None,
            "final_test": None if not p.get("final_test") else ("passed" if p["final_test"]["exit"] == 0 else "failed"),
            "notes": kinds, "collisions": collided,
            "repeated_failures": repeated_failures([n for n in notes if n["kind"] == "FAIL"])}


def report_text(rows: list) -> str:
    head = ["run", "arm", "agents", "status", "minutes", "turns", "done", "cost $", "out tokens", "test", "notes",
            "collisions", "repeated FAIL"]
    body = [[r["run"], r["arm"], r["agents"], r["status"], r["minutes"], r["turns"], r["said_done"],
             "-" if r["cost_usd"] is None else f"{r['cost_usd']:.2f}", r["output_tokens"] or "-", r["final_test"] or "-",
             ", ".join(f"{v} {k.lower()}" for k, v in sorted(r["notes"].items())) or "-", r["collisions"],
             r["repeated_failures"]] for r in rows]
    widths = [max(len(str(x)) for x in col) for col in zip(head, *body)]
    fmt = "  ".join("{:<" + str(w) + "}" for w in widths)
    lines = [fmt.format(*head)] + [fmt.format(*[str(x) for x in row]) for row in body]
    lines.append("cost $ is shown only when every turn reported it; Codex reports tokens, not dollars.")
    return "\n".join(lines)


def median_turn_cost(costs: list) -> Optional[float]:
    costs = [c for c in costs if c is not None and c > 0]
    return round(statistics.median(costs), 2) if costs else None
