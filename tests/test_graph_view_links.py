"""The main graph view connects what it shows (Mo, 2026-12-27: documents were an island of their
own sections, and public patterns loose dots titled only by their contributor).

- One node per document, not per section; the same file name in two repos is two documents.
- A document is linked to the code it names (a function, a file, a module path with dots) and to
  the documents it names (an include); plain words never make a link.
- Documents and drawn code files are linked to their subject areas.
- A public pattern is drawn only where it connects to our work, labelled by its problem.
"""
import json

from zenos.dashboard.data import knowledge_graph
from zenos.link import doc_mentions
from zenos.store.schema import Store


def node(node_id, node_type, title="", body=None, card=None, part="private", source="import"):
    return {"id": node_id, "part": part, "type": node_type, "title": title, "body": json.dumps(body or {}),
            "card": json.dumps(card) if card else None, "source": source}


def section(doc, n, text, areas=("api/http",)):
    repo, file = doc.split(":", 1)
    return node(f"{doc}#{n}", "Document", f"{file} {n}", {"file": file, "section": n, "text": text},
                {"areas": list(areas)})


def graph(tmp_path):
    store = Store.open(tmp_path / "g.duckdb", scope="private")
    store.insert_nodes([
        node("shop:shop/pricing/rules.py", "CodeEntity", "rules.py", card={"areas": ["math/numeric"]}),
        node("shop:shop/pricing/rules.py::apply_discount", "CodeEntity", "apply_discount",
             card={"areas": ["math/numeric"]}),
        node("shop:shop/orders.py", "CodeEntity", "orders.py", card={"areas": ["database/orm"]}),
        node("shop:shop/orders.py::count", "CodeEntity", "count"),  # a plain word: never a link
        section("shop:docs/discounts.rst", 0, "Discounts are applied by apply_discount; see shop.pricing.rules."),
        section("shop:docs/discounts.rst", 1, "Each order keeps a count of its lines.", ("math/numeric",)),
        section("shop:docs/index.rst", 0, ".. include:: discounts.rst"),
        section("shop:docs/faq.rst", 0, "Questions people ask about records and count.", ("database/orm",)),
        section("shop:README.md", 0, "The shop."),
        section("admin:README.md", 0, "The admin."),
    ])
    return store


def test_a_document_names_the_code_and_the_documents_it_uses_and_no_plain_words(tmp_path):
    with graph(tmp_path) as store:
        links = doc_mentions.document_links(store)
    assert [(l["kind"], l["target"]) for l in links["shop:docs/discounts.rst"]] == [
        ("code", "shop:shop/pricing/rules.py")]  # by its function and its module path, not by "count"
    assert [(l["kind"], l["target"]) for l in links["shop:docs/index.rst"]] == [
        ("document", "shop:docs/discounts.rst")]
    assert "shop:docs/faq.rst" not in links  # "records" and "count" are words, not names


def test_the_view_shows_one_node_per_document_linked_to_its_code_documents_and_areas(tmp_path):
    with graph(tmp_path) as store:
        shown = knowledge_graph(store)
    nodes = {n["id"]: n for n in shown["nodes"]}
    documents = sorted(i for i, n in nodes.items() if n["type"] == "Document")
    assert documents == ["doc:admin:README.md", "doc:shop:README.md", "doc:shop:docs/discounts.rst",
                         "doc:shop:docs/faq.rst", "doc:shop:docs/index.rst"]  # two READMEs, two documents
    assert "Each order keeps a count" in nodes["doc:shop:docs/discounts.rst"]["detail"]  # its sections inside
    edges = {(e["src"], e["dst"], e["type"]) for e in shown["edges"]}
    assert ("doc:shop:docs/discounts.rst", "file:shop/shop/pricing/rules.py", "names") in edges
    assert ("doc:shop:docs/index.rst", "doc:shop:docs/discounts.rst", "names") in edges
    assert ("doc:shop:docs/faq.rst", "area:database/orm", "about") in edges  # names no code: joins by its area
    assert ("file:shop/shop/pricing/rules.py", "area:math/numeric", "about") in edges
    assert not any(e["type"] == "follows" for e in shown["edges"])  # no chain of sections any more


def test_a_public_pattern_is_drawn_only_where_it_connects_to_our_work_and_by_its_problem(tmp_path):
    with graph(tmp_path) as store:
        pattern = {"problem_kind": "rounding money per line", "mechanism": "round each line, then sum",
                   "contributors": ["someone"]}
        store.insert_nodes([
            node("pattern:loose", "Pattern", "pattern by someone", {"problem_kind": "unrelated"}, part="public",
                 source="public_mirror:x"),
            node("pattern:adopted", "Pattern", "pattern by someone", pattern, part="public", source="public_mirror:x"),
            node("skill:1", "Skill", "rounding", {"text": "From the public graph, accepted by R&D"}),
        ])
        store.insert_edges([{"src": "skill:1", "dst": "pattern:adopted", "type": "imported_from"}])
        shown = knowledge_graph(store)
    patterns = {n["id"]: n for n in shown["nodes"] if n["type"] == "Pattern"}
    assert list(patterns) == ["pattern:adopted"]
    assert patterns["pattern:adopted"]["label"] == "rounding money per line"
    assert "What worked: round each line, then sum" in patterns["pattern:adopted"]["detail"]
    assert ("skill:1", "pattern:adopted", "imported_from") in {(e["src"], e["dst"], e["type"]) for e in shown["edges"]}
