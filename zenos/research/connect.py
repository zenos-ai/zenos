"""Private sketchpad operations on the existing Connect server, under its writer lock."""
import math
import secrets
import time

from zenos.connect import person

from flask import jsonify, request

from .attribution import profile
from .board import Board
from .dashboard import dashboard, install_page
from .graph import clean, get, link, private_terms, put, read, require, transaction


def install(app, store, lock, sessions, person_sha):
    grants = {}
    require(isinstance(sessions, dict) and all(
        isinstance(k, str) and k for k in sessions))
    identities = {token: profile(v) for token, v in sessions.items()}
    delivered = {}
    app.extensions["research_sessions"] = {
        v["session"]: v for v in identities.values() if v.get("session")}
    install_page(app)
    board = Board(store)

    require(len(app.extensions["research_sessions"]) == sum("session" in v for v in identities.values()),
            "Research session IDs must be unique")

    def revoke(token):
        del grants[token]
        for entry in list(delivered):
            if entry[0] == token:
                del delivered[entry]

    @app.post("/api/research/<action>")
    def research_action(action):
        header = request.headers.get("Authorization", "")
        token = header[7:] if header.startswith("Bearer ") else ""
        if not request.content_length or request.content_length > 65536:
            return jsonify(error="Invalid body size"), 400
        data = request.get_json()
        if not isinstance(data, dict):
            return jsonify(error="Expected an object"), 400
        with lock:
            try:
                expected = person_sha()
                now = time.monotonic()
                for credential, (_, expiry, issuer) in list(grants.items()):
                    if expiry <= now or issuer != expected:
                        revoke(credential)
                given = request.headers.get(person.HEADER)
                if not header and given and expected and secrets.compare_digest(person.digest(given), expected):
                    if action == "delegate":
                        client = {"codex": "Codex", "claude": "Claude Code",
                                  "antigravity": "Antigravity", "grok": "Grok Build"}[data["client"]]
                        require(len(grants) < 128)
                        token = secrets.token_urlsafe(32)
                        identity = profile(dict(agent="agent:" + data["client"], client=client,
                                                session=secrets.token_hex(16)))
                        grants[token] = (identity, now + 3600, expected)
                        return jsonify(token=token, agent=identity["agent"], session=identity["session"])
                    identity = {"agent": "owner"}
                    viewer = request.headers.get("X-Zenos-Contributor")
                    if viewer:
                        require(action in ("discover", "join") and
                                viewer in ("codex", "claude", "antigravity", "grok"))
                        identity = {"agent": "agent:" + viewer}
                elif token in grants:
                    if action == "disconnect":
                        revoke(token)
                        return jsonify(ok=True)
                    identity = grants[token][0]
                    if action not in ("discover", "join", "claim", "next", "work", "decompose", "plan", "measure", "handoff", "feedback", "submit"):
                        return jsonify(error="Contributor access only"), 403
                else:
                    identity = identities.get(token)
                if not identity:
                    return jsonify(error="Session required"), 403
                actor = identity["agent"]
                if action == "manage":
                    from .lifecycle import manage
                    if actor != "owner" or header:
                        return jsonify(error="Registered owner required"), 403
                    return jsonify(manage(board, actor, data))
                if action == "dashboard":
                    if actor != "owner" or header:
                        return jsonify(error="Registered owner required"), 403
                    return jsonify(dashboard(board, data.get("key"), actor))
                if action == "discover":
                    options = []
                    for item in board.explore(actor):
                        state = board.snapshot(actor, item["id"])
                        if state["brief"]["status"] == "active":
                            options.append(dict(**item, goal=state["brief"]["goal"],
                                                visibility="public" if state["brief"]["public"] else "private",
                                                open_tasks=sum(t["state"] == "open" for t in state["tasks"])))
                    return jsonify(options)
                if action == "create":
                    require(actor == "owner")
                    return jsonify(board.create(actor, **data))
                key = data["key"]
                pad = board.pad(actor, key)
                if action in ("archive", "replicate"):
                    return jsonify(getattr(board, action)(actor, **data))
                if action == "join":
                    state = board.join(actor, key)
                    # Pending handoffs and contributor names never enter a public view.
                    state["handoffs"] = [] if pad["public"] else read(store, "ResearchHandoff", parent=key)[-6:]
                    for task in state["tasks"]:
                        claimed = get(store, "ResearchTask", task["id"], key)
                        task["mine"] = False
                        if task["state"] == "claimed" and claimed["agent"] == actor and claimed.get("assignment"):
                            current = get(store, "ResearchAssignment", claimed["assignment"], key)
                            task["mine"] = current.get("session") == identity.get("session")
                            if task["mine"]:
                                task["plans"] = read(store, "ResearchPlan", parent=current["id"])
                                for plan in task["plans"]:
                                    plan["runs"] = read(store, "ResearchRun", parent=plan["id"])
                    state["my_proposals"] = [
                        dict(task=q["task"], state=q["state"], id=q["id"])
                        for q in read(store, "ResearchProposal", parent=key) if q["author"] == actor]
                    if token:
                        delivered[token, key] = [n["id"] for n in state["handoffs"]]
                    return jsonify(state)
                if action == "decompose":
                    from .planning import refine
                    require((token, key) in delivered)
                    return jsonify(refine(board, actor, key, data["experiments"], identity))
                if action == "work":
                    require((token, key) in delivered, "Join before starting work")
                    return jsonify(board.work(actor, key, identity, data["max_tasks"]))
                if action == "next":
                    require((token, key) in delivered, "Join before requesting work")
                    return jsonify(board.next_task(actor, key, identity))
                if action == "claim":
                    require((header[7:], key) in delivered, "Join before claiming")
                    return jsonify(board.claim(actor, key, data["task"], identity, delivered.get((header[7:], key), ())))
                if action == "feedback":
                    return jsonify(board.feedback(actor, key, data["task"], data["recommendation"],
                                                  data["outcome"], identity.get("session")))
                if action == "submit":
                    return jsonify(board.submit(actor, key, data["task"], data["values"], identity.get("session"), worker=identity))
                if action == "queue":
                    return jsonify(board.queue(actor, key))
                if action == "review":
                    require(actor == pad["owner"] and type(data["accept"]) is bool)
                    return jsonify(dict(result=board.decide(actor, key, data["proposal"],
                                                            data["accept"], data["reason"])))
                if action in ("handoff", "plan", "measure"):
                    require(pad["status"] == "active" and not pad["public"], "Public work requires reviewed submissions")
                    task = get(store, "ResearchTask", data["task"], key)
                    require(task["state"] == "claimed" and task["agent"] == actor
                            and task["until"] > board.clock())
                    assignment = get(store, "ResearchAssignment", task["assignment"], key)
                    require(assignment.get("session") == identity.get("session"))
                    if action == "plan" and assignment.get("objective"):
                        objective = assignment["objective"]
                        require(objective == pad.get("objective"), "Objective changed since assignment")
                        for field, expected in objective.items():
                            if field in data:
                                value = data[field]
                                if field in ("baseline", "target"):
                                    require(not isinstance(value, bool))
                                    value = float(value)
                                require(value == expected, "Plan must match the owner objective")
                        data.update(objective)
                    if action != "handoff":
                        return jsonify(experiment(store, assignment["id"], action, data))
                    text = clean(data["text"], private_terms(store))
                    with transaction(store):
                        node = put(store, "ResearchHandoff", dict(author=actor, text=text), key)
                        link(store, node, task["id"], "reports_on")
                        link(store, node, assignment["id"], "written_by")
                    return jsonify(node)
            except (KeyError, OverflowError, ValueError, TypeError, AttributeError):
                return jsonify(error="Check membership, task lease and contribution fields"), 400
        return jsonify(error="Unknown operation"), 404


def experiment(store, assignment, action, data):
    """Only the current lease holder may record a plan or its measured runs."""
    terms = private_terms(store)
    with transaction(store):
        if action == "plan":
            require(not any(isinstance(data[k], bool) for k in ("baseline", "target")))
            baseline, target = float(data["baseline"]), float(data["target"])
            require(math.isfinite(baseline) and math.isfinite(target) and baseline != target)
            fields = {k: clean(data[k], terms) for k in ("hypothesis", "constraint", "metric")}
            plan = put(store, "ResearchPlan", dict(**fields, baseline=baseline, target=target), assignment)
            return {"plan": plan}
        design = get(store, "ResearchPlan", data["plan"], assignment)
        require(not isinstance(data["value"], bool))
        value = float(data["value"])
        require(math.isfinite(value) and data["constraint_met"] in ("yes", "no"))
        target = design["target"]
        met = value >= target if target > design["baseline"] else value <= target
        run = dict(value=value, met_target=met, constraint_met=data["constraint_met"] == "yes",
                   evidence=clean(data["evidence"], terms), source="agent reported")
        run["passed"] = met and run["constraint_met"]
        return dict(id=put(store, "ResearchRun", run, design["id"]), **run)
