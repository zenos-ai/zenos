"""zenos.link.embed - fills the embedding column for node types that need their own vector.

Text per type (card if present, else a type-specific fallback - never the raw body JSON):
  CodeEntity    card.does + areas + concepts
                -> signature + docstring + AST facts (effects/raises/checks/settings/returns) -
                   private code, re-derived by zenos.build.ast_facts; richer than a bare
                   signature/docstring, and the point of having it at all
                -> outline (repo + path + per-function summary from the Phase 13 snapshot) -
                   public code with no card
                -> title (last resort)
  Task / PR     card.intent + areas + concepts + symbols  ->  title + body.text (truncated)
  Knowledge     title + body.body
  Skill/KPI/Rule  title + body.text

Patent keeps the purpose+function embedding it already got in S1 (M1) - never touched here.
AgentRun and Path are never embedded - zenos.link.task_run links them to their task instead.
Checkpoint is never embedded either, for the same reason: it's reached through the chain of
covers/follows edges (graph_state.py) and the Knowledge nodes it covers, not by similarity.

A node whose computed text is empty, or is nothing more than its own id/title (e.g. a
"generated"-kind task with no issue text and no card), is skipped entirely - see
fill_missing_embeddings's returned "skipped_low_signal" count.
"""
from __future__ import annotations

import json

EMBEDDABLE_TYPES = ["CodeEntity", "Task", "PR", "Knowledge", "Skill", "KPI", "Rule"]

_BODY_TEXT_LEN = 500


def _card_text(card: dict) -> "str | None":
    if not card:
        return None
    parts = []
    if card.get("does"):
        parts.append(card["does"])
    if card.get("intent"):
        parts.append(card["intent"])
    if card.get("areas"):
        parts.append("areas: " + ", ".join(card["areas"]))
    if card.get("concepts"):
        parts.append("concepts: " + ", ".join(card["concepts"]))
    if card.get("symbols"):
        parts.append("symbols: " + ", ".join(card["symbols"]))
    return ". ".join(parts) if parts else None


def _facts_text(body: dict) -> "str | None":
    """signature + docstring + AST facts, for private CodeEntity with no card."""
    parts = []
    if body.get("signature"):
        parts.append(body["signature"])
    if body.get("doc"):
        parts.append(body["doc"])
    for key in ("effects", "checks", "raises", "settings", "returns"):
        values = (body.get("facts") or {}).get(key)
        if values:
            parts.append(f"{key}: {', '.join(values)}")
    return ". ".join(parts) if parts else None


def embed_text(node_type: str, title: str, body: dict, card: dict, outline: "str | None" = None) -> str:
    card_text = _card_text(card)
    if card_text:
        return card_text
    body = body or {}
    title = title or ""
    if node_type == "CodeEntity":
        return _facts_text(body) or outline or title
    if node_type in ("Task", "PR"):
        text = (body.get("text") or "")[:_BODY_TEXT_LEN]
        return f"{title}. {text}".strip(". ")
    if node_type == "Knowledge":
        return f"{title}. {body.get('body', '')}".strip(". ")
    if node_type in ("Skill", "KPI", "Rule"):
        return f"{title}. {body.get('text', body.get('body', ''))}".strip(". ")
    return title


def is_low_signal(text: str, title: str) -> bool:
    """True if text carries nothing beyond the node's own id/title - e.g. a generated task with
    an empty issue body, where the only fallback left is the generated id string itself."""
    text = (text or "").strip()
    if not text:
        return True
    return text == (title or "").strip()


def fill_missing_embeddings(store, model, types=None, batch_size=256, outlines=None) -> dict:
    """Embeds every node of each type in `types` (default EMBEDDABLE_TYPES) that has no
    embedding yet, using embed_text(). outlines, if given, is a {(repo, path): outline_text}
    lookup (zenos.link.outline.load_outlines) consulted for card-less public CodeEntity nodes.

    Returns {type: n_embedded} plus "skipped_low_signal": n (nodes left unembedded because their
    text was empty or just their own id/title)."""
    types = types or EMBEDDABLE_TYPES
    counts = {}
    n_skipped = 0
    for t in types:
        rows = store.nodes_missing_embedding(t)
        if not rows:
            counts[t] = 0
            continue
        ids, texts = [], []
        for id_, title, body_s, card_s in rows:
            body = json.loads(body_s) if body_s else {}
            card = json.loads(card_s) if card_s else {}
            outline = outlines.get((body.get("repo"), title)) if (t == "CodeEntity" and outlines) else None
            text = embed_text(t, title, body, card, outline=outline)
            if is_low_signal(text, title):
                n_skipped += 1
                continue
            ids.append(id_)
            texts.append(text)
        if ids:
            vectors = model.encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False)
            store.update_embeddings(zip(ids, (v.tolist() for v in vectors)))
        counts[t] = len(ids)
    counts["skipped_low_signal"] = n_skipped
    return counts
