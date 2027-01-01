import json

from zenos.recommend.scope import (
    _has_real_reason, _too_common, applies_to, build_scope, embed_model_ready, exact_locations,
    rank_documents, rank_where_to_work, find_test_files, find_tested_paths, warm_embed_model,
)
from zenos.recommend.search import build_index
from zenos.store.schema import Store, now


def _node(id_, title, body, kind="CodeEntity", part="private"):
    return {"id": id_, "part": part, "type": kind, "title": title,
            "body": json.dumps(body), "created_at": now(), "visibility": "normal"}


def _build_store(path):
    with Store.open(path, scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/billing.py", "pkg/billing.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/billing.py",
                   "doc": "handles invoice totals and currency rounding"}),
            _node("acme:pkg/unrelated.py", "pkg/unrelated.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/unrelated.py", "doc": "network sockets"}),
            _node("acme:pkg/billing.py::compute_total", "compute_total",
                  {"kind": "function", "repo": "acme", "file": "pkg/billing.py",
                   "signature": "def compute_total(items)", "doc": "sums invoice line items"}),
            _node("acme:tests/test_billing.py", "tests/test_billing.py",
                  {"kind": "module", "repo": "acme", "file": "tests/test_billing.py", "doc": "billing tests"}),
        ])
        store.insert_edges([
            {"src": "acme:pkg/billing.py", "dst": "acme:pkg/billing.py::compute_total",
             "type": "contains", "created_at": now()},
        ])
    return path


def test_rank_where_to_work_prefers_overlapping_file(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        results = rank_where_to_work(store, "fix invoice currency rounding bug", top_k=5)
    assert results
    assert results[0][0] == "acme:pkg/billing.py"


def test_rank_where_to_work_respects_repo_filter(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([_node("other:pkg/billing.py", "pkg/billing.py",
                                   {"kind": "module", "repo": "other", "file": "pkg/billing.py",
                                    "doc": "invoice currency rounding"})])
        results = rank_where_to_work(store, "invoice currency rounding", repo="acme")
    assert all(r[0].startswith("acme:") for r in results)


def test_exact_locations_lists_functions_in_file(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        locs = exact_locations(store, "acme:pkg/billing.py")
    assert ("acme:pkg/billing.py::compute_total", "compute_total", "function") in locs


def test_test_files_for_finds_by_naming_convention(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        tests = find_test_files(store, "acme:pkg/billing.py")
    assert "acme:tests/test_billing.py" in tests


def test_test_files_for_finds_a_ts_sibling_by_naming_convention(tmp_path):
    """Mo, 2026-12-09: find_test_files' own candidates were test_<name>.py/tests/-shaped only -
    a TS file's real sibling test (foo.test.ts) was never looked for at all."""
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/widget.ts", "widget.ts",
                 {"kind": "module", "repo": "acme", "file": "pkg/widget.ts"}),
            _node("acme:pkg/widget.test.ts", "widget.test.ts",
                 {"kind": "module", "repo": "acme", "file": "pkg/widget.test.ts"}),
        ])
        tests = find_test_files(store, "acme:pkg/widget.ts")
    assert "acme:pkg/widget.test.ts" in tests


def test_tested_paths_for_only_resolved(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([
            _node("pub:resolved_path", "p1", {"resolved": True}, kind="Path", part="public"),
            _node("pub:unresolved_path", "p2", {"resolved": False}, kind="Path", part="public"),
            _node("pub:task1", "task1", {"repo": "x"}, kind="Task", part="public"),
        ])
        store.insert_edges([
            {"src": "acme:pkg/billing.py", "dst": "pub:task1", "type": "imported_from", "created_at": now()},
            {"src": "pub:task1", "dst": "pub:resolved_path", "type": "imported_from", "created_at": now()},
            {"src": "pub:task1", "dst": "pub:unresolved_path", "type": "imported_from", "created_at": now()},
        ])
        paths = find_tested_paths(store, "acme:pkg/billing.py")
    assert paths == ["pub:resolved_path"]


def test_applies_to_finds_skills_kpis_rules(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([_node("acme:kpi1", "sales kpi", {"text": "..."}, kind="KPI")])
        store.insert_edges([
            {"src": "acme:kpi1", "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()},
        ])
        found = applies_to(store, ["acme:pkg/billing.py"])
    assert found == ["acme:kpi1"]


# ---------------------------------------------------------------- the reach rule (Mo, 2026-12-01)
def test_applies_to_reaches_a_kpi_attached_to_an_ancestor(tmp_path):
    """A KPI attached to the whole file reaches a function inside it, by walking up the
    contains-ancestor chain - "nodes added later inherit automatically" needs exactly this: a
    brand new function added to an already-attached file is covered with no new edge."""
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([_node("acme:kpi1", "storage kpi", {"text": "..."}, kind="KPI")])
        store.insert_edges([
            {"src": "acme:kpi1", "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()},
        ])
        found = applies_to(store, ["acme:pkg/billing.py::compute_total"])
    assert found == ["acme:kpi1"]


def test_applies_to_an_objective_brings_its_own_parent_kpi(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([
            _node("acme:kpi1", "storage kpi", {"text": "..."}, kind="KPI"),
            _node("acme:objective1", "faster checkout", {"text": "..."}, kind="Objective"),
        ])
        store.insert_edges([
            {"src": "acme:objective1", "dst": "acme:kpi1", "type": "parent", "created_at": now()},
            {"src": "acme:objective1", "dst": "acme:pkg/billing.py::compute_total", "type": "applies_to",
             "created_at": now()},
        ])
        found = applies_to(store, ["acme:pkg/billing.py::compute_total"])
    assert set(found) == {"acme:kpi1", "acme:objective1"}


def test_applies_to_does_not_cross_into_an_unrelated_sibling_file(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([_node("acme:kpi1", "storage kpi", {"text": "..."}, kind="KPI")])
        store.insert_edges([
            {"src": "acme:kpi1", "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()},
        ])
        found = applies_to(store, ["acme:pkg/unrelated.py"])
    assert found == []


def test_embed_model_ready_is_true_only_after_warming():
    warm_embed_model()
    assert embed_model_ready() is True  # a prior test in this process may have already warmed it


# ---------------------------------------------------------------- noise found in the real item-4 run
def test_has_real_reason_rejects_the_bare_main_module_baseline():
    assert _has_real_reason("main module of acme") is False


def test_has_real_reason_rejects_pure_embedding_similarity():
    assert _has_real_reason("card/embedding similarity") is False


def test_has_real_reason_accepts_the_baseline_plus_a_real_shared_term():
    assert _has_real_reason("main module of acme; shared terms: billing") is True


def test_has_real_reason_accepts_a_named_mention():
    assert _has_real_reason("named in the request") is True


def test_too_common_flags_a_term_in_most_of_a_large_corpus(tmp_path):
    """The same guard _term_scores already uses to zero out a too-common term's contribution to
    the real score - _why()'s "shared terms" list must apply it too, or a word present in most
    of the company's own nodes (not a dictionary stopword, just structurally common, like "acme"
    across a acme-* company's 5 repos) gets reported as if it meant something (Mo, 2026-12-02)."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        nodes = [_node(f"acme:common{i}.py", f"common{i}", {"kind": "module", "repo": "acme",
                        "doc": "acme widget"}) for i in range(600)]
        nodes.append(_node("acme:rare.py", "rare", {"kind": "module", "repo": "acme", "doc": "zorblefax"}))
        store.insert_nodes(nodes)
        index = build_index(store)
    assert _too_common(index, "acme") is True
    assert _too_common(index, "zorblefax") is False


def test_why_excludes_an_overly_common_shared_term_from_rank_where_to_work(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        nodes = [_node(f"acme:common{i}.py", f"common{i}", {"kind": "module", "repo": "acme",
                        "doc": "acme widget"}) for i in range(600)]
        nodes.append(_node("acme:billing.py", "billing", {"kind": "module", "repo": "acme",
                            "doc": "acme handles invoice rounding"}))
        store.insert_nodes(nodes)
        results = rank_where_to_work(store, "acme invoice rounding", top_k=3)
    billing = next(r for r in results if r[0] == "acme:billing.py")
    assert "acme" not in billing[2]
    assert "rounding" in billing[2] or "invoice" in billing[2]


def test_build_scope_reaches_a_kpi_on_the_11th_function_past_the_location_display_cap(tmp_path):
    """exact_locations()[:10] bounds how many "[location]" lines get printed (a display/budget
    concern) - it must not also bound which functions get checked for a KPI/Skill/Rule, or a
    file with more than 10 members silently loses reach to whichever ones a DB query without an
    ORDER BY happens to put past the cut (Mo, 2026-12-02, found via the real item-4 KPI run's
    free replay: utils.py has 15 functions, and the two the KPI was attached to - delete_attachment
    and save_file - sat at index 12 and 13)."""
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        extra = [_node(f"acme:pkg/billing.py::fn{i}", f"fn{i}",
                       {"kind": "function", "repo": "acme", "file": "pkg/billing.py"}) for i in range(12)]
        store.insert_nodes(extra)
        store.insert_edges([{"src": "acme:pkg/billing.py", "dst": f"acme:pkg/billing.py::fn{i}",
                             "type": "contains", "created_at": now()} for i in range(12)])
        store.insert_nodes([_node("acme:kpi1", "storage kpi", {"text": "..."}, kind="KPI")])
        store.insert_edges([
            {"src": "acme:kpi1", "dst": "acme:pkg/billing.py::fn11", "type": "applies_to", "created_at": now()},
        ])
        result = build_scope(store, "fix invoice currency rounding bug")
    assert "acme:kpi1" in result["items"]
    assert sum(1 for i in result["items"] if i.startswith("acme:pkg/billing.py::fn")) <= 10


def test_build_scope_item_info_carries_why_and_score_for_a_matched_file(tmp_path):
    """The dashboard's own "recommended context" panel (Mo, 2026-12-03) needs a reason and score
    per recommended item, not just the bare id list - item_info is additive, so it must never
    change what "items" itself contains."""
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        result = build_scope(store, "fix invoice currency rounding bug")
    assert result["items"]
    for item_id in result["items"]:
        assert item_id in result["item_info"]
        info = result["item_info"][item_id]
        assert info["why"]
    matched_file = next(i for i in result["items"] if i == "acme:pkg/billing.py")
    assert result["item_info"][matched_file]["score"] is not None


def test_build_scope_finds_a_kpi_attached_to_a_function_inside_the_matched_file(tmp_path):
    """zenos.manage.attach's own coverage often collapses to an individual function, not the
    whole file, when most-but-not-all of a file's descendants are targets - build_scope used to
    call applies_to() on the matched file_id alone, which only walks UP the contains chain, so an
    edge sitting on a function BELOW the matched file was invisible (Mo, 2026-12-01, found via
    the real item-4 KPI run: 15 of 17 attached edges sat on individual functions/methods)."""
    path = _build_store(tmp_path / "s.duckdb")
    with Store.open(path, scope="private") as store:
        store.insert_nodes([_node("acme:kpi1", "storage kpi", {"text": "..."}, kind="KPI")])
        store.insert_edges([
            {"src": "acme:kpi1", "dst": "acme:pkg/billing.py::compute_total", "type": "applies_to",
             "created_at": now()},
        ])
        result = build_scope(store, "fix invoice currency rounding bug")
    assert "acme:kpi1" in result["items"]


def test_build_scope_only_sends_new_items_across_calls(tmp_path):
    path = _build_store(tmp_path / "s.duckdb")
    session_state = {}
    with Store.open(path, scope="private") as store:
        first = build_scope(store, "fix invoice currency rounding", session_state=session_state)
        second = build_scope(store, "fix invoice currency rounding", session_state=session_state)
    assert first["items"]
    assert second["items"] == []  # same prompt, same scope - nothing new to send


def test_build_scope_truncates_to_budget(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        rows = []
        for i in range(500):
            rows.append(_node(f"acme:pkg/file{i}.py", f"pkg/file{i}.py",
                               {"kind": "module", "repo": "acme", "file": f"pkg/file{i}.py",
                                "doc": "billing invoice currency rounding feature " * 20}))
        store.insert_nodes(rows)
        result = build_scope(store, "billing invoice currency rounding", budget_chars=50)
    assert len(result["text"]) <= 50
    assert result["truncated"] is True


def test_strict_scope_budget_keeps_whole_items_and_prioritizes_objective_text(tmp_path):
    path = _build_store(tmp_path / "strict.duckdb")
    with Store.open(path, scope="private") as store:
        kpi_id = "kpi:billing"
        objective_id = "objective:retry-safety"
        store.insert_nodes([
            _node(kpi_id, "Billing reliability", {"text": "Keep retries below two per request."}, kind="KPI"),
            _node(objective_id, "Retry safety", {"text": "Preserve availability during retry handling."},
                  kind="Objective"),
        ])
        store.insert_edges([
            {"src": kpi_id, "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()},
            {"src": objective_id, "dst": "acme:pkg/billing.py", "type": "applies_to", "created_at": now()},
            {"src": objective_id, "dst": kpi_id, "type": "parent", "created_at": now()},
        ])
        session_state = {}
        result = build_scope(store, "fix invoice currency rounding bug", session_state=session_state,
                             budget_chars=320, max_files=5, strict_budget=True)

    assert len(result["text"]) <= 320
    assert result["truncated"] is True
    assert kpi_id in result["items"] and objective_id in result["items"]
    assert "Keep retries below two per request." in result["text"]
    assert "Preserve availability during retry handling." in result["text"]
    assert kpi_id in result["text"] and objective_id in result["text"]
    assert session_state["sent"] == set(result["items"])
    assert not result["text"].endswith("...")


# ---------------------------------------------------------------- symbol-to-file roll-up
def test_rank_where_to_work_credits_file_via_a_class_match_not_just_the_modules_own_text(tmp_path):
    """collections.py's own module docstring never says "collection" - only its Collection class
    does. The file must still be ranked top, the same way orggraph credits a file for any kind of
    match inside it, not just its module-level text."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/collections.py", "pkg/collections.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/collections.py", "doc": "a views module"}),
            _node("acme:pkg/collections.py::Collection", "Collection",
                  {"kind": "class", "repo": "acme", "file": "pkg/collections.py",
                   "signature": "class Collection(Resource)", "doc": ""}),
            _node("acme:pkg/other.py", "pkg/other.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/other.py", "doc": "handles something else"}),
        ])
        results = rank_where_to_work(store, "fix the collection endpoint", top_k=5)
    assert results
    assert results[0][0] == "acme:pkg/collections.py"


# ---------------------------------------------------------------- candidate pool width
def test_build_scope_surfaces_matches_beyond_rank_where_to_works_own_default_top5(tmp_path):
    """A file matching the query only via its body text (weight 1.0), ranked below 6 other files
    that match via their own filename (weight 3.0, so exactly 3x the score - still a third of the
    top score, clearing build_scope's RELEVANCE_RATIO=0.3 floor), must still reach build_scope's
    output - rank_where_to_work's own top_k=5 default (meant for a quick human-readable ranking)
    would have dropped it on count alone. 10 unrelated filler files establish a non-trivial idf
    for the shared terms (otherwise, with only these 7 nodes, "widgetize" would be in every doc
    and score zero - the file list here needs the filler to make the match itself meaningful,
    not a cliff-edge zero/non-zero artifact)."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        rows = []
        for i in range(10):
            rows.append(_node(f"acme:pkg/filler{i}.py", f"pkg/filler{i}.py",
                               {"kind": "module", "repo": "acme", "file": f"pkg/filler{i}.py",
                                "doc": "completely unrelated database migration logic for payments"}))
        for i in range(6):
            fname = f"widgetize_secondterm_decoy{i}.py"
            rows.append(_node(f"acme:pkg/{fname}", f"pkg/{fname}",
                               {"kind": "module", "repo": "acme", "file": f"pkg/{fname}", "doc": "generic helper module"}))
        rows.append(_node("acme:pkg/target.py", "pkg/target.py",
                           {"kind": "module", "repo": "acme", "file": "pkg/target.py", "doc": "widgetize secondterm"}))
        store.insert_nodes(rows)
        narrow = rank_where_to_work(store, "widgetize secondterm", top_k=5)
        result = build_scope(store, "widgetize secondterm")
    assert "acme:pkg/target.py" not in [r[0] for r in narrow]  # confirms it really is below top-5
    assert "acme:pkg/target.py" in result["items"]


# ---------------------------------------------------------------- document hits
def test_rank_documents_finds_matching_section(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("acme:docs/guide.rst#0", "Billing Guide",
                                   {"repo": "acme", "file": "docs/guide.rst", "section": 0,
                                    "text": "billing invoice currency rounding details"},
                                   kind="Document")])
        results = rank_documents(store, "billing invoice currency rounding")
    assert results and results[0][0] == "acme:docs/guide.rst#0"


def test_build_scope_includes_matching_document_sections(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("acme:docs/guide.rst#0", "Billing Guide",
                                   {"repo": "acme", "file": "docs/guide.rst", "section": 0,
                                    "text": "billing invoice currency rounding details"},
                                   kind="Document")])
        result = build_scope(store, "billing invoice currency rounding")
    assert "acme:docs/guide.rst#0" in result["items"]


# ---------------------------------------------------------------- card/embedding similarity blend
class _FixedVectorModel:
    """Always "looks like" pkg/unrelated.py's embedding, regardless of the prompt - a
    deterministic stand-in for SentenceTransformer so these tests don't load the real model."""

    def encode(self, texts, normalize_embeddings=True):
        import numpy as np

        return np.array([[1.0, 0.0]])


def test_embedding_only_candidate_never_outranks_a_genuine_rare_word_match(tmp_path, monkeypatch):
    monkeypatch.setattr("zenos.recommend.scope._embed_model", lambda: _FixedVectorModel())
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/real.py", "pkg/real.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/real.py", "doc": "invoice currency rounding"}),
            _node("acme:pkg/unrelated.py", "pkg/unrelated.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/unrelated.py", "doc": "network sockets"}),
        ])
        store.update_embeddings([("acme:pkg/real.py", [0.0, 1.0]), ("acme:pkg/unrelated.py", [1.0, 0.0])])
        results = rank_where_to_work(store, "fix invoice currency rounding")
    by_id = {r[0]: r[1] for r in results}
    assert results[0][0] == "acme:pkg/real.py"
    assert by_id["acme:pkg/real.py"] > by_id.get("acme:pkg/unrelated.py", 0)


def test_embedding_only_candidate_surfaces_when_no_rare_word_hits_at_all(tmp_path, monkeypatch):
    monkeypatch.setattr("zenos.recommend.scope._embed_model", lambda: _FixedVectorModel())
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([_node("acme:pkg/real.py", "pkg/real.py",
                                   {"kind": "module", "repo": "acme", "file": "pkg/real.py",
                                    "doc": "something totally unrelated to the prompt"})])
        store.update_embeddings([("acme:pkg/real.py", [1.0, 0.0])])
        results = rank_where_to_work(store, "zzyzx qqplm wvutsr")  # no term overlap at all
    assert results and results[0][0] == "acme:pkg/real.py"
