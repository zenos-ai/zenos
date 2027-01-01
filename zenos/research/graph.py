"""Research is a scoped subgraph. No separate tables or full graph copies."""
import json
import math
import re
from contextlib import contextmanager
from uuid import uuid4

from zenos.manage.kpi import add_skill
from zenos.public.privacy import is_clean, redact_secrets
from zenos.store.schema import now

SOURCE = "research"
FIELDS = ("approach", "baseline", "result", "evidence", "limitations", "lesson")
KINDS = ("Finding", "Failure", "CandidateSkill")


def require(condition, message="Unavailable"):
    if not condition:
        raise ValueError(message)


def clean(value, terms=()):
    require(isinstance(value, str) and 0 < len(value.strip()) <= 2000
            and is_clean(value, terms) and not any(ord(c) < 32 for c in value),
            "Missing, oversized or potentially private text")
    return value.strip()


def report(values, terms=()):
    require(isinstance(values, dict) and set(values) == set(FIELDS) | {"kind"}
            and values["kind"] in KINDS, "Invalid contribution fields")
    return {"kind": values["kind"], **{k: clean(values[k], terms) for k in FIELDS}}


@contextmanager
def transaction(store):
    store.con.execute("BEGIN")
    try:
        yield
        store.con.execute("COMMIT")
    except BaseException:
        store.con.execute("ROLLBACK")
        raise


def link(store, src, dst, kind):
    store.insert_edges([dict(src=src, dst=dst, type=kind, source=SOURCE,
                             confidence=1.0, created_at=now())])


def put(store, kind, body, parent=None, relation="contains", key=None):
    key = key or "rd:" + uuid4().hex
    require(redact_secrets(json.dumps(body)) == json.dumps(body), "Secret-shaped text")
    store.insert_nodes([dict(id=key, type=kind, title=body.get("title", kind),
                             body=json.dumps(body), part=store.scope, source=SOURCE,
                             visibility=store.scope, created_at=now(), weight=1.0, importance=1.0)])
    if parent:
        link(store, parent, key, relation)
    return key


def read(store, kind, key=None, parent=None):
    sql = "SELECT id,body FROM nodes WHERE source=? AND part=? AND type=?"
    args = [SOURCE, store.scope, kind]
    if key:
        sql += " AND id=?"
        args.append(key)
    if parent:
        sql += " AND id IN (SELECT dst FROM edges WHERE src=? AND source=? AND type='contains')"
        args.extend([parent, SOURCE])
    return [dict(json.loads(body), id=i) for i, body in
            store.con.execute(sql + " ORDER BY created_at,id", args).fetchall()]


def get(store, kind, key, parent=None):
    require(isinstance(key, str) and key)
    rows = read(store, kind, key, parent)
    require(len(rows) == 1)
    return rows[0]


def update(store, row, **changes):
    body = {**row, **changes}
    key = body.pop("id")
    store.con.execute("UPDATE nodes SET body=?,updated_at=? WHERE id=? AND source=? AND part=?",
                      [json.dumps(body), now(), key, SOURCE, store.scope])


def private_terms(store):
    return [r[0] for r in store.con.execute(
        "SELECT title FROM nodes WHERE part='private' AND type IN ('CodeEntity','Document')"
    ).fetchall()] + list(store.own_repo_names)


def pull(store, snapshot):
    """Import a public-safe projection. Preserve local work across repeated pulls."""
    require(store.scope == "private")
    pad = snapshot["id"]
    key = "mirror:" + pad
    with transaction(store):
        old = read(store, "ResearchCopy", key)
        if old:
            require(old[0]["version"] <= snapshot["version"], "Stale snapshot")
            update(store, old[0], **snapshot["brief"], version=snapshot["version"])
        else:
            put(store, "ResearchCopy", dict(snapshot["brief"], version=snapshot["version"]), key=key)
        for group, kind in (("tasks", "ResearchTask"), ("findings", "ResearchResult")):
            for item in snapshot[group]:
                remote = item["id"]
                local = key + ":" + remote
                data = {k: v for k, v in item.items() if k != "id"}
                if group == "findings":
                    data = report(data)
                    data["origin"] = "public_graph" if snapshot["brief"]["public"] else "private_research"
                if read(store, kind, local, key):
                    update(store, get(store, kind, local, key), **data)
                else:
                    put(store, kind, data, key, key=local)
    return key


def record(store, pad, kind, text):
    require(store.scope == "private" and kind in ("Checkpoint", "Note", "Experiment"))
    key = "mirror:" + pad
    get(store, "ResearchCopy", key)
    require(text.strip(), "Empty record")
    return put(store, "Research" + kind, {"text": text}, key)


def adopt(store, result_id, target=None):
    require(store.scope == "private")
    item = get(store, "ResearchResult", result_id)
    require(item["kind"] == "CandidateSkill", "Only reviewed candidate skills can be adopted")
    if target:
        require(store.con.execute("SELECT 1 FROM nodes WHERE id=? AND part='private' AND type='CodeEntity'",
                                  [target]).fetchone(), "Select a local code entity")
    existing = store.con.execute("SELECT dst FROM edges WHERE src=? AND type='adopted_as' AND source=?",
                                 [result_id, SOURCE]).fetchone()
    with transaction(store):
        skill = existing[0] if existing else add_skill(
            store, "research-" + uuid4().hex, item["lesson"] + " Limits: " + item["limitations"],
            title=item["approach"])
        if not existing:
            body = json.loads(store.get_node(skill)["body"])
            # Never offer an imported skill as home-grown knowledge for re-publication.
            body.update(origin=item.get("origin", "public_graph"), learned_from=[result_id])
            if item.get("imported_from"):
                body["from_release"] = item["imported_from"]
            store.con.execute("UPDATE nodes SET body=? WHERE id=? AND part='private'",
                              [json.dumps(body), skill])
            link(store, skill, result_id, "learned_from")
            link(store, result_id, skill, "adopted_as")
        if target and not store.con.execute(
                "SELECT 1 FROM edges WHERE src=? AND dst=? AND type='applies_to'", [skill, target]).fetchone():
            link(store, skill, target, "applies_to")
    return skill


def recommend(public, query):
    """Search only reviewed releases. Return failures as warnings, never instructions."""
    require(public.scope == "public")
    words = set(query.casefold().split())
    scored = []
    for item in read(public, "ResearchKnowledge"):
        text = " ".join(item[k] for k in ("approach", "lesson", "limitations"))
        overlap = words.intersection(text.casefold().split())
        if overlap:
            scored.append((len(overlap), item))
    return [row for _, row in sorted(scored, key=lambda pair: -pair[0])[:5]]


def plan(store, pad, task, hypothesis, metric, baseline, target, constraint):
    """Lock the test design before recording observations."""
    require(store.scope == "private")
    local = "mirror:" + pad
    task_key = local + ":" + task
    get(store, "ResearchTask", task_key, local)
    require(all(isinstance(n, (int, float)) and math.isfinite(n) for n in (baseline, target))
            and baseline != target, "Specify distinct finite baseline and target values")
    with transaction(store):
        exp = put(store, "ResearchPlan", dict(hypothesis=clean(hypothesis), metric=clean(metric),
                  baseline=baseline, target=target, constraint=clean(constraint)), local)
        link(store, exp, task_key, "tests")
    return exp


def measure(store, pad, experiment, value, evidence, constraint_met):
    require(store.scope == "private" and math.isfinite(value) and type(constraint_met) is bool)
    local = "mirror:" + pad
    design = get(store, "ResearchPlan", experiment, local)
    target = design["target"]
    met = value >= target if target > design["baseline"] else value <= target
    with transaction(store):
        run = put(store, "ResearchRun", dict(plan=experiment, value=value, evidence=clean(evidence),
                  constraint_met=constraint_met, met_target=met, passed=met and constraint_met), local)
        link(store, run, experiment, "evaluates")
    return run


def import_release(store, item):
    """Copy a single released record. A separate adoption is required for guidance."""
    require(store.scope == "private" and isinstance(item, dict))
    data = dict(item)
    remote = data.pop("id", "")
    require(isinstance(remote, str) and re.fullmatch("rd:[0-9a-f]{32}", remote))
    data = report(data)
    key = "imported:" + remote
    with transaction(store):
        old = read(store, "ResearchResult", key)
        if old:
            require(old[0] == dict(data, id=key, imported_from=remote), "Changed release")
        else:
            put(store, "ResearchResult", dict(data, imported_from=remote), key=key)
    return key
