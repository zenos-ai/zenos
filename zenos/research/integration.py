"""Index approved findings in their own host. No public mirror writes or model downloads."""
import json
import logging

import numpy as np

from zenos.recommend import scope
from zenos.recommend.search import build_index, search
from zenos.share import area_list
from zenos.store.schema import now
from .graph import link, put
from .recommendations import terms


def vectors(texts):
    try:
        if not scope.embed_model_ready():
            from huggingface_hub import try_to_load_from_cache
            from zenos.recommend.minilm_onnx import MODEL_REPO
            if not all(isinstance(try_to_load_from_cache(MODEL_REPO, f), str)
                       for f in ("onnx/model.onnx", "tokenizer.json")):
                return None
        return np.asarray(scope._embed_model().encode(texts, normalize_embeddings=True))
    except (ImportError, OSError, RuntimeError, ValueError):
        logging.getLogger(__name__).warning("Local research embeddings unavailable")
        return None


def description(body, research):
    return ". ".join([body["problem_kind"], body["mechanism"], body["principle"],
                      " ".join(research["technologies"]), research["checks"]])


def connect(store, pattern, audit, body, research):
    if audit:
        link(store, pattern, audit, "derived_from")
    for area in body["areas"]:
        key = "area:" + area
        if not store.get_node(key):
            entry = next(a for a in area_list.current(store)["areas"] if a["id"] == area)
            if store.scope == "public":
                from zenos.public import area_nodes
                area_nodes.put(store, entry, by="zenos (shipped list)")
            else:
                put(store, "Area", dict(title=area, group=entry["group"], text=entry["text"]), key=key)
        link(store, pattern, key, "in_area")

    text = description(body, research)
    fields = ("problem_kind", "mechanism", "principle")
    matrix = vectors([text] + [body[k] for k in fields])
    if store.scope == "private":
        index = build_index(store)
        hits, _ = search(index, text)
        words = terms(text)
        targets = set()
        for hit in hits:
            if hit["kind"] == "section" or hit.get("is_test"):
                continue
            overlap = words & terms(" ".join(hit.get(k) or "" for k in ("name", "path", "text")))
            if len(overlap) >= 2:
                targets.add(hit["id"])
                if len(targets) >= 5:
                    break
        if matrix is not None and len(targets) < 5:
            ids, embeddings = scope._file_embeddings(store)
            if ids and embeddings.shape[1] == matrix.shape[1]:
                for score, key in sorted(zip(embeddings @ matrix[0], ids), reverse=True):
                    if score < 0.60 or len(targets) >= 5:
                        break
                    if key in index.by_id and not index.by_id[key].get("is_test"):
                        targets.add(key)
        for target in sorted(targets):
            link(store, pattern, target, "covers")

    if matrix is not None:
        store.con.execute("UPDATE nodes SET embedding=? WHERE id=?", [matrix[0].tolist(), pattern])
        store.con.execute("UPDATE nodes SET card=? WHERE id=?", [
            json.dumps({k + "_embedding": v.tolist() for k, v in zip(fields, matrix[1:])}), pattern])
    # Only compare reviewed host findings and already accepted lessons in this graph.
    rows = store.con.execute("""
        SELECT id,body,card FROM nodes WHERE type='Pattern' AND id<>? AND
        ((part=? AND source='research' AND json_extract_string(body,'$.status')='reviewed')
         OR (part='public' AND json_extract_string(body,'$.status')='accepted'))
    """, [pattern, store.scope]).fetchall()
    candidates = [(key, json.loads(raw), json.loads(card or "{}")) for key, raw, card in rows]
    for i, (field, relation) in enumerate(zip(fields, ("related", "same_mechanism", "same_principle"))):
        matches = []
        for key, other, card in candidates:
            value = other.get(field)
            if not isinstance(value, str) or not value.strip():
                continue
            score = 1.0 if value.casefold() == body[field].casefold() else 0.0
            if matrix is not None and not score:
                name = field + "_embedding"
                vector = other.get(name) or card.get(name)
                if isinstance(vector, list) and len(vector) == matrix.shape[1]:
                    score = float(matrix[i+1] @ vector)
            if score >= 0.60:
                matches.append((score, key))
        store.insert_edges([dict(src=pattern, dst=key, type=relation, score=score,
                                 why=field, source="research", created_at=now())
                            for score, key in sorted(matches, reverse=True)[:5]])


def guidance(body, audit):
    obj, evidence = audit["objective"], audit["research"]
    repeats = evidence["verification"]
    technologies = ", ".join(evidence["technologies"][:5])
    context = f" ({technologies})" if technologies else ""
    return (f"[verified company research] {body['problem_kind']}{context}: {body['mechanism']}. "
            f"{body['principle']}. Measured {obj['baseline']} → {evidence['measured_result']}"
            f" ({len(repeats)} independent repeat(s), first {repeats[0]['value']}). "
            f"Check: {evidence['checks'][:160]}. Limits: {body['when_not'][:180]}")


def recommend(store, prompt="", files=()):
    """Return at most one advisory result with an approved private audit trail."""
    if store.scope != "private":
        return []
    covered = set()
    if files:
        covered = {r[0] for r in store.con.execute("""
            SELECT src FROM edges WHERE type='covers' AND source='research' AND dst IN
            (SELECT unnest(?))""", [list(files)]).fetchall()}
    if not prompt and not covered:
        return []
    rows = store.con.execute("""
        SELECT p.id,p.body,p.embedding,m.body FROM nodes p
        JOIN nodes m ON m.type='ResearchMerge' AND m.source='research'
          AND json_extract_string(m.body,'$.pattern')=p.id
        WHERE p.part='private' AND m.part='private' AND p.source='research' AND p.type='Pattern'
        AND json_extract_string(p.body,'$.status')='reviewed'
    """ + ("" if prompt else " AND p.id IN (SELECT unnest(?))"),
        [] if prompt else [list(covered)]).fetchall()
    if not rows:
        return []
    query = terms(prompt)
    vector = vectors([prompt]) if query and any(r[2] for r in rows) else None
    ranked = []
    for key, raw, embedding, audit_raw in rows:
        audit, body = json.loads(audit_raw), json.loads(raw)
        evidence = audit["research"]
        overlap = query & terms(description(body, evidence))
        score = 0.0
        if vector is not None and embedding and len(embedding) == vector.shape[1]:
            score = float(vector[0] @ embedding)
        if key in covered or len(overlap) >= 2 or score >= 0.55:
            ranked.append((key, score + len(overlap) * 0.1 + int(key in covered), guidance(body, audit)))
    return sorted(ranked, key=lambda r: (-r[1], r[0]))[:1]
