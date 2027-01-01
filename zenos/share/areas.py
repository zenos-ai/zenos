"""zenos.share.areas - what a file of a graph is about, from the graph alone (PLAN.md section 17,
step 7a). file_texts() gives each file's text as a card-less graph has it: its path, its own
docstring, and its classes and functions with their first docstring line. area_texts() says what
belongs in each area of the one area list (zenos.share.area_list).
"""
from __future__ import annotations

import json
from collections import defaultdict

TEXT_CAP = 1800

def area_texts(store=None) -> dict:
    """{area id: what belongs in it}, from the one area list (zenos.share.area_list)."""
    from zenos.share import area_list
    return area_list.texts(store)


def _first(doc) -> str:
    return (doc or "").strip().split("\n", 1)[0][:160]


def file_texts(store) -> dict:
    """{file node id: text} for every private file-level CodeEntity."""
    con = getattr(store, "con", store)
    files, members = {}, defaultdict(list)
    for node_id, body_s in con.execute(
            "SELECT id, body FROM nodes WHERE part = 'private' AND type = 'CodeEntity' ORDER BY id").fetchall():
        body = json.loads(body_s or "{}")
        if "::" in node_id:
            sig = body.get("signature") or node_id.split("::", 1)[1]
            members[node_id.split("::", 1)[0]].append(" ".join(filter(None, [sig, _first(body.get("doc"))])))
        else:
            files[node_id] = body
    out = {}
    for file_id, body in files.items():
        path = file_id.split(":", 1)[-1]
        text = "\n".join(filter(None, [path, _first(body.get("doc")), *members.get(file_id, [])]))
        out[file_id] = text[:TEXT_CAP]
    return out


def _own_packages(files) -> set:
    return {f.split(":", 1)[-1].split("/")[0].split(".")[0] for f in files}


def add_imports(store, texts: dict) -> dict:
    """Each file's text with the libraries it imports (the project's own packages left out)."""
    con = getattr(store, "con", store)
    own = _own_packages(texts) | {f.split(":", 1)[0] for f in texts if ":" in f}
    used = defaultdict(set)
    for src, dst in con.execute("SELECT src, dst FROM edges WHERE type = 'imports'").fetchall():
        f = src.split("::")[0]
        if f in texts and dst.split(".")[0] not in own and dst not in texts:
            used[f].add(dst)
    return {f: (t + ("\nimports: " + ", ".join(sorted(used[f])) if used[f] else ""))[:TEXT_CAP]
            for f, t in texts.items()}


def public_examples(public_store, exclude_repos=()) -> tuple:
    """(areas list, unit-length matrix) of the public graph's files that have a card."""
    import numpy as np
    con = getattr(public_store, "con", public_store)
    rows = con.execute("SELECT id, card, embedding FROM nodes WHERE type = 'CodeEntity' AND card IS NOT NULL "
                       "AND embedding IS NOT NULL").fetchall()
    rows = [r for r in rows if not any(r[0].startswith(x) for x in exclude_repos)]
    matrix = np.array([e for _, _, e in rows], dtype="float32")
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    return [json.loads(c).get("areas") or [] for _, c, _ in rows], matrix


def score_files(texts: dict, model, examples=None, k: int = 15, weight: float = 0.5, folder: float = 0.5,
                area_text=None) -> dict:
    """{file: {area: score}} summing to 1: weight x the text against each area's description, plus
    (1 - weight) x the k most similar public files' areas (when examples are given), then each
    file leans towards the files in its own folder by `folder`."""
    import numpy as np
    area_text = area_text or area_texts()
    names = sorted(area_text)
    files = sorted(texts)
    if not files:
        return {}
    vec = model.encode([texts[f] for f in files], normalize_embeddings=True)
    area_vec = model.encode([area_text[a] for a in names], normalize_embeddings=True)
    zs = np.exp((vec @ area_vec.T) * 20)
    zs /= zs.sum(axis=1, keepdims=True)
    scores = zs * weight
    if examples is not None and (1 - weight) > 0:
        areas, matrix = examples
        index = {a: i for i, a in enumerate(names)}
        votes = np.zeros_like(zs)
        sims = vec @ matrix.T
        for n in range(len(files)):
            for t in np.argsort(-sims[n])[:k]:
                for a in areas[t]:
                    if a in index:
                        votes[n, index[a]] += max(float(sims[n, t]), 0.0)
        votes /= np.maximum(votes.sum(axis=1, keepdims=True), 1e-9)
        scores = scores + votes * (1 - weight)
    if folder:
        groups = defaultdict(list)
        for n, f in enumerate(files):
            groups[f.rsplit("/", 1)[0] if "/" in f else ""].append(n)
        smoothed = scores.copy()
        for members in groups.values():
            if len(members) > 1:
                total = scores[members].sum(axis=0)
                for n in members:
                    smoothed[n] = scores[n] + folder * (total - scores[n]) / (len(members) - 1)
        scores = smoothed / smoothed.sum(axis=1, keepdims=True)
    return {f: dict(zip(names, map(float, scores[n]))) for n, f in enumerate(files)}


def best(scored: dict) -> tuple:
    """(area, confidence): the top area and how far ahead of the second it is (0..1)."""
    ranked = sorted(scored.items(), key=lambda kv: -kv[1])
    return ranked[0][0], ranked[0][1] - (ranked[1][1] if len(ranked) > 1 else 0.0)
