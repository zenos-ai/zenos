"""Tasks as parts linked through the graph, and each part's starting context (PLAN.md section
17, steps 2 and 3). A small two-repo project built with zenos's own importer; no model call."""
import json

import pytest

from zenos.build.code import import_repo
from zenos.connect.server import create_app
from zenos.store.schema import Store, now
from zenos.work import board, parts, team_run


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def project(tmp_path):
    shop, client = tmp_path / "shop", tmp_path / "client"
    write(shop / "cart.py", '"""Shopping cart totals and invoice rounding."""\n\n'
                            'def cart_total(items):\n    """Sum of line prices in cents, with invoice rounding."""\n'
                            '    return sum(round_cents(i) for i in items)\n\n\n'
                            'def round_cents(value):\n    return int(round(value))\n')
    write(shop / "tests" / "test_cart.py", "from cart import cart_total\n\n\ndef test_total():\n"
                                            "    assert cart_total([1.4, 2.6]) == 4\n")
    write(shop / "shipping.py", '"""Shipping zones and parcel weights."""\n\ndef parcel_weight(box):\n    return box * 2\n')
    write(client / "api.py", '"""HTTP client for the shop."""\n\ndef fetch_cart_total(session):\n'
                             '    """Ask the server for the cart total."""\n    return session.get("/cart/total")\n')
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo(shop, store, repo_name="shop")
    import_repo(client, store, repo_name="client")
    store.insert_edges([{"src": "client:api.py::fetch_cart_total", "dst": "shop:cart.py::cart_total",
                         "type": "calls", "created_at": now()}])  # a link across repos
    store.insert_nodes([{"id": "kpi:cents", "part": "private", "type": "KPI", "title": "money in cents",
                         "body": json.dumps({"text": "All money stays in integer cents"}), "source": "manage"}])
    store.insert_edges([{"src": "kpi:cents", "dst": "shop:cart.py", "type": "applies_to", "created_at": now()}])
    yield store
    store.close()


def turn_end(http, sid, ok):
    """What the Stop hook sends at the end of a turn: the trail (with its test run), then turn_end."""
    tests = [] if ok is None else [{"command": "python3 -m pytest -q -> " + ("passed" if ok else "1 failed"), "ok": ok,
                                    "run": "python3 -m pytest -q", "repo": "shop"}]
    http.post("/checkpoint/auto", json={"session_id": sid, "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "edit", "t": "x", "f": ["shop/cart.py"]}] + [{"k": "test", "t": t["command"], "ok": ok} for t in tests],
        "outcome": "", "tests": tests}})
    return http.post("/team/turn_end", json={"session_id": sid}).get_json()["text"]


def test_a_tasks_file_is_checked(tmp_path):
    good = tmp_path / "tasks.json"
    good.write_text(json.dumps({"goal": "Sprint", "tasks": [
        {"id": "t1", "text": "Round invoice totals"}, {"id": "t2", "text": "Show it in the client", "depends_on": ["t1"]}]}))
    tasks = parts.load_tasks(good)
    assert tasks["goal"] == "Sprint" and tasks["tasks"][1]["depends_on"] == ["t1"]
    for bad, why in (({"tasks": []}, "needs"), ({"tasks": [{"id": "a"}]}, "id and a text"),
                     ({"tasks": [{"id": "a", "text": "x"}, {"id": "a", "text": "y"}]}, "twice"),
                     ({"tasks": [{"id": "a", "text": "x", "depends_on": ["z"]}]}, "unknown"),
                     ({"tasks": [{"id": "a", "text": "x", "depends_on": ["b"]}, {"id": "b", "text": "y", "depends_on": ["a"]}]}, "circle")):
        good.write_text(json.dumps(bad))
        with pytest.raises(parts.TasksError, match=why):
            parts.load_tasks(good)


def test_the_graph_links_a_task_to_its_files(project):
    found = parts.link(project, "fix the invoice rounding in the cart total")
    assert found["files"][0] == "shop/cart.py" and "shop/tests/test_cart.py" not in found["files"]  # tests kept apart
    assert "shipping.py" not in " ".join(found["files"])
    assert any(s.endswith("::cart_total") for s in found["symbols"])


def test_the_brief_names_files_linked_code_tests_kpis_and_the_test_command(project):
    piece = {"text": "t1: fix the invoice rounding", "files": ["shop/cart.py"]}
    text = parts.brief(project, piece, test_commands={"shop": "python3 -m pytest -q"})
    assert "Starting context for your part" in text
    assert "shop/cart.py - cart_total, round_cents" in text
    assert "client/api.py: cart_total is called by fetch_cart_total" in text  # across repos
    assert "shop/tests/test_cart.py" in text and "run with shop: python3 -m pytest -q" in text
    assert "KPI kpi:cents: All money stays in integer cents" in text
    assert len(text) <= parts.BRIEF_CHARS
    assert len(parts.brief(project, piece, budget=200)) <= 200


def test_parts_open_after_their_dependencies_and_the_claim_answers_with_the_brief(project):
    app = create_app({"org": "acme", "repos": {}}, project)
    http = app.test_client()
    for sid in ("a", "b"):
        http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "shop", "team_run": "r1",
                                          "agent_name": f"agent {sid}"})
    ids = http.post("/board/parts", json={"run": "r1", "parts": [
        {"task_id": "t1", "text": "fix the invoice rounding in the cart total"},
        {"task_id": "t2", "text": "show the cart total in the client", "depends_on": ["t1"]}]}).get_json()["ids"]
    first = board.get(project, ids[0])
    assert first["files"][0] == "shop/cart.py" and first["text"].startswith("t1: ")  # linked by the graph
    assert [p["id"] for p in board.open_parts(project, "r1")] == [ids[0]]  # t2 waits for t1
    waits = http.post("/board/write", json={"session_id": "b", "kind": "CLAIM", "text": "client", "part": ids[1]})
    assert waits.status_code == 400 and "waits for t1" in waits.get_json()["error"]
    got = http.post("/board/write", json={"session_id": "a", "kind": "CLAIM", "text": "rounding", "part": ids[0]}).get_json()
    assert "Starting context for your part" in got["text"] and "shop/cart.py" in got["text"]
    http.post("/board/write", json={"session_id": "a", "kind": "PATCH_SUMMARY", "text": "files=cart.py | idea=round | evidence=ok",
                                    "files": ["shop/cart.py"]})
    turn_end(http, "a", ok=True)
    assert [p["id"] for p in board.open_parts(project, "r1")] == [ids[1]]  # now t2 is open
    assert "client/api.py" in http.get(f"/board/brief?id={ids[1]}").get_json()["text"]
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()


def test_every_arm_gets_the_same_tasks_and_only_the_team_claims_parts(tmp_path):
    f = tmp_path / "tasks.json"
    f.write_text(json.dumps({"goal": "Sprint", "tasks": [{"id": "t1", "text": "Round invoices"},
                                                         {"id": "t2", "text": "Client view", "depends_on": ["t1"]}]}))
    run_parts = team_run.parts_from_tasks(parts.load_tasks(f))
    for arm in ("team", "solo", "crowd"):
        p = team_run.plan("Sprint", 3, "claude", arm, 2, str(tmp_path), "true", {"usd": 0.5, "source": "x"}, parts=run_parts)
        prompt = team_run.first_prompt(p, 0)
        assert "- t1: Round invoices" in prompt and "- t2: Client view (after t1)" in prompt
        assert ("claim one open part" in prompt) == (arm == "team")


def test_a_dependent_task_also_gets_the_files_of_the_task_it_builds_on(project):
    app = create_app({"org": "acme", "repos": {}}, project)
    ids = app.test_client().post("/board/parts", json={"run": "r1", "parts": [
        {"task_id": "t1", "text": "fix the invoice rounding in the cart total"},
        {"task_id": "t2", "text": "parcel weight for shipping zones", "depends_on": ["t1"]}]}).get_json()["ids"]
    second = board.get(project, ids[1])
    assert "shop/shipping.py" in second["files"] and "shop/cart.py" in second["files"]


def test_generic_file_names_do_not_pass_for_tests():
    assert parts._stem("acme/tests/core/__init__.py") in parts.GENERIC_STEMS
    assert parts._is_test("shop/tests/test_cart.py") and parts._is_test("web/src/cart.test.ts")
    assert not parts._is_test("shop/cart.py")


def started(project, sids=("a",)):
    app = create_app({"org": "acme", "repos": {}}, project)
    http = app.test_client()
    for sid in sids:
        http.post("/session/start", json={"session_id": sid, "dev": "mo", "task": "shop", "team_run": "r1",
                                          "agent_name": f"agent {sid}"})
    ids = http.post("/board/parts", json={"run": "r1", "parts": [
        {"task_id": "t1", "text": "fix the invoice rounding in the cart total", "files": ["shop/cart.py"]},
        {"task_id": "t2", "text": "parcel weight for shipping zones", "files": ["shop/shipping.py"]}]}).get_json()["ids"]
    return app, http, ids


def finish(http, sid, part):
    http.post("/board/write", json={"session_id": sid, "kind": "CLAIM", "text": "mine", "part": part})
    http.post("/board/write", json={"session_id": sid, "kind": "PATCH_SUMMARY", "text": "files=cart.py | idea=x | evidence=y",
                                    "files": ["shop/cart.py"]})


def test_a_part_whose_tests_failed_needs_tests_is_asked_once_and_is_done_when_they_pass(project):
    app, http, ids = started(project)
    finish(http, "a", ids[0])
    ask = turn_end(http, "a", ok=False)
    piece = board.get(project, ids[0])
    assert piece["status"] == "needs tests" and not piece["done"] and piece["last_test"]["ok"] is False
    assert "not done yet" in ask and ids[0] in ask
    assert "needs tests" in board.line(piece)
    assert "not done yet" not in (turn_end(http, "a", ok=False) or "")  # asked once
    assert turn_end(http, "a", ok=True) is None
    piece = board.get(project, ids[0])
    assert piece["done"] and piece["status"] == "done" and piece["last_test"] == {"command": "python3 -m pytest -q", "ok": True}
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()


def test_a_part_with_no_test_run_is_not_done(project):
    app, http, ids = started(project)
    finish(http, "a", ids[0])
    assert "not done yet" in turn_end(http, "a", ok=None)
    assert board.get(project, ids[0])["status"] == "needs tests"


def test_turn_costs_go_to_the_part_held_and_add_up_to_the_run(project):
    from zenos.dashboard.data import team_board
    app, http, ids = started(project, ("a", "b"))
    http.post("/team/cost", json={"session_id": "a", "turn": 0, "usd": 0.30})  # before any claim: no part
    http.post("/board/write", json={"session_id": "a", "kind": "CLAIM", "text": "mine", "part": ids[0]})
    assert http.post("/team/cost", json={"session_id": "a", "turn": 1, "usd": 0.45}).get_json()["part"] == ids[0]
    http.post("/team/cost", json={"session_id": "a", "turn": 1, "usd": 0.45})  # sent twice: counted once
    http.post("/board/write", json={"session_id": "b", "kind": "CLAIM", "text": "mine", "part": ids[1]})
    http.post("/team/cost", json={"session_id": "b", "turn": 0, "usd": 0.25})
    assert http.post("/team/cost", json={"session_id": "b", "turn": 1, "usd": "x"}).status_code == 400
    run = team_board(project)["runs"][0]
    assert run["run"] == "r1" and run["agents"] == 2
    assert run["cost_usd"] == pytest.approx(1.00) and run["parts_cost_usd"] == pytest.approx(0.70)
    assert run["other_cost_usd"] == pytest.approx(0.30)
    rows = {r["id"]: r for r in run["parts"]}
    assert rows[ids[0]]["agent"] == "agent a" and rows[ids[0]]["cost_usd"] == pytest.approx(0.45)
    assert rows[ids[1]]["status"] == "claimed" and rows[ids[1]]["cost_usd"] == pytest.approx(0.25)


def test_the_launcher_sends_each_turns_cost(tmp_path, monkeypatch):
    assert ".zenos" not in str(team_run.RUNS_HOME)  # conftest: never the real runs folder
    repo = tmp_path / "repo"
    repo.mkdir()
    import subprocess
    for cmd in (["git", "init", "-q"], ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(cmd, cwd=repo, check=True)
    p = team_run.plan("Goal", 1, "claude", "solo", 2, str(repo), "true", {"usd": 0.5, "source": "x"})

    class Proc:
        pid, returncode = 1, 0

        def communicate(self):
            calls["n"] += 1  # Claude Code reports the session's running total
            return json.dumps({"result": "working", "total_cost_usd": round(0.12 * calls["n"], 2), "session_id": "s"}), ""
    calls = {"n": 0}
    sent = []
    team_run.execute(p, lambda on: False, runner=lambda *a, **k: Proc(), echo=lambda m: None,
                     post_cost=lambda sid, turn, usd: sent.append((turn, usd)))
    assert sent == [(0, 0.12), (1, 0.12)]


def test_a_bare_agent_gets_no_zenos_context(tmp_path, monkeypatch):
    """--arm bare (section 17, step 5): the same agents on the same tasks, without zenos."""
    assert ".zenos" not in str(team_run.RUNS_HOME)  # conftest: never the real runs folder
    monkeypatch.setenv("ZENOS_SERVER_URL", "http://localhost:1")
    repo = tmp_path / "repo"
    repo.mkdir()
    import subprocess
    for cmd in (["git", "init", "-q"], ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(cmd, cwd=repo, check=True)
    f = tmp_path / "tasks.json"
    f.write_text(json.dumps({"goal": "Sprint", "tasks": [{"id": "t1", "text": "Round invoices"}]}))
    p = team_run.plan("Sprint", 2, "claude", "bare", 1, str(repo), "python3 -m pytest", {"usd": 0.5, "source": "x"},
                      parts=team_run.parts_from_tasks(parts.load_tasks(f)))
    assert p["agents"] == 2
    calls, modes, posted = [], [], []

    class Proc:
        pid, returncode = 1, 0

        def communicate(self):
            return json.dumps({"result": "TEAM-DONE", "total_cost_usd": 0.1, "session_id": "s"}), ""

    def runner(argv, **kw):
        calls.append((argv, kw["env"], kw.get("stdin")))
        return Proc()
    team_run.execute(p, lambda on: modes.append(on) or False, runner=runner, echo=lambda m: None,
                     extra_env={"ANTHROPIC_API_KEY": "k"}, put_parts=lambda *a: posted.append(a) or [],
                     post_cost=lambda *a: posted.append(a))
    assert len(calls) == 2 and modes[0] is False and not posted  # team mode off, no parts, no costs sent
    for argv, env, stdin in calls:
        assert "--bare" in argv and "--strict-mcp-config" in argv and stdin == subprocess.DEVNULL
        assert not any("zenos" in a for a in argv[argv.index("--allowedTools"):])
        prompt = argv[argv.index("-p") + 1]
        assert "- t1: Round invoices" in prompt and "zenos" not in prompt and "board" not in prompt
        assert not [k for k in env if k.startswith("ZENOS_")] and env["ANTHROPIC_API_KEY"] == "k"
    with pytest.raises(ValueError, match="Claude Code only"):
        team_run.plan("x", 2, "codex", "bare", 1, str(repo), None, {})
    team = team_run.plan("Sprint", 2, "claude", "team", 1, str(repo), None, {"usd": 0.5, "source": "x"})
    argv = team_run.command(team, "go", {"id": "s"}, True)
    assert "--bare" not in argv and "mcp__zenos" in argv


def _repo(tmp_path):
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    for cmd in (["git", "init", "-q"], ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(cmd, cwd=repo, check=True)
    return str(repo)


class FakeAgent:
    """Claude Code's turns: each call returns the next (exit, session running total in $, said)."""
    def __init__(self, turns):
        self.turns, self.calls = list(turns), []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        exit_code, total, said = self.turns.pop(0)
        out = "" if total is None else json.dumps({"result": said, "total_cost_usd": total, "session_id": "s"})

        class Proc:
            pid, returncode = 1, exit_code

            def communicate(self):
                return out, "" if total is not None else "killed"
        return Proc()


def test_a_turns_cost_is_the_change_in_the_sessions_running_total(tmp_path):
    """Acme run 2026-12-24: one agent's turns reported 0.78, 0.83, ... 1.25 (running totals),
    summed to $7.9 for a session that cost $1.25."""
    p = team_run.plan("Goal", 1, "claude", "solo", 3, _repo(tmp_path), None, {"usd": 0.5, "source": "x"})
    sent = []
    team_run.execute(p, lambda on: False, runner=FakeAgent([(0, 0.5, "a"), (0, 0.7, "b"), (0, 0.95, "c")]),
                     echo=lambda m: None, post_cost=lambda sid, turn, usd: sent.append(usd))
    costs = [t["cost_usd"] for t in p["sessions"][0]["turns"]]
    assert costs == pytest.approx([0.5, 0.2, 0.25]) and sent == pytest.approx([0.5, 0.2, 0.25])
    assert team_run.measure(p, [])["cost_usd"] == pytest.approx(0.95)


def test_a_turn_stopped_at_its_cost_limit_is_not_the_agents_end(tmp_path):
    """Acme run 2026-12-24: two of four agents hit --max-budget-usd on their first turn (exit 1,
    with a result) and the launcher ended them."""
    p = team_run.plan("Goal", 1, "claude", "solo", 3, _repo(tmp_path), None, {"usd": 0.5, "source": "x"})
    fake = FakeAgent([(1, 0.9, ""), (0, 1.2, "TEAM-DONE")])
    team_run.execute(p, lambda on: False, runner=fake, echo=lambda m: None)
    assert len(p["sessions"][0]["turns"]) == 2 and p["sessions"][0]["done"]
    (tmp_path / "k").mkdir()
    killed = team_run.plan("Goal", 1, "claude", "solo", 3, _repo(tmp_path / "k"), None, {"usd": 0.5, "source": "x"})
    team_run.execute(killed, lambda on: False, runner=FakeAgent([(143, None, "")]), echo=lambda m: None)
    assert len(killed["sessions"][0]["turns"]) == 1  # no result came back: the agent is gone


def test_a_turn_cap_can_be_set(tmp_path):
    p = team_run.plan("Goal", 4, "claude", "team", 8, _repo(tmp_path), None, {"usd": 0.6, "source": "x"}, turn_cap_usd=3.0)
    assert p["turn_cap_usd"] == 3.0 and "--max-budget-usd" in team_run.command(p, "x", {"id": "s"}, True)


def test_an_agent_with_nothing_to_do_waits_then_stops_instead_of_spending_turns(tmp_path):
    p = team_run.plan("Goal", 2, "claude", "team", 5, _repo(tmp_path), None, {"usd": 0.5, "source": "x"},
                      parts=[{"task_id": "t1", "text": "a", "depends_on": [], "files": []}])
    answers = {"n": 0}

    def has_work(sid):
        answers["n"] += 1
        return {"open": 0, "mine": 0, "left": 1}  # another agent holds the last part
    ended = []
    fake = FakeAgent([(0, 0.1, "working")] * 2 + [(0, 0.2, "TEAM-DONE")])
    team_run.execute(p, lambda on: False, runner=fake, echo=lambda m: None, put_parts=lambda run, parts: ["finding:x"],
                     has_work=has_work, agent_end=ended.append, wait_seconds=0.01)
    turns = sorted(len(s["turns"]) for s in p["sessions"])
    assert turns == [1, 1] and answers["n"] >= 1  # neither spent a second turn with nothing to do
    assert sorted(ended) == sorted(s["id"] for s in p["sessions"])  # each agent's end is reported: its parts go back


def test_a_gone_agents_unconfirmed_part_goes_back_to_the_team(project):
    app, http, ids = started(project, ("a", "b"))
    finish(http, "a", ids[0])  # finished, but no turn end with a passing test came
    taken = http.post("/board/write", json={"session_id": "b", "kind": "CLAIM", "text": "mine", "part": ids[0]})
    assert taken.status_code == 400 and "waits for its tests" in taken.get_json()["error"]
    assert http.get("/team/work?run=r1&session_id=b").get_json() == {"open": 1, "mine": 0, "left": 2}
    assert http.get("/team/work?run=r1&session_id=a").get_json()["mine"] == 0  # waiting for its test check is not work
    assert http.post("/team/agent_end", json={"session_id": "a"}).get_json()["reopened"] == [ids[0]]
    piece = board.get(project, ids[0])
    assert piece["status"] == "open" and "without a passing test run" in piece["unconfirmed"]
    got = http.post("/board/write", json={"session_id": "b", "kind": "CLAIM", "text": "mine", "part": ids[0]}).get_json()
    assert "without a passing test run" in got["text"] and "run the tests" in got["text"]


def test_a_gone_agents_tested_part_stays_done(project):
    app, http, ids = started(project, ("a",))
    finish(http, "a", ids[0])
    http.post("/checkpoint/auto", json={"session_id": "a", "reason": "turn end", "changes": [], "trail": {
        "steps": [{"k": "test", "t": "pytest -> ok", "ok": True}], "outcome": "", "tests": [{"command": "pytest -> ok", "ok": True}]}})
    assert http.post("/team/agent_end", json={"session_id": "a"}).get_json()["reopened"] == []
    assert board.get(project, ids[0])["done"]


def test_a_test_runs_result_is_read_from_its_output():
    from zenos.connect.hooks import _test_ok
    assert _test_ok({"stdout": "....\n12 passed in 0.5s", "stderr": "", "interrupted": False}) is True
    assert _test_ok({"stdout": "1 failed, 11 passed in 0.5s", "stderr": ""}) is False
    assert _test_ok({"stdout": "FAILED tests/test_x.py::test_a - assert 1 == 2"}) is False
    assert _test_ok({"stdout": "ok", "interrupted": True}) is False
    assert _test_ok({"stdout": "", "stderr": ""}) is None and _test_ok(None) is None
    assert _test_ok("Ran 5 tests in 0.1s\n\nOK") is True


def posttool(http, sid, edited=False, test_ok=None):
    step = {"kinds": ["edit"] if edited else ["test"], "test": None if edited else "python3 -m pytest -q",
            "looks_for_tests": False}
    if test_ok is not None:
        step["test_ok"] = test_ok
    http.post("/posttool", json={"session_id": sid, "file_ids": ["shop:cart.py"] if edited else [], "edited": edited,
                                 "tool_name": "Edit" if edited else "Bash", "step": step})


def test_a_finished_part_is_done_at_once_when_its_tests_passed_after_the_last_edit(project):
    """Acme run 2026-12-24: T1 stayed "checking" for the rest of its finisher's long turn, and
    the three parts waiting for it stayed blocked."""
    app, http, ids = started(project, ("a",))
    http.post("/board/write", json={"session_id": "a", "kind": "CLAIM", "text": "mine", "part": ids[0]})
    posttool(http, "a", test_ok=True)   # a run before the change does not count
    posttool(http, "a", edited=True)
    got = http.post("/board/write", json={"session_id": "a", "kind": "PATCH_SUMMARY", "text": "files=cart.py | idea=x | evidence=y",
                                          "files": ["shop/cart.py"]}).get_json()["text"]
    assert board.get(project, ids[0])["status"] == "checking" and "run the tests" in got
    posttool(http, "a", test_ok=False)
    assert board.get(project, ids[0])["status"] == "needs tests"
    posttool(http, "a", test_ok=True)   # mid-turn: no turn end needed
    piece = board.get(project, ids[0])
    assert piece["done"] and piece["last_test"]["ok"] is True
    assert board.work(project, "r1", "a") == {"open": 1, "mine": 0, "left": 1}


def test_a_summary_naming_an_unclaimed_part_finishes_it(project):
    """Acme run 2026-12-24: T7 was done and summarised without a claim, and stayed open."""
    app, http, ids = started(project, ("a", "b"))
    posttool(http, "a", edited=True)
    posttool(http, "a", test_ok=True)
    http.post("/board/write", json={"session_id": "a", "kind": "PATCH_SUMMARY", "text": "files=x | idea=y | evidence=z",
                                    "part": ids[1]})
    assert board.get(project, ids[1])["done"]
    http.post("/board/write", json={"session_id": "b", "kind": "CLAIM", "text": "mine", "part": ids[0]})
    taken = http.post("/board/write", json={"session_id": "a", "kind": "PATCH_SUMMARY", "text": "files=x | idea=y | evidence=z",
                                            "part": ids[0]})
    assert taken.status_code == 400 and "claimed by another agent" in taken.get_json()["error"]


def test_agents_are_told_not_to_wait_inside_a_turn(tmp_path):
    p = team_run.plan("Goal", 2, "claude", "team", 2, str(tmp_path), None, {"usd": 0.5, "source": "x"},
                      parts=[{"task_id": "t1", "text": "a", "depends_on": [], "files": []}])
    for prompt in (team_run.first_prompt(p, 0), team_run.next_prompt(p)):
        assert "never sleep, poll or retry in a loop" in prompt
    assert "PATCH_SUMMARY with part=<id>" in team_run.first_prompt(p, 0)


def test_the_tier_guard_never_cuts_a_team_run_agents_turn(tmp_path, monkeypatch):
    """Acme run 2026-12-24: the folder's tier guard ended every resumed turn after a few calls,
    and the test results of those calls never reached the server."""
    from zenos.connect import hooks
    sent = []
    monkeypatch.setattr(hooks, "_post", lambda url, path, body, config, event, timeout=10: sent.append((path, body)) or {})
    monkeypatch.setattr(hooks, "_transcript_latest_prompt_size", lambda path: 200000)
    monkeypatch.setattr(hooks, "_local_changes", lambda config, sid: None)
    out = []
    monkeypatch.setattr(hooks, "_out", lambda *a, **k: out.append((a, k)))
    config = {"workspace": str(tmp_path), "repos": {}, "tier_guard_tokens": 88000, "server_url": "http://x"}
    data = {"session_id": "s1", "tool_name": "Bash", "transcript_path": "t.jsonl", "cwd": str(tmp_path),
            "tool_input": {"command": "python -m pytest -q tests"}, "tool_response": {"stdout": "3 passed in 0.1s", "stderr": ""}}
    monkeypatch.setenv("ZENOS_TEAM_RUN", "r1")
    hooks.post_tool_use(dict(data), config)
    assert "/tier_guard/split" not in [p for p, _ in sent]
    assert not any(k.get("extra", {}).get("continue") is False for _, k in out)
    # outside a team run the guard still acts, and the test result is still sent
    monkeypatch.delenv("ZENOS_TEAM_RUN")
    sent.clear(); out.clear()
    hooks.post_tool_use(dict(data), config)
    assert [p for p, _ in sent][:1] == ["/tier_guard/split"]
    step = next(b["step"] for p, b in sent if p == "/posttool")
    assert step["test_ok"] is True


def test_a_team_run_checks_the_folder_before_it_spends(tmp_path):
    (tmp_path / ".zenos.json").write_text(json.dumps({"tier_guard_tokens": 88000}))
    (tmp_path / ".claude").mkdir()
    settings = {"hooks": {"PostToolUse": [{"hooks": [{"command": "/old/python -I -m zenos.connect.hooks post-tool-use"}]}],
                          "Stop": [{"hooks": [{"command": "/usr/local/bin/my-stop-hook"}]}]}}
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(settings))
    lines, problems = team_run.folder_check(str(tmp_path), "team", python="/new/python")
    assert any("tier guard (88000 tokens) is off" in l for l in lines)
    assert any("not zenos's may end turns" in l for l in lines)
    assert len(problems) == 1 and "/old/python" in problems[0]
    settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"] = "/new/python -I -m zenos.connect.hooks post-tool-use"
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(settings))
    assert team_run.folder_check(str(tmp_path), "team", python="/new/python")[1] == []
    assert team_run.folder_check(str(tmp_path), "bare", python="/new/python") == ([], [])


def test_the_end_test_never_reads_the_terminal_and_has_a_time_limit(tmp_path):
    """Acme run 2026-12-24: a test read the terminal of a run started in the background, and the
    shell suspended the whole run."""
    import sys
    reads = f'{sys.executable} -c "import sys; print(repr(sys.stdin.read()))"'
    got = team_run.final_test(reads, str(tmp_path))
    assert got["exit"] == 0 and "''" in got["tail"]
    own_group = f'{sys.executable} -c "import os; print(os.getpgrp() == os.getpid())"'
    assert "True" in team_run.final_test(own_group, str(tmp_path))["tail"]
    hangs = f'{sys.executable} -c "import time; print(1, flush=True); time.sleep(60)"'
    got = team_run.final_test(hangs, str(tmp_path), seconds=1)
    assert got["timed_out"] and got["exit"] is None and "no result after 1 s" in got["tail"]



def test_only_the_team_arm_is_told_to_end_its_turn_and_wait(tmp_path):
    """Bare Acme run 2026-12-24: the wait rule reached the bare arm, whose launcher starts the
    next turn at once - its agents spent turns waiting. Every arm's prompts are checked."""
    for arm in team_run.ARMS:
        agent = "claude"
        p = team_run.plan("Goal", 2, agent, arm, 2, str(tmp_path), None, {"usd": 0.5, "source": "x"},
                          parts=[{"task_id": "t1", "text": "a", "depends_on": [], "files": []}])
        prompts = [team_run.first_prompt(p, i) for i in range(p["agents"])] + [team_run.next_prompt(p)]
        waits = ["end your turn now" in x for x in prompts]
        assert all(waits) if arm == "team" else not any(waits), arm
        assert all(team_run.DONE in x for x in prompts)


def test_a_stop_during_the_setup_stops_the_run(tmp_path, monkeypatch, capsys):
    """Rehearsal 2026-12-24: run.json did not exist yet during the setup, the stop crashed before
    writing STOP, and the run went on."""
    from zenos.connect import status_cli
    monkeypatch.setattr(team_run, "RUNS_HOME", tmp_path)
    (tmp_path / "r1").mkdir()
    status_cli.team_main(["stop", "r1"])
    assert (tmp_path / "r1" / "STOP").exists() and "while it was starting" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        status_cli.team_main(["stop", "nope"])


def test_the_run_is_saved_before_its_setup(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(team_run, "prepare_branch", lambda p: seen.append((team_run.run_dir(p["run"]) / "run.json").exists()))
    p = team_run.plan("Goal", 1, "claude", "solo", 1, str(tmp_path), None, {"usd": 0.5, "source": "x"})
    (team_run.run_dir(p["run"])).mkdir(parents=True, exist_ok=True)
    (team_run.run_dir(p["run"]) / "STOP").touch()
    team_run.execute(p, lambda on: False, runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no agent may start")))
    assert seen == [True]
