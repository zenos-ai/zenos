"""zenos.manage.rd_patterns - R&D view (dashboard v3, Mo 2026-12-03, redesigned 2026-12-04):
patterns = public Task/PR nodes (each already has a Haiku card - intent/areas/concepts/symbols -
and a MiniLM embedding, measured 18/20 sensible in S2) matched by card embedding to the company's
own work (its own Task and Checkpoint text, embedded live - the company side has no stored
embedding of its own). Patents stay out (the free gate on the benchmark company's own R&D questions found them
weak).

Each ranked pattern carries its solved Path(s) (task_run edges, resolved=True) and its test
pattern (a PR's own `tests` edges, or - Task nodes have none - the matched file's global
test_pattern edge).

The R&D view itself shows experiments, not a flat pattern list: rank_experiment_candidates()
(a bigger, document-frequency-filtered pool) -> cluster_into_themes() (at most 5, by card
embedding, same-repo duplicates collapsed) -> generate_experiment_cards() (one logged Haiku call
per theme, capped, estimate first) -> save_experiment() (a private Experiment proposal node with
evidence edges to its own public patterns, so it is read back from storage - list_experiments()
- rather than regenerated on every page load; refresh_experiments() is the explicit, paid
regeneration). prepare_experiment() is the free step after a card is accepted: a graph copy (the
existing Experiments feature's own convention), an Objective node (no parent KPI required), and
a ready agent prompt - running the experiment is a separate, later, paid step.

accept_pattern()/reject_pattern() (per raw pattern, not per experiment) stay for the graph focus
view's own single-pattern lookup: accept imports the pattern (+ its paths/tests) into the private
graph with provenance, reusing zenos.share.pull's own imported_from/version/hash convention.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from zenos.manage.attach import _log_call, _strip_markdown_fence
from zenos.recommend.textutil import words_of
from zenos.share.own_repos import is_own_pattern, own_repo_keys
from zenos.share.pull import PACKAGE_VERSION, _content_hash, _fetch_node

_PATTERN_TYPES = ("Task", "PR")
DEFAULT_TOP_K = 30
DEFAULT_MIN_SCORE = 0.4


def _embed_model():
    from zenos.recommend.scope import _embed_model as _m
    return _m()


_ITEM = re.compile(r"^\s*(?:[-*\u2022+]|\(?[A-Za-z]?\d+[.):]|[A-Za-z]{1,3}\d+\s*[:.)-])\s+")
MIN_PART_CHARS = 25


def work_parts(text: str) -> list:
    """One prompt often asks for several things (a sprint, a list of tasks): its list items, or
    else its paragraphs, each matched on its own, so a suggestion names the one it helps with
    (Mo, 2026-12-27). Text before the first item is a part of its own; a line that does not start
    an item continues the one before. Fewer than two parts: the whole text."""
    lines = (text or "").splitlines()
    items, current = [], []
    for line in lines:
        if _ITEM.match(line):
            if current:
                items.append(current)
            current = [_ITEM.sub("", line, count=1)]
        else:
            current.append(line)
    if current:
        items.append(current)
    parts = [" ".join(" ".join(i).split()) for i in items]
    if sum(1 for line in lines if _ITEM.match(line)) < 2:
        parts = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text or "")]
    parts = [p for p in parts if len(p) >= MIN_PART_CHARS]
    return parts if len(parts) >= 2 else [" ".join((text or "").split())]


def _company_work_texts(private_store) -> list:
    """[{"source_id", "text"}, ...] - what the company's own tasks asked for: each Task's first
    real prompt (zenos.work.layer.record_task_prompt; later ones are follow-ups like "Add
    tests."), or its title/description when no prompt was saved. A Checkpoint's notes are only
    used when its task has no prompt (Mo, 2026-12-17: match on what was asked, not on notes)."""
    texts, prompted = [], set()
    for node_id, title, body_s in private_store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'Task' AND part = 'private'"
    ).fetchall():
        body = json.loads(body_s) if body_s else {}
        if body.get("prompts"):
            prompted.add(node_id)
            text = body["prompts"][0]
        else:
            text = " ".join(filter(None, [title, body.get("description")])).strip()
        texts += [{"source_id": node_id, "text": part} for part in work_parts(text) if part]
    for node_id, title, body_s in private_store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint'"
    ).fetchall():
        body = json.loads(body_s) if body_s else {}
        if f"task:{body.get('task')}" in prompted:
            continue
        text = " ".join(filter(None, [body.get("where_text"), body.get("changed"), body.get("next_text")])).strip()
        if text:
            texts.append({"source_id": node_id, "text": text})
    return texts


def _card_words(card_s: Optional[str]) -> list:
    if not card_s:
        return []
    try:
        card = json.loads(card_s)
    except ValueError:
        return []
    if not isinstance(card, dict):
        return []
    words = []
    for key in ("areas", "concepts", "symbols"):
        for term in card.get(key) or []:
            words.extend(words_of(str(term)))
    return words


def _reason(company_text: str, card_s: Optional[str], score: float) -> str:
    company_words = set(words_of(company_text))
    pattern_words = set(_card_words(card_s))
    shared = sorted(company_words & pattern_words)[:6]
    if shared:
        return "shared terms: " + ", ".join(shared)
    return f"card/embedding similarity (cosine={score:.3f})"


def _solved_paths(public_store, pattern_id: str) -> list:
    rows = public_store.con.execute(
        """
        SELECT n.id, n.body FROM edges e JOIN nodes n ON n.id = e.dst
        WHERE e.src = ? AND e.type = 'task_run' AND n.type = 'Path'
        """,
        [pattern_id],
    ).fetchall()
    out = []
    for path_id, body_s in rows:
        resolved = bool(json.loads(body_s).get("resolved")) if body_s else False
        if resolved:
            out.append(path_id)
    return out


def _test_files(public_store, pattern_id: str, pattern_type: str) -> list:
    if pattern_type == "PR":
        rows = public_store.con.execute(
            "SELECT dst FROM edges WHERE src = ? AND type = 'tests'", [pattern_id]
        ).fetchall()
        if rows:
            return [r[0] for r in rows]
    # Task nodes carry no direct `tests` edge - fall back to the changed file's own global
    # test_pattern edge (a repo-wide "this source file's tests tend to be this test file").
    changed = public_store.con.execute(
        "SELECT dst FROM edges WHERE src = ? AND type = 'changed'", [pattern_id]
    ).fetchall()
    out = []
    for (file_id,) in changed:
        pattern_rows = public_store.con.execute(
            "SELECT dst FROM edges WHERE src = ? AND type = 'test_pattern'", [file_id]
        ).fetchall()
        out.extend(r[0] for r in pattern_rows)
    return out


def _gather_raw_candidates(private_store, public_store, min_score: float) -> list:
    """The shared matching step behind both rank_patterns() (the simple flat list) and
    rank_experiment_candidates() (the higher-quality pipeline behind experiment themes) - one
    company-embedding-vs-public-embedding pass, carrying everything either caller needs
    (including the raw embedding vector, for clustering) so the actual matching logic exists in
    exactly one place (Mo, 2026-12-04)."""
    import numpy as np

    company_texts = _company_work_texts(private_store)
    if not company_texts:
        return []

    rows = public_store.con.execute(
        "SELECT id, type, title, body, card FROM nodes WHERE type IN ('Task', 'PR') "
        "AND embedding IS NOT NULL"
    ).fetchall()
    emb_rows = public_store.con.execute(
        "SELECT id, embedding FROM nodes WHERE type IN ('Task', 'PR') AND embedding IS NOT NULL"
    ).fetchall()
    if not emb_rows:
        return []
    pub_ids = [r[0] for r in emb_rows]
    pub_matrix = np.array([r[1] for r in emb_rows], dtype="float32")
    by_id = {r[0]: r for r in rows}
    own = own_repo_keys(private_store)

    model = _embed_model()
    company_vectors = model.encode([t["text"] for t in company_texts], normalize_embeddings=True)
    sims = np.asarray(company_vectors) @ pub_matrix.T  # (n_company, n_public)

    best: dict = {}
    for i, source in enumerate(company_texts):
        for j, pub_id in enumerate(pub_ids):
            score = float(sims[i, j])
            if score < min_score:
                continue
            if pub_id not in best or score > best[pub_id][0]:
                best[pub_id] = (score, source, pub_matrix[j])

    out = []
    for pub_id, (score, source, embedding) in best.items():
        pid, ptype, title, body_s, card_s = by_id[pub_id]
        body = json.loads(body_s) if body_s else {}
        if is_own_pattern(body, own):
            continue
        paths = _solved_paths(public_store, pid)
        tests = _test_files(public_store, pid, ptype)
        out.append({
            "id": pid, "type": ptype, "title": title, "score": round(score, 4),
            "matched_source_id": source["source_id"], "company_text": source["text"],
            "repo": body.get("repo"), "card_s": card_s, "embedding": embedding,
            "paths": paths, "tests": tests, "has_solution": bool(paths or tests),
        })
    return out


def rank_patterns(private_store, public_store, top_k: int = DEFAULT_TOP_K,
                  min_score: float = DEFAULT_MIN_SCORE) -> list:
    """Free: ranks public Task/PR patterns by card-embedding similarity to the company's own
    work. [{"id","type","title","score","reason","matched_source_id","repo","paths","tests"}].
    [] if the company has no Task/Checkpoint text yet, or no public store is configured - never
    loads the embed model in that case."""
    raw = _gather_raw_candidates(private_store, public_store, min_score)
    candidates = []
    for c in raw:
        candidates.append({
            "id": c["id"], "type": c["type"], "title": c["title"], "score": c["score"],
            "reason": _reason(c["company_text"], c["card_s"], c["score"]),
            "matched_source_id": c["matched_source_id"], "repo": c["repo"],
            "paths": c["paths"], "tests": c["tests"], "has_solution": c["has_solution"],
        })
    # A pattern with at least one solved path or test pattern first - something a manager can
    # actually inspect - regardless of raw score; the rest still rank by score among themselves,
    # labelled "no tested solution yet" by the caller (Mo, 2026-12-03).
    candidates.sort(key=lambda c: (not c["has_solution"], -c["score"]))
    return candidates[:top_k]


_POOL_COMMON_FLOOR = 20  # candidates - below this, a frequency ratio is too noisy to trust. The
# same shape of guard zenos.recommend.scope's own _too_common uses (a "total > N" floor before
# applying a document-frequency ratio), scaled down from M5's own 500 (a company-sized graph) to
# this far smaller per-request candidate pool - that index isn't reusable here as-is: it's
# hard-wired to the private company's own file/symbol search, not public Task/PR cards
# (Mo, 2026-12-04).
_POOL_COMMON_RATIO = 0.2  # the same ratio M5 uses
DEFAULT_EXPERIMENT_TOP_K = 100
MAX_THEMES = 5


def _term_doc_freq(word_lists: list) -> dict:
    df: dict = {}
    for words in word_lists:
        for w in set(words):
            df[w] = df.get(w, 0) + 1
    return df


def _filtered_reason(company_text: str, card_s, score: float, term_df: dict, pool_total: int):
    """Like _reason(), but drops any shared term that's common across the CURRENT candidate pool
    and returns None (not a fallback string) when nothing meaningful survives, so the caller can
    drop the candidate entirely - "require meaningful shared terms" (Mo, 2026-12-04)."""
    company_words = set(words_of(company_text))
    pattern_words = set(_card_words(card_s))
    shared = sorted(company_words & pattern_words)
    if pool_total > _POOL_COMMON_FLOOR:
        shared = [w for w in shared if term_df.get(w, 0) <= pool_total * _POOL_COMMON_RATIO]
    shared = shared[:6]
    if not shared:
        return None
    return "shared terms: " + ", ".join(shared)


def rank_experiment_candidates(private_store, public_store, top_k: int = DEFAULT_EXPERIMENT_TOP_K,
                               min_score: float = DEFAULT_MIN_SCORE) -> list:
    """Free: the same card-embedding matching as rank_patterns, but at higher quality for the
    experiments pipeline (Mo, 2026-12-04) - a much larger pool (top 100, not 30), shared terms
    filtered for document frequency within that pool, and any candidate with no MEANINGFUL
    shared term left is dropped outright (never kept on a bare "card/embedding similarity"
    fallback) - an experiment idea needs a real, inspectable reason. rank_patterns() itself is
    untouched (other callers - the focus view, the chat summary - still get its simpler,
    unfiltered behaviour)."""
    raw = _gather_raw_candidates(private_store, public_store, min_score)
    if not raw:
        return []
    term_df = _term_doc_freq([_card_words(c["card_s"]) for c in raw])
    pool_total = len(raw)

    candidates = []
    for c in raw:
        reason = _filtered_reason(c["company_text"], c["card_s"], c["score"], term_df, pool_total)
        if reason is None:
            continue
        candidates.append({
            "id": c["id"], "type": c["type"], "title": c["title"], "score": c["score"],
            "reason": reason, "matched_source_id": c["matched_source_id"], "repo": c["repo"],
            "paths": c["paths"], "tests": c["tests"], "has_solution": c["has_solution"],
            "embedding": c["embedding"],
        })
    candidates.sort(key=lambda c: (not c["has_solution"], -c["score"]))
    return candidates[:top_k]


def _repo_collapse(candidates: list) -> list:
    """Within an already-clustered theme, same-repo near-duplicates collapse to the single best
    (has_solution, score) representative - "collapse items from the same repo" (Mo, 2026-12-04):
    a noisy repo with 10 near-identical variants of the same bug shouldn't dominate a theme's
    own evidence count or crowd out other repos."""
    best_by_repo: dict = {}
    for c in candidates:
        key = c.get("repo") or c["id"]
        current = best_by_repo.get(key)
        if current is None or (c["has_solution"], c["score"]) > (current["has_solution"], current["score"]):
            best_by_repo[key] = c
    return sorted(best_by_repo.values(), key=lambda c: (not c["has_solution"], -c["score"]))


def cluster_into_themes(candidates: list, max_themes: int = MAX_THEMES) -> list:
    """Groups candidates by card embedding into at most max_themes clusters (sklearn KMeans, the
    same call pattern zenos.link.cluster's own cluster_type() already uses - a fresh, transient
    clustering of this one request's own small candidate list, not that function's persisted
    whole-population one). Each theme's own candidates are then collapsed by repo. Returns
    [{"theme_id", "candidates": [...]}, ...], themes ordered by their own best candidate's score
    (Mo, 2026-12-04)."""
    import numpy as np

    if not candidates:
        return []
    k = min(max_themes, len(candidates))
    if k <= 1:
        groups = [candidates]
    else:
        from sklearn.cluster import KMeans

        X = np.array([c["embedding"] for c in candidates], dtype="float32")
        labels = KMeans(n_clusters=k, random_state=0, n_init=4).fit_predict(X)
        groups_by_label: dict = {}
        for c, label in zip(candidates, labels):
            groups_by_label.setdefault(int(label), []).append(c)
        groups = list(groups_by_label.values())

    themes = []
    for group in groups:
        collapsed = _repo_collapse(group)
        for c in collapsed:
            c.pop("embedding", None)
        if collapsed:
            themes.append({"candidates": collapsed})
    themes.sort(key=lambda t: -t["candidates"][0]["score"])
    for i, theme in enumerate(themes):
        theme["theme_id"] = f"theme_{i}"
    return themes


def _evidence_counts(evidence: list) -> dict:
    """Exact, separate counts - "N public cases, X with a solved Path, Y with a test pattern"
    (Mo, 2026-12-04): has_solution alone used to blur the two together."""
    return {"public_cases": len(evidence),
            "with_path_count": sum(1 for e in evidence if e.get("paths")),
            "with_test_count": sum(1 for e in evidence if e.get("tests"))}


def _areas_files_detailed(private_store, evidence: list) -> list:
    """The real company areas/files this card's own FINAL evidence points at - resolved from OUR
    graph (the matched_source_id each evidence item was ranked against: a private Task or
    Checkpoint), never invented by Haiku. Each file carries a short reason (the evidence item's
    own one-line reason that pointed at it) so "top 3 with a reason, rest behind more" has
    something to show (Mo, 2026-12-04). Ordered by the best (highest-score) evidence item that
    named it."""
    best_for_file: dict = {}
    for e in sorted(evidence, key=lambda e: -e["score"]):
        source_id = e.get("matched_source_id")
        node = private_store.get_node(source_id) if source_id else None
        if not node:
            continue
        body = json.loads(node["body"]) if node.get("body") else {}
        if node["type"] == "Checkpoint":
            files = body.get("files") or []
        elif node["type"] == "Task":
            files = [node["title"] or source_id]
        else:
            files = []
        for f in files:
            if f not in best_for_file:
                best_for_file[f] = e.get("reason") or ""
    return [{"file": f, "reason": reason} for f, reason in
            sorted(best_for_file.items(), key=lambda kv: kv[0])]


EXPERIMENT_CARD_SYSTEM = """You propose ONE R&D experiment idea for an engineering team, based on \
a small set of related public bug/PR patterns, each shown as E<n>: title (our own rough match: \
...) - generic titles only, never any company-specific file, repo, or product name, because none \
is given to you. The rough match shown for each pattern is mechanical (shared words) and often \
wrong or too generic (e.g. matching only on a common word like "check" or "error") - look at each \
pattern's own title and judge for yourself whether it genuinely supports ONE coherent experiment \
idea. Keep only the patterns that genuinely do, each with your own short, specific one-line reason \
(not a restated keyword) - drop the rest. If none genuinely fit together, still propose the best \
idea you can from the strongest-fitting pattern(s) alone. Answer with only a JSON object: \
{"name": "short experiment name", "idea": "one or two sentences: what to try and why", \
"how_to_test": "one or two sentences: a concrete way to check whether it helped", "risk": "one \
short sentence: the main risk or cost of trying this", "evidence": [{"id": "E3", "reason": "one \
short line specific to this pattern"}, ...only the patterns you are keeping...]}."""

MAX_THEME_CANDIDATES_SHOWN = 25  # a safety bound on prompt/response size - real themes have run
# 4-20; Haiku judges the full theme, not a pre-cut top-10, so "drop the rest" is its own call.


def estimate_experiment_cards_cost(themes: list) -> dict:
    """Pre-send estimate for generate_experiment_cards() - one short Haiku call per theme, input
    is the theme's own public pattern titles/reasons (now the full theme, not just 10 lines)."""
    from zenos.meter.prices import request_cost

    avg_candidates = (sum(min(len(t["candidates"]), MAX_THEME_CANDIDATES_SHOWN) for t in themes) /
                      len(themes)) if themes else 10
    per_call_input = len(EXPERIMENT_CARD_SYSTEM) // 4 + int(avg_candidates * 20) + 20
    per_call_output = 900  # name + idea + how_to_test + risk + an evidence pick per candidate -
    # real calls at the old (name/idea/how_to_test/risk-only) shape ran 280-400; this shape adds
    # an evidence array, hence the higher estimate and the 1500 max_tokens cap below
    # (Mo, 2026-12-04; a first live batch at max_tokens=400 truncated 3/5 responses before that
    # was first raised to 700, then to 1500 here for the larger evidence-picking response).
    per_call_cost = request_cost("claude-haiku-5-5",
                                 {"input_tokens": per_call_input, "output_tokens": per_call_output})
    return {"themes": len(themes), "per_call_cost_usd": round(per_call_cost, 6),
            "total_cost_usd": round(per_call_cost * len(themes), 6)}


def _theme_prompt_text(theme_candidates: list) -> str:
    shown = theme_candidates[:MAX_THEME_CANDIDATES_SHOWN]
    lines = [f"E{i + 1}: {c['title']} (our own rough match: {c['reason']})" for i, c in enumerate(shown)]
    return "\n".join(lines)


def generate_experiment_cards(themes: list, log_path=None, client=None, cap_usd: float = 0.05) -> dict:
    """One live Haiku call per theme (only as many as fit under cap_usd, decided up front - never
    a partial/last call that would exceed it), each logged before and after. Input is only the
    theme's own public pattern titles and our rough shared-term reasons - generic, never a company
    file or repo name. Haiku picks which patterns actually support its idea, each with its own
    one-line reason - that becomes each card's own "evidence" list (the candidate dicts it kept,
    each carrying Haiku's reason in place of our rough one); a theme whose response fails to parse,
    is empty, or has no usable name is dropped entirely (never stored as a blank card) - "delete
    the empty ones" effectively never happens because they are never saved (Mo, 2026-12-04).
    Returns {"cards": {theme_id: {"name","idea","how_to_test","risk","evidence"}}, "calls_made",
    "cost_usd", "skipped": [...theme_ids not attempted because the cap was reached]}."""
    import uuid

    from zenos.meter.prices import request_cost

    estimate = estimate_experiment_cards_cost(themes)
    affordable = int(cap_usd // estimate["per_call_cost_usd"]) if estimate["per_call_cost_usd"] else len(themes)
    to_run = themes[:max(affordable, 0)]
    skipped = [t["theme_id"] for t in themes[len(to_run):]]

    if client is None:
        import anthropic
        client = anthropic.Anthropic()

    cards: dict = {}
    total_cost = 0.0
    for theme in to_run:
        shown = theme["candidates"][:MAX_THEME_CANDIDATES_SHOWN]
        custom_id = "experiment-card-" + uuid.uuid4().hex[:12]
        prompt_text = _theme_prompt_text(shown)
        _log_call(log_path, {"status": "submitting", "custom_id": custom_id, "theme_id": theme["theme_id"],
                             "estimate_usd": estimate["per_call_cost_usd"]})
        response = client.messages.create(
            model="claude-haiku-5-5", max_tokens=1500, system=EXPERIMENT_CARD_SYSTEM,
            messages=[{"role": "user", "content": "Related public patterns:\n" + prompt_text}],
        )
        usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
        cost = round(request_cost("claude-haiku-5-5", usage), 6)
        total_cost += cost
        raw = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "{}")
        try:
            result = json.loads(_strip_markdown_fence(raw))
        except ValueError:
            result = {}
        if not isinstance(result, dict):
            result = {}
        _log_call(log_path, {"result_type": "succeeded", "custom_id": custom_id, "theme_id": theme["theme_id"],
                             "truncated": response.stop_reason == "max_tokens", **usage, "cost_usd": cost})

        name = (result.get("name") or "").strip()
        idea = (result.get("idea") or "").strip()
        if not name or not idea:
            continue  # broken/empty response - dropped, never saved (Mo, 2026-12-04)

        picks = result.get("evidence")
        picked = []
        if isinstance(picks, list):
            by_index = {f"E{i + 1}": c for i, c in enumerate(shown)}
            for pick in picks:
                if not isinstance(pick, dict):
                    continue
                c = by_index.get(str(pick.get("id") or "").strip())
                if c is None:
                    continue
                kept = dict(c)
                kept["reason"] = (pick.get("reason") or "").strip() or c["reason"]
                picked.append(kept)
        if not picked:
            # Haiku gave nothing usable to filter by - keep the full theme rather than lose the
            # card to an empty evidence list (Mo, 2026-12-04).
            picked = shown

        cards[theme["theme_id"]] = {
            "name": name, "idea": idea,
            "how_to_test": (result.get("how_to_test") or "").strip(),
            "risk": (result.get("risk") or "").strip(),
            "evidence": picked,
        }
    return {"cards": cards, "calls_made": len(to_run), "cost_usd": round(total_cost, 6), "skipped": skipped}


MERGE_SIMILARITY = 0.6  # calibrated on real output (Mo, 2026-12-04): a real item-3 batch had
# three cards - "coverage audit", "fuzzing", "contract snapshot tests" - all genuinely the same
# "test the validator more" idea, pairwise similarity 0.53-0.67 on their own name+idea text; the
# 4th, differently-themed card ("config schema validation") topped out at 0.56 against any of
# them. 0.6 with connected-components grouping (not a flat all-pairs cut) merges the first three
# but leaves the 4th alone, matching what a person would call "the same idea" here.


def _merge_duplicate_cards(cards: list) -> list:
    """"So each card is a distinct idea" (Mo, 2026-12-04): merges cards whose own name+idea text
    is a near-duplicate (by local embedding, connected components at MERGE_SIMILARITY) into one,
    unioning their evidence (by id, keeping the higher-scored copy and its own reason) and keeping
    the surviving text from whichever member has the most evidence - "prefer themes that map to
    different company areas" falls out of the union itself: the merged card's own evidence (and so
    its own areas/files) spans whatever its members separately pointed at, rather than one of them
    arbitrarily winning."""
    import numpy as np

    if len(cards) <= 1:
        return cards
    model = _embed_model()
    texts = [c["name"] + ". " + c["idea"] for c in cards]
    vecs = np.asarray(model.encode(texts, normalize_embeddings=True))
    sims = vecs @ vecs.T

    parent = list(range(len(cards)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    for i in range(len(cards)):
        for j in range(i + 1, len(cards)):
            if sims[i, j] >= MERGE_SIMILARITY:
                union(i, j)

    groups: dict = {}
    for i in range(len(cards)):
        groups.setdefault(find(i), []).append(i)

    merged = []
    for members in groups.values():
        if len(members) == 1:
            merged.append(cards[members[0]])
            continue
        survivor = max(members, key=lambda i: len(cards[i]["evidence"]))
        by_id: dict = {}
        for i in members:
            for e in cards[i]["evidence"]:
                if e["id"] not in by_id or e["score"] > by_id[e["id"]]["score"]:
                    by_id[e["id"]] = e
        card = dict(cards[survivor])
        card["evidence"] = list(by_id.values())
        merged.append(card)
    return merged


def save_experiment(private_store, card: dict, actor: str = "manager") -> str:
    """Writes one private Experiment proposal node for this (possibly merged) card, with
    "evidence" edges to each of its own final public pattern candidates (score + Haiku's own
    one-line reason carried on the edge) - so it is read back from storage on the next page load
    (list_experiments), never regenerated for free (Mo, 2026-12-04)."""
    import uuid

    from zenos.store.schema import now

    exp_id = f"experiment:{uuid.uuid4().hex[:16]}"
    ts = now()
    counts = _evidence_counts(card["evidence"])
    areas_files = _areas_files_detailed(private_store, card["evidence"])
    body = {
        "name": card["name"], "idea": card["idea"], "how_to_test": card["how_to_test"],
        "risk": card["risk"], "areas_files": areas_files,
        "public_cases": counts["public_cases"], "with_path_count": counts["with_path_count"],
        "with_test_count": counts["with_test_count"],
        "status": "proposed", "created_at": ts.isoformat(),
    }
    private_store.insert_nodes([{
        "id": exp_id, "part": "private", "type": "Experiment", "title": card["name"],
        "body": json.dumps(body), "source": "rd_patterns", "created_at": ts, "visibility": "normal",
    }])
    private_store.insert_edges([
        {"src": exp_id, "dst": e["id"], "type": "evidence", "score": e["score"], "why": e["reason"],
         "source": "rd_patterns", "created_at": ts}
        for e in card["evidence"]
    ])
    private_store.log_audit(actor, "experiment_proposed", target=exp_id, details=card["name"])
    return exp_id


def delete_experiment(private_store, experiment_id: str) -> bool:
    """Permanently removes one Experiment node and its evidence edges - used to clean up a broken
    (empty/untitled) card left over from before generate_experiment_cards started dropping those
    itself (Mo, 2026-12-04). Not exposed as a route; nothing creates broken cards anymore, so this
    is a one-off cleanup tool, not a feature."""
    node = private_store.get_node(experiment_id)
    if node is None:
        return False
    private_store.con.execute("DELETE FROM edges WHERE type = 'evidence' AND src = ?", [experiment_id])
    private_store.con.execute("DELETE FROM nodes WHERE id = ?", [experiment_id])
    return True


def list_experiments(private_store, public_store=None, status: Optional[str] = None) -> list:
    """Free: reads EXISTING Experiment nodes - no re-ranking, no Haiku call - "not regenerated on
    each page load" (Mo, 2026-12-04). Each one's own evidence is included as a preview (its first
    3 public patterns, by score, with a title when public_store is given); the caller shows the
    rest only once a card is expanded ("show all" -> experiment_evidence())."""
    rows = private_store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Experiment' ORDER BY created_at DESC"
    ).fetchall()
    out = []
    for node_id, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        if status is not None and body.get("status") != status:
            continue
        edges = private_store.con.execute(
            "SELECT dst, score, why FROM edges WHERE type = 'evidence' AND src = ? ORDER BY score DESC",
            [node_id],
        ).fetchall()
        preview = []
        for dst, score, why in edges[:3]:
            title = dst
            node = public_store.get_node(dst) if public_store is not None else None
            if node:
                title = node["title"]
            preview.append({"id": dst, "title": title, "score": score, "why": why})
        out.append({"id": node_id, **body, "evidence_preview": preview, "evidence_total": len(edges)})
    return out


def experiment_evidence(private_store, public_store, experiment_id: str) -> list:
    """The FULL evidence list for one experiment (its "show all") - every public pattern it was
    built from, with a title resolved from the public store."""
    edges = private_store.con.execute(
        "SELECT dst, score, why FROM edges WHERE type = 'evidence' AND src = ? ORDER BY score DESC",
        [experiment_id],
    ).fetchall()
    out = []
    for dst, score, why in edges:
        title = dst
        node = public_store.get_node(dst) if public_store is not None else None
        if node:
            title = node["title"]
        out.append({"id": dst, "title": title, "score": score, "why": why})
    return out


def supersede_proposed_experiments(private_store, actor: str = "manager") -> int:
    """Marks every still-"proposed" Experiment as "superseded" right before a fresh batch is
    generated (Refresh) - keeps the view to one current generation plus whatever was already
    accepted or rejected historically (Mo, 2026-12-04). Returns the count superseded."""
    rows = private_store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Experiment' "
        "AND json_extract_string(body, '$.status') = 'proposed'"
    ).fetchall()
    n = 0
    for node_id, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        body["status"] = "superseded"
        private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), node_id])
        n += 1
    return n


def refresh_experiments(private_store, public_store, log_path=None, client=None, cap_usd: float = 0.05,
                        actor: str = "manager") -> dict:
    """The explicit, paid regeneration behind the R&D view's "Refresh" button: supersedes prior
    proposed experiments, re-runs the free matching/clustering pipeline, the paid per-theme Haiku
    card generation (capped, each card already filtered to Haiku's own chosen evidence), then
    merges near-duplicate cards (_merge_duplicate_cards) before storing - so a cluster artifact
    that split one real idea into several themes ends up as one card, not several (Mo, 2026-12-04).
    Cards generate_experiment_cards already dropped (broken/empty) are simply absent from
    result["cards"] and so never reach here."""
    supersede_proposed_experiments(private_store, actor=actor)
    candidates = rank_experiment_candidates(private_store, public_store)
    themes = cluster_into_themes(candidates)
    result = generate_experiment_cards(themes, log_path=log_path, client=client, cap_usd=cap_usd)
    drafts = [result["cards"][t["theme_id"]] for t in themes if t["theme_id"] in result["cards"]]
    final_cards = _merge_duplicate_cards(drafts)
    created = [save_experiment(private_store, card, actor=actor) for card in final_cards]
    return {"created": created, "calls_made": result["calls_made"], "cost_usd": result["cost_usd"],
            "skipped": result["skipped"]}


def _agent_prompt(body: dict) -> str:
    """A deterministic, templated agent prompt from the experiment's own stored fields - no
    additional Haiku call (Mo, 2026-12-04: "a ready agent prompt... free")."""
    areas_files = body.get("areas_files") or []
    areas = ("; ".join(f"{a['file']} ({a['reason']})" for a in areas_files)
             if areas_files else "the related company code")
    return (
        f"Experiment: {body['name']}\n\n"
        f"Idea: {body['idea']}\n\n"
        f"Try this in: {areas}\n\n"
        f"How to test it: {body['how_to_test']}\n\n"
        f"Known risk: {body['risk']}\n"
    )


def copy_experiment_graph(store_path, experiment_id: str) -> str:
    """A whole private store file copied aside, into the same directory the existing Experiments
    feature already lists (zenos.dashboard.data.experiments()) - the same "graph copy" convention,
    written from scratch since nothing else creates one yet (Mo, 2026-12-04)."""
    import shutil
    from pathlib import Path

    src = Path(store_path)
    suffix = experiment_id.split(":", 1)[-1][:16]
    dest = src.with_name(f"{src.stem}.experiment_{suffix}{src.suffix}")
    shutil.copy(src, dest)
    return str(dest)


def prepare_experiment(private_store, store_path, experiment_id: str, kpi_id: Optional[str] = None,
                       actor: str = "manager") -> Optional[dict]:
    """Free: "Prepare experiment" = a graph copy (the existing Experiments feature's own
    convention) + an Objective node (no parent KPI required - an R&D idea doesn't always map to
    one) + a ready agent prompt assembled from the experiment's own stored fields. Running the
    experiment is a separate, later, paid step (not built here) (Mo, 2026-12-04). None if the
    experiment id is unknown."""
    from zenos.manage.kpi import add_objective

    node = private_store.get_node(experiment_id)
    if node is None:
        return None
    body = json.loads(node["body"]) if node.get("body") else {}
    graph_copy_path = copy_experiment_graph(store_path, experiment_id)
    objective_id = add_objective(private_store, experiment_id.split(":", 1)[-1], kpi_id, body["idea"],
                                 title=body["name"], author=actor)
    prompt = _agent_prompt(body)
    body["graph_copy_path"] = graph_copy_path
    body["objective_id"] = objective_id
    body["agent_prompt"] = prompt
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), experiment_id])
    private_store.log_audit(actor, "experiment_prepared", target=experiment_id,
                            details=json.dumps({"graph_copy": graph_copy_path, "objective_id": objective_id}))
    return {"graph_copy_path": graph_copy_path, "objective_id": objective_id, "agent_prompt": prompt}


def accept_experiment(private_store, experiment_id: str, actor: str = "manager") -> bool:
    node = private_store.get_node(experiment_id)
    if node is None:
        return False
    body = json.loads(node["body"]) if node.get("body") else {}
    body["status"] = "accepted"
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), experiment_id])
    private_store.log_audit(actor, "experiment_accepted", target=experiment_id)
    return True


def reject_experiment(private_store, experiment_id: str, actor: str = "manager") -> bool:
    node = private_store.get_node(experiment_id)
    if node is None:
        return False
    body = json.loads(node["body"]) if node.get("body") else {}
    body["status"] = "rejected"
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), experiment_id])
    private_store.log_audit(actor, "experiment_rejected", target=experiment_id)
    return True


def pattern_cluster_candidates(store) -> list:
    """Free: every locally-mirrored accepted C1 Pattern (zenos.share.pull_public_patterns'
    own sync target), each carrying its own real mechanism embedding (from scope's
    per-process facet cache) as "embedding" so cluster_into_themes (below,
    unchanged) can group them - "clusters of related patterns" (Mo, 2026-12-17), replacing this
    view's pre-C1 Task/PR candidate pool. has_solution/paths/tests (Task/PR-specific evidence
    concepts _repo_collapse's own tie-break reads) don't apply to a C1 Pattern - a pushed,
    accepted Pattern IS itself the evidence, there is no separate solved-path/test-file sub-
    structure to check for - every candidate here carries has_solution=True unconditionally, so
    _repo_collapse's (has_solution, score) tie-break still works unchanged, it just always
    resolves on score alone."""
    from zenos.recommend.scope import _pattern_facet_cache

    cache = _pattern_facet_cache(store)
    meta, mech_ids, vecs = cache["meta"], cache["mechanism_ids"], cache["mechanism_matrix"]
    out = []
    for i, pid in enumerate(mech_ids):
        body = meta[pid]["body"]
        out.append({
            "id": pid, "type": "Pattern", "title": meta[pid]["title"], "score": 1.0,
            "repo": None, "has_solution": True,
            "problem_kind": body.get("problem_kind"), "mechanism": body.get("mechanism"),
            "situation": body.get("situation"), "principle": body.get("principle"),
            "approach": body.get("approach"), "outcome": body.get("outcome"),
            "source_kind": body.get("source_kind"),
            "contributors": body.get("contributors") or [],
            "version": len(body.get("version_history") or []) or 1,
            "embedding": vecs[i],
        })
    return out


def pattern_theme_summary(theme: dict) -> dict:
    """Free per-theme summary for a Pattern-based cluster (Mo, 2026-12-17: "keep the existing
    experiment-card grouping" - the CLUSTERING mechanism, cluster_into_themes, stays unchanged;
    the paid per-theme Haiku card-text generation, generate_experiment_cards, is out of scope
    this round and is never called here) - "N related pattern(s): <top mechanism snippet>", so
    the clustering has something real and free to show instead of a Haiku-written name/idea."""
    candidates = theme["candidates"]
    top = candidates[0]
    snippet = (top.get("mechanism") or "")[:140]
    return {"theme_id": theme["theme_id"], "count": len(candidates),
           "summary": f"{len(candidates)} related pattern(s): {snippet}",
           "patterns": candidates}


def pattern_clusters(store, max_themes: int = MAX_THEMES) -> list:
    """Free: pattern_cluster_candidates -> cluster_into_themes (unchanged) -> pattern_theme_
    summary - the whole Pattern-based replacement for this view's own candidate pipeline."""
    candidates = pattern_cluster_candidates(store)
    themes = cluster_into_themes(candidates, max_themes=max_themes)
    return [pattern_theme_summary(t) for t in themes]


def same_approach_elsewhere(private_store, store, top_k: int = 3,
                            task_type: str = None, goal: str = None) -> list:
    """Free: "Same approach elsewhere" - the locally-mirrored public patterns whose problem is most
    similar to the team's own tasks (_company_work_texts: what each task's prompt asked for),
    best score per pattern across those tasks (zenos.recommend.scope.rank_patterns_by_problem:
    0.45 floor, labelled "similar problem", never "same"). task_type/goal are exact-match
    filters from the view's own chips. store is wherever the mirror lives, usually private_store
    itself. [] when nothing clears the floor; the view then says "no close match in the public
    graph yet"."""
    from zenos.recommend.scope import rank_patterns_by_problem

    company_texts = _company_work_texts(private_store)
    if not company_texts:
        return []
    decided = decided_patterns(private_store)
    best: dict = {}
    for t in company_texts:
        for r in rank_patterns_by_problem(store, t["text"], top_k=top_k + len(decided),
                                               task_type=task_type, goal=goal):
            if r["id"] in decided:
                continue
            if r["id"] not in best or r["score"] > best[r["id"]]["score"]:
                best[r["id"]] = {**r, "matched_source_id": t["source_id"], "matched_text": t["text"]}
    return sorted(best.values(), key=lambda r: -r["score"])[:top_k]


def decided_patterns(private_store) -> set:
    """The public patterns R&D already decided on here: rejected, tried in an experiment or
    adopted. The R&D view does not suggest them again."""
    rejected = {t for t, in private_store.con.execute(
        "SELECT DISTINCT target FROM audit_log WHERE action = 'pattern_rejected'").fetchall()}
    tried = {p for p, in private_store.con.execute(
        "SELECT json_extract_string(body, '$.pattern_id') FROM nodes WHERE type = 'Experiment'").fetchall() if p}
    return rejected | tried


def related_approaches_other_fields(private_store, store, top_k: int = 3,
                                    task_type: str = None, goal: str = None) -> list:
    """Free: "Related approaches in other fields" - the same matching as same_approach_elsewhere,
    minus any pattern sharing an area tag with what that panel already shows. Private tasks carry
    no area tags of their own, so the already-matched patterns' tags stand in for "the field
    already covered"."""
    from zenos.recommend.scope import _pattern_facet_cache, rank_patterns_by_problem

    same = same_approach_elsewhere(private_store, store, top_k=top_k, task_type=task_type, goal=goal)
    meta = _pattern_facet_cache(store)["meta"] if same else {}
    covered_areas: set = set()
    for r in same:
        covered_areas |= set((meta.get(r["id"]) or {}).get("body", {}).get("areas") or [])
    company_texts = _company_work_texts(private_store)
    best: dict = {}
    if covered_areas:
        for t in company_texts:
            for r in rank_patterns_by_problem(store, t["text"], top_k=top_k,
                                                   task_type=task_type, goal=goal,
                                                   exclude_domain_areas=list(covered_areas)):
                if r["id"] not in best or r["score"] > best[r["id"]]["score"]:
                    best[r["id"]] = {**r, "matched_source_id": t["source_id"], "matched_text": t["text"]}
    if task_type is None and goal is None:  # lessons carry no task type or goal facets
        for r in lessons_by_principle(store, company_texts,
                                      exclude_ids={r["id"] for r in same} | decided_patterns(private_store),
                                      exclude_areas=covered_areas, top_k=top_k):
            if r["id"] not in best or r["score"] > best[r["id"]]["score"]:
                best[r["id"]] = r
    decided = decided_patterns(private_store)
    return sorted((r for r in best.values() if r["id"] not in decided), key=lambda r: -r["score"])[:top_k]


def lessons_by_principle(store, company_texts: list, exclude_ids=(), exclude_areas=(), top_k: int = 3,
                         floor: Optional[float] = None, model=None) -> list:
    """Free: the far match. A lesson's principle is written to fit any field ("Try an irreversible
    change on a faithful copy first"), so a lesson from another field can fit this company's work
    even when its problem is worded for that field. The mirrored lessons whose principle is closest
    to what the company's tasks asked for (the same floor as a similar problem), leaving out those
    already shown as near and those sharing an area with them."""
    from zenos.recommend.scope import PROBLEM_KIND_SIMILARITY_FLOOR, _card_fields, _embed_model
    rows = store.con.execute(
        "SELECT id, body FROM nodes WHERE part = 'public' AND type = 'Pattern' "
        "AND json_extract_string(body, '$.kind') = 'lesson'").fetchall()
    found = [(i, json.loads(b or "{}")) for i, b in rows if i not in set(exclude_ids)]
    found = [(i, b) for i, b in found if b.get("principle") and b.get("status", "accepted") == "accepted"
             and not (set(b.get("areas") or []) & set(exclude_areas))]
    texts = [t["text"] for t in company_texts if t.get("text")]
    if not found or not texts:
        return []
    model = model or _embed_model()
    vectors = model.encode([b["principle"] for _, b in found] + texts, normalize_embeddings=True)
    principles, work = vectors[:len(found)], vectors[len(found):]
    matrix = work @ principles.T
    scores, best_work = matrix.max(axis=0), matrix.argmax(axis=0)
    sources = [t.get("source_id") for t in company_texts if t.get("text")]
    limit = PROBLEM_KIND_SIMILARITY_FLOOR if floor is None else floor
    out = []
    for (pid, body), score, which in sorted(zip(found, scores, best_work), key=lambda x: -float(x[1])):
        if float(score) < limit:
            continue
        out.append({"id": pid, "score": round(float(score), 4), **_card_fields(body), "principle": body["principle"],
                    "matched_source_id": sources[int(which)], "matched_text": texts[int(which)],
                    "origin": f"a lesson from another field: its principle fits your work (score {float(score):.4f})"})
    return out[:top_k]


def accept_pattern(private_store, public_store, pattern: dict, actor: str = "manager") -> dict:
    """Imports the pattern node + its solved path(s) + test file(s) into the private graph, each
    with its own imported_from edge (score, why, and zenos.share.pull's own
    public_graph@{version}#{hash} provenance - the same convention M4 already uses, not a new
    one). Logs the accept to the audit trail. Already-present nodes are left alone."""
    from zenos.store.schema import now

    already = {r[0] for r in private_store.con.execute("SELECT id FROM nodes").fetchall()}
    ts = now()
    imported_rows, edge_rows = [], []
    ids_to_pull = [(pattern["id"], pattern["reason"], pattern["score"])] + \
        [(pid, f"solved path of {pattern['id']}", None) for pid in pattern.get("paths", [])] + \
        [(tid, f"test pattern of {pattern['id']}", None) for tid in pattern.get("tests", [])]
    for node_id, why, score in ids_to_pull:
        if node_id in already:
            continue
        row = _fetch_node(public_store, node_id)
        if row is None:
            continue
        imported_rows.append(row)
        already.add(node_id)
        edge_rows.append({
            "src": pattern["id"], "dst": node_id, "type": "imported_from", "score": score, "why": why,
            "source": f"public_graph@{PACKAGE_VERSION}#{_content_hash(row)[:16]}",
            "confidence": score, "created_at": ts,
        })
    private_store.insert_nodes(imported_rows)
    private_store.insert_edges(edge_rows)
    from zenos.recommend.scope import invalidate_pattern_embedding_cache
    invalidate_pattern_embedding_cache(private_store)
    private_store.log_audit(actor, "pattern_accepted", target=pattern["id"],
                            details=json.dumps({"imported": [r["id"] for r in imported_rows]}))
    return {"imported": [r["id"] for r in imported_rows]}


def reject_pattern(private_store, pattern_id: str, actor: str = "manager") -> None:
    private_store.log_audit(actor, "pattern_rejected", target=pattern_id)


def pattern_detail(public_store, pattern_id: str) -> Optional[dict]:
    """One pattern's own node + solved path(s)/test pattern (Task/PR) or its own real facet
    fields (Pattern - Mo, 2026-12-17, C1 Pattern support added), without re-ranking the whole
    public pool - the graph focus view's own lookup when a pattern is the focus (Mo, 2026-12-04)."""
    row = public_store.con.execute(
        "SELECT id, type, title, body FROM nodes WHERE id = ? AND type IN ('Task', 'PR', 'Pattern')",
        [pattern_id],
    ).fetchone()
    if row is None:
        return None
    pid, ptype, title, body_s = row
    body = json.loads(body_s) if body_s else {}
    if ptype == "Pattern":
        return {
            "id": pid, "type": ptype, "title": title, "repo": None,
            "problem_kind": body.get("problem_kind"), "mechanism": body.get("mechanism"),
            "situation": body.get("situation"), "principle": body.get("principle"),
            "approach": body.get("approach"), "outcome": body.get("outcome"),
            "source_kind": body.get("source_kind"),
            "contributors": body.get("contributors") or [],
            "version": len(body.get("version_history") or []) or 1,
        }
    return {
        "id": pid, "type": ptype, "title": title, "repo": body.get("repo"),
        "paths": _solved_paths(public_store, pid), "tests": _test_files(public_store, pid, ptype),
    }
