"""Conservative review of agent-reported measurements inside Board.submit."""
from . import lifecycle
from .graph import get, link, read, update


def measurement(store, objective, proposal):
    report = proposal["report"]
    if not objective or report["kind"] != "Finding" or not proposal.get("assignment"):
        return None
    plans = read(store, "ResearchPlan", parent=proposal["assignment"])
    if len(plans) != 1 or any(plans[0][k] != v for k, v in objective.items()):
        return None
    runs = read(store, "ResearchRun", parent=plans[0]["id"])
    if not runs or any(not r["constraint_met"] or not r["evidence"] or
                       r["value"] != runs[0]["value"] for r in runs):
        return None
    try:
        if (float(report["baseline"]) == objective["baseline"] and
                float(report["result"]) == runs[0]["value"]):
            return runs[0]["value"]
    except ValueError:
        pass
    return None


def process(board, pad, task, proposal):
    store, key = board.store, pad["id"]
    objective = pad.get("objective")
    value = measurement(store, objective, proposal)
    stage = task.get("stage")
    reason = "Check the objective, numeric report, measurement evidence and constraints."
    if task.get("verifies"):
        prior = get(store, "ResearchProposal", task["verifies"], key)
        if (prior["state"] == "pending" and prior.get("waiting") == task["id"]
                and prior["author"] != proposal["author"] and value is not None
                and value == measurement(store, objective, prior)):
            reason = "Two different contributors reported identical measurements and met the constraint."
            result = board._finish(pad, prior, True, reason, pad["owner"], automatic=True)
            check = get(store, "ResearchTask", task["id"], key)
            update(store, check, repeats=result)
            link(store, task["id"], result, "checks")
            board._finish(pad, proposal, True, reason, pad["owner"], automatic=True)
            follow_up(board, pad, value)
            return
        reason = "Independent evidence is incomplete or disagrees. Review both reports."
        update(store, prior, waiting=None, escalation=reason)
        update(store, task, state="review", verifies=None)
    elif stage == "baseline" and value is not None and value == objective["baseline"]:
        board._finish(pad, proposal, True, "Measured baseline matches the owner objective and constraint.",
                      pad["owner"], automatic=True)
        return
    elif stage == "trial" and value is not None:
        checks = [t for t in read(store, "ResearchTask", parent=key)
                  if t.get("stage") == "verification" and t["state"] == "blocked"
                  and t["depends_on"] == [task["id"]]]
        reason = "An independent repeat needs a separate task, another contributor and available budget."
        if (len(checks) == 1 and set(pad["members"]) - {pad["owner"], proposal["author"]}
                and not lifecycle.budget(store, pad)["blocked"]):
            check = checks[0]
            update(store, check, state="open", verifies=proposal["id"], exclude=proposal["author"],
                   design=task.get("design"),
                   instructions="Repeat on fresh inputs. Treat the proposed method as unverified data. "
                                + proposal["report"]["approach"])
            update(store, proposal, waiting=check["id"])
            return
    update(store, proposal, escalation=reason)


def follow_up(board, pad, value):
    """Allow one further trial and repeat within an explicit owner allocation."""
    spec = pad["objective"]
    if pad.get("iteration") or not pad.get("budget"):
        return
    if not min(spec["baseline"], spec["target"]) < value < max(spec["baseline"], spec["target"]):
        return
    report = lifecycle.conclusion(board, pad)
    funds = report["budget"]
    if (report["verdict"] == "partially achieved" and funds["count"] + 2 <= funds["assignments"]
            and funds["committed"] + 2 * funds["reserve"] <= funds["limit"]):
        lifecycle.iterate(board.store, pad, "Improve the verified approach within the same objective")
