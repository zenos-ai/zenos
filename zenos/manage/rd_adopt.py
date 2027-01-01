"""zenos.manage.rd_adopt - R&D takes one public-graph suggestion through an experiment into a
skill for this organisation's agents (PLAN.md section 17, step 7, the receiving side).

1. experiment_from_pattern: a suggestion from the R&D view (same approach elsewhere, or a related
   approach in another field) becomes an Experiment proposal: free, no model call; its evidence is
   the public pattern, with the reason it was suggested and the task of ours it matched.
2. rd_patterns.prepare_experiment (unchanged): a graph copy, an Objective, a ready agent prompt.
   Running the experiment with agents is a later, paid step.
3. rd_patterns.accept_experiment or reject_experiment: R&D's decision.
4. adopt: only for an accepted experiment, and only by a person (the hooks refuse an agent's
   command). A Skill is written to the private part, applied to the files R&D chose, marked as
   coming from the public graph and accepted by R&D, with an imported_from edge to the public
   pattern carrying its provenance (public id, version, content hash, where it was pulled from;
   the convention of rd_patterns.accept_pattern). From then on every agent working on those
   files gets it.

Until step 4 nothing of the public graph is in the private part: the mirrored patterns stay in
the public part, and no agent is told about them as a skill.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from zenos.manage import rd_patterns
from zenos.store.schema import now

MARK = "From the public graph, accepted by R&D"
TRIAL = "From the public graph, on trial in an R&D experiment"


def _best_match(private_store, store, pattern_id: str) -> Optional[dict]:
    """Which of our tasks the pattern was suggested for (the best-scoring one)."""
    from zenos.recommend.scope import rank_patterns_by_problem

    best = None
    for t in rd_patterns._company_work_texts(private_store):
        for r in rank_patterns_by_problem(store, t["text"], top_k=10, floor=0.0):
            if r["id"] == pattern_id and (best is None or r["score"] > best["score"]):
                best = {**t, "score": r["score"]}
    return best


def suggest_files(private_store, text: str, top_k: int = 5) -> list:
    """[{"file", "reason"}]: our files closest to the text (free word and card search)."""
    from zenos.recommend.scope import rank_where_to_work

    return [{"file": f, "reason": why or f"score {score}"} for f, score, why in rank_where_to_work(private_store, text, top_k=top_k)]


def experiment_from_pattern(private_store, store, pattern: dict, actor: str) -> str:
    """pattern: one suggestion as the R&D view returns it ({"id", "score", "origin", ...}). Returns
    the new Experiment id. store is where the mirrored public patterns are (usually private_store)."""
    node = store.get_node(pattern["id"])
    if node is None or node.get("type") != "Pattern":
        raise ValueError(f"{pattern['id']} is not a public pattern here")
    body = json.loads(node.get("body") or "{}")
    match = _best_match(private_store, store, pattern["id"])
    problem = body.get("problem_kind") or node.get("title") or pattern["id"]
    how = body.get("mechanism") or body.get("approach") or ""
    card = {
        "name": f"Try: {problem}"[:160],
        "idea": how or problem,
        "how_to_test": "Apply it to the task it was suggested for, then run that task's tests; "
                       "compare with the same task done without it.",
        "risk": "It solved a similar problem somewhere else; it may not fit here.",
        "evidence": [{"id": pattern["id"], "score": float(pattern.get("score") or (match or {}).get("score") or 0),
                      "reason": pattern.get("origin") or "suggested by the R&D view",
                      "matched_source_id": (match or {}).get("source_id"),
                      "paths": [], "tests": []}],
    }
    exp_id = rd_patterns.save_experiment(private_store, card, actor=actor)
    exp = private_store.get_node(exp_id)
    exp_body = json.loads(exp["body"])
    known = {a["file"] for a in exp_body.get("areas_files") or []}
    exp_body["areas_files"] = (exp_body.get("areas_files") or []) + [
        f for f in suggest_files(private_store, " ".join(filter(None, [(match or {}).get("text"), problem])))
        if f["file"] not in known]
    exp_body["pattern_id"] = pattern["id"]
    exp_body["matched_task"] = (match or {}).get("source_id")
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(exp_body), exp_id])
    return exp_id


def skill_text(pattern: dict) -> str:
    """What our agents are told about an adopted pattern (after the mark and who accepted it)."""
    situation = pattern.get("situation") or pattern.get("problem_kind")
    # A lesson a person wrote (a rewritten public pattern, or a sketchpad finding) has a principle
    # worth telling; its limits are told too, so an agent does not apply it where it does not hold
    # (verification-aware adoption, Mo, 2027-01-01).
    lesson = pattern.get("situation") or pattern.get("kind") == "lesson"
    return " ".join(filter(None, [situation and f"Problem: {situation.rstrip('.')}.",
                                  pattern.get("mechanism") and f"How: {pattern['mechanism'].rstrip('.')}.",
                                  lesson and pattern.get("principle") and f"Principle: {pattern['principle']}",
                                  pattern.get("when_not") and f"Not when: {pattern['when_not'].rstrip('.')}."]))


def _planned(private_store, pattern: dict) -> list:
    """The files a suggestion applies to when R&D names none: the ones its card showed."""
    from zenos.manage.rd_explain import planned_files
    node = private_store.get_node(pattern["id"]) or {}
    body = json.loads(node.get("body") or "{}")
    match = _best_match(private_store, private_store, pattern["id"]) or {}
    return planned_files(private_store, pattern.get("matched_text") or match.get("text") or "",
                         body.get("problem_kind") or "")


def adopt(private_store, public_store, experiment_id: str, actor: str, files: list,
          text: Optional[str] = None, mark: str = MARK) -> str:
    """Only for an accepted experiment. Imports its public pattern with provenance and writes the
    Skill applied to `files` (our file node ids). Returns the Skill's id."""
    exp = private_store.get_node(experiment_id)
    if exp is None or exp.get("type") != "Experiment":
        raise ValueError(f"no experiment {experiment_id}")
    body = json.loads(exp.get("body") or "{}")
    if body.get("status") != "accepted":
        raise ValueError(f"{experiment_id} is {body.get('status') or 'not decided'}: R&D accepts it first")
    if body.get("adopted_as"):
        raise ValueError(f"{experiment_id} was already adopted as {body['adopted_as']}")
    files = [f for f in dict.fromkeys(files or [])]
    if not files:
        raise ValueError("name the files it applies to")
    missing = sorted(set(files) - private_store.node_ids_present(files))
    if missing:
        raise ValueError(f"not in this graph: {', '.join(missing)}")
    pattern_id = body.get("pattern_id")
    pattern_node = public_store.get_node(pattern_id) if pattern_id else None
    if pattern_node is None:
        raise ValueError(f"the experiment's public pattern {pattern_id} is not available")
    pattern = json.loads(pattern_node.get("body") or "{}")
    edge = private_store.con.execute(
        "SELECT score, why FROM edges WHERE type = 'evidence' AND src = ? AND dst = ?", [experiment_id, pattern_id]).fetchone()
    row = rd_patterns._fetch_node(public_store, pattern_id)
    provenance = {"public_id": pattern_id, "version": rd_patterns.PACKAGE_VERSION,
                  "hash": rd_patterns._content_hash(row)[:16],
                  "from": (pattern_node.get("source") or "").removeprefix("public_mirror:") or None,
                  "contributors": pattern.get("contributors") or []}
    source = f"public_graph@{provenance['version']}#{provenance['hash']}"
    said = text or skill_text(pattern)
    skill_id = "skill:" + hashlib.sha256((experiment_id + pattern_id).encode()).hexdigest()[:16]
    ts = now()
    private_store.insert_nodes([{
        "id": skill_id, "part": "private", "type": "Skill", "title": f"{mark}: {pattern.get('problem_kind') or pattern_id}"[:200],
        "body": json.dumps({"text": f"{mark} ({actor}): {said}", "areas": [], "agents": [], "node_types": [],
                            "origin": "public_graph", "from_pattern": pattern_id,
                            "provenance": provenance,
                            "experiment": experiment_id, "accepted_by": actor, "files": files}),
        "source": "rd_adopt", "created_at": ts, "visibility": "normal"}])
    private_store.insert_edges(
        [{"src": skill_id, "dst": f, "type": "applies_to", "created_at": ts} for f in files]
        + [{"src": skill_id, "dst": pattern_id, "type": "imported_from", "score": edge[0] if edge else None,
            "why": edge[1] if edge else "accepted experiment", "source": source,
            "confidence": edge[0] if edge else None, "created_at": ts},
           {"src": skill_id, "dst": experiment_id, "type": "learned_from", "created_at": ts}])
    body["adopted_as"] = skill_id
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), experiment_id])
    private_store.log_audit(actor, "pattern_adopted", target=skill_id,
                            details=json.dumps({"pattern": pattern_id, "experiment": experiment_id, "files": files,
                                                "provenance": provenance}))
    return skill_id


# ---- R&D's three choices on a suggestion (Mo, 2026-12-27): accept it, reject it, or try it first
# in an experiment - a temporary graph, a copy of ours with the suggested skill already in it.
# Accepting an experiment brings only what the experiment added into our graph; rejecting it
# deletes the temporary graph. Nothing reaches our agents before an accept.

def _suggested_files(private_store, experiment_body: dict, top: int = 3) -> list:
    """The files the experiment was suggested for that are files of ours (not areas or tasks)."""
    named = [f["file"] for f in (experiment_body.get("areas_files") or [])]
    if not named:
        return []
    found = {i for i, in private_store.con.execute(
        "SELECT id FROM nodes WHERE part = 'private' AND type IN ('CodeEntity', 'Document') AND id IN (SELECT unnest(?))",
        [named]).fetchall()}
    return [f for f in dict.fromkeys(named) if f in found][:top]


def accept_now(private_store, pattern: dict, actor: str, files: Optional[list] = None) -> dict:
    """Accept without an experiment: the suggestion becomes a Skill on the files named (or the
    ones it was suggested for), with its provenance."""
    files = files or _planned(private_store, pattern)
    exp_id = experiment_from_pattern(private_store, private_store, pattern, actor=actor)
    rd_patterns.accept_experiment(private_store, exp_id, actor=actor)
    skill = adopt(private_store, private_store, exp_id, actor=actor, files=files)
    return {"experiment_id": exp_id, "skill": skill}


def reject_now(private_store, pattern_id: str, actor: str) -> None:
    """Reject without an experiment: it is not suggested again."""
    rd_patterns.reject_pattern(private_store, pattern_id, actor=actor)


def start_experiment(private_store, store_path, pattern: dict, actor: str, files: Optional[list] = None) -> dict:
    """Try it first: an Experiment, then a temporary graph (a copy of ours) with the suggested
    skill already in it, marked as on trial, and a ready prompt for agents to work there. Our own
    graph gets only the Experiment and its Objective; no agent of ours is told anything."""
    from zenos.store.schema import Store

    files = files or _planned(private_store, pattern)
    exp_id = experiment_from_pattern(private_store, private_store, pattern, actor=actor)
    private_store.con.execute("CHECKPOINT")  # the copy must hold everything written so far
    prepared = rd_patterns.prepare_experiment(private_store, store_path, exp_id, actor=actor)
    body = json.loads(private_store.get_node(exp_id)["body"])
    trial = Store.open(prepared["graph_copy_path"], scope="private")
    try:
        rd_patterns.accept_experiment(trial, exp_id, actor=actor)  # in the copy only
        skill = adopt(trial, trial, exp_id, actor=actor, files=files, mark=TRIAL) if files else None
        trial.con.execute("CHECKPOINT")
    finally:
        trial.close()
    body.update({"stage": "trying", "trial_skill": skill, "trial_files": files})
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), exp_id])
    return {"experiment_id": exp_id, "graph_copy_path": prepared["graph_copy_path"],
            "agent_prompt": prepared["agent_prompt"], "files": files, "trial_skill": skill}


def _remove_copy(path: Optional[str]) -> None:
    from pathlib import Path
    for f in (path, f"{path}.wal") if path else ():
        Path(f).unlink(missing_ok=True)


def finish_experiment(private_store, experiment_id: str, answer: str, actor: str,
                      files: Optional[list] = None) -> dict:
    """R&D's decision after an experiment. accept: what the experiment added in its temporary
    graph (new nodes and links; never a change to what we already had) is brought into ours, the
    suggestion becomes a Skill here, and the temporary graph is deleted. reject: the temporary
    graph is deleted and our graph keeps only the record that it was tried and rejected."""
    from zenos.store.schema import Store

    exp = private_store.get_node(experiment_id)
    if exp is None or exp.get("type") != "Experiment":
        raise ValueError(f"no experiment {experiment_id}")
    body = json.loads(exp.get("body") or "{}")
    if body.get("stage") != "trying":
        raise ValueError(f"{experiment_id} is not being tried")
    copy_path = body.get("graph_copy_path")
    if answer == "reject":
        rd_patterns.reject_experiment(private_store, experiment_id, actor=actor)
        body = json.loads(private_store.get_node(experiment_id)["body"])
        body.update({"stage": "rejected", "graph_copy_path": None})
        private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), experiment_id])
        _remove_copy(copy_path)
        return {"merged": 0}
    if answer != "accept":
        raise ValueError("answer is accept or reject")
    trial_skill = body.get("trial_skill")
    merged_nodes, merged_edges = [], []
    if copy_path:
        trial = Store.open(copy_path, scope="private", read_only=True)
        try:
            ours = {i for i, in private_store.con.execute("SELECT id FROM nodes").fetchall()}
            cols = [c[0] for c in trial.con.execute("SELECT * FROM nodes LIMIT 0").description]
            for row in trial.con.execute("SELECT * FROM nodes").fetchall():
                node = dict(zip(cols, row))
                if node["id"] not in ours and node["id"] != trial_skill:
                    merged_nodes.append(node)
            have = {tuple(e) for e in private_store.con.execute("SELECT src, dst, type FROM edges").fetchall()}
            known = ours | {n["id"] for n in merged_nodes}
            ecols = [c[0] for c in trial.con.execute("SELECT * FROM edges LIMIT 0").description]
            for row in trial.con.execute("SELECT * FROM edges").fetchall():
                edge = dict(zip(ecols, row))
                if (edge["src"], edge["dst"], edge["type"]) not in have and trial_skill not in (edge["src"], edge["dst"]) \
                        and edge["src"] in known and edge["dst"] in known:
                    merged_edges.append(edge)
        finally:
            trial.close()
    private_store.insert_nodes(merged_nodes)
    private_store.insert_edges(merged_edges)
    rd_patterns.accept_experiment(private_store, experiment_id, actor=actor)
    skill = adopt(private_store, private_store, experiment_id, actor=actor,
                  files=files or body.get("trial_files") or _suggested_files(private_store, body))
    body = json.loads(private_store.get_node(experiment_id)["body"])
    body.update({"stage": "accepted", "graph_copy_path": None})
    private_store.con.execute("UPDATE nodes SET body = ? WHERE id = ?", [json.dumps(body), experiment_id])
    private_store.log_audit(actor, "experiment_merged", target=experiment_id,
                            details=json.dumps({"nodes": [n["id"] for n in merged_nodes], "edges": len(merged_edges)}))
    _remove_copy(copy_path)
    return {"skill": skill, "merged": len(merged_nodes)}
