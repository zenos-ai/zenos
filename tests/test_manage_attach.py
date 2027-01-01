import json
from unittest.mock import MagicMock

from zenos.manage.attach import (
    _strip_markdown_fence, check_compliance, confirm_attachment, cover_targets, estimate_compliance_cost,
    estimate_propose_cost, gather_candidates, propose_attachment,
)
from zenos.store.schema import Store, now


def _node(id_, kind="function", title=None):
    return {"id": id_, "part": "private", "type": "CodeEntity", "title": title or id_,
            "body": json.dumps({"kind": kind}), "created_at": now(), "visibility": "normal"}


def _contains(src, dst):
    return {"src": src, "dst": dst, "type": "contains", "created_at": now()}


def test_cover_targets_attaches_to_the_file_when_every_descendant_is_a_target(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("a:f.py", "module"), _node("a:f.py::x"), _node("a:f.py::y")])
        store.insert_edges([_contains("a:f.py", "a:f.py::x"), _contains("a:f.py", "a:f.py::y")])
        result = cover_targets(store, {"a:f.py::x": "facts", "a:f.py::y": "facts"}, threshold=0.8)
    assert result["edges_used"] == 1
    assert result["edges"][0]["node_id"] == "a:f.py"
    # both of the module's own descendants are targets (2/2) - the module node itself is the one
    # non-target node this edge also covers (it was never in the target set to begin with).
    assert result["non_targets_covered"] == 1


def test_cover_targets_falls_back_to_individual_nodes_above_threshold(tmp_path):
    """4 functions, 3 are targets: subtree fraction is 3/5 (module + 4 functions) = 0.6 - below
    0.8, so each target function gets its own edge instead of one edge on the module."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("a:f.py", "module")] + [_node(f"a:f.py::fn{i}") for i in range(4)])
        store.insert_edges([_contains("a:f.py", f"a:f.py::fn{i}") for i in range(4)])
        targets = {f"a:f.py::fn{i}": "facts" for i in range(3)}
        result = cover_targets(store, targets, threshold=0.8)
    assert result["edges_used"] == 3
    assert {e["node_id"] for e in result["edges"]} == set(targets)
    assert result["non_targets_covered"] == 0


def test_cover_targets_collapses_to_the_file_at_a_lower_threshold(tmp_path):
    """The same 3/5 = 0.6 case, but at threshold 0.5 it clears the bar: one edge on the module,
    sweeping in the one non-target function too."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("a:f.py", "module")] + [_node(f"a:f.py::fn{i}") for i in range(4)])
        store.insert_edges([_contains("a:f.py", f"a:f.py::fn{i}") for i in range(4)])
        targets = {f"a:f.py::fn{i}": "facts" for i in range(3)}
        result = cover_targets(store, targets, threshold=0.5)
    assert result["edges_used"] == 1
    assert result["edges"][0]["node_id"] == "a:f.py"
    assert result["non_targets_covered"] == 2  # the module itself + fn3


def test_cover_targets_recurses_through_a_class_to_its_methods(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("a:f.py", "module"), _node("a:f.py::Other", "function"),
            _node("a:f.py::C", "class"), _node("a:f.py::C.m1", "method"),
            _node("a:f.py::C.m2", "method"), _node("a:f.py::C.m3", "method"),
        ])
        store.insert_edges([
            _contains("a:f.py", "a:f.py::Other"), _contains("a:f.py", "a:f.py::C"),
            _contains("a:f.py::C", "a:f.py::C.m1"), _contains("a:f.py::C", "a:f.py::C.m2"),
            _contains("a:f.py::C", "a:f.py::C.m3"),
        ])
        # class C's own descendants are m1, m2, m3 (2 targets of 3 = 0.67, below 0.8) - falls
        # through to the methods themselves, each getting its own edge only if it is a target.
        result = cover_targets(store, {"a:f.py::C.m1": "facts", "a:f.py::C.m2": "facts"}, threshold=0.8)
    assert result["edges_used"] == 2
    assert {e["node_id"] for e in result["edges"]} == {"a:f.py::C.m1", "a:f.py::C.m2"}


def test_cover_targets_collapses_to_the_class_when_all_its_methods_are_targets(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("a:f.py", "module"), _node("a:f.py::Other", "function"),
            _node("a:f.py::C", "class"), _node("a:f.py::C.m1", "method"), _node("a:f.py::C.m2", "method"),
        ])
        store.insert_edges([
            _contains("a:f.py", "a:f.py::Other"), _contains("a:f.py", "a:f.py::C"),
            _contains("a:f.py::C", "a:f.py::C.m1"), _contains("a:f.py::C", "a:f.py::C.m2"),
        ])
        result = cover_targets(store, {"a:f.py::C": "facts", "a:f.py::C.m1": "facts", "a:f.py::C.m2": "facts"},
                               threshold=0.8)
    assert result["edges_used"] == 1
    assert result["edges"][0]["node_id"] == "a:f.py::C"


def test_cover_targets_a_node_with_no_contains_edges_gets_its_own_edge(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("a:doc.rst#0", kind="section", title="doc")])
        result = cover_targets(store, {"a:doc.rst#0": "facts"}, threshold=0.8)
    assert result["edges_used"] == 1
    assert result["edges"][0] == {"node_id": "a:doc.rst#0", "targets_covered": 1, "nodes_covered": 1,
                                  "non_targets_covered": 0}


def test_cover_targets_empty_targets_produces_no_edges(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        result = cover_targets(store, {})
    assert result == {"edges": [], "targets": 0, "edges_used": 0, "non_targets_covered": 0}


def _code_node_with_facts(id_, effects=None, doc=None, file="f.py", kind="function"):
    body = {"kind": kind, "repo": "a", "file": file}
    if doc is not None:
        body["doc"] = doc
    if effects is not None:
        body["facts"] = {"effects": effects}
    return {"id": id_, "part": "private", "type": "CodeEntity", "title": id_,
            "body": json.dumps(body), "created_at": now(), "visibility": "normal"}


def test_gather_candidates_by_facts_finds_effects_sharing_a_word_with_the_goal(tmp_path):
    """The generic structural signal: a goal mentioning "storage" reaches a function whose own
    effect is "storage.create", even though its own doc/signature share no rare words with the
    goal's prose - this is exactly the real gap found on the approved KPI (save_file's own
    effects include "request.registry.storage.create")."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _code_node_with_facts("a:f.py::save_file", effects=["request.registry.storage.create"]),
            _code_node_with_facts("a:f.py::unrelated", effects=["widget.refresh"]),
        ])
        candidates = gather_candidates(store, "Keep storage cost low.")
    assert candidates.get("a:f.py::save_file") in ("facts", "meaning, facts")
    assert "a:f.py::unrelated" not in candidates


def test_gather_candidates_by_facts_ignores_nodes_with_no_facts(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node_with_facts("a:f.py::no_facts", effects=None)])
        candidates = gather_candidates(store, "Keep storage cost low.")
    assert "a:f.py::no_facts" not in candidates


def test_estimate_propose_cost_is_a_tiny_fraction_of_a_cent(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node_with_facts(f"a:f.py::fn{i}", effects=["storage.create"]) for i in range(10)])
        candidates = gather_candidates(store, "Keep storage cost low.")
        estimate = estimate_propose_cost(store, candidates)
    assert estimate["cost_usd"] < 0.01
    assert estimate["input_tokens"] > 0


def test_strip_markdown_fence_removes_a_json_fence():
    fenced = "```json\n[{\"id\": \"a\"}]\n```"
    assert _strip_markdown_fence(fenced) == '[{"id": "a"}]'


def test_strip_markdown_fence_removes_a_plain_fence():
    fenced = "```\n[{\"id\": \"a\"}]\n```"
    assert _strip_markdown_fence(fenced) == '[{"id": "a"}]'


def test_strip_markdown_fence_leaves_unfenced_text_alone():
    assert _strip_markdown_fence('[{"id": "a"}]') == '[{"id": "a"}]'


def test_propose_attachment_handles_a_markdown_fenced_response(tmp_path):
    """A real live call against the real approved KPI came back wrapped in a ```json fence once
    (and plain JSON the next time) - claude-haiku-5-5 does not always honor "only a JSON array"
    literally, so this must not silently become zero picks."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node_with_facts("a:f.py::save_file", effects=["storage.create"])])
        fake_client = MagicMock()
        fake_response = MagicMock()
        fake_response.usage.input_tokens = 500
        fake_response.usage.output_tokens = 20
        fake_response.stop_reason = "end_turn"
        fake_response.content = [MagicMock(type="text", text='```json\n[{"id": "a:f.py::save_file", '
                                                              '"reason": "writes to storage"}]\n```')]
        fake_client.messages.create.return_value = fake_response

        result = propose_attachment(store, "Keep storage cost low.", client=fake_client)
    assert [p["id"] for p in result["picks"]] == ["a:f.py::save_file"]


# ---------------------------------------------------------------- session-end compliance check
def test_estimate_compliance_cost_is_a_tiny_fraction_of_a_cent():
    estimate = estimate_compliance_cost("Keep storage cost low.", "diff --git a/f.py b/f.py\n+pass\n")
    assert estimate["cost_usd"] < 0.01
    assert estimate["input_tokens"] > 0


def test_check_compliance_reports_a_miss(tmp_path):
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 300
    fake_response.usage.output_tokens = 20
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text=json.dumps(
        {"compliant": False, "reason": "delete_attachment is called but no storage_cost log line was added"}))]
    fake_client.messages.create.return_value = fake_response

    result = check_compliance("Keep storage cost low.", "diff that deletes a file", client=fake_client)
    assert result["compliant"] is False
    assert "storage_cost" in result["reason"]


def test_check_compliance_reports_a_pass(tmp_path):
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 300
    fake_response.usage.output_tokens = 20
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text=json.dumps({"compliant": True, "reason": "logs byte count"}))]
    fake_client.messages.create.return_value = fake_response

    result = check_compliance("Keep storage cost low.", "diff that logs storage_cost", client=fake_client)
    assert result["compliant"] is True


def test_check_compliance_defaults_to_compliant_on_a_parse_failure(tmp_path):
    """A Haiku parsing bug must never force-block the agent on its own - default to compliant,
    the same safe-failure direction propose_attachment already uses for invalid picks."""
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 300
    fake_response.usage.output_tokens = 5
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text="not json at all")]
    fake_client.messages.create.return_value = fake_response

    result = check_compliance("Keep storage cost low.", "some diff", client=fake_client)
    assert result["compliant"] is True


def test_check_compliance_logs_before_and_after(tmp_path):
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 300
    fake_response.usage.output_tokens = 20
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text=json.dumps({"compliant": True, "reason": "ok"}))]
    fake_client.messages.create.return_value = fake_response

    log_path = tmp_path / "compliance_calls.jsonl"
    check_compliance("Keep storage cost low.", "some diff", log_path=log_path, client=fake_client)
    lines = [json.loads(l) for l in log_path.read_text().splitlines()]
    assert lines[0]["status"] == "submitting"
    assert lines[1]["result_type"] == "succeeded"
    assert lines[1]["compliant"] is True


def test_check_compliance_handles_a_markdown_fenced_response(tmp_path):
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 300
    fake_response.usage.output_tokens = 20
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text='```json\n{"compliant": false, "reason": "missing log"}\n```')]
    fake_client.messages.create.return_value = fake_response

    result = check_compliance("Keep storage cost low.", "some diff", client=fake_client)
    assert result["compliant"] is False
    assert result["reason"] == "missing log"


def test_propose_attachment_logs_before_and_after_and_filters_invented_ids(tmp_path):
    """The Haiku call itself is mocked (no real API call in a test) - this checks the
    surrounding contract: every call is logged before and after, and a pick naming an id that
    was never a candidate is dropped rather than trusted blindly."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_code_node_with_facts("a:f.py::save_file", effects=["storage.create"])])
        fake_client = MagicMock()
        fake_response = MagicMock()
        fake_response.usage.input_tokens = 500
        fake_response.usage.output_tokens = 20
        thinking_block = MagicMock(type="thinking")
        text_block = MagicMock(type="text", text=json.dumps([
            {"id": "a:f.py::save_file", "reason": "writes to storage"},
            {"id": "a:f.py::made_up", "reason": "not a real candidate"},
        ]))
        fake_response.content = [thinking_block, text_block]  # claude-haiku-5-5 can think first
        fake_client.messages.create.return_value = fake_response

        log_path = tmp_path / "attach_calls.jsonl"
        result = propose_attachment(store, "Keep storage cost low.", log_path=log_path, client=fake_client)

    assert [p["id"] for p in result["picks"]] == ["a:f.py::save_file"]
    assert result["cost_usd"] > 0
    lines = [json.loads(l) for l in log_path.read_text().splitlines()]
    assert lines[0]["status"] == "submitting"
    assert lines[1]["result_type"] == "succeeded"
    assert lines[1]["input_tokens"] == 500


def test_confirm_attachment_writes_edges_and_logs_the_audit_trail(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            {"id": "kpi:storage_cost", "part": "private", "type": "KPI", "title": "storage_cost",
             "body": json.dumps({"text": "Keep storage cost low."}), "created_at": now(), "visibility": "normal"},
            _code_node_with_facts("a:f.py::save_file", effects=["storage.create"]),
        ])
        result = confirm_attachment(store, "kpi:storage_cost",
                                    [{"id": "a:f.py::save_file", "reason": "writes to storage"}])
        edges = store.con.execute("SELECT src, dst, type FROM edges").fetchall()
        audit = store.get_audit_log()
    assert result["edges_used"] == 1
    assert edges == [("kpi:storage_cost", "a:f.py::save_file", "applies_to")]
    assert audit[0]["action"] == "kpi_attached"
    assert audit[0]["target"] == "kpi:storage_cost"
