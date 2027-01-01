"""What agents are told, by kind, and whether they use it; the handoff to the next agent (Mo,
2026-12-28). Everything is read from the graph."""
import json

from tests.test_learn import solved
from tests.test_parts import posttool, project, started  # noqa: F401 - fixtures and helpers
from zenos.work import hints as hints_mod
from zenos.work import layer, told


def touch(http, sid, file_id="shop:cart.py", edited=False):
    step = {"kinds": ["edit" if edited else "read"], "test": None, "looks_for_tests": False}
    return http.post("/posttool", json={"session_id": sid, "file_ids": [file_id], "edited": edited, "step": step,
                                        "tool_name": "Edit" if edited else "Read"}).get_json()["text"] or ""


def test_the_next_agent_first_gets_what_worked_with_its_test_and_what_failed_even_from_an_open_session(project):
    app, http, ids = started(project, ("a", "b", "c"))  # c started before the others wrote anything
    http.post("/board/write", json={"session_id": "b", "kind": "FAIL", "files": ["shop/cart.py"],
                                    "text": "rounding the total once loses a cent on three lines of 0.335"})
    solved(http, "a", ids[0], "round each line to cents before summing")  # session a never ends: no Path
    told_now = touch(http, "c")
    assert told_now.startswith("Before you work on shop/cart.py - what the team already knows:")
    assert "Worked: round each line to cents before summing - tests passed: python3 -m pytest -q" in told_now
    assert "Failed: rounding the total once loses a cent" in told_now
    assert touch(http, "c") == ""  # once per file per session
    kinds = {h["kind"] for h in layer.get_session(project, "c")["hints"]}
    assert {"what worked", "what failed"} <= kinds


def test_what_is_told_is_watched_by_kind_and_counted_from_the_graph(project):
    app, http, ids = started(project, ("a", "c"))
    solved(http, "a", ids[0], "round each line to cents before summing")
    touch(http, "c")
    touch(http, "c", edited=True)  # it changed the file it was told about
    stats = told.use_by_kind(project)
    assert stats["what worked"]["given"] == 1 and stats["what worked"]["used"] == 0  # the test command not run yet
    http.post("/posttool", json={"session_id": "c", "file_ids": [], "tool_name": "Bash",
                                 "step": {"kinds": ["test"], "test": "python3 -m pytest -q", "looks_for_tests": False,
                                          "test_ok": True}})
    assert told.use_by_kind(project)["what worked"]["used"] == 1
    assert "skill" in told.use_by_kind(project)  # the skill told on touching the file is watched too


def test_a_kind_agents_measurably_ignore_is_told_once_a_session_and_rules_never_held_back(project):
    assert told.upper(0, 3) > 0.5 and told.upper(0, 5) < 0.5 and told.upper(15, 42) > 0.5
    app, http, ids = started(project, ("a", "b", "c"))
    ignored = [dict(hints_mod.new_hint(["shop/cart.py"], {}, "tool", kind=k), status="ignored")
               for k in ("fact", "rule") for _ in range(6)]
    layer.add_hints(project, "b", ignored)
    held = told.held_back(project)
    assert "fact" in held and "rule" not in held and "6" in held["fact"]
    for text in ("cart_total takes prices in cents", "round_cents rounds half to even"):
        http.post("/board/write", json={"session_id": "a", "kind": "FACT", "files": ["shop/cart.py"], "text": text})
    told_now = touch(http, "c")
    assert told_now.count("Fact:") == 1  # the second is held back


def test_a_long_session_keeps_the_verdicts_of_the_hints_it_drops(project):
    started(project, ("a",))
    many = [dict(hints_mod.new_hint(["shop/cart.py"], {}, "tool", kind="fact"), status="used")
            for _ in range(hints_mod.MAX_HINTS + 7)]
    layer.add_hints(project, "a", many)
    body = json.loads(project.get_node("session:a")["body"])
    assert len(body["hints"]) == hints_mod.MAX_HINTS and body["told_done"]["fact"]["used"] == 7
    assert told.use_by_kind(project)["fact"]["used"] == hints_mod.MAX_HINTS + 7


def test_a_note_in_the_handoff_is_not_repeated_as_a_team_note(project):
    app, http, ids = started(project, ("a", "c"))
    http.post("/board/write", json={"session_id": "a", "kind": "FACT", "files": ["shop/cart.py"],
                                    "text": "cart_total takes prices in cents"})
    told_now = touch(http, "c", edited=True)
    assert told_now.count("cart_total takes prices in cents") == 1


def test_a_skill_learned_in_one_team_run_is_not_given_to_another_run_s_agents(project):
    """A benchmark run never starts from another run's answer, skills from notes included."""
    app, http, ids = started(project, ("a",))  # team run r1
    solved(http, "a", ids[0], "round each line to cents before summing")
    http.post("/session/start", json={"session_id": "x", "dev": "mo", "task": "shop", "team_run": "r2"})
    http.post("/session/start", json={"session_id": "y", "dev": "mo", "task": "shop"})
    assert "round each line" not in touch(http, "x")
    assert "round each line" in touch(http, "y")  # outside the runs the company's skills are given
    prompt = http.post("/prompt", json={"session_id": "x", "prompt": "fix rounding in cart_total in cart.py"}).get_json()
    assert not any(i.startswith("skill:") for i in prompt["items"])
