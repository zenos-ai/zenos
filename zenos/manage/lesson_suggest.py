"""zenos.manage.lesson_suggest - `zenos suggest-lessons`: lessons for the public graph, made from
what this organisation learned (PLAN.md section 17, step 7b part 3).

What qualifies: an approved Skill or Rule of this organisation, and a note on the board that tests
or a person confirmed (zenos.manage.learn.candidates; notes that only coordinate the team are not
candidates). Each one not proposed before is given to the user's AI, which writes it as a general
lesson: the situation, what worked, the principle in words that fit other fields too, and when not
to use it, with no name of this organisation in it. zenos adds what the graph knows (the evidence
as counts, the outcome, the areas from the labels of the files it is about), scans it for private
names and for text that leads back to one private file, and records what passes as a proposal
(zenos.manage.lessons): nothing leaves.

The person then sees each proposal exactly as it would sit in the public graph, with who wrote it
and when and what it would connect to there (lessons with a close principle, near or in another
field), and agrees, edits or drops it. Agreeing does not send it: publishing is its own step.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Optional

from zenos.manage import lessons
from zenos.public import lesson as shape
from zenos.public import privacy

PROMPT = """Write each item below as a general lesson that people in any company, and in other
fields, can use. Give, in plain words:
- "problem_kind": one sentence on the situation it is for.
- "mechanism": one or two sentences on what to do, that worked here.
- "principle": one sentence on the idea behind it, said so it fits other fields too.
- "when_not": when not to use it (leave it out if you do not know).
Never use names from this organisation: no product, company, team, person, server, file, class or
function names, and no numbers that point to one system. Say what kind of thing it is instead.
Example - item: "Before releasing billing-api, run alembic migrations on the staging-eu replica"
-> {"problem_kind": "A release changes the database schema", "mechanism": "Before a release, run
the database migrations on a copy of production first", "principle": "Try an irreversible change
on a faithful copy before doing it for real", "when_not": "When no copy of production can be made"}.
Answer with only a JSON array: [{"id": "<id>", "problem_kind": "...", "mechanism": "...",
"principle": "...", "when_not": "..."}, ...]"""
WRITTEN = ("problem_kind", "mechanism", "principle", "when_not")


def _body(node: Optional[dict]) -> dict:
    return json.loads((node or {}).get("body") or "{}")


def _files_of(store, node_ids: list) -> list:
    rows = store.con.execute(
        "SELECT DISTINCT dst FROM edges WHERE src IN (SELECT unnest(?)) AND type = 'applies_to'", [node_ids]).fetchall()
    return [r[0] for r in rows]


def sources(store, model=None) -> list:
    """Everything that may become a lesson and has not been proposed yet: [{"id" (the proposal it
    would be), "sources", "kind", "text", "files", "tests_passed", "seen"}]."""
    from zenos.manage import learn
    from zenos.public import skill_share
    out = []
    for entry in skill_share.publishable(store):
        if entry.get("published_as"):
            continue  # already in the public graph as a skill
        node = store.get_node(entry["id"])
        body = _body(node)
        out.append({"sources": [entry["id"]], "kind": node["type"], "text": entry["text"] or entry["title"],
                    "files": _files_of(store, [entry["id"]]), "tests_passed": bool(body.get("confirmed_by_tests")),
                    "seen": max(1, len(body.get("learned_from") or []))})
    for found in learn.candidates(store, model=model):
        if not found.get("confirmed") or found.get("status") != "new":
            continue  # an approved one is a Skill above; an unconfirmed note is not a lesson yet
        out.append({"sources": sorted(found["evidence"]), "kind": "note", "text": found["text"],
                    "files": learn._file_nodes(store, found.get("files") or []), "tests_passed": True,
                    "seen": len(found["evidence"])})
    kept, seen_ids = [], set()
    for item in out:
        present = sorted(store.node_ids_present(item["sources"]))
        if not present:
            continue
        item["sources"] = present
        item["id"] = lessons._id(present)
        if item["id"] in seen_ids or lessons.already_proposed(store, present):
            continue
        seen_ids.add(item["id"])
        kept.append(item)
    return kept


def to_write(store, model=None) -> dict:
    """What the user's AI needs to write the lessons: the rules for writing and each item's text."""
    return {"instructions": PROMPT,
            "items": [{"id": s["id"], "kind": s["kind"], "text": s["text"]} for s in sources(store, model)]}


def areas_of(store, files: list, known: Optional[list] = None, limit: int = 3) -> list:
    """The most common areas in the labels of the files a lesson is about (only areas on the
    public graph's list)."""
    from zenos.share import labels
    counts = Counter()
    if files:
        for body_s, card in store.con.execute(
                "SELECT body, card FROM nodes WHERE id IN (SELECT unnest(?))", [files]).fetchall():
            label = labels.best(json.loads(body_s or "{}"), card)
            counts.update((label or {}).get("areas") or [])
    allowed = set(known) if known is not None else None
    return [a for a, _ in counts.most_common() if allowed is None or a in allowed][:limit]


def scan(lesson: dict, dictionary: list, own_names: list, lead=None, known_areas=None) -> list:
    """Every reason the lesson may not be proposed: its shape (zenos.public.lesson), private names
    from this graph, this organisation's own names in any case, and text that leads back to one
    private file."""
    problems = shape.validate(lesson, known_areas)
    text = json.dumps(lesson, sort_keys=True)
    problems += [f"{p['kind']}: {p['match']}" for p in privacy.find_leaks(text, dictionary)]
    problems += [f"internal_name: {m.group(0)}" for name in own_names
                 for m in re.finditer(re.escape(name), text, flags=re.I)]
    if lead is not None and not problems:
        words = ". ".join(str(lesson.get(k) or "") for k in ("problem_kind", "mechanism", "principle"))
        if lead(words):
            problems.append("leads_back: it describes one of this organisation's own files so closely that a "
                            "reader could tell which: say it more generally")
    return problems


def save_written(store, items: list, dictionary: list, own_names: list, by: str, lead=None,
                 known_areas=None, model=None) -> dict:
    """Records each lesson the AI wrote that passes the scan as a proposal; the others come back
    with the reasons."""
    waiting = {s["id"]: s for s in sources(store, model)}
    out = {"saved": [], "refused": []}
    for item in items or []:
        item = item if isinstance(item, dict) else {}
        found = waiting.get(item.get("id"))
        if found is None:
            out["refused"].append({"id": item.get("id"), "problems": ["not waiting for a lesson (unknown or proposed already)"]})
            continue
        lesson = {"kind": shape.KIND, **{k: str(item[k]).strip() for k in WRITTEN if str(item.get(k) or "").strip()},
                  "evidence": {"tests_passed": found["tests_passed"], "seen": shape.bucket(found["seen"])},
                  "outcome": "resolved" if found["tests_passed"] else "unknown",
                  "areas": areas_of(store, found["files"], known_areas)}
        problems = scan(lesson, dictionary, own_names, lead, known_areas)
        if problems:
            out["refused"].append({"id": found["id"], "problems": problems})
            continue
        lessons.propose(store, lesson, found["sources"], by=by)
        out["saved"].append(found["id"])
    return out


def connections(store, lesson: dict, model) -> list:
    """What the lesson would connect to in the public graph, from this organisation's copy of it:
    accepted public lessons whose principle is close to this one's (the public service links them
    the same way when it is published), best first; "far" when they share no area."""
    principle = lesson.get("principle") or lesson.get("mechanism")
    rows = store.con.execute(
        "SELECT id, title, body FROM nodes WHERE part = 'public' AND type = 'Pattern' "
        "AND json_extract_string(body, '$.kind') = ?", [shape.KIND]).fetchall()
    others = [(i, t, json.loads(b or "{}")) for i, t, b in rows]
    others = [o for o in others if o[2].get("principle") or o[2].get("mechanism")]
    if not principle or not others or model is None:
        return []
    vectors = model.encode([principle] + [o[2].get("principle") or o[2]["mechanism"] for o in others],
                           normalize_embeddings=True)
    found = []
    for (pid, title, body), vec in zip(others, vectors[1:]):
        score = float(vectors[0] @ vec)
        if score >= shape.PRINCIPLE_SIMILARITY:
            far = not (set(lesson.get("areas") or []) & set(body.get("areas") or []))
            found.append({"id": pid, "title": body.get("problem_kind") or title, "score": round(score, 3), "far": far})
    return sorted(found, key=lambda c: -c["score"])[:shape.PRINCIPLE_TOP_K]


def to_review(store, model=None) -> list:
    """The proposals waiting for the person, each exactly as it would be published, with who wrote
    it and when, and what it would connect to."""
    out = []
    for proposal in lessons.proposals(store, "proposed"):
        first = proposal["history"][0]
        out.append({"id": proposal["id"], "lesson": proposal["lesson"], "written_by": first["by"], "at": first["at"],
                    "sources": proposal["sources"], "connects_to": connections(store, proposal["lesson"], model)})
    return out


def decide(store, proposal_id: str, answer: str, by: str, lesson: Optional[dict] = None,
           dictionary: Optional[list] = None, own_names: Optional[list] = None, lead=None,
           known_areas=None, reason: Optional[str] = None) -> dict:
    """The person's answer: "agree" (optionally with their edited lesson, scanned again) or "drop"."""
    if answer == "drop":
        return lessons.decide(store, proposal_id, "dropped", by, reason=reason)
    if answer != "agree":
        raise ValueError("the answer is agree or drop")
    if lesson is not None:
        problems = scan(lesson, dictionary or [], own_names or [], lead, known_areas)
        if problems:
            raise ValueError("the edited lesson cannot be published: " + "; ".join(problems))
    return lessons.decide(store, proposal_id, "agreed", by, reason=reason, lesson=lesson)


STATES = ("waiting", "proposed", "agreed", "published", "dropped")


def listing(store, model=None) -> dict:
    """Everything that could go to the public graph, in one list, by state: "waiting" (learned here,
    no lesson written yet: the user's AI writes it), "proposed" (written, waiting for the person),
    "agreed" (the person agreed; ready to publish), "published" (with its public id) and "dropped"."""
    out = {state: [] for state in STATES}
    out["waiting"] = [{"id": s["id"], "kind": s["kind"], "text": s["text"]} for s in sources(store, model)]
    for proposal in lessons.proposals(store):
        first, last = proposal["history"][0], proposal["history"][-1]
        item = {"id": proposal["id"], "lesson": proposal["lesson"], "written_by": first["by"], "at": first["at"],
                "decided_by": last["by"] if proposal["status"] != "proposed" else None,
                "public_id": proposal.get("public_id")}
        if proposal["status"] == "proposed":
            item["connects_to"] = connections(store, proposal["lesson"], model)
        out[proposal["status"]].append(item)
    return out


def record_published(store, proposal_id: str, public_id: str, by: str) -> dict:
    """The public service took the agreed lesson: its public id and who published it."""
    return lessons.decide(store, proposal_id, "published", by, public_id=public_id)
