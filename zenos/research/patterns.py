"""Build a host lesson and its separate evidence record without model calls."""

from zenos.public import lesson
from zenos.share import area_list
from .graph import FIELDS, clean, private_terms, require
from .promotion import choices, generic
from .technologies import detect


def draft(store, key, conclusion, summary, checks):
    objective = conclusion["objective"]
    terms = private_terms(store) if store.scope == "private" else ()
    metric = clean(objective["metric"], terms)
    constraint = clean(objective["constraint"], terms)
    direction = "Reduce" if objective["target"] < objective["baseline"] else "Increase"
    text = " ".join([metric, summary["approach"], summary["lesson"], summary["evidence"]])
    known = area_list.ids(store)
    if store.scope == "public":
        from zenos.public.area_nodes import listing
        known = [a["id"] for a in listing(store)["areas"]] or known
    technologies, areas = detect(text, known)
    pattern = dict(kind=lesson.KIND, problem_kind=f"{direction} {metric}",
                   mechanism=summary["approach"], principle=summary["lesson"],
                   when_not=summary["limitations"], outcome="resolved",
                   evidence=dict(measured=True, seen=lesson.bucket(1 + len(checks))),
                   areas=areas[:lesson.MAX_AREAS])
    # Keep the original wording in the report when a lesson needs a shorter preview.
    for field, limit in lesson.TEXT_FIELDS.items():
        if len(pattern[field]) > limit:
            pattern[field] = pattern[field][:limit-1].rstrip() + "…"
    require(not lesson.validate(pattern, known), "Invalid research lesson")

    selections = choices(store, key)
    failures = []
    for row in conclusion["evidence"]:
        if row["kind"] != "Failure":
            continue
        if store.scope == "public":
            generic({k: row[k] for k in (*FIELDS, "kind")})
        elif selections.get(row["id"], {}).get("destination") != "team":
            continue
        failures.append(clean(row["approach"], terms))
    history = [dict(value=c["value"], constraint_met=c["constraint_met"], passed=c["passed"])
               for c in conclusion["checks"] if c["id"] in checks]
    details = dict(technologies=technologies, checks=constraint, failed_approaches=failures,
                   verification=history, evidence=summary["evidence"],
                   measured_result=conclusion["best"]["value"])
    return pattern, details
