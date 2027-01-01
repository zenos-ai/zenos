"""Disposable offline verification. All measurements and identities are fictional."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import ExitStack

from zenos.store.schema import Store
from zenos.recommend.scope import applies_to
from .board import Board
from .graph import adopt, import_release, pull, recommend, record, require


def demo(port=None):
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        def graph(name, part="private"):
            return stack.enter_context(Store.open(Path(tmp) / name, part))

        host, ada, ben, company = [graph(name) for name in ("host", "ada", "ben", "company")]
        world = graph("shared", "public")
        board = Board(host)
        pad = board.create("owner", "Reduce energy use by batching requests", "Test whether grouping requests reduces repeated setup work.",
                           "Save at least 20% with latency growth under 5%",
                           ["Batch compatible requests", "Test larger batches"], public=True)
        snapshot = board.snapshot(None, pad)
        for agent, store, task, kind, result, lesson in zip(
                ("Ada", "Ben"), (ada, ben), snapshot["tasks"], ("CandidateSkill", "Failure"),
                ("76 units, latency +3%", "68 units, latency +14%"),
                ("Share setup to reduce repeated cost", "Large batches exceeded latency limits")):
            pull(store, snapshot)
            board.claim(agent, pad, task["id"])
            record(store, pad, "Checkpoint", "Private scratch " + agent)
            record(store, pad, "Experiment", task["title"])
            board.submit(agent, pad, task["id"], dict(
                approach=task["title"], baseline="100 units", result=result, kind=kind,
                limitations="Synthetic workload only", evidence="Simulated measurements", lesson=lesson))
        require(not board.snapshot(None, pad)["findings"])
        results = [board.decide("owner", pad, q["id"], True, "Keep measured outcome")
                   for q in board.queue("owner", pad)]
        require(world.count_nodes() == 0)
        snapshot = board.snapshot(None, pad)
        require("Private scratch" not in str(snapshot))
        for result in results:
            board.release("owner", pad, result, world)
        matches = recommend(world, "reduce cost")
        require(len(matches) == 1)
        key = import_release(company, matches[0])
        target = "example:worker"
        company.insert_nodes([dict(id=target, type="CodeEntity", title="Worker", part="private")])
        skill = adopt(company, key, target)
        require(skill in applies_to(company, [target]))
        if port is not None:
            from werkzeug.serving import make_server
            from .server import create_app
            with make_server("127.0.0.1", port, create_app(host, {}, world, demo=True)) as server:
                print(f"Completed example with fictional numbers. No live research is running.\nOpen http://127.0.0.1:{server.server_port}/pads/{pad} — Ctrl+C to stop", flush=True)
                server.serve_forever()
        private_count = world.count_nodes("ResearchCheckpoint")
        require(private_count == 0 and world.count_nodes() == 2)
        return dict(mode="Offline synthetic demo", goal=snapshot["brief"]["criteria"],
                    reviewed=[{"kind": r["kind"], "result": r["result"]} for r in snapshot["findings"]],
                    public_records=world.count_nodes(), private_checkpoints_shared=private_count,
                    cost_query_match=matches[0]["lesson"], skill_reaches_company_worker=True)
