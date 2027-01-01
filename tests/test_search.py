import json

from zenos.recommend.search import build_index, is_release_note, mentions, query_terms, search
from zenos.store.schema import Store, now


def _node(id_, title, body, kind="CodeEntity", part="private", card=None):
    row = {"id": id_, "part": part, "type": kind, "title": title,
           "body": json.dumps(body), "created_at": now(), "visibility": "normal"}
    if card is not None:
        row["card"] = json.dumps(card)
    return row


# ---------------------------------------------------------------- textutil-level helpers
def test_query_terms_drops_stopwords_and_short_words():
    terms = query_terms("fix the invoice rounding bug on it")
    assert "invoice" in terms and "rounding" in terms
    assert "the" not in terms and "on" not in terms and "it" not in terms


def test_mentions_finds_dotted_names_and_quoted_identifiers():
    found = mentions("update `compute_total` in acme.core.resource please")
    assert "compute_total" in found
    assert "acme.core.resource" in found


def test_is_release_note_matches_changelog_path_and_version_title():
    assert is_release_note("acme/CHANGELOG.rst", "")
    assert is_release_note("", "1.2.0")
    assert not is_release_note("acme/core/resource.py", "resource")


# ---------------------------------------------------------------- rare-word (idf) weighting
def test_rare_word_outranks_common_word(tmp_path):
    """A term that appears in only one file should score far higher than one that appears in
    every file - idf^2 weighting, not plain word-overlap counting."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:a.py", "a.py", {"kind": "module", "repo": "acme", "file": "a.py",
                                          "doc": "handles widget rotation common common common"}),
            _node("acme:b.py", "b.py", {"kind": "module", "repo": "acme", "file": "b.py",
                                          "doc": "common common common"}),
            _node("acme:c.py", "c.py", {"kind": "module", "repo": "acme", "file": "c.py",
                                          "doc": "common common common"}),
        ])
        index = build_index(store)
        hits, terms = search(index, "widget rotation common")
    ordered_ids = [h["id"] for h in hits]
    assert ordered_ids[0] == "acme:a.py"  # the rare terms (widget/rotation) win over "common"


# ---------------------------------------------------------------- exact names / module paths / endpoints
def test_exact_function_name_mention_is_anchored(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/billing.py", "pkg/billing.py",
                  {"kind": "module", "repo": "acme", "file": "pkg/billing.py", "doc": "billing module"}),
            _node("acme:pkg/billing.py::compute_total", "compute_total",
                  {"kind": "function", "repo": "acme", "file": "pkg/billing.py",
                   "signature": "def compute_total(items)", "doc": "sums line items"}),
        ])
        index = build_index(store)
        hits, _ = search(index, "please fix compute_total")
    hit_by_id = {h["id"]: h for h in hits}
    assert hit_by_id["acme:pkg/billing.py::compute_total"].get("note") == "named in the request"


def test_endpoint_literal_mention_is_anchored(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/views.py::list_items", "list_items",
                  {"kind": "function", "repo": "acme", "file": "pkg/views.py",
                   "signature": "def list_items()", "doc": "lists items", "literals": ["/items"]}),
            _node("acme:pkg/other.py::unrelated", "unrelated",
                  {"kind": "function", "repo": "acme", "file": "pkg/other.py",
                   "signature": "def unrelated()", "doc": "something else"}),
        ])
        index = build_index(store)
        hits, _ = search(index, "what calls /items")
    hit_by_id = {h["id"]: h for h in hits}
    assert "acme:pkg/views.py::list_items" in hit_by_id
    assert hit_by_id["acme:pkg/views.py::list_items"]["note"] == "named in the request"


# ---------------------------------------------------------------- missing module -> its package
def test_dotted_mention_of_missing_module_falls_back_to_package_and_sibling(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:pkg/__init__.py", "pkg", {"kind": "module", "repo": "acme", "file": "pkg/__init__.py", "doc": ""}),
            _node("acme:pkg/existing.py", "existing",
                  {"kind": "module", "repo": "acme", "file": "pkg/existing.py", "doc": "an existing sibling module"}),
        ])
        index = build_index(store)
        hits, _ = search(index, "add pkg.new_module for exports")
    hit_by_id = {h["id"]: h for h in hits}
    assert hit_by_id["acme:pkg/__init__.py"]["note"].startswith("package for new")
    assert hit_by_id["acme:pkg/existing.py"]["note"] == "next to pkg.new_module"


# ---------------------------------------------------------------- README words -> central modules
def _acme_store(store):
    store.insert_nodes([
        _node("acme:core.py", "core", {"kind": "module", "repo": "acme", "file": "core.py", "doc": "core engine"}),
        _node("acme:helper.py", "helper", {"kind": "module", "repo": "acme", "file": "helper.py", "doc": "a helper"}),
        _node("acme:README.md#0", "Zoogabonga", {"repo": "acme", "file": "README.md", "section": "Zoogabonga",
                                                   "text": "Zoogabonga is acme's engine for widgets."},
              kind="Document"),
    ])
    store.insert_edges([
        {"src": "acme:helper.py", "dst": "core", "type": "imports", "created_at": now()},
    ])


def test_central_modules_computed_from_cross_file_import_fan_in(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _acme_store(store)
        index = build_index(store)
    assert "acme" in index.central_modules
    assert "acme:core.py" in index.central_modules["acme"]


def test_central_modules_also_counts_an_already_resolved_import_edge(tmp_path):
    """Mo, 2026-12-09: ts_code.import_repo_js's own import edges resolve to a real file node id
    directly where possible (unlike import_repo's Python ones, always a bare dotted module-name
    string needing _resolve_import's own qual_by_repo lookup) - _central_modules needs to try the
    edge's dst as an already-resolved id first, or every TS import edge's fan-in is silently
    dropped (qual_by_repo is never populated for a TS module - it has no "qualname" at all)."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:core.ts", "core.ts", {"kind": "module", "repo": "acme", "file": "core.ts"}),
            _node("acme:user.ts", "user.ts", {"kind": "module", "repo": "acme", "file": "user.ts"}),
        ])
        store.insert_edges([
            {"src": "acme:user.ts", "dst": "acme:core.ts", "type": "imports", "created_at": now()},
        ])
        index = build_index(store)
    assert "acme" in index.central_modules
    assert "acme:core.ts" in index.central_modules["acme"]


def test_distinctive_readme_word_alone_anchors_the_central_module(tmp_path):
    """A single "distinctive" README/package word (no exact repo-name mention, no other term
    overlap at all) still anchors the repo's central module - this is the case that matters most
    in practice: a prompt that names a thing the README calls out ("the client", "the engine")
    with no other hint about which file to touch. Confirmed against the real benchmark (the
    Acme 12-task side-by-side in S3's report): orggraph finds acme-http.py's client.py this way
    for several tasks, via the word "client" alone - an earlier, stricter pass here that required
    an exact repo-name mention broke exactly this case."""
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _acme_store(store)
        index = build_index(store)
        hits, _ = search(index, "please update zoogabonga")
    hit_by_id = {h["id"]: h for h in hits}
    assert hit_by_id["acme:core.py"]["note"] == "main module of acme"


def test_exact_repo_name_mention_anchors_its_central_module(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        _acme_store(store)
        index = build_index(store)
        hits, _ = search(index, "please look at acme")
    hit_by_id = {h["id"]: h for h in hits}
    assert hit_by_id["acme:core.py"]["note"] == "main module of acme"


# ---------------------------------------------------------------- changelog ranked low
def test_changelog_section_is_demoted_relative_to_a_regular_doc(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        store.insert_nodes([
            _node("acme:CHANGELOG.rst#0", "1.2.0", {"repo": "acme", "file": "CHANGELOG.rst", "section": "1.2.0",
                                                       "text": "widget rotation fixed"},
                  kind="Document"),
            _node("acme:docs/widgets.rst#0", "Widgets", {"repo": "acme", "file": "docs/widgets.rst",
                                                            "section": "Widgets", "text": "widget rotation explained"},
                  kind="Document"),
            _node("acme:docs/other.rst#0", "Other", {"repo": "acme", "file": "docs/other.rst",
                                                        "section": "Other", "text": "unrelated content"},
                  kind="Document"),
        ])
        index = build_index(store)
        hits, _ = search(index, "widget rotation")
    hit_by_id = {h["id"]: h for h in hits}
    assert hit_by_id["acme:docs/widgets.rst#0"]["score"] > hit_by_id["acme:CHANGELOG.rst#0"]["score"]
