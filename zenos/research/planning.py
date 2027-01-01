"""Initial research tasks and a single, atomic refinement by a private contributor."""
import math

from .graph import clean, get, link, private_terms, put, read, require, transaction, update

FIELDS = ("title", "hypothesis", "metric", "direction", "target", "method", "constraint", "variable", "setting")


def add_task(store, key, stage, title, instructions, depends=(), **extra):
    task = put(store, "ResearchTask", dict(
        title=title, stage=stage, instructions=instructions, depends_on=list(depends),
        state="blocked" if depends else "open", agent=None, until=0, **extra), key)
    for dependency in depends:
        link(store, task, dependency, "depends_on")
    return task


def seed(store, key, title, goal, criteria):
    baseline = add_task(store, key, "baseline", "Measure the baseline for " + title,
                        "Record the current metric, units, inputs and repeatable procedure. "
                        "Identify missing thresholds before testing. Success criteria: " + criteria)
    trial = add_task(store, key, "trial", "Test an approach for " + title,
                     "State a falsifiable hypothesis. Change one factor, repeat the baseline procedure "
                     "and report the measured difference. Goal: " + goal, [baseline])
    add_task(store, key, "verification", "Verify the results for " + title,
             "Repeat the strongest result or investigate the failure on fresh inputs. "
             "Report discrepancies and check every criterion: " + criteria, [trial])


def refine(board, actor, key, experiments, identity):
    store = board.store
    require(store.scope == "private" and isinstance(experiments, list) and 1 <= len(experiments) <= 5)
    with transaction(store):
        pad = board.pad(actor, key)
        require(pad["status"] == "active" and not pad["public"] and pad.get("automatic")
                and not pad.get("refined") and identity["agent"] == actor)
        stages = {t.get("stage"): t for t in read(store, "ResearchTask", parent=key)}
        trial, verification = stages["trial"], stages["verification"]
        require(trial["id"] in verification["depends_on"])
        require(not trial.get("assignment") and trial["state"] in ("blocked", "open"))
        terms = private_terms(store)
        titles, hypotheses, conditions = set(), set(), set()
        for i, item in enumerate(experiments):
            require(isinstance(item, dict) and set(item) == set(FIELDS))
            target = item["target"]
            require(type(target) in (int, float) and math.isfinite(target))
            require(item["direction"] in ("at_most", "at_least"))
            fields = {k: clean(item[k], terms) for k in FIELDS if k != "target"}
            require(fields["constraint"].casefold().replace(" ", "_") not in ("at_most", "at_least"))
            condition = (fields["variable"].casefold(), fields["setting"].casefold())
            require(condition not in conditions and condition[0] != condition[1])
            conditions.add(condition)
            title = fields.pop("title")
            hypothesis = fields["hypothesis"].casefold()
            require(title.casefold() not in titles and hypothesis not in hypotheses)
            titles.add(title.casefold())
            hypotheses.add(hypothesis)
            design = dict(fields, target=target, owner_criteria=pad["criteria"])
            instructions = (f"Test only {fields['variable']} = {fields['setting']} for this task. "
                            f"Compare against the reviewed baseline. {fields['method']}")
            if i == 0:
                update(store, trial, title=title, design=design, instructions=instructions)
            else:
                task = add_task(store, key, "trial", title, instructions, trial["depends_on"], design=design,
                                iteration=pad.get("iteration", 0))
                if pad.get("mode") == "semi-autonomous" and pad.get("objective"):
                    add_task(store, key, "verification", "Verify " + title,
                             "Repeat this trial on fresh inputs.", [task], iteration=pad.get("iteration", 0))
                    continue
                verification["depends_on"].append(task)
                link(store, verification["id"], task, "depends_on")
        update(store, verification)
        update(store, pad, refined=True, planner=identity, version=pad["version"] + 1)
        unlock(store, key)
    return board.join(actor, key)


def unlock(store, key):
    tasks = read(store, "ResearchTask", parent=key)
    done = {t["id"] for t in tasks if t["state"] == "done"}
    for task in tasks:
        if task["state"] == "blocked" and task.get("depends_on") and done.issuperset(task["depends_on"]):
            update(store, task, state="open")
