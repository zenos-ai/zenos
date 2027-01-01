"""zenos.manage.attach - M8 KPI/Objective attachment: find the candidate nodes a goal concerns,
let a cheap Haiku call pick the real targets with a short reason each (a manager confirms before
anything is written), then cover the confirmed targets with the fewest applies_to edges via the
contains hierarchy (repo > file > class > function), attaching to an ancestor only when most of
its own descendants are targets.

No per-KPI threshold tuning (Mo, 2026-12-01, after a first version tuned per the real approved
KPI missed the functions that actually matter - save_file, keep_old_files handling in
listeners.py/views.py - because their own docstrings don't happen to share enough rare vocabulary
with the KPI's own prose, even though their AST facts show exactly the effects the KPI is about;
meanwhile a threshold loose enough to keep those pulled in 105 unrelated hits scattered across
every repo). A single global score cutoff cannot resolve that trade-off - some genuine targets
score lower than some false positives on either signal alone. So candidates are gathered
generously here (never asked to be precise on their own) and a judgment call (Haiku, cheap,
logged, confirmed by a manager) decides relevance instead:

  "by meaning"     - every embedded private CodeEntity node (file/class/function/method -
                     whatever granularity M3 already embedded), ranked by cosine similarity
                     against the goal's own text, top 30 regardless of absolute score.
  "by code facts"  - every private CodeEntity node whose own AST facts.effects (already
                     restricted to write/delete/create/update-style calls by
                     zenos.build.ast_facts.EFFECT_VERBS) share a literal word with the goal's own
                     text - e.g. a goal that says "stored files" reaches a function whose own
                     effect is "storage.create", because both share the word "storage". All
                     matches, no limit and no score threshold: this is the generic, structural
                     signal the user's own example ("functions that write or delete stored
                     files") was about - it finds save_file (effects: request.attachment.save,
                     request.registry.storage.create) and the keep_old_files handling in
                     listeners.py/views.py (effects chain to utils.delete_attachment) that the
                     text-similarity signals above miss, without this module ever naming them.

propose_attachment() sends the union of both candidate pools to Haiku and returns its picks
(never writing anything); confirm_attachment() is the separate step a manager's own approval
calls, which actually runs cover_targets() and writes the KPI/Objective's applies_to edges.

Coverage is a top-down greedy walk, not bottom-up merging: at each node (starting from every
file that contains at least one target), count its own WHOLE subtree once (every contains-
descendant, not just leaves); if the target fraction clears the threshold, attach right there and
stop descending (one edge covers the whole subtree); otherwise recurse into each child and repeat.
This directly implements "attach to an ancestor only when most of its descendants are targets,
otherwise to the individual nodes" - a node's own fraction is a property of its whole subtree, so
a child's own (possibly lower) fraction never silently overrides a parent that already qualifies.
Repo nodes (M2) make "repo" a real level of that hierarchy, not just file > class > function.
"""
from __future__ import annotations

import json
from typing import Optional

DEFAULT_COVERAGE_THRESHOLD = 0.8  # Mo, 2026-12-01: 80% default, configurable per company
MEANING_CANDIDATES_TOP_K = 30  # Mo, 2026-12-01: "top 30 by meaning" - generous, not precise


def _meaning_candidates(store, text: str, top_k: int = MEANING_CANDIDATES_TOP_K) -> dict:
    """{node_id: score} for the top_k embedded private CodeEntity nodes by cosine similarity,
    regardless of absolute score - precision is Haiku's job (propose_attachment), not a cutoff
    here."""
    ids, matrix = store.get_embeddings("CodeEntity", part="private")
    if not ids:
        return {}
    from zenos.recommend.scope import _embed_model

    vector = _embed_model().encode([text], normalize_embeddings=True)[0]
    scores = matrix @ vector
    order = sorted(range(len(ids)), key=lambda i: -scores[i])[:top_k]
    return {ids[i]: float(scores[i]) for i in order}


def _facts_candidates(store, text: str) -> dict:
    """{node_id: [shared_words]} for every private CodeEntity node whose own facts.effects share
    a literal word with the goal's own text - generic (EFFECT_VERBS-restricted calls vs the
    goal's own vocabulary), never a specific function or company name."""
    from zenos.recommend.search import query_terms
    from zenos.recommend.textutil import words_of

    terms = set(query_terms(text))
    if not terms:
        return {}
    rows = store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'CodeEntity' AND part = 'private' "
        "AND json_extract_string(body, '$.facts') IS NOT NULL"
    ).fetchall()
    out = {}
    for node_id, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        effects = (body.get("facts") or {}).get("effects") or []
        effect_words = set()
        for effect in effects:
            effect_words |= set(words_of(effect))
        shared = sorted(effect_words & terms)
        if shared:
            out[node_id] = shared
    return out


def gather_candidates(store, text: str) -> dict:
    """{node_id: "meaning" | "facts" | "meaning, facts"} - the generous, unfiltered candidate
    pool propose_attachment() sends to Haiku. Never written to the graph on its own."""
    meaning = _meaning_candidates(store, text)
    facts = _facts_candidates(store, text)
    candidates: dict = {}
    for node_id in meaning:
        candidates[node_id] = "meaning"
    for node_id in facts:
        candidates[node_id] = "meaning, facts" if node_id in candidates else "facts"
    return candidates


PROPOSE_SYSTEM = """You help a company keep a KPI or Objective attached to only the code, tests \
and documents it actually concerns. Each candidate below was found loosely related to the goal \
by a text or embedding search - some are genuinely relevant, many are not (e.g. a node can share \
a common word with the goal while its own real purpose is unrelated). Pick only the candidates \
that genuinely concern the goal, each with one short reason (one sentence, say what the node \
itself does that relates to the goal). Answer with only a JSON array: \
[{"id": "...", "reason": "..."}, ...] - omit anything not genuinely relevant, and never invent an \
id that was not in the candidate list."""


def _candidate_text(store, node_id: str) -> str:
    """One line of context Haiku sees for a candidate: kind, signature/doc or section text,
    AST effects (if any), and whether it is test or production code - everything needed to
    judge relevance, nothing specific to this one goal baked in."""
    from zenos.work.git_changes import is_test_path

    node = store.get_node(node_id)
    if node is None:
        return f"id: {node_id}"
    body = json.loads(node["body"]) if node.get("body") else {}
    parts = [f"id: {node_id}"]
    if node["type"] == "Document":
        parts.append("kind: document section")
        parts.append("text: " + (body.get("text") or "")[:200])
        return "; ".join(parts)
    parts.append(f"kind: {body.get('kind', 'module')}")
    if body.get("signature"):
        parts.append("signature: " + body["signature"])
    if body.get("doc"):
        parts.append("doc: " + body["doc"][:200])
    effects = (body.get("facts") or {}).get("effects") or []
    if effects:
        parts.append("effects: " + ", ".join(effects[:6]))
    parts.append("test" if is_test_path(body.get("file", "")) else "production")
    return "; ".join(parts)


def estimate_propose_cost(store, candidates: dict) -> dict:
    """Pre-send estimate for propose_attachment() - real candidate text, not a guess, priced at
    claude-haiku-5-5's own standard (live, non-batch) rate."""
    from zenos.meter.prices import request_cost

    items_text = "\n".join(_candidate_text(store, nid) for nid in candidates)
    input_tokens = len(PROPOSE_SYSTEM) // 4 + len(items_text) // 4
    output_tokens = max(1, len(candidates)) * 30  # ~30 tokens per picked id+reason, an upper bound
    cost = request_cost("claude-haiku-5-5", {"input_tokens": input_tokens, "output_tokens": output_tokens})
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cost_usd": round(cost, 6)}


def _strip_markdown_fence(text: str) -> str:
    """claude-haiku-5-5 does not always honor "answer with only a JSON array" literally - it
    sometimes wraps the array in a ```json ... ``` (or plain ```...```) fence anyway (confirmed:
    a live call against the real approved KPI came back fenced, once, and plain the next time).
    Strips one, if present; otherwise returns text unchanged."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped[3:]
        if stripped.startswith("json"):
            stripped = stripped[4:]
        if stripped.endswith("```"):
            stripped = stripped[:-3]
    return stripped.strip()


def _log_call(log_path, entry: dict):
    if not log_path:
        return
    from pathlib import Path

    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(entry) + "\n")


def propose_attachment(store, text: str, log_path=None, client=None) -> dict:
    """Gathers candidates (gather_candidates), asks Haiku to pick the relevant ones - one live
    call, logged to log_path before and after (zenos.meter's own "every Haiku call is logged"
    rule; this is a live call, not the Batch API zenos.build.haiku_cards uses for bulk card
    building, so it is logged and priced separately, not folded into haiku_log.py's own batch-
    priced totals). Writes nothing to the graph - confirm_attachment() does that, once a manager
    approves. Returns {"candidates", "picks": [{"id","reason"}], "estimate_usd", "cost_usd"}."""
    import uuid

    from zenos.meter.prices import request_cost

    candidates = gather_candidates(store, text)
    estimate = estimate_propose_cost(store, candidates)
    items_text = "\n".join(_candidate_text(store, nid) for nid in candidates)
    custom_id = "attach-" + uuid.uuid4().hex[:12]
    _log_call(log_path, {"status": "submitting", "custom_id": custom_id,
                         "candidates": len(candidates), "estimate_usd": estimate["cost_usd"]})

    if client is None:
        import anthropic
        client = anthropic.Anthropic()
    # Real headroom, not a guess: a first live run against the real approved KPI (151
    # candidates) got silently truncated at 1024 (output_tokens came back exactly 1024, and
    # adaptive thinking shares the same budget) - max_tokens now scales with the candidate pool
    # and stays well above the output estimate, so thinking never eats the real answer.
    max_tokens = max(4096, estimate["output_tokens"] + 2048)
    response = client.messages.create(
        model="claude-haiku-5-5", max_tokens=max_tokens, system=PROPOSE_SYSTEM,
        messages=[{"role": "user", "content": "Goal:\n{}\n\nCandidates:\n{}".format(text, items_text)}],
    )
    usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
    cost = round(request_cost("claude-haiku-5-5", usage), 6)
    # claude-haiku-5-5 can emit a thinking block before the real answer (adaptive thinking) - the
    # text is whichever block actually has type "text", not necessarily content[0].
    raw = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "[]")
    truncated = response.stop_reason == "max_tokens"
    try:
        picks = json.loads(_strip_markdown_fence(raw))
    except ValueError:
        picks = []
    valid_ids = set(candidates)
    picks = [p for p in picks if isinstance(p, dict) and p.get("id") in valid_ids]
    _log_call(log_path, {"result_type": "succeeded", "custom_id": custom_id, **usage, "cost_usd": cost,
                         "truncated": truncated})
    return {"candidates": len(candidates), "candidate_source": candidates, "picks": picks,
            "estimate_usd": estimate["cost_usd"], "cost_usd": cost, "truncated": truncated}


COMPLIANCE_SYSTEM = """You check whether a code change complies with a company's KPI rule. You are \
given the rule text for one or more KPIs/Objectives the change touches, and the real diff. Decide \
whether the diff complies with every rule given. Answer with only a JSON object: \
{"compliant": true|false, "reason": "..."} - one sentence, citing the diff's own content (a \
specific function, log call, or its absence) if it does not comply."""


def estimate_compliance_cost(kpi_text: str, diff_text: str) -> dict:
    """Pre-send estimate for check_compliance() - the real KPI text and diff, not a guess."""
    from zenos.meter.prices import request_cost

    input_tokens = len(COMPLIANCE_SYSTEM) // 4 + len(kpi_text) // 4 + len(diff_text) // 4
    output_tokens = 60  # a short {"compliant": ..., "reason": "one sentence"} json
    cost = request_cost("claude-haiku-5-5", {"input_tokens": input_tokens, "output_tokens": output_tokens})
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cost_usd": round(cost, 6)}


def check_compliance(kpi_text: str, diff_text: str, log_path=None, client=None) -> dict:
    """One live Haiku call (logged, estimate first - same pattern as propose_attachment) deciding
    whether a diff complies with the KPI rule(s) it reaches. Writes nothing itself: the caller (the
    Stop hook's own server route) logs a miss to the audit trail and decides whether to block.
    Defaults to compliant on any parse failure - a Haiku parsing bug must never force-block the
    agent on its own (Mo, 2026-12-03)."""
    import uuid

    from zenos.meter.prices import request_cost

    estimate = estimate_compliance_cost(kpi_text, diff_text)
    custom_id = "compliance-" + uuid.uuid4().hex[:12]
    _log_call(log_path, {"status": "submitting", "custom_id": custom_id, "estimate_usd": estimate["cost_usd"]})

    if client is None:
        import anthropic
        client = anthropic.Anthropic()
    max_tokens = max(1024, estimate["output_tokens"] + 512)
    response = client.messages.create(
        model="claude-haiku-5-5", max_tokens=max_tokens, system=COMPLIANCE_SYSTEM,
        messages=[{"role": "user", "content": "KPI rule(s):\n{}\n\nDiff:\n{}".format(kpi_text, diff_text)}],
    )
    usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
    cost = round(request_cost("claude-haiku-5-5", usage), 6)
    raw = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "{}")
    truncated = response.stop_reason == "max_tokens"
    try:
        result = json.loads(_strip_markdown_fence(raw))
    except ValueError:
        result = {}
    compliant = bool(result.get("compliant", True)) if isinstance(result, dict) else True
    reason = result.get("reason", "") if isinstance(result, dict) else ""
    _log_call(log_path, {"result_type": "succeeded", "custom_id": custom_id, **usage, "cost_usd": cost,
                         "truncated": truncated, "compliant": compliant})
    return {"compliant": compliant, "reason": reason, "estimate_usd": estimate["cost_usd"], "cost_usd": cost,
            "truncated": truncated}


def confirm_attachment(store, kpi_id: str, picks: list, threshold: float = DEFAULT_COVERAGE_THRESHOLD,
                       actor: str = "manager") -> dict:
    """The manager's own approval step (propose_attachment() writes nothing by itself): covers
    the confirmed picks (cover_targets), writes the applies_to edges, logs to the audit trail.
    Returns cover_targets()'s own result dict."""
    from zenos.store.schema import now

    targets = {p["id"]: p.get("reason", "") for p in picks if p.get("id")}
    result = cover_targets(store, targets, threshold=threshold)
    ts = now()
    store.insert_edges([
        {"src": kpi_id, "dst": e["node_id"], "type": "applies_to",
         "why": "attachment (Haiku pick, manager-confirmed)", "source": "manage", "created_at": ts}
        for e in result["edges"]
    ])
    store.log_audit(actor, "kpi_attached", target=kpi_id,
                    details=json.dumps({"edges_used": result["edges_used"], "targets": result["targets"]}))
    return result


def _contains_maps(store):
    """(children_of, parent_of) from every private 'contains' edge."""
    rows = store.con.execute("SELECT src, dst FROM edges WHERE type = 'contains'").fetchall()
    children_of: dict = {}
    parent_of: dict = {}
    for src, dst in rows:
        children_of.setdefault(src, []).append(dst)
        parent_of[dst] = src
    return children_of, parent_of


def _descendant_counts(node_id, children_of, targets, memo):
    """(hit, total) among node_id's own descendants - not counting node_id itself, so "most of
    its descendants are targets" means exactly that, not diluted by the ancestor's own (usually
    non-target) node."""
    if node_id in memo:
        return memo[node_id]
    hit = total = 0
    for child in children_of.get(node_id, []):
        child_hit, child_total = _descendant_counts(child, children_of, targets, memo)
        hit += (1 if child in targets else 0) + child_hit
        total += 1 + child_total
    memo[node_id] = (hit, total)
    return memo[node_id]


def _greedy_attach(node_id, children_of, targets, threshold, counts, edges):
    hit, total = counts[node_id]
    is_target = node_id in targets
    if total > 0 and hit > 0 and hit / total >= threshold:
        covered_hit = hit + (1 if is_target else 0)
        covered_total = total + 1
        edges.append({"node_id": node_id, "targets_covered": covered_hit, "nodes_covered": covered_total,
                      "non_targets_covered": covered_total - covered_hit})
        return
    for child in children_of.get(node_id, []):
        _greedy_attach(child, children_of, targets, threshold, counts, edges)
    if is_target:
        # Not swept in by any collapse above (this node's own descendants didn't qualify, and a
        # collapse only ever covers descendants, never retroactively the node that triggered it).
        edges.append({"node_id": node_id, "targets_covered": 1, "nodes_covered": 1, "non_targets_covered": 0})


def cover_targets(store, targets: dict, threshold: float = DEFAULT_COVERAGE_THRESHOLD) -> dict:
    """Covers `targets` (a find_targets() result, or any {node_id: ...} mapping) with the fewest
    applies_to edges, using the private contains hierarchy. Returns {"edges": [...], "targets": n,
    "edges_used": n, "non_targets_covered": n} - edges never attach to a public or non-contains
    node (a Document, or a target with no contains edges at all): those always get their own
    edge, counted the same as any other leaf."""
    children_of, parent_of = _contains_maps(store)
    counts: dict = {}
    roots = []
    seen_roots = set()
    for node_id in targets:
        node = node_id
        while node in parent_of:
            node = parent_of[node]
        if node not in seen_roots:
            seen_roots.add(node)
            roots.append(node)

    edges: list = []
    for root in roots:
        _descendant_counts(root, children_of, targets, counts)
        _greedy_attach(root, children_of, targets, threshold, counts, edges)

    non_targets_covered = sum(e["non_targets_covered"] for e in edges)
    return {"edges": edges, "targets": len(targets), "edges_used": len(edges),
            "non_targets_covered": non_targets_covered}
