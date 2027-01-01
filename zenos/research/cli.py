"""Use the configured Zenos server, or an explicit offline pilot."""
import argparse
import http.client
import json
import os
from contextlib import ExitStack

from zenos.store.schema import Store
from .graph import (FIELDS, KINDS, adopt, get, import_release, measure, plan,
                    private_terms, pull, read, record, report, require)


def remote(port, action, **payload):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"}
    token = os.getenv("ZENOS_RD_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        client.request("POST", "/research/" + action, json.dumps(payload), headers)
        response = client.getresponse()
        require(response.status == 200, f"Research request declined ({response.status})")
        return json.load(response)
    finally:
        client.close()


def parser():
    p = argparse.ArgumentParser(prog="zenos sketchpad")
    p.add_argument("--json", action="store_true", help="Return machine-readable output")
    p.add_argument("--port", type=int, help="Use an explicit standalone test pilot")
    p.add_argument("--graph", help="Local private Zenos graph path")
    commands = p.add_subparsers(dest="action", required=True)
    merge = commands.add_parser("merge", help="Preview or confirm a verified finding for the host graph")
    merge.add_argument("pad")
    merge.add_argument("--confirm", metavar="PREVIEW_ID", help="Use the ID printed by the preview")
    launch = commands.add_parser("connect", help="Start a contributor using your registered Zenos identity")
    launch.add_argument("client", choices=["codex", "claude"])
    trial = commands.add_parser("trial", help="Run one step of the offline two-worker exercise")
    trial.add_argument("step", choices=["start", "baseline", "batch", "status", "accept", "reject"])
    trial.add_argument("--file", default="var/sketchpad-trial.duckdb")
    trial.add_argument("--report", action="store_true", help="Render a read-only local HTML snapshot")
    results = commands.add_parser("results", help="Inspect a closed local acceptance graph read-only")
    results.add_argument("--report", action="store_true", help="Create a private, offline HTML report")
    serve = commands.add_parser("serve")
    serve.add_argument("--public-graph")
    create = commands.add_parser("create")
    for field in ("title", "goal", "criteria"):
        create.add_argument(field)
    create.add_argument("--mode", choices=("semi-autonomous", "supervised"), default="semi-autonomous",
                        help="Review policy for automatically planned private work")
    create.add_argument("--task", action="append", default=[], help="Specify tasks manually instead of automatic planning")
    create.add_argument("--member", action="append", default=[])
    create.add_argument("--public", action="store_true")
    demo = commands.add_parser("demo", help="Run an offline round trip using temporary graphs")
    demo.add_argument("--view", action="store_true", help="Show the disposable demo dashboard until Ctrl+C")
    commands.add_parser("explore")
    listing = commands.add_parser("list", help="Browse accessible sketchpads or search by title and goal")
    listing.add_argument("query", nargs="?", default="")
    listing.add_argument("--search")
    commands.add_parser("join").add_argument("pad")
    commands.add_parser("recommend").add_argument("query")
    copy = commands.add_parser("import", help="Import one reviewed release into your private graph")
    copy.add_argument("result")
    copy.add_argument("--confirm", action="store_true")
    adopt_import = commands.add_parser("adopt-import")
    adopt_import.add_argument("result")
    adopt_import.add_argument("--target")
    adopt_import.add_argument("--confirm", action="store_true")
    design = commands.add_parser("plan")
    for arg in ("pad", "task", "hypothesis", "metric", "constraint"):
        design.add_argument(arg)
    for arg in ("baseline", "target"):
        design.add_argument("--" + arg, type=float, required=True)
    run = commands.add_parser("measure")
    run.add_argument("pad")
    run.add_argument("--task", help="Claimed task on the connected server")
    run.add_argument("experiment")
    run.add_argument("value", type=float)
    run.add_argument("evidence")
    run.add_argument("--constraint", choices=["met", "failed"], required=True)
    for operation in ("report", "reopen", "fork", "iterate", "budget", "objective", "share"):
        cmd = commands.add_parser(operation)
        cmd.add_argument("pad")
        if operation == "fork":
            for field in ("title", "goal", "criteria"):
                cmd.add_argument(field)
        if operation == "iterate":
            cmd.add_argument("direction")
        if operation == "budget":
            for field in ("assignments", "limit", "reserve"):
                cmd.add_argument("--" + field, required=True, type=int, help="Count or amount in US cents")
        if operation == "objective":
            for field in ("metric", "constraint", "baseline", "target"):
                cmd.add_argument("--" + field, required=True, type=float if field in ("baseline", "target") else str)
        if operation == "share":
            cmd.add_argument("result")
            cmd.add_argument("--confirm", action="store_true")
    share_pattern = commands.add_parser("share-pattern", help="Preview a sanitized lesson for public review")
    share_pattern.add_argument("pad")
    share_pattern.add_argument("result")
    share_pattern.add_argument("draft", help="JSON file containing only reusable public lesson fields")
    share_pattern.add_argument("--confirm", metavar="PREVIEW_ID")
    commands.add_parser("offers")
    moderate = commands.add_parser("moderate")
    moderate.add_argument("offer")
    moderate.add_argument("decision", choices=["accept", "reject"])
    moderate.add_argument("--confirm", action="store_true")
    for name in ("clone", "pull", "status", "queue", "claim", "submit", "accept",
                 "reject", "release", "record", "adopt", "archive", "replicate"):
        sub = commands.add_parser(name)
        sub.add_argument("pad")
        if name == "archive":
            sub.add_argument("--reason")
        if name in ("claim", "submit"):
            sub.add_argument("task")
        if name == "submit":
            sub.add_argument("kind", choices=KINDS)
            for field in FIELDS:
                sub.add_argument("--" + field, required=True)
        if name == "accept":
            sub.add_argument("--public-constraint", choices=["met", "failed"],
                             help="Moderator attestation for numeric public reports")
        if name in ("accept", "reject"):
            sub.add_argument("proposal")
            sub.add_argument("reason")
        if name in ("release", "adopt", "replicate"):
            sub.add_argument("result")
        if name == "adopt":
            sub.add_argument("--target", help="Private CodeEntity ID for agent recommendations")
        if name == "record":
            sub.add_argument("kind", choices=("Note", "Checkpoint", "Experiment"))
            sub.add_argument("text")
            sub.add_argument("--task")
        if name in ("submit", "release", "adopt", "accept", "reject"):
            sub.add_argument("--confirm", action="store_true")
    return p


def run(a):
    def call(action, **kw):
        return remote(a.port, action, **kw)

    action = a.action
    if a.port is None and action not in ("demo", "trial", "results", "serve"):
        from zenos.connect.config import find_config
        import subprocess
        from functools import partial
        from .agent import send as request
        cfg = find_config() or {}
        send = partial(request, as_person=True)
        a.connected = True
        if action == "connect":
            require(not os.environ.get("ZENOS_RD_TOKEN"), "Start from your own terminal")
            grant = send(cfg, "delegate", dict(client=a.client))
            env = dict(os.environ, ZENOS_RD_TOKEN=grant["token"], ZENOS_RD_SESSION=grant["session"],
                       ZENOS_DEV=grant["agent"])
            for name in ("ZENOS_RD_PAD", "ZENOS_RD_SESSIONS", "ZENOS_PUBLIC_ADMIN_TOKEN"):
                env.pop(name, None)
            try:
                raise SystemExit(subprocess.call([a.client], env=env))
            finally:
                try:
                    request(cfg, "disconnect", {}, credential=grant["token"])
                except (OSError, ValueError, http.client.HTTPException):
                    print("Could not disconnect. Access expires within one hour.")
        if action in ("list", "explore"):
            query = (getattr(a, "search", None) or getattr(a, "query", "")).strip().casefold()
            return [item for item in send(cfg, "discover", {})
                    if query in (item["title"] + " " + item["goal"]).casefold()]
        if action == "create":
            from .workspace import binding, client
            state = binding(cfg)
            if state and state["solo"]:
                require(a.public and not a.member, "Public catalog creation requires --public and no private members")
                from .contributor import local_terms
                from .graph import clean
                terms = local_terms(state["server"], 10)
                for field in [a.title, a.goal, a.criteria, *a.task]:
                    clean(field, terms)
            if not a.task and not a.member and not a.public and state and not state["solo"]:
                a.member = ["agent:" + client(cfg, state)]
            return send(cfg, "create", dict(title=a.title, goal=a.goal, criteria=a.criteria,
                                            tasks=a.task, mode=a.mode, public=a.public, members=a.member))
        if action in ("join", "status", "pull", "clone"):
            result = send(cfg, "join", dict(key=a.pad))
            if action == "join":
                from .workspace import select
                select(cfg, a.pad)
            return result
        if action == "queue":
            return send(cfg, action, dict(key=a.pad))
        if action in ("offers", "moderate"):
            if action == "offers" or not a.confirm:
                return send(cfg, "manage", dict(operation="offers"))
            return send(cfg, "manage", dict(operation=action, offer=a.offer, accept=a.decision == "accept"))
        if action == "merge":
            return send(cfg, "manage", dict(operation="merge", key=a.pad, confirm=a.confirm))
        if action == "share-pattern":
            from .agent import post
            from .contributor import account
            from .distribution import confirmation
            from .workspace import binding
            state = binding(cfg)
            require(not (state and state["solo"]), "Use your private company workspace")
            with open(a.draft, encoding="utf-8") as source:
                draft = json.load(source)
            pattern = send(cfg, "manage", dict(operation="prepare_pattern", key=a.pad,
                                               result=a.result, draft=draft))
            user = account()
            url = user["public_url"].rstrip("/")
            token = confirmation(url, pattern)
            if not a.confirm:
                return dict(destination=url, pattern=pattern, confirm=token)
            require(url == os.getenv("ZENOS_PUBLIC_URL", "").rstrip("/") and token == a.confirm,
                    "Check the trusted public URL and refresh the preview")
            return post(url, "offer", dict(username=user["username"], pattern=pattern),
                        {"Authorization": "Bearer " + user["api_key"]})
        if action == "share":
            from .agent import post
            from .contributor import account
            summary = send(cfg, "manage", dict(operation="offer", key=a.pad, result=a.result))
            user = account()
            url = user["public_url"].rstrip("/")
            if not a.confirm:
                return dict(destination=url, summary=summary)
            require(url == os.getenv("ZENOS_PUBLIC_URL", "").rstrip("/"), "Confirm your trusted public server URL")
            return post(url, "offer", dict(username=user["username"], summary=summary),
                        {"Authorization": "Bearer " + user["api_key"]})
        if action in ("report", "archive", "reopen", "iterate", "fork", "budget", "objective"):
            payload = {k: v for k, v in vars(a).items()
                       if k not in ("action", "port", "graph", "json", "connected", "pad")}
            return send(cfg, "manage", dict(payload, key=a.pad, operation=action))
        if action == "replicate":
            from .workspace import binding
            if (binding(cfg) or {}).get("solo"):
                return send(cfg, "manage", dict(operation="replicate", key=a.pad, result=a.result))
            return send(cfg, action, dict(key=a.pad, result=a.result))
        if action in ("accept", "reject"):
            if not a.confirm:
                return send(cfg, "queue", dict(key=a.pad))
            payload = dict(key=a.pad, proposal=a.proposal, reason=a.reason, accept=action == "accept")
            if getattr(a, "public_constraint", None):
                from .workspace import binding
                require((binding(cfg) or {}).get("solo"), "Only public moderation accepts an attestation")
                payload["constraint"] = a.public_constraint
            return send(cfg, "review", payload)
        if action == "claim":
            return send(cfg, action, dict(key=a.pad, task=a.task))
        if action == "submit":
            data = report({k: getattr(a, k) for k in ("kind", *FIELDS)})
            if not a.confirm:
                return {"preview_only": data}
            return send(cfg, action, dict(key=a.pad, task=a.task, values=data))
        if action == "plan":
            return send(cfg, action, dict(key=a.pad, task=a.task, hypothesis=a.hypothesis,
                                          metric=a.metric, baseline=a.baseline, target=a.target,
                                          constraint=a.constraint))
        if action == "measure":
            require(a.task, "Provide --task for an active assignment")
            return send(cfg, action, dict(key=a.pad, task=a.task, plan=a.experiment,
                                          value=a.value, evidence=a.evidence,
                                          constraint_met="yes" if a.constraint == "met" else "no"))
        if action == "record" and a.kind == "Note":
            require(a.task, "Provide --task for an active assignment")
            return send(cfg, "handoff", dict(key=a.pad, task=a.task, text=a.text))
        raise ValueError("This action requires the isolated pilot with an explicit --port")
    if a.port is None:
        a.port = 8897
    if action == "results":
        from .attribution import submissions
        require(a.graph, "Specify --graph with the saved acceptance file")
        with Store.open(a.graph, "private", read_only=True) as store:
            return [dict(title=pad["title"], goal=pad["goal"], criteria=pad["criteria"],
                         submissions=list(submissions(store, pad["id"])))
                    for pad in read(store, "ResearchPad")]
    if action == "trial":
        from .trial import trial, render_report
        result = trial(a.file, a.step)
        if a.report:
            result["report"] = render_report(result)
        return result
    if action == "demo":
        from .demo import demo
        return demo(a.port if a.view else None)
    if action == "recommend":
        return call(action, query=a.query)
    if action == "explore":
        return call(action)
    if action == "create":
        return call(action, title=a.title, goal=a.goal, criteria=a.criteria, tasks=a.task, mode=a.mode,
                    public=a.public, members=a.member)
    if action == "replicate":
        return call(action, key=a.pad, result=a.result)
    if action in ("queue", "archive"):
        return call(action, key=a.pad)
    if action == "claim":
        return call(action, key=a.pad, task=a.task)
    if action in ("accept", "reject"):
        if action == "accept" and not a.confirm:
            return call("queue", key=a.pad)
        return call("decide", key=a.pad, proposal=a.proposal, reason=a.reason,
                    accept=action == "accept")
    if action == "release":
        if not a.confirm:
            return call("snapshot", key=a.pad)["findings"]
        return call(action, key=a.pad, result=a.result)

    require(a.graph, "Specify --graph before the command")
    with ExitStack() as stack:
        store = stack.enter_context(Store.open(a.graph, "private"))
        if action == "import":
            item = call("knowledge", key=a.result)
            require(item["id"] == a.result)
            return import_release(store, item) if a.confirm else item
        if action == "adopt-import":
            key = "imported:" + a.result
            item = get(store, "ResearchResult", key)
            return adopt(store, key, a.target) if a.confirm else item
        if action == "serve":
            from werkzeug.serving import make_server
            from .server import create_app
            public = stack.enter_context(Store.open(a.public_graph, "public")) if a.public_graph else None
            tokens = json.loads(os.environ.get("ZENOS_RD_SESSIONS", "{}"))
            require("owner" in tokens.values(), "Set in-memory session credentials")
            with make_server("127.0.0.1", a.port, create_app(store, tokens, public)) as server:
                return server.serve_forever()
        if action in ("clone", "pull"):
            return pull(store, call("snapshot", key=a.pad))
        local = "mirror:" + a.pad
        brief = get(store, "ResearchCopy", local)
        if action == "plan":
            return plan(store, a.pad, a.task, a.hypothesis, a.metric, a.baseline, a.target, a.constraint)
        if action == "measure":
            return measure(store, a.pad, a.experiment, a.value, a.evidence, a.constraint == "met")
        if action == "status":
            state = {"brief": brief}
            for kind in ("Task", "Result", "Plan", "Run", "Experiment", "Checkpoint", "Note"):
                rows = read(store, "Research" + kind, parent=local)
                for row in rows:
                    row["id"] = row["id"].removeprefix(local + ":")
                state[kind] = rows
            return state
        if action == "record":
            return record(store, a.pad, a.kind, a.text)
        if action == "adopt":
            item = get(store, "ResearchResult", local + ":" + a.result, local)
            return adopt(store, item["id"], a.target) if a.confirm else item
        if action == "submit":
            get(store, "ResearchTask", local + ":" + a.task, local)
            data = report({k: getattr(a, k) for k in ("kind", *FIELDS)}, private_terms(store))
            if not a.confirm:
                return {"preview_only": data}
            return call(action, key=a.pad, task=a.task, values=data)


def main(argv):
    p = parser()
    try:
        args = p.parse_args(argv)
        result = run(args)
        if args.json:
            print(json.dumps(result, indent=2))
        elif args.action == "results" and args.report:
            from .attribution import render
            print("Private report:", render(result))
        elif args.action == "reject" and args.confirm:
            print("Proposal rejected. The task is open for another attempt.")
        elif result is not None:
            from .messages import message
            print(message(args, result))
    except (ValueError, OSError) as exc:
        p.error(str(exc))
