"""Verification-aware adoption (sketchpad step 5, Mo, 2027-01-01).

For each R&D match: how well it is verified, its limits, whether it fits this company's own code, and
the decision zenos recommends - accept directly, experiment locally, or reject - so a finding that
was already repeated independently is not tested again for nothing. The person still decides.

The company's environment is read from its own graph: the languages of its files and the packages its
code imports (external `imports` edges), matched against the technology names of
zenos.research.technologies (ZENOS_RESEARCH_TECHNOLOGIES adds or removes names there).
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from zenos.research import technologies

# File suffix -> the language's name in technologies.GROUPS[""].
LANGUAGES = {"py": "Python", "pyi": "Python", "js": "JavaScript", "jsx": "JavaScript", "mjs": "JavaScript",
             "cjs": "JavaScript", "ts": "TypeScript", "tsx": "TypeScript", "java": "Java", "go": "Golang",
             "rs": "Rust", "rb": "Ruby", "php": "PHP", "kt": "Kotlin", "scala": "Scala", "cs": "C#",
             "cpp": "C++", "cc": "C++", "hpp": "C++"}
LANGUAGE_NAMES = {name.casefold() for name in LANGUAGES.values()}
LESSON_FIELDS = ("situation", "problem_kind", "goal", "approach", "mechanism", "principle", "when_not")

ACCEPT, EXPERIMENT, REJECT = "accept", "experiment", "reject"


def _detect(text: str):
    """Technology names in text; None when the host's technology file is broken (the card then says
    zenos cannot tell, and the sketchpad's own merge step reports the broken file)."""
    try:
        return technologies.detect(text, [])[0]
    except technologies.ConfigurationError:
        return None


def environment(private_store) -> dict:
    """{"languages": [...], "technologies": [...]} the company's own code uses (names as written in
    the technology list). Empty lists when no code has been read."""
    con = private_store.con
    files = [r[0] for r in con.execute(
        "SELECT json_extract_string(body, '$.file') FROM nodes WHERE type = 'CodeEntity' "
        "AND json_extract_string(body, '$.kind') = 'module'").fetchall() if r[0]]
    languages = sorted({LANGUAGES[s] for s in (PurePosixPath(f).suffix.lstrip(".").lower() for f in files)
                        if s in LANGUAGES})
    imports = [r[0] for r in con.execute(
        "SELECT DISTINCT e.dst FROM edges e LEFT JOIN nodes n ON n.id = e.dst "
        "WHERE e.type = 'imports' AND n.id IS NULL").fetchall()]
    words = set()
    for name in imports:
        for part in re.split(r"[./:@\\]+", name)[:2]:
            part = re.sub(r"\d+$", "", part.strip("-_"))
            if part:
                words.add(part)
    found = _detect(" ".join(sorted(words))) or []
    return {"languages": languages,
            "technologies": sorted({n for n in found if n.casefold() not in LANGUAGE_NAMES}, key=str.casefold)}


def verification(body: dict) -> dict:
    """How far the lesson is verified, in words a person reads."""
    evidence = body.get("evidence") if isinstance(body.get("evidence"), dict) else {}
    kind = body.get("verification")
    if kind == "catalog_verified":
        level, text = "independent", "Verified independently: the result was repeated in a research sketchpad."
    elif kind == "company_reported":
        level, text = "reported", "Measured by the company that shared it; not repeated independently."
    elif body.get("outcome") == "resolved":
        level, text = "tested", "Confirmed by the tests of the change it comes from; not repeated elsewhere."
    else:
        level, text = "unconfirmed", "Not confirmed by tests."
    if evidence.get("measured"):
        text += " It was measured" + (f" ({evidence['seen']} observations)." if evidence.get("seen") else ".")
    return {"level": level, "text": text}


def compatibility(body: dict, env: dict) -> dict:
    """Whether the technologies the lesson names are in this company's code."""
    named = _detect(" ".join(str(body.get(f) or "") for f in LESSON_FIELDS))
    if named is None:
        return {"status": "unknown", "found": [], "missing": [],
                "text": "The research technology list (ZENOS_RESEARCH_TECHNOLOGIES) cannot be read, "
                        "so zenos cannot tell whether it fits."}
    ours = {n.casefold() for n in env["languages"] + env["technologies"]}
    found = [n for n in named if n.casefold() in ours]
    missing = [n for n in named if n.casefold() not in ours]
    their_languages = [n for n in named if n.casefold() in LANGUAGE_NAMES]
    if not ours:
        status, text = "unknown", "Your code has not been read yet, so zenos cannot tell whether it fits."
    elif not named:
        status, text = "general", "It names no particular technology."
    elif not missing:
        status, text = "matches", "Your code uses " + ", ".join(found) + " too."
    elif their_languages and env["languages"] and not any(n.casefold() in ours for n in their_languages):
        status = "incompatible"
        text = f"It is about {', '.join(their_languages)} code; yours is {', '.join(env['languages'])}."
    else:
        status = "differs"
        text = ("It names " + ", ".join(missing) + ", which zenos did not find in your code"
                + (" (it did find " + ", ".join(found) + ")" if found else "") + ".")
    return {"status": status, "text": text, "found": found, "missing": missing}


def recommend(suggestion: dict, body: dict, env: dict) -> dict:
    """The card's verification, limitations, compatibility and recommended decision."""
    checked = verification(body)
    fits = compatibility(body, env)
    if suggestion.get("hidden"):
        decision, why = REJECT, "It shares no distinctive words with your work, so it is probably not relevant."
    elif fits["status"] == "incompatible":
        decision, why = REJECT, fits["text"]
    elif checked["level"] == "independent" and fits["status"] in ("matches", "general") and not suggestion.get("weak"):
        decision, why = ACCEPT, ("It was verified independently and fits your code, "
                                 "so there is no need to repeat the experiment.")
    else:
        reasons = []
        if suggestion.get("weak"):
            reasons.append("the match is weak")
        if checked["level"] != "independent":
            reasons.append("nobody has repeated the result independently")
        if fits["status"] in ("differs", "unknown"):
            reasons.append("your environment may differ" if fits["status"] == "differs"
                           else "zenos cannot tell whether it fits your code")
        decision = EXPERIMENT
        why = "Promising, but " + " and ".join(reasons) + ": try it in an experiment first." if reasons \
            else "Try it in an experiment first."
    return {"verification": checked, "limitations": str(body.get("when_not") or ""),
            "compatibility": fits, "recommendation": {"decision": decision, "why": why}}
