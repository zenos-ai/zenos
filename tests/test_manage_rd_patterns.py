import json
from pathlib import Path
from unittest.mock import MagicMock

from zenos.manage import rd_patterns as rd
from zenos.store.schema import Store, now


def _public_pattern(id_, type_, title, repo, card, text_for_embedding):
    from zenos.recommend.scope import _embed_model

    vec = _embed_model().encode([text_for_embedding], normalize_embeddings=True)[0].tolist()
    return {"id": id_, "part": "public", "type": type_, "title": title,
            "body": json.dumps({"repo": repo}), "card": json.dumps(card), "embedding": vec,
            "created_at": now(), "visibility": "normal"}


def _build_public_store(path):
    with Store.open(path, scope="public") as store:
        store.insert_nodes([
            _public_pattern("acme__x.1", "PR", "Fix bucket deletion bug", "other/x",
                            {"intent": "bug", "areas": ["storage"], "concepts": ["bucket deletion"], "symbols": []},
                            "fix invoice currency rounding bug in billing"),
            _public_pattern("other__y.1", "PR", "Unrelated networking change", "other/y",
                            {"intent": "feature", "areas": ["networking"], "concepts": ["sockets"], "symbols": []},
                            "completely unrelated socket networking change"),
            {"id": "path:acme__x.1:run1", "part": "public", "type": "Path", "title": "run1",
             "body": json.dumps({"resolved": True, "step_kinds": ["explore", "read", "edit", "run"]}),
             "created_at": now(), "visibility": "normal"},
            {"id": "acme:tests/test_billing.py", "part": "public", "type": "CodeEntity", "title": "test_billing.py",
             "body": json.dumps({"repo": "other"}), "created_at": now(), "visibility": "normal"},
        ])
        store.insert_edges([
            {"src": "acme__x.1", "dst": "path:acme__x.1:run1", "type": "task_run", "created_at": now()},
            {"src": "acme__x.1", "dst": "acme:tests/test_billing.py", "type": "tests", "created_at": now()},
        ])
    return path


def test_rank_patterns_prefers_the_sensible_match_over_the_unrelated_one(tmp_path):
    _build_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        private_store.con.execute(
            "INSERT INTO nodes (id, part, type, title, body, created_at, visibility) VALUES (?,?,?,?,?,?,?)",
            ["task:t1", "private", "Task", "Fix invoice currency rounding",
             json.dumps({"description": "fix invoice currency rounding bug in billing"}), now(), "normal"],
        )
        patterns = rd.rank_patterns(private_store, public_store, top_k=5, min_score=0.0)
    assert patterns[0]["id"] == "acme__x.1"
    assert patterns[0]["score"] > patterns[1]["score"]
    assert patterns[0]["paths"] == ["path:acme__x.1:run1"]
    assert patterns[0]["tests"] == ["acme:tests/test_billing.py"]
    assert patterns[0]["has_solution"] is True
    assert patterns[1]["has_solution"] is False  # other__y.1: no task_run/tests edges at all


def test_rank_patterns_ranks_a_lower_scored_solved_pattern_above_a_higher_scored_unsolved_one(tmp_path):
    with Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        public_store.insert_nodes([
            _public_pattern("solved.1", "Task", "Weaker but solved match", "other/a",
                            {"intent": "bug", "areas": [], "concepts": [], "symbols": []},
                            "somewhat related billing rounding issue"),
            _public_pattern("unsolved.1", "Task", "Strong but unsolved match", "other/b",
                            {"intent": "bug", "areas": [], "concepts": [], "symbols": []},
                            "fix invoice currency rounding bug in billing"),
            {"id": "path:solved.1:run1", "part": "public", "type": "Path", "title": "run1",
             "body": json.dumps({"resolved": True, "step_kinds": ["explore", "edit"]}),
             "created_at": now(), "visibility": "normal"},
        ])
        public_store.insert_edges([
            {"src": "solved.1", "dst": "path:solved.1:run1", "type": "task_run", "created_at": now()},
        ])
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        private_store.con.execute(
            "INSERT INTO nodes (id, part, type, title, body, created_at, visibility) VALUES (?,?,?,?,?,?,?)",
            ["task:t1", "private", "Task", "Fix invoice currency rounding",
             json.dumps({"description": "fix invoice currency rounding bug in billing"}), now(), "normal"],
        )
        patterns = rd.rank_patterns(private_store, public_store, top_k=5, min_score=0.0)
    ids = [p["id"] for p in patterns]
    assert ids.index("solved.1") < ids.index("unsolved.1")
    unsolved_score = next(p["score"] for p in patterns if p["id"] == "unsolved.1")
    solved_score = next(p["score"] for p in patterns if p["id"] == "solved.1")
    assert unsolved_score > solved_score  # confirms the ranking isn't just by score


def test_rank_patterns_empty_without_any_company_work(tmp_path):
    _build_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        assert rd.rank_patterns(private_store, public_store) == []


def test_accept_pattern_imports_task_path_and_tests_with_provenance(tmp_path):
    _build_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        pattern = {"id": "acme__x.1", "score": 0.57, "reason": "shared terms: bucket",
                   "paths": ["path:acme__x.1:run1"], "tests": ["acme:tests/test_billing.py"]}
        result = rd.accept_pattern(private_store, public_store, pattern, actor="mo")
        imported_ids = {r[0] for r in private_store.con.execute("SELECT id FROM nodes").fetchall()}
    assert "acme__x.1" in imported_ids
    assert "path:acme__x.1:run1" in imported_ids
    assert "acme:tests/test_billing.py" in imported_ids
    assert set(result["imported"]) == imported_ids
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        edges = private_store.con.execute("SELECT src, dst, type, source FROM edges WHERE type='imported_from'").fetchall()
        assert len(edges) == 3
        assert all("public_graph@" in e[3] for e in edges)
        audit = private_store.get_audit_log()
        assert audit[0]["action"] == "pattern_accepted"
        assert audit[0]["actor"] == "mo"


def test_accept_pattern_is_idempotent_for_already_present_nodes(tmp_path):
    _build_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        pattern = {"id": "acme__x.1", "score": 0.57, "reason": "x", "paths": [], "tests": []}
        rd.accept_pattern(private_store, public_store, pattern)
        result = rd.accept_pattern(private_store, public_store, pattern)
    assert result["imported"] == []


def test_reject_pattern_logs_audit_and_writes_nothing_to_the_graph(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        rd.reject_pattern(private_store, "acme__x.1", actor="mo")
        nodes = private_store.con.execute("SELECT count(*) FROM nodes").fetchone()[0]
        audit = private_store.get_audit_log()
    assert nodes == 0
    assert audit[0]["action"] == "pattern_rejected"
    assert audit[0]["target"] == "acme__x.1"


# ---------------------------------------------------------------- experiments pipeline (v4, 2026-12-04)

def test_filtered_reason_drops_a_pool_common_word_and_keeps_a_rare_one():
    term_df = {"error": 18, "attachment": 2}
    pool_total = 25
    reason = rd._filtered_reason("fix the attachment error", '{"areas": ["error", "attachment"], "concepts": [], "symbols": []}',
                                 0.5, term_df, pool_total)
    assert reason == "shared terms: attachment"


def test_filtered_reason_returns_none_when_only_common_words_survive():
    term_df = {"error": 18}
    pool_total = 25
    reason = rd._filtered_reason("an error happened", '{"areas": ["error"], "concepts": [], "symbols": []}',
                                 0.5, term_df, pool_total)
    assert reason is None


def test_filtered_reason_skips_the_frequency_filter_on_a_small_pool():
    """Below _POOL_COMMON_FLOOR, a frequency ratio is too noisy to trust - every shared term
    survives, same as the simple unfiltered _reason()."""
    term_df = {"error": 2}
    pool_total = 3
    reason = rd._filtered_reason("an error happened", '{"areas": ["error"], "concepts": [], "symbols": []}',
                                 0.5, term_df, pool_total)
    assert reason == "shared terms: error"


def _build_experiments_public_store(path, n_noise=22):
    """A company task mentions both a COMMON word ("error", shared by most of the pool - noise)
    and a RARE one ("attachment", shared by only 2 real patterns) - rank_experiment_candidates()
    must keep the attachment-sharing ones (real signal) and drop the error-only ones (no
    meaningful shared term survives the document-frequency filter)."""
    from zenos.recommend.scope import _embed_model

    nodes, edges = [], []
    for i in range(n_noise):
        nodes.append(_public_pattern(f"noise{i}.1", "Task", f"Some error case {i}", f"noise/repo{i}",
                                     {"areas": ["error"], "concepts": [], "symbols": []},
                                     f"an unrelated error case number {i}"))
    nodes.append(_public_pattern("real1.1", "PR", "Attachment cleanup bug", "real/a",
                                 {"areas": ["attachment"], "concepts": ["error"], "symbols": []},
                                 "fix the attachment error on delete"))
    nodes.append(_public_pattern("real2.1", "Task", "Attachment leak fix", "real/b",
                                 {"areas": ["attachment"], "concepts": ["error"], "symbols": []},
                                 "fix the attachment error on upload"))
    with Store.open(path, scope="public") as store:
        store.insert_nodes(nodes)
    return path


def test_rank_experiment_candidates_drops_pool_common_noise_and_keeps_real_signal(tmp_path):
    _build_experiments_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        private_store.con.execute(
            "INSERT INTO nodes (id, part, type, title, body, created_at, visibility) VALUES (?,?,?,?,?,?,?)",
            ["task:t1", "private", "Task", "Fix attachment error",
             json.dumps({"description": "fix the attachment error on delete and upload"}), now(), "normal"],
        )
        candidates = rd.rank_experiment_candidates(private_store, public_store, min_score=0.0)
    ids = {c["id"] for c in candidates}
    assert "real1.1" in ids and "real2.1" in ids
    assert all(not cid.startswith("noise") for cid in ids)
    for c in candidates:
        assert "attachment" in c["reason"]


def test_cluster_into_themes_caps_at_max_themes_and_collapses_by_repo():
    candidates = []
    for i in range(12):
        candidates.append({
            "id": f"p{i}", "repo": f"repo{i % 3}", "score": round(1.0 - i * 0.01, 4),
            "has_solution": i % 2 == 0, "embedding": [float(i % 3), 0.0, 0.0],
        })
    themes = rd.cluster_into_themes(candidates, max_themes=5)
    assert len(themes) <= 5
    all_candidates = [c for t in themes for c in t["candidates"]]
    repos_per_theme = [{c["repo"] for c in t["candidates"]} for t in themes]
    # within each theme, at most one candidate survives per repo (the best one)
    for theme in themes:
        repo_counts: dict = {}
        for c in theme["candidates"]:
            repo_counts[c["repo"]] = repo_counts.get(c["repo"], 0) + 1
        assert all(n == 1 for n in repo_counts.values())
    assert len(all_candidates) <= len(candidates)


def test_cluster_into_themes_empty_for_no_candidates():
    assert rd.cluster_into_themes([]) == []


def test_areas_files_detailed_resolves_checkpoint_files_and_task_titles_with_reasons(tmp_path):
    from zenos.work import layer

    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        layer.start_session(private_store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(private_store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "a.py", "symbol": None, "change": "edited", "is_test": False}])
        cp_id = private_store.con.execute("SELECT id FROM nodes WHERE type='Checkpoint'").fetchone()[0]
        private_store.con.execute(
            "INSERT INTO nodes (id, part, type, title, body, created_at, visibility) VALUES (?,?,?,?,?,?,?)",
            ["task:t1", "private", "Task", "Fix invoice rounding", json.dumps({}), now(), "normal"],
        )
        evidence = [
            {"matched_source_id": cp_id, "score": 0.6, "reason": "fixed a similar edit"},
            {"matched_source_id": "task:t1", "score": 0.5, "reason": "same kind of rounding bug"},
            {"matched_source_id": "nope", "score": 0.1, "reason": "unused"},
        ]
        areas = rd._areas_files_detailed(private_store, evidence)
    by_file = {a["file"]: a["reason"] for a in areas}
    assert by_file["acme/a.py"] == "fixed a similar edit"
    assert by_file["Fix invoice rounding"] == "same kind of rounding bug"


def _candidate(id_, score=0.5, reason="shared terms: attachment", title="Fix bucket deletion bug",
              repo="other/x", has_solution=True, matched_source_id="task:t1", paths=None, tests=None):
    return {"id": id_, "repo": repo, "score": score, "has_solution": has_solution, "reason": reason,
            "title": title, "matched_source_id": matched_source_id,
            "paths": paths if paths is not None else (["path:p1"] if has_solution else []),
            "tests": tests if tests is not None else []}


def _theme(theme_id="theme_0"):
    return {"theme_id": theme_id, "candidates": [
        _candidate("acme__x.1", 0.57, "shared terms: attachment", "Fix bucket deletion bug"),
        _candidate("other__y.1", 0.41, "shared terms: attachment, cleanup", "Attachment cleanup leak",
                   repo="other/y", has_solution=False),
    ]}


def _card(name="X", idea="i", how_to_test="h", risk="r", evidence=None):
    return {"name": name, "idea": idea, "how_to_test": how_to_test, "risk": risk,
            "evidence": evidence if evidence is not None else []}


def test_estimate_experiment_cards_cost_scales_with_theme_count():
    estimate = rd.estimate_experiment_cards_cost([_theme("theme_0"), _theme("theme_1")])
    assert estimate["themes"] == 2
    assert estimate["total_cost_usd"] == round(estimate["per_call_cost_usd"] * 2, 6)


def _fake_experiment_card_client(name="Try auto-retry on attachment cleanup", evidence_ids=("E1",)):
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 120
    fake_response.usage.output_tokens = 60
    fake_response.content = [MagicMock(type="text", text=json.dumps({
        "name": name, "idea": "Retry the cleanup once before failing.",
        "how_to_test": "Compare failure rate before/after on the same cases.",
        "risk": "Could mask a real underlying bug.",
        "evidence": [{"id": eid, "reason": "genuinely matches: attachment cleanup"} for eid in evidence_ids],
    }))]
    fake_client.messages.create.return_value = fake_response
    return fake_client


def test_generate_experiment_cards_sends_indexed_titles_and_our_rough_reasons():
    theme = _theme()
    fake_client = _fake_experiment_card_client()
    result = rd.generate_experiment_cards([theme], client=fake_client)
    card = result["cards"]["theme_0"]
    assert card["name"] == "Try auto-retry on attachment cleanup"
    assert result["calls_made"] == 1 and result["skipped"] == []
    sent = fake_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "E1: Fix bucket deletion bug" in sent
    assert "shared terms: attachment" in sent
    assert "acme" not in sent  # no company name ever sent


def test_generate_experiment_cards_keeps_only_haikus_picked_evidence_with_its_own_reason():
    theme = _theme()  # E1 = acme__x.1, E2 = other__y.1
    fake_client = _fake_experiment_card_client(evidence_ids=("E1",))
    result = rd.generate_experiment_cards([theme], client=fake_client)
    evidence = result["cards"]["theme_0"]["evidence"]
    assert [e["id"] for e in evidence] == ["acme__x.1"]
    assert evidence[0]["reason"] == "genuinely matches: attachment cleanup"


def test_generate_experiment_cards_falls_back_to_full_theme_when_haiku_picks_nothing_usable():
    theme = _theme()
    fake_client = _fake_experiment_card_client(evidence_ids=())  # Haiku names no evidence at all
    result = rd.generate_experiment_cards([theme], client=fake_client)
    evidence = result["cards"]["theme_0"]["evidence"]
    assert {e["id"] for e in evidence} == {"acme__x.1", "other__y.1"}


def test_generate_experiment_cards_drops_a_broken_response_instead_of_storing_it_empty():
    theme = _theme()
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 50
    fake_response.usage.output_tokens = 10
    fake_response.content = [MagicMock(type="text", text="not valid json at all")]
    fake_client.messages.create.return_value = fake_response
    result = rd.generate_experiment_cards([theme], client=fake_client)
    assert "theme_0" not in result["cards"]


def test_generate_experiment_cards_stops_before_exceeding_the_cap():
    themes = [_theme(f"theme_{i}") for i in range(5)]
    per_call = rd.estimate_experiment_cards_cost(themes)["per_call_cost_usd"]
    fake_client = _fake_experiment_card_client()
    result = rd.generate_experiment_cards(themes, client=fake_client, cap_usd=per_call * 2.5)
    assert result["calls_made"] == 2
    assert len(result["skipped"]) == 3
    assert fake_client.messages.create.call_count == 2


def test_evidence_counts_separates_path_and_test_support():
    evidence = [
        {"id": "a", "paths": ["p1"], "tests": []},
        {"id": "b", "paths": [], "tests": ["t1"]},
        {"id": "c", "paths": ["p2"], "tests": ["t2"]},
        {"id": "d", "paths": [], "tests": []},
    ]
    counts = rd._evidence_counts(evidence)
    assert counts == {"public_cases": 4, "with_path_count": 2, "with_test_count": 2}


def test_merge_duplicate_cards_merges_near_duplicate_ideas_and_unions_evidence():
    # Real Haiku output from a live item-3 run (Mo, 2026-12-04's own calibration data): three of
    # these five are genuinely the same "test the validator more" idea; the config-validation and
    # bucket cards are each their own distinct idea. See MERGE_SIMILARITY's own comment.
    cards = [
        _card("Bucket metadata round-trip contract matrix",
             "Build a parameterized test suite that exercises bucket get, set-tags, update-info, and "
             "CORS-config operations across restricted (bucket-scoped) keys and edge-case payloads such "
             "as empty dicts, unset fields, and single-field updates. This should surface the permission, "
             "empty-value, and partial-update failures that recur across these reports before they reach users.",
             evidence=[{"id": "bucket1", "score": 0.9, "reason": "r"}]),
        _card("Validator contract snapshot tests",
             "Build a characterization suite that snapshots, for each validator (especially email), the "
             "exception type, the exact error message, and the ordering of collected errors across a "
             "matrix of malformed inputs such as None, wrong types, and empty strings. Run it before and "
             "after any validation refactor so that TypeError-vs-validation-error regressions, reordered "
             "error collection, and changed messages surface immediately.",
             evidence=[{"id": "a", "score": 0.5, "reason": "r"}]),
        _card("Schema validator fuzzing for silent passes and wrong error paths",
             "Generate randomized and edge-case inputs (None parents, discriminated unions, multi-match "
             "combinators like one-of with only_one, invalid values) and run them through the validation "
             "layer, checking that every invalid input raises and that error paths and messages point to "
             "the correct field. This targets the recurring failure modes where validation silently "
             "succeeds, paths are wrong, or exclusivity constraints are not enforced.",
             evidence=[{"id": "b", "score": 0.6, "reason": "r"}, {"id": "a", "score": 0.4, "reason": "r2"}]),
        _card("Validation-path coverage audit with property-based tests",
             "Many of these bugs share one failure mode: a validation or warning step is skipped on an "
             "early-return, a many=True/collection input, or a refactored path. Try instrumenting the "
             "validation entry points to record which checks actually run, then generate inputs with "
             "property-based testing (e.g., Hypothesis) covering collections, invalid types, and "
             "unknown-schema values, so every path must either validate or raise.",
             evidence=[{"id": "c", "score": 0.3, "reason": "r"}]),
        _card("Config schema validation with actionable errors",
             "Several patterns point to config loading that either drops schema validation or emits vague "
             "errors for unknown keys and config errors outside a specific section. Try adding a single "
             "validation pass at config load time that checks the full config against a schema and reports "
             "each invalid or unknown key with its path, the expected type or allowed keys, and a "
             "closest-match suggestion.",
             evidence=[{"id": "d", "score": 0.2, "reason": "r"}]),
    ]
    merged = rd._merge_duplicate_cards(cards)
    assert len(merged) == 3  # fuzzing/contract-snapshot/coverage-audit collapse; bucket and config stay distinct
    bucket = next(c for c in merged if "Bucket" in c["name"])
    config = next(c for c in merged if "Config" in c["name"])
    validator = next(c for c in merged if c is not bucket and c is not config)
    assert {e["id"] for e in validator["evidence"]} == {"a", "b", "c"}
    # "a" appeared in two source cards at different scores - the higher one survives
    assert next(e for e in validator["evidence"] if e["id"] == "a")["score"] == 0.5
    assert validator["name"] == "Schema validator fuzzing for silent passes and wrong error paths"


def test_merge_duplicate_cards_leaves_distinct_single_cards_alone():
    cards = [_card("Only one idea", "Nothing to merge with.", evidence=[{"id": "a", "score": 0.5, "reason": "r"}])]
    assert rd._merge_duplicate_cards(cards) == cards


def test_save_and_list_experiments_roundtrip_with_evidence_preview(tmp_path):
    _build_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        card = _card("Retry bucket deletes", "Retry once.", "Compare rates.", "Masks real bugs.", evidence=[
            {"id": "acme__x.1", "score": 0.6, "reason": "shared terms: bucket",
             "matched_source_id": "task:t1", "paths": ["path:p1"], "tests": []},
            {"id": "other__y.1", "score": 0.3, "reason": "shared terms: sockets",
             "matched_source_id": "task:t1", "paths": [], "tests": ["t1"]},
        ])
        exp_id = rd.save_experiment(private_store, card)

        listed = rd.list_experiments(private_store, public_store)
        assert len(listed) == 1
        exp = listed[0]
        assert exp["id"] == exp_id
        assert exp["name"] == "Retry bucket deletes" and exp["status"] == "proposed"
        assert exp["public_cases"] == 2 and exp["with_path_count"] == 1 and exp["with_test_count"] == 1
        assert exp["evidence_total"] == 2
        assert exp["evidence_preview"][0]["id"] == "acme__x.1"
        assert exp["evidence_preview"][0]["title"] == "Fix bucket deletion bug"
        assert exp["evidence_preview"][0]["why"] == "shared terms: bucket"

        full = rd.experiment_evidence(private_store, public_store, exp_id)
        assert len(full) == 2

        audit = private_store.get_audit_log()
        assert audit[0]["action"] == "experiment_proposed"


def test_list_experiments_filters_by_status(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        exp_id = rd.save_experiment(private_store, _card())
        assert len(rd.list_experiments(private_store, status="proposed")) == 1
        rd.accept_experiment(private_store, exp_id)
        assert rd.list_experiments(private_store, status="proposed") == []
        assert len(rd.list_experiments(private_store, status="accepted")) == 1


def test_supersede_proposed_experiments_marks_prior_ones_superseded(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        rd.save_experiment(private_store, _card())
        rd.save_experiment(private_store, _card())
        n = rd.supersede_proposed_experiments(private_store)
        assert n == 2
        assert rd.list_experiments(private_store, status="proposed") == []


def test_delete_experiment_removes_node_and_evidence_edges(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        exp_id = rd.save_experiment(private_store, _card(evidence=[{"id": "a", "score": 0.5, "reason": "r"}]))
        assert rd.delete_experiment(private_store, exp_id) is True
        assert private_store.get_node(exp_id) is None
        remaining = private_store.con.execute(
            "SELECT count(*) FROM edges WHERE type = 'evidence' AND src = ?", [exp_id]
        ).fetchone()[0]
        assert remaining == 0
        assert rd.delete_experiment(private_store, "experiment:nope") is False


def test_refresh_experiments_supersedes_then_creates_from_real_data(tmp_path):
    _build_experiments_public_store(tmp_path / "pub.duckdb")
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        private_store.con.execute(
            "INSERT INTO nodes (id, part, type, title, body, created_at, visibility) VALUES (?,?,?,?,?,?,?)",
            ["task:t1", "private", "Task", "Fix attachment error",
             json.dumps({"description": "fix the attachment error on delete and upload"}), now(), "normal"],
        )
        # a stale, already-proposed experiment that should be superseded by refresh
        stale = rd.save_experiment(private_store, _card("Stale"))

        fake_client = _fake_experiment_card_client(evidence_ids=())  # falls back to the full theme
        result = rd.refresh_experiments(private_store, public_store, client=fake_client, cap_usd=1.0)

        stale_body = json.loads(private_store.get_node(stale)["body"])
        assert stale_body["status"] == "superseded"
        assert len(result["created"]) >= 1
        listed = rd.list_experiments(private_store, status="proposed")
        assert len(listed) == len(result["created"])


def test_prepare_experiment_copies_graph_and_adds_objective_without_kpi(tmp_path):
    store_path = tmp_path / "priv.duckdb"
    with Store.open(store_path, scope="private") as private_store:
        card = _card("Retry on cleanup", "Retry once.", "Compare rates.", "Masks real bugs.")
        exp_id = rd.save_experiment(private_store, card)
        # areas_files lives on the saved node's body, computed from (empty) evidence - set directly
        # here to check the agent prompt's own formatting without re-deriving it from a real graph.
        body = json.loads(private_store.get_node(exp_id)["body"])
        body["areas_files"] = [{"file": "acme/storage.py", "reason": "shared terms: bucket"}]
        private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), exp_id])

        result = rd.prepare_experiment(private_store, store_path, exp_id, kpi_id=None, actor="mo")

        assert Path(result["graph_copy_path"]).exists()
        assert result["objective_id"].startswith("objective:")
        assert "Retry on cleanup" in result["agent_prompt"]
        assert "acme/storage.py" in result["agent_prompt"]

        objective = private_store.get_node(result["objective_id"])
        assert objective is not None
        parent_edges = private_store.con.execute(
            "SELECT count(*) FROM edges WHERE src = ? AND type = 'parent'", [result["objective_id"]]
        ).fetchone()[0]
        assert parent_edges == 0  # no parent KPI given - no forced edge

        body = json.loads(private_store.get_node(exp_id)["body"])
        assert body["objective_id"] == result["objective_id"]

        audit = private_store.get_audit_log()
        assert audit[0]["action"] == "experiment_prepared"


def test_prepare_experiment_returns_none_for_unknown_experiment(tmp_path):
    store_path = tmp_path / "priv.duckdb"
    with Store.open(store_path, scope="private") as private_store:
        assert rd.prepare_experiment(private_store, store_path, "experiment:nope") is None


def test_accept_and_reject_experiment_update_status_with_provenance(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        exp_a = rd.save_experiment(private_store, _card())
        exp_b = rd.save_experiment(private_store, _card())

        assert rd.accept_experiment(private_store, exp_a, actor="mo") is True
        assert rd.reject_experiment(private_store, exp_b, actor="mo") is True
        assert rd.accept_experiment(private_store, "experiment:nope") is False

        a_body = json.loads(private_store.get_node(exp_a)["body"])
        b_body = json.loads(private_store.get_node(exp_b)["body"])
        assert a_body["status"] == "accepted"
        assert b_body["status"] == "rejected"

        audit = private_store.get_audit_log()
        actions = {e["action"] for e in audit}
        assert "experiment_accepted" in actions and "experiment_rejected" in actions


# ---------------------------------------------------------------- C1 Pattern-based R&D (Mo, 2026-12-17)

_MECH_VECTORS = {
    "fix a currency rounding bug": [1.0, 0.0, 0.0],
    "correct a rounding error in currency math": [0.9, 0.3, 0.0],  # cosine ~0.95 - clears 0.60
    "unrelated socket networking change": [0.0, 0.0, 1.0],  # orthogonal - never clears 0.60
}


class _FakeMechModel:
    def encode(self, texts, normalize_embeddings=True):
        import numpy as np

        out = [_MECH_VECTORS.get(t, [0.0, 1.0, 0.0]) for t in texts]
        arr = np.asarray(out, dtype="float32")
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        return arr / norms


def _fake_mech_embed_model(monkeypatch):
    import zenos.recommend.scope as scope_mod
    monkeypatch.setattr(scope_mod, "_model", _FakeMechModel())


def _c1_pattern(id_, mechanism, areas, outcome="resolved", source_kind="real_pr",
               problem_kind="bug: fix", approach="read -> edit -> run_tests",
               contributors=None, version_history=None):
    from zenos.recommend.scope import _embed_model

    vec = _embed_model().encode([mechanism], normalize_embeddings=True)[0].tolist()
    body = {
        "problem_kind": problem_kind, "mechanism": mechanism, "approach": approach,
        "areas": areas, "outcome": outcome, "source_kind": source_kind, "status": "accepted",
        "contributors": contributors or ["alice"],
        "version_history": version_history or [{"hash": "x"}],
    }
    return {"id": id_, "part": "public", "type": "Pattern", "title": id_,
           "body": json.dumps(body), "embedding": vec, "created_at": now(), "visibility": "normal"}


def test_rank_patterns_by_mechanism_floor_and_tiering(tmp_path, monkeypatch):
    from zenos.recommend.scope import rank_patterns_by_mechanism

    _fake_mech_embed_model(monkeypatch)
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        store.insert_nodes([
            _c1_pattern("p:synthetic", "correct a rounding error in currency math", ["billing"],
                       source_kind="synthetic_bug"),
            _c1_pattern("p:unresolved", "correct a rounding error in currency math", ["billing"],
                       outcome="unresolved"),
            _c1_pattern("p:resolved_real", "correct a rounding error in currency math", ["billing"]),
            _c1_pattern("p:unrelated", "unrelated socket networking change", ["networking"]),
        ])
        results = rank_patterns_by_mechanism(store, "fix a currency rounding bug", top_k=10)
    ids = [r["id"] for r in results]
    assert "p:unrelated" not in ids  # below the 0.60 floor
    # real-before-synthetic, then resolved-before-unresolved (this view's own explicit order)
    assert ids.index("p:resolved_real") < ids.index("p:unresolved") < ids.index("p:synthetic")
    assert all("mechanism cosine" in r["origin"] for r in results)
    assert all("different domain" not in r["origin"] for r in results)


def test_rank_patterns_by_mechanism_excludes_shared_domain_with_neutral_wording(tmp_path, monkeypatch):
    from zenos.recommend.scope import rank_patterns_by_mechanism

    _fake_mech_embed_model(monkeypatch)
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        store.insert_nodes([
            _c1_pattern("p:same_domain", "correct a rounding error in currency math", ["billing"]),
            _c1_pattern("p:other_domain", "correct a rounding error in currency math", ["ui/terminal"]),
        ])
        results = rank_patterns_by_mechanism(store, "fix a currency rounding bug", top_k=10,
                                             exclude_domain_areas=["billing"])
    ids = [r["id"] for r in results]
    assert ids == ["p:other_domain"]
    assert results[0]["origin"].endswith("a related approach, different domain")


def test_rank_patterns_by_mechanism_empty_for_blank_query(tmp_path, monkeypatch):
    from zenos.recommend.scope import rank_patterns_by_mechanism

    _fake_mech_embed_model(monkeypatch)
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        assert rank_patterns_by_mechanism(store, "", top_k=5) == []
        assert rank_patterns_by_mechanism(store, "   ", top_k=5) == []


def test_pattern_clusters_from_c1_patterns_not_task_or_pr(tmp_path, monkeypatch):
    _fake_mech_embed_model(monkeypatch)
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        store.insert_nodes([
            _c1_pattern("p:a", "correct a rounding error in currency math", ["billing"]),
            _c1_pattern("p:b", "unrelated socket networking change", ["networking"]),
        ])
        themes = rd.pattern_clusters(store, max_themes=5)
    all_ids = {p["id"] for t in themes for p in t["patterns"]}
    assert all_ids == {"p:a", "p:b"}
    for t in themes:
        assert t["summary"].startswith(str(t["count"]) + " related pattern(s):")


def test_pattern_detail_works_for_a_pattern_node(tmp_path, monkeypatch):
    _fake_mech_embed_model(monkeypatch)
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        store.insert_nodes([_c1_pattern("p:a", "correct a rounding error in currency math", ["billing"])])
        detail = rd.pattern_detail(store, "p:a")
        assert rd.pattern_detail(store, "no-such-id") is None
    assert detail["type"] == "Pattern"
    assert detail["mechanism"] == "correct a rounding error in currency math"
    assert detail["source_kind"] == "real_pr"
    assert detail["contributors"] == ["alice"]
    assert detail["version"] == 1


def test_accept_pattern_imports_a_c1_pattern_node_with_provenance(tmp_path, monkeypatch):
    _fake_mech_embed_model(monkeypatch)
    with Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        public_store.insert_nodes([_c1_pattern("p:a", "correct a rounding error in currency math", ["billing"])])
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        pattern = {"id": "p:a", "score": 0.95, "reason": "mechanism cosine 0.9500"}
        result = rd.accept_pattern(private_store, public_store, pattern, actor="mo")
    assert result["imported"] == ["p:a"]
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store:
        node = private_store.get_node("p:a")
        assert node["type"] == "Pattern"
        edges = private_store.con.execute(
            "SELECT src, dst, type, source FROM edges WHERE type='imported_from'"
        ).fetchall()
        assert len(edges) == 1 and "public_graph@" in edges[0][3]


def test_end_to_end_accept_pattern_then_build_scope_shows_it_with_origin(tmp_path, monkeypatch):
    """Mo, 2026-12-17: "accept -> the next build_scope on a matching prompt shows it with its
    origin" - the real end-to-end path this round's whole R&D-accept flow exists to serve."""
    import zenos.recommend.scope as scope_mod
    from zenos.recommend.scope import build_scope

    monkeypatch.setattr(scope_mod, "_model", _FakeMechModel())
    with Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        # the prompt matches this pattern's problem_kind, not its mechanism (Mo, 2026-12-17)
        public_store.insert_nodes([_c1_pattern("p:a", "round half-even at the last step", ["billing"],
                                               problem_kind="fix a currency rounding bug")])
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public", read_only=True) as public_store:
        rd.accept_pattern(private_store, public_store,
                          {"id": "p:a", "score": 1.0, "reason": "mechanism cosine 1.0"}, actor="mo")
        result = build_scope(private_store, "fix a currency rounding bug", session_state={})
    assert "p:a" in result["items"]
    origin_line = next(l for l in result["text"].splitlines() if "p:a" in l)
    assert "public graph" in origin_line
