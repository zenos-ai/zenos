"""Private task provenance. Only the host sets identities and records usage."""
from datetime import datetime, timezone

from .graph import clean, get, link, put, read, require, update


def profile(value):
    if isinstance(value, str):
        value = {"agent": value}
    fields = {"agent", "model", "client", "session", "role"}
    require(isinstance(value, dict) and "agent" in value and set(value) <= fields)
    require(all(isinstance(v, str) and len(v) <= 128 for v in value.values()))
    return {k: clean(v) for k, v in value.items()}


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds")


def assign(store, pad, task, identity, when, inputs):
    data = dict(identity, task=task["id"], started=stamp(when))
    key = put(store, "ResearchAssignment", data, pad)
    link(store, key, task["id"], "works_on")
    if identity.get("session"):
        session = "session:" + identity["session"]
        row = store.get_node(session)
        if row and row["part"] == "private" and row["type"] == "Session":
            link(store, key, session, "in_session")
    for note in inputs:
        link(store, key, note, "received")
    return key


def record_run(store, pad, proposal, calls, attempts):
    """Only the local test runner calls this after inspecting the provider responses."""
    item = get(store, "ResearchProposal", proposal, pad)
    assignment = get(store, "ResearchAssignment", item["assignment"], pad)
    require(assignment.get("client") == "Ollama" and calls and attempts)
    require(all(c["model"] == assignment["model"] for c in calls), "Unexpected model change")
    usage = dict(model_source="Ollama response", calls=len(calls), provider_cost_usd=0,
                 input_tokens=sum(c["input_tokens"] for c in calls),
                 output_tokens=sum(c["output_tokens"] for c in calls),
                 inference_ms=round(sum(c["duration_ns"] for c in calls)/1_000_000, 1))
    update(store, assignment, usage=usage, attempts=attempts)


def submissions(store, pad):
    tasks = {t["id"]: t for t in read(store, "ResearchTask", parent=pad)}
    assignments = {r["id"]: r for r in read(store, "ResearchAssignment", parent=pad)}
    notes = {n["id"]: n for n in read(store, "ResearchHandoff", parent=pad)}
    proposals = read(store, "ResearchProposal", parent=pad)
    linked = {q.get("assignment") for q in proposals}
    for key, assignment in assignments.items():
        if key not in linked:
            task = tasks[assignment["task"]]
            state = "superseded" if task.get("assignment") != key else "no submission"
            yield dict(task=task["title"], agent=assignment["agent"], role=assignment.get("role"),
                       client=assignment.get("client", "Unknown"), model=assignment.get("model", "Unknown"),
                       session=assignment.get("session"), started=assignment["started"], status=state)
    for q in proposals:
        a = assignments.get(q.get("assignment"), {})
        received = [notes[n]["author"] for (n,) in store.con.execute(
            "SELECT dst FROM edges WHERE src=? AND source='research' AND type='received'",
            [a.get("id")]).fetchall() if n in notes]
        attempts = a.get("attempts", [])
        best = min((m for m in attempts if m["identical"]), key=lambda m: m.get("vm_steps", m.get("queries")), default=None)
        yield dict(task=tasks[q["task"]]["title"], agent=q["author"], role=a.get("role"),
                   client=a.get("client", "Unknown"), model=a.get("model", "Unknown"),
                   session=a.get("session"), started=a.get("started"), submitted=q.get("submitted"),
                   received_from=received, usage=a.get("usage"), attempts=attempts,
                   best_valid_attempt=best, status=q["state"], **q["report"])


def render(pads):
    from pathlib import Path
    from tempfile import NamedTemporaryFile
    from flask import Flask, render_template

    with Flask(__name__).app_context():
        html = render_template("attribution.html", pads=pads)
    with NamedTemporaryFile("w", encoding="utf8", prefix="zenos-agents-", suffix=".html",
                            delete=False) as output:
        output.write(html)
    return Path(output.name).as_uri()
