"""Team runs (PLAN.md section 16, part 7): plan, estimate, stop steps, the run loop and the
report - all with a fake agent process; nothing here calls a model."""
import json
import subprocess

import pytest

from zenos.connect import hooks
from zenos.connect.server import create_app
from zenos.store.schema import Store
from zenos.work import team_run


@pytest.fixture(autouse=True)
def runs_home(tmp_path, monkeypatch):
    monkeypatch.setattr(team_run, "RUNS_HOME", tmp_path / "runs")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(path), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "first"], check=True)
    return str(path)


def make_plan(repo, **kw):
    args = dict(goal="add a history page", agents=2, agent="claude", arm="team", turns=3, repo_dir=repo,
                test="true", per_turn={"usd": 0.4, "source": "median of 5 recent Claude Code session(s) in this graph"})
    args.update(kw)
    return team_run.plan(**args)


def test_the_plan_prints_stop_steps_first_and_the_estimate_and_runs_nothing(repo):
    p = make_plan(repo)
    text = team_run.describe(p)
    assert text.startswith("To stop the run:") and "zenos team stop " + p["run"] in text
    assert "2 x 3 turns x $0.40 a turn (median of 5 recent" in text and "about $2.40" in text
    assert p["budget_usd"] == 3.6 and p["turn_cap_usd"] == 0.6
    assert text.endswith("Nothing has run. Add --go to start it.")
    assert not (team_run.RUNS_HOME / p["run"]).exists()
    assumed = make_plan(repo, per_turn={})
    assert "an assumption" in team_run.describe(assumed)
    codex = team_run.describe(make_plan(repo, agent="codex"))
    assert "billed to its own plan" in codex and "$" not in codex.split("Cost:")[1].split("\n")[0]
    assert make_plan(repo, arm="solo", agents=5)["agents"] == 1


def test_agent_commands_never_bypass_permissions(repo):
    p = make_plan(repo, test="python3 -m unittest")
    s = {"id": "11111111-2222-3333-4444-555555555555"}
    first, later = team_run.command(p, "go", s, True), team_run.command(p, "next", s, False)
    assert first[:2] == ["claude", "-p"] and "--session-id" in first and "--resume" in later
    assert "acceptEdits" in first and "Bash(python3 -m:*)" in first and "--max-budget-usd" in first
    codex_p = make_plan(repo, agent="codex")
    c_first, c_later = team_run.command(codex_p, "go", {"id": None}, True), team_run.command(codex_p, "next", {"id": "t1"}, False)
    assert c_first[:3] == ["codex", "exec", "--json"] and "workspace-write" in c_first
    assert c_later[:4] == ["codex", "exec", "resume", "--json"] and c_later[-2:] == ["t1", "next"]
    for argv in (first, later, c_first, c_later):
        assert not any("dangerously" in a or "bypass" in a.lower() for a in argv)


def test_outputs_of_both_agents_are_read():
    claude = team_run.parse_output("claude", json.dumps({"session_id": "s", "result": "ok\nTEAM-DONE", "total_cost_usd": 0.31,
                                                         "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 7}}))
    assert claude == {"session": "s", "text": "ok\nTEAM-DONE", "cost_usd": 0.31, "input_tokens": 100, "output_tokens": 7}
    assert team_run.said_done(claude["text"]) and not team_run.said_done("not TEAM-DONE yet")
    codex = team_run.parse_output("codex", "\n".join(json.dumps(e) for e in [
        {"type": "thread.started", "thread_id": "th-1"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "first"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done\nTEAM-DONE"}},
        {"type": "turn.completed", "usage": {"input_tokens": 500, "output_tokens": 40}}]))
    assert codex == {"session": "th-1", "text": "done\nTEAM-DONE", "cost_usd": None, "input_tokens": 500, "output_tokens": 40}


class FakeAgent:
    """Stands in for `claude -p`: agent 1 says it is done at its second turn."""
    calls = []

    def __init__(self, argv, **kw):
        FakeAgent.calls.append((argv, kw))
        self.pid, self.returncode = 0, 0
        sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
        turns = sum(1 for a, _ in FakeAgent.calls if sid in a)
        first = next(a for a, _ in FakeAgent.calls if sid in a and "--session-id" in a)
        done = "agent 1 of" in first[2] and turns == 2
        self.out = json.dumps({"session_id": sid, "result": "worked" + ("\nTEAM-DONE" if done else ""),
                               # the session's running total, as Claude Code reports it: $0.25 a turn
                               "total_cost_usd": round(0.25 * turns, 2), "usage": {"input_tokens": 100, "output_tokens": 10}})

    def communicate(self):
        return self.out, ""


def test_a_run_loops_each_agent_until_done_or_out_of_turns_and_restores_team_mode(repo):
    FakeAgent.calls = []
    modes = []
    p = make_plan(repo)
    result = team_run.execute(p, lambda on: modes.append(on) or False, runner=FakeAgent, echo=lambda *_: None,
                              poll_seconds=0.01)
    assert modes == [True, False]  # on for the arm, then back to what it was
    assert subprocess.run(["git", "-C", repo, "branch", "--show-current"], capture_output=True, text=True).stdout.strip() == p["branch"]
    turns = sorted(len(s["turns"]) for s in result["sessions"])
    assert turns == [2, 3] and sum(s["done"] for s in result["sessions"]) == 1
    assert all(kw["cwd"] == repo and kw["env"]["ZENOS_TEAM_RUN"] == p["run"] for _, kw in FakeAgent.calls)
    assert result["status"] == "finished" and result["final_test"]["exit"] == 0
    saved = team_run.load(p["run"])
    assert saved["status"] == "finished" and team_run.latest_run() == p["run"]
    row = team_run.measure(saved, [])
    assert row["turns"] == 5 and row["cost_usd"] == 1.25 and row["said_done"] == 1 and row["final_test"] == "passed"


def test_a_run_stops_at_its_cap_and_refuses_a_dirty_repo(repo):
    FakeAgent.calls = []
    p = make_plan(repo, agents=2, turns=10, budget_usd=0.5)
    result = team_run.execute(p, lambda on: False, runner=FakeAgent, echo=lambda *_: None, poll_seconds=0.01)
    assert sum(len(s["turns"]) for s in result["sessions"]) <= 3  # $0.25 a turn, $0.50 cap, two in flight
    subprocess.run(["git", "-C", repo, "switch", "-q", "main"], check=True)
    (team_run.Path(repo) / "a.txt").write_text("changed\n")
    with pytest.raises(RuntimeError, match="uncommitted changes"):
        team_run.execute(make_plan(repo), lambda on: False, runner=FakeAgent, echo=lambda *_: None)


def test_the_report_counts_collisions_and_failures_another_agent_repeated():
    notes = [
        {"kind": "CLAIM", "session_id": "a", "files": ["shop/cart.py"], "text": "cart totals"},
        {"kind": "CLAIM", "session_id": "b", "files": ["shop/"], "text": "rework shop"},
        {"kind": "FAIL", "session_id": "a", "files": ["shop/cart.py"], "text": "rounding with float quantities breaks totals"},
        {"kind": "FAIL", "session_id": "b", "files": ["shop/cart.py"], "text": "float quantities rounding breaks the totals"},
        {"kind": "FAIL", "session_id": "b", "files": ["shop/tax.py"], "text": "tax table cache is stale"},
    ]
    p = {"run": "r1", "arm": "team", "agent": "claude", "agents": 2, "status": "finished",
         "started": "2026-12-23T10:00:00", "ended": "2026-12-23T10:30:00",
         "sessions": [{"id": "a", "done": True, "turns": [{"cost_usd": 0.5, "output_tokens": 100}]},
                      {"id": "b", "done": False, "turns": [{"cost_usd": None, "output_tokens": 50}]}]}
    row = team_run.measure(p, notes)
    assert row["collisions"] == 1 and row["repeated_failures"] == 1 and row["minutes"] == 30.0
    assert row["cost_usd"] is None and row["output_tokens"] == 150  # no partial cost shown as the whole
    text = team_run.report_text([row])
    assert "repeated FAIL" in text and "2 claim, 3 fail" in text


def test_the_server_gives_the_run_notes_and_the_turn_cost(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {}, "claude_home": str(tmp_path / "home")}, store)
    http = app.test_client()
    http.post("/session/start", json={"session_id": "a", "dev": "mo", "task": "t", "tool": "Claude Code"})
    claim = http.post("/board/write", json={"session_id": "a", "kind": "CLAIM", "text": "x", "files": ["r/x.py"]}).get_json()["id"]
    http.post("/board/write", json={"session_id": "a", "kind": "PATCH_SUMMARY", "text": "files=x | idea=y | evidence=z",
                                    "files": ["r/x.py"]})
    notes = http.get("/board/notes?sessions=a").get_json()["notes"]
    assert [n["kind"] for n in notes] == ["CLAIM", "PATCH_SUMMARY"] and notes[0]["id"] == claim  # closed claim too
    assert http.get("/board/notes?sessions=zz").get_json()["notes"] == []
    assert http.get("/api/team/turn-cost").get_json()["usd"] is None  # no transcripts: the plan says it assumes
    store.close()


def test_an_agent_may_not_start_or_stop_a_paid_run():
    assert hooks._sets_goals({"command": 'zenos team run "add history" --agents 3 --go'})
    assert hooks._sets_goals({"command": "zenos team stop"})
    assert not hooks._sets_goals({"command": 'zenos team run "add history" --agents 3'})  # the plan is free
    assert not hooks._sets_goals({"command": "zenos team report"})


def test_the_key_file_gives_only_the_key_and_the_agents_lose_the_parent_session(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('OTHER_SECRET=x\nexport ANTHROPIC_API_KEY="sk-ant-api03-test-not-real"\n')
    assert team_run.read_key_file(env_file) == {"ANTHROPIC_API_KEY": "sk-ant-api03-test-not-real"}
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent")
    env = team_run.child_env(team_run.read_key_file(env_file), "r1")
    assert "CLAUDECODE" not in env and "CLAUDE_CODE_SESSION_ID" not in env and "OTHER_SECRET" not in env
    assert env["ANTHROPIC_API_KEY"].startswith("sk-ant") and env["ZENOS_TEAM_RUN"] == "r1"


def test_the_key_is_never_saved_with_the_run(repo):
    class Leaky(FakeAgent):
        def __init__(self, argv, **kw):
            super().__init__(argv, **kw)
            self.returncode = 1

        def communicate(self):
            return "", "auth failed for sk-ant-api03-" + "A" * 40

    p = make_plan(repo, agents=2, turns=1)
    team_run.execute(p, lambda on: False, runner=Leaky, echo=lambda *_: None, poll_seconds=0.01,
                     extra_env={"ANTHROPIC_API_KEY": "sk-ant-api03-" + "A" * 40})
    saved = (team_run.RUNS_HOME / p["run"] / "run.json").read_text()
    assert "sk-ant-api03" not in saved and "auth failed" in saved


def test_parts_go_to_the_board_for_the_team_arm_only_and_agents_get_fixed_names(repo):
    FakeAgent.calls = []
    put = []
    parts = ["monthly totals :: history.py, test_history.py", "profile page :: user_profile.py"]
    p = make_plan(repo, turns=1, parts=parts)
    assert p["parts"][0] == {"text": "monthly totals", "files": ["history.py", "test_history.py"]}
    assert "Parts on the board, one agent each: monthly totals (history.py, test_history.py)" in team_run.describe(p)
    team_run.execute(p, lambda on: False, runner=FakeAgent, echo=lambda *_: None, poll_seconds=0.01,
                     put_parts=lambda run, ps: put.append((run, ps)) or ["finding:1", "finding:2"])
    assert put == [(p["run"], p["parts"])]
    assert sorted(kw["env"]["ZENOS_AGENT_NAME"] for _, kw in FakeAgent.calls) == ["agent 1", "agent 2"]
    assert all("claim one open part" in argv[2] for argv, _ in FakeAgent.calls)
    put.clear()
    crowd = make_plan(repo, turns=1, arm="crowd", parts=parts)
    subprocess.run(["git", "-C", repo, "switch", "-q", "main"], check=True)
    team_run.execute(crowd, lambda on: False, runner=FakeAgent, echo=lambda *_: None, poll_seconds=0.01,
                     put_parts=lambda run, ps: put.append(ps) or [])
    assert put == [] and "Parts on the board" not in team_run.describe(crowd)


def test_known_runs_lists_every_run_with_its_sessions(repo):
    FakeAgent.calls = []
    labelled = []
    p = make_plan(repo, turns=1)
    team_run.execute(p, lambda on: False, runner=FakeAgent, echo=lambda *_: None, poll_seconds=0.01,
                     label_runs=labelled.append)
    assert labelled == [{}]  # none before the first
    runs = team_run.known_runs()
    assert list(runs) == [p["run"]] and len(runs[p["run"]]) == 2



def test_a_run_over_several_repos_branches_each_and_works_from_the_workspace(tmp_path):
    import subprocess
    repos = []
    for name in ("api", "client"):
        r = tmp_path / "ws" / name
        r.mkdir(parents=True)
        for cmd in (["git", "init", "-q"], ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q",
                                             "--allow-empty", "-m", "x"]):
            subprocess.run(cmd, cwd=r, check=True)
        repos.append(str(r))
    p = team_run.plan("Goal", 2, "claude", "team", 1, str(tmp_path / "ws"), None, {"usd": 0.5, "source": "x"},
                      repos=repos)
    assert "in each of its 2 repos" in team_run.describe(p)
    assert "api, client are separate git repos" in team_run.first_prompt(p, 0)
    (tmp_path / "ws" / "client" / "f").write_text("x")
    subprocess.run(["git", "add", "f"], cwd=repos[1], check=True)
    with pytest.raises(RuntimeError, match="client has uncommitted"):
        team_run.prepare_branch(p)
    head = lambda r: subprocess.run(["git", "branch", "--show-current"], cwd=r, capture_output=True, text=True).stdout.strip()
    assert head(repos[0]) != p["branch"]  # nothing switched while one repo was not clean
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "f"], cwd=repos[1], check=True)
    team_run.prepare_branch(p)
    assert [head(r) for r in repos] == [p["branch"]] * 2
    single = team_run.plan("Goal", 2, "claude", "team", 1, repos[0], None, {"usd": 0.5, "source": "x"})
    assert single["repos"] == [repos[0]] and "separate git repos" not in team_run.first_prompt(single, 0)


def test_the_parts_request_waits_long_enough_for_the_graph_links(monkeypatch):
    """Linking 12 Acme tasks to their files took the server 24 s; the default 10 s wait gave up
    and stopped the run before any agent started (2026-12-24)."""
    from zenos.connect import status_cli
    seen = {}
    monkeypatch.setattr(status_cli.client, "post", lambda url, path, body, config, timeout=10: seen.update(
        {path: timeout}) or {"ids": []})
    status_cli._post({}, "/board/parts", {"run": "r", "parts": []}, timeout=status_cli.PARTS_TIMEOUT)
    status_cli._post({}, "/team/cost", {})
    assert seen == {"/board/parts": status_cli.PARTS_TIMEOUT, "/team/cost": 10} and status_cli.PARTS_TIMEOUT >= 120
    import inspect
    assert "timeout=PARTS_TIMEOUT" in inspect.getsource(status_cli._team_run_main)


class ChangingAgent(FakeAgent):
    """Agent 1 changes a file at each turn (and is done at its second); agent 2 never changes anything."""

    def __init__(self, argv, **kw):
        super().__init__(argv, **kw)
        sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
        turns = sum(1 for a, _ in FakeAgent.calls if sid in a)
        first = next(a for a, _ in FakeAgent.calls if sid in a and "--session-id" in a)
        if "agent 1 of" in first[2]:
            (team_run.Path(kw["cwd"]) / f"work{turns}.txt").write_text("x\n")


def test_without_zenos_a_waiting_agent_s_turns_are_held_until_the_repos_change(repo):
    FakeAgent.calls = []
    said = []
    p = make_plan(repo, arm="bare", agents=2, turns=10)
    result = team_run.execute(p, lambda on: False, runner=ChangingAgent, echo=said.append, poll_seconds=0.01,
                              wait_seconds=0.05)
    turns = {s["index"]: len(s["turns"]) for s in result["sessions"]}
    assert turns[0] == 2 and result["sessions"][0]["done"]
    assert 1 <= turns[1] <= 4  # without holding back it would use all 10 turns only looking again
    assert any("every agent is waiting" in str(x) for x in said)


class RelayAgent:
    """Stands in for `claude -p` in a relay: one turn per task, then done; notes who ran when."""
    calls, running, overlap = [], 0, False

    def __init__(self, argv, **kw):
        RelayAgent.calls.append((argv, kw))
        RelayAgent.running += 1
        RelayAgent.overlap = RelayAgent.overlap or RelayAgent.running > 1
        self.pid, self.returncode = 0, 0
        sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
        self.out = json.dumps({"session_id": sid, "result": "done\nTEAM-DONE", "total_cost_usd": 0.3,
                               "usage": {"input_tokens": 100, "output_tokens": 10}})

    def communicate(self):
        RelayAgent.running -= 1
        return self.out, ""


def test_a_relay_runs_each_task_by_a_new_agent_one_after_the_other_in_dependency_order(repo):
    """Mo, 2026-12-28: measure what the next agent gets from the graph."""
    RelayAgent.calls, RelayAgent.overlap = [], False
    tasks = [{"task_id": "T2", "text": "totals use the cache", "files": ["cache.py"], "depends_on": ["T1"]},
             {"task_id": "T1", "text": "add a cache", "files": ["cache.py"], "depends_on": []},
             {"task_id": "T3", "text": "profile page", "files": ["profile.py"], "depends_on": []}]
    with pytest.raises(ValueError):
        make_plan(repo, relay=True)  # a relay needs tasks
    p = make_plan(repo, arm="team", relay=True, parts=tasks, turns=2)
    assert [x["task_id"] for x in p["parts"]] == ["T1", "T2", "T3"] and p["agents"] == 1
    assert p["estimate_usd"] == 2.4 and "3 tasks one after the other, each by a new claude agent" in team_run.describe(p)
    result = team_run.execute(p, lambda on: False, runner=RelayAgent, echo=lambda *_: None, poll_seconds=0.01,
                              put_parts=lambda run, ps: ["finding:1", "finding:2", "finding:3"])
    firsts = [argv for argv, _ in RelayAgent.calls if "--session-id" in argv]
    assert len(firsts) == 3 and len({a[a.index("--session-id") + 1] for a in firsts}) == 3  # a new agent each
    assert ["T1: add a cache" in firsts[0][2], "T2: totals use the cache" in firsts[1][2]] == [True, True]
    assert "claim it first (board_write kind=CLAIM part=finding:1)" in firsts[0][2] and "T2" not in firsts[0][2]
    assert not RelayAgent.overlap and [s["part"] for s in result["sessions"]] == ["T1", "T2", "T3"]
    assert all(s["done"] for s in result["sessions"])
    subprocess.run(["git", "-C", repo, "switch", "-q", "main"], check=True)
    RelayAgent.calls = []
    bare = make_plan(repo, arm="bare", relay=True, parts=tasks, turns=1)
    team_run.execute(bare, lambda on: False, runner=RelayAgent, echo=lambda *_: None, poll_seconds=0.01,
                     put_parts=lambda run, ps: pytest.fail("no board without zenos"))
    assert all("--bare" in argv and "zenos board" not in argv[2] for argv, _ in RelayAgent.calls)
