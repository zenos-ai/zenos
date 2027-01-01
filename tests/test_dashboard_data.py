import json

from zenos.dashboard import data as dd
from zenos.manage.attach import confirm_attachment
from zenos.manage.kpi import add_kpi, add_objective
from zenos.store.schema import Store, now
from zenos.work import layer


def _code_node(store, id_, title, body, part="private"):
    store.insert_nodes([{"id": id_, "part": part, "type": "CodeEntity", "title": title,
                         "body": json.dumps(body), "created_at": now(), "visibility": "normal"}])


def test_graph_overview_files_are_module_level_private_only(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "acme:a.py", "a.py", {"kind": "module", "repo": "acme", "file": "a.py"})
        _code_node(store, "acme:a.py::foo", "foo", {"kind": "function", "repo": "acme", "file": "a.py"})
        overview = dd.graph_overview(store)
    assert [f["id"] for f in overview["files"]] == ["acme:a.py"]


def test_graph_overview_treats_missing_kind_as_module(tmp_path):
    """Imported public CodeEntity rows carry no 'kind' key at all (zenos.share.pull's own note) -
    but those land as part='public', not 'private', so they show up under imported, not files."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "pub:x.py", "x.py", {"repo": "pub", "file": "x.py"}, part="public")
        overview = dd.graph_overview(store)
    assert overview["files"] == []
    assert [n["id"] for n in overview["imported"]] == ["pub:x.py"]


def test_graph_overview_includes_checkpoints_and_managed_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", None, "ws", {})
        layer.add_checkpoint(store, "alice", None, "s1", "agent", where_text="stopped here")
        add_kpi(store, "sales", "Increase sales")
        overview = dd.graph_overview(store)
    assert len(overview["checkpoints"]) == 1
    assert overview["checkpoints"][0]["body"]["where_text"] == "stopped here"
    assert [n["type"] for n in overview["managed"]] == ["KPI"]


def test_graph_overview_public_counts_only_when_public_store_given(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        public_store.insert_nodes([{"id": "p1", "part": "public", "type": "Task", "title": "t",
                                    "body": "{}", "created_at": now(), "visibility": "normal"}])
        overview = dd.graph_overview(private_store, public_store)
    assert overview["public_counts"] == {"Task": 1}


def test_graph_overview_public_counts_none_without_public_store(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        overview = dd.graph_overview(store)
    assert overview["public_counts"] is None


def test_graph_children_returns_contains_children_only(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "acme:a.py", "a.py", {"kind": "module"})
        _code_node(store, "acme:a.py::foo", "foo", {"kind": "function"})
        _code_node(store, "acme:a.py::Bar", "Bar", {"kind": "class"})
        store.insert_edges([
            {"src": "acme:a.py", "dst": "acme:a.py::foo", "type": "contains", "created_at": now()},
            {"src": "acme:a.py", "dst": "acme:a.py::Bar", "type": "contains", "created_at": now()},
        ])
        children = dd.graph_children(store, "acme:a.py")
    assert sorted(c["title"] for c in children) == ["Bar", "foo"]


def test_graph_children_empty_for_leaf_node(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "acme:a.py", "a.py", {"kind": "module"})
        children = dd.graph_children(store, "acme:a.py")
    assert children == []


def test_public_counts_empty_dict_for_none(tmp_path):
    assert dd.public_counts(None) == {}


def _pr_node(store, id_, text, areas, concepts):
    store.insert_nodes([{
        "id": id_, "part": "public", "type": "PR", "title": id_,
        "body": json.dumps({"repo": "acme/widget", "kind": "pr", "text": text}),
        "card": json.dumps({"intent": "bug", "areas": areas, "concepts": concepts}),
        "created_at": now(), "visibility": "normal",
    }])


def test_public_explorer_empty_for_none():
    assert dd.public_explorer(None) == {"counts": {}, "clusters": [], "opened": None, "patterns": []}


def _pattern_node(store, id_, problem_kind, areas, outcome="resolved"):
    store.insert_nodes([{
        "id": id_, "part": "public", "type": "Pattern", "title": id_,
        "body": json.dumps({"status": "accepted", "problem_kind": problem_kind, "areas": areas,
                           "outcome": outcome, "approach": "search -> read -> edit -> run_tests"}),
        "embedding": [1.0, 0.0, 0.0], "created_at": now(), "visibility": "normal",
    }])


def test_public_explorer_lists_accepted_patterns_with_their_own_related_count(tmp_path):
    """C1 (Mo, 2026-12-15, final): "the public graph explorer... show related patterns as
    neighbours of a pattern (3 related approaches)" - related_count comes from real "related"
    edges in the store, counted either direction since the edge is only ever stored one way."""
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        _pattern_node(store, "pattern:a", "bug: parsing", ["parsing"])
        _pattern_node(store, "pattern:b", "bug: cli", ["cli"])
        _pattern_node(store, "pattern:c", "bug: parsing", ["parsing"])
        store.insert_edges([
            {"src": "pattern:a", "dst": "pattern:b", "type": "related", "score": 0.9,
             "why": "shares areas: parsing", "source": "test", "created_at": now()},
            {"src": "pattern:c", "dst": "pattern:a", "type": "related", "score": 0.88,
             "why": "shares areas: parsing", "source": "test", "created_at": now()},
        ])
        result = dd.public_explorer(store)
    by_id = {p["id"]: p["related_count"] for p in result["patterns"]}
    assert by_id == {"pattern:a": 2, "pattern:b": 1, "pattern:c": 1}
    # sorted by related_count desc - pattern:a (the most-connected one) comes first
    assert result["patterns"][0]["id"] == "pattern:a"


def test_public_explorer_clusters_prs_by_their_own_first_area(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        _pr_node(store, "pub:pr1", "fix the date parser", ["date/time"], ["date parsing"])
        _pr_node(store, "pub:pr2", "another date bug", ["date/time"], ["timezone handling"])
        _pr_node(store, "pub:pr3", "cli flag typo", ["cli"], ["argument parsing"])
        result = dd.public_explorer(store)
    by_area = {c["area"]: c["count"] for c in result["clusters"]}
    assert by_area == {"date/time": 2, "cli": 1}
    assert result["counts"]["PR"] == 3


def test_public_explorer_search_opens_the_matching_cluster(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        _pr_node(store, "pub:pr1", "fix the date parser", ["date/time"], ["date parsing"])
        _pr_node(store, "pub:pr2", "cli flag typo", ["cli"], ["argument parsing"])
        result = dd.public_explorer(store, query="a date parsing bug")
    assert result["opened"]["area"] == "date/time"
    assert result["opened"]["count"] == 1


def test_public_explorer_no_match_leaves_opened_none(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="public") as store:
        _pr_node(store, "pub:pr1", "fix the date parser", ["date/time"], ["date parsing"])
        result = dd.public_explorer(store, query="xyzxyzxyz nonsense")
    assert result["opened"] is None


def test_open_agents_only_includes_unended_sessions_with_their_checkpoint_chain(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "t1", "ws", {})
        layer.add_checkpoint(store, "alice", "t1", "s1", "agent", where_text="first")
        layer.start_session(store, "s2", "bob", None, "ws", {})
        layer.end_session(store, "s2")
        agents = dd.open_agents(store)
    assert len(agents) == 1
    assert agents[0]["dev"] == "alice"
    assert len(agents[0]["checkpoints"]) == 1


def test_team_status_rows_matches_layer_team_status(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", None, "ws", {})
        layer.add_checkpoint(store, "alice", None, "s1", "agent", where_text="x")
        rows = dd.team_status_rows(store)
    assert len(rows) == 1
    assert rows[0]["dev"] == "alice"


def test_audit_recent_wraps_store_get_audit_log(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.log_audit("alice", "kpi_added")
        rows = dd.audit_recent(store)
    assert rows[0]["actor"] == "alice"


def test_savings_summary_without_baseline_reports_after_only(tmp_path):
    home = tmp_path / "home"
    proj = home / ".claude" / "projects" / "-ws"
    proj.mkdir(parents=True)
    (proj / "s1.jsonl").write_text(json.dumps({
        "type": "assistant", "message": {"id": "m1", "model": "claude-haiku-5-5",
                                         "usage": {"input_tokens": 100, "output_tokens": 100}},
    }) + "\n")
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", None, "-ws", {})
        result = dd.savings_summary(store, home, baseline_usd=None)
    assert len(result["sessions"]) == 1
    assert "before_usd" not in result["sessions"][0]  # never per-session - see test below
    assert "before_usd" not in result["totals"]


def test_savings_summary_with_baseline_computes_savings_at_the_run_level_only(tmp_path):
    """The baseline is one whole-run total (a base-repeat sprint), never a per-session figure -
    multiplying it across every session row used to produce a nonsensical "97% savings" per
    session and a "$10.97 total before" (Mo, 2026-12-04's real bug report). Per-session rows
    only ever carry the real "after" cost."""
    home = tmp_path / "home"
    proj = home / ".claude" / "projects" / "-ws"
    proj.mkdir(parents=True)
    (proj / "s1.jsonl").write_text(json.dumps({
        "type": "assistant", "message": {"id": "m1", "model": "claude-haiku-5-5",
                                         "usage": {"input_tokens": 50_000, "output_tokens": 0}},
    }) + "\n")
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", None, "-ws", {})
        layer.start_session(store, "s2", "bob", None, "-ws", {})
        result = dd.savings_summary(store, home, baseline_usd=0.5)
    by_id = {r["session_id"]: r for r in result["sessions"]}
    assert "before_usd" not in by_id["s1"]
    assert by_id["s1"]["after_usd"] == 0.005
    assert by_id["s2"]["after_usd"] == 0.0
    assert result["totals"]["before_usd"] == 0.5  # the baseline itself, not doubled for 2 sessions
    assert result["totals"]["savings_usd"] == round(0.5 - 0.005, 4)
    assert result["totals"]["savings_pct"] == round((0.5 - 0.005) / 0.5 * 100, 1)


def test_savings_summary_reports_baseline_range_when_given(tmp_path):
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "-ws").mkdir(parents=True)
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        result = dd.savings_summary(store, home, baseline_usd=0.6858, baseline_range_usd=[0.5669, 0.9899])
    assert result["totals"]["baseline_range_usd"] == [0.5669, 0.9899]


def test_savings_summary_omits_baseline_range_when_not_given(tmp_path):
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "-ws").mkdir(parents=True)
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        result = dd.savings_summary(store, home)
    assert "baseline_range_usd" not in result["totals"]


def test_experiments_lists_duckdb_files_in_directory(tmp_path):
    (tmp_path / "a.duckdb").write_text("")
    (tmp_path / "b.duckdb").write_text("")
    (tmp_path / "notes.txt").write_text("")
    assert dd.experiments(tmp_path) == ["a.duckdb", "b.duckdb"]


def test_experiments_missing_directory_returns_empty_list(tmp_path):
    assert dd.experiments(tmp_path / "nope") == []


def test_kpi_overview_reports_covered_nodes_and_touching_agents(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        layer.start_session(store, "s1", "alice", None, "ws", {})
        layer.add_checkpoint(store, "alice", None, "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "f.py", "symbol": None,
                                      "change": "edited", "is_test": False}])
        overview = dd.kpi_overview(store)
    assert len(overview) == 1
    entry = overview[0]
    assert entry["id"] == kpi_id
    assert entry["covered"] == ["acme:f.py::save_file"]
    assert entry["agents"] == ["alice"]


def test_kpi_overview_reports_an_objectives_own_parent(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        objective_id = add_objective(store, "faster-checkout", kpi_id, "make checkout faster")
        overview = dd.kpi_overview(store)
    by_id = {e["id"]: e for e in overview}
    assert by_id[objective_id]["parent"] == kpi_id
    assert by_id[kpi_id]["parent"] is None


def test_kpi_overview_empty_store_returns_empty_list(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        assert dd.kpi_overview(store) == []


def test_orphaned_attachments_lists_edges_whose_target_node_is_gone(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        store.delete_repo("acme")  # keeps the edge, removes the node it points to
        orphaned = dd.orphaned_attachments(store)
    assert len(orphaned) == 1
    assert orphaned[0]["src"] == kpi_id
    assert orphaned[0]["dst"] == "acme:f.py::save_file"
    assert orphaned[0]["type"] == "applies_to"


def test_orphaned_attachments_empty_when_target_still_exists(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        assert dd.orphaned_attachments(store) == []


def test_read_finished_tasks_reads_the_sibling_summary_json(tmp_path):
    store_path = tmp_path / "store.duckdb"
    (tmp_path / "summary.json").write_text(json.dumps({"finished_tasks": ["T1", "T2"]}))
    assert dd.read_finished_tasks(store_path) == {"T1", "T2"}


def test_read_finished_tasks_none_without_a_summary_json(tmp_path):
    assert dd.read_finished_tasks(tmp_path / "store.duckdb") is None


def test_run_sessions_includes_ended_sessions_unlike_open_agents(tmp_path):
    """The chosen-run timeline (Mo, 2026-12-03) must show every session, not just an open one -
    open_agents() above is left as-is for the live "currently working" sense."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="done")
        layer.end_session(store, "s1")
        sessions = dd.run_sessions(store)
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == "s1"
    assert sessions[0]["ended"] is not None
    assert len(sessions[0]["checkpoints"]) == 1


def test_run_sessions_marks_finished_from_the_given_set(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.start_session(store, "s2", "bob", "T2", "ws", {})
        sessions = dd.run_sessions(store, finished_tasks={"T1"})
    by_task = {s["task"]: s["finished"] for s in sessions}
    assert by_task == {"T1": True, "T2": False}


def test_session_detail_includes_recommended_context_with_why_and_score(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        _code_node(store, "acme:a.py", "a.py", {"kind": "module", "repo": "acme", "file": "a.py"})
        layer.record_injection(store, "s1", ["acme:a.py"], 10, detail={"acme:a.py": {"why": "match", "score": 0.7}})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "a.py", "symbol": None, "change": "edited", "is_test": False}])
        detail = dd.session_detail(store, "s1")
    assert detail["recommended_context"] == [
        {"id": "acme:a.py", "title": "a.py", "type": "CodeEntity", "why": "match", "score": 0.7}]
    assert detail["files_touched"] == ["acme/a.py"]


def test_session_detail_none_for_unknown_session(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        assert dd.session_detail(store, "nope") is None


def test_imported_slice_recommended_only_includes_recommended_public_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "pub:x.py", "x.py", {"repo": "pub"}, part="public")
        _code_node(store, "pub:y.py", "y.py", {"repo": "pub"}, part="public")  # never recommended
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.record_injection(store, "s1", ["pub:x.py"], 10, detail={"pub:x.py": {"why": "match", "score": 0.5}})
        items = dd.imported_slice_recommended(store)
    assert [i["id"] for i in items] == ["pub:x.py"]
    assert items[0]["why"] == "match"


def test_imported_slice_recommended_excludes_own_repos(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "pub:x.py", "x.py", {"repo": "acme"}, part="public")
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.record_injection(store, "s1", ["pub:x.py"], 10, detail={"pub:x.py": {"why": "m", "score": 0.5}})
        items = dd.imported_slice_recommended(store, own_repos={"acme"})
    assert items == []


def test_reasoning_graph_includes_follows_changed_and_applies_to_edges(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        _code_node(store, "acme:a.py", "a.py", {"kind": "module", "repo": "acme", "file": "a.py"})
        kpi_id = add_kpi(store, "k1", "keep it clean")
        store.insert_edges([{"src": kpi_id, "dst": "acme:a.py", "type": "applies_to", "created_at": now()}])
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="first",
                             changes=[{"repo": "acme", "path": "a.py", "symbol": None, "change": "edited", "is_test": False}])
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="second",
                             changes=[{"repo": "acme", "path": "a.py", "symbol": None, "change": "edited", "is_test": False}])
        graph = dd.reasoning_graph(store)
    edge_types = {e["type"] for e in graph["edges"]}
    assert "follows" in edge_types
    assert "changed" in edge_types
    assert "applies_to" in edge_types
    node_ids = {n["id"] for n in graph["nodes"]}
    assert "acme:a.py" in node_ids
    assert kpi_id in node_ids


def test_reasoning_graph_public_part_is_counts_only(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        public_store.insert_nodes([{"id": "p1", "part": "public", "type": "Task", "title": "t",
                                    "body": "{}", "created_at": now(), "visibility": "normal"}])
        graph = dd.reasoning_graph(private_store, public_store)
    assert graph["public_counts"] == {"Task": 1}
    assert all(n["id"] != "p1" for n in graph["nodes"])


def test_reasoning_graph_empty_store_has_no_nodes(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        graph = dd.reasoning_graph(store)
    assert graph["nodes"] == []
    assert graph["edges"] == []


def test_transcripts_sessions_reads_real_cost_with_no_checkpoints(tmp_path):
    home = tmp_path / "home"
    proj = home / ".claude" / "projects" / "-ws"
    proj.mkdir(parents=True)
    (proj / "s1.jsonl").write_text(json.dumps({
        "type": "assistant", "message": {"id": "m1", "model": "claude-haiku-5-5",
                                         "usage": {"input_tokens": 100, "output_tokens": 100}},
    }) + "\n")
    sessions = dd.transcripts_sessions(home)
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == "s1"
    assert sessions[0]["checkpoints"] == []
    assert sessions[0]["turns"] == 1


def test_chat_summary_context_always_includes_kpi_state_and_agents(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="done")
        add_kpi(store, "k1", "keep it clean")
        items = dd.chat_summary_context(store)
    ids = [i["id"] for i in items]
    assert any(i["id"] == "kpi:k1" for i in items)
    assert "agent:alice" in ids
    assert "session:s1" not in ids  # not fetched - the question never named it


def test_chat_summary_context_fetches_a_session_only_when_the_question_names_it(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="implemented x")
        items = dd.chat_summary_context(store, question="what did alice do on T1?")
    ids = [i["id"] for i in items]
    assert "session:s1" in ids


def test_chat_summary_context_reach_cost_and_conflicts_are_summarized_per_kpi(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "f.py", "symbol": None, "change": "edited", "is_test": False}])
        store.log_audit("alice", "kpi_compliance_miss", target=f"s1|{kpi_id}", details="no log line")
        store.log_audit("bob", "kpi_conflict_refused", target=f"s1|{kpi_id}", details="refused, citing the KPI")
        items = dd.chat_summary_context(store)
    kpi_item = next(i for i in items if i["id"] == kpi_id)
    assert "missed 1 (T1)" in kpi_item["text"]
    assert "conflicts flagged: 1" in kpi_item["text"]


def test_chat_summary_context_always_includes_overlaps_and_handoffs(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "shared.py", "symbol": None, "change": "edited", "is_test": False}])
        layer.start_session(store, "s2", "bob", "T1", "ws", {})
        layer.add_checkpoint(store, "bob", "T1", "s2", "agent", where_text="y",
                             changes=[{"repo": "acme", "path": "shared.py", "symbol": None, "change": "edited", "is_test": False}])
        items = dd.chat_summary_context(store)
    overlaps_item = next(i for i in items if i["id"] == "overlaps")
    handoffs_item = next(i for i in items if i["id"] == "handoffs")
    assert "shared.py" in overlaps_item["text"] and "alice" in overlaps_item["text"] and "bob" in overlaps_item["text"]
    assert "alice" in handoffs_item["text"] and "bob" in handoffs_item["text"]


# ---------------------------------------------------------------- Manager view (v3)

def test_manager_kpi_tree_marks_kept_only_on_an_explicit_pass_not_absence_of_a_miss(tmp_path):
    """"Never count 'no miss recorded' as kept" (Mo, 2026-12-04) - a reached session with no
    compliance audit entry at all is "not_checked", never "kept"."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "f.py", "symbol": None, "change": "edited", "is_test": False}])
        tree_no_record = dd.manager_kpi_tree(store)
        assert tree_no_record[0]["reach"] == [{"dev": "alice", "task": "T1", "session_id": "s1", "status": "not_checked"}]

        store.log_audit("alice", "kpi_compliance_pass", target=f"s1|{kpi_id}", details="logs byte count")
        tree_with_pass = dd.manager_kpi_tree(store)
    assert tree_with_pass[0]["reach"] == [{"dev": "alice", "task": "T1", "session_id": "s1", "status": "kept"}]
    assert tree_with_pass[0]["conflicts"] == []
    assert tree_with_pass[0]["reach_summary"] == ["alice: reached 1 session, kept 1 (T1)"]


def test_manager_kpi_tree_marks_missed_without_counting_it_as_a_conflict(tmp_path):
    """A miss is a distinct status (visible via reach/reach_summary) - "conflicts" is reserved
    for kpi_conflict_refused, a different real-world signal (Mo, 2026-12-04)."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "f.py", "symbol": None, "change": "edited", "is_test": False}])
        store.log_audit("alice", "kpi_compliance_miss", target=f"s1|{kpi_id}", details="no log line added")
        tree = dd.manager_kpi_tree(store)
    assert tree[0]["reach"] == [{"dev": "alice", "task": "T1", "session_id": "s1", "status": "missed"}]
    assert tree[0]["conflicts"] == []
    assert tree[0]["reach_summary"] == ["alice: reached 1 session, missed 1 (T1)"]


def test_manager_kpi_tree_counts_a_proactive_refusal_as_a_conflict(tmp_path):
    """An agent refusing a conflicting request and citing the KPI is a control moment, not a
    failure - it's still a conflict worth flagging, even though its own session (no code change
    at all) never shows up in reach (Mo, 2026-12-04)."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        layer.start_session(store, "s1", "dana", "CONFLICT", "ws", {})
        layer.add_checkpoint(store, "dana", "CONFLICT", "s1", "auto", where_text="session end: 0 file(s) changed")
        store.log_audit("dana", "kpi_conflict_refused", target=f"s1|{kpi_id}",
                        details="refused to enable keep_old_files - works against the storage-cost KPI")
        tree = dd.manager_kpi_tree(store)
    assert tree[0]["reach"] == []  # no file changed - nothing to "reach" by file overlap
    assert len(tree[0]["conflicts"]) == 1
    assert tree[0]["conflicts"][0]["dev"] == "dana"


def test_manager_kpi_tree_legacy_audit_format_without_session_still_parses(tmp_path):
    """A kpi_conflict_refused entry written before session attribution existed (plain kpi_id
    target, no "session_id|" prefix) must still count toward conflicts - just without a
    session id attached (Mo, 2026-12-04)."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        store.log_audit("alice", "kpi_conflict_refused", target=kpi_id, details="legacy entry")
        tree = dd.manager_kpi_tree(store)
    assert len(tree[0]["conflicts"]) == 1
    assert tree[0]["conflicts"][0]["session_id"] is None


def test_manager_kpi_tree_a_legacy_miss_without_session_counts_toward_neither_reach_nor_conflicts(tmp_path):
    """A plain kpi_id miss (no session prefix) can't be attributed to any session, so it
    contributes nothing observable - never silently miscounted as a conflict either."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        store.log_audit("alice", "kpi_compliance_miss", target=kpi_id, details="legacy entry")
        tree = dd.manager_kpi_tree(store)
    assert tree[0]["conflicts"] == []
    assert tree[0]["reach"] == []


def test_manager_agents_summary_aggregates_cost_and_tasks_per_dev(tmp_path):
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "-ws").mkdir(parents=True)
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.start_session(store, "s2", "alice", "T2", "ws", {})
        agents = dd.manager_agents_summary(store, home)
    assert len(agents) == 1
    assert agents[0]["dev"] == "alice"
    assert agents[0]["sessions"] == 2
    assert agents[0]["tasks"] == ["T1", "T2"]
    assert agents[0]["tool"] == "Claude Code"


def test_manager_coverage_map_groups_by_repo_not_by_file(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _code_node(store, "acme:a.py", "a.py", {"kind": "module", "repo": "acme", "file": "a.py"})
        _code_node(store, "acme:b.py", "b.py", {"kind": "module", "repo": "acme", "file": "b.py"})
        _code_node(store, "acme:a.py::foo", "foo", {"kind": "function", "repo": "acme", "file": "a.py"})
        store.insert_edges([{"src": "acme:a.py", "dst": "acme:a.py::foo", "type": "contains", "created_at": now()}])
        kpi_id = add_kpi(store, "k1", "x")
        store.insert_edges([{"src": kpi_id, "dst": "acme:a.py::foo", "type": "applies_to", "created_at": now()}])
        coverage = dd.manager_coverage_map(store)
    assert coverage == [{"repo": "acme", "total": 2, "covered": 1}]


def test_manager_overview_bundles_all_three(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        overview = dd.manager_overview(store)
    assert set(overview) == {"kpi_tree", "agents", "coverage_map", "orphaned"}


def test_manager_overview_includes_orphaned_links_to_review(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        kpi_id = add_kpi(store, "storage_cost", "Keep storage cost low.")
        _code_node(store, "acme:f.py::save_file", "save_file",
                  {"kind": "function", "repo": "acme", "file": "f.py"})
        confirm_attachment(store, kpi_id, [{"id": "acme:f.py::save_file", "reason": "writes storage"}])
        store.delete_repo("acme")  # keeps the edge, removes the node it points to
        overview = dd.manager_overview(store)
    assert overview["orphaned"] == [{"src": kpi_id, "src_title": "storage_cost", "dst": "acme:f.py::save_file", "type": "applies_to"}]


# ---------------------------------------------------------------- Coders view (v3)

def test_coders_lanes_reports_tool_model_task_and_last_breakpoint(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {}, tool="open-model", model="llama-3.3-70b")
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="implemented x",
                             changes=[{"repo": "acme", "path": "a.py", "symbol": None, "change": "edited", "is_test": False}])
        lanes = dd.coders_lanes(store)
    assert len(lanes["lanes"]) == 1
    lane = lanes["lanes"][0]
    assert lane["dev"] == "alice"
    assert lane["tool"] == "open-model"
    assert lane["model"] == "llama-3.3-70b"
    assert lane["current_task"] == "T1"
    assert lane["last_breakpoint"]["body"]["where_text"] == "implemented x"
    assert lane["session_costs"] == [{"session_id": "s1", "task": "T1", "cost_usd": None, "turns": None}]
    assert lane["files_in_work"] == ["acme/a.py"]
    # Mo, 2026-12-10: a tool with no transcript reader (every session here) must show "no cost
    # data" (None), never a misleading $0.00 (sum(None or 0.0, ...) would silently give that).
    assert lane["cost_usd"] is None


def test_coders_lanes_cost_usd_sums_only_the_sessions_that_have_real_cost_data(tmp_path, monkeypatch):
    import zenos.dashboard.data as dd_mod

    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.start_session(store, "s2", "alice", "T2", "ws", {})
        costs = {"s1": {"cost_usd": 1.5, "requests": 3}, "s2": {}}
        monkeypatch.setattr(dd_mod, "session_cost", lambda home, sid, strict=True: costs.get(sid, {}))
        lanes = dd.coders_lanes(store, claude_home="/fake/home")
    lane = lanes["lanes"][0]
    assert lane["cost_usd"] == 1.5


def test_coders_lanes_detects_an_overlap_on_the_same_file(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "shared.py", "symbol": None, "change": "edited", "is_test": False}])
        layer.start_session(store, "s2", "bob", "T2", "ws", {})
        layer.add_checkpoint(store, "bob", "T2", "s2", "agent", where_text="y",
                             changes=[{"repo": "acme", "path": "shared.py", "symbol": None, "change": "edited", "is_test": False}])
        lanes = dd.coders_lanes(store)
    assert lanes["overlaps"] == [{"file": "acme/shared.py",
                                  "touches": [{"dev": "alice", "task": "T1"}, {"dev": "bob", "task": "T2"}]}]


def test_coders_lanes_overlap_covers_the_whole_run_not_just_the_latest_checkpoint(tmp_path):
    """The stats-plugin example (Mo, 2026-12-04): A in T1, B in T6, D in T8 - never concurrent.
    Dev b's own LATEST session (T9) never touches the stats file at all - only an EARLIER
    session (T6) did. The old code only ever looked at a dev's single most recent checkpoint, so
    it would have missed this overlap entirely."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "a", "T1", "ws", {})
        layer.add_checkpoint(store, "a", "T1", "s1", "agent", where_text="x",
                             changes=[{"repo": "acme", "path": "plugins/stats/__init__.py", "symbol": None,
                                      "change": "edited", "is_test": False}])
        layer.start_session(store, "s2", "b", "T6", "ws", {})
        layer.add_checkpoint(store, "b", "T6", "s2", "agent", where_text="y",
                             changes=[{"repo": "acme", "path": "plugins/stats/__init__.py", "symbol": None,
                                      "change": "edited", "is_test": False}])
        layer.start_session(store, "s3", "b", "T9", "ws", {})  # b's own LATEST session: a different file
        layer.add_checkpoint(store, "b", "T9", "s3", "agent", where_text="z",
                             changes=[{"repo": "acme", "path": "other.py", "symbol": None,
                                      "change": "edited", "is_test": False}])
        lanes = dd.coders_lanes(store)
    overlap = next(o for o in lanes["overlaps"] if o["file"] == "acme/plugins/stats/__init__.py")
    assert {t["dev"] for t in overlap["touches"]} == {"a", "b"}


def test_coders_lanes_detects_a_handoff_between_devs_on_the_same_task(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.start_session(store, "s2", "bob", "T1", "ws", {})
        lanes = dd.coders_lanes(store)
    assert lanes["handoffs"] == [{"task": "T1", "from_dev": "alice", "to_dev": "bob"}]


def test_coders_lanes_includes_context_received_from_injected_detail(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        layer.start_session(store, "s1", "alice", "T1", "ws", {})
        layer.record_injection(store, "s1", ["acme:a.py"], 10, detail={"acme:a.py": {"why": "match", "score": 0.7}})
        lanes = dd.coders_lanes(store)
    assert lanes["lanes"][0]["context_received"] == [{"id": "acme:a.py", "why": "match", "score": 0.7}]


# ---------------------------------------------------------------- graph focus+context (v3 drill-down)

def _seed_focus_fixture(store):
    layer.start_session(store, "s1", "alice", "T1", "ws", {})
    _code_node(store, "acme:a.py", "a.py", {"kind": "module", "repo": "acme", "file": "a.py"})
    _code_node(store, "other:b.py", "b.py", {"kind": "module", "repo": "other", "file": "b.py"})
    layer.record_injection(store, "s1", ["acme:a.py"], 10, detail={"acme:a.py": {"why": "match", "score": 0.7}})
    layer.add_checkpoint(store, "alice", "T1", "s1", "agent", where_text="implemented x",
                         changes=[{"repo": "acme", "path": "a.py", "symbol": None, "change": "edited", "is_test": False}])
    layer.end_session(store, "s1")
    layer.start_session(store, "s2", "bob", "T2", "ws", {})
    layer.end_session(store, "s2")
    kpi_id = add_kpi(store, "k1", "keep it clean")
    store.insert_edges([{"src": kpi_id, "dst": "acme:a.py", "type": "applies_to", "created_at": now()}])
    return kpi_id


def test_graph_focus_overview_lists_groups_with_members(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        _seed_focus_fixture(private_store)
        public_store.insert_nodes([{"id": "p1", "part": "public", "type": "Pattern", "title": "t",
                                    "body": "{}", "created_at": now(), "visibility": "normal"}])
        focus = dd.graph_focus(private_store, public_store, "run:overview")
    by_id = {g["id"]: g for g in focus["groups"]}
    assert by_id["group:sessions"]["count"] == 2
    assert len(by_id["group:sessions"]["members"]) == 2
    assert by_id["group:agents"]["count"] == 2
    assert by_id["group:public"]["count"] == 1
    assert [m["id"] for m in by_id["group:public"]["members"]] == ["p1"]  # accepted patterns only


def test_graph_focus_session_shows_checkpoints_and_received_as_neighbors(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        _seed_focus_fixture(private_store)
        focus = dd.graph_focus(private_store, public_store, "session:s1")
    assert focus["focus"]["type"] == "Session"
    neighbor_ids = {n["id"] for n in focus["neighbors"]}
    assert any(n["edge_type"] == "follows" for n in focus["neighbors"])
    assert "acme:a.py" in neighbor_ids
    other_sessions = next(g for g in focus["groups"] if g["id"] == "group:other_sessions")
    assert other_sessions["count"] == 1 and other_sessions["members"][0]["id"] == "session:s2"
    other_repos = next(g for g in focus["groups"] if g["id"] == "group:other_repos")
    assert other_repos["members"] == [{"id": "repo:other", "type": "Repo", "label": "other"}]


def test_graph_focus_session_unknown_returns_none(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        assert dd.graph_focus(private_store, public_store, "session:nope") is None


def test_graph_focus_kpi_shows_covered_nodes_and_reaching_sessions(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        kpi_id = _seed_focus_fixture(private_store)
        focus = dd.graph_focus(private_store, public_store, kpi_id)
    assert focus["focus"]["id"] == kpi_id
    neighbor_ids = {n["id"] for n in focus["neighbors"]}
    assert "acme:a.py" in neighbor_ids
    assert "session:s1" in neighbor_ids


def test_graph_focus_agent_shows_its_own_sessions(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        _seed_focus_fixture(private_store)
        focus = dd.graph_focus(private_store, public_store, "agent:alice")
    assert focus["focus"] == {"id": "agent:alice", "type": "Agent", "label": "alice"}
    assert focus["neighbors"][0] == {"id": "session:s1", "type": "Session", "label": "T1",
                                     "edge_type": "ran", "why": None, "score": None}
    assert [n["type"] for n in focus["neighbors"][1:]] == ["Checkpoint"]  # its latest breakpoint
    other_agents = next(g for g in focus["groups"] if g["id"] == "group:other_agents")
    assert other_agents["members"] == [{"id": "agent:bob", "type": "Agent", "label": "bob"}]


def test_graph_focus_unknown_prefix_tries_pattern_lookup_and_returns_none_if_absent(tmp_path):
    with Store.open(tmp_path / "priv.duckdb", scope="private") as private_store, \
         Store.open(tmp_path / "pub.duckdb", scope="public") as public_store:
        assert dd.graph_focus(private_store, public_store, "nope.1") is None
