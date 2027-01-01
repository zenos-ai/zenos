import json

from zenos.manage.kpi import add_kpi, add_objective, add_rule, add_skill, find_conflicts, link_applies_to
from zenos.store.schema import Store, now


def _code_entity(id_, areas=None, node_type="CodeEntity"):
    card = {"areas": areas} if areas else None
    return {"id": id_, "part": "private", "type": node_type, "title": id_,
            "body": json.dumps({"kind": "module"}), "card": json.dumps(card) if card else None,
            "created_at": now(), "visibility": "normal"}


def test_add_kpi_creates_a_kpi_node(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        node_id = add_kpi(store, "sales", "increase sales")
        node = store.get_node(node_id)
    assert node["type"] == "KPI"
    assert json.loads(node["body"])["text"] == "increase sales"


def test_add_objective_creates_an_objective_with_a_parent_edge(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "sales", "increase sales")
        objective_id = add_objective(store, "faster-checkout", kpi_id, "make checkout faster", author="dev1")
        node = store.get_node(objective_id)
        edges = store.con.execute("SELECT src, dst, type FROM edges WHERE type='parent'").fetchall()
    assert node["type"] == "Objective"
    assert json.loads(node["body"])["text"] == "make checkout faster"
    assert json.loads(node["body"])["author"] == "dev1"
    assert edges == [(objective_id, kpi_id, "parent")]


def test_add_skill_and_add_rule_create_their_own_types(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        skill_id = add_skill(store, "s1", "run tests before submitting")
        rule_id = add_rule(store, "r1", "never delete existing tests")
    assert skill_id.startswith("skill:")
    assert rule_id.startswith("rule:")


def test_link_applies_to_matches_by_area(tmp_path):
    """Skill/Rule only - KPI moved to zenos.manage.attach's own propose/confirm flow and no
    longer participates in area/node_type matching at all."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_rule(store, "billing-rule", "never round down billing totals", areas=["billing"])
        store.insert_nodes([
            _code_entity("acme:billing.py", areas=["billing"]),
            _code_entity("acme:unrelated.py", areas=["networking"]),
        ])
        n = link_applies_to(store)
        edges = store.con.execute("SELECT dst FROM edges WHERE type='applies_to'").fetchall()
    assert n == 1
    assert edges == [("acme:billing.py",)]


def test_link_applies_to_never_matches_a_kpi_by_area(tmp_path):
    """The actual regression this redesign is about: a KPI's own areas (if somehow present) must
    never drive applies_to matching the way a Rule's/Skill's still does."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_kpi(store, "sales", "increase sales")
        store.insert_nodes([_code_entity("acme:billing.py", areas=["billing"])])
        n = link_applies_to(store)
    assert n == 0


def test_link_applies_to_matches_by_node_type(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_rule(store, "r1", "never delete existing tests", node_types=["Task"])
        store.insert_nodes([
            _code_entity("acme:task1", node_type="Task"),
            _code_entity("acme:file.py", node_type="CodeEntity"),
        ])
        link_applies_to(store)
        edges = store.con.execute("SELECT dst FROM edges WHERE type='applies_to'").fetchall()
    assert edges == [("acme:task1",)]


def test_link_applies_to_is_idempotent(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_rule(store, "billing-rule", "never round down billing totals", areas=["billing"])
        store.insert_nodes([_code_entity("acme:billing.py", areas=["billing"])])
        first = link_applies_to(store)
        second = link_applies_to(store)
    assert first == 1
    assert second == 0


def test_link_applies_to_reaches_nodes_added_later(tmp_path):
    """"add a rule once -> delivered in every later scope" - a node that did not exist yet when
    the rule was added must still get linked once link_applies_to runs again."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_rule(store, "billing-rule", "never round down billing totals", areas=["billing"])
        link_applies_to(store)
        store.insert_nodes([_code_entity("acme:new_billing.py", areas=["billing"])])
        n = link_applies_to(store)
        edges = store.con.execute("SELECT dst FROM edges WHERE type='applies_to'").fetchall()
    assert n == 1
    assert edges == [("acme:new_billing.py",)]


def test_find_conflicts_flags_a_negated_proposal_against_a_kpi(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_kpi(store, "sales", "increase sales conversion")
        found = find_conflicts(store, "let's reduce the sales conversion funnel steps")
    assert found
    assert found[0][0] == "kpi:sales"
    assert "sales" in found[0][2]


def test_find_conflicts_returns_nothing_without_a_negation_word(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_kpi(store, "sales", "increase sales conversion")
        found = find_conflicts(store, "let's improve the sales conversion funnel")
    assert found == []


def test_find_conflicts_ignores_unrelated_kpis(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        add_kpi(store, "sales", "increase sales conversion")
        found = find_conflicts(store, "let's remove the logging verbosity")
    assert found == []
