"""Graph-backed research closeout, evidence and owner-controlled follow-up work."""
import math

from .attribution import stamp
from .graph import clean, get, link, private_terms, put, read, require, transaction, update
from .planning import add_task


def budget(store, pad):
    rows = read(store, "ResearchAssignment", parent=pad["id"])
    limits = pad.get("budget", {})
    used = sum(a.get("reserved_cents", 0) for a in rows)
    cost = [a.get("usage", {}).get("provider_cost_usd") for a in rows]
    reported = sum(v for v in cost if v is not None)
    reserve = limits.get("reserve", 0)
    committed = sum(max(a.get("reserved_cents", 0), math.ceil((v or 0)*100))
                    for a, v in zip(rows, cost))
    remaining = limits.get("limit", 0) - committed
    blocked = bool(limits and (len(rows) >= limits["assignments"] or remaining < reserve))
    return dict(**limits, committed=committed, count=len(rows), reserved=used, reported_usd=reported,
                unknown_cost=cost.count(None), blocked=blocked)


def conclusion(board, pad, focus=None):
    store, key = board.store, pad["id"]
    tasks = {t["id"]: t for t in read(store, "ResearchTask", parent=key)}
    proposals = read(store, "ResearchProposal", parent=key)
    assignments = read(store, "ResearchAssignment", parent=key)
    objective = pad.get("objective")
    rows, checks, evidence = [], [], []
    result_ids = dict(store.con.execute("""
        SELECT e.dst,e.src FROM edges e JOIN edges c ON c.dst=e.src
        WHERE e.type='derived_from' AND c.src=? AND c.type='contains'
          AND e.source='research' AND c.source='research'""", [key]).fetchall())
    for q in proposals:
        if q["state"] != "accepted" or q["id"] not in result_ids:
            continue
        if focus and q["task"] not in focus:
            continue
        t = tasks[q["task"]]
        item = dict(id=result_ids[q["id"]], task=t["title"], author=q["author"],
                    **q["report"])
        evidence.append(item)
        if not objective or not q.get("assignment") or t.get("stage") == "baseline":
            continue
        if store.scope == "public":
            # Public reports carry no private experiment logs. A moderator must
            # attest the constraint against the submitted numeric evidence.
            if q.get("objective") != objective or not q.get("assessment"):
                continue
            run = q["assessment"]
        else:
            # Only the last measured attempt on an accepted assignment counts.
            plans = read(store, "ResearchPlan", parent=q["assignment"])
            if not plans or any(plans[-1][k] != objective[k] for k in objective):
                continue
            runs = read(store, "ResearchRun", parent=plans[-1]["id"])
            if not runs:
                continue
            run = runs[-1]
        row = dict(id=item["id"], value=run["value"], approach=item["approach"],
                   author=q["author"], constraint_met=run["constraint_met"],
                   passed=run["passed"] and item["kind"] != "Failure",
                   run=run["id"], repeats=t.get("repeats"), kind=item["kind"])
        if row["repeats"]:
            checks.append(row)
        elif t.get("stage") != "verification":
            rows.append(row)
    verdict, explanation = "inconclusive", "Set a measurable objective and review matching experiment runs."
    best = None
    verified = False
    if rows:
        direction = 1 if objective["target"] > objective["baseline"] else -1
        eligible = [r for r in rows if r["constraint_met"] and r["kind"] != "Failure"]
        if eligible:
            best = max(eligible, key=lambda r: direction*r["value"])
        if best and best["passed"]:
            repeats = [r for r in checks if r["repeats"] == best["id"] and r["author"] != best["author"]]
            verified = bool(repeats and all(r["passed"] for r in repeats))
            explanation = "Target reached. Request an independent repeat of this result."
            if repeats and not verified:
                explanation = "Independent checks disagree or failed. Investigate before concluding."
            if verified:
                verdict, explanation = "achieved", "The best result and its independent repeat met the objective."
        elif best and (best["value"]-objective["baseline"])*direction > 0:
            verdict, explanation = "partially achieved", "The metric improved without meeting the target."
        else:
            verdict, explanation = "failed", "No reviewed trial improved the metric while satisfying the constraint."
    unresolved = sum(t["state"] != "done" for t in tasks.values())
    if unresolved:
        verdict, explanation = "inconclusive", "Outstanding tasks remain. " + explanation
    if best and best["passed"]:
        related = [t for t in tasks.values() if t.get("repeats") == best["id"] and t["state"] == "done"]
        counted = [r for r in checks if r["repeats"] == best["id"]]
        if len(counted) < len(related):
            verdict, verified = "inconclusive", False
            explanation = "A repeat lacks matching measurements. Review its method and constraints."
    agents = []
    for a in assignments:
        agents.append({k: a.get(k) for k in ("agent", "client", "model", "started", "task")})
    return dict(goal=pad["goal"], criteria=pad["criteria"], objective=objective, verdict=verdict,
                explanation=explanation, best=best, checks=checks, verified=verified, evidence=evidence,
                unresolved=unresolved, pending=sum(q["state"] == "pending" for q in proposals),
                agents=agents, budget=budget(store, pad), inference_ms=sum(
                    a.get("usage", {}).get("inference_ms", 0) for a in assignments),
                recorded=stamp(board.clock()))


def archive(board, actor, key, reason=None):
    store = board.store
    with transaction(store):
        pad = board.pad(actor, key, owner=True)
        if pad["status"] == "archived":
            return key
        summary = conclusion(board, pad)
        require(not summary["unresolved"] or reason, "Provide a reason to stop unfinished work")
        summary["reason"] = clean(reason) if reason else "All tasks resolved"
        put(store, "ResearchConclusion", summary, key)
        for task in read(store, "ResearchTask", parent=key):
            if task["state"] == "claimed":
                update(store, task, state="open", agent=None, until=0)
        update(store, pad, version=pad["version"]+1, status="archived")
    return key


def manage(board, actor, data):
    key, action, store = data["key"], data["operation"], board.store
    pad = board.pad(actor, key, owner=True)
    if action == "merge":
        from .merge import merge
        return merge(board, actor, data)
    if action == "prepare_pattern":
        from .distribution import prepare
        return prepare(store, pad, data["result"], data["draft"])
    if action == "promote":
        from .promotion import promote
        return promote(board, actor, data)
    if action == "offer":
        from .promotion import offer
        return offer(store, key, data["result"])
    if action == "archive":
        return board.archive(actor, key, data.get("reason"))
    if action == "report":
        if pad["status"] == "archived":
            snapshots = read(store, "ResearchConclusion", parent=key)
            if snapshots:
                return snapshots[-1]
        return conclusion(board, pad)
    if action == "replicate":
        return board.replicate(actor, key, data["result"])
    terms = private_terms(store)
    with transaction(store):
        if action == "fork":
            title = clean(data["title"], terms)
            new = put(store, "ResearchPad", dict(title=title, owner=actor, goal=clean(data["goal"], terms),
                      criteria=clean(data["criteria"], terms), public=pad["public"], members=pad["members"],
                      version=1, status="active", automatic=True, mode=pad.get("mode", "supervised"), parent=key))
            from .planning import seed
            seed(store, new, title, data["goal"], data["criteria"])
            link(store, new, key, "forked_from")
            return new
        if action == "reopen":
            require(pad["status"] == "archived")
            update(store, pad, status="active", version=pad["version"]+1)
            return key
        require(pad["status"] == "active")
        if action == "objective":
            base, target = data["baseline"], data["target"]
            require(all(type(x) in (float, int) and math.isfinite(x) for x in (base, target)) and base != target)
            spec = dict(baseline=base, target=target, metric=clean(data["metric"], terms),
                        constraint=clean(data["constraint"], terms))
            put(store, "ResearchObjective", spec, key)
            update(store, pad, objective=spec, version=pad["version"]+1)
        elif action == "budget":
            limits = {k: data[k] for k in ("assignments", "reserve", "limit")}
            require(all(type(x) is int and 0 <= x <= 10**10 for x in limits.values()))
            require(limits["assignments"] > 0 and 0 < limits["reserve"] <= limits["limit"])
            update(store, pad, budget=limits, version=pad["version"]+1)
        elif action == "iterate":
            require(all(t["state"] == "done" for t in read(store, "ResearchTask", parent=key)))
            direction = clean(data["direction"], terms)
            iterate(store, pad, direction)
        else:
            raise ValueError("Unknown owner operation")
    return key



def iterate(store, pad, direction):
    key = pad["id"]
    iteration = pad.get("iteration", 0) + 1
    trial = add_task(store, key, "trial", direction, "Test a different hypothesis against the reviewed baseline.",
                     iteration=iteration)
    add_task(store, key, "verification", "Verify the new trial", "Repeat the trial on fresh inputs.", [trial], iteration=iteration)
    update(store, pad, automatic=True, refined=False, iteration=iteration, version=pad["version"]+1)
