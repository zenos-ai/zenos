"""zenos.public.lesson - the shape of a lesson on the public graph (PLAN.md section 17, step 7a).

A lesson is a general idea learned from real work, for any field: the situation it is for, what
worked, the principle behind it in words that fit other fields too, when not to use it, the
evidence (as counts, never instances) and the result. It is stored as a public Pattern with
kind "lesson", so the public graph links it to the rest of the graph and every company's
mirror, matching and R&D view handle it like any other pattern.

validate() is the whole contract: only these fields, only these value kinds, short texts. The
public server refuses anything else, so a field nobody looked at can never carry private data.
Who added it and when are set by the public server, never by the sender.
"""
from __future__ import annotations

KIND = "lesson"
TEXT_FIELDS = {"problem_kind": 300, "mechanism": 400, "principle": 300, "when_not": 300}
REQUIRED = ("problem_kind", "mechanism")
COUNT_BUCKETS = ("once", "2-5", "6-20", "more than 20")
OUTCOMES = ("resolved", "improved", "did not work", "unknown")
EVIDENCE_FIELDS = {"tests_passed": bool, "seen": COUNT_BUCKETS, "measured": bool}
MAX_AREAS, AREA_CHARS = 5, 40
# Two lessons with close principles are linked whatever their areas ("same_principle"): the far
# link that lets a lesson from one field reach work in another. Same starting threshold as the
# mechanism links; not calibrated on real lessons yet (the step 7b report shows its matches).
PRINCIPLE_SIMILARITY = 0.60
PRINCIPLE_TOP_K = 5
FIELDS = ("kind", *TEXT_FIELDS, "evidence", "outcome", "areas")


def bucket(n: int) -> str:
    """A count, as the public graph shows it."""
    if n <= 1:
        return "once"
    if n <= 5:
        return "2-5"
    if n <= 20:
        return "6-20"
    return "more than 20"


def is_lesson(pattern: dict) -> bool:
    return isinstance(pattern, dict) and pattern.get("kind") == KIND


def validate(lesson: dict, known_areas=None) -> list:
    """Every reason the public graph would refuse this lesson; [] when it is well formed.
    known_areas: the public graph's area ids; an area outside them is refused."""
    if not isinstance(lesson, dict):
        return ["a lesson is an object"]
    problems = [f"unknown field: {k}" for k in lesson if k not in FIELDS]
    if lesson.get("kind") != KIND:
        problems.append(f"kind must be {KIND!r}")
    for name, limit in TEXT_FIELDS.items():
        value = lesson.get(name)
        if value is None and name not in REQUIRED:
            continue
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{name} is required text" if name in REQUIRED else f"{name} must be text")
        elif len(value) > limit:
            problems.append(f"{name} is longer than {limit} characters")
    evidence = lesson.get("evidence", {})
    if not isinstance(evidence, dict):
        problems.append("evidence must be an object")
    else:
        for key, value in evidence.items():
            allowed = EVIDENCE_FIELDS.get(key)
            if allowed is None:
                problems.append(f"unknown evidence: {key}")
            elif allowed is bool and not isinstance(value, bool):
                problems.append(f"evidence {key} must be true or false")
            elif allowed is not bool and value not in allowed:
                problems.append(f"evidence {key} must be one of {', '.join(allowed)}")
    if lesson.get("outcome", "unknown") not in OUTCOMES:
        problems.append(f"outcome must be one of {', '.join(OUTCOMES)}")
    areas = lesson.get("areas", [])
    if (not isinstance(areas, list) or len(areas) > MAX_AREAS
            or any(not isinstance(a, str) or not a.strip() or len(a) > AREA_CHARS for a in areas)):
        problems.append(f"areas must be up to {MAX_AREAS} short texts")
    elif known_areas is not None:
        unknown = [a for a in areas if a not in set(known_areas)]
        if unknown:
            problems.append(f"areas not in the public graph's list: {', '.join(unknown)}")
    return problems
