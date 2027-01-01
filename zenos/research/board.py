"""Owner-side operations. Actor identity comes from the authenticated host."""
import time

from . import planning, lifecycle
from .attribution import assign, stamp
from .recommendations import OUTCOMES, recommend
from .graph import (clean, get, link, private_terms, put, read, report, require,
                    transaction, update)


class Board:
    scope = "private"

    def __init__(self, store, clock=time.time):
        require(store.scope == self.scope)
        self.store = store
        self.clock = clock

    def create(self, owner, title, goal, criteria, tasks=None, public=False, members=(), mode="semi-autonomous"):
        require(mode in ("semi-autonomous", "supervised"))
        if public or self.scope == "public" or tasks:
            mode = "supervised"
        require(type(public) is bool and isinstance(members, (tuple, list))
                and all(isinstance(m, str) and m for m in members))
        require(owner and (tasks is None or isinstance(tasks, list)), "Owner and task list required")
        tasks = tasks or []
        terms = private_terms(self.store)
        with transaction(self.store):
            key = put(self.store, "ResearchPad", dict(
                title=clean(title, terms), goal=clean(goal, terms), criteria=clean(criteria, terms),
                owner=owner, mode=mode, public=public, members=list(members), version=1, status="active", automatic=not tasks))
            if not tasks:
                planning.seed(self.store, key, title.strip(), goal.strip(), criteria.strip())
            for task in tasks:
                put(self.store, "ResearchTask", dict(title=clean(task, terms), state="open",
                                                    agent=None, until=0), key)
        return key

    def pad(self, actor, key, owner=False):
        pad = get(self.store, "ResearchPad", key)
        require(actor == pad["owner"] or
                (not owner and (pad["public"] or actor in pad["members"])))
        return pad

    def explore(self, actor):
        return [{"id": p["id"], "title": p["title"]} for p in read(self.store, "ResearchPad")
                if p["public"] or actor == p["owner"] or actor in p["members"]]

    def snapshot(self, actor, key):
        p = self.pad(actor, key)
        tasks = []
        for t in read(self.store, "ResearchTask", parent=key):
            state = t["state"]
            if state == "claimed" and t["until"] <= self.clock():
                state = "open"
            tasks.append(dict(id=t["id"], title=t["title"], state=state,
                              repeats=t.get("repeats")))
            if t.get("stage"):
                tasks[-1].update({k: t[k] for k in ("stage", "instructions", "depends_on", "design", "iteration") if k in t})
        if p.get("automatic"):
            order = {"baseline": 0, "trial": 1, "verification": 2}
            tasks.sort(key=lambda item: (item.get("iteration", 0), order.get(item.get("stage"), 3)))
        return dict(id=key, version=p["version"], tasks=tasks,
                    brief={"mode": p.get("mode", "supervised"), **{k: p[k] for k in ("title", "goal", "criteria", "status", "public")}},
                    findings=read(self.store, "ResearchResult", parent=key))

    def join(self, actor, key):
        state = self.snapshot(actor, key)
        focus = " ".join(t["title"] for t in state["tasks"] if t["state"] == "open")
        state["recommendations"] = recommend(self.store, actor, dict(state["brief"], id=key), focus)
        settings = self.pad(actor, key)
        if settings.get("objective"):
            state["objective"] = settings["objective"]
        if any(t.get("stage") for t in state["tasks"]):
            pad = self.pad(actor, key)
            trials = [t for t in read(self.store, "ResearchTask", parent=key) if t.get("stage") == "trial"
                      and t.get("iteration", 0) == pad.get("iteration", 0)]
            state["planning"] = dict(automatic=True, can_refine=pad["status"] == "active"
                                     and not pad["public"] and not pad.get("refined")
                                     and not any(t.get("assignment") for t in trials))
        return state

    def replicate(self, actor, key, result):
        """Assign an independent check. Record disagreement as readily as confirmation."""
        with transaction(self.store):
            pad = self.pad(actor, key, owner=True)
            require(pad["status"] == "active")
            data = get(self.store, "ResearchResult", result, key)
            for task in read(self.store, "ResearchTask", parent=key):
                if task.get("repeats") == result and task["state"] != "done":
                    return task["id"]
            author = self._result_author(key, result)
            task = put(self.store, "ResearchTask", dict(
                title="Independently check " + data["approach"], repeats=result,
                exclude=author, state="open", agent=None, until=0), key)
            link(self.store, task, result, "checks")
            update(self.store, pad, version=pad["version"] + 1)
            return task

    def archive(self, actor, key, reason=None):
        return lifecycle.archive(self, actor, key, reason)

    def claim(self, actor, key, task, identity=None, inputs=()):
        with transaction(self.store):
            p = self.pad(actor, key)
            require(actor and actor != p["owner"] and p["status"] == "active")
            t = get(self.store, "ResearchTask", task, key)
            return self._reserve(actor, key, p, t, identity, inputs)

    def next_task(self, actor, key, identity):
        """Select and reserve in the same writer transaction as a manual claim."""
        with transaction(self.store):
            return self._next(actor, key, identity)

    def work(self, actor, key, identity, limit):
        """Opt in to a bounded sequence, keeping its allowance on each assignment."""
        require(self.scope == "private" and identity.get("session"))
        require(type(limit) is int and 1 <= limit <= 10)
        with transaction(self.store):
            return self._next(actor, key, identity, limit)

    def _next(self, actor, key, identity, limit=None):
        """Caller holds the writer transaction, including on a submission handoff."""
        pad = self.pad(actor, key)
        require(actor and actor != pad["owner"] and identity["agent"] == actor)
        if pad["status"] != "active":
            return dict(status="archived")
        tasks = read(self.store, "ResearchTask", parent=key)
        if limit is not None:
            if pad["public"]:
                return dict(status="supervised_only")
            if pad.get("mode") == "semi-autonomous" and not pad.get("objective"):
                return dict(status="objective_required")
            # Prioritize independent checks over new trials.
            tasks.sort(key=lambda t: not bool(t.get("verifies")))
        now = self.clock()
        candidate = None
        busy = []
        excluded = False
        for task in tasks:
            if task["state"] == "claimed" and task["until"] > now:
                if task["agent"] == actor:
                    prior = get(self.store, "ResearchAssignment", task["assignment"], key)
                    if prior.get("session") == identity.get("session"):
                        candidate = task
                        break
                busy.append(task["until"])
            elif task["state"] in ("open", "claimed"):
                excluded_author = task.get("exclude")
                if limit is not None and task.get("repeats"):
                    excluded_author = self._result_author(key, task["repeats"])
                if excluded_author == actor:
                    excluded = True
                elif candidate is None:
                    candidate = task
        if candidate is None:
            if all(t["state"] == "done" for t in tasks):
                return dict(status="complete")
            if excluded:
                return dict(status="different_contributor_required")
            if any(t["state"] == "review" for t in tasks):
                return dict(status="awaiting_review")
            if busy:
                return dict(status="in_progress", earliest_expiry=min(busy))
            return dict(status="blocked")

        resumed = candidate["state"] == "claimed" and candidate["until"] > now
        if not resumed and pad.get("budget") and lifecycle.budget(self.store, pad)["blocked"]:
            return dict(status="budget_exhausted")
        notes = [] if pad["public"] else read(self.store, "ResearchHandoff", parent=key)[-6:]
        result = self._reserve(actor, key, pad, candidate, identity, [n["id"] for n in notes])
        result.update(status="resumed" if resumed else "claimed", task=candidate["id"],
                      title=candidate["title"], handoffs=notes,
                      findings=read(self.store, "ResearchResult", parent=key))
        if limit is not None:
            current = get(self.store, "ResearchTask", candidate["id"], key)
            assignment = get(self.store, "ResearchAssignment", current["assignment"], key)
            remaining = min(limit - 1, assignment.get("remaining", limit - 1))
            update(self.store, assignment, remaining=remaining,
                   objective=assignment.get("objective", pad.get("objective")))
            result.update(remaining=remaining, goal=pad["goal"], criteria=pad["criteria"])
        if candidate.get("repeats"):
            result["repeat_result"] = candidate["repeats"]
        if pad.get("objective"):
            result["objective"] = pad["objective"]
        if resumed and not pad["public"]:
            plans = read(self.store, "ResearchPlan", parent=candidate["assignment"])
            for plan in plans:
                plan["runs"] = read(self.store, "ResearchRun", parent=plan["id"])
            result["plans"] = plans
        return result

    def _result_author(self, key, result):
        """Manual approval can unlock a check without a provisional verifier."""
        source = self.store.con.execute(
            "SELECT dst FROM edges WHERE src=? AND source='research' AND type='derived_from'",
            [result]).fetchone()
        require(source)
        return get(self.store, "ResearchProposal", source[0], key)["author"]

    def _reserve(self, actor, key, p, t, identity, inputs):
        task = t["id"]
        require(actor != t.get("exclude"), "Requires a different contributor")
        require(t["state"] == "open" or (t["state"] == "claimed" and
                (t["until"] <= self.clock() or t["agent"] == actor)), "Task unavailable")
        when = self.clock()
        until = when + 3600
        identity = identity or {"agent": actor}
        require(identity["agent"] == actor)
        assignment = t.get("assignment")
        if assignment and t["state"] == "claimed" and t["until"] > when:
            old = get(self.store, "ResearchAssignment", assignment, key)
            require(old.get("session") == identity.get("session"), "Already held by another session")
        else:
            if p.get("budget"):
                require(not lifecycle.budget(self.store, p)["blocked"], "Budget exhausted")
                identity = dict(identity, reserved_cents=p["budget"]["reserve"])
            assignment = assign(self.store, key, t, identity, when, inputs)
        update(self.store, t, agent=actor, until=until, state="claimed", assignment=assignment)
        update(self.store, p, version=p["version"] + 1)
        hints = recommend(self.store, actor, p, t["title"])
        existing = {r[0] for r in self.store.con.execute(
            "SELECT dst FROM edges WHERE src=? AND type='recommended'", [assignment]).fetchall()}
        for hint in hints:
            if hint["id"] not in existing:
                link(self.store, assignment, hint["id"], "recommended")
        response = {"expires": until, "recommendations": hints}
        if t.get("stage"):
            response.update(stage=t["stage"], instructions=t["instructions"], design=t.get("design"),
                            owner_criteria=p["criteria"])
        return response

    def feedback(self, actor, key, task, recommendation, outcome, session=None):
        """One editable assessment per suggestion until the experiment is submitted."""
        require(isinstance(recommendation, str) and outcome in OUTCOMES)
        with transaction(self.store):
            pad = self.pad(actor, key)
            t = get(self.store, "ResearchTask", task, key)
            require(pad["status"] == "active" and t["state"] == "claimed"
                    and t["agent"] == actor and t["until"] > self.clock())
            assignment = get(self.store, "ResearchAssignment", t["assignment"], key)
            require(assignment.get("session") == session)
            require(self.store.con.execute(
                "SELECT 1 FROM edges WHERE src=? AND dst=? AND source='research' AND type='recommended'",
                [assignment["id"], recommendation]).fetchone())
            data = dict(recommendation=recommendation, outcome=outcome, recorded=stamp(self.clock()))
            for prior in read(self.store, "ResearchFeedback", parent=assignment["id"]):
                if prior["recommendation"] == recommendation:
                    update(self.store, prior, **data)
                    break
            else:
                node = put(self.store, "ResearchFeedback", data, assignment["id"])
                link(self.store, node, recommendation, "evaluates")
            return dict(outcome=outcome, status="awaiting experiment review")

    def submit(self, actor, key, task, values, session=None, *, worker=None):
        with transaction(self.store):
            p = self.pad(actor, key)
            require(actor and actor != p["owner"] and p["status"] == "active")
            t = get(self.store, "ResearchTask", task, key)
            data = report(values, private_terms(self.store))
            for old in read(self.store, "ResearchProposal", parent=key):
                if (old["author"] == actor and old["task"] == task and old["report"] == data
                        and old.get("assignment") == t.get("assignment") and old["state"] != "rejected"):
                    if worker and old.get("coordinated"):
                        return dict(proposal=old["id"], status=old["state"], next=dict(status="already_submitted"))
                    return old["id"]
            require(t["state"] == "claimed" and t["agent"] == actor and
                    t["until"] > self.clock(), "Claim or renew this task first")
            assignment = {}
            if t.get("assignment"):
                assignment = get(self.store, "ResearchAssignment", t["assignment"], key)
                require(assignment.get("session") == session)
            coordinated = bool(worker and session and "remaining" in assignment)
            if coordinated:
                require(worker["agent"] == actor and worker["session"] == session)
            proposal = put(self.store, "ResearchProposal", dict(
                assignment=t.get("assignment"), submitted=stamp(self.clock()),
                author=actor, task=task, report=data, state="pending",
                **({"coordinated": True} if coordinated else {}),
                **({"objective": p["objective"]} if self.scope == "public" and p.get("objective") else {})), key)
            link(self.store, proposal, task, "addresses")
            if t.get("assignment"):
                link(self.store, proposal, t["assignment"], "submitted_by")
            update(self.store, t, state="review")
            update(self.store, p, version=p["version"] + 1)
            if p.get("mode") == "semi-autonomous" and not p["public"] and self.scope == "private":
                from .autonomy import process
                process(self, p, t, get(self.store, "ResearchProposal", proposal, key))
            if coordinated:
                q = get(self.store, "ResearchProposal", proposal, key)
                if q.get("waiting"):
                    step = dict(status="different_contributor_required")
                elif q["state"] != "accepted":
                    step = dict(status="awaiting_review")
                elif not assignment["remaining"]:
                    step = dict(status="task_limit_reached")
                else:
                    step = self._next(actor, key, worker, assignment["remaining"])
                return dict(proposal=proposal, status=q["state"], next=step)
            return proposal

    def queue(self, actor, key):
        self.pad(actor, key, owner=True)
        proposals = read(self.store, "ResearchProposal", parent=key)
        for proposal in proposals:
            if proposal.get("assignment"):
                feedback = read(self.store, "ResearchFeedback", parent=proposal["assignment"])
                if feedback:
                    proposal["feedback"] = feedback
        return proposals

    def decide(self, actor, key, proposal, accept, reason, constraint=None):
        with transaction(self.store):
            p = self.pad(actor, key, owner=True)
            require(p["status"] == "active")
            q = get(self.store, "ResearchProposal", proposal, key)
            return self._finish(p, q, accept, reason, actor, constraint)

    def _finish(self, p, q, accept, reason, actor, constraint=None, *, automatic=False):
        """Apply a decision inside the submission or owner transaction."""
        key, proposal = p["id"], q["id"]
        require(q["state"] == "pending" and q["author"] != actor and reason.strip())
        t = get(self.store, "ResearchTask", q["task"], key)
        require(t["state"] == "review")
        if not automatic and q.get("waiting"):
            check = get(self.store, "ResearchTask", q["waiting"], key)
            if not accept:
                update(self.store, check, state="blocked", agent=None, until=0, verifies=None,
                       instructions="Repeat the revised trial on fresh inputs.", exclude=None)
            else:
                update(self.store, check, verifies=None)
        result = None
        if constraint is not None:
            import math
            require(self.scope == "public" and accept and constraint in ("met", "failed"))
            spec = q.get("objective")
            require(spec and spec == p.get("objective"))
            baseline = float(q["report"]["baseline"])
            value = float(q["report"]["result"])
            require(math.isfinite(value) and baseline == spec["baseline"])
            met = value >= spec["target"] if spec["target"] > baseline else value <= spec["target"]
            q["assessment"] = dict(value=value, constraint_met=constraint == "met",
                                   passed=met and constraint == "met", id=q["id"])
        if accept:
            data = report(q["report"], private_terms(self.store))
            result = put(self.store, "ResearchResult", data, key)
            link(self.store, result, proposal, "derived_from")
            if q.get("assignment"):
                for feedback in read(self.store, "ResearchFeedback", parent=q["assignment"]):
                    link(self.store, feedback["id"], result, "supported_by")
            if t.get("repeats"):
                link(self.store, result, t["repeats"], "independent_check_of")
        update(self.store, q, state="accepted" if accept else "rejected",
               decision=clean(reason), reviewer="Zenos" if automatic else actor, automatic=automatic)
        update(self.store, t, state="done" if accept else "open", agent=None, until=0)
        update(self.store, p, version=p["version"] + 1)
        if accept and p.get("automatic"):
            planning.unlock(self.store, key)
            if t.get("stage") == "trial":
                for check in read(self.store, "ResearchTask", parent=key):
                    if (check.get("stage") == "verification"
                            and (check["state"] == "open" or
                                 (not automatic and check["state"] in ("claimed", "review")))
                            and t["id"] in check["depends_on"] and not check.get("repeats")):
                        chosen = lifecycle.conclusion(self, p, check["depends_on"]).get("best")
                        candidate = chosen["id"] if chosen else result
                        update(self.store, check, repeats=candidate)
                        link(self.store, check["id"], candidate, "checks")
        return result

    def release(self, actor, key, result, public):
        """Explicit second decision. Only export a fresh generic record, never private IDs."""
        pad = self.pad(actor, key, owner=True)
        require(public.scope == "public" and pad["public"])
        item = get(self.store, "ResearchResult", result, key)
        item.pop("id")
        data = report(item, private_terms(self.store))
        with transaction(public):
            for old in read(public, "ResearchKnowledge"):
                if all(old[k] == v for k, v in data.items()):
                    return old["id"]
            return put(public, "ResearchKnowledge", data)
