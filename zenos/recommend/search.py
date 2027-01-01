"""zenos.recommend.search - the rare-word scope-search engine M5's "where to work" ranks with.

Ported from orggraph 0.2.0's scope.py: idf^2 x
column-weighted term scoring (rare words count far more than common ones), exact-name/dotted
module-path/endpoint anchors (a dotted mention with no exact node falls back to its package, then
to a sibling module in that package as a template), repo identity words (a repo's own name + its
top-level package names + its README's words) boosting that repo's central (most cross-file
imported) modules, and changelog/release-note sections demoted. orggraph builds this over a
SQLite FTS5 index; this port builds the same scoring in memory over the nodes already in a
zenos private Store (no new dependency, no company-specific logic - works over any company's
file/class/function/method CodeEntity and Document-section nodes).

Card-embedding similarity is NOT part of this module - zenos.recommend.scope adds it as a
separate, later signal (orggraph has no embeddings at all).
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict

from zenos.recommend.textutil import STOPWORDS, normalize_route, words_of

KIND_WEIGHT = {"class": 1.15, "function": 1.1, "method": 1.0, "module": 0.85, "section": 0.8}
COLUMN_WEIGHT = {"name": 3.0, "literals": 2.0, "path": 1.2, "body": 1.0}
SEARCH_LIMIT = 80

RELEASE_FILE = re.compile(r"(^|/)(changelog|changes|history|news|release[-_ ]?notes?)[^/]*$", re.I)
VERSION_TITLE = re.compile(r"^v?\d+\.\d+")
README_FILE = re.compile(r"(^|/)readme[^/]*$", re.I)

MENTION = re.compile(
    r"``([^`]{2,80})``|`([^`]{2,80})`"
    r"|(?<![\w.])(/[A-Za-z_{(<][\w{}()<>.\-/*]*)"
    r"|\b([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)+)\b"
    r"|\b([A-Za-z_]+[a-z0-9]*_[A-Za-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]+|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]+)\b"
)


def query_terms(text: str) -> list:
    terms = []
    for word in words_of(text):
        if len(word) < 3 or word in STOPWORDS or word.isdigit():
            continue
        if word not in terms:
            terms.append(word)
    return terms[:40]


def mentions(text: str) -> list:
    """Explicit names in a prompt: `quoted`, paths, dotted names, snake_case and CamelCase identifiers."""
    out = []
    text = re.sub(r"(?<![/\w])<[\w\-]+>|(?<![/\w])\{[\w\-]+\}", " ", text or "")
    for match in MENTION.finditer(text or ""):
        value = next(g for g in match.groups() if g)
        value = value.strip().strip(".,;:()[]{}\"'")
        for part in re.split(r"\s+", value):
            part = part.split("(")[0].strip(".,;:")
            if len(part) >= 3 and part not in out:
                out.append(part)
    return out


def is_release_note(path: str, name: str, kind: str = None) -> bool:
    """What the document's label says (the user's AI) when it has one; else the usual names of
    release-note files and version headings."""
    if kind:
        return kind == "release notes"
    return bool(RELEASE_FILE.search(path or "") or VERSION_TITLE.match(name or ""))


def _dotted(path: str, package_dirs: set) -> str:
    """dir/file.py -> dir.file - the real Python dotted import path (no repo prefix), same
    algorithm as zenos.build.code._module_dotted (ported from orggraph build.py's module_name()):
    walk up from the file while each containing folder is itself a package (has its own
    __init__.py among this repo's modules); stop at the first folder that isn't one (e.g. a src/
    layout wrapper, which has no __init__.py of its own)."""
    parts = path[:-3].split("/") if path.endswith(".py") else path.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    folders = path.split("/")[:-1]
    start = len(folders)
    while start > 0 and "/".join(folders[:start]) in package_dirs:
        start -= 1
    tail = parts[start:]
    return ".".join(tail) if tail else (parts[-1] if parts else "")


def _is_test_path(path: str) -> bool:
    name = (path or "").rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or "/tests/" in f"/{path}"


class Index:
    """In-memory search index over one private Store's CodeEntity + Document nodes."""

    def __init__(self, nodes: list):
        self.nodes = nodes
        self.by_id = {n["id"]: n for n in nodes}
        self.postings = defaultdict(lambda: defaultdict(set))  # term -> column -> {ids}
        self.name_index = defaultdict(list)                    # exact name -> [ids]
        self.qual_by_repo = defaultdict(dict)                   # repo -> {qualname: id}
        for n in nodes:
            for column, text in (("name", n["name"]), ("path", n["path"]), ("body", n["text"])):
                for word in set(words_of(text)):
                    self.postings[word][column].add(n["id"])
            for literal in n.get("literals") or []:
                for word in set(words_of(literal)):
                    self.postings[word]["literals"].add(n["id"])
            if n["name"]:
                self.name_index[n["name"]].append(n["id"])
            if n["kind"] == "module" and n.get("qualname") is not None:
                self.qual_by_repo[n["repo"]][n["qualname"]] = n["id"]
        self.repo_identities = _repo_identities(nodes)
        self.central_modules = {}  # filled by build_index once import edges are known

    def modules(self):
        return [n for n in self.nodes if n["kind"] == "module"]


def _repo_identities(nodes: list) -> dict:
    """Words that name each repo: its own name, its top-level package names, its README words -
    restricted (per repo) to words no other repo in this same private store also uses."""
    by_repo_pkg, by_repo_readme, repos = defaultdict(set), defaultdict(set), set()
    for n in nodes:
        repos.add(n["repo"])
        if n["kind"] == "section" and README_FILE.search(n["path"] or ""):
            by_repo_readme[n["repo"]] |= set(words_of(n["name"])) | set(words_of(n["text"]))
        if n["kind"] == "module" and n.get("qualname") and "." not in n["qualname"]:
            by_repo_pkg[n["repo"]] |= set(words_of(n["qualname"]))
    identities = {}
    for repo in repos:
        words = set(words_of(repo)) | by_repo_pkg.get(repo, set()) | by_repo_readme.get(repo, set())
        identities[repo] = {w for w in words if len(w) >= 4 and w not in STOPWORDS}
    counts = Counter()
    for words in identities.values():
        counts.update(words)
    return {repo: {w for w in words if counts[w] == 1} for repo, words in identities.items()}


def _resolve_import(qual_by_repo: dict, repo: str, dotted: str):
    """dotted, as recorded by zenos.build.ast_facts.extract_module - an absolute import
    ("acme.core.utils") usually matches a qualname directly; a relative import ("from .core
    import utils" -> "core.utils") is missing its package prefix, so fall back to a unique
    qualname suffix match within the same repo."""
    qmap = qual_by_repo.get(repo, {})
    if dotted in qmap:
        return qmap[dotted]
    suffix = "." + dotted
    matches = [qid for qname, qid in qmap.items() if qname.endswith(suffix)]
    return matches[0] if len(matches) == 1 else None


def _owning_module(node_id: str) -> str:
    """A "calls" edge's dst is already a resolved node id, def-level or module-level - map it up
    to its own file, the same rollup orggraph's finish() query does with "m.path = t.path"."""
    return node_id.split("::", 1)[0]


def _central_modules(index: Index, edges: list) -> dict:
    """{repo: [module_id, ...]} - the modules most imported/called cross-file within their own
    repo, ported from orggraph build.py's finish() fan-in query (imports AND calls - a module's
    main class being instantiated everywhere is usually most of its fan-in, not pure imports)."""
    fan_in = Counter()
    for src, dst, edge_type in edges:
        src_node = index.by_id.get(src)
        if not src_node:
            continue
        if edge_type == "imports":
            # Mo, 2026-12-09: ts_code.import_repo_js's own import edges already resolve to a real
            # file node id where possible (unlike import_repo's own Python ones, always a bare
            # dotted module-name string) - try that first, same fan-in signal either way.
            target = dst if dst in index.by_id else _resolve_import(index.qual_by_repo, src_node["repo"], dst)
        else:
            target = _owning_module(dst)
        if target and target in index.by_id and target != _owning_module(src) \
                and not index.by_id[target]["is_test"]:
            fan_in[target] += 1
    by_repo = defaultdict(list)
    for module_id, _ in fan_in.most_common():
        repo = index.by_id[module_id]["repo"]
        if len(by_repo[repo]) < 4:
            by_repo[repo].append(module_id)
    return dict(by_repo)


def build_index(store, repo: str = None) -> Index:
    """Loads every private CodeEntity (module/class/function/method) and Document (section) node
    into an in-memory Index. repo, if given, restricts to that repo only. Repo-level CodeEntity
    nodes (M8's own attachment coverage, M2's import_repo) are excluded - they are a structural
    "contains" root, not something M5 should ever recommend as a file to work on."""
    where = ("part = 'private' AND type IN ('CodeEntity', 'Document') AND "
             "NOT (type = 'CodeEntity' AND json_extract_string(body, '$.kind') = 'repo')")
    params = []
    if repo:
        where += " AND json_extract_string(body, '$.repo') = ?"
        params.append(repo)
    rows = store.con.execute(f"SELECT id, type, title, body, card FROM nodes WHERE {where}", params).fetchall()
    parsed = [(node_id, node_type, title, json.loads(body_s) if body_s else {},
               json.loads(card_s) if card_s else {}) for node_id, node_type, title, body_s, card_s in rows]

    package_dirs_by_repo = defaultdict(set)
    for _, node_type, _, body, _ in parsed:
        if node_type == "CodeEntity" and body.get("kind", "module") == "module":
            path = body.get("file", "")
            if path.endswith("__init__.py"):
                package_dirs_by_repo[body.get("repo", "")].add(path.rsplit("/", 1)[0] if "/" in path else "")

    nodes = []
    for node_id, node_type, title, body, card in parsed:
        node_repo = body.get("repo", "")
        if node_type == "Document":
            path = body.get("file", "")
            text = _card_text(card) or (body.get("text") or "")[:1000]
            nodes.append({"id": node_id, "repo": node_repo, "path": path, "kind": "section",
                          "name": title or "", "qualname": None, "literals": [],
                          "is_test": False, "text": text, "label_kind": (body.get("label") or {}).get("kind")})
            continue
        kind = body.get("kind", "module")
        path = body.get("file", "")
        text = _card_text(card) or _facts_text(body)
        if kind == "module":
            name = path.rsplit("/", 1)[-1][:-3] if path.endswith(".py") else path
            qualname = _dotted(path, package_dirs_by_repo.get(node_repo, set()))
        else:
            name = title
            qualname = None
        nodes.append({"id": node_id, "repo": node_repo, "path": path, "kind": kind, "name": name,
                      "qualname": qualname, "literals": body.get("literals") or [],
                      "is_test": ((body.get("label") or {}).get("kind") == "test") if (body.get("label") or {}).get("kind")
                      else _is_test_path(path), "text": text})

    index = Index(nodes)
    code_ids = [n["id"] for n in index.nodes if n["kind"] != "section"]
    if code_ids:
        placeholders = ", ".join("?" for _ in code_ids)
        edges = store.con.execute(
            f"SELECT src, dst, type FROM edges WHERE type IN ('imports', 'calls') AND src IN ({placeholders})",
            code_ids,
        ).fetchall()
        index.central_modules = _central_modules(index, edges)
    return index


def _card_text(card: dict) -> "str | None":
    if not card:
        return None
    parts = []
    if card.get("does"):
        parts.append(card["does"])
    if card.get("areas"):
        parts.append("areas: " + ", ".join(card["areas"]))
    if card.get("concepts"):
        parts.append("concepts: " + ", ".join(card["concepts"]))
    return ". ".join(parts) if parts else None


def _facts_text(body: dict) -> str:
    parts = []
    if body.get("signature"):
        parts.append(body["signature"])
    if body.get("doc"):
        parts.append(body["doc"])
    for key in ("effects", "checks", "raises", "settings", "returns"):
        values = (body.get("facts") or {}).get(key)
        if values:
            parts.append(f"{key}: {', '.join(values)}")
    return ". ".join(parts)


def _term_scores(index: Index, terms: list) -> dict:
    """Sum over terms of idf^2 x column weight: rare words count much more than common ones."""
    total = max(len(index.nodes), 1)
    scores = defaultdict(dict)
    for term in terms:
        columns = index.postings.get(term)
        if not columns:
            continue
        df = len(set().union(*columns.values()))
        if df == 0 or (total > 500 and df > total * 0.2):
            continue
        idf = math.log(total / df)
        for column, ids in columns.items():
            weight = COLUMN_WEIGHT[column]
            for node_id in ids:
                scores[node_id][term] = max(scores[node_id].get(term, 0.0), weight * idf * idf)
    return {node_id: sum(per_term.values()) for node_id, per_term in scores.items()}


def repos_named(index: Index, text: str) -> dict:
    """Repos the prompt names: by their own name, or by a word only that repo's name/README uses."""
    lowered = (text or "").lower()
    prompt_words = set(words_of(text))
    named = {}
    for repo, distinctive in index.repo_identities.items():
        if re.search(r"(?<![\w-])" + re.escape(repo.lower()) + r"(?![\w-])", lowered):
            named[repo] = 1.0
        elif distinctive & prompt_words:
            named[repo] = 0.7
    return named


def _mention_anchors(index: Index, text: str) -> dict:
    """Nodes named exactly in the prompt. A dotted name that does not exist yet points to its
    package; a package pointed at for new code gets its best sibling module as a template."""
    found = {}
    modules = index.modules()
    for mention in mentions(text):
        if mention.startswith(("/", "{")) or (mention.startswith("__") and mention.endswith("__")):
            needle = mention.strip("/") if mention.startswith("__") else normalize_route(mention).split("{}")[0].rstrip("/")
            if len(needle) < 3:
                continue
            is_route = mention.startswith(("/", "{"))
            for node in index.nodes:
                if node["is_test"] or not node.get("literals"):
                    continue
                hit = any(
                    (is_route and normalize_route(lit) == normalize_route(mention)) or (not is_route and needle in lit)
                    for lit in node["literals"]
                )
                if hit:
                    found[node["id"]] = (1.0, "named in the request")
            continue
        if "." in mention:
            parts = mention.split(".")
            for i in range(len(parts), 0, -1):
                prefix = ".".join(parts[:i])
                matches = [n for n in modules if n["qualname"] == prefix and not n["is_test"]]
                if matches:
                    for node in matches:
                        exists = i == len(parts)
                        found[node["id"]] = (1.0 if exists else 0.8,
                                              "named in the request" if exists else "package for new " + mention)
                        if not exists:
                            folder = node["path"].rsplit("/", 1)[0] + "/" if "/" in node["path"] else ""
                            for sibling in modules:
                                if sibling["id"] == node["id"] or sibling["repo"] != node["repo"] or sibling["is_test"]:
                                    continue
                                rest = sibling["path"][len(folder):] if sibling["path"].startswith(folder) else None
                                if rest is not None and "/" not in rest and sibling["id"] not in found:
                                    found[sibling["id"]] = (0.5, "next to " + mention)
                    break
            continue
        matches = [nid for nid in index.name_index.get(mention, []) if not index.by_id[nid]["is_test"]
                   and index.by_id[nid]["kind"] not in ("section",)]
        if 1 <= len(matches) <= 3:
            for node_id in matches:
                found[node_id] = (1.0 if len(matches) == 1 else 0.7, "named in the request")
    return found


def search(index: Index, text: str, limit: int = SEARCH_LIMIT):
    """Returns (ordered_hits, terms). Each hit is a node dict plus "score" and, where relevant,
    "note" (why it was pulled in beyond term overlap)."""
    terms = query_terms(text)
    term_scores = _term_scores(index, terms) if terms else {}
    top = sorted(term_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]  # equal scores: always the same order
    best = top[0][1] if top else 10.0
    hits = {}
    for node_id, score in top:
        node = index.by_id[node_id]
        scored = dict(node, score=score * KIND_WEIGHT.get(node["kind"], 0.8))
        if node["kind"] == "section" and is_release_note(node["path"], node["name"], node.get("label_kind")):
            scored["score"] *= 0.15
        hits[node_id] = scored

    named_repos = repos_named(index, text)
    if named_repos:
        for node in hits.values():
            if node["repo"] in named_repos:
                node["score"] *= 1.0 + 0.6 * named_repos[node["repo"]]
        # Faithful to orggraph: the central-module anchor fires for both the exact repo-name
        # mention (strength 1.0) and the fuzzy single-distinctive-word match (strength 0.7) -
        # a prompt that says "the client" with no other hint on which file to touch is exactly
        # when "jump to this repo's main module" earns its keep (confirmed on the 12-task benchmark
        # side-by-side: orggraph finds a client library's client.py this way for several tasks;
        # restricting the anchor to strength 1.0 only, as an earlier pass here did after
        # measuring on a single-pinned-commit benchmark, broke exactly this and was wrong -
        # see S3's side-by-side report).
        for repo, strength in named_repos.items():
            for rank, node_id in enumerate(index.central_modules.get(repo, [])[:3]):
                if node_id not in index.by_id:
                    continue
                boosted = best * strength * (1.1 - 0.15 * rank)
                if node_id in hits:
                    hits[node_id]["score"] = max(hits[node_id]["score"], boosted)
                else:
                    hits[node_id] = dict(index.by_id[node_id], score=boosted)
                hits[node_id].setdefault("note", "main module of " + repo)

    for node_id, (strength, note) in _mention_anchors(index, text).items():
        boosted = best * 1.5 * strength
        if node_id in hits:
            hits[node_id]["score"] = max(hits[node_id]["score"], boosted)
        else:
            hits[node_id] = dict(index.by_id[node_id], score=boosted)
        hits[node_id]["note"] = note

    return [hits[i] for i in sorted(hits, key=lambda i: (-hits[i]["score"], i))], terms
