"""S5/v3 check: a headless browser actually opens the rebuilt (Manager/Coders/R&D) dashboard and
every view renders with data - not just that the API endpoints return JSON (test_connect_server.py
already covers that), but that the page's own JS fetches and paints it. For each view this
compares the page's own rendered DOM count against the same server's own API response, fetched
independently through the Flask test client against the identical in-memory store - so a view
that silently renders empty while its own API call returns real data fails the test, not just a
view that errors.

Self-contained (seeds its own private AND public store in tmp_path) - no dependency on gitignored
build output, so it runs the same in a fresh checkout or CI.

One screenshot per view (Manager, Coders, R&D) plus the two drill-downs (full graph, a session)
is saved to var/screens/ (created if missing).
"""
import json
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from zenos.connect.server import create_app
from zenos.manage.kpi import add_kpi
from zenos.recommend.scope import _embed_model
from zenos.store.schema import Store, now
from zenos.work import layer

playwright_sync_api = pytest.importorskip("playwright.sync_api")

SCREEN_DIR = Path(__file__).resolve().parent.parent / "var" / "screens"


def _public_pattern(id_, type_, title, repo, card, text_for_embedding):
    vec = _embed_model().encode([text_for_embedding], normalize_embeddings=True)[0].tolist()
    return {"id": id_, "part": "public", "type": type_, "title": title,
            "body": json.dumps({"repo": repo}), "card": json.dumps(card), "embedding": vec,
            "created_at": now(), "visibility": "normal"}


def _c1_pattern(id_, mechanism, areas, outcome="resolved", source_kind="real_pr",
               problem_kind="bug: fix", task_type="bug: python", change_kind="local change",
               approach="read -> edit -> run_tests"):
    vec = _embed_model().encode([mechanism], normalize_embeddings=True)[0].tolist()
    body = {"problem_kind": problem_kind, "mechanism": mechanism, "approach": approach,
           "areas": areas, "outcome": outcome, "source_kind": source_kind, "status": "accepted",
           "task_type": task_type, "change_kind": change_kind, "contributors": ["alice"],
           "version_history": [{"hash": "x"}]}
    return {"id": id_, "part": "public", "type": "Pattern", "title": id_, "body": json.dumps(body),
           "embedding": vec, "created_at": now(), "visibility": "normal"}


def _seed_public(public_store):
    public_store.insert_nodes([
        _public_pattern("other__x.1", "PR", "Fix bucket deletion bug", "other/x",
                        {"intent": "bug", "areas": ["storage"], "concepts": ["bucket deletion"], "symbols": []},
                        "fix attachment storage cleanup bug deleting orphaned bucket files"),
        {"id": "path:other__x.1:run1", "part": "public", "type": "Path", "title": "run1",
         "body": json.dumps({"resolved": True, "step_kinds": ["explore", "read", "edit", "run"]}),
         "created_at": now(), "visibility": "normal"},
        {"id": "other:tests/test_x.py", "part": "public", "type": "CodeEntity", "title": "test_x.py",
         "body": json.dumps({"repo": "other"}), "created_at": now(), "visibility": "normal"},
    ])
    public_store.insert_edges([
        {"src": "other__x.1", "dst": "path:other__x.1:run1", "type": "task_run", "created_at": now()},
        {"src": "other__x.1", "dst": "other:tests/test_x.py", "type": "tests", "created_at": now()},
    ])


# Mo, 2026-12-17: a real C1 Pattern, mirrored into the PRIVATE store as a part='public' row -
# zenos.recommend.scope's own "same approach elsewhere"/filter/search functions all read
# locally-mirrored Pattern nodes from whatever store they're GIVEN (the established convention
# rank_public_patterns already set: a private-scope store legitimately holds part='public' rows,
# simulating what zenos.share.pull_public_patterns.sync_public_patterns would have already
# copied in - this is NOT the same file as public_store, which only holds the pre-C1 Task/PR/
# Path data this smoke test's own _seed_public already seeds). Used as both problem_kind (what
# "same approach elsewhere" matches on) and mechanism (what search matches on); it is an exact
# match to _seed_private's own Checkpoint where_text+changed text (_company_work_texts joins
# them with a space) - guarantees a real cosine of 1.0 under the real embed model, not an
# approximate "should be close enough" guess.
C1_PATTERN_MECHANISM = ("fix attachment storage cleanup bug deleting orphaned bucket files "
                       "added cleanup_orphaned_files")


def _seed_private(private_store):
    layer.start_session(private_store, "s1", "alice", "T1", "/ws/alice", {"acme": "abc"})
    private_store.insert_nodes([
        {"id": "acme:pkg/billing.py", "part": "private", "type": "CodeEntity", "title": "billing.py",
         "body": json.dumps({"kind": "module", "repo": "acme", "file": "pkg/billing.py"}),
         "created_at": now(), "visibility": "normal"},
    ])
    layer.record_injection(
        private_store, "s1", ["acme:pkg/billing.py"], 50,
        detail={"acme:pkg/billing.py": {"why": "shared terms: billing", "score": 0.82}})
    layer.add_checkpoint(
        private_store, "alice", "T1", "s1", "agent",
        "fix attachment storage cleanup bug deleting orphaned bucket files",
        "added cleanup_orphaned_files", "tests touched: pkg/test_billing.py", "",
        [{"repo": "acme", "path": "pkg/billing.py", "change": "modified", "symbol": "cleanup_orphaned_files"}])
    layer.end_session(private_store, "s1")

    # a second agent sharing the same file (overlap) and continuing the same task (handoff)
    layer.start_session(private_store, "s2", "bob", "T1", "/ws/bob", {"acme": "abc"})
    layer.add_checkpoint(
        private_store, "bob", "T1", "s2", "agent", "continued the cleanup",
        "modified cleanup_orphaned_files", "", "",
        [{"repo": "acme", "path": "pkg/billing.py", "change": "modified", "symbol": "cleanup_orphaned_files"}])
    layer.end_session(private_store, "s2")

    kpi_id = add_kpi(private_store, "storage_cost", "Keep attachment storage cost low and logged.")
    private_store.insert_edges([{"src": kpi_id, "dst": "acme:pkg/billing.py", "type": "applies_to",
                                "why": "test seed", "source": "test", "created_at": now()}])
    private_store.log_audit("bob", "kpi_compliance_miss", target=f"s2|{kpi_id}", details="no log line added")

    from zenos.manage import rd_patterns as rd

    # a stale experiment, superseded before the live one is saved - the R&D view hides it by
    # default behind a "history" toggle (Mo, 2026-12-05)
    rd.save_experiment(private_store, {"name": "Stale idea", "idea": "i", "how_to_test": "h",
                                       "risk": "r", "evidence": []})
    rd.supersede_proposed_experiments(private_store)

    card = {"name": "Retry orphaned bucket cleanup", "idea": "Retry the cleanup once before failing.",
            "how_to_test": "Compare failure rate before/after on the same cases.",
            "risk": "Could mask a real underlying bug.",
            "evidence": [{"id": "other__x.1", "score": 0.61, "reason": "shared terms: bucket, attachment",
                         "paths": ["path:p1"], "tests": []}]}
    rd.save_experiment(private_store, card)

    private_store.insert_nodes([_c1_pattern("pattern:cleanup1", C1_PATTERN_MECHANISM, ["file io/paths"],
                                             problem_kind=C1_PATTERN_MECHANISM)])


@pytest.fixture
def dashboard(tmp_path):
    private_path = tmp_path / "store.duckdb"
    public_path = tmp_path / "pub.duckdb"
    private_store = Store.open(private_path, scope="private")
    public_store = Store.open(public_path, scope="public")
    _seed_private(private_store)
    _seed_public(public_store)
    public_store.close()
    public_store = Store.open(public_path, scope="public", read_only=True)
    config = {"org": "acme", "repos": {"acme": "."}, "private": str(private_path), "public": str(public_path),
              "savings_baseline_usd": 0.5}
    app = create_app(config, private_store, public_store)

    server = make_server("127.0.0.1", 0, app)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", app
    finally:
        server.shutdown()
        thread.join(timeout=5)
        private_store.close()
        public_store.close()


def test_every_view_renders_real_data_not_empty(dashboard):
    from playwright.sync_api import sync_playwright

    url, app = dashboard
    client = app.test_client()
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    shots = {}

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.goto(url + "/classic/")
        page.wait_for_function("document.querySelectorAll('#run-pick option').length > 0")

        # ---------------- Manager view (default)
        manager = client.get("/api/runs/current/manager").get_json()
        assert len(manager["kpi_tree"]) > 0 and len(manager["agents"]) > 0 and len(manager["coverage_map"]) > 0
        page.wait_for_function("document.querySelectorAll('.kpi-card').length > 0")
        assert page.locator(".kpi-card").count() == len(manager["kpi_tree"])
        assert page.locator("#mgr-agents-table tbody tr").count() == len(manager["agents"])
        assert page.locator("#mgr-coverage-table tbody tr").count() == len(manager["coverage_map"])
        assert "missed" in page.text_content("#mgr-kpi-tree")  # the seeded compliance miss
        savings = client.get("/api/runs/current/savings").get_json()
        assert len(savings["sessions"]) > 0
        page.wait_for_function("document.querySelectorAll('#mgr-savings-content tbody tr').length > 0")
        assert page.locator("#mgr-savings-content tbody tr").count() == len(savings["sessions"])
        assert "not a measured saving" in page.text_content("#mgr-savings-content")
        shots["manager"] = SCREEN_DIR / "v3_manager.png"
        page.screenshot(path=str(shots["manager"]), full_page=True)

        # ---------------- Coders view
        page.click("button[data-view='coders']")
        coders = client.get("/api/runs/current/coders").get_json()
        assert len(coders["lanes"]) > 0 and len(coders["overlaps"]) > 0 and len(coders["handoffs"]) > 0
        page.wait_for_function("document.querySelectorAll('.lane').length > 0")
        assert page.locator(".lane").count() == len(coders["lanes"])
        assert page.locator("#coders-overlaps p").count() == len(coders["overlaps"])
        assert page.locator("#coders-handoffs p").count() == len(coders["handoffs"])
        assert "billing.py" in page.text_content("#coders-overlaps")
        shots["coders"] = SCREEN_DIR / "v3_coders.png"
        page.screenshot(path=str(shots["coders"]), full_page=True)

        # drill into a lane -> agent focus -> click its own session neighbor -> session detail
        page.click(".lane")  # alice's lane sorts first
        page.wait_for_function("!document.getElementById('drilldown-panel').hidden")
        page.wait_for_function("document.querySelectorAll('#dd-graph-svg [data-focus-id]').length > 0")
        agent_focus = client.get("/api/runs/current/graph/focus?node=agent:alice").get_json()
        assert len(agent_focus["neighbors"]) > 0
        assert page.locator("#dd-graph-svg [data-focus-id]").count() == len(agent_focus["neighbors"])
        page.click("#dd-graph-svg [data-focus-id^='session:']")
        page.wait_for_function("document.querySelectorAll('#drilldown-content .reco').length > 0")
        detail = client.get("/api/runs/current/session/s1").get_json()
        assert page.locator("#drilldown-content .reco").count() == len(detail["recommended_context"])
        shots["session_drilldown"] = SCREEN_DIR / "v3_session_drilldown.png"
        page.locator("#drilldown-panel").screenshot(path=str(shots["session_drilldown"]))
        page.click("#drilldown-close")

        # ---------------- full graph drill-down (focus + context overview, from the header)
        page.click("#open-graph-btn")
        overview = client.get("/api/runs/current/graph/focus").get_json()
        assert len(overview["groups"]) > 0
        # "length > 0" alone can spuriously pass on the STALE 3-group session-focus render still
        # in the DOM before this click's own fetch resolves and replaces it - wait for the title
        # to actually say "Overview" first, a real race Mo's own Python 3.10 run caught
        # (2026-12-04): Python 3.13 happened to be fast enough locally to never expose it.
        page.wait_for_function("document.querySelector('#drilldown-content h3').textContent.includes('Overview')")
        page.wait_for_function("document.querySelectorAll('#dd-graph-svg [data-group-id]').length > 0")
        assert page.locator("#dd-graph-svg [data-group-id]").count() == len(overview["groups"])
        shots["graph_drilldown"] = SCREEN_DIR / "v3_graph_drilldown.png"
        page.locator("#drilldown-panel").screenshot(path=str(shots["graph_drilldown"]))
        page.click("#drilldown-close")

        # ---------------- R&D view (a stored experiment, read back free - never regenerated)
        page.click("button[data-view='rd']")
        page.wait_for_function("document.querySelectorAll('.experiment-card').length > 0", timeout=30_000)
        experiments = client.get("/api/runs/current/rd/experiments").get_json()["experiments"]
        assert len(experiments) == 2  # one live, one superseded
        live = [e for e in experiments if e["status"] != "superseded"]
        # the superseded one is hidden by default behind the history toggle (Mo, 2026-12-05)
        assert page.locator(".experiment-card").count() == len(live)
        assert "Stale idea" not in page.text_content("#rd-experiments-list")
        assert "Retry orphaned bucket cleanup" in page.text_content("#rd-experiments-list")
        page.click("#rd-history-toggle")
        page.wait_for_function("document.querySelectorAll('.experiment-card').length > 1")
        assert "Stale idea" in page.text_content("#rd-experiments-list")
        page.click("#rd-history-toggle")  # hide it again for the rest of this check
        page.wait_for_function("document.querySelectorAll('.experiment-card').length === 1")
        page.click(".experiment-card .head")  # expand to reveal evidence/actions
        page.wait_for_function("!document.querySelector('.experiment-card .exp-body').hidden")
        assert "attachment" in page.text_content("#rd-experiments-list")
        shots["rd"] = SCREEN_DIR / "v3_rd.png"
        page.screenshot(path=str(shots["rd"]), full_page=True)

        # ---------------- C1 pattern features (Mo, 2026-12-17): same approach, filter, search
        page.wait_for_function("document.querySelectorAll('#rd-same-approach-list .pattern-card').length > 0")
        same_approach = client.get("/api/runs/current/rd/same_approach").get_json()["patterns"]
        assert len(same_approach) > 0
        assert page.locator("#rd-same-approach-list .pattern-card").count() == len(same_approach)
        assert "orphaned bucket files" in page.text_content("#rd-same-approach-list")

        page.click("#rd-filter-chips .chip[data-facet='task_type']")
        page.fill("#rd-filter-value", "bug: python")
        page.click("#rd-filter-apply")
        page.wait_for_function("document.querySelectorAll('#rd-filter-results .pattern-card').length > 0")
        filtered = client.get("/api/runs/current/rd/filter?facet=task_type&value=" +
                              "bug%3A%20python").get_json()["pattern_ids"]
        assert page.locator("#rd-filter-results .pattern-card").count() == len(filtered)
        assert "pattern:cleanup1" in page.text_content("#rd-filter-results")

        page.fill("#rd-search-box", "fix attachment storage cleanup bug")
        page.click("#rd-search-btn")
        page.wait_for_function("document.querySelectorAll('#rd-search-results .pattern-card').length > 0")
        assert "orphaned bucket files" in page.text_content("#rd-search-results")
        shots["rd_patterns"] = SCREEN_DIR / "v3_rd_patterns.png"
        page.screenshot(path=str(shots["rd_patterns"]), full_page=True)

        # accept the experiment and confirm it lands in the audit trail
        page.click(".experiment-card .actions button >> nth=1")  # Accept
        page.wait_for_function(
            "fetch('/api/audit').then(r=>r.json()).then(d=>window.__audit=d.entries)"
        )
        page.wait_for_timeout(300)
        audit = client.get("/api/audit").get_json()["entries"]
        assert any(e["action"] == "experiment_accepted" for e in audit)

        browser.close()

    for name, path in shots.items():
        assert path.exists(), f"{name} screenshot was not written to {path}"
    print("\nScreenshots:")
    for name, path in shots.items():
        print(f"  {name}: {path}")


def test_sharing_says_others_and_the_page_has_no_text_box_for_a_goal_or_a_skill():
    """Mo, 2026-12-27: sharing is with "others", not "companies"; one-line fields, no text boxes."""
    from pathlib import Path
    static = Path(__file__).resolve().parents[1] / "zenos" / "dashboard" / "static"
    page = (static / "index.html").read_text()
    assert "compan" not in page.lower() and "For others, only with your yes" in page
    assert '<input id="goal-text" type="text"' in page and 'id="learn-by" type="text"' in page
    for tab in ("skills", "publish", "rd"):
        assert f'id="tab-{tab}"' in page and f'data-tab="{tab}"' in page
    assert "textarea" not in (static / "app.js").read_text().split("function learnCard")[1].split("function loadLearn")[0]


def test_the_skills_tab_offers_the_companys_choice_and_lists_what_agents_are_told():
    """Mo, 2026-12-28: tested skills are added on their own or approved first; any can be removed."""
    from pathlib import Path
    static = Path(__file__).resolve().parents[1] / "zenos" / "dashboard" / "static"
    page, script = (static / "index.html").read_text(), (static / "app.js").read_text()
    assert page.count('name="skill-setting"') == 2 and 'id="skills-list"' in page and 'id="learn-list"' in page
    assert "/api/learn/skills" in script and "/api/learn/remove" in script and "/api/learn/setting" in script
    assert "textarea" not in script.split("function skillCard")[1].split("function loadSkills")[0]
