"""An R&D suggestion's card says which of our work it helps, how well it matches and why, where it
comes from and what Accept adds (Mo, 2026-12-27)."""
from zenos.manage import rd_explain
from zenos.manage.rd_patterns import work_parts

SPRINT = """A 3-day sprint on the shop repos: the tasks below, each with tests.

- T1: Add a stats endpoint that counts the orders of one customer.
  Only staff may call it.
- T2: Percentage discounts lose a cent when the total is rounded on the sum.
- T3: Export the catalogue as CSV with one line per product."""


def test_a_prompt_with_several_tasks_is_matched_task_by_task():
    parts = work_parts(SPRINT)
    assert parts[0].startswith("A 3-day sprint")
    assert parts[1] == "T1: Add a stats endpoint that counts the orders of one customer. Only staff may call it."
    assert [p[:3] for p in parts[2:]] == ["T2:", "T3:"]


def test_numbered_lists_and_paragraphs_are_parts_and_a_single_ask_stays_whole():
    assert work_parts("1. Fix the rounding of discounts on orders\n2) Add a CSV export of the catalogue") == [
        "Fix the rounding of discounts on orders", "Add a CSV export of the catalogue"]
    assert work_parts("Fix the rounding of discounts on orders.\n\nThen add a CSV export of the catalogue.") == [
        "Fix the rounding of discounts on orders.", "Then add a CSV export of the catalogue."]
    assert work_parts("Percentage discounts lose a cent:\nthe total is rounded on the sum") == [
        "Percentage discounts lose a cent: the total is rounded on the sum"]


def test_where_it_comes_from_is_said_in_words():
    lines = rd_explain.source_text({"source_kind": "real_pr", "outcome": "unknown", "contributors": ["open-data"]},
                                   {"areas": ["testing/fixtures", "other"], "goal": "correctness", "evidence_count": 1})
    assert lines == ["a merged change in a public project · about testing/fixtures · goal: correctness",
                     "not yet confirmed by tests · seen once · from open-data"]


def test_a_change_from_a_public_project_names_the_project_and_a_lesson_names_no_one():
    change = rd_explain.source_text({"source_kind": "real_pr", "outcome": "unknown"},
                                    {"source_repo": "someone/http-mocks", "areas": ["testing/fixtures"]})
    assert change[0] == "a merged change in the public project someone/http-mocks · about testing/fixtures"
    lesson = rd_explain.source_text({"source_kind": None, "outcome": "resolved", "contributors": ["rd-team-7"]},
                                    {"kind": "lesson", "areas": ["math/numeric"]})
    assert lesson[0] == "a lesson others wrote and a person agreed · about math/numeric"
    assert lesson[1] == "confirmed by tests · seen once · from rd-team-7"
