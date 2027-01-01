"""zenos.recommend.scope - M5: prompt -> scope + recommended reasoning, within a budget
(PLAN.md section 3's ranking order):

1. Where to work - zenos.recommend.search's ported orggraph 0.2.0 scope search (rare-word idf^2
   ranking, exact name/dotted-path/endpoint anchors, missing-module -> its package, README words
   -> central modules, changelog ranked low) over the company's own file-level CodeEntity nodes,
   with card-embedding cosine similarity (zenos.link.embed/MiniLM; orggraph has no embeddings)
   blended in as an extra signal on top - scaled against the query's own best rare-word score so
   it matters when word overlap is weak without drowning out a strong exact/rare-word match.
   Exact function/class locations (file, line) follow for the matched file.
2. How to finish - the matched file's own test files by name convention (test_<name>, a tests/
   mirror) fused with any test_pattern edges a matched file brought in via M4.
3. Test command - zenos.build.test_command.discover_test_command, run once per repo and cached in
   session state; never rediscovered within a session.
4. Tested paths - imported Path nodes (M4) reachable from a matched file's tasks, resolved=True
   only; unresolved Paths stay in the graph but are never recommended.
5. Skills/KPIs/rules - applies_to edges on the matched scope (none yet for a fresh company).
6. Patent analogies - not attempted here; R&D-only, behind the separate S6 gate.
7. Only new items - session_state["sent"] tracks ids already recommended in this session; a
   repeat prompt about the same scope adds nothing already sent.
8. Confidence-sized, not budget-filled - a match only sends if it scores at least RELEVANCE_RATIO
   of the prompt's own top match, and at most MAX_FILES files go out even then; BUDGET_CHARS is
   the ceiling that score-and-count-sized scope still respects, not the target every prompt fills
   (Mo, 2026-11-30, after measuring every one of 33 real Phase 12 prompts hitting the 9,000-char
   cap before this existed - on the benchmark company's own dense codebase, RELEVANCE_RATIO alone was not enough:
   many files legitimately cluster within it of each other, so MAX_FILES is the real backstop).
9. Same-session follow-ups stay quiet unless they bring new anchors (explicit names not mentioned
   earlier this session) or land in a different area (a repo outside its own earlier top
   matches) - otherwise at most QUIET_FOLLOWUP_MAX_FILES not-yet-sent files above the threshold go
   out, never the rest of an earlier prompt's full matched set, so a same-task follow-up phrased
   differently cannot re-widen the search from wording alone.
"""
from __future__ import annotations

import json
import weakref
from typing import Optional

from zenos.recommend.search import build_index, mentions, search
from zenos.work.git_changes import sibling_test_candidates

BUDGET_CHARS = 9000
BUILD_SCOPE_TOP_K = 25  # the candidate pool build_scope ranks from; BUDGET_CHARS is the real limit
RELEVANCE_RATIO = 0.3  # a match must score >= this fraction of the prompt's own top score to be
                       # sent at all - 9000 chars is the ceiling budget_chars enforces, not a
                       # target every prompt should fill (Mo, 2026-11-30: measured every one of
                       # 33 real Phase 12 prompts hitting the cap before this existed)
AREA_TOP_N = 3  # how many of a prompt's own top matches define "the area" it landed in, for
                # deciding whether a same-session follow-up brought new work
QUIET_FOLLOWUP_MAX_FILES = 3  # fixed, not swept (Mo, 2026-11-30): a follow-up with no new
                              # anchors/area may surface at most this many not-yet-sent files
                              # above the threshold, never the rest of an earlier prompt's
                              # full matched set
PUBLIC_PATTERN_MAX = 3  # Mo, 2026-12-17 (problem_kind matching fix): was 2 ("max 2, ~1,200
                        # characters", C1, 2026-12-13) - now 3, matching the same "top 3" cap
                        # the R&D view's own problem_kind-matching uses (rank_patterns_by_
                        # problem_kind's own default top_k) for the same reason: a match here is
                        # "similar problem", not "the same idea", so a person benefits from
                        # seeing a few candidates, not just the single best guess.
PUBLIC_PATTERN_BUDGET_CHARS = 1200  # budget line, never crowding out real file matches; much
                                    # smaller than BUDGET_CHARS's own 9,000-char overall ceiling
PROBLEM_KIND_SIMILARITY_FLOOR = 0.45  # Mo, 2026-12-17: an ABSOLUTE floor (not RELEVANCE_RATIO's
                                      # relative-to-top-score rule) for matching an in-progress
                                      # task's own prompt text against public PROBLEM_KIND
                                      # embeddings - "similar problem" matching, never "same
                                      # mechanism" (MECHANISM_SIMILARITY=0.60, zenos.public.
                                      # server, stays untouched - that threshold is only for
                                      # pattern-to-pattern same_mechanism/analogy/related edges,
                                      # a completely separate question from this one).
NO_PUBLIC_MATCH_TEXT = "no close match in the public graph yet"  # Mo, 2026-12-17
_model = None


def _embed_model():
    """onnxruntime-based (zenos.recommend.minilm_onnx), not sentence-transformers/torch - keeps
    a real install's default dependencies light (see that module's own docstring for why)."""
    global _model
    if _model is None:
        from zenos.recommend.minilm_onnx import MiniLMOnnx
        _model = MiniLMOnnx()
    return _model


def warm_embed_model():
    """Loads the embed model now, discarding the result - call once at server startup so no
    live request pays this cost (see embed_model_ready's own docstring)."""
    _embed_model()


def embed_model_ready() -> bool:
    """True once _embed_model() has actually loaded - a pure read, triggers no load itself, so a
    health check can report readiness without forcing the very thing it is checking for (Mo,
    2026-12-02: a live /prompt call that has to cold-load this model inside the request pushed
    past the hook client's 10s timeout - the request succeeded server-side, but Claude Code never
    saw the answer. ZenosServer now warms this before serving; callers wait on a /health route
    backed by this function instead of racing the first real request)."""
    return _model is not None


def _file_embeddings(store, repo: str = None):
    import numpy as np

    where = "type = 'CodeEntity' AND part = 'private' AND embedding IS NOT NULL " \
            "AND json_extract_string(body, '$.kind') = 'module'"
    params = []
    if repo:
        where += " AND json_extract_string(body, '$.repo') = ?"
        params.append(repo)
    rows = store.con.execute(f"SELECT id, embedding FROM nodes WHERE {where}", params).fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        return ids, np.zeros((0, 0), dtype="float32")
    return ids, np.array([r[1] for r in rows], dtype="float32")


def _public_pattern_embeddings(store):
    import numpy as np

    rows = store.con.execute(
        "SELECT id, title, body, embedding FROM nodes WHERE type = 'Pattern' AND part = 'public' "
        "AND embedding IS NOT NULL"
    ).fetchall()
    if not rows:
        return [], np.zeros((0, 0), dtype="float32"), {}
    from zenos.share.own_repos import is_own_pattern, own_repo_keys

    own = own_repo_keys(store)
    meta = {r[0]: {"title": r[1], "body": json.loads(r[2]) if r[2] else {}} for r in rows}
    # The one read every pattern suggestion goes through: a team is never shown its own work.
    rows = [r for r in rows if not is_own_pattern(meta[r[0]]["body"], own)]
    ids = [r[0] for r in rows]
    meta = {i: meta[i] for i in ids}
    if not ids:
        return [], np.zeros((0, 0), dtype="float32"), {}
    return ids, np.array([r[3] for r in rows], dtype="float32"), meta


# Mo, 2026-12-17 (performance fix): rank_patterns_by_mechanism was re-embedding the entire
# accepted-pattern pool via the real MiniLM model on EVERY call - confirmed directly, 36s/call
# against the real 8,837-pattern mirror. Every Pattern written as accepted (zenos.public.server's
# own push_route; scripts/bulk_import_real_public_patterns.py) now stores its own real
# "problem_kind_embedding"/"mechanism_embedding" (plain JSON lists of floats, computed once at
# write time from the free local MiniLM model - same convention every other facet field already
# uses as a body field, no new DB column, no paid call) so a query only ever has to embed the
# QUERY text itself (one short string, fast) and do a cheap matrix dot product against an
# in-memory cache of every pattern's own already-computed vector.
#
# One cache entry per live Store object, in a WeakKeyDictionary: an entry dies with its store.
# (Never key this by id(store) - Python reuses ids after garbage collection, so a new store could
# silently read a closed store's patterns.) Built lazily on first use, rebuilt only after
# invalidate_pattern_embedding_cache, which every real write to the pool calls
# (sync_public_patterns, accept_pattern, the bulk import, connecting a repo). A pattern with no stored embedding
# (older data) is embedded on the fly once, at build time - never a fabricated zero-vector.
_pattern_embedding_cache: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def stored_vector(vector) -> list:
    """A facet embedding as it is stored in a pattern body: 6 decimals is below float32 cosine
    noise and more than halves the JSON a mirror sync has to carry."""
    return [round(float(x), 6) for x in vector]


def invalidate_pattern_embedding_cache(store) -> None:
    """Call this right after any real write to the accepted-pattern pool a process might later
    query (a real sync, a real bulk import) - the NEXT query in that same process rebuilds the
    cache fresh instead of scoring against stale/missing data. A no-op if nothing was cached yet
    for this store (e.g. this process never queried it before the write)."""
    _pattern_embedding_cache.pop(store, None)


def _pattern_facet_cache(store) -> dict:
    """Lazy-built, process-local cache: {"meta", "problem_ids", "problem_matrix",
    "mechanism_ids", "mechanism_matrix"} - rebuilt only on first use or after an explicit
    invalidate_pattern_embedding_cache(store) call, never on every query."""
    import numpy as np

    cached = _pattern_embedding_cache.get(store)
    if cached is not None:
        return cached

    ids, _, meta = _public_pattern_embeddings(store)
    model = _embed_model()

    def _facet_matrix(stored_field: str, text_field: str):
        fac_ids, vecs, to_embed_idx, to_embed_texts = [], [], [], []
        for pid in ids:
            body = meta[pid]["body"]
            # popped, not read: the matrix is the one in-memory copy, the body keeps only text
            stored = body.pop(stored_field, None)
            if stored:
                fac_ids.append(pid)
                vecs.append(stored)
                continue
            text = body.get(text_field)
            if text:
                fac_ids.append(pid)
                vecs.append(None)  # placeholder, filled in below from the fallback embed
                to_embed_idx.append(len(vecs) - 1)
                to_embed_texts.append(text)
        if to_embed_texts:
            fresh = model.encode(to_embed_texts, normalize_embeddings=True)
            for j, idx in enumerate(to_embed_idx):
                vecs[idx] = fresh[j]
        matrix = np.array(vecs, dtype="float32") if vecs else np.zeros((0, 384), dtype="float32")
        return fac_ids, matrix

    pk_ids, pk_matrix = _facet_matrix("problem_kind_embedding", "problem_kind")
    mech_ids, mech_matrix = _facet_matrix("mechanism_embedding", "mechanism")

    cached = {"meta": meta, "problem_ids": pk_ids, "problem_matrix": pk_matrix,
             "mechanism_ids": mech_ids, "mechanism_matrix": mech_matrix}
    _pattern_embedding_cache[store] = cached
    return cached


_FACET_FIELDS = ("task_type", "goal", "change_kind")


def filter_patterns_by_facet(store, facet: str, value: str) -> list:
    """[pattern_id, ...] - every locally-mirrored accepted Pattern whose own facet field exactly
    equals value (Mo, 2026-12-16, facet review round 2: "task_type, goal and change_kind are
    categories: use them as exact-match filters in search, with no thresholds"). Straight
    equality, never a cosine/embedding comparison and no relevance_ratio/top_k sizing - these
    three facets are a closed or small vocabulary, not a similarity space, so "search by type"
    means "list the ones that match," not "rank by how close they are." facet must be one of
    task_type/goal/change_kind (domain and workflow are their own, pre-existing free-text
    fields/searches; mechanism gets a real embedding-based search once its own calibration
    pairs are labelled, not this function)."""
    if facet not in _FACET_FIELDS:
        raise ValueError(f"filter_patterns_by_facet: facet must be one of {_FACET_FIELDS}, got {facet!r}")
    ids, _, meta = _public_pattern_embeddings(store)
    return [pid for pid in ids if meta[pid]["body"].get(facet) == value]


def rank_public_patterns(store, prompt: str, top_k: int = PUBLIC_PATTERN_MAX,
                         floor: float = PROBLEM_KIND_SIMILARITY_FLOOR) -> list:
    """[(pattern_id, score, origin_text), ...] - C1's own locally-mirrored accepted patterns
    (zenos.share.pull_public_patterns writes these; this never makes a network call itself, only
    ever reads what's already in private_store), build_scope's own "scope recommendations" line.

    Mo, 2026-12-17 (problem_kind matching fix): an in-progress prompt has no mechanism of its
    own yet (mechanism describes a fix already MADE), so matching it against public mechanisms
    was the wrong question from the start - this now matches the prompt against public PROBLEM_
    KIND embeddings instead (the cached matrix - see _pattern_facet_cache), with an ABSOLUTE
    floor (PROBLEM_KIND_SIMILARITY_FLOOR = 0.45, not the old RELEVANCE_RATIO-relative rule) and
    top_k raised from 2 to 3 (PUBLIC_PATTERN_MAX). origin_text is now "similar problem (score
    X.XXXX)" first - never "same," never a stronger claim than that - with the MATCHED pattern's
    own mechanism/approach/outcome appended as the suggestion content (what to look at), and the
    existing contributor/version/evidence_count attribution (who found it, how many times) kept
    alongside it, not replaced - the original "two installs push similar patterns -> both get it
    recommended with its origin shown" signature behaviour (contributors visible in the origin
    line) is still real and still tested, just extended with the new content, not dropped for it.

    Mo, 2026-12-15 (round 4, still true on the new axis): resolved ranks above unresolved, shown
    as "attempt that did not resolve" for the unresolved case. Mo, 2026-12-16 (facet review
    round 2, still true): real ranks above synthetic as a tie-breaking tier after outcome - a
    pattern with no source_kind at all (this organisation's own private work) is treated as
    real, never penalized; only an EXPLICIT "synthetic_bug" loses this tier."""
    cache = _pattern_facet_cache(store)
    pk_ids, pk_matrix = cache["problem_ids"], cache["problem_matrix"]
    if not pk_ids:
        return []
    vector = _embed_model().encode([prompt], normalize_embeddings=True)[0]
    scores = pk_matrix @ vector
    candidates = [i for i in range(len(pk_ids)) if scores[i] >= floor]
    order = sorted(candidates, key=lambda i: _tiered_outcome_then_source_key(
        cache["meta"][pk_ids[i]]["body"], float(scores[i])))
    out = []
    for i in order[:top_k]:
        body = cache["meta"][pk_ids[i]]["body"]
        contributors = body.get("contributors") or ([body["username"]] if body.get("username") else [])
        version = len(body.get("version_history") or []) or 1
        origin = (f"similar problem (score {scores[i]:.4f}), public graph, contributed by "
                 f"{', '.join(contributors) or 'unknown'} (v{version}, "
                 f"{body.get('evidence_count', 1)} case(s))")
        if body.get("outcome") == "unresolved":
            origin += " - attempt that did not resolve"
        mechanism, approach, outcome = body.get("mechanism"), body.get("approach"), body.get("outcome")
        if mechanism:
            origin += f"; mechanism: {mechanism}"
        if approach:
            origin += f"; approach: {approach}"
        if outcome:
            origin += f"; outcome: {outcome}"
        out.append((pk_ids[i], float(scores[i]), origin))
    return out


def _tiered_outcome_then_source_key(body: dict, score: float) -> tuple:
    """rank_public_patterns's OWN tier order - outcome first, then source_kind, then score - the
    reverse of _tiered_sort_key_real_then_resolved's own order (that one is the R&D view's
    explicit choice; this one is build_scope's own, unchanged since round 4/round 2 - the two
    views answer different questions, so the difference is intentional, not an inconsistency)."""
    return (body.get("outcome") != "resolved", body.get("source_kind") == "synthetic_bug", -score)


def _tiered_sort_key_real_then_resolved(body: dict, score: float) -> tuple:
    """Mo, 2026-12-17 (R&D view): tiered real-above-synthetic then resolved-above-unresolved -
    this view's OWN explicit tier order (source_kind before outcome), the reverse of
    rank_public_patterns's own order; the two views answer different questions (per-prompt scope
    recommendation vs. R&D exploration) and Mo gave this one its own explicit order, so the
    difference is intentional, not an inconsistency to fix."""
    return (body.get("source_kind") == "synthetic_bug", body.get("outcome") != "resolved", -score)


def _card_fields(body: dict) -> dict:
    """The R&D view's own card fields - problem_kind/mechanism/approach/outcome/source_kind/
    contributors/version - shared by every ranking function below so a caller never has to make
    a second lookup just to render a card."""
    return {
        "problem_kind": body.get("problem_kind"), "mechanism": body.get("mechanism"),
        "situation": body.get("situation"), "principle": body.get("principle"),
        "approach": body.get("approach"), "outcome": body.get("outcome"),
        "source_kind": body.get("source_kind"), "contributors": body.get("contributors") or [],
        "version": len(body.get("version_history") or []) or 1,
    }


def rank_patterns_by_mechanism(store, query_text: str, top_k: int = 5,
                               exclude_domain_areas: Optional[list] = None) -> list:
    """Free, local-only (no network call, ever): ranks locally-mirrored accepted Pattern nodes
    by cosine similarity between query_text and each pattern's own mechanism facet, using the
    cached, pre-computed mechanism-embedding matrix (_pattern_facet_cache - see that function's
    own docstring for the real 36s/call performance bug this fixes and how the cache is kept
    fresh). Floor: >= MECHANISM_SIMILARITY, imported from zenos.public.server (not redefined -
    the real 0.60 calibrated across this whole project's mechanism rounds, reused here as the
    single source of truth, and left completely untouched by the 2026-12-17 problem_kind-
    matching fix below - this function and its own threshold still answer "is this mechanism
    like that one," a different question from "is this prompt's problem like that pattern's").

    exclude_domain_areas, if given and non-empty: drops any candidate sharing ANY area tag with
    it - the "different domain" signal "Related approaches in other fields" needs, the same
    zero-shared-area-tags definition zenos.public.server._same_mechanism_and_analogy_edges
    already uses server-side for the live "analogy" edge (reused, not redefined). Its own origin
    text is then deliberately neutral ("a related approach, different domain" - the EXACT
    wording shipped after the same_idea/opposite_choice verdict-classifier gate failed at 7/10
    in the last calibration round; this view must never claim a stronger relationship than that
    calibration supports - never "same idea", never a confirmed analogy).

    Returns [{"id", "score", "origin", ...card fields}, ...] - origin always set, never None, so
    a caller can show it directly without building its own fallback text."""
    from zenos.public.pattern import MECHANISM_SIMILARITY

    if not query_text or not query_text.strip():
        return []
    cache = _pattern_facet_cache(store)
    mech_ids, mech_matrix = cache["mechanism_ids"], cache["mechanism_matrix"]
    if not mech_ids:
        return []
    query_vec = _embed_model().encode([query_text], normalize_embeddings=True)[0]
    scores = mech_matrix @ query_vec

    exclude = set(exclude_domain_areas or [])
    candidates = []
    for i, pid in enumerate(mech_ids):
        score = float(scores[i])
        if score < MECHANISM_SIMILARITY:
            continue
        body = cache["meta"][pid]["body"]
        if exclude and (set(body.get("areas") or []) & exclude):
            continue
        candidates.append((pid, score, body))

    candidates.sort(key=lambda c: _tiered_sort_key_real_then_resolved(c[2], c[1]))
    out = []
    for pid, score, body in candidates[:top_k]:
        origin = f"mechanism cosine {score:.4f}"
        if exclude:
            origin += "; a related approach, different domain"
        out.append({"id": pid, "score": round(score, 4), "origin": origin, **_card_fields(body)})
    return out


def rank_patterns_by_problem(store, query_text: str, top_k: int = 3,
                                  floor: float = PROBLEM_KIND_SIMILARITY_FLOOR,
                                  task_type: Optional[str] = None,
                                  goal: Optional[str] = None,
                                  exclude_domain_areas: Optional[list] = None) -> list:
    """Free, local-only, cached (see _pattern_facet_cache): the public patterns whose problem is
    closest to a task still in progress. query_text is the task's prompt; it is matched against
    each pattern's problem_kind, never against mechanism - an unsolved task has no mechanism yet
    (Mo, 2026-12-17; matching on the full PR/issue text was tried and did worse).

    task_type/goal, when given, are exact-match filters. floor is absolute. exclude_domain_areas
    drops any pattern sharing an area tag with it ("Related approaches in other fields").

    The card shows the matched pattern's own mechanism/approach/outcome; origin always says
    "similar problem (score X.XXXX)", never "same". [] when nothing clears the floor - the
    display layer turns that into NO_PUBLIC_MATCH_TEXT."""
    if not query_text or not query_text.strip():
        return []
    cache = _pattern_facet_cache(store)
    pk_ids, pk_matrix = cache["problem_ids"], cache["problem_matrix"]
    if not pk_ids:
        return []
    query_vec = _embed_model().encode([query_text], normalize_embeddings=True)[0]
    scores = pk_matrix @ query_vec

    exclude = set(exclude_domain_areas or [])
    candidates = []
    for i, pid in enumerate(pk_ids):
        score = float(scores[i])
        if score < floor:
            continue
        body = cache["meta"][pid]["body"]
        if task_type is not None and body.get("task_type") != task_type:
            continue
        if goal is not None and body.get("goal") != goal:
            continue
        if exclude and (set(body.get("areas") or []) & exclude):
            continue
        candidates.append((pid, score, body))

    candidates.sort(key=lambda c: _tiered_sort_key_real_then_resolved(c[2], c[1]))
    out = []
    for pid, score, body in candidates[:top_k]:
        origin = f"similar problem (score {score:.4f})"
        if body.get("outcome") == "unresolved":
            origin += " - attempt that did not resolve"
        if exclude:
            origin += "; a related approach, different domain"
        out.append({"id": pid, "score": round(score, 4), "origin": origin, **_card_fields(body)})
    return out


def _card_similarity(store, prompt: str, repo: str = None) -> dict:
    """{file_id: cosine} against every private file-level CodeEntity embedding (card text if a
    card exists, else the AST facts/outline fallback - whatever M3 already embedded it with).
    {} if nothing is embedded yet, so unit tests with no embeddings never load the model."""
    ids, matrix = _file_embeddings(store, repo=repo)
    if not ids:
        return {}
    vector = _embed_model().encode([prompt], normalize_embeddings=True)[0]
    scores = matrix @ vector
    return dict(zip(ids, (float(s) for s in scores)))


def _too_common(index, term: str) -> bool:
    """Same guard _term_scores already applies when it scores a prompt (a term this common
    contributes ~0 there) - _why()'s own "shared terms" list must use it too, or a word like
    "acme" (present in most of a 5-repo acme-* company's own nodes) gets reported as if it were
    a genuine connection between two unrelated prompts, just because it is not a dictionary
    stopword (Mo, 2026-12-02, found via the item-4 KPI run's free replay: "shared terms: acme"
    was the only non-baseline reason on several false-positive KPI reaches)."""
    total = max(len(index.nodes), 1)
    columns = index.postings.get(term)
    if not columns:
        return False
    df = len(set().union(*columns.values()))
    return total > 500 and df > total * 0.2


def _why(node: dict, terms: list, index=None) -> str:
    from zenos.recommend.textutil import words_of

    node_words = set(words_of(node.get("name", ""))) | set(words_of(node.get("path", ""))) \
        | set(words_of(node.get("text", "")))
    shared = [t for t in terms if t in node_words and not (index and _too_common(index, t))][:6]
    parts = []
    if node.get("note"):
        parts.append(node["note"])
    if shared:
        parts.append("shared terms: " + ", ".join(shared))
    return "; ".join(parts) if parts else "card/embedding similarity"


def _owning_file(node_id: str) -> str:
    return node_id.split("::", 1)[0]


def _has_real_reason(why: str) -> bool:
    """True unless why is the central-module baseline alone, or pure embedding similarity with
    zero term overlap - neither names anything the prompt actually said. A KPI/Skill/Rule reach
    check only cascades into a matched file's own functions/classes when the file itself was
    matched for a real reason (Mo, 2026-12-02: without this, a KPI covering many of a repo's
    functions got surfaced on prompts with no real connection to it - e.g. a client library async-
    client prompt reaching the storage-cost KPI purely because "sure" happened to be a word only
    a plugin repo's README uses among this company's 5 repos, so repos_named() called it
    "named" at weak strength and _why() had nothing else to report)."""
    if why == "card/embedding similarity":
        return False
    if why.startswith("main module of ") and "; " not in why:
        return False
    return True


def rank_where_to_work(store, prompt: str, repo: str = None, top_k: int = 5) -> list:
    """[(file_id, score, why), ...] - the company's own files, ranked by the ported orggraph
    rare-word scope search with card-embedding similarity blended in as an extra signal. A class/
    function/method match credits its own file at the same strength (a prompt naming "collection"
    matches the Collection class, not collections.py's own thin docstring - rolling def-level hits
    up to their file is what actually finds the file, the same way orggraph's own location/line
    lookup does for every kind of hit, not just modules)."""
    index = build_index(store, repo=repo)
    hits, terms = search(index, prompt)
    by_file = {}  # file_id -> (score, best-matching node, for its "why" text)
    for h in hits:
        if h["kind"] == "section":
            continue
        file_id = _owning_file(h["id"])
        if file_id not in index.by_id:
            continue
        if file_id not in by_file or h["score"] > by_file[file_id][0]:
            by_file[file_id] = (h["score"], h)
    rare_scores = [score for score, _ in by_file.values()]
    best_rare = max(rare_scores, default=10.0)
    min_rare = min(rare_scores) if rare_scores else None

    similarity = _card_similarity(store, prompt, repo=repo)
    all_ids = set(by_file) | set(similarity)

    scored = []
    for file_id in all_ids:
        rare_score, node = by_file.get(file_id, (0.0, None))
        node = node or index.by_id.get(file_id)
        if node is None:
            continue
        sim = similarity.get(file_id, 0.0)
        if rare_score > 0:
            # A genuine (even weak) rare-word/anchor match: similarity only adds on top of it.
            final = rare_score + sim * best_rare * 0.5
        elif min_rare is not None:
            # Embedding-only candidate (zero word overlap at all): can still fill an empty slot,
            # but strictly below every genuine match - sim in [0,1] against min_rare*0.5 can never
            # reach min_rare, so it can never displace a real hit from the top_k cut (confirmed on
            # the benchmark: before this guard, embedding-only noise - e.g. unrelated
            # cornice_swagger converters - churned the candidate pool on nearly every prompt; this
            # bounds it to filling genuinely empty room instead).
            final = sim * min_rare * 0.5
        else:
            final = sim * best_rare * 0.5  # no rare-word hits at all - similarity is all there is
        scored.append((file_id, round(final, 4), _why(node, terms, index)))
    scored.sort(key=lambda x: -x[1])
    return scored[:top_k]


def rank_documents(store, prompt: str, repo: str = None, top_k: int = 5) -> list:
    """[(doc_id, score, why), ...] - Document section nodes ranked by the same rare-word search
    (no card-embedding signal: Documents aren't embedded, only CodeEntity file-level nodes are)."""
    index = build_index(store, repo=repo)
    hits, terms = search(index, prompt)
    doc_hits = sorted((h for h in hits if h["kind"] == "section"), key=lambda h: -h["score"])
    return [(h["id"], round(h["score"], 4), _why(h, terms, index)) for h in doc_hits[:top_k]]


def exact_locations(store, file_id: str) -> list:
    """[(node_id, title, kind), ...] function/class/method nodes inside a matched file - M5
    ranking item 1's "exact locations", not used for cross-part lookup (zenos.share.pull)."""
    rows = store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'CodeEntity' AND part = 'private' "
        "AND id LIKE ? AND id != ?",
        [f"{file_id}::%", file_id],
    ).fetchall()
    out = []
    for node_id, title, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        out.append((node_id, title, body.get("kind")))
    return out


def find_test_files(store, file_id: str) -> list:
    """Own-repo test files by naming convention (sibling_test_candidates - test_<name>.py/a
    tests/ mirror, or for a JS-like extension foo.test.ts/foo.spec.ts/__tests__/foo.ts) plus any
    test_pattern edges pulled in via M4 for this file."""
    body = json.loads(store.con.execute(
        "SELECT body FROM nodes WHERE id = ?", [file_id]
    ).fetchall()[0][0])
    path = body.get("file", "")
    repo = body.get("repo", "")
    candidates = sibling_test_candidates(path)
    found = []
    for cand in candidates:
        cid = f"{repo}:{cand}"
        if store.con.execute("SELECT 1 FROM nodes WHERE id = ?", [cid]).fetchall():
            found.append(cid)
    pattern_edges = store.con.execute(
        "SELECT dst FROM edges WHERE src = ? AND type = 'test_pattern'", [file_id]
    ).fetchall()
    found += [r[0] for r in pattern_edges]
    return list(dict.fromkeys(found))


def find_tested_paths(store, file_id: str, top_k: int = 3) -> list:
    """Imported (M4) Path nodes reachable from this file's tasks, resolved=True only."""
    rows = store.con.execute(
        """
        SELECT DISTINCT p.id, p.body FROM edges e1
        JOIN edges e2 ON e2.src = e1.dst AND e2.type = 'imported_from'
        JOIN nodes p ON p.id = e2.dst AND p.type = 'Path'
        WHERE e1.src = ? AND e1.type = 'imported_from'
        """,
        [file_id],
    ).fetchall()
    resolved = [(pid, body) for pid, body in rows if json.loads(body).get("resolved")]
    return [pid for pid, _ in resolved[:top_k]]


def _contains_ancestors(store, node_id: str) -> list:
    """node_id plus every one of its own contains-ancestors (file -> repo, method -> class ->
    file -> repo), walking up one hop at a time - the reach rule (Mo, 2026-12-01): an agent
    touching a node gets every KPI/Objective found anywhere up that chain, not just on the exact
    node it touched."""
    chain = [node_id]
    current = node_id
    while True:
        row = store.con.execute("SELECT src FROM edges WHERE type = 'contains' AND dst = ? LIMIT 1",
                                [current]).fetchone()
        if not row:
            return chain
        current = row[0]
        chain.append(current)


def applies_to(store, scope_ids: list, hide=()) -> list:
    """Skill/Rule/KPI/Objective nodes that reach any id in scope_ids. Skill/Rule reach by a
    direct applies_to edge (area/node_type matching, link_applies_to). KPI/Objective reach by
    walking up scope_ids' own contains-ancestors (repo > file > class > function) and following
    applies_to from there (zenos.manage.attach's own minimal-edge coverage) - an Objective found
    this way also brings its own parent KPI, so "an agent touching a node gets every KPI/
    Objective found by walking up contains edges and following applies_to (and an Objective
    brings its parent KPI)" holds regardless of which level the attachment actually landed on."""
    if not scope_ids:
        return []
    chain_ids = set()
    for node_id in scope_ids:
        chain_ids.update(_contains_ancestors(store, node_id))
    placeholders = ", ".join("?" for _ in chain_ids)
    rows = store.con.execute(
        f"SELECT DISTINCT src FROM edges WHERE type = 'applies_to' AND dst IN ({placeholders})",
        list(chain_ids),
    ).fetchall()
    found = {r[0] for r in rows}
    if found:
        placeholders2 = ", ".join("?" for _ in found)
        parent_rows = store.con.execute(
            f"SELECT dst FROM edges WHERE type = 'parent' AND src IN ({placeholders2})",
            list(found),
        ).fetchall()
        found.update(r[0] for r in parent_rows)
    if hide:
        found -= _learned_only_from(store, found, set(hide))
    return sorted(found)


def _learned_only_from(store, ids, hide: set) -> set:
    """The skills and rules learned from notes that all came from sessions in `hide` - another team
    run's, so one benchmark run never starts from another's answer (Mo, 2026-12-28)."""
    out = set()
    for node_id in ids:
        node = store.get_node(node_id)
        if not node or node["type"] not in ("Skill", "Rule"):
            continue
        body = json.loads(node["body"] or "{}")
        if body.get("origin") != "notes":
            continue
        sessions = set()
        for note_id in body.get("learned_from") or []:
            note = store.get_node(note_id)
            written_by = json.loads((note or {}).get("body") or "{}").get("session_id")
            if written_by:  # a task's PART note is nobody's work
                sessions.add(written_by)
        if sessions and sessions <= hide:
            out.add(node_id)
    return out


def build_scope(
    private_store, prompt: str, repo: str = None, session_state: dict = None,
    budget_chars: int = BUDGET_CHARS, relevance_ratio: float = RELEVANCE_RATIO,
    max_files: int = BUILD_SCOPE_TOP_K, strict_budget: bool = False,
    prioritize_requirements: bool = False,
) -> dict:
    """Returns {"text": str, "items": [...], "truncated": bool}. session_state, if given, is
    mutated in place: "sent" (ids already recommended), "test_commands" (per-repo cache), and
    "anchors"/"areas" (this session's own explicit names and matched repos so far, for the
    new-work check below).

    budget_chars is a ceiling, not a target (Mo, 2026-11-30): a match only sends if its score is
    at least relevance_ratio of the prompt's own top score - confidence-sized, so a prompt with
    one strong hit does not drag in two dozen weak ones just because there is room in the budget.
    max_files caps how many above-threshold files a prompt that brings new work (see below) may
    surface at all - a second, independent lever from relevance_ratio (a dense codebase can have
    many files cluster within relevance_ratio of each other; max_files is the backstop).

    A follow-up prompt in the same session gets no newly-widened scope unless it brings new
    anchors (explicit file/symbol/endpoint names not named earlier this session) or lands in a
    different area (a repo not among its own earlier top matches) - otherwise it surfaces at most
    QUIET_FOLLOWUP_MAX_FILES not-yet-sent files above the threshold, never the rest of an earlier
    prompt's full matched set (Mo, 2026-11-30: the first cut - restricting a quiet follow-up to
    files already matched earlier this session - still let most of a dense first prompt's whole
    file set back out, since on a topically clustered codebase a same-task follow-up's own search
    re-matches nearly the same files; capping the count directly is what actually bounds it)."""
    session_state = session_state if session_state is not None else {}
    sent = session_state.setdefault("sent", set())
    test_commands = session_state.setdefault("test_commands", {})
    seen_anchors = session_state.setdefault("anchors", set())
    seen_areas = session_state.setdefault("areas", set())
    is_first_prompt = "prompt_index" not in session_state
    session_state["prompt_index"] = session_state.get("prompt_index", 0) + 1

    lines, items, item_info = [], [], {}
    rendered_chars = 0
    omitted_for_budget = False

    def fits(item_id: str, text: str) -> bool:
        if item_id in sent:
            return True
        return rendered_chars + len(text) + (1 if lines else 0) <= budget_chars

    def emit(item_id, text, why=None, score=None):
        nonlocal rendered_chars, omitted_for_budget
        if item_id in sent:
            return False
        if strict_budget and not fits(item_id, text):
            omitted_for_budget = True
            return False
        sent.add(item_id)
        items.append(item_id)
        lines.append(text)
        rendered_chars += len(text) + (1 if len(lines) > 1 else 0)
        item_info[item_id] = {"why": why if why is not None else text, "score": score}
        return True

    def selective_attachment_line(attachment_id: str) -> str:
        node = private_store.get_node(attachment_id) or {}
        node_type = node.get("type", "Graph item")
        title = node.get("title") or attachment_id
        try:
            body = json.loads(node.get("body") or "{}")
        except (TypeError, ValueError):
            body = {}
        summary = str(body.get("text") or "").strip().replace("\n", " ")
        if len(summary) > 420:
            summary = summary[:417].rsplit(" ", 1)[0] + "..."
        prefix = "KPI" if node_type == "KPI" else node_type.lower()
        line = f"[{prefix}] {title}: {summary}" if summary else f"[{prefix}] {title}"
        return f"{line} ({attachment_id})"

    anchors = set(mentions(prompt))
    new_anchors = anchors - seen_anchors
    seen_anchors |= anchors

    # A wide candidate pool, not a strict top-5: orggraph's own build_scope works from ~10-30
    # anchors (plus their related/neighbour expansion) before the character budget below is what
    # actually limits what gets sent - capping this list itself to 5 (its rank_where_to_work's own
    # default, meant for a quick human-readable ranking) left real matches out of the scope
    # entirely on the benchmark even when they ranked respectably, just not top-5.
    matches = rank_where_to_work(private_store, prompt, repo=repo, top_k=BUILD_SCOPE_TOP_K)
    areas = {file_id.split(":", 1)[0] for file_id, _, _ in matches[:AREA_TOP_N]}
    new_area = bool(areas - seen_areas)
    seen_areas |= areas
    brings_new_work = is_first_prompt or bool(new_anchors) or new_area

    threshold = matches[0][1] * relevance_ratio if matches else 0.0
    above_threshold = [m for m in matches if m[1] >= threshold]  # matches is sorted descending
    requirement_attachments = {}
    hidden = (session_state or {}).get("hidden_sessions") or ()
    if prioritize_requirements and brings_new_work:
        prioritized = []
        for file_id, score, why in above_threshold:
            attachments = []
            if _has_real_reason(why):
                locations = exact_locations(private_store, file_id)
                loc_ids = [loc_id for loc_id, _, _ in locations]
                attachments = applies_to(private_store, [file_id] + loc_ids, hide=hidden)
            requirement_attachments[file_id] = attachments
            has_requirement = any((private_store.get_node(aid) or {}).get("type") in ("KPI", "Objective")
                                 for aid in attachments)
            prioritized.append((not has_requirement, file_id, score, why))
        prioritized.sort(key=lambda item: item[0])  # Python sort is stable within each group.
        prioritized_matches = [(file_id, score, why) for _, file_id, score, why in prioritized]
    else:
        prioritized_matches = above_threshold
    if brings_new_work:
        selected = prioritized_matches[:max_files]
    else:
        not_yet_sent = [m for m in above_threshold if m[0] not in sent]
        selected = not_yet_sent[:QUIET_FOLLOWUP_MAX_FILES]

    matched_repos_this_turn = set()
    for file_id, score, why in selected:
        file_line = f"[where to work] {file_id} (score {score}, {why})"
        if strict_budget and not fits(file_id, file_line):
            omitted_for_budget = True
            continue
        matched_repos_this_turn.add(file_id.split(":", 1)[0])
        emit(file_id, file_line, why=why, score=score)
        all_locations = exact_locations(private_store, file_id)
        loc_ids = [loc_id for loc_id, _, _ in all_locations]

        # A selective packet spends its limited budget on attached requirements before code
        # locations/tests. This preserves objective/KPI guidance when a task's matched files
        # reach it, while the full profile keeps its established line order.
        scope_attachments = requirement_attachments.get(file_id)
        if scope_attachments is None and _has_real_reason(why):
            scope_attachments = applies_to(private_store, [file_id] + loc_ids, hide=hidden)
        if strict_budget and scope_attachments:
            # Requirements and operating rules precede lower-value locations and test-file
            # references in the limited packet. Preserve KPI/Objectives first, then skills.
            scope_attachments.sort(key=lambda aid: 0 if (private_store.get_node(aid) or {}).get("type")
                                   in ("KPI", "Objective") else 1)
            for attachment_id in scope_attachments:
                line = selective_attachment_line(attachment_id)
                emit(attachment_id, line, why=f"applies to {file_id}")

        for loc_id, title, kind in all_locations[:10]:
            emit(loc_id, f"  [location] {kind} {title} -> {loc_id}",
                 why=f"{kind} inside {file_id}")
        for test_id in find_test_files(private_store, file_id):
            emit(test_id, f"[how to finish] test: {test_id}", why=f"test file for {file_id}")
        for path_id in find_tested_paths(private_store, file_id):
            emit(path_id, f"[tested path, resolved] {path_id}",
                 why=f"tested path reachable from {file_id}")
        # Not just file_id: a KPI/Skill/Rule/Objective often attaches to a function or class
        # below the matched file (zenos.manage.attach's own coverage collapses to the file only
        # when most of its descendants are targets) - checking file_id alone missed those (Mo,
        # 2026-12-01, found via the real item-4 KPI run: 15 of 17 attached edges sat on
        # individual functions/methods, invisible to a session that matched their file). But only
        # when the file itself was matched for a real reason - a central-module baseline or pure
        # embedding similarity (why has no shared terms, mention, or anchor at all) is too weak a
        # connection to cascade a whole repo's attachment onto an unrelated prompt (Mo,
        # 2026-12-02, found via the real item-4 KPI run's free replay: 3 of 5 other day-3
        # sessions "reached" the KPI this way with zero topical overlap).
        if scope_attachments and not strict_budget:
            for attachment_id in scope_attachments:
                emit(attachment_id, f"[applies to scope] {attachment_id}", why=f"applies to {file_id}")

    if brings_new_work:
        doc_matches = rank_documents(private_store, prompt, repo=repo, top_k=BUILD_SCOPE_TOP_K)
        doc_threshold = doc_matches[0][1] * relevance_ratio if doc_matches else 0.0
        for doc_id, score, why in doc_matches:
            if score < doc_threshold:
                break
            emit(doc_id, f"[document] {doc_id} (score {score}, {why})", why=why, score=score)

    if brings_new_work:
        from zenos.research.integration import recommend
        research_files = [m[0] for m in above_threshold[:3] if _has_real_reason(m[2])]
        for key, score, line in recommend(private_store, prompt, research_files):
            if fits(key, line):
                emit(key, line, why="verified company research", score=score)
        # C1's own small budget line (Mo, 2026-12-13): "~1,200 characters", max 3 since
        # 2026-12-17 - a public
        # pattern is a suggestion of approach, not code to read, so it gets the smallest slice
        # here, never crowding out a real file match. Reads only the local mirror
        # (zenos.share.pull_public_patterns) - no network call on this path, ever.
        pattern_chars = 0
        public_matches = rank_public_patterns(private_store, prompt)
        if not public_matches and _pattern_facet_cache(private_store)["problem_ids"]:
            # only said when there IS a mirror to have searched
            no_match_line = f"[public pattern] {NO_PUBLIC_MATCH_TEXT}"
            if not strict_budget or fits("public:no-match", no_match_line):
                lines.append(no_match_line)
                rendered_chars += len(no_match_line) + (1 if len(lines) > 1 else 0)
            else:
                omitted_for_budget = True
        for pattern_id, score, origin in public_matches:
            line = f"[public pattern] {pattern_id} (score {score:.3f}) - {origin}"
            if pattern_chars + len(line) > PUBLIC_PATTERN_BUDGET_CHARS:
                break
            if strict_budget and not fits(pattern_id, line):
                omitted_for_budget = True
                break
            pattern_chars += len(line)
            emit(pattern_id, line, why=origin, score=score)

    # test command: discover_test_command needs a repo checkout + venv path, which build_scope
    # doesn't have - the caller runs it once per repo (expensive: installs deps, runs pytest) and
    # stores the verified command in session_state["test_commands"][repo]; we only ever read it.
    for repo_name in matched_repos_this_turn:
        cmd = test_commands.get(repo_name)
        if cmd:
            # set by hand (verified), or learned from earlier sessions' passing runs
            label = ("verified" if not cmd.get("learned") else
                     f"passed in {cmd.get('sessions', 1)} earlier session(s)")
            emit(f"test_command:{repo_name}", f"[test command, {label}] {repo_name}: {cmd['cmd']}",
                 why=f"{label} test command for {repo_name}")

    text = "\n".join(lines)
    truncated = omitted_for_budget if strict_budget else len(text) > budget_chars
    if truncated and not strict_budget:
        text = text[:budget_chars]
    return {"text": text, "items": items, "item_info": item_info, "truncated": truncated}
