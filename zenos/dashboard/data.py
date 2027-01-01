"""zenos.dashboard.data - read-only query functions behind the dashboard's API routes.

Graph view defaults to file level (PLAN.md's own files, not functions/classes): private
CodeEntity nodes with body.kind == "module" (or no "kind" key - true of every imported public
CodeEntity, which has no function/class granularity to begin with - matches
zenos.share.pull._file_level_embeddings's own reading of that shape). A file expands to its
own contains-children (zenos.build.code's own edge) on request, one level at a time - the
frontend asks again for a class node's id to go one level deeper (methods).

part == "public" marks an accepted reasoning pattern mirrored from the shared public server.
Those public nodes may be shown directly: the API exposes accepted patterns only, and never
another company's private store.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Optional

from zenos.manage.kpi import MANAGED_TYPES
from zenos.meter.transcripts import session_cost, session_ids_under
from zenos.share.own_repos import is_own_pattern, own_repo_keys, repo_keys
from zenos.work import layer

_FILE_LEVEL_SQL = (
    "type = 'CodeEntity' AND (json_extract_string(body, '$.kind') IS NULL "
    "OR json_extract_string(body, '$.kind') = 'module')"
)


def _row(id_, title, type_, body_s, part):
    body = json.loads(body_s) if body_s else {}
    return {"id": id_, "title": title, "type": type_, "part": part, "body": body}


def _graph_type(node_type: str, title: str = "") -> str:
    """Imported sections are shown as documents: "Reasoning" was misleading, it is not what an
    agent reasoned (Mo, 2026-12-22); that is now the Step chain of a checkpoint."""
    return node_type


def _private_knowledge(private_store) -> list:
    rows = private_store.con.execute(
        "SELECT id, title, type FROM nodes WHERE part = 'private' "
        "AND (type = 'Document' OR type IN ('Skill', 'Rule')) ORDER BY created_at, id"
    ).fetchall()
    return [{"id": node_id, "type": _graph_type(node_type, title), "label": title or node_id}
            for node_id, title, node_type in rows]


def _public_pattern_members(private_store, public_store=None, limit: int = 80) -> tuple[list, int]:
    """Read a bounded public pattern slice for graph navigation; the node count stays complete."""
    if public_store is not None:
        total = public_store.con.execute("SELECT count(*) FROM nodes WHERE type = 'Pattern'").fetchone()[0]
        rows = public_store.con.execute(
            "SELECT id, title FROM nodes WHERE type = 'Pattern' ORDER BY created_at DESC LIMIT ?", [limit]
        ).fetchall()
    else:
        where = "part = 'public' AND type = 'Pattern' AND source LIKE 'public_mirror:%'"
        total = private_store.con.execute(f"SELECT count(*) FROM nodes WHERE {where}").fetchone()[0]
        rows = private_store.con.execute(
            f"SELECT id, title FROM nodes WHERE {where} ORDER BY created_at DESC LIMIT ?", [limit]
        ).fetchall()
    members = [{"id": node_id, "type": "Pattern", "label": title or node_id} for node_id, title in rows]
    return members, total


def _graph_public_group(private_store, public_store=None) -> dict:
    members, count = _public_pattern_members(private_store, public_store)
    return {"id": "group:public", "label": "public reasoning patterns", "count": count,
            "members": members, "member_limit": len(members)}


def graph_overview(private_store, public_store=None) -> dict:
    """File-level default view: the company's own files, the imported slice, checkpoints and
    KPIs/skills/rules - everything a manager needs to see without expanding anything."""
    files = [
        _row(id_, title, "CodeEntity", body_s, part) for id_, title, body_s, part in
        private_store.con.execute(
            f"SELECT id, title, body, part FROM nodes WHERE {_FILE_LEVEL_SQL} AND part = 'private'"
        ).fetchall()
    ]
    imported = [
        _row(id_, title, type_, body_s, "public") for id_, title, type_, body_s in
        private_store.con.execute(
            "SELECT id, title, type, body FROM nodes WHERE part = 'public'"
        ).fetchall()
    ]
    checkpoints = [
        _row(id_, title, "Checkpoint", body_s, "private") for id_, title, body_s in
        private_store.con.execute(
            "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint' ORDER BY created_at DESC"
        ).fetchall()
    ]
    managed = [
        _row(id_, title, type_, body_s, "private") for id_, title, type_, body_s in
        private_store.con.execute(
            f"SELECT id, title, type, body FROM nodes WHERE type IN {MANAGED_TYPES}"
        ).fetchall()
    ]
    return {
        "files": files, "imported": imported, "checkpoints": checkpoints, "managed": managed,
        "public_counts": public_counts(public_store) if public_store is not None else None,
    }


def graph_children(private_store, node_id: str) -> list:
    """One level of a node's own contains-children (a file's functions/classes, or a class's
    own methods) - never crosses into the public store, so this only ever expands company code."""
    return [
        _row(id_, title, "CodeEntity", body_s, "private") for id_, title, body_s in
        private_store.con.execute(
            "SELECT n.id, n.title, n.body FROM edges e JOIN nodes n ON n.id = e.dst "
            "WHERE e.src = ? AND e.type = 'contains' ORDER BY n.title", [node_id]
        ).fetchall()
    ]


def public_counts(public_store) -> dict:
    """Counts only, by type - the public part is shared across every company and is never
    rendered node-by-node from here, even when a server has one configured for M4 pulls."""
    if public_store is None:
        return {}
    rows = public_store.con.execute("SELECT type, COUNT(*) FROM nodes GROUP BY type").fetchall()
    return {type_: count for type_, count in rows}


_EXPLORER_MAX_CLUSTERS = 12
_EXPLORER_EXAMPLES_PER_CLUSTER = 3
_EXPLORER_MAX_PATTERNS = 20  # C1 (Mo, 2026-12-15, final): the explorer's own Pattern section,
# sorted by related_count desc so the most-connected approaches (the ones with real neighbours)
# surface first, not a random/insertion-order slice of however many accepted patterns exist.


def public_explorer(public_store, query: Optional[str] = None) -> dict:
    """The public graph's own front door (demo video scene 2/11, Mo, 2026-12-11) - NOT the
    per-company dashboard's own graph view (public_counts' own docstring: never walked node-by-
    node there, so one company can never browse another's private contribution mixed into the
    pool). This is different: the public store's own PRs/Patents/Paths here are Phase 13's own
    public benchmark import, not any company's private work - there is nothing to leak by
    showing them, the same way Phase 13's own dataset was always public. Clusters by each PR's
    own Haiku card["areas"][0] (already computed, S1/S2 - no new embedding clustering needed for
    this): real, cheap, and stable across requests, unlike a live k-means over 8,600+ PRs.

    query, if given, matches against each cluster's own area name, plus its PRs' own card
    concepts/areas and body text (a free, local term-overlap scan, same words_of() helper
    zenos.recommend.search already uses) - the best-matching cluster is returned expanded
    (more examples, scored) as "opened", the rest stay collapsed to name + count.

    "patterns" (Mo, 2026-12-15, C1 final): every accepted Pattern node, each with its own
    related_count - the number of "related" edges (zenos.public.server's own push-time
    creation, score in [RELATED_SIMILARITY_FLOOR, NEAR_DUPLICATE_SIMILARITY)) touching it,
    counted either direction since the edge itself is only ever stored one way. Sorted by
    related_count desc and capped at _EXPLORER_MAX_PATTERNS - the point of showing this at all
    is "N related approaches", so the patterns with real neighbours are the ones worth surfacing
    here, not a random slice of however many accepted patterns exist."""
    if public_store is None:
        return {"counts": {}, "clusters": [], "opened": None, "patterns": []}
    from zenos.recommend.search import query_terms
    from zenos.recommend.textutil import words_of

    counts = public_counts(public_store)
    rows = public_store.con.execute(
        "SELECT id, body, card FROM nodes WHERE type = 'PR' AND card IS NOT NULL"
    ).fetchall()

    by_area: dict = {}
    for node_id, body_s, card_s in rows:
        card = json.loads(card_s) if card_s else {}
        areas = card.get("areas") or []
        if not areas:
            continue
        body = json.loads(body_s) if body_s else {}
        by_area.setdefault(areas[0], []).append({
            "id": node_id, "text": (body.get("text") or "")[:160],
            "concepts": card.get("concepts") or [], "intent": card.get("intent"),
        })

    ordered_areas = sorted(by_area, key=lambda a: -len(by_area[a]))[:_EXPLORER_MAX_CLUSTERS]
    clusters = [{"area": area, "count": len(by_area[area]),
                "examples": by_area[area][:_EXPLORER_EXAMPLES_PER_CLUSTER]} for area in ordered_areas]

    opened = None
    if query:
        terms = set(query_terms(query))
        if terms:
            best_area, best_score = None, 0
            for area in by_area:
                # the area name itself counts for more than one PR's own words - a query that
                # names the cluster directly should win over one that merely shares a generic
                # concept word with a handful of its PRs.
                hay_area = set(words_of(area))
                score = 3 * len(terms & hay_area)
                for item in by_area[area][:50]:  # bounded scan, not the whole pool
                    hay = set(w.lower() for w in item["concepts"]) | set(words_of(item["text"]))
                    score += len(terms & hay)
                if score > best_score:
                    best_area, best_score = area, score
            if best_area:
                opened = {"area": best_area, "count": len(by_area[best_area]), "matched_terms": best_score,
                         "examples": by_area[best_area][:8]}

    related_degree: dict = {}
    for src, dst in public_store.con.execute(
        "SELECT src, dst FROM edges WHERE type = 'related'"
    ).fetchall():
        related_degree[src] = related_degree.get(src, 0) + 1
        related_degree[dst] = related_degree.get(dst, 0) + 1

    pattern_rows = public_store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Pattern' "
        "AND json_extract_string(body, '$.status') = 'accepted'"
    ).fetchall()
    patterns = []
    for node_id, body_s in pattern_rows:
        body = json.loads(body_s) if body_s else {}
        patterns.append({"id": node_id, "problem_kind": body.get("problem_kind"),
                         "related_count": related_degree.get(node_id, 0)})
    patterns.sort(key=lambda p: -p["related_count"])
    patterns = patterns[:_EXPLORER_MAX_PATTERNS]

    return {"counts": counts, "clusters": clusters, "opened": opened, "patterns": patterns}


def open_agents(private_store) -> list:
    """Every open Session (an "agent" currently working) with its own checkpoint chain (its
    "breakpoints") newest first."""
    sessions = private_store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Session' "
        "AND json_extract_string(body, '$.ended') IS NULL ORDER BY created_at DESC"
    ).fetchall()
    out = []
    for node_id, body_s in sessions:
        session_id = node_id.split(":", 1)[1]
        body = json.loads(body_s) if body_s else {}
        chain = private_store.con.execute(
            "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint' "
            "AND json_extract_string(body, '$.session_id') = ? ORDER BY created_at DESC",
            [session_id],
        ).fetchall()
        out.append({
            "session_id": session_id, "dev": body.get("dev"), "task": body.get("task"),
            "workspace": body.get("workspace"),
            "checkpoints": [_row(id_, title, "Checkpoint", b, "private") for id_, title, b in chain],
        })
    return out


def team_status_rows(private_store) -> list:
    return layer.team_status(private_store)


def audit_recent(private_store, limit: int = 20) -> list:
    return private_store.get_audit_log(limit=limit)


def savings_summary(private_store, claude_home, baseline_usd: Optional[float] = None,
                    baseline_range_usd: Optional[list] = None) -> dict:
    """Per session: "after" is this session's own real cost from its transcripts (zenos.meter) -
    the only number that is genuinely per-session. "before" (the company's configured baseline,
    e.g. a same-task run without zenos - Mo's own instruction: "the demo's 'before' is the base
    runs") is a WHOLE-RUN total (one base-repeat sprint), not a per-session figure - multiplying
    it across every session row and summing (the bug this replaces, Mo 2026-12-04: it produced a
    nonsensical "$10.97 total before" and "97% savings" per session) is exactly the kind of false
    saving claim PLAN.md's own §2 warns against. So the baseline is reported once, at the run
    level, next to the real sum of "after" - never per row. baseline_range_usd (optional) is the
    full spread the single baseline was picked from (e.g. the 5 Phase 12 base-repeat totals),
    shown alongside it so one picked repeat is never presented as the whole story."""
    sessions = private_store.con.execute(
        "SELECT id, created_at FROM nodes WHERE type = 'Session' ORDER BY created_at DESC"
    ).fetchall()
    rows = []
    total_after, unpriced = 0.0, 0
    for node_id, created_at in sessions:
        session_id = node_id.split(":", 1)[1]
        cost = session_cost(claude_home, session_id, strict=False)
        after = None if cost["unpriced_requests"] else cost["cost_usd"]
        unpriced += after is None
        total_after += after or 0.0
        rows.append({"session_id": session_id, "created_at": created_at.isoformat() if created_at else None,
                    "after_usd": None if after is None else round(after, 4)})
    if unpriced:
        # A model missing from the price table: no total and no savings claim, since either
        # would leave out what that model cost.
        return {"sessions": rows, "totals": {"after_usd": None, "unpriced_sessions": unpriced}}
    totals = {"after_usd": round(total_after, 4)}
    if baseline_usd is not None:
        totals["before_usd"] = round(baseline_usd, 4)
        totals["savings_usd"] = round(baseline_usd - total_after, 4)
        totals["savings_pct"] = round((baseline_usd - total_after) / baseline_usd * 100, 1) if baseline_usd else None
    if baseline_range_usd:
        totals["baseline_range_usd"] = list(baseline_range_usd)
    return {"sessions": rows, "totals": totals}


def kpi_overview(private_store) -> list:
    """Every KPI/Objective with its own directly-attached nodes (the applies_to edges
    zenos.manage.attach.confirm_attachment writes - the covered subgraph, not the wider
    reach-rule expansion build_scope itself uses) and the devs whose own checkpoints touched one
    of those nodes' own files - the dashboard's own KPI panel: "show the KPI/Objective, its
    covered part of the graph, and the agents that touched it."""
    rows = private_store.con.execute(
        "SELECT id, type, title, body FROM nodes WHERE type IN ('KPI', 'Objective')"
    ).fetchall()
    checkpoints = private_store.con.execute(
        "SELECT body FROM nodes WHERE type = 'Checkpoint'"
    ).fetchall()
    out = []
    for node_id, node_type, title, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        covered = [r[0] for r in private_store.con.execute(
            "SELECT dst FROM edges WHERE type = 'applies_to' AND src = ?", [node_id]
        ).fetchall()]
        covered_files = set()
        for covered_id in covered:
            node = private_store.get_node(covered_id)
            if not node:
                continue
            cbody = json.loads(node["body"]) if node["body"] else {}
            if cbody.get("repo") and cbody.get("file"):
                covered_files.add(cbody["repo"] + "/" + cbody["file"])
        agents = set()
        for (cp_body_s,) in checkpoints:
            cp_body = json.loads(cp_body_s) if cp_body_s else {}
            if covered_files & set(cp_body.get("files") or []):
                dev = cp_body.get("dev")
                if dev:
                    agents.add(dev)
        parent = None
        if node_type == "Objective":
            parent_row = private_store.con.execute(
                "SELECT dst FROM edges WHERE type = 'parent' AND src = ?", [node_id]
            ).fetchone()
            parent = parent_row[0] if parent_row else None
        out.append({"id": node_id, "type": node_type, "title": title, "text": body.get("text"),
                    "parent": parent, "covered": covered, "agents": sorted(agents)})
    return out


def _parse_compliance_target(target: Optional[str]):
    """"{session_id}|{kpi_id1,kpi_id2,...}" (current format) or a bare comma-joined kpi id list
    (legacy entries written before session attribution existed - Mo, 2026-12-04) -> (session_id
    or None, [kpi_id, ...])."""
    target = target or ""
    if "|" in target:
        session_id, kpi_list = target.split("|", 1)
    else:
        session_id, kpi_list = None, target
    return session_id or None, [t.strip() for t in kpi_list.split(",") if t.strip()]


def _summarize_reach(reach: list) -> list:
    """["D: reached 2 sessions, missed 1 (T11), not checked 1 (T8)", ...] - one line per dev,
    exactly the phrasing a manager reads first (Mo, 2026-12-04)."""
    by_dev: dict = {}
    for r in reach:
        by_dev.setdefault(r["dev"], []).append(r)
    summaries = []
    for dev in sorted(by_dev):
        entries = by_dev[dev]
        parts = [f"reached {len(entries)} session" + ("" if len(entries) == 1 else "s")]
        for status, label in (("kept", "kept"), ("missed", "missed"), ("not_checked", "not checked")):
            matching = [e for e in entries if e["status"] == status]
            if matching:
                names = ", ".join(e["task"] or e["session_id"][:8] for e in matching)
                parts.append(f"{label} {len(matching)} ({names})")
        summaries.append(f"{dev}: " + ", ".join(parts))
    return summaries


def manager_kpi_tree(private_store) -> list:
    """Per KPI/Objective: which (dev, session) reached its coverage (a checkpoint's own files
    overlapping a covered file) and each one's real status - kept (a logged compliance pass),
    missed (a logged compliance miss), or not_checked (reached, but no compliance call was ever
    logged for that session - "no miss recorded" is never read as "kept": Mo, 2026-12-04) - plus
    conflicts: every kpi_conflict_refused (an agent refusing a request that works against the
    KPI, citing it - a real control moment, never merged with a "missed" count, since that's
    already visible via reach/reach_summary) that named this KPI, regardless of whether its own
    session also shows up in reach (a refusal session often has no file changes at all, so no
    reach-by-file-touch signal)."""
    rows = private_store.con.execute(
        "SELECT id, type, title, body FROM nodes WHERE type IN ('KPI', 'Objective')"
    ).fetchall()
    checkpoints = private_store.con.execute("SELECT body FROM nodes WHERE type = 'Checkpoint'").fetchall()
    audit_rows = private_store.con.execute(
        "SELECT action, target, actor, details, created_at FROM audit_log "
        "WHERE action IN ('kpi_compliance_miss', 'kpi_compliance_pass', 'kpi_conflict_refused')"
    ).fetchall()

    status_by_session_kpi: dict = {}
    conflicts_by_kpi: dict = {}
    for action, target, actor, details, created_at in audit_rows:
        session_id, kpi_ids = _parse_compliance_target(target)
        for kid in kpi_ids:
            if action == "kpi_compliance_pass" and session_id:
                status_by_session_kpi.setdefault((session_id, kid), "kept")
            elif action == "kpi_compliance_miss":
                if session_id:
                    status_by_session_kpi[(session_id, kid)] = "missed"
                # Not counted as a "conflict" - a miss already shows up via reach/reach_summary
                # ("missed N (task)"). "Conflicts" is reserved for kpi_conflict_refused: the
                # agent catching and refusing a request BEFORE making a bad change, citing the
                # KPI - a distinct, better outcome than a miss, never merged into the same count
                # (Mo, 2026-12-04).
            elif action == "kpi_conflict_refused":
                conflicts_by_kpi.setdefault(kid, []).append({
                    "dev": actor, "reason": details, "session_id": session_id,
                    "created_at": created_at.isoformat() if created_at else None,
                })

    out = []
    for node_id, node_type, title, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        covered = [r[0] for r in private_store.con.execute(
            "SELECT dst FROM edges WHERE type = 'applies_to' AND src = ?", [node_id]
        ).fetchall()]
        covered_files = set()
        for covered_id in covered:
            node = private_store.get_node(covered_id)
            if not node:
                continue
            cbody = json.loads(node["body"]) if node["body"] else {}
            if cbody.get("repo") and cbody.get("file"):
                covered_files.add(cbody["repo"] + "/" + cbody["file"])

        reach, seen_sessions = [], set()
        for (cp_body_s,) in checkpoints:
            cp_body = json.loads(cp_body_s) if cp_body_s else {}
            session_id = cp_body.get("session_id")
            if not session_id or session_id in seen_sessions:
                continue
            if not (covered_files & set(cp_body.get("files") or [])):
                continue
            seen_sessions.add(session_id)
            status = status_by_session_kpi.get((session_id, node_id), "not_checked")
            reach.append({"dev": cp_body.get("dev"), "task": cp_body.get("task"),
                         "session_id": session_id, "status": status})
        reach.sort(key=lambda r: (r["dev"] or "", r["task"] or ""))

        parent = None
        if node_type == "Objective":
            parent_row = private_store.con.execute(
                "SELECT dst FROM edges WHERE type = 'parent' AND src = ?", [node_id]
            ).fetchone()
            parent = parent_row[0] if parent_row else None

        out.append({
            "id": node_id, "type": node_type, "title": title, "text": body.get("text"),
            "parent": parent, "covered": covered,
            "agents": sorted({r["dev"] for r in reach if r["dev"]}),
            "reach": reach, "reach_summary": _summarize_reach(reach),
            "conflicts": conflicts_by_kpi.get(node_id, []),
        })
    return out


def manager_agents_summary(private_store, claude_home: Optional[str] = None,
                           finished_tasks: Optional[set] = None) -> list:
    """Cost and progress per agent (dev), with their tool/model - the Manager view's own agent
    roster, aggregated across every session of the chosen run."""
    by_dev: dict = {}
    for s in run_sessions(private_store, claude_home, finished_tasks=finished_tasks):
        dev = s["dev"] or "?"
        entry = by_dev.setdefault(dev, {"dev": dev, "tool": s["tool"], "model": s["model"],
                                        "sessions": 0, "cost_usd": 0.0, "turns": 0,
                                        "tasks": set(), "finished_count": 0})
        entry["sessions"] += 1
        entry["cost_usd"] += s["cost_usd"] or 0.0
        entry["turns"] += s["turns"] or 0
        if s["task"]:
            entry["tasks"].add(s["task"])
        if s["finished"]:
            entry["finished_count"] += 1
    out = []
    for entry in by_dev.values():
        out.append({**entry, "cost_usd": round(entry["cost_usd"], 6), "tasks": sorted(entry["tasks"])})
    return sorted(out, key=lambda e: e["dev"])


def manager_coverage_map(private_store) -> list:
    """Repo-level coverage: total private files vs. how many are covered by some KPI/Objective/
    Skill/Rule, reached directly or through a contains-descendant (a function/class below the
    file) - a few rows (one per repo), never the 215-file list (Mo, 2026-12-03)."""
    files = private_store.con.execute(
        f"SELECT id, body FROM nodes WHERE {_FILE_LEVEL_SQL} AND part = 'private'"
    ).fetchall()
    covered_targets = {r[0] for r in private_store.con.execute(
        "SELECT DISTINCT dst FROM edges WHERE type = 'applies_to'"
    ).fetchall()}
    by_repo: dict = {}
    for file_id, body_s in files:
        body = json.loads(body_s) if body_s else {}
        repo = body.get("repo") or file_id.split(":", 1)[0]
        descendants = {r[0] for r in private_store.con.execute(
            "SELECT dst FROM edges WHERE type = 'contains' AND src = ?", [file_id]
        ).fetchall()}
        is_covered = bool(covered_targets & ({file_id} | descendants))
        entry = by_repo.setdefault(repo, {"repo": repo, "total": 0, "covered": 0})
        entry["total"] += 1
        entry["covered"] += 1 if is_covered else 0
    return sorted(by_repo.values(), key=lambda r: r["repo"])


def manager_overview(private_store, claude_home: Optional[str] = None,
                     finished_tasks: Optional[set] = None) -> dict:
    """Everything the Manager view's own summary tab needs in one call."""
    return {
        "kpi_tree": manager_kpi_tree(private_store),
        "agents": manager_agents_summary(private_store, claude_home, finished_tasks=finished_tasks),
        "coverage_map": manager_coverage_map(private_store),
        "orphaned": orphaned_attachments(private_store),
    }


def orphaned_attachments(private_store) -> list:
    """applies_to/parent edges Store.find_orphaned_applies_to() finds whose target node no
    longer exists (delete_repo keeps the edge rather than dropping it when a reindex renames or
    removes the function it was attached to) - the dashboard's own review list, so a manager
    resolves each one instead of the attachment silently losing coverage."""
    out = []
    for src, dst, edge_type in private_store.find_orphaned_applies_to():
        src_node = private_store.get_node(src)
        out.append({"src": src, "src_title": src_node["title"] if src_node else src,
                    "dst": dst, "type": edge_type})
    return out


def read_finished_tasks(store_path) -> Optional[set]:
    """The sibling summary.json's own "finished_tasks" list, next to a run's store.duckdb - the
    same generic bench-harness convention zenos.demo.runner's own cmd_summary already writes
    (PLAN.md's "done when" scoring), read here only to label a run's own sessions "finished or
    not" - never computed in here. None if there's no summary.json (a live or never-scored run)."""
    from pathlib import Path

    summary_path = Path(store_path).with_name("summary.json")
    if not summary_path.exists():
        return None
    try:
        summary = json.loads(summary_path.read_text())
    except (ValueError, OSError):
        return None
    finished = summary.get("finished_tasks")
    return set(finished) if finished is not None else None


def run_sessions(private_store, claude_home: Optional[str] = None,
                 finished_tasks: Optional[set] = None) -> list:
    """Every session of this run, ended or not - the chosen-run timeline (Mo, 2026-12-03): unlike
    open_agents() above (which only shows a currently-open agent, the live-server sense of
    "agent"), a chosen run is usually a finished historical run, so every one of its sessions
    belongs on the timeline. "turns" is this session's own real assistant-request count from its
    Claude Code transcripts (zenos.meter.transcripts) - a close, honestly-labelled proxy for the
    CLI's own num_turns, not that exact field (the transcript alone can't recover it)."""
    sessions = private_store.con.execute(
        "SELECT id, body, created_at FROM nodes WHERE type = 'Session' ORDER BY created_at"
    ).fetchall()
    out = []
    for node_id, body_s, created_at in sessions:
        session_id = node_id.split(":", 1)[1]
        body = json.loads(body_s) if body_s else {}
        chain = private_store.con.execute(
            "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint' "
            "AND json_extract_string(body, '$.session_id') = ? ORDER BY created_at DESC",
            [session_id],
        ).fetchall()
        cost = session_cost(claude_home, session_id, strict=False) if claude_home else {}
        if cost.get("unpriced_requests"):
            cost = {**cost, "cost_usd": None}  # no partial cost shown as if it were the whole
        task = body.get("task")
        out.append({
            "session_id": session_id, "dev": body.get("dev"), "task": task, "title": body.get("title"),
            "workspace": body.get("workspace"),
            "tool": body.get("tool", "Claude Code"), "model": body.get("model"),
            "created_at": created_at.isoformat() if created_at else None,
            "ended": body.get("ended"),
            "cost_usd": round(cost["cost_usd"], 6) if cost.get("cost_usd") is not None else None,
            "turns": cost.get("requests") or body.get("asked"),
            "finished": (task in finished_tasks) if (finished_tasks is not None and task) else None,
            "checkpoints": [_row(id_, title, "Checkpoint", b, "private") for id_, title, b in chain],
        })
    return out


def session_detail(private_store, session_id: str, claude_home: Optional[str] = None,
                   finished_tasks: Optional[set] = None) -> Optional[dict]:
    """Click-a-session detail: what it received and why (recommended context with match reasons -
    never called "path" in the UI), its checkpoint chain, current team status, and what it did
    (files from its own checkpoints' real diffs) plus its outcome."""
    RECOMMENDED_DISPLAY_CAP = 30  # a real session's own full injected list can run into the
    # hundreds across many prompts (every matched file's own locations, test files, tested
    # paths...) - too long to show in one panel; same kind of display cap reasoning_graph()
    # already applies, ranked by score so the strongest matches are never the ones cut.
    session = layer.get_session(private_store, session_id)
    if session is None:
        return None
    injected_detail = session.get("injected_detail") or {}
    injected = session.get("injected") or []
    ranked = sorted(injected, key=lambda i: -(injected_detail.get(i, {}).get("score") or 0))
    recommended = []
    for item_id in ranked[:RECOMMENDED_DISPLAY_CAP]:
        detail = injected_detail.get(item_id, {})
        node = private_store.get_node(item_id)
        recommended.append({
            "id": item_id, "title": node["title"] if node else item_id,
            "type": node["type"] if node else None,
            "why": detail.get("why"), "score": detail.get("score"),
        })
    chain = private_store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint' "
        "AND json_extract_string(body, '$.session_id') = ? ORDER BY created_at DESC",
        [session_id],
    ).fetchall()
    checkpoints = [_row(id_, title, "Checkpoint", b, "private") for id_, title, b in chain]
    files_touched = sorted({f for _, _, b in chain for f in (json.loads(b).get("files") or [])})
    cost = session_cost(claude_home, session_id) if claude_home else {}
    task = session.get("task")
    return {
        "session_id": session_id, "dev": session.get("dev"), "task": task,
        "workspace": session.get("workspace"),
        "recommended_context": recommended, "recommended_context_total": len(injected),
        "checkpoints": checkpoints,  # each checkpoint's own open_text names tests touched, if any
        "team_status": team_status_rows(private_store),
        "files_touched": files_touched,
        "cost_usd": round(cost["cost_usd"], 6) if cost.get("cost_usd") is not None else None,
        "turns": cost.get("requests"),
        "finished": (task in finished_tasks) if (finished_tasks is not None and task) else None,
    }


def imported_slice_recommended(private_store, own_repos: Optional[set] = None) -> list:
    """Only part='public' nodes that were actually recommended to some session (appear in its own
    injected_detail), each with its own reason and score - never the raw pulled-in slice, which
    can hold hundreds of nodes no agent ever used (Mo, 2026-12-03: "do not list the raw slice").
    own_repos (config["repos"].keys() - the company's own repo names) is excluded defensively,
    even though zenos.share.pull's own import step should already exclude them for a slice pulled
    with the same own_repos set."""
    own_repos = own_repo_keys(private_store) | repo_keys(own_repos or [])
    sessions = private_store.con.execute("SELECT body FROM nodes WHERE type = 'Session'").fetchall()
    best: dict = {}
    for (body_s,) in sessions:
        body = json.loads(body_s) if body_s else {}
        for item_id, info in (body.get("injected_detail") or {}).items():
            score = info.get("score") or 0
            if item_id not in best or score > (best[item_id].get("score") or 0):
                best[item_id] = {"why": info.get("why"), "score": info.get("score")}
    if not best:
        return []
    placeholders = ", ".join("?" for _ in best)
    rows = private_store.con.execute(
        f"SELECT id, title, type, body FROM nodes WHERE part = 'public' AND id IN ({placeholders})",
        list(best.keys()),
    ).fetchall()
    out = []
    for node_id, title, node_type, body_s in rows:
        body = json.loads(body_s) if body_s else {}
        if is_own_pattern(body, own_repos):
            continue
        out.append({"id": node_id, "title": title, "type": node_type,
                    "why": best[node_id]["why"], "score": best[node_id]["score"]})
    out.sort(key=lambda r: -(r["score"] or 0))
    return out


def _own_repos(private_store) -> list:
    rows = private_store.con.execute(
        "SELECT DISTINCT json_extract_string(body, '$.repo') FROM nodes "
        "WHERE type = 'CodeEntity' AND part = 'private'"
    ).fetchall()
    return sorted(r[0] for r in rows if r[0])


def graph_focus(private_store, public_store, focus_id: str) -> Optional[dict]:
    """Focus + context, not the whole graph (Mo, 2026-12-04): one node at the centre (a session,
    KPI/Objective, agent, or R&D pattern - or the synthetic "run:overview" when nothing is
    selected yet) with its own direct neighbours, plus everything further out collapsed into
    group nodes with counts - expandable (their real members are included right here, small by
    construction: other sessions, other KPIs, other agents, other patterns, other company
    repos) except the public pool, which only ever shows a count. Returns None for an unknown
    focus id."""
    if focus_id == "run:overview":
        return _focus_overview(private_store, public_store)
    if focus_id.startswith("session:"):
        return _focus_session(private_store, public_store, focus_id.split(":", 1)[1])
    if focus_id.startswith("kpi:") or focus_id.startswith("objective:"):
        return _focus_kpi(private_store, public_store, focus_id)
    if focus_id.startswith("agent:"):
        return _focus_agent(private_store, public_store, focus_id.split(":", 1)[1])
    node = private_store.get_node(focus_id)
    if node and (node["type"] in ("Document", "Skill", "Rule", "Checkpoint") or
                 (node["part"] == "public" and node["type"] == "Pattern")):
        return _focus_knowledge_node(private_store, public_store, focus_id)
    return _focus_pattern(private_store, public_store, focus_id)


def _focus_overview(private_store, public_store) -> dict:
    sessions = private_store.con.execute("SELECT id, body FROM nodes WHERE type = 'Session'").fetchall()
    checkpoints_n = private_store.con.execute("SELECT count(*) FROM nodes WHERE type = 'Checkpoint'").fetchone()[0]
    kpis = private_store.con.execute(
        "SELECT id, title FROM nodes WHERE type IN ('KPI', 'Objective')"
    ).fetchall()
    knowledge = _private_knowledge(private_store)
    devs = sorted({json.loads(b).get("dev") for _, b in sessions if json.loads(b).get("dev")})
    public_group = _graph_public_group(private_store, public_store)
    groups = [
        {"id": "group:sessions", "label": "sessions", "count": len(sessions), "members": [
            {"id": sid, "type": "Session", "label": sid.split(":", 1)[1][:8]} for sid, _ in sessions]},
        {"id": "group:checkpoints", "label": "checkpoints", "count": checkpoints_n,
         "members": [{"id": node_id, "type": "Checkpoint", "label": title} for node_id, title in
                     private_store.con.execute("SELECT id, title FROM nodes WHERE type = 'Checkpoint' "
                                               "ORDER BY created_at DESC LIMIT 80").fetchall()]},
        {"id": "group:kpis", "label": "KPIs / Objectives", "count": len(kpis), "members": [
            {"id": kid, "type": private_store.get_node(kid)["type"], "label": title} for kid, title in kpis]},
        {"id": "group:knowledge", "label": "reasoning / skills", "count": len(knowledge),
         "members": knowledge},
        {"id": "group:agents", "label": "agents", "count": len(devs), "members": [
            {"id": f"agent:{d}", "type": "Agent", "label": d} for d in devs]},
        public_group,
    ]
    return {"focus": {"id": "run:overview", "type": "Overview", "label": "this run"},
            "neighbors": [], "groups": groups}


def _focus_session(private_store, public_store, session_id: str) -> Optional[dict]:
    detail = session_detail(private_store, session_id)
    if detail is None:
        return None
    neighbors = []
    for cp in detail["checkpoints"]:
        body = cp.get("body") or {}
        neighbors.append({"id": cp["id"], "type": "Checkpoint", "label": body.get("where_text") or cp["title"],
                          "edge_type": "follows", "why": None, "score": None})
    for r in detail["recommended_context"]:
        neighbors.append({"id": r["id"], "type": r["type"] or "CodeEntity", "label": r["title"],
                          "edge_type": "received", "why": r["why"], "score": r["score"]})

    other_sessions = [
        {"id": sid, "type": "Session", "label": f"{json.loads(b).get('dev','?')} {json.loads(b).get('task') or ''}".strip()}
        for sid, b in private_store.con.execute("SELECT id, body FROM nodes WHERE type = 'Session'").fetchall()
        if sid != f"session:{session_id}"
    ]
    own_repos = _own_repos(private_store)
    touched_repos = {f.split("/", 1)[0] for f in detail["files_touched"]}
    other_repos = [r for r in own_repos if r not in touched_repos]
    groups = [
        {"id": "group:other_sessions", "label": "other sessions this run", "count": len(other_sessions),
         "members": other_sessions},
        {"id": "group:other_repos", "label": "other company repos", "count": len(other_repos),
         "members": [{"id": f"repo:{r}", "type": "Repo", "label": r} for r in other_repos]},
        _graph_public_group(private_store, public_store),
    ]
    label = f"{detail['dev'] or '?'} {detail['task'] or ''}".strip() or session_id[:8]
    return {"focus": {"id": f"session:{session_id}", "type": "Session", "label": label},
            "neighbors": neighbors, "groups": groups}


def _focus_kpi(private_store, public_store, kpi_id: str) -> Optional[dict]:
    tree = manager_kpi_tree(private_store)
    item = next((k for k in tree if k["id"] == kpi_id), None)
    if item is None:
        return None
    neighbors = []
    for covered_id in item["covered"]:
        node = private_store.get_node(covered_id)
        if node:
            neighbors.append({"id": covered_id, "type": node["type"], "label": node["title"],
                              "edge_type": "applies_to", "why": None, "score": None})
    for r in item["reach"]:
        neighbors.append({"id": f"session:{r['session_id']}", "type": "Session",
                          "label": f"{r['dev']} {r['task'] or ''}".strip(),
                          "edge_type": "reached", "why": r["status"], "score": None})

    other_kpis = [{"id": k["id"], "type": k["type"], "label": k["title"]}
                 for k in tree if k["id"] != kpi_id]
    groups = [
        {"id": "group:other_kpis", "label": "other KPIs / Objectives", "count": len(other_kpis),
         "members": other_kpis},
        _graph_public_group(private_store, public_store),
    ]
    return {"focus": {"id": kpi_id, "type": item["type"], "label": item["title"]},
            "neighbors": neighbors, "groups": groups}


def _focus_agent(private_store, public_store, dev: str) -> dict:
    sessions = [
        {"id": sid, "body": json.loads(b)} for sid, b in
        private_store.con.execute("SELECT id, body FROM nodes WHERE type = 'Session'").fetchall()
        if json.loads(b).get("dev") == dev
    ]
    neighbors = [
        {"id": s["id"], "type": "Session", "label": (s["body"].get("task") or s["id"].split(":", 1)[1][:8]),
         "edge_type": "ran", "why": None, "score": None}
        for s in sessions
    ]
    for session in sessions:
        checkpoints = private_store.con.execute(
            "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint' "
            "AND json_extract_string(body, '$.session_id') = ? ORDER BY created_at DESC LIMIT 1",
            [session["id"].split(":", 1)[1]],
        ).fetchone()
        if checkpoints:
            cp_id, cp_title, cp_body_s = checkpoints
            cp_body = json.loads(cp_body_s) if cp_body_s else {}
            neighbors.append({"id": cp_id, "type": "Checkpoint",
                              "label": cp_body.get("where_text") or cp_title,
                              "edge_type": "checkpoint", "why": "latest breakpoint", "score": None})
    all_devs = sorted({json.loads(b).get("dev") for _, b in
                       private_store.con.execute("SELECT id, body FROM nodes WHERE type = 'Session'").fetchall()
                       if json.loads(b).get("dev")})
    other_agents = [{"id": f"agent:{d}", "type": "Agent", "label": d} for d in all_devs if d != dev]
    groups = [
        {"id": "group:other_agents", "label": "other agents", "count": len(other_agents), "members": other_agents},
        _graph_public_group(private_store, public_store),
    ]
    return {"focus": {"id": f"agent:{dev}", "type": "Agent", "label": dev},
            "neighbors": neighbors, "groups": groups}


def _focus_pattern(private_store, public_store, pattern_id: str) -> Optional[dict]:
    from zenos.manage.rd_patterns import pattern_detail, rank_patterns

    if public_store is None:
        return None
    detail = pattern_detail(public_store, pattern_id)
    if detail is None:
        return None
    neighbors = []
    for pid in detail["paths"]:
        node = public_store.get_node(pid)
        if node:
            neighbors.append({"id": pid, "type": "Path", "label": node["title"],
                              "edge_type": "solved_by", "why": None, "score": None})
    for tid in detail["tests"]:
        node = public_store.get_node(tid)
        if node:
            neighbors.append({"id": tid, "type": "CodeEntity", "label": node["title"],
                              "edge_type": "test_pattern", "why": None, "score": None})

    others = [{"id": p["id"], "type": p["type"], "label": p["title"]}
             for p in rank_patterns(private_store, public_store) if p["id"] != pattern_id]
    groups = [
        {"id": "group:other_patterns", "label": "other public patterns", "count": len(others),
         "members": others},
        _graph_public_group(private_store, public_store),
    ]
    return {"focus": {"id": pattern_id, "type": detail["type"], "label": detail["title"]},
            "neighbors": neighbors, "groups": groups}


def _focus_knowledge_node(private_store, public_store, focus_id: str) -> Optional[dict]:
    node = private_store.get_node(focus_id)
    if not node:
        return None
    node_type = _graph_type(node["type"], node.get("title"))
    neighbors = []
    if node["type"] == "Document":
        body = json.loads(node["body"]) if node.get("body") else {}
        file_name = body.get("file")
        if file_name:
            rows = private_store.con.execute(
                "SELECT id, title, body FROM nodes WHERE type = 'Document' ORDER BY id"
            ).fetchall()
            for sibling_id, title, body_s in rows:
                sibling_body = json.loads(body_s) if body_s else {}
                if sibling_id != focus_id and sibling_body.get("file") == file_name:
                    neighbors.append({"id": sibling_id, "type": _graph_type("Document", title),
                                      "label": title, "edge_type": "related",
                                      "why": "same imported Markdown document", "score": None})
    for src, dst, edge_type in private_store.con.execute(
        "SELECT src, dst, type FROM edges WHERE src = ? OR dst = ? LIMIT 80", [focus_id, focus_id]
    ).fetchall():
        other_id = dst if src == focus_id else src
        other = private_store.get_node(other_id)
        if other and other_id != "public_graph:origin":
            neighbors.append({"id": other_id,
                              "type": _graph_type(other["type"], other.get("title")),
                              "label": other.get("title") or other_id, "edge_type": edge_type,
                              "why": None, "score": None})
    return {"focus": {"id": focus_id, "type": node_type, "label": node.get("title") or focus_id},
            "neighbors": neighbors, "groups": [_graph_public_group(private_store, public_store)]}


def reasoning_graph(private_store, public_store=None) -> dict:
    """The centre graph panel's own data: each agent's checkpoint chain (follows), the files/
    functions each session received (recommended context) or touched (its own checkpoints' real
    changes), the KPI/Objective nodes with their applies_to edges, and similarity links computed
    on the fly (never written to the store - a display-time overlay only) among the file nodes
    already in view. The public part is never walked node-by-node here - counts only."""
    import numpy as np

    sessions = private_store.con.execute(
        "SELECT id, body FROM nodes WHERE type = 'Session' ORDER BY created_at"
    ).fetchall()
    session_order, session_body = {}, {}
    for idx, (node_id, body_s) in enumerate(sessions):
        sid = node_id.split(":", 1)[1]
        session_order[sid] = idx
        session_body[sid] = json.loads(body_s) if body_s else {}

    nodes: dict = {}
    edges = []

    def add_node(node_id, node_type, label, order=None):
        if node_id not in nodes:
            nodes[node_id] = {"id": node_id, "type": node_type, "label": label or node_id,
                              "session_order": order}
        elif order is not None and nodes[node_id]["session_order"] is None:
            nodes[node_id]["session_order"] = order

    def file_node_id(file_key):
        if "/" not in file_key:
            return None
        repo, path = file_key.split("/", 1)
        return f"{repo}:{path}"

    checkpoints = private_store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint' ORDER BY created_at"
    ).fetchall()
    for cp_id, title, body_s in checkpoints:
        body = json.loads(body_s) if body_s else {}
        order = session_order.get(body.get("session_id"))
        add_node(cp_id, "Checkpoint", title, order)
        for f in body.get("files") or []:
            fid = file_node_id(f)
            node = private_store.get_node(fid) if fid else None
            if not node:
                continue
            add_node(fid, node["type"], node["title"], order)
            edges.append({"src": cp_id, "dst": fid, "type": "changed", "score": None,
                         "why": "checkpoint changed this file"})

    for src, dst in private_store.con.execute("SELECT src, dst FROM edges WHERE type = 'follows'").fetchall():
        if src in nodes and dst in nodes:
            edges.append({"src": src, "dst": dst, "type": "follows", "score": None,
                         "why": "same dev/task lineage"})

    RECEIVED_CAP_PER_SESSION = 20  # a session's own full injected list can run into the hundreds
    # (every matched file's own locations, test files, tested paths...) - too dense to render
    # meaningfully in one force-directed graph; keep each session's top matches by score (ties
    # broken by emit order, i.e. build_scope's own ranking), same kind of safety cap build_scope
    # itself already applies (MAX_FILES) rather than a new, unexplained number.
    for sid, body in session_body.items():
        order = session_order.get(sid)
        add_node(f"session:{sid}", "Session", sid, order)
        detail = body.get("injected_detail") or {}
        injected = body.get("injected") or []
        ranked = sorted(range(len(injected)),
                        key=lambda i: -(detail.get(injected[i], {}).get("score") or 0))
        top_ids = [injected[i] for i in ranked[:RECEIVED_CAP_PER_SESSION]]
        for item_id in top_ids:
            node = private_store.get_node(item_id)
            if not node or node.get("part") == "public":
                continue
            add_node(item_id, node["type"], node["title"], order)
            info = detail.get(item_id, {})
            edges.append({"src": f"session:{sid}", "dst": item_id, "type": "received",
                         "score": info.get("score"), "why": info.get("why") or "recommended context"})

    for node_id, title, node_type, _ in private_store.con.execute(
        "SELECT id, title, type, body FROM nodes WHERE type IN ('KPI', 'Objective')"
    ).fetchall():
        add_node(node_id, node_type, title, None)
        for (dst,) in private_store.con.execute(
            "SELECT dst FROM edges WHERE type = 'applies_to' AND src = ?", [node_id]
        ).fetchall():
            dst_node = private_store.get_node(dst)
            if not dst_node:
                continue
            add_node(dst, dst_node["type"], dst_node["title"], None)
            edges.append({"src": node_id, "dst": dst, "type": "applies_to", "score": None,
                         "why": "KPI/Objective applies to this node"})

    document_rows = private_store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'Document' ORDER BY id"
    ).fetchall()
    docs_by_file: dict = {}
    for node_id, title, body_s in document_rows:
        body = json.loads(body_s) if body_s else {}
        add_node(node_id, _graph_type("Document", title), title)
        if body.get("file"):
            docs_by_file.setdefault(body["file"], []).append(
                (body.get("section", 0), node_id, title))
    for sections in docs_by_file.values():
        sections.sort(key=lambda item: item[0])
        for left, right in zip(sections, sections[1:]):
            edges.append({"src": left[1], "dst": right[1], "type": "follows", "score": None,
                          "why": "next section in imported document"})
    public_members, _ = _public_pattern_members(private_store, public_store)
    for item in public_members:
        add_node(item["id"], "Pattern", item["label"])

    file_ids = [n["id"] for n in nodes.values() if n["type"] == "CodeEntity"]
    if len(file_ids) >= 2:
        placeholders = ", ".join("?" for _ in file_ids)
        rows = private_store.con.execute(
            f"SELECT id, embedding FROM nodes WHERE id IN ({placeholders}) AND embedding IS NOT NULL",
            file_ids,
        ).fetchall()
        if len(rows) >= 2:
            ids = [r[0] for r in rows]
            matrix = np.array([r[1] for r in rows], dtype="float32")
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            normed = matrix / np.where(norms == 0, 1, norms)
            sims = normed @ normed.T
            seen_pairs = set()
            for i in range(len(ids)):
                best_j, best_score = None, 0.0
                for j in range(len(ids)):
                    if i != j and sims[i, j] > best_score:
                        best_j, best_score = j, float(sims[i, j])
                if best_j is not None and best_score >= 0.5:
                    pair = tuple(sorted((ids[i], ids[best_j])))
                    if pair not in seen_pairs:
                        seen_pairs.add(pair)
                        edges.append({"src": pair[0], "dst": pair[1], "type": "similar",
                                     "score": round(best_score, 4), "why": "embedding similarity"})

    return {
        "nodes": list(nodes.values()), "edges": edges, "session_order": session_order,
        "public_counts": public_counts(public_store) if public_store is not None else {},
    }


GRAPH_SESSIONS, GRAPH_CHECKPOINTS, GRAPH_FILES = 25, 40, 60
GRAPH_STEP_CHECKPOINTS, GRAPH_STEPS = 6, 14
_STEP_LABEL = {"status": "Checked zenos status", "ask": "Asked", "note": "Reasoned", "answer": "Result", "read": "Read", "search": "Searched",
               "lookup": "Graph lookup", "edit": "Changed", "test": "Tested", "run": "Ran", "tool": "Used"}


def _drawn_steps(trail: list) -> list:
    """The steps worth drawing: repeats in a row (four edits of one file) folded into one with a
    count, and the opening request always kept when the rest is cut to the latest."""
    folded = []
    for step in trail:
        if step.get("k") == "tool":
            continue
        last = folded[-1] if folded else None
        if (last and step["k"] == last["k"] and step["k"] in ("edit", "read", "search", "run")
                and step.get("f") == last.get("f") and step.get("ok") is not False):
            last["n"] = last.get("n", 1) + 1
            continue
        folded.append(dict(step))
    # Too many: first drop what touched no project file (scratch scripts, listings, lookups),
    # earliest first, then fall back to the latest steps behind the opening request.
    def minor(step):
        return step["k"] in ("run", "search", "lookup", "status") or (step["k"] in ("read", "edit") and not step.get("f"))
    while len(folded) > GRAPH_STEPS:
        drop = next((i for i, step in enumerate(folded) if minor(step)), None)
        if drop is None:
            break
        folded.pop(drop)
    if len(folded) <= GRAPH_STEPS:
        return folded
    first = next((s for s in folded if s["k"] == "ask"), None)
    tail = folded[-(GRAPH_STEPS - bool(first)):]
    return ([first] if first and first not in tail else []) + tail


def _step_label(step: dict) -> str:
    """Short and specific: the files changed or read rather than the command, a test's count."""
    label = _STEP_LABEL.get(step["k"], step["k"])
    names = ", ".join(f.rsplit("/", 1)[-1] for f in step.get("f") or [])
    if step["k"] == "test":
        result = step["t"].rsplit(" -> ", 1)[1] if " -> " in step["t"] else ""
        state = "passed" if step.get("ok") else "failed" if step.get("ok") is False else ""
        return f"{label}: " + (", ".join(p for p in (result, state) if p) or step["t"][:40])
    times = f" ×{step['n']}" if step.get("n", 1) > 1 else ""
    if names and step["k"] in ("edit", "read", "search"):
        return f"{label}: {names[:48]}{times}"
    return f"{label}: {step['t'][:48]}{times}"


def _trail_detail(body: dict) -> list:
    lines = []
    if body.get("outcome"):
        lines.append(f"Result: {body['outcome']}")
    for test in (body.get("tests") or [])[-3:]:
        state = "passed" if test.get("ok") else "failed" if test.get("ok") is False else "?"
        lines.append(f"Test ({state}): {test.get('command')}")
    steps = body.get("trail") or []
    if steps:
        lines.append("Steps:")
        lines += [f"{i}. {_STEP_LABEL.get(s['k'], s['k'])}: {s['t'][:200]}" for i, s in enumerate(steps, 1)]
    return lines


def _add_work(graph_nodes: dict, edges: list, sessions: list, checkpoints: list) -> None:
    """Session -> checkpoint -> changed file, newest first, added in place to the main graph."""
    def edge(src, dst, edge_type, why=None):
        edges.append({"src": src, "dst": dst, "type": edge_type, "why": why, "score": None})

    knowledge = set(graph_nodes)
    for session_id, body_s, created_at in sessions[:GRAPH_SESSIONS]:
        body = json.loads(body_s) if body_s else {}
        state = "ended" if body.get("ended") else "open"
        graph_nodes[session_id] = {
            "id": session_id, "type": "Session", "kind": "session", "part": "private",
            "label": body.get("title") or body.get("task") or f"{body.get('dev') or 'Agent'}'s session",
            "detail": "\n".join([f"{body.get('dev') or 'Agent'} with {body.get('tool') or 'an agent'}, {state}",
                                 f"Task: {body.get('task') or 'none'}", f"Started: {created_at:%Y-%m-%d %H:%M}",
                                 f"Prompts: {body.get('asked') or 0}"])}
        for item in dict.fromkeys(body.get("injected") or []):
            if item in knowledge:
                edge(session_id, item, "received", "zenos gave this to the session")
        for goal in body.get("goals") or {}:
            if goal in knowledge:
                edge(session_id, goal, "received", "objective or KPI sent to this session")
    files = 0

    def file_node(file):
        nonlocal files
        file_id = f"file:{file}"
        if file_id not in graph_nodes:
            if files >= GRAPH_FILES:
                return None
            files += 1
            graph_nodes[file_id] = {"id": file_id, "type": "File", "kind": "file", "part": "private",
                                    "label": file.split("/", 1)[-1], "detail": file}
        return file_id
    stepped = 0
    shown = [(c, json.loads(c[2]) if c[2] else {}) for c in checkpoints[:GRAPH_CHECKPOINTS]]
    for (cp_id, title, _, created_at), body in shown:
        session_id = f"session:{body.get('session_id')}"
        fields = (("Changed", "changed"), ("Open", "open_text"), ("Next", "next_text"))
        graph_nodes[cp_id] = {
            "id": cp_id, "type": "Checkpoint", "kind": "checkpoint", "part": "private",
            "label": body.get("where_text") or title,
            "detail": "\n".join([f"Saved: {created_at:%Y-%m-%d %H:%M}"] +
                                [f"{name}: {body[key]}" for name, key in fields if body.get(key)] +
                                _trail_detail(body))}
        if session_id in graph_nodes:
            edge(session_id, cp_id, "checkpoint")
        for file in body.get("files") or []:
            file_id = file_node(file)
            if file_id:
                edge(cp_id, file_id, "covers", "changed by this point")
        for read in body.get("files_read") or []:
            file_id = file_node(read.get("file") or "")
            if file_id:
                edge(cp_id, file_id, "read", read.get("finding") or "read by the agent")
        # How the agent got there: its steps in order, for the latest sessions only.
        steps = _drawn_steps(body.get("trail") or [])
        if not steps or stepped >= GRAPH_STEP_CHECKPOINTS:
            continue
        stepped += 1
        previous = cp_id
        for i, step in enumerate(steps):
            step_id = f"step:{cp_id}#{i}"
            state = "" if step.get("ok") is None else " (worked)" if step["ok"] else " (failed)"
            graph_nodes[step_id] = {"id": step_id, "type": "Step", "kind": step["k"], "part": "private",
                                    "label": _step_label(step),
                                    "detail": f"{_STEP_LABEL.get(step['k'], step['k'])}{state}\n{step['t']}" +
                                              (f"\nFiles: {', '.join(step['f'])}" if step.get("f") else "")}
            edge(previous, step_id, "step" if previous == cp_id else "then")
            previous = step_id
            # A step's files are named in its detail; the lines to them are the checkpoint's
            # (read / covers), one per file, so the drawing stays readable.


GRAPH_DOCUMENT_FILES = 40  # code files drawn for what the documents name


def _code_file_node(graph_nodes: dict, file_id: str) -> str:
    """A code file of ours (repo:path) drawn as a File: the same node as the files agents read and
    changed, which are written repo/path or, in a one-repo workspace, path."""
    repo, _, path = file_id.partition(":")
    for name in (f"{repo}/{path}", path):
        if f"file:{name}" in graph_nodes:
            return f"file:{name}"
    node_id = f"file:{repo}/{path}"
    graph_nodes[node_id] = {"id": node_id, "type": "File", "kind": "file", "part": "private",
                            "label": path.rsplit("/", 1)[-1], "detail": f"{repo}/{path}"}
    return node_id


def _add_document_links(private_store, graph_nodes: dict, edges: list) -> None:
    """Each document linked to the code files and the other documents it names
    (zenos.link.doc_mentions)."""
    from zenos.link import doc_mentions
    drawn = 0
    for doc, links in doc_mentions.document_links(private_store).items():
        if f"doc:{doc}" not in graph_nodes:
            continue
        for link in links:
            if link["kind"] == "document":
                target = f"doc:{link['target']}"
                if target not in graph_nodes:
                    continue
            else:
                before = len(graph_nodes)
                if drawn >= GRAPH_DOCUMENT_FILES and not any(
                        f"file:{n}" in graph_nodes for n in (link["target"].replace(":", "/", 1),
                                                              link["target"].split(":", 1)[-1])):
                    continue
                target = _code_file_node(graph_nodes, link["target"])
                drawn += len(graph_nodes) > before
            edges.append({"src": f"doc:{doc}", "dst": target, "type": "names",
                          "why": "the document names " + ", ".join(link["names"]), "score": link["count"]})


AREAS_PER_NODE = 2


def _top_areas(cards) -> list:
    counted = Counter(a for card in cards for a in (card.get("areas") or []) if a and a != "other")
    return [a for a, _ in counted.most_common(AREAS_PER_NODE)]


def _add_areas(private_store, graph_nodes: dict, edges: list, document_cards: dict) -> None:
    """Documents and drawn code files linked to their main subject areas (from their labels), so
    a document that names no code still joins the code about the same subject."""
    code_cards = defaultdict(list)
    for code_id, card_s in private_store.con.execute(
            "SELECT id, card FROM nodes WHERE part = 'private' AND type = 'CodeEntity' AND card IS NOT NULL").fetchall():
        repo, _, rest = code_id.split("::", 1)[0].partition(":")
        card = json.loads(card_s or "{}")
        code_cards[f"{repo}/{rest}"].append(card)
        code_cards[rest].append(card)
    about = [(doc_id, _top_areas(cards)) for doc_id, cards in document_cards.items()]
    about += [(n["id"], _top_areas(code_cards.get(n["id"][len("file:"):], [])))
              for n in list(graph_nodes.values()) if n["type"] == "File"]
    for node_id, areas in about:
        for area in areas:
            area_id = f"area:{area}"
            graph_nodes.setdefault(area_id, {"id": area_id, "type": "Area", "kind": "area", "part": "private",
                                             "label": area, "detail": f"Subject area: {area}"})
            edges.append({"src": node_id, "dst": area_id, "type": "about",
                          "why": "its label names this area", "score": None})


def _pattern_node(store, public_store, pattern_id: str, published: dict = None):
    """The pattern as this graph or the public graph holds it; for a lesson we published and do
    not hold a copy of, as we published it."""
    row = None
    for source in (store, public_store):
        if source is not None and row is None:
            row = source.con.execute("SELECT title, body FROM nodes WHERE id = ? AND type = 'Pattern'",
                                     [pattern_id]).fetchone()
    if row is None and published:
        row = ("", json.dumps(published))
    if row is None:
        return None
    body = json.loads(row[1] or "{}")
    fields = (("Situation", "situation" if body.get("situation") else "problem_kind"), ("What worked", "mechanism"),
              ("Principle", "principle"),
              ("When not", "when_not"), ("Outcome", "outcome"))
    detail = "\n\n".join(f"{name}: {body[key]}" for name, key in fields if body.get(key))
    who = ", ".join(body.get("contributors") or []) or body.get("added_by") or ""
    return {"id": pattern_id, "type": "Pattern", "kind": body.get("kind") or "pattern", "part": "public",
            "label": (body.get("situation") or body.get("problem_kind") or row[0] or pattern_id)[:120],
            "detail": (detail + (f"\n\nFrom: {who}" if who else ""))[:12000]}


def _add_connected_patterns(private_store, public_store, graph_nodes: dict, edges: list) -> None:
    """Public patterns that connect to our work, and only those: our own published lessons (from
    what they were learned from), the ones adopted here (their skill), and R&D's current near and
    far suggestions (the task each was matched to, with the score)."""
    from zenos.manage import lessons, rd_patterns

    def add(pattern_id, published=None):
        if pattern_id not in graph_nodes:
            node = _pattern_node(private_store, public_store, pattern_id, published)
            if node is None:
                return False
            graph_nodes[pattern_id] = node
        return True

    for proposal in lessons.proposals(private_store, "published"):
        if proposal.get("public_id") and add(proposal["public_id"], proposal.get("lesson")):
            for source in proposal.get("sources") or []:
                if source in graph_nodes:
                    edges.append({"src": source, "dst": proposal["public_id"], "type": "published_as",
                                  "why": "published as a lesson", "score": None})
    for skill, pattern_id in private_store.con.execute(
            "SELECT e.src, e.dst FROM edges e JOIN nodes n ON n.id = e.src "
            "WHERE e.type = 'imported_from' AND n.type = 'Skill'").fetchall():
        if skill in graph_nodes and add(pattern_id):
            edges.append({"src": skill, "dst": pattern_id, "type": "imported_from",
                          "why": "adopted by R&D", "score": None})
    try:
        suggested = rd_patterns.same_approach_elsewhere(private_store, private_store) + \
            rd_patterns.related_approaches_other_fields(private_store, private_store)
    except Exception:  # no embedding model here: the view still draws the rest
        suggested = []
    for r in suggested:
        task_id = r.get("matched_source_id")
        if not task_id or not add(r["id"]):
            continue
        if task_id not in graph_nodes:
            row = private_store.con.execute("SELECT title, body FROM nodes WHERE id = ?", [task_id]).fetchone()
            body = json.loads(row[1] or "{}") if row else {}
            text = (body.get("prompts") or [None])[0] or (row[0] if row else task_id)
            graph_nodes[task_id] = {"id": task_id, "type": "Task", "kind": "task", "part": "private",
                                    "label": str(text)[:120], "detail": str(text)[:12000]}
        edges.append({"src": r["id"], "dst": task_id, "type": "suggested_for",
                      "why": r.get("origin") or "suggested by R&D", "score": r.get("score")})


def knowledge_graph(private_store, public_store=None) -> dict:
    """The main graph: what is known (imported sections, objectives, KPIs, skills/rules, accepted
    public patterns) and the work done (the latest sessions, their checkpoints and the files those
    changed). Work was only an overlay before, so a project without imports looked empty however
    much was saved (Mo, 2026-12-21). Overlays still say which session received which knowledge."""
    rows = private_store.con.execute(
        "SELECT id, title, type, body, part, card, source FROM nodes WHERE part = 'private' "
        "AND type IN ('Knowledge', 'Document', 'KPI', 'Objective', 'Skill', 'Rule') "
        "ORDER BY created_at, id"
    ).fetchall()
    # public patterns are drawn only where they connect to our work (_add_connected_patterns), never
    # a sample of the public graph that has nothing to do with it (Mo, 2026-12-27)
    public_rows = []

    graph_nodes = {}
    from zenos.link import doc_mentions
    sections_of: dict = {}  # an imported document's sections, shown together as one node per document

    source_cache = {}

    def detail_text(body: dict, node_type: str, card: dict) -> str:
        if node_type == "Document":
            parts = [str(body.get("text") or "")]
            if card:
                if card.get("does"):
                    parts.append("Card: " + str(card["does"]))
                if card.get("areas"):
                    parts.append("Areas: " + ", ".join(card["areas"]))
                if card.get("concepts"):
                    parts.append("Concepts: " + ", ".join(card["concepts"]))
            return "\n\n".join(parts)
        if node_type == "Knowledge":
            parts = [str(body.get("text") or "")]
            if body.get("kind"):
                parts.append("Kind: " + str(body["kind"]))
            if body.get("evidence"):
                parts.append("Source evidence: " + str(body["evidence"]))
            if body.get("source_file"):
                parts.append("Source file: " + str(body["source_file"]))
            if body.get("ai_provider"):
                parts.append("AI helper: " + str(body["ai_provider"]))
            source_ids = body.get("source_section_ids") or ([body["source_node_id"]]
                if body.get("source_node_id") else [])
            source_parts = []
            for source_id in source_ids[:8]:
                if source_id not in source_cache:
                    row = private_store.con.execute(
                        "SELECT title, body FROM nodes WHERE id = ? AND type = 'Document'", [source_id]
                    ).fetchone()
                    source_body = json.loads(row[1]) if row and row[1] else {}
                    source_cache[source_id] = (row[0] if row else "Source section",
                                               str(source_body.get("text") or ""))
                source_title, source_text = source_cache[source_id]
                source_parts.append(source_title + "\n" + source_text)
            if source_parts:
                parts.append("Source sections:\n" + "\n\n".join(source_parts))
            return "\n\n".join(part for part in parts if part)
        if node_type == "Pattern":
            fields = ("problem_kind", "approach", "checks", "outcome", "description")
            return "\n\n".join(f"{key.replace('_', ' ').title()}: {body[key]}"
                                 for key in fields if body.get(key))
        return str(body.get("text") or body.get("description") or body.get("rule") or "")

    for node_id, title, node_type, body_s, part, card_s, source in [*rows, *public_rows]:
        body = json.loads(body_s) if body_s else {}
        card = json.loads(card_s) if card_s else {}
        if node_type == "Document" and source != "ai_import" and body.get("file"):
            sections_of.setdefault(doc_mentions.document_key(node_id), []).append(
                (body.get("section", 0), node_id, title, body, card))
            continue
        display_type = _graph_type(node_type, title)
        graph_nodes[node_id] = {"id": node_id, "type": display_type, "label": title or node_id,
                                "kind": body.get("kind") or node_type.lower(),
                                "part": part, "detail": detail_text(body, node_type, card)[:12000]}

    section_doc = {}
    for key, sections in sections_of.items():
        sections.sort(key=lambda item: item[0])
        doc_id, file = f"doc:{key}", sections[0][3]["file"]
        text = "\n\n".join(f"{title or ''}\n{detail_text(body, 'Document', card)}".strip()
                            for _, _, title, body, card in sections)
        graph_nodes[doc_id] = {"id": doc_id, "type": "Document", "label": file.rsplit("/", 1)[-1],
                               "kind": "document", "part": "private",
                               "detail": f"{key.split('#')[0]} ({len(sections)} section(s))\n\n{text}"[:12000]}
        section_doc.update({node_id: doc_id for _, node_id, _, _, _ in sections})

    edges = []
    node_ids = set(graph_nodes) | set(section_doc)
    if node_ids:
        placeholders = ", ".join("?" for _ in node_ids)
        rows = private_store.con.execute(
            "SELECT src, dst, type, why, score FROM edges "
            "WHERE type IN ('applies_to', 'parent', 'contains', 'follows', 'covers', 'tests', "
            "'imported_from', 'similar', "
            "'same_mechanism', 'analogy', 'related') "
            f"AND src IN ({placeholders}) AND dst IN ({placeholders})",
            [*node_ids, *node_ids],
        ).fetchall()
        seen = set()
        for src, dst, edge_type, why, score in rows:
            src, dst = section_doc.get(src, src), section_doc.get(dst, dst)
            if src == dst or (src, dst, edge_type) in seen or edge_type == "follows":
                continue  # sections of one document are one node now
            seen.add((src, dst, edge_type))
            edges.append({"src": src, "dst": dst, "type": edge_type, "why": why, "score": score})

    sessions = private_store.con.execute(
        "SELECT id, body, created_at FROM nodes WHERE type = 'Session' ORDER BY created_at DESC"
    ).fetchall()
    checkpoints = private_store.con.execute(
        "SELECT id, title, body, created_at FROM nodes WHERE type = 'Checkpoint' "
        "ORDER BY created_at DESC"
    ).fetchall()
    latest_checkpoint = {}
    for cp_id, title, body_s, created_at in checkpoints:
        body = json.loads(body_s) if body_s else {}
        latest_checkpoint.setdefault(body.get("session_id"), {
            "id": cp_id, "title": body.get("where_text") or title,
            "next": body.get("next_text") or "", "created_at": created_at,
        })
    overlay_by_agent = {}
    for session_id, body_s, created_at in sessions:
        body = json.loads(body_s) if body_s else {}
        dev = body.get("dev") or "Agent"
        session_key = session_id.split(":", 1)[1]
        overlay_by_agent.setdefault(dev, {"agent": dev, "sessions": []})["sessions"].append({
            "id": session_id, "task": body.get("task") or "Untitled task",
            "tool": body.get("tool") or "Agent", "active": not bool(body.get("ended")),
            "created_at": created_at, "checkpoint": latest_checkpoint.get(session_key),
            "node_ids": [item_id for item_id in body.get("injected") or [] if item_id in node_ids],
        })
    _add_work(graph_nodes, edges, sessions, checkpoints)
    _add_document_links(private_store, graph_nodes, edges)
    _add_areas(private_store, graph_nodes, edges,
               {f"doc:{key}": [card for *_, card in sections if card] for key, sections in sections_of.items()})
    _add_connected_patterns(private_store, public_store, graph_nodes, edges)
    groups = []
    for node_type in ("Session", "Checkpoint", "Step", "File", "Task", "Objective", "KPI", "Document", "Area", "Skill",
                      "Rule", "Knowledge", "Pattern"):
        members = [n for n in graph_nodes.values() if n["type"] == node_type]
        if members:
            groups.append({"type": node_type, "count": len(members)})
    return {"mode": "knowledge", "nodes": list(graph_nodes.values()), "edges": edges,
            "groups": groups, "overlays": list(overlay_by_agent.values())}


def coders_lanes(private_store, claude_home: Optional[str] = None,
                 finished_tasks: Optional[set] = None) -> dict:
    """One lane per agent (dev): tool/model, current task, last breakpoint, files in work (its
    own latest checkpoint - "what it's doing right now"), context received (recommended context
    of its current session) - plus overlaps and handoffs computed over the WHOLE run, not just
    each lane's current snapshot (Mo, 2026-12-03): overlaps are every file touched by more than
    one distinct agent across any of their sessions/tasks (e.g. the stats plugin touched by A in
    T1, B in T6, D in T8 - never concurrent, still worth a manager's attention), and handoffs are
    a task whose own sessions, in order, switch which dev is doing it."""
    sessions = run_sessions(private_store, claude_home, finished_tasks=finished_tasks)
    by_dev: dict = {}
    for s in sessions:
        dev = s["dev"] or "?"
        by_dev.setdefault(dev, []).append(s)

    lanes = []
    file_touches: dict = {}  # file -> [{"dev", "task"}, ...], deduped
    task_dev_order: dict = {}

    for dev, dev_sessions in by_dev.items():
        last_with_checkpoints = next((s for s in reversed(dev_sessions) if s["checkpoints"]), None)
        last_checkpoint = last_with_checkpoints["checkpoints"][0] if last_with_checkpoints else None
        files_in_work = (last_checkpoint["body"].get("files") or []) if last_checkpoint else []

        current = dev_sessions[-1]
        session_node = get_node_body(private_store, f"session:{current['session_id']}")
        injected_detail = (session_node or {}).get("injected_detail") or {}
        context_received = [
            {"id": item_id, "why": info.get("why"), "score": info.get("score")}
            for item_id, info in injected_detail.items()
        ]

        # A tool with no transcript reader (Mo, 2026-12-10: only Claude Code has one so far -
        # roadmap item 3) reports cost_usd=None on every one of its sessions; None is "no cost
        # data", not zero - summing None as 0.0 would show "$0.00" for a session that was never
        # metered at all, indistinguishable from one that really did cost nothing.
        known_costs = [s["cost_usd"] for s in dev_sessions if s["cost_usd"] is not None]
        lanes.append({
            "dev": dev, "tool": current["tool"], "model": current["model"],
            "current_task": current["task"], "tasks": sorted({s["task"] for s in dev_sessions if s["task"]}),
            "last_breakpoint": last_checkpoint, "files_in_work": files_in_work,
            "context_received": context_received,
            "sessions": len(dev_sessions),
            "cost_usd": round(sum(known_costs), 6) if known_costs else None,
            "session_costs": [{"session_id": s["session_id"], "task": s["task"],
                              "cost_usd": s["cost_usd"], "turns": s["turns"]} for s in dev_sessions],
        })

        for s in dev_sessions:
            if s["checkpoints"]:
                for f in (s["checkpoints"][0]["body"].get("files") or []):
                    touch = {"dev": dev, "task": s["task"]}
                    existing = file_touches.setdefault(f, [])
                    if touch not in existing:
                        existing.append(touch)
            if s["task"]:
                task_dev_order.setdefault(s["task"], []).append((s["created_at"] or "", dev))

    overlaps = []
    for f, touches in sorted(file_touches.items()):
        devs = {t["dev"] for t in touches}
        if len(devs) > 1:
            overlaps.append({"file": f, "touches": sorted(touches, key=lambda t: (t["dev"], t["task"] or ""))})

    handoffs = []
    for task, entries in task_dev_order.items():
        entries.sort(key=lambda e: e[0])
        prev_dev = None
        for _, dev in entries:
            if prev_dev is not None and dev != prev_dev:
                handoffs.append({"task": task, "from_dev": prev_dev, "to_dev": dev})
            prev_dev = dev

    return {"lanes": sorted(lanes, key=lambda l: l["dev"]), "overlaps": overlaps, "handoffs": handoffs}


def get_node_body(private_store, node_id: str) -> Optional[dict]:
    node = private_store.get_node(node_id)
    if node is None:
        return None
    return json.loads(node["body"]) if node.get("body") else {}


def chat_summary_context(private_store, claude_home: Optional[str] = None,
                         finished_tasks: Optional[set] = None, question: str = "",
                         public_store=None) -> list:
    """§4's own rule: the chat answers from a graph SUMMARY, not every session - KPI/objective
    state (reach, kept/missed, conflicts), team status, each agent's latest breakpoint, and cost
    per agent/model/goal are always sent; a single session or checkpoint is fetched only when the
    question actually names it (a dev, task, session id or checkpoint id it mentions) - never a
    second paid call just to decide what to fetch. Works across every agent of this run, not one
    session (Mo, 2026-12-03)."""
    items = []

    kpi_tree = manager_kpi_tree(private_store)
    agents = manager_agents_summary(private_store, claude_home, finished_tasks=finished_tasks)
    cost_by_dev = {a["dev"]: a["cost_usd"] for a in agents}

    for kpi in kpi_tree:
        reach_text = "; ".join(kpi["reach_summary"]) or "not reached yet"
        cost = round(sum(cost_by_dev.get(dev, 0.0) for dev in {r["dev"] for r in kpi["reach"] if r["dev"]}), 6)
        text = (f"{kpi['type']} {kpi['title']}: {kpi.get('text') or ''} | {reach_text} | "
                f"conflicts flagged: {len(kpi['conflicts'])} | cost of agents who reached it: ${cost}")
        items.append({"id": kpi["id"], "text": text})

    for agent in agents:
        items.append({"id": f"agent:{agent['dev']}",
                      "text": (f"{agent['dev']} ({agent['tool']}" +
                              (f"/{agent['model']}" if agent["model"] else "") +
                              f"): {agent['sessions']} session(s), tasks {', '.join(agent['tasks']) or 'none'}, "
                              f"cost ${agent['cost_usd']}, {agent['finished_count']} finished")})

    for row in team_status_rows(private_store):
        items.append({"id": f"team:{row['dev']}:{row.get('task')}",
                      "text": f"{row['dev']} [{row.get('task')}] latest breakpoint: {row.get('where_text') or ''}"})

    if public_store is not None:
        from zenos.manage.rd_patterns import rank_patterns

        top_patterns = rank_patterns(private_store, public_store, top_k=5)
        if top_patterns:
            text = "; ".join(f"{p['type']} {p['title']} (score {p['score']}, {p['reason']})" for p in top_patterns)
            items.append({"id": "rd_patterns", "text": f"top public patterns matched to this company's own work: {text}"})

    lanes = coders_lanes(private_store, claude_home, finished_tasks=finished_tasks)
    if lanes["overlaps"]:
        text = "; ".join(
            f"{o['file']}: " + ", ".join(f"{t['dev']}" + (f" in {t['task']}" if t["task"] else "") for t in o["touches"])
            for o in lanes["overlaps"]
        )
        items.append({"id": "overlaps", "text": f"agents overlapping on the same file: {text}"})
    else:
        items.append({"id": "overlaps", "text": "no two agents currently have the same file in work"})
    if lanes["handoffs"]:
        text = "; ".join(f"{h['task']}: {h['from_dev']} -> {h['to_dev']}" for h in lanes["handoffs"])
        items.append({"id": "handoffs", "text": f"tasks handed off between agents: {text}"})
    else:
        items.append({"id": "handoffs", "text": "no task has been handed off between agents"})

    # On-demand lookup: only names actually mentioned in the question trigger a detail fetch.
    question_lower = (question or "").lower()
    sessions = run_sessions(private_store, claude_home, finished_tasks=finished_tasks)
    for s in sessions:
        if s["session_id"].lower() in question_lower or (s["dev"] and s["dev"].lower() in question_lower
                                                          and s["task"] and s["task"].lower() in question_lower):
            detail = session_detail(private_store, s["session_id"], claude_home, finished_tasks=finished_tasks)
            if detail:
                items.append({"id": f"session:{s['session_id']}",
                             "text": f"session {s['session_id']} (dev {detail['dev']}, task {detail['task']}): "
                                     f"cost ${detail['cost_usd']}, {detail['turns']} turns, finished={detail['finished']}, "
                                     f"files touched: {', '.join(detail['files_touched'])}"})
    for cp_id, title, body_s in private_store.con.execute(
        "SELECT id, title, body FROM nodes WHERE type = 'Checkpoint'"
    ).fetchall():
        if cp_id.lower() in question_lower:
            body = json.loads(body_s) if body_s else {}
            items.append({"id": cp_id, "text": f"checkpoint for {body.get('dev')}/{body.get('task')}: "
                                                f"{body.get('where_text') or title}"})

    for entry in audit_recent(private_store, limit=10):
        ts = entry["created_at"].isoformat() if entry.get("created_at") else None
        items.append({"id": f"audit:{entry.get('target') or entry['action']}:{ts}",
                      "text": f"{entry['actor']} {entry['action']} {entry.get('target') or ''}: "
                              f"{entry.get('details') or ''}"})
    return items


def transcripts_sessions(claude_home: str) -> list:
    """A "before" run's own timeline - a run never pointed at zenos has no Session/Checkpoint/KPI
    nodes at all (there was no graph to write them to), only its own real Claude Code
    transcripts. Real cost/turns, honestly with none of the rest (no checkpoints, no recommended
    context, no KPIs) - that absence is the whole point of showing "before" next to "after", not
    a gap to paper over."""
    out = []
    for session_id in session_ids_under(claude_home):
        cost = session_cost(claude_home, session_id)
        if cost["requests"] == 0:
            continue
        out.append({
            "session_id": session_id, "dev": None, "task": None, "workspace": None,
            "created_at": None, "ended": None,
            "cost_usd": round(cost["cost_usd"], 6), "turns": cost["requests"],
            "finished": None, "checkpoints": [],
        })
    return out


def experiments(private_store_dir) -> list:
    """Experiments = graph-copy files only (PLAN.md's own A/B unit - a whole private store file
    copied aside before a change), listed from the directory the server's own private store lives
    in. Never a node type - a copy is a file on disk, not a fact the graph itself carries."""
    from pathlib import Path

    directory = Path(private_store_dir)
    if not directory.is_dir():
        return []
    return sorted(p.name for p in directory.glob("*.duckdb"))


# --------------------------------------------------------------------------- overview tabs
# The dashboard's friendly view (Mo, 2026-12-23): objectives and KPIs with the agents they
# reached, agents with their latest sessions, and what is happening right now. Everything the
# graph keeps for improving the reasoning (steps, step words, hints given, checkpoints) is sent
# too, under "details", for the page to show on request.
LIVE_SECONDS = 600  # a session with any action in the last 10 minutes is working now


def _iso(value) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _tool_name(tool) -> str:
    """One name per agent, whichever spelling its hook sent (codex / Codex)."""
    from zenos.connect.tool_detect import TOOL_DISPLAY_NAMES
    if not tool:
        return "Agent"
    names = {**{k.lower(): v for k, v in TOOL_DISPLAY_NAMES.items()},
             **{v.lower(): v for v in TOOL_DISPLAY_NAMES.values()}}
    return names.get(str(tool).lower(), str(tool))


BOARD_NOTES = 60


def team_board(private_store, limit: int = BOARD_NOTES) -> dict:
    """The team's shared board for the dashboard (PLAN.md section 16, part 6): the latest notes,
    each question with its replies, open claims and the claims that collide, and team mode."""
    from zenos.work import board, team
    notes = board.read(private_store, limit=limit * 2)
    open_ids = {c["id"] for c in board.open_claims(private_store)}
    keep = ("id", "kind", "text", "detail", "files", "session_id", "tool", "title", "created_at", "to", "reply_to", "auto")
    out, replies = [], {}
    for n in notes:
        if n["kind"] == "CLAIM" and n["id"] not in open_ids:
            continue
        item = {k: n.get(k) for k in keep}
        item["created_at"] = _iso(n["created_at"]) if not isinstance(n["created_at"], str) else n["created_at"]
        if n.get("reply_to"):
            replies.setdefault(n["reply_to"], []).append(item)
        out.append(item)
    for item in out:
        item["replies"] = list(reversed(replies.get(item["id"], [])))
    claims = [n for n in out if n["kind"] == "CLAIM"]
    collisions = [{"claims": [a["id"], b["id"]], "files": sorted({f for f in a["files"] for g in b["files"] if board.overlaps(f, g)})}
                  for i, a in enumerate(claims) for b in claims[i + 1:]
                  if a["session_id"] != b["session_id"] and any(board.overlaps(f, g) for f in a["files"] for g in b["files"])]
    counts = {}
    for n in out:
        counts[n["kind"]] = counts.get(n["kind"], 0) + 1
    return {"team_mode": team.get_mode(private_store)["on"], "notes": out[:limit], "counts": counts,
            "collisions": collisions, "runs": team_runs(private_store)}


def team_runs(private_store, limit: int = 3) -> list:
    """The manager view of the latest team runs (PLAN.md section 17, step 4): each part with its
    agent, status, cost so far and last test result, and the run's cost: the sum of its sessions'
    turn costs, of which the parts' costs are a share (the rest: turns spent holding no part)."""
    from zenos.work import board
    sessions = {}
    for sid, body_s in private_store.con.execute(
            "SELECT id, body FROM nodes WHERE type = 'Session' "
            "AND json_extract_string(body, '$.team_run') IS NOT NULL").fetchall():
        body = json.loads(body_s or "{}")
        sessions.setdefault(body["team_run"], []).append(body)
    pieces = {}
    for n in board.parts(private_store):
        if n.get("run"):
            pieces.setdefault(n["run"], []).append(n)
    out = []
    for run in sorted(set(sessions) | set(pieces), reverse=True)[:limit]:
        rows = [{"id": n["id"], "task_id": n.get("task_id"), "text": n.get("text"), "files": (n.get("files") or [])[:4],
                 "status": "done" if n.get("done") else n.get("status") or ("open" if n.get("open") else "claimed"),
                 "waits_for": board.waits_for(private_store, n) if not n.get("done") else [],
                 "agent": n.get("agent"), "cost_usd": n.get("cost_usd") or 0.0, "last_test": n.get("last_test")}
                for n in sorted(pieces.get(run, []), key=lambda n: str(n.get("created_at")))]
        total = round(sum(s.get("team_cost_usd") or 0 for s in sessions.get(run, [])), 4)
        in_parts = round(sum(r["cost_usd"] for r in rows), 4)
        out.append({"run": run, "parts": rows, "cost_usd": total, "parts_cost_usd": in_parts,
                    "other_cost_usd": round(total - in_parts, 4), "agents": len(sessions.get(run, []))})
    return out


def agent_overview(private_store, live: Optional[dict] = None, now=None) -> dict:
    """live: {session_id: [{"at", "kind", "text", "files"}...]} - the server's own record of each
    session's latest actions (tool calls, prompts, checkpoints), newest last; kept in memory."""
    import datetime as dt
    from zenos.manage import goals as goals_mod
    from zenos.work import hints as hints_mod
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    live = live or {}
    checkpoints = {}
    for cp_id, body_s, created in private_store.con.execute(
            "SELECT id, body, created_at FROM nodes WHERE type = 'Checkpoint' ORDER BY created_at").fetchall():
        body = json.loads(body_s or "{}")
        checkpoints.setdefault(body.get("session_id"), []).append((cp_id, body, created))
    paths = {json.loads(b or "{}").get("session_id"): json.loads(b or "{}") for (b,) in private_store.con.execute(
        "SELECT body FROM nodes WHERE type = 'Path' AND part = 'private'").fetchall()}
    sessions = []
    for node_id, body_s, created in private_store.con.execute(
            "SELECT id, body, created_at FROM nodes WHERE type = 'Session' ORDER BY created_at DESC LIMIT 60").fetchall():
        body = json.loads(body_s or "{}")
        sid = node_id.split(":", 1)[1]
        cps = checkpoints.get(sid, [])
        last_cp = cps[-1][1] if cps else {}
        path = paths.get(sid) or {}
        events = live.get(sid) or []
        times = [t for t in [created] + [c[2] for c in cps] if t is not None]
        last_at = max(times) if times else None
        if events:
            seen = dt.datetime.fromisoformat(events[-1]["at"])
            last_at = max(last_at, seen) if last_at else seen
        open_ = not body.get("ended")
        working = open_ and last_at is not None and (now - last_at).total_seconds() <= LIVE_SECONDS
        tests = last_cp.get("tests") or []
        last_test = tests[-1] if tests else None
        steps = last_cp.get("trail") or []
        doing = (events[-1]["text"] if events else
                 (_step_label(steps[-1]) if steps else last_cp.get("where_text") or ""))
        injected = body.get("injected") or []
        sessions.append({
            "id": sid, "tool": _tool_name(body.get("tool")), "dev": body.get("dev"),
            "title": body.get("title") or "New session", "task": body.get("task"),
            "status": "working" if working else "open" if open_ else "finished",
            "started": _iso(created), "last_at": _iso(last_at), "doing": doing,
            "outcome": last_cp.get("outcome") or path.get("outcome") or "",
            "test": ({"command": (last_test.get("run") or last_test["command"].split(" -> ", 1)[0]),
                      "ok": last_test.get("ok")} if last_test else None),
            "files_changed": sorted(set(path.get("files") or []) | set(last_cp.get("files") or [])),
            "goals": sorted((body.get("goals") or {}).keys()),
            "events": events[-12:],
            "details": {
                "steps": [{"label": _step_label(s), "kind": s["k"], "ok": s.get("ok"), "text": s.get("t", "")}
                          for s in steps],
                "how": path.get("step_types") or [],
                "files_read": path.get("files_read") or [r.get("file") for r in last_cp.get("files_read") or []],
                "test_command": path.get("test_command"),
                "hints_given": sum(1 for d in (body.get("injected_detail") or {}).values()
                                   if (d or {}).get("why") == "earlier work on this file"),
                # was each "by the way" used? (PLAN.md section 14, part 4)
                "hints": [{"files": h.get("files") or [], "kind": h.get("kind") or "earlier work",
                           "status": h.get("status"), "where": h.get("where"),
                           "test_command": h.get("test_command"), "from_session": h.get("from_session"),
                           "signs": h.get("signs") or [], "calls": h.get("calls", 0)}
                          for h in body.get("hints") or []],
                "hint_counts": hints_mod.counts(body.get("hints") or []),
                "context_items": len(injected),
                "checkpoints": [{"id": c[0], "where": c[1].get("where_text") or "", "at": _iso(c[2])}
                                for c in cps[-8:]],
            },
        })
    agents = {}
    for s in sessions:
        agents.setdefault(s["tool"], []).append(s["id"])
    working_files = {}
    for s in sessions:
        if s["status"] != "working":
            continue
        touched = set(s["files_changed"]) | {f for e in s["events"] for f in e.get("files") or []}
        for f in touched:
            working_files.setdefault(f, []).append(s["id"])
    goals = [{"id": g["id"], "type": g["type"], "text": g["text"], "parent": g.get("parent"),
              "created_at": g["created_at"],
              "sessions": [r["session_id"] for r in g["sessions"] if r.get("received_at")],
              "waiting": [r["session_id"] for r in g["sessions"] if not r.get("received_at")]}
             for g in goals_mod.goal_status(private_store)]
    totals = {}
    for s in sessions:
        for key, n in s["details"]["hint_counts"].items():
            totals[key] = totals.get(key, 0) + n
    from zenos.work import told
    by_kind = told.use_by_kind(private_store)
    return {"now": _iso(now), "live_seconds": LIVE_SECONDS, "goals": goals, "sessions": sessions,
            "hint_counts": totals or hints_mod.counts([]), "board": team_board(private_store),
            "told_by_kind": by_kind, "held_back": told.held_back(private_store, by_kind),
            "agents": [{"tool": tool, "sessions": ids} for tool, ids in agents.items()],
            "overlaps": [{"file": f, "sessions": ids} for f, ids in sorted(working_files.items()) if len(ids) > 1]}
