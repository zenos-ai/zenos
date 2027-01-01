"""Two sequential, deterministic workers in one isolated private Zenos graph."""
from pathlib import Path
import sqlite3
from time import perf_counter

from zenos.store.schema import Store
from .board import Board
from .graph import link, put, read, require

TASKS = ["Measure individual lookups", "Batch the same lookups and verify every answer"]
TITLE = "Reduce database queries"
GOAL = "Retrieve the same 1,000 records with fewer SQL queries."
CRITERIA = "At least 90% fewer SELECTs with identical ordered results."


def benchmark(size, batch):
    """Count statements executed by SQLite, including any accidental extra reads."""
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value INTEGER)")
        db.executemany("INSERT INTO sample VALUES (?,?)", ((i, i*i) for i in range(size)))
        queries = []
        db.set_trace_callback(lambda sql: queries.append(1) if sql.startswith("SELECT") else None)
        rows = []
        start = perf_counter()
        for i in range(0, size, batch):
            if batch == 1:
                rows.extend(db.execute("SELECT id,value FROM sample WHERE id=?", (i,)))
            else:
                rows.extend(db.execute("SELECT id,value FROM sample WHERE id>=? AND id<? ORDER BY id",
                                       (i, i + batch)))
        return dict(selects=len(queries), rows=rows, ms=round((perf_counter()-start)*1000, 3))
    finally:
        db.close()


def work(board, pad, step):
    agent = "Baseline worker" if step == "baseline" else "Batch worker"
    tasks = board.snapshot(agent, pad)["tasks"]
    task = next(t for t in tasks if t["title"] == TASKS[int(step == "batch")])
    store = board.store
    prior = read(store, "TrialBaseline", parent=pad)
    if step == "batch":
        require(len(prior) == 1, "Run the baseline worker first.")
    board.claim(agent, pad, task["id"])
    if step == "baseline":
        run = benchmark(1000, 1)
        require(run["rows"] == [(i, i*i) for i in range(1000)], "Baseline failed validation")
        output = dict(run, size=1000, agent=agent)
        kind = "TrialBaseline"
        reference = "One lookup per record"
        lesson = "Use this measured baseline for the second worker."
    else:
        base = prior[0]
        run = benchmark(base["size"], 50)
        same = [list(row) for row in run["rows"]] == base["rows"]
        saved = 100 * (base["selects"] - run["selects"]) / base["selects"]
        output = dict(selects=run["selects"], ms=run["ms"], agent=agent, same=same,
                      saved=saved, passed=same and saved >= 90)
        kind = "TrialComparison"
        reference = f"{base['selects']} SELECTs"
        lesson = f"Query count fell by {saved:.1f}%. Ordered results " + ("matched." if same else "differed.")
    proposal = board.submit(agent, pad, task["id"], dict(
        kind="Finding" if output.get("passed", True) else "Failure",
        approach=task["title"], baseline=reference, result=f"{run['selects']} SELECTs",
        evidence=f"SQLite trace over {len(run['rows'])} rows in {run['ms']} ms",
        limitations="Generated in-memory data. No energy measurement.", lesson=lesson))
    node = put(store, kind, output, pad)
    link(store, proposal, node, "evidence")
    if step == "batch":
        link(store, node, prior[0]["id"], "compares_against")


def trial(path, step):
    file = Path(path).expanduser()
    if step == "start":
        file.parent.mkdir(parents=True, exist_ok=True)
        require(not file.exists(), "Choose a new trial file or use status to resume.")
    else:
        require(file.is_file(), "Start a trial first.")
    with Store.open(file, "private") as store:
        board = Board(store)
        if step == "start":
            pad = board.create("owner", TITLE, GOAL, CRITERIA, TASKS,
                               members=["Baseline worker", "Batch worker"])
            put(store, "TrialMarker", {"pad": pad}, pad)
        else:
            markers = read(store, "TrialMarker")
            require(len(markers) == 1, "This is not a trial graph.")
            pad = markers[0]["pad"]
        if step in ("baseline", "batch"):
            require(not read(store, "TrialComparison", parent=pad), "Trial already complete.")
            work(board, pad, step)
        if step in ("accept", "reject"):
            require(read(store, "TrialComparison", parent=pad), "Run both workers before review.")
            for q in board.queue("owner", pad):
                if q["state"] == "pending":
                    board.decide("owner", pad, q["id"], step == "accept", "Local trial owner review")
        proposals = board.queue("owner", pad)
        return dict(title=TITLE, goal=GOAL, criteria=CRITERIA, proposals=proposals,
                    next_step=("baseline" if not proposals else "batch" if len(proposals) == 1
                               else "review" if proposals[-1]["state"] == "pending" else "finished"))


def render_report(result):
    from tempfile import NamedTemporaryFile
    from flask import Flask, render_template
    app = Flask(__name__)
    with app.app_context():
        html = render_template("research.html", trial=result, tasks=TASKS)
    with NamedTemporaryFile("w", encoding="utf8", prefix="zenos-trial-", suffix=".html",
                            delete=False) as file:
        file.write(html)
    return Path(file.name).as_uri()
