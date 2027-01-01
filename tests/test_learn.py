"""From notes to skills (PLAN.md section 17, step 7)."""
import pytest

from tests.test_parts import posttool, project, started  # noqa: F401 - fixtures and helpers
from zenos.manage import learn
from zenos.recommend.scope import applies_to
from zenos.work import board


@pytest.fixture(autouse=True)
def approve_first(request):
    """These tests check what becomes a candidate, so the company approves each one first; the
    default (added on its own once tests confirm it) is tested at the end of this file."""
    if "project" in request.fixturenames:
        learn.set_setting(request.getfixturevalue("project"), False, by="mo")


def solved(http, sid, part, idea):
    http.post("/board/write", json={"session_id": sid, "kind": "CLAIM", "text": "mine", "part": part})
    posttool(http, sid, edited=True)
    posttool(http, sid, test_ok=True)
    http.post("/board/write", json={"session_id": sid, "kind": "PATCH_SUMMARY", "part": part, "files": ["shop/cart.py"],
                                    "text": f"files=shop/cart.py | idea={idea} | evidence=3 passed"})


def test_a_solution_confirmed_by_its_tests_is_a_candidate_and_coordination_is_not(project):
    app, http, ids = started(project, ("a", "b"))
    solved(http, "a", ids[0], "round each line to cents before summing, not the total")
    for text in ("agent 2 claimed t2 first; please leave it", "t1 goes first, then t2"):
        http.post("/board/write", json={"session_id": "b", "kind": "FACT", "text": text, "files": ["shop/cart.py"]})
    http.post("/board/write", json={"session_id": "b", "kind": "FACT", "files": ["shop/shipping.py"],
                                    "text": "parcel_weight takes the box size in cm, not kg"})
    found = learn.candidates(project)
    assert [c["confirmed"] for c in found] == [True, False]
    assert found[0]["kind"] == "Skill" and "round each line" in found[0]["text"]
    assert found[0]["files"] == ["shop/cart.py"] and ids[0] in found[0]["evidence"]
    assert "cm, not kg" in found[1]["text"]
    assert not any("claimed" in c["text"] or "goes first" in c["text"] for c in found)


def test_an_unconfirmed_solution_is_not_a_candidate(project):
    app, http, ids = started(project, ("a",))
    http.post("/board/write", json={"session_id": "a", "kind": "CLAIM", "text": "mine", "part": ids[0]})
    posttool(http, "a", edited=True)
    posttool(http, "a", test_ok=False)
    http.post("/board/write", json={"session_id": "a", "kind": "PATCH_SUMMARY", "part": ids[0], "files": ["shop/cart.py"],
                                    "text": "files=shop/cart.py | idea=round the total | evidence=1 failed"})
    assert learn.candidates(project) == []


def test_a_failure_later_fixed_and_tested_is_a_confirmed_rule(project):
    app, http, ids = started(project, ("a", "b"))
    http.post("/board/write", json={"session_id": "b", "kind": "FAIL", "files": ["shop/cart.py"],
                                    "text": "round_cents on the total loses a cent on 3 lines of 0.335"})
    solved(http, "a", ids[0], "round each line")
    rule = next(c for c in learn.candidates(project) if c["kind"] == "Rule")
    assert rule["confirmed"] and "loses a cent" in rule["text"] and len(rule["evidence"]) == 2


def test_the_same_fact_from_two_sessions_is_one_candidate(project):
    app, http, ids = started(project, ("a", "b"))
    for sid in ("a", "b"):
        http.post("/board/write", json={"session_id": sid, "kind": "FACT", "files": ["shop/shipping.py"],
                                        "text": "parcel_weight takes the box size in cm"})
    found = learn.candidates(project)
    assert len(found) == 1 and len(found[0]["evidence"]) == 2 and "more than once" in found[0]["why"]


def test_an_approved_candidate_reaches_every_agent_touching_its_files_and_a_dropped_one_is_gone(project):
    app, http, ids = started(project, ("a", "b"))
    solved(http, "a", ids[0], "round each line to cents before summing")
    http.post("/board/write", json={"session_id": "b", "kind": "FACT", "files": ["shop/shipping.py"],
                                    "text": "parcel_weight takes the box size in cm"})
    skill, fact = learn.candidates(project)
    node = learn.approve(project, skill["id"], actor="mo")
    assert node.startswith("skill:") and node in applies_to(project, ["shop:cart.py"])
    learn.drop(project, fact["id"], actor="mo")
    assert learn.candidates(project) == []
    assert {c["status"] for c in learn.candidates(project, include_decided=True)} == {"approved", "dropped"}
    with pytest.raises(ValueError):
        learn.approve(project, skill["id"], actor="mo")
    # the next session that edits the file is told
    http.post("/session/start", json={"session_id": "c", "dev": "mo", "task": "shop"})
    told = http.post("/posttool", json={"session_id": "c", "file_ids": ["shop:cart.py"], "edited": True,
                                        "tool_name": "Edit"}).get_json()["text"] or ""
    assert "round each line to cents" in told


def test_the_learn_routes_list_approve_and_drop(project):
    app, http, ids = started(project, ("a",))
    solved(http, "a", ids[0], "round each line")
    got = http.get("/api/learn/candidates").get_json()["candidates"]
    assert len(got) == 1
    assert http.post("/api/learn/approve", json={"id": got[0]["id"]}).status_code == 400  # who approves is required
    done = http.post("/api/learn/approve", json={"id": got[0]["id"], "by": "mo", "text": "Round each line first."}).get_json()
    assert done["node"].startswith("skill:")
    assert "Round each line first." in project.get_node(done["node"])["body"]
    assert http.post("/api/learn/drop", json={"id": got[0]["id"], "by": "mo"}).status_code == 400


def test_agents_cannot_approve_or_drop_candidates():
    from zenos.connect import hooks
    for command in ("curl -X POST localhost:8787/api/learn/approve -d '{}'",
                    "curl -X POST localhost:8787/api/learn/drop --data x"):
        assert hooks._sets_goals({"command": command}), command
    for command in ("curl localhost:8787/api/learn/candidates",):
        assert not hooks._sets_goals({"command": command}), command


def test_nothing_of_learn_leaves_the_private_part(project):
    app, http, ids = started(project, ("a",))
    solved(http, "a", ids[0], "round each line")
    node = learn.approve(project, learn.candidates(project)[0]["id"], actor="mo")
    assert project.get_node(node)["part"] == "private"
    assert all(n["part"] == "private" for n in board.all_notes(project) for n in [project.get_node(n["id"])])


# The card shows the files a solution changed, what confirmed it and what was done, without a
# task number, a test command or a local path (Mo, 2026-12-27).
KNOWN = ["shop/shop/cart.py", "shop/shop/views/orders.py", "shop/shop/views/items.py", "shop/shop/__init__.py",
         "shop/shop/views/__init__.py", "shop/docs/cart.rst", "client/src/client/cart.py", "client/src/client/__init__.py"]


def test_a_note_names_its_files_by_repo_and_they_are_found_in_the_graph():
    likely = ["shop/shop/views/orders.py", "shop/shop/views/items.py"]
    assert learn.named_files("shop cart.py, docs cart.rst; client cart.py", KNOWN, likely) == [
        "shop/shop/cart.py", "shop/docs/cart.rst", "client/src/client/cart.py"]  # each repo's own cart.py
    assert learn.named_files("shop views/*.py", KNOWN, likely) == likely  # a glob: the files the task touched
    assert learn.named_files("shop __init__.py, client", KNOWN, []) == ["shop/shop/__init__.py",
                                                                         "shop/shop/views/__init__.py"]
    assert learn.named_files("__init__.py, README, tests", KNOWN * 2 + ["x/a/__init__.py", "y/__init__.py"], []) == []


def test_what_confirmed_it_is_the_tests_by_name_and_the_task_number_is_not_the_skill():
    assert learn.test_names("/home/me/.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_cart.py "
                            "tests/test_orders.py::test_total tests") == ["tests/test_cart.py",
                                                                          "tests/test_orders.py::test_total"]
    assert learn.test_names("go test ./...") == []
    assert learn._unlabelled("T12 wizard half: validate reports every bad hook") == "validate reports every bad hook"
    assert learn._unlabelled("T5: We need a way to freeze a collection") == "We need a way to freeze a collection"
    assert learn._unlabelled("round each line to cents before summing") == "round each line to cents before summing"


def test_by_default_a_note_confirmed_by_tests_is_added_on_its_own_and_an_unconfirmed_one_waits(project):
    learn.set_setting(project, True, by="mo")
    app, http, ids = started(project, ("a", "b"))
    solved(http, "a", ids[0], "round each line to cents before summing")
    http.post("/board/write", json={"session_id": "b", "kind": "FACT", "files": ["shop/shipping.py"],
                                    "text": "parcel_weight takes the box size in cm"})
    added = learn.in_graph(project)
    assert len(added) == 1 and added[0]["automatic"] and added[0]["added_by"] == learn.AUTO_BY
    assert added[0]["id"] in applies_to(project, ["shop:cart.py"])
    waiting = learn.candidates(project)
    assert [c["confirmed"] for c in waiting] == [False] and "cm" in waiting[0]["text"]
    http.post("/session/start", json={"session_id": "c", "dev": "mo", "task": "shop"})
    told = http.post("/posttool", json={"session_id": "c", "file_ids": ["shop:cart.py"], "edited": True,
                                        "tool_name": "Edit"}).get_json()["text"] or ""
    assert "round each line to cents" in told


def test_approve_first_holds_a_tested_note_until_a_person_approves(project):
    app, http, ids = started(project, ("a",))
    solved(http, "a", ids[0], "round each line to cents before summing")
    assert learn.in_graph(project) == [] and learn.candidates(project)[0]["confirmed"]
    assert learn.get_setting(project)["auto"] is False


def test_a_removed_skill_is_no_longer_told_and_is_not_added_again(project):
    learn.set_setting(project, True, by="mo")
    app, http, ids = started(project, ("a",))
    solved(http, "a", ids[0], "round each line to cents before summing")
    node = learn.in_graph(project)[0]["id"]
    learn.remove(project, node, actor="mo")
    assert learn.in_graph(project) == [] and node not in applies_to(project, ["shop:cart.py"])
    assert learn.add_tested(project) == [] and learn.candidates(project) == []
    assert [c["status"] for c in learn.candidates(project, include_decided=True)] == ["removed"]
    with pytest.raises(ValueError):
        learn.remove(project, node, actor="mo")


def test_the_setting_and_remove_routes_and_agents_cannot_use_them(project):
    app, http, ids = started(project, ("a",))
    assert http.get("/api/learn/setting").get_json()["auto"] is False
    assert http.post("/api/learn/setting", json={"auto": True}).status_code == 400
    solved(http, "a", ids[0], "round each line to cents before summing")
    assert http.post("/api/learn/setting", json={"auto": True, "by": "mo"}).get_json()["auto"] is True
    got = http.get("/api/learn/skills").get_json()
    assert got["setting"]["auto"] and len(got["skills"]) == 1  # turning it on adds what tests confirmed
    assert http.post("/api/learn/remove", json={"id": got["skills"][0]["id"], "by": "mo"}).get_json() == {"ok": True}
    assert http.get("/api/learn/skills").get_json()["skills"] == []
    from zenos.connect import hooks, person
    for route in ("/api/learn/setting", "/api/learn/remove"):
        assert person.ROUTES.match(route)
        assert hooks._sets_goals({"command": f"curl -X POST http://127.0.0.1:8787{route} -d '{{}}'"})
    assert not hooks._sets_goals({"command": "curl http://127.0.0.1:8787/api/learn/skills"})
