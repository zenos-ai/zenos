"""Verification-aware adoption (sketchpad step 5, Mo, 2027-01-01): each R&D match says how well it is
verified, its limits, whether it fits the company's own code, and recommends accept, experiment or
reject."""
import json

import pytest

from zenos.manage import rd_adoption
from zenos.store.schema import Store, now

VERIFIED = dict(verification="catalog_verified", outcome="resolved", evidence=dict(measured=True, seen="2-5"),
                problem_kind="Repeated database reads while loading related records",
                mechanism="Group SQLite lookups into bounded batches", principle="Fewer round trips, same order",
                when_not="Recheck consistency when concurrent writes can change the result")


@pytest.fixture
def company(tmp_path):
    """A Python company whose code imports sqlite3, pytest and its own module."""
    store = Store.open(tmp_path / "private.duckdb", scope="private")
    for path in ("app/db.py", "app/views.py"):
        store.con.execute("INSERT INTO nodes (id, part, type, title, body, created_at, visibility) "
                          "VALUES (?,?,?,?,?,?,?)", [f"shop:{path}", "private", "CodeEntity", path,
                          json.dumps({"kind": "module", "repo": "shop", "file": path}), now(), "normal"])
    for dst in ("sqlite3", "pytest", "shop:app/db.py", "collections.abc"):
        store.con.execute("INSERT INTO edges (src, dst, type, created_at) VALUES (?,?,?,?)",
                          ["shop:app/views.py", dst, "imports", now()])
    yield store
    store.close()


def test_the_environment_is_read_from_the_company_code(company):
    env = rd_adoption.environment(company)
    assert env == {"languages": ["Python"], "technologies": ["pytest", "SQLite"]}


def test_an_independently_verified_lesson_that_fits_is_accepted_directly(company):
    card = rd_adoption.recommend({"weak": False}, VERIFIED, rd_adoption.environment(company))
    assert card["recommendation"]["decision"] == "accept"
    assert "no need to repeat the experiment" in card["recommendation"]["why"]
    assert card["verification"]["level"] == "independent" and "2-5 observations" in card["verification"]["text"]
    assert card["compatibility"]["status"] == "matches" and card["compatibility"]["found"] == ["SQLite"]
    assert card["limitations"] == VERIFIED["when_not"]


def test_a_lesson_nobody_repeated_or_for_another_stack_is_tried_first(company):
    env = rd_adoption.environment(company)
    reported = dict(VERIFIED, verification="company_reported")
    card = rd_adoption.recommend({"weak": False}, reported, env)
    assert card["recommendation"]["decision"] == "experiment"
    assert "nobody has repeated the result independently" in card["recommendation"]["why"]
    other_db = dict(VERIFIED, mechanism="Group PostgreSQL lookups into bounded batches")
    card = rd_adoption.recommend({"weak": False}, other_db, env)
    assert card["recommendation"]["decision"] == "experiment" and card["compatibility"]["missing"] == ["PostgreSQL"]
    assert "your environment may differ" in card["recommendation"]["why"]
    assert rd_adoption.recommend({"weak": True}, VERIFIED, env)["recommendation"]["decision"] == "experiment"


def test_an_ordinary_public_pattern_is_never_accepted_directly(company):
    tested = {k: v for k, v in VERIFIED.items() if k not in ("verification", "evidence")}
    card = rd_adoption.recommend({"weak": False}, tested, rd_adoption.environment(company))
    assert card["verification"]["level"] == "tested" and card["recommendation"]["decision"] == "experiment"


def test_irrelevant_or_other_language_lessons_are_rejected(company):
    env = rd_adoption.environment(company)
    assert rd_adoption.recommend({"hidden": True}, VERIFIED, env)["recommendation"]["decision"] == "reject"
    java = dict(VERIFIED, problem_kind="Java streams left open", mechanism="Close Java streams in finally")
    card = rd_adoption.recommend({"weak": False}, java, env)
    assert card["recommendation"]["decision"] == "reject"
    assert card["compatibility"]["text"] == "It is about Java code; yours is Python."


def test_without_read_code_zenos_says_it_cannot_tell(tmp_path):
    store = Store.open(tmp_path / "empty.duckdb", scope="private")
    card = rd_adoption.recommend({"weak": False}, VERIFIED, rd_adoption.environment(store))
    store.close()
    assert card["compatibility"]["status"] == "unknown" and card["recommendation"]["decision"] == "experiment"


def test_a_broken_technology_file_means_cannot_tell_not_a_crash(company, tmp_path, monkeypatch):
    bad = tmp_path / "tech.json"
    bad.write_text("[not a mapping]")
    monkeypatch.setenv("ZENOS_RESEARCH_TECHNOLOGIES", str(bad))
    card = rd_adoption.recommend({"weak": False}, VERIFIED, rd_adoption.environment(company))
    assert card["compatibility"]["status"] == "unknown" and card["recommendation"]["decision"] == "experiment"
    assert "ZENOS_RESEARCH_TECHNOLOGIES" in card["compatibility"]["text"]
