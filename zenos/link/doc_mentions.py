"""zenos.link.doc_mentions - which code and which other documents a document names (free, no model call).

A document (a README, a changelog, a design note), all its sections together, is linked to
- the code files of the same graph whose names it uses: a file's path or file name, its module
  path written with dots or slashes (pkg.sub.module, pkg/sub), or a function, class or method
  defined in it;
- the other documents of the graph it names by path or file name (an include, a link).
Only distinctive names count - a path, a file name with its extension, or a name with an
underscore, a dot or a capital inside it (retry_upload, BucketStats) - so ordinary words like
"count" or "records" never make a link. A name that fits more than a few files says nothing about
which one is meant and is skipped. Works for any language and document format the graph holds.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*[A-Za-z0-9_]")
MAX_FILES_PER_NAME = 3  # a name that fits more files than this does not point at one of them
MAX_LINKS_PER_DOCUMENT = 6


def _distinctive(name: str) -> bool:
    return len(name) >= 5 and ("_" in name.strip("_") or "." in name or "/" in name
                               or re.search(r"[a-z][A-Z]", name) is not None)


def document_key(node_id: str) -> str:
    """A document section's id is <document>#<section>: the document is the part before '#'."""
    return node_id.rsplit("#", 1)[0]


def _path(file_id: str) -> str:
    return file_id.split(":", 1)[-1]


def _path_names(path: str) -> set:
    """A file's path, file name, and its module path without extension, with slashes and dots."""
    stem = path.rsplit(".", 1)[0] if "." in path.rsplit("/", 1)[-1] else path
    return {path, path.rsplit("/", 1)[-1], stem, stem.replace("/", ".")}


def code_names(store) -> dict:
    """{name: {code file id, ...}} for every distinctive name of the graph's own code."""
    found = defaultdict(set)
    for code_id, title in store.con.execute(
            "SELECT id, title FROM nodes WHERE part = 'private' AND type = 'CodeEntity'").fetchall():
        file_id = code_id.split("::", 1)[0]
        path = _path(file_id)
        names = _path_names(path)
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        if "/" in folder:  # a package or module folder named in full (pkg/sub or pkg.sub)
            names |= {folder, folder.replace("/", ".")}
        if "::" in code_id:
            qualified = code_id.split("::", 1)[1]
            names |= {qualified, qualified.rsplit(".", 1)[-1], title or ""}
        for name in names:
            if name and _distinctive(name):
                found[name].add(file_id)
    return found


def _document_names(documents: dict) -> dict:
    found = defaultdict(set)
    for key, body in documents.items():
        for name in _path_names(body.get("file") or _path(key)):
            if _distinctive(name):
                found[name].add(key)
    return found


def document_links(store) -> dict:
    """{document: [{"target": id, "kind": "code" | "document", "names": [...], "count": n}, ...]},
    best first, for each document of the graph that names code or another document."""
    texts: dict = defaultdict(list)
    first_body: dict = {}
    for node_id, body_s, title in store.con.execute(
            "SELECT id, body, title FROM nodes WHERE part = 'private' AND type = 'Document'").fetchall():
        body = json.loads(body_s or "{}")
        key = document_key(node_id)
        first_body.setdefault(key, body)
        texts[key] += [title or "", str(body.get("text") or "")]
    if not texts:
        return {}
    targets = {"code": code_names(store), "document": _document_names(first_body)}
    out = {}
    for doc, parts in texts.items():
        counts, named = Counter(), defaultdict(set)
        for token in _TOKEN.findall(" ".join(parts)):
            for kind, names in targets.items():
                fits = names.get(token, ())
                if not fits or len(fits) > MAX_FILES_PER_NAME:
                    continue
                for target in fits:
                    if target != doc:
                        counts[(kind, target)] += 1
                        named[(kind, target)].add(token)
        if counts:
            out[doc] = [{"target": t, "kind": k, "names": sorted(named[(k, t)])[:5], "count": n}
                        for (k, t), n in counts.most_common(MAX_LINKS_PER_DOCUMENT)]
    return out
