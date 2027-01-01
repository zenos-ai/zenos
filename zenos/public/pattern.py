"""zenos.public.pattern - turns one of the organisation's own Path nodes into a generic pattern
(Mo, 2026-12-06): "from the Path's step types, the task card's areas, the tests run, the
outcome" - by default, no model call at all. Every input here is already generic by construction
(a step TYPE like "read"/"edit"/"run", never a file name; a task card's own area tags, drawn from
haiku_cards.AREAS's fixed vocabulary, never a company term) - so the privacy check downstream is
a second line of defense, not the only one.

Mo, 2026-12-15 (free round 3): the first two rounds' own calibration pairs showed the patterns
themselves were nearly empty - step_types collapsed to ["touched","touched","tested"]-style
counts, areas always [], outcome always "unknown" - because the benchmark stores predate
the Dec 6-8 step-log work and generate_pattern never pulled in real outcome data even where it
exists. Five richer fields now sit alongside the original ones (kept for backward compatibility
- nothing already reading step_types/tests_run/areas/outcome as a bare string breaks):
- problem_kind: the task card's own intent+areas(+concepts), when a card exists - None otherwise,
  never invented.
- approach: step_types compressed (run-length, consecutive repeats only) into "kind×N → kind...".
- checks: a real test-run count ("3 test run(s)"/"no tests run") - the only "what was tested"
  signal found anywhere in the real data checked; no richer unit/integration "kind" taxonomy
  exists to draw from, so this isn't invented either.
- outcome_detail: {"finished", "tests_passed", "turns", "tokens"} - real numbers/booleans where a
  real source exists (the public Path body's own resolved/steps/est_*_tokens; or explicit score/
  meter dicts a caller who already has a run's own score.json/meter data passes in for the
  session-path case) - None per field with no real source, never a guessed or zeroed value.

generate_pattern (free) assembles the fields directly. generate_pattern_llm (paid, opt-in) asks a
model to turn the same already-generic fields into a more readable approach description - never
anything from the Path/Task that isn't already in the free version's own output, so the model
gains no access to private data the free path doesn't already expose.

Mo, 2026-12-15 (round 4, after labelling the round-3 pairs - 1-17 different, 18 unsure/lean-
different, 19-20 same): four more real fixes.
- The public benchmark harness's own trailing wrap-up exploration (a run of "search" steps at
  the very end of nearly every real trajectory, after the real work is already done) was
  drowning out the real approach - stripped before compression (_strip_trailing_search), events
  shape only.
- The old touched/tested fallback (no real step log at all) now uses the canonical vocabulary
  directly (touched -> edit, tested -> run_tests) instead of leaving two words that were never
  in any of the canonical/family sets, so they never got normalized at all.
- "step_types" is no longer part of the returned dict - approach already replaces it; step_types
  itself stays a local variable, used to build approach, never returned.
- A new generate_problem_kind_llm (paid, opt-in, same discipline as add_llm_description) fills
  problem_kind from a real Haiku call when no task card exists (the benchmark company case) - built only from
  this pattern's own already-generic approach/checks/areas, never raw task text.

Mo, 2026-12-15 (round 4 continued): generate_problem_kind_llm's own output was too thin to be
useful - approach/checks/areas alone collapsed almost every benchmark pattern to the same generic
label. generate_problem_kind_from_task_text_llm takes the REAL task prompt instead (real product/
file/function names and all) and asks the model to actively strip them out, rather than simply
avoid inventing new ones - a different, stricter job, with its own system prompt. The real task
text is sent as input (there's no other way to summarize it); the privacy check still runs on
the OUTPUT before anything is stored, same as every other free-text field in this module.

Mo, 2026-12-16 (C1 extension): one blended embedding mixes category + areas + approach, so two
genuinely different ideas that merely share tags look alike - the exact finding 4 rounds of
calibration already surfaced ("the embedding measures category + workflow shape, not the
specific idea"). Six separate facets, schema and extraction only this round (no thresholds, no
merge-rule change, no typed edges, no concept nodes - those all need real calibration pairs on
this new schema first, which Mo has explicitly not asked for yet):
- task_type: intent (already free, the task card's own field) + language. Checked directly:
  every repo in the 364-pattern calibration population is Python - language carries no real
  differentiation in the current data, stated here plainly rather than invented. "Framework" is
  NOT a separate copy here - haiku_cards.AREAS already has framework-ish categories ("web
  framework", "cli", "database/orm", ...) and duplicating that list under a second facet name
  would add a name, not a new signal - domain (below) already carries it.
- goal: the one thing most being optimised - cost, speed, correctness, security, maintainability
  (a closed 5-word vocabulary). Paid, from the task's own real text (generate_goal_mechanism_llm).
- change_kind: local fix / cross-module / architectural / config / dependency, from the real
  edited-file list's own spread (_change_kind_from_files) - free and deterministic. The real
  file paths are read only to classify; they never appear in the returned value.
- mechanism: HOW the task was solved, in domain-neutral words, no names/files/code - same
  method and length discipline as the real patent purpose/mechanism extraction precedent (an earlier prompt's own "mechanism: how
  the goal is achieved in domain-neutral words, max 20 words ... No product names."). Paid, one
  call combined with goal (generate_goal_mechanism_llm) - same real task text already used for
  problem_kind's own task-text rewrite. Checked directly: the real Path body data (public or
  the benchmark company) has no diff/patch CONTENT anywhere, only file paths - so "from the task + final diff"
  is approximated as "from the task's own real description" this round, not the diff; flagged
  here rather than silently substituted.
- domain: the area words - unchanged (the existing "areas" field; not duplicated under a new
  key, see facet_texts below).
- workflow: the compressed approach - unchanged (the existing "approach" field; same reason).

facet_texts(pattern) builds the plain, ready-to-embed string per facet - the actual 6 separate
embedding vectors are deferred to the calibration round that follows Mo's review of this schema
(building and storing vectors against a schema that might still change the wording of goal/
mechanism would just get redone), not stored by this module yet.

Mo, 2026-12-16 (facet review round 2, after seeing real mechanism output): three more fixes.
- mechanism was describing the general technique/algorithm a task touched (e.g. how Jaro-
  Winkler similarity works), not what THIS task actually changed and why that change fixed the
  bug or achieved the goal - SYSTEM_GOAL_MECHANISM_LLM rewritten to ask for the fix, not the
  underlying concept.
- GOAL_VOCABULARY grew from 5 to 7: "new capability" (adding something that didn't exist
  before) and "extensibility" (making the system easier to extend/plug into in the future) -
  the default rule ("a feature defaults to new capability unless the text says otherwise") is
  real instruction text in the prompt itself, not a silent post-call override.
- change_kind's own "local fix" renamed to "local change" everywhere, and it now also uses a
  real structural signal for new modules/public interfaces: a file whose first real event is
  "create" (from the public events list, never from task text) can push a change to
  "architectural" even below the plain directory-count threshold - see
  _change_kind_from_files's own docstring for the exact (documented, correctable) rule. The benchmark company's
  own session data has no create-vs-edit distinction at all, so this enhancement only applies to
  the public-events Path shape.

task_type/goal/change_kind are categories, not a similarity space - zenos.recommend.scope now
has free, threshold-free exact-match search functions for them (filter_patterns_by_facet), never
a cosine/embedding comparison.

Mo, 2026-12-16 (facet review round 3, standing policy): from this point on, calibration samples
and demo examples are built from real data only (source_kind real_pr or real_session) -
synthetic_bug patterns (SWE-smith's own procedurally-injected bugs) stay in the public graph and
still rank (never auto-excluded from recommendations), just ranked below real ones, same as
before. A new calibration/demo sampling script defaults to real_pr/real_session and requires an
explicit opt-in to also include synthetic_bug - never the other way round again. This followed a
real finding: the original 300-pattern calibration sample (var/calibration_patterns.json) turned
out to be 100% synthetic_bug, because the script that built it only ever looked for a task_run
edge sourced from a Task node - a real "nebius"-sourced AgentRun's own task_run edge is sourced
from a PR node instead (confirmed: e.g. "AnalogJ__lexicon-336" is itself a real, carded PR node,
not a Task node) - every real session was invisible to it by construction, not by missing data.
generate_pattern_from_pr_text below builds the same pattern shape directly from a PR node, for
exactly this reason.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from zenos.public.source_rules import NONE as NO_RULES
from zenos.store.schema import Store

CANONICAL_STEPS = ("search", "read", "edit", "run_tests", "fix")
_EDIT_FAMILY = {"edit", "edit_failed", "create"}
_RUN_FAMILY = {"run", "test", "run_tests"}
_SEARCH_FAMILY = {"hit", "explore", "other", "search"}


def _load_events(body: dict) -> Optional[list]:
    events = body.get("events")
    if events is None:
        return None
    if isinstance(events, str):
        events = json.loads(events)
    return events


def _normalize_step_kinds(kinds: list) -> list:
    """Maps any raw step vocabulary (e.g. the public benchmark's own hit/explore/read/edit/
    edit_failed/create/run/other - real distinct values found in var/public.duckdb) onto the
    canonical 5 words (search, read, edit, run_tests, fix) - the same dynamic rule
    zenos.work.layer._session_step_types already uses: an edit-family step before this path's
    own first run-family step is "edit"; after it, "fix". Already-canonical input passes
    through unchanged (idempotent), so this is safe to apply to any step list, not just the
    public one."""
    out = []
    seen_run = False
    for kind in kinds:
        if kind == "read":
            out.append("read")
        elif kind == "fix":
            out.append("fix")  # already canonical - idempotent regardless of seen_run
        elif kind in _RUN_FAMILY:
            out.append("run_tests")
            seen_run = True
        elif kind in _EDIT_FAMILY:
            out.append("fix" if seen_run else "edit")
        elif kind in _SEARCH_FAMILY:
            out.append("search")
        else:
            out.append("search")  # an unrecognized kind - treat as exploratory, never dropped
    return out


def _strip_trailing_search(step_types: list) -> list:
    """Strips the SWE-agent benchmark harness's own trailing wrap-up exploration - a run of one
    or more "search" steps at the very end of the trajectory, after the real work is already
    done (confirmed: shows up at the end of nearly every real public trajectory checked) - never
    real problem-solving signal, just noise drowning out the real approach in both the display
    and the embedding. Never strips the list down to nothing: a trajectory that is ONLY "search"
    (never got anywhere) is left alone - showing "search x46" is better than showing nothing."""
    if not step_types or all(s == "search" for s in step_types):
        return step_types
    end = len(step_types)
    while end > 0 and step_types[end - 1] == "search":
        end -= 1
    return step_types[:end]


def _compress_steps(step_types: list) -> str:
    """Run-length-encodes CONSECUTIVE repeats only (never globally collapses non-adjacent
    repeats) into "kind×N" segments joined by " -> " - e.g. ["read","read","read","edit","edit",
    "run_tests","fix","run_tests"] -> "read x3 -> edit x2 -> run_tests -> fix -> run_tests". A
    single occurrence has no "x1" suffix."""
    if not step_types:
        return ""
    segments = []
    current, count = step_types[0], 1
    for kind in step_types[1:]:
        if kind == current:
            count += 1
        else:
            segments.append(current if count == 1 else f"{current} x{count}")
            current, count = kind, 1
    segments.append(current if count == 1 else f"{current} x{count}")
    return " -> ".join(segments)


def _problem_kind_from_card(card: Optional[dict]) -> Optional[str]:
    """intent+areas(+up to 2 concepts) - every piece here is drawn from a controlled or
    deliberately-generic-by-prompt-design vocabulary (haiku_cards.py's own AREAS list; intent is
    a narrow real-world vocabulary, "bug" in ~99.8% of real cards checked; concepts are prompted
    to be "specific and reusable across projects", not company-specific) - None when no card
    exists, never invented. The caller still runs this through privacy.find_leaks before storing
    or pushing, same as every other free-text field here - a prompt's own intent doesn't
    guarantee its output never slips."""
    if not card:
        return None
    intent = card.get("intent")
    areas = card.get("areas") or []
    concepts = (card.get("concepts") or [])[:2]
    if not intent and not areas:
        return None
    parts = [p for p in (intent, ", ".join(areas)) if p]
    head = ": ".join(parts)
    return f"{head} - {', '.join(concepts)}" if concepts else head


GOAL_VOCABULARY = ("cost", "speed", "correctness", "security", "maintainability",
                   "new capability", "extensibility")  # Mo, 2026-12-16 (facet review round 2):
# added "new capability" (adding something that didn't exist before) and "extensibility"
# (making the system easier to extend/plug into in the future - a different thing from the
# capability itself). The default rule ("a feature defaults to new capability unless the text
# says otherwise") lives in SYSTEM_GOAL_MECHANISM_LLM's own prompt text below, not as a silent
# post-call override here - the model should reason its way there, not be overridden after the
# fact in a way that could contradict what it actually said.

_DEPENDENCY_BASENAMES = {"requirements.txt", "setup.py", "pyproject.toml", "pipfile", "package.json",
                        "gemfile", "go.mod", "cargo.toml"}
_CONFIG_BASENAMES = {"dockerfile", "makefile"}
_CONFIG_SUFFIXES = (".cfg", ".ini", ".yml", ".yaml")
ARCHITECTURAL_DIR_THRESHOLD = 4  # Mo, 2026-12-16: 4+ distinct top-level directories touched by
# one real change is "architectural", not just "cross-module" - a documented, adjustable
# threshold (no calibration data exists yet to tune this against; a reasonable first cut).


def _top_level_dir(path: str) -> str:
    return path.split("/", 1)[0] if "/" in path else "(root)"


def _drop_benchmark_scratch_files(files: list, rules=None) -> list:
    """Drops the root-level scratch scripts a source's own harness creates beside the real fix
    (its rules say which, zenos.public.source_rules; zenos's own sessions pass none, so nothing
    is dropped). Never drops every file."""
    rules = rules or NO_RULES
    kept = [f for f in files if not rules.is_root_scratch(f)]
    return kept if kept else files


def _created_files_from_events(events: Optional[list]) -> set:
    """Which real files were newly CREATED - their first real event for that file is "create" -
    from the raw pre-normalization events list ([step_num, kind, file] triples; some real/test
    event lists carry only [step_num, kind] with no file at all, handled by treating a missing
    third element as "no file", never an error). A free, deterministic, structural signal (Mo,
    2026-12-16, facet review round 2: "not from the text") - never available for the benchmark company's own
    session data (a flat "files" list only, no create-vs-edit distinction at all), so callers
    there pass created_files=None/empty and get the plain directory-spread rule only."""
    if not events:
        return set()
    first_kind_by_file: dict = {}
    for e in events:
        kind = e[1]
        f = e[2] if len(e) > 2 else None
        if not f or f in first_kind_by_file:
            continue
        first_kind_by_file[f] = kind
    return {f for f, k in first_kind_by_file.items() if k == "create"}


def _change_kind_from_files(files: Optional[list], created_files: Optional[set] = None, rules=None) -> Optional[str]:
    """local change / cross-module / architectural / config / dependency, from the real edited-
    file list's own spread (Mo, 2026-12-16: "from the diff's spread" - checked directly, the
    real Path body data, public or benchmark, has no diff CONTENT anywhere, only file paths, so this
    is spread across files, not line-level diff size - and it is derived ONLY from this
    structural signal, never from task text). The real file paths are read ONLY to classify -
    this function's own return value is always just the category word, the file list itself
    never appears in it or in anything a caller stores from it.

    Checks filename patterns FIRST (a dependency or config file touched is a distinct kind of
    change regardless of how many other files moved alongside it, and this takes priority over
    every other signal below, including a new module) - "dependency"/"config" only ever come
    from a real dependency/config file actually being in the list, never guessed. Then drops
    benchmark-harness scratch files (_drop_benchmark_scratch_files).

    created_files (Mo, 2026-12-16, facet review round 2 - "new modules or public interfaces
    added"): a file whose own first real event is "create" (see _created_files_from_events) is
    genuinely NEW, not merely edited - a structural signal with no exact formula given, so this
    is my own documented choice, correctable: a newly CREATED file counts as "architectural"
    (regardless of the plain directory-count threshold below) when either (a) it sits in a
    top-level directory that has no OTHER file in this change which was merely edited (not
    created) - a genuinely new module, not just a new file dropped into an existing package - or
    (b) it sits at the package's own top level ("(root)") at all, since a new root-level file is
    a new public entry point by construction in this benchmark's own layout. A created file that
    doesn't meet either condition (e.g. a new file added alongside edits inside an existing,
    already-touched module) falls through to the plain spread rule below, same as any edit.

    None when there's no real file list to work from at all - never invented."""
    if not files:
        return None
    basenames = [f.rsplit("/", 1)[-1].lower() for f in files]
    if any(b in _DEPENDENCY_BASENAMES or b.startswith("requirements") for b in basenames):
        return "dependency"
    if any(b in _CONFIG_BASENAMES or b.endswith(_CONFIG_SUFFIXES) for b in basenames):
        return "config"
    real_files = _drop_benchmark_scratch_files(files, rules)
    created_files = created_files or set()
    edited_only_dirs = {_top_level_dir(f) for f in real_files if f not in created_files}
    for f in real_files:
        if f not in created_files:
            continue
        d = _top_level_dir(f)
        if d == "(root)" or d not in edited_only_dirs:
            return "architectural"
    dirs = {_top_level_dir(f) for f in real_files}
    if len(real_files) <= 1 or len(dirs) <= 1:
        return "local change"
    if len(dirs) >= ARCHITECTURAL_DIR_THRESHOLD:
        return "architectural"
    return "cross-module"


def _task_type(card: Optional[dict], language: str = "python") -> Optional[str]:
    """intent + language (Mo, 2026-12-16: "framework" is folded into the existing "domain"
    facet, not duplicated here - see this module's own docstring). language defaults to
    "python" - checked directly, every repo in the real 364-pattern calibration population is a
    Python package, so this carries no real differentiation in the current data; the parameter
    exists so a future, non-Python source can pass its own real language in once one exists.
    None when no card exists - never invented."""
    if not card or not card.get("intent"):
        return None
    return f"{card['intent']}: {language}"


def _source_kind(path_id: str, body: dict, rules=None) -> Optional[str]:
    """"real_pr" / "real_session" / "synthetic_bug" (Mo, 2026-12-16, facet review round 2:
    "tag every public pattern with its source kind"). Free, deterministic, derived only from
    the Path body's own real "source" field and the path_id's own real naming convention -
    never a model call, never guessed. Checked directly against the real public-graph
    population (97,218 AgentRun/Path nodes):
    - body["source"] == "nebius": SWE-bench's own real historical-issue convention
      ("<org>__<repo>-<issue_number>") - "real_session" (a real agent's attempt at a real,
      historical problem).
    - body["source"] == "smith": SWE-smith ids split cleanly into two real kinds by the id
      itself - "pr_<number>" (e.g. "smith:encode__starlette.db5063c2.pr_2711...") traces to a
      REAL historical pull request - "real_session" (same reasoning as nebius: this is still an
      agent's own attempt record, not the PR node itself - that distinction is what separates
      "real_session" from "real_pr", reserved for patterns built directly from a real PR node,
      see generate_pattern_from_pr_text below); the func_pm_*/lm_rewrite/combine_file/
      combine_module ids are SWE-smith's own PROCEDURALLY-INJECTED synthetic bugs - "synthetic_
      bug", never a real historical issue at all.
    - This organisation's own private session Path shape (no "source" field in this sense at
      all, or a benchmark session - callers there pass source_kind through separately,
      see the benchmark's rebuild script and its facet script, both already
      "real_session" uniformly) - None here; this function only classifies the public-benchmark
      Path shape it can actually tell apart."""
    return (rules or NO_RULES).source_kind(path_id, body.get("source"))


def extract_repo_and_pr_number(task_id: str, rules=None) -> Optional[tuple]:
    """(repo, pr_number) from a real PR-derived task id, or None when task_id matches neither
    of the two real naming conventions found in this project's own data (Mo, 2026-12-16: the
    same real historical PR gets captured twice, once under each convention, and must dedup to
    one pattern). Checked directly against real ids:
    - nebius-style: "<org>__<repo>-<pr_number>" (e.g. "pydantic__pydantic-4455",
      "15five__scim2-filter-parser-13" - the repo name can itself contain hyphens, so the PR
      number is always the trailing digit run after the LAST hyphen, never the first).
    - smith-style: "<org>__<repo>.<hash>.pr_<pr_number>" (e.g.
      "pydantic__pydantic.acb0f10f.pr_4455").
    repo is returned as "org/repo" (the same form already stored in the "repo" field alongside
    these patterns in var/calibration_patterns_real_pr_full.json and
    var/calibration_patterns_real_session_1000.json) so it compares directly against that field.
    Splits on the FIRST "__" only (the org/repo separator in both conventions) - a real org name
    containing "__" itself was never observed in the real data checked and would be a separate,
    new problem if it ever occurred, not something to guess around here."""
    return (rules or NO_RULES).repo_and_number(task_id)


def dedup_real_pr_entries(items: list, rules=None) -> list:
    """Groups items (each a dict with "dedup_key_source" - the real id to run
    extract_repo_and_pr_number on - and "pattern") by real (repo, pr_number), merging every
    group of 2+ into one canonical entry: areas are UNIONED (no duplicates, order from first
    appearance), every other field comes wholesale from whichever single group member wins a
    documented tie-break - never field-by-field merged (Mo, 2026-12-16: "the same real PR
    captured by two source datasets... must be one pattern. Match on repo + PR number... keep
    one canonical pattern, and union its area tags" - the general shape was given, not an exact
    per-field formula, so this tie-break is this function's own documented choice):
    1. prefer a member with a real (non-None) mechanism over one without - never pick an
       empty-mechanism entry over a filled one, regardless of source.
    2. among members equally informative on that axis, prefer source_kind == "real_pr" over
       "real_session" - a PR node's own data is the more direct, authoritative representation
       of what the PR actually did; a session record is one agent's own attempt at it.

    An item whose "dedup_key_source" doesn't match either real id convention (extract_repo_
    and_pr_number returns None) is kept as its own standalone entry, never dropped.

    Returns [{"canonical_id", "repo", "pr_number", "absorbed": [{"id", "source_kind"}, ...],
    "pattern"}, ...] - absorbed always lists every original item a canonical entry came from
    (length 1 for a standalone/non-duplicate entry), so a merge is traceable, never silent."""
    groups: dict = {}
    standalone: list = []
    for item in items:
        key = extract_repo_and_pr_number(item["dedup_key_source"], rules)
        if key is None:
            standalone.append(item)
            continue
        groups.setdefault(key, []).append(item)

    def _priority(entry: dict) -> tuple:
        p = entry["pattern"]
        return (bool(p.get("mechanism")), p.get("source_kind") == "real_pr")

    canonical = []
    for (repo, pr_number), members in groups.items():
        winner = max(members, key=_priority)
        areas_union: list = []
        seen: set = set()
        for m in members:
            for a in (m["pattern"].get("areas") or []):
                if a not in seen:
                    seen.add(a)
                    areas_union.append(a)
        merged_pattern = {**winner["pattern"], "areas": areas_union}
        canonical.append({
            "canonical_id": winner["id"], "repo": repo, "pr_number": pr_number,
            "absorbed": [{"id": m["id"], "source_kind": m["pattern"].get("source_kind")} for m in members],
            "pattern": merged_pattern,
        })
    for item in standalone:
        canonical.append({
            "canonical_id": item["id"], "repo": item.get("repo"), "pr_number": None,
            "absorbed": [{"id": item["id"], "source_kind": item["pattern"].get("source_kind")}],
            "pattern": item["pattern"],
        })
    return canonical


def _checks_from_test_count(n: Optional[int]) -> str:
    """"what was tested" (test kind, not file names) - the only real "was testing involved, how
    much" signal found in either the session-path or public-path data checked; no richer unit-
    vs-integration "kind" taxonomy exists anywhere in the real data to draw from, so this isn't
    invented as one."""
    if not n:
        return "no tests run"
    return f"{n} test run(s)"


def generate_pattern(store: Store, path_id: str, task_id: Optional[str] = None,
                     score: Optional[dict] = None, meter: Optional[dict] = None, rules=None) -> dict:
    """{"approach", "areas", "problem_kind", "tests_run", "checks", "outcome", "outcome_detail",
    "task_type", "change_kind", "goal", "mechanism"} (no "step_types" - approach replaces it,
    round 4). goal/mechanism are always None here - free, deterministic callers never see them
    filled; see generate_goal_mechanism_llm for the paid call that fills them from a real task
    text. Raises ValueError if path_id isn't a real Path node.

    score/meter: a caller who already has a benchmark run's own score.json (keyed by task id,
    e.g. {"hidden_passed": int, "hidden_total": int, "finished": bool}) and/or
    zenos.meter.transcripts.session_cost's own result ({"requests": int, cost fields...}) passes
    them in explicitly - this function never goes looking for files on disk itself, keeping it a
    pure function over what it's given or what's already in the Path/Task body."""
    path = store.get_node(path_id)
    if path is None or path["type"] != "Path":
        raise ValueError(f"{path_id} is not a Path node")
    body = json.loads(path["body"]) if path.get("body") else {}

    public_path_body = None  # set when this IS the public benchmark Path shape (for outcome_detail)
    public_events = None  # the raw events list, for _created_files_from_events (change_kind only)
    if body.get("step_types"):
        # This organisation's own session Path shape, with real step-by-step order (Mo,
        # 2026-12-08: zenos.work.layer.write_session_path's own transcript-derived steps -
        # search/read/edit/run_tests/fix).
        step_types = _normalize_step_kinds(body["step_types"])
    elif (events := _load_events(body)) is not None:
        step_types = _normalize_step_kinds([e[1] for e in events])
        step_types = _strip_trailing_search(step_types)
        public_path_body = body
        public_events = events
    else:
        # This organisation's own session Path shape with no step log at all (an older session,
        # recorded before the transcript was available, or write_session_path found nothing) -
        # only the outcome counts, a coarser but still genuine (and still name-free) summary.
        # Mo, 2026-12-15 (round 4): built directly in the canonical vocabulary (edit/run_tests) -
        # the old "touched"/"tested" words were never in any of the canonical/family sets, so
        # they passed straight through unmapped into approach.
        n_files = len(body.get("files") or [])
        n_tests = len(body.get("tests_touched") or [])
        step_types = (["edit"] * n_files) + (["run_tests"] * n_tests)
    tests_run = "run_tests" in step_types

    resolved = body.get("resolved")
    outcome = "resolved" if resolved is True else "unresolved" if resolved is False else "unknown"

    areas = []
    card = None
    task_id = task_id or body.get("task")
    if task_id:
        # Two real, different Task-id conventions found in real data: this organisation's own
        # private session Task nodes are "task:<id>"-prefixed (zenos.work.layer's own
        # convention) while the public benchmark's own Task nodes are bare ids (Mo, 2026-12-15,
        # found building the calibration sample - a bare id prepended with "task:" unprefixed
        # never matched a real public Task node, so every card silently went missing). Try the
        # id exactly as given first, then the other form.
        task = store.get_node(task_id)
        if task is None:
            alt = task_id[len("task:"):] if task_id.startswith("task:") else f"task:{task_id}"
            task = store.get_node(alt)
        if task and task.get("card"):
            card = json.loads(task["card"])
            areas = card.get("areas") or []

    test_run_count = sum(1 for s in step_types if s == "run_tests")
    if public_path_body is not None:
        test_run_count = public_path_body.get("tests_run") or test_run_count

    # change_kind (Mo, 2026-12-16): the real edited-file list's own field name differs by shape
    # - "edited_files" for the public events shape, "files" for this organisation's own session
    # shape (both the real-step-log and the old fallback branches already read "files" for their
    # own n_files count above). "edited_files" is itself a JSON-ENCODED STRING inside the public
    # Path body (the same double-encoding "events"/"gold_files" already have) - found verifying
    # this facet's own real output: an unparsed string iterates character by character, which
    # silently produced a near-constant, meaningless "2 pseudo-dirs" result for almost every
    # real pattern (one for the "/" character itself, one for everything else) rather than a
    # real file-count signal. json.loads it when it's a string, same as _load_events already does.
    if public_path_body is not None:
        edited_files = public_path_body.get("edited_files")
        if isinstance(edited_files, str):
            edited_files = json.loads(edited_files)
        created_files = _created_files_from_events(public_events)
    else:
        edited_files = body.get("files")
        created_files = None  # no create-vs-edit distinction in this shape - see
        # _change_kind_from_files's own docstring
    change_kind = _change_kind_from_files(edited_files, created_files, rules)
    task_type = _task_type(card)

    # outcome_detail: real data only, None per field with no real source (never a guessed/
    # zeroed value - "0 turns" and "don't know" must stay distinguishable).
    finished = tests_passed = turns = tokens = None
    if public_path_body is not None:
        finished = tests_passed = resolved  # the same real SWE-bench-style signal for this data
        turns = public_path_body.get("steps")
        in_tok, out_tok = public_path_body.get("est_input_tokens"), public_path_body.get("est_output_tokens")
        if in_tok is not None or out_tok is not None:
            tokens = (in_tok or 0) + (out_tok or 0)
    if score is not None:
        finished = score.get("finished", finished)
        if score.get("hidden_total"):
            tests_passed = score.get("hidden_passed") == score.get("hidden_total")
    if meter is not None:
        turns = meter.get("requests", turns)
        if "input_tokens" in meter or "output_tokens" in meter:
            tokens = (meter.get("input_tokens") or 0) + (meter.get("output_tokens") or 0)

    return {
        # Mo, 2026-12-15 (round 4): "step_types" itself is no longer published - approach
        # already replaces it and compresses the FULL trajectory (not a truncated slice - a
        # real public run whose first 12 raw steps were all "search" out of 46 was once
        # compressing to "search x12" and silently losing every edit/run_tests/fix step after
        # it; compression already keeps long single-repeat runs short, so there's no need to
        # truncate the input either).
        "approach": _compress_steps(step_types),
        "areas": areas,
        "problem_kind": _problem_kind_from_card(card),
        # C1 extension (Mo, 2026-12-16): task_type/change_kind are free and deterministic,
        # filled here. goal/mechanism need a real task text and a paid call - None here, filled
        # by a caller via generate_goal_mechanism_llm (same convention as problem_kind's own
        # LLM variants - a caller with a real task text and api_key merges the result back in).
        "task_type": task_type,
        "change_kind": change_kind,
        "goal": None,
        "mechanism": None,
        # Mo, 2026-12-16 (facet review round 2): "real_pr" / "real_session" / "synthetic_bug" -
        # free, from the Path body's own real "source" field + path_id's own real naming
        # convention (see _source_kind). None for this organisation's own private session Path
        # shape (no public "source" to classify) - a caller there (e.g. the benchmark company rebuild
        # scripts) sets it separately, since it already knows it's uniformly "real_session".
        "source_kind": _source_kind(path_id, body, rules),
        "tests_run": tests_run,
        "checks": _checks_from_test_count(test_run_count),
        "outcome": outcome,
        "outcome_detail": {"finished": finished, "tests_passed": tests_passed, "turns": turns, "tokens": tokens},
    }


SYSTEM_PATTERN_DESCRIPTION = """You write short, generic descriptions of software engineering \
approaches for a public pattern library. You are given only a sequence of step types (read, \
edit, run, etc.), a list of generic area tags, whether tests ran, and the outcome - never a file \
name, company name, or any other specific detail, because none exists in what you're given. \
Write one or two plain sentences describing the approach generically (e.g. "Explored the \
relevant code, made a targeted edit, then ran the test suite to confirm the fix."). Never invent \
specifics that aren't in the input."""


def _extract_text(message) -> str:
    """The first real text block in a Messages response - never content[0] blindly (Mo,
    2026-12-15, found running the real benchmark rewrite: Haiku's own response can lead with a
    ThinkingBlock, which has no .text attribute at all - content[0] crashed on the very first
    real call). Raises if no text block is present at all (nothing sensible to return then)."""
    for block in message.content:
        if getattr(block, "type", None) == "text":
            return block.text.strip()
    raise ValueError("no text block in the model's response")


def add_llm_description(pattern: dict, api_key: str) -> dict:
    """Adds a "description" sentence to an already-generated pattern, from a real, paid Haiku
    call - never on zenos's own key (api_key is required, used only for this one call). Pure:
    no store, no path/task id - everything it's given is already generic, so this is safe to run
    in the CLI itself (zenos push), not only where the store is open, with no privacy exposure
    beyond generate_pattern's own output."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=150, system=SYSTEM_PATTERN_DESCRIPTION,
        thinking={"type": "disabled"},  # a one-sentence rewrite needs no extended thinking (Mo,
        # 2026-12-15: without this, a ThinkingBlock can consume the whole output budget and
        # leave no text block at all - see _extract_text and generate_problem_kind_llm below)
        messages=[{"role": "user", "content": json.dumps(pattern)}],
    )
    return {**pattern, "description": _extract_text(message)}


def generate_pattern_llm(store: Store, path_id: str, task_id: Optional[str], api_key: str) -> dict:
    """Convenience for same-process callers (tests, anything that already has the store open):
    generate_pattern then add_llm_description in one call."""
    return add_llm_description(generate_pattern(store, path_id, task_id), api_key)


SYSTEM_PROBLEM_KIND_LLM = """You write a short, generic one-line label for a software \
engineering task, for a public pattern library. You are given only a pattern's own approach \
(a compressed step sequence), checks (a test-run count), and area tags - never a file, \
function, class, repo, or company name, because none exists in what you're given. Write \
exactly one line in the shape "<intent word>: <short generic description>" (e.g. "bug: off-by-\
one in a loop boundary", "feature: added a new config option") using a single intent word from \
bug, feature, performance, refactor, docs, test, or other. Never invent a file, function, class, \
repo, or company name - describe only the kind of change implied by the approach and areas \
given. Answer with only that one line, nothing else."""


def generate_problem_kind_llm(pattern: dict, api_key: str) -> str:
    """A real, paid Haiku call to fill problem_kind when no task card exists (never on zenos's
    own key - api_key is required). Pure: the model's own input is built ONLY from fields this
    pattern already exposes for free (approach/checks/areas) - never raw task text, which can
    carry real class/function/company-specific names (same reasoning that already keeps
    generate_pattern itself away from Task.body text in the card case). The caller still runs
    the result through privacy.find_leaks before storing it, same as every other free-text field
    here - a prompt's own intent doesn't guarantee its output never slips."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    content = json.dumps({"approach": pattern.get("approach"), "checks": pattern.get("checks"),
                          "areas": pattern.get("areas")})
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=60, system=SYSTEM_PROBLEM_KIND_LLM,
        thinking={"type": "disabled"},  # a one-line label needs no extended thinking - found
        # running the real benchmark rewrite: a ThinkingBlock was consuming the whole 60-token
        # budget, leaving no text block at all (Mo, 2026-12-15)
        messages=[{"role": "user", "content": content}],
    )
    return _extract_text(message)


SYSTEM_PROBLEM_KIND_FROM_TASK_TEXT_LLM = """You write a short, generic one-line label \
summarizing the KIND of a software engineering task, for a public pattern library shared \
across many unrelated companies and projects. You will be given the REAL task description an \
engineer was asked to work on - it may name a real product, project, package, class, function, \
file, endpoint, or company. You must NEVER repeat any of those specifics in your answer: no \
product name (even if it looks like a generic word), no file path, no function/class/endpoint \
name, no company or package name. Describe only the GENERAL kind of change being asked for, \
abstracted away from the specific project, in the shape "<intent word>: <short generic \
description>" (e.g. "feature: added a new read-only count endpoint to a client library", "bug: \
fixed a permission check on a nested resource"), using one of bug, feature, performance, \
refactor, docs, test, or other as the intent word. Answer with only that one line, nothing \
else."""


def generate_problem_kind_from_task_text_llm(task_text: str, api_key: str) -> str:
    """A real, paid Haiku call that rewrites a REAL, specific task prompt (e.g. a benchmark
    benchmark task's own real description, which can name real endpoints, functions, file paths
    - never already generic the way approach/checks/areas are) into a generic one-line
    problem_kind. Mo, 2026-12-15 (round 4, after seeing generate_problem_kind_llm's own output
    was uninformative - every benchmark pattern came out "other: multi-step code edit..." because
    approach/checks/areas alone carry too little signal): same shape, same model, same
    thinking={"type": "disabled"}/_extract_text discipline as generate_problem_kind_llm, but a
    DIFFERENT, stricter system prompt - this one's job is to actively STRIP real specifics out
    of real prose, not just avoid inventing new ones from already-safe input. The caller must
    still run the result through privacy.find_leaks before storing it - a prompt's own intent
    doesn't guarantee its output never slips, and this call's own input is real, unscrubbed text,
    so that check matters even more here than at the other two call sites in this file."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=100, system=SYSTEM_PROBLEM_KIND_FROM_TASK_TEXT_LLM,
        # 100, not generate_problem_kind_llm's own 60 (Mo, 2026-12-16, found verifying the real
        # output: a real task's own description is richer than approach/checks/areas, so the
        # generic rewrite runs longer too - 60 cut two of the first 13 real outputs off
        # mid-word, e.g. "...and parent-" and "...covering both plug").
        thinking={"type": "disabled"},  # a one-line label needs no extended thinking (see
        # generate_problem_kind_llm's own note - the same ThinkingBlock issue applies here)
        messages=[{"role": "user", "content": task_text}],
    )
    return _extract_text(message)


def estimate_problem_kind_from_task_text_cost(task_texts: list) -> dict:
    """Free cost estimate ONLY - never makes the call. For generate_problem_kind_from_task_text_
    llm, given the real distinct task-prompt texts to rewrite - one Haiku call per distinct
    text (a caller reuses one rewrite across every pattern that shares that task id, so this is
    costed per distinct text, not per pattern using it). A fresh estimate, not
    estimate_problem_kind_rewrite_cost's own number: the input here is a full multi-paragraph
    real task prompt, not a short approach/checks/areas blob, so costing per the REAL character
    count of each real text (not a flat average) is both more accurate and easy to get, since
    the real texts are already in hand before this is ever called."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.10, 0.50
    output_tok_per = 100  # generate_problem_kind_from_task_text_llm's own max_tokens
    per_text = []
    total_cost = 0.0
    for text in task_texts:
        input_tok = (len(SYSTEM_PROBLEM_KIND_FROM_TASK_TEXT_LLM) + len(text)) / CHARS_PER_TOKEN
        cost = input_tok / 1e6 * price_in + output_tok_per / 1e6 * price_out
        per_text.append({"input_tokens": round(input_tok), "cost": round(cost, 6)})
        total_cost += cost
    return {"n_distinct_texts": len(task_texts), "output_tokens_per_call": output_tok_per,
           "per_text": per_text, "total_cost": round(total_cost, 4)}


SYSTEM_GOAL_MECHANISM_LLM = """You analyse a software engineering task for a public pattern \
library shared across many unrelated companies and projects. You will be given the REAL task \
description an engineer was asked to work on - it may name a real product, project, package, \
class, function, file, endpoint, or company. NEVER repeat any of those specifics in your answer. \
Return ONLY one line of compact JSON, no code fences, no other text: \
{"goal":"","mechanism":""}
goal: the ONE thing most being optimised by this task - exactly one of: cost, speed, \
correctness, security, maintainability, new capability, extensibility. "new capability" means \
adding something that did not exist before. "extensibility" means making the system easier to \
extend or plug into in the future (e.g. adding a new hook or plugin point for others to use \
later) - this is different from simply adding the capability itself. If the task is adding a \
new capability and no other goal (cost, speed, correctness, security, maintainability, \
extensibility) is clearly more central to why it was done, prefer "new capability".
mechanism: WHAT WAS CHANGED in this specific task, and WHY that change fixed the bug or \
achieved the goal - never a general explanation of the underlying technique, algorithm, or \
domain concept the task happens to touch (e.g. for a task about string-similarity matching, \
describe the specific fix made to it, not how string-similarity matching works in general). \
Domain-neutral words, max 20 words (e.g. "corrected a boundary check so the last element was no \
longer skipped, fixing results that wrongly excluded it"). No product, file, function, class, or \
company names."""


def generate_goal_mechanism_llm(task_text: str, api_key: str) -> dict:
    """{"goal", "mechanism"} - a real, paid Haiku call from the task's own real text. Same
    _extract_text / thinking={"type": "disabled"} discipline as the other two task-text call
    sites in this file. mechanism's own domain-neutral/length-capped/no-names DISCIPLINE still
    follows the real patent purpose/mechanism extraction precedent - but, since round 2 of
    this facet review (Mo, 2026-12-16), NOT that precedent's own choice of WHAT to describe: a
    patent's "mechanism" describes a general technique; this one describes what THIS task's own
    fix changed and why, which the first version got wrong (it was describing the general
    technique a task happened to touch, e.g. how Jaro-Winkler similarity works, not what the fix
    was) - see SYSTEM_GOAL_MECHANISM_LLM's own text for the real instruction. goal is checked
    against GOAL_VOCABULARY (now 7 values, not the original 5 - "new capability"/"extensibility"
    added) - a response outside it becomes None rather than an 8th, invented category (the
    model's own instruction constrains it to these 7, but a response is still checked, never
    trusted blindly). The caller still runs both fields through privacy.find_leaks before
    storing them - this call's own input is real, unscrubbed text, so that check matters here as
    much as it does for generate_problem_kind_from_task_text_llm."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=100, system=SYSTEM_GOAL_MECHANISM_LLM,
        thinking={"type": "disabled"},
        messages=[{"role": "user", "content": task_text}],
    )
    text = _extract_text(message)
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    goal = data.get("goal")
    return {"goal": goal if goal in GOAL_VOCABULARY else None, "mechanism": data.get("mechanism")}


def estimate_goal_mechanism_cost(task_texts: list) -> dict:
    """Free cost estimate ONLY - never makes the call. One Haiku call per distinct real task
    text (same per-distinct-text efficiency as estimate_problem_kind_from_task_text_cost - a
    caller reuses one goal/mechanism pair across every pattern that shares the same task)."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.10, 0.50
    output_tok_per = 100  # generate_goal_mechanism_llm's own max_tokens
    per_text = []
    total_cost = 0.0
    for text in task_texts:
        input_tok = (len(SYSTEM_GOAL_MECHANISM_LLM) + len(text)) / CHARS_PER_TOKEN
        cost = input_tok / 1e6 * price_in + output_tok_per / 1e6 * price_out
        per_text.append({"input_tokens": round(input_tok), "cost": round(cost, 6)})
        total_cost += cost
    return {"n_distinct_texts": len(task_texts), "output_tokens_per_call": output_tok_per,
           "per_text": per_text, "total_cost": round(total_cost, 4)}


def estimate_goal_mechanism_batch_cost(task_texts: list) -> dict:
    """Same as estimate_goal_mechanism_cost, at the Batch API's 50%-off rate ($0.05/$0.25 per
    MTok, zenos.build.haiku_cards.PRICE_IN/OUT - Mo, 2026-12-16 item 1: "Batch API if it's
    cheaper", which it always is for a bulk job like this). Recomputed from the real per-text
    character counts at the batch rate, not derived by halving estimate_goal_mechanism_cost's
    own ALREADY-ROUNDED total (found while testing: halving a 4-decimal-rounded real-time total
    and re-rounding introduces double-rounding drift - e.g. a real $0.0005 real-time total
    halving to a wrong $0.0003 instead of the true $0.00025 figure's own rounded form)."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.05, 0.25
    output_tok_per = 100  # generate_goal_mechanism_llm's own max_tokens
    per_text = []
    total_cost = 0.0
    for text in task_texts:
        input_tok = (len(SYSTEM_GOAL_MECHANISM_LLM) + len(text)) / CHARS_PER_TOKEN
        cost = input_tok / 1e6 * price_in + output_tok_per / 1e6 * price_out
        per_text.append({"input_tokens": round(input_tok), "cost": round(cost, 6)})
        total_cost += cost
    return {"n_distinct_texts": len(task_texts), "output_tokens_per_call": output_tok_per,
           "per_text": per_text, "total_cost": round(total_cost, 4),
           "rate": "batch (50% off real-time)"}


def submit_goal_mechanism_batch(client, texts_by_id: dict) -> str:
    """Submits one Batch API request per {custom_id: task_text} pair, each asking for the same
    {"goal","mechanism"} JSON generate_goal_mechanism_llm's own real-time call asks for (same
    SYSTEM_GOAL_MECHANISM_LLM, same thinking-disabled discipline) - one real task text per
    request, not batched multiple-items-per-request the way zenos.build.haiku_cards.submit_batch
    batches Haiku cards (that shape fits a short per-item label; this one already returns a full
    JSON object per call, so one real text per request keeps parsing simple and matches what
    generate_goal_mechanism_llm's own real-time callers already expect).

    Returns (batch_id, id_map) - id_map maps the batch's own sanitized custom_id back to the
    real key given in texts_by_id. The Batch API's own custom_id must match
    "^[a-zA-Z0-9_-]{1,64}$" - checked directly, real PR/task ids in this project only ever
    violate that with a literal "." (never any other character), but a blind "." -> "_"
    substitution wouldn't be safely reversible (real ids already contain "_" of their own) -
    so a real id_map is built instead of guessing a reversible substitution."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    id_map = {}
    requests = []
    for i, (real_id, text) in enumerate(texts_by_id.items()):
        cid = f"r{i}"
        id_map[cid] = real_id
        requests.append(Request(
            custom_id=cid,
            params=MessageCreateParamsNonStreaming(
                model="claude-haiku-5-5", max_tokens=100, system=SYSTEM_GOAL_MECHANISM_LLM,
                thinking={"type": "disabled"}, messages=[{"role": "user", "content": text}],
            ),
        ))
    batch = client.messages.batches.create(requests=requests)
    return batch.id, id_map


def wait_for_goal_mechanism_batch(client, batch_id: str, poll_seconds: int = 10,
                                  timeout_seconds: int = 3600):
    """Polls until the batch ends (same shape as zenos.build.haiku_cards.wait_for_batch - a
    separate copy, not a shared import, since that one lives in zenos.build and this module
    doesn't otherwise depend on it)."""
    import time
    start = time.time()
    while True:
        batch = client.messages.batches.retrieve(batch_id)
        if batch.processing_status == "ended":
            return batch
        if time.time() - start > timeout_seconds:
            raise TimeoutError(f"batch {batch_id} did not end within {timeout_seconds}s")
        time.sleep(poll_seconds)


def collect_goal_mechanism_batch_results(client, batch_id: str, id_map: dict) -> dict:
    """{real_id: {"goal", "mechanism"}} for every succeeded request - real_id is id_map's own
    reverse of submit_goal_mechanism_batch's own sanitized custom_id, so a caller never has to
    see or reason about the sanitized form. goal validated against GOAL_VOCABULARY exactly like
    generate_goal_mechanism_llm's own real-time path (never trusted blindly just because it came
    back from a batch instead of a live call). A failed/errored request is simply absent from
    the returned dict - the caller's own loop over its real ids already knows how to treat "no
    result" as "nothing to write", same as any other None case in this file."""
    out = {}
    for result in client.messages.batches.results(batch_id):
        if result.result.type != "succeeded":
            continue
        real_id = id_map.get(result.custom_id)
        if real_id is None:
            continue
        msg = result.result.message
        text = next((b.text for b in msg.content if getattr(b, "type", None) == "text"), None)
        if not text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        goal = data.get("goal")
        out[real_id] = {"goal": goal if goal in GOAL_VOCABULARY else None,
                       "mechanism": data.get("mechanism")}
    return out


def generate_pattern_from_pr_text(pr_id: str, body: dict, card: Optional[dict],
                                  changed_files: Optional[list] = None) -> dict:
    """Builds the same 5-facet-plus pattern shape generate_pattern produces from a Path node,
    but from a real PR node directly (no Path, no step log, no outcome_detail source - a PR
    node's own body has none of those; see this function's own real field-by-field reasoning
    below). Formalizes what C1 facet review round 2 (item 5) first built inline in
    scripts/build_real_pr_calibration_sample.py - promoted here so round 3's full-population
    extraction (and anything reusing a PR's own already-computed goal/mechanism for an
    overlapping real_session pattern) calls one real function, not two copies of the same logic.

    change_kind (Mo, 2026-12-16, item 1 - "PR nodes DO have real file-level data, via edges, not
    the body"): a PR node's own body carries no file list, but its real "changed" edges each
    point to a real CodeEntity id shaped "<repo>:<path>" - strip the "<repo>:" prefix to get the
    real relative path and feed that list through _change_kind_from_files exactly like any other
    real file list in this module (no created-files signal available here - a PR's own edges
    don't distinguish new-file-added from existing-file-edited - so this only ever reaches
    local change/cross-module/architectural/config/dependency via the plain spread rule, never
    the create-signal escalation). None when no changed_files are given at all - never invented.

    goal/mechanism are always None here - paid, filled by a caller with a real PR text and
    api_key (or a batch result), same convention as every other paid facet in this module."""
    return {
        "problem_kind": _problem_kind_from_card(card),
        "areas": (card or {}).get("areas") or [],
        "task_type": _task_type(card),
        "change_kind": _change_kind_from_files(changed_files),
        "approach": None,   # no step log for a PR node
        "checks": None,
        "goal": None,
        "mechanism": None,
        "outcome": "unknown",  # no resolved/merge-status field in a PR node's own body
        "outcome_detail": {"finished": None, "tests_passed": None, "turns": None, "tokens": None},
        "source_kind": "real_pr",
    }


# ---------------------------------------------------------------------- repo-level domain (Mo,
# 2026-12-16, facet review round 6): per-pattern area tags were too noisy for deciding "genuinely
# different domain" in analogy candidates (two patterns from the SAME repo can carry different
# area tags, and two DIFFERENT repos in the same real domain can carry overlapping ones) - a
# REPO-level domain, one per distinct repo, is the real analogy condition from here on. Checked
# directly: var/public.duckdb has no README/description data anywhere (zero Document nodes, no
# description/readme field on Path/Task/Patent/CodeEntity/AgentRun/PR) - so this classifies from
# the repo NAME alone, never raw file/code content.
REPO_DOMAIN_VOCABULARY = (
    "package/build tooling", "data processing", "ML/LLM framework", "web framework",
    "HTTP/API client", "CLI tooling", "parsing/serialization", "scientific computing",
    "testing tooling", "devops/infra", "database/ORM", "security/auth", "docs/text",
    "UI/terminal", "networking", "concurrency/async", "file io/storage", "graphics/game dev",
    "embedded/hardware", "other",
)

SYSTEM_REPO_DOMAIN_LLM = """You classify a software repository into a domain, for a public \
pattern library's cross-domain analogy search. You are given only the repository's own name \
(org/repo) - infer its likely domain from what the name itself suggests. Return ONLY one line \
of compact JSON, no code fences, no other text: {"primary":"","secondary":""}
primary: the ONE domain that best describes what kind of software this repository is - exactly \
one of: """ + ", ".join(REPO_DOMAIN_VOCABULARY) + """. Always required - pick "other" only when \
truly nothing else fits.
secondary: a second domain from the same list if a clear second one applies, or an empty string \
"" if only one domain really fits - never force a secondary that doesn't genuinely apply."""


def generate_repo_domain_llm(repo_name: str, api_key: str) -> dict:
    """{"primary", "secondary"} - a real, paid Haiku call classifying one repo's own domain
    from its name alone (no description/README exists anywhere in this project's real data -
    checked directly). Same _extract_text/thinking-disabled discipline as every other task-text
    call site in this module. primary is validated against REPO_DOMAIN_VOCABULARY - an invalid
    or missing response leaves primary as None rather than inventing a value (primary is
    required when the model DID answer, so an invalid primary is a real parse/validation
    failure, not a legitimate "no domain" case - still never guessed around). secondary is
    validated the same way but may legitimately be None/"" (no forced second domain)."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=60, system=SYSTEM_REPO_DOMAIN_LLM,
        thinking={"type": "disabled"},
        messages=[{"role": "user", "content": repo_name}],
    )
    text = _extract_text(message)
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    primary = data.get("primary")
    secondary = data.get("secondary")
    return {"primary": primary if primary in REPO_DOMAIN_VOCABULARY else None,
           "secondary": secondary if secondary in REPO_DOMAIN_VOCABULARY else None}


def estimate_repo_domain_batch_cost(repo_names: list) -> dict:
    """Free cost estimate ONLY - never makes the call. One Batch API call per distinct repo
    name, at the Batch rate (zenos.build.haiku_cards.PRICE_IN/OUT - 50% off real-time, the same
    rate every bulk job in this module has used since item 1 of facet review round 4)."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.05, 0.25
    output_tok_per = 60  # generate_repo_domain_llm's own max_tokens
    total_cost = 0.0
    for name in repo_names:
        input_tok = (len(SYSTEM_REPO_DOMAIN_LLM) + len(name)) / CHARS_PER_TOKEN
        total_cost += input_tok / 1e6 * price_in + output_tok_per / 1e6 * price_out
    return {"n_distinct_repos": len(repo_names), "output_tokens_per_call": output_tok_per,
           "total_cost": round(total_cost, 4), "rate": "batch (50% off real-time)"}


def submit_repo_domain_batch(client, repo_names: list) -> tuple:
    """Submits one Batch API request per distinct repo name. Returns (batch_id, id_map) -
    id_map maps the batch's own positional custom_id back to the real repo name, same
    "^[a-zA-Z0-9_-]{1,64}$"-safety reasoning as submit_goal_mechanism_batch above (a repo name
    contains "/" and sometimes other punctuation, never safe as a literal custom_id)."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    id_map = {}
    requests = []
    for i, name in enumerate(repo_names):
        cid = f"r{i}"
        id_map[cid] = name
        requests.append(Request(
            custom_id=cid,
            params=MessageCreateParamsNonStreaming(
                model="claude-haiku-5-5", max_tokens=60, system=SYSTEM_REPO_DOMAIN_LLM,
                thinking={"type": "disabled"}, messages=[{"role": "user", "content": name}],
            ),
        ))
    batch = client.messages.batches.create(requests=requests)
    return batch.id, id_map


def collect_repo_domain_batch_results(client, batch_id: str, id_map: dict) -> dict:
    """{repo_name: {"primary", "secondary"}} for every succeeded request, validated against
    REPO_DOMAIN_VOCABULARY exactly like generate_repo_domain_llm's own real-time path - never
    trusted blindly just because it came back from a batch. A failed/errored/unparseable request
    is simply absent from the returned dict."""
    out = {}
    for result in client.messages.batches.results(batch_id):
        if result.result.type != "succeeded":
            continue
        repo_name = id_map.get(result.custom_id)
        if repo_name is None:
            continue
        msg = result.result.message
        text = next((b.text for b in msg.content if getattr(b, "type", None) == "text"), None)
        if not text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        primary = data.get("primary")
        secondary = data.get("secondary")
        out[repo_name] = {"primary": primary if primary in REPO_DOMAIN_VOCABULARY else None,
                          "secondary": secondary if secondary in REPO_DOMAIN_VOCABULARY else None}
    return out


# ------------------------------------------------------------- trivial vs substantive mechanism
# (Mo, 2026-12-16, facet review round 6): "7 of the top 10 were trivial fixes (missing import,
# syntax, docstring)" - a real analogy candidate needs to transfer a real design/logic idea, not
# just "both patches happened to be one line." Mo's own exact definition, used verbatim below.
TRIVIAL_SUBSTANTIVE_VOCABULARY = ("trivial", "substantive")

SYSTEM_TRIVIAL_SUBSTANTIVE_LLM = """You classify a software fix's mechanism as trivial or \
substantive, for a public pattern library's cross-domain analogy search. You are given only \
the mechanism - a short, already-generic description of what was changed and why. Return ONLY \
one line of compact JSON, no code fences, no other text: {"label":"","reason":""}
label: exactly one of "trivial" or "substantive".
trivial = a fix any agent finds without prior knowledge: missing/removed import, typo or \
rename, syntax or delimiter error, docstring or comment placement, formatting, version or \
constant bump, a one-line obvious guard.
substantive = a design or logic idea worth reusing elsewhere: how data flows, caching, \
ordering, retries, validation strategy, concurrency, algorithm or architecture choices.
reason: a short reason (one phrase), explaining the label."""


def generate_trivial_substantive_llm(mechanism_text: str, api_key: str) -> dict:
    """{"label", "reason"} - a real, paid Haiku call classifying one mechanism's own
    triviality, from the mechanism text alone (already generic, no raw task/diff text sent -
    this call's own input was already privacy-checked at the point the mechanism itself was
    written). label is validated against TRIVIAL_SUBSTANTIVE_VOCABULARY - an invalid/missing
    response leaves label as None rather than inventing one."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=80, system=SYSTEM_TRIVIAL_SUBSTANTIVE_LLM,
        thinking={"type": "disabled"},
        messages=[{"role": "user", "content": mechanism_text}],
    )
    text = _extract_text(message)
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    label = data.get("label")
    return {"label": label if label in TRIVIAL_SUBSTANTIVE_VOCABULARY else None,
           "reason": data.get("reason")}


def estimate_trivial_substantive_batch_cost(mechanism_texts: list) -> dict:
    """Free cost estimate ONLY - never makes the call. One Batch API call per distinct real
    mechanism text, at the Batch rate."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.05, 0.25
    output_tok_per = 80  # generate_trivial_substantive_llm's own max_tokens
    total_cost = 0.0
    for text in mechanism_texts:
        input_tok = (len(SYSTEM_TRIVIAL_SUBSTANTIVE_LLM) + len(text)) / CHARS_PER_TOKEN
        total_cost += input_tok / 1e6 * price_in + output_tok_per / 1e6 * price_out
    return {"n_distinct_texts": len(mechanism_texts), "output_tokens_per_call": output_tok_per,
           "total_cost": round(total_cost, 4), "rate": "batch (50% off real-time)"}


def submit_trivial_substantive_batch(client, texts_by_id: dict) -> tuple:
    """Submits one Batch API request per {custom_id: mechanism_text} pair. Returns
    (batch_id, id_map), same shape/safety reasoning as submit_goal_mechanism_batch above."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    id_map = {}
    requests = []
    for i, (real_id, text) in enumerate(texts_by_id.items()):
        cid = f"r{i}"
        id_map[cid] = real_id
        requests.append(Request(
            custom_id=cid,
            params=MessageCreateParamsNonStreaming(
                model="claude-haiku-5-5", max_tokens=80, system=SYSTEM_TRIVIAL_SUBSTANTIVE_LLM,
                thinking={"type": "disabled"}, messages=[{"role": "user", "content": text}],
            ),
        ))
    batch = client.messages.batches.create(requests=requests)
    return batch.id, id_map


def collect_trivial_substantive_batch_results(client, batch_id: str, id_map: dict) -> dict:
    """{real_id: {"label", "reason"}} for every succeeded request, validated against
    TRIVIAL_SUBSTANTIVE_VOCABULARY exactly like generate_trivial_substantive_llm's own real-time
    path. A failed/errored/unparseable request is simply absent from the returned dict."""
    out = {}
    for result in client.messages.batches.results(batch_id):
        if result.result.type != "succeeded":
            continue
        real_id = id_map.get(result.custom_id)
        if real_id is None:
            continue
        msg = result.result.message
        text = next((b.text for b in msg.content if getattr(b, "type", None) == "text"), None)
        if not text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        label = data.get("label")
        out[real_id] = {"label": label if label in TRIVIAL_SUBSTANTIVE_VOCABULARY else None,
                       "reason": data.get("reason")}
    return out


def passes_substantive_cross_domain_filter(trivial_or_substantive_a: Optional[str],
                                           trivial_or_substantive_b: Optional[str],
                                           repo_a: Optional[str], repo_b: Optional[str],
                                           domain_a: Optional[str], domain_b: Optional[str]) -> bool:
    """True only when a pair is a genuine analogy candidate under Mo's own round-6 rule:
    - both patterns classified "substantive" (never "trivial", never unclassified/None);
    - the two patterns are from DIFFERENT repos;
    - the two repos' own PRIMARY domain differs (the repo-level domain rule REPLACES the old
      per-pattern area-tag-mismatch check - Mo's own complaint was that per-pattern tags were
      too noisy/same-repo-prone).
    A missing repo or domain on either side never passes (nothing to compare, never assumed
    "different" by default)."""
    if trivial_or_substantive_a != "substantive" or trivial_or_substantive_b != "substantive":
        return False
    if not repo_a or not repo_b or repo_a == repo_b:
        return False
    if not domain_a or not domain_b or domain_a == domain_b:
        return False
    return True


# ---------------------------------------------------------------- mechanism-pair verdict (Mo,
# 2026-12-16, facet review round 7 - the LAST calibration round): Mo's own labels on round 6's
# top-10 found the real problem the repo-domain rule alone can't fix - "the embedding finds the
# topic, but can't tell same vs opposite" (pairs 1 and 8 were literally opposite design choices
# on the same question, not analogies). A 4-way verdict over the pair's own two mechanism texts
# replaces the cruder same_mechanism/analogy split.
MECHANISM_VERDICT_VOCABULARY = ("same_idea", "opposite_choice", "related_topic", "unrelated")

SYSTEM_MECHANISM_VERDICT_LLM = """You compare two software fixes' own mechanisms, for a public \
pattern library's cross-domain analogy search. You are given two short, already-generic \
mechanism descriptions (A and B) - no file/product/company names are in them. Judge whether B \
represents the same underlying design idea as A, the OPPOSITE choice on the same underlying \
question, a related but distinct topic, or something genuinely unrelated. Return ONLY one line \
of compact JSON, no code fences, no other text: {"verdict":"","reason":""}
verdict: exactly one of:
same_idea - B applies the same real design/logic idea as A (the genuinely useful cross-domain \
case - the two could learn from each other).
opposite_choice - A and B address the same underlying question or tradeoff, but made the \
OPPOSITE decision (e.g. one coerces a value to a plain type, the other preserves the original \
type; one interprets missing timezone info as local time, the other as UTC) - this is NOT the \
same idea, it is a real disagreement worth surfacing as a tradeoff, not an analogy.
related_topic - A and B touch a similar area or concept but are not really the same design \
question (not a strong enough match to call either same_idea or opposite_choice).
unrelated - A and B have nothing meaningful in common beyond surface wording.
reason: a short reason (one phrase) explaining the verdict."""


def generate_mechanism_verdict_llm(mechanism_a: str, mechanism_b: str, api_key: str) -> dict:
    """{"verdict", "reason"} - a real, paid Haiku call comparing two already-generic mechanism
    texts (no raw task/diff text sent - same as generate_trivial_substantive_llm, no new
    privacy exposure). verdict is validated against MECHANISM_VERDICT_VOCABULARY - an
    invalid/missing response leaves verdict as None rather than inventing one."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    content = json.dumps({"A": mechanism_a, "B": mechanism_b})
    message = client.messages.create(
        model="claude-haiku-5-5", max_tokens=100, system=SYSTEM_MECHANISM_VERDICT_LLM,
        thinking={"type": "disabled"},
        messages=[{"role": "user", "content": content}],
    )
    text = _extract_text(message)
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    verdict = data.get("verdict")
    return {"verdict": verdict if verdict in MECHANISM_VERDICT_VOCABULARY else None,
           "reason": data.get("reason")}


def estimate_mechanism_verdict_batch_cost(n_pairs: int, avg_mechanism_chars: int = 150) -> dict:
    """Free cost estimate ONLY - never makes the call. One Batch API call per pair, at the
    Batch rate. avg_mechanism_chars is a reasonable default (real mechanism texts checked
    across this project run well under 200 chars each - two per call, so ~2x that plus the
    system prompt) - a caller with the real texts in hand should pass the real average instead
    of relying on this default."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.05, 0.25
    output_tok_per = 100  # generate_mechanism_verdict_llm's own max_tokens
    input_tok_per = (len(SYSTEM_MECHANISM_VERDICT_LLM) + 2 * avg_mechanism_chars) / CHARS_PER_TOKEN
    cost_per = input_tok_per / 1e6 * price_in + output_tok_per / 1e6 * price_out
    return {"n_pairs": n_pairs, "output_tokens_per_call": output_tok_per,
           "input_tokens_per_pair": round(input_tok_per), "cost_per_pair": round(cost_per, 6),
           "total_cost": round(cost_per * n_pairs, 4), "rate": "batch (50% off real-time)"}


def submit_mechanism_verdict_batch(client, pairs_by_id: dict) -> tuple:
    """pairs_by_id: {real_id: (mechanism_a, mechanism_b)}. Submits one Batch API request per
    pair. Returns (batch_id, id_map), same positional-custom_id safety reasoning as every other
    submit_*_batch in this module (a real_id here is a composite pair key, e.g. "idA|idB" -
    never safe as a literal custom_id)."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    id_map = {}
    requests = []
    for i, (real_id, (mech_a, mech_b)) in enumerate(pairs_by_id.items()):
        cid = f"r{i}"
        id_map[cid] = real_id
        content = json.dumps({"A": mech_a, "B": mech_b})
        requests.append(Request(
            custom_id=cid,
            params=MessageCreateParamsNonStreaming(
                model="claude-haiku-5-5", max_tokens=100, system=SYSTEM_MECHANISM_VERDICT_LLM,
                thinking={"type": "disabled"}, messages=[{"role": "user", "content": content}],
            ),
        ))
    batch = client.messages.batches.create(requests=requests)
    return batch.id, id_map


def collect_mechanism_verdict_batch_results(client, batch_id: str, id_map: dict) -> dict:
    """{real_id: {"verdict", "reason"}} for every succeeded request, validated against
    MECHANISM_VERDICT_VOCABULARY exactly like generate_mechanism_verdict_llm's own real-time
    path. A failed/errored/unparseable request is simply absent from the returned dict."""
    out = {}
    for result in client.messages.batches.results(batch_id):
        if result.result.type != "succeeded":
            continue
        real_id = id_map.get(result.custom_id)
        if real_id is None:
            continue
        msg = result.result.message
        text = next((b.text for b in msg.content if getattr(b, "type", None) == "text"), None)
        if not text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        verdict = data.get("verdict")
        out[real_id] = {"verdict": verdict if verdict in MECHANISM_VERDICT_VOCABULARY else None,
                       "reason": data.get("reason")}
    return out


def facet_texts(pattern: dict) -> dict:
    """{"task_type", "goal", "change_kind", "mechanism", "domain", "workflow"} - the plain,
    ready-to-embed string per facet (Mo, 2026-12-16: "each embedded on its own"). domain and
    workflow are not new fields on the pattern itself - they read the existing areas/approach
    fields under their new facet names rather than duplicating them, since a second copy under
    a new key would add a name, not a new signal. The actual 6 separate embedding vectors are
    deferred to the calibration round that follows Mo's own review of this schema - computing
    and storing them against a schema whose goal/mechanism wording might still change would just
    get redone, so only the text is built here."""
    areas = pattern.get("areas") or []
    return {
        "task_type": pattern.get("task_type"),
        "goal": pattern.get("goal"),
        "change_kind": pattern.get("change_kind"),
        "mechanism": pattern.get("mechanism"),
        "domain": ", ".join(areas) if areas else None,
        "workflow": pattern.get("approach"),
    }


def estimate_pattern_llm_cost(pattern: dict) -> dict:
    """Free - character counting only, same convention as zenos.build.cost_estimate. Standard
    (non-Batch) pricing: this is one real-time call, not a batch of many like Haiku cards -
    $0.10/$0.50 per MTok in/out (zenos.build.haiku_cards.PRICE_IN/OUT are the Batch API's 50%-off
    rate, which doesn't apply here)."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN, OUT_TOKENS_PER_ITEM

    price_in, price_out = 0.10, 0.50
    input_chars = len(SYSTEM_PATTERN_DESCRIPTION) + len(json.dumps(pattern))
    input_tok = input_chars / CHARS_PER_TOKEN
    output_tok = OUT_TOKENS_PER_ITEM
    cost = input_tok / 1e6 * price_in + output_tok / 1e6 * price_out
    return {"input_tokens": round(input_tok), "output_tokens": output_tok, "cost": round(cost, 4)}


def estimate_problem_kind_rewrite_cost(n_patterns: int, avg_input_chars: int = 200) -> dict:
    """Free cost estimate ONLY - never makes the call. For patterns with no task card (so
    _problem_kind_from_card returns None), generate_problem_kind_llm's own real Haiku call fills
    problem_kind from the same free fields (approach/checks/areas) instead - this is the number
    to show before anyone's own key is used for that, same $0.10/$0.50 per-MTok real-time rate as
    estimate_pattern_llm_cost. Mo, 2026-12-15 (round 4): uses SYSTEM_PROBLEM_KIND_LLM's own
    (shorter) system prompt and a 60-token output cap - a real bug in the first version of this
    estimate, which still measured against SYSTEM_PATTERN_DESCRIPTION (a different, longer
    prompt for a different call) and OUT_TOKENS_PER_ITEM (120, sized for a Haiku-card batch item,
    not this one-line label)."""
    from zenos.build.haiku_cards import CHARS_PER_TOKEN

    price_in, price_out = 0.10, 0.50
    output_tok_per = 60  # generate_problem_kind_llm's own max_tokens
    input_tok_per = (len(SYSTEM_PROBLEM_KIND_LLM) + avg_input_chars) / CHARS_PER_TOKEN
    cost_per = input_tok_per / 1e6 * price_in + output_tok_per / 1e6 * price_out
    return {"n_patterns": n_patterns, "input_tokens_per_pattern": round(input_tok_per),
           "output_tokens_per_pattern": output_tok_per, "cost_per_pattern": round(cost_per, 6),
           "total_cost": round(cost_per * n_patterns, 4)}


# Shared by the public server and every zenos that mirrors it (RELEASE_PLAN.md, R5: the open part
# must not need the public server's code). The calibration record is beside the server's other
# thresholds in zenos.public.server.
MECHANISM_SIMILARITY = 0.60
LINK_TYPES = ("related", "same_mechanism", "analogy", "same_principle", "in_area")


def pattern_hash(pattern: dict) -> str:
    """Same convention as zenos.share.pull's own _content_hash: canonical (sort_keys) JSON ->
    sha256 - the same generic pattern always hashes the same, regardless of who pushes it or in
    what key order its fields arrived. (In zenos.public.server until 2027-01-01, where the
    sketchpad's lesson sharing needed it without the hosted server.)"""
    import hashlib
    import json
    canon = json.dumps(pattern, sort_keys=True, default=str)
    return hashlib.sha256(canon.encode()).hexdigest()
