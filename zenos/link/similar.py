"""zenos.link.similar - 'similar' edges by exact cosine search over embeddings (numpy, chunked),
same node type only (v1). No area/cluster pre-filter: a newly onboarded company and most public
CodeEntity nodes have no card yet, so gating on card areas would silently skip most of the graph.
"""
from __future__ import annotations

import numpy as np

from zenos.store.schema import now

DEFAULT_TOP_K = 5
DEFAULT_MIN_SCORE = 0.45
DEFAULT_CHUNK_SIZE = 2000


def chunked_topk(query_ids, query_matrix, pool_ids, pool_matrix, top_k, min_score,
                  exclude_self=False, chunk_size=DEFAULT_CHUNK_SIZE):
    """Yields (query_id, pool_id, score) for each query row's top_k nearest pool rows with
    score >= min_score. Vectors must already be normalized (cosine == dot product).
    exclude_self=True means query and pool are the same set in the same order (within-type
    search) - a query never matches its own row."""
    n = len(query_ids)
    if n == 0 or len(pool_ids) == 0:
        return
    for start in range(0, n, chunk_size):
        end = min(start + chunk_size, n)
        block = query_matrix[start:end] @ pool_matrix.T  # (chunk, n_pool)
        for i in range(end - start):
            row = block[i]
            qi = start + i
            if exclude_self:
                row = row.copy()
                row[qi] = -1.0
            k = min(top_k, row.shape[0])
            if k <= 0:
                continue
            idx = np.argpartition(row, -k)[-k:]
            idx = idx[np.argsort(-row[idx])]
            for j in idx:
                score = float(row[j])
                if score >= min_score:
                    yield query_ids[qi], pool_ids[j], score


def _edge_rows(pairs, why_suffix=""):
    ts = now()
    return [
        {
            "src": src, "dst": dst, "type": "similar", "score": score,
            "why": f"cosine={score:.3f}{why_suffix}", "source": "zenos.link.similar",
            "confidence": score, "created_at": ts,
        }
        for src, dst, score in pairs
    ]


def similar_within(store, node_type, part=None, top_k=DEFAULT_TOP_K, min_score=DEFAULT_MIN_SCORE,
                    chunk_size=DEFAULT_CHUNK_SIZE) -> int:
    """Same-store, same-type similarity (e.g. public CodeEntity vs public CodeEntity, or a
    private store's own Knowledge vs Knowledge). Written back into `store`."""
    ids, matrix = store.get_embeddings(node_type, part=part)
    pairs = chunked_topk(ids, matrix, ids, matrix, top_k, min_score, exclude_self=True, chunk_size=chunk_size)
    edges = _edge_rows(pairs)
    store.insert_edges(edges)
    return len(edges)


def similar_cross(private_store, public_ids, public_matrix, node_type, top_k=DEFAULT_TOP_K,
                   min_score=DEFAULT_MIN_SCORE, chunk_size=DEFAULT_CHUNK_SIZE) -> int:
    """private node -> nearest public node of the same type. Written only into private_store -
    a public-scope store must never hold an edge pointing at a private id."""
    priv_ids, priv_matrix = private_store.get_embeddings(node_type, part="private")
    pairs = chunked_topk(priv_ids, priv_matrix, public_ids, public_matrix, top_k, min_score,
                          exclude_self=False, chunk_size=chunk_size)
    edges = _edge_rows(pairs, why_suffix=" vs public")
    private_store.insert_edges(edges)
    return len(edges)
