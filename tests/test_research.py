import json
import threading

import pytest
from werkzeug.serving import make_server

from zenos.research import cli
from zenos.research.board import Board
from zenos.research.graph import FIELDS, get, read, report
from zenos.research.server import create_app
from zenos.store.schema import Store


DATA = dict(kind="CandidateSkill", approach="Batch", baseline="100", result="72",
            evidence="Three measured runs", limitations="Uniform workloads", lesson="Share setup")


@pytest.fixture
def hub(tmp_path):
    with Store.open(tmp_path / "owner", "private") as store:
        yield Board(store)


def test_private_and_expiry(hub):
    hub.clock = lambda: 1
    key = hub.create("owner", "Title", "Goal", "Threshold", ["Task"], members=["a", "b"])
    assert hub.explore(None) == hub.explore("outsider") == []
    with pytest.raises(ValueError):
        hub.snapshot("outsider", key)
    task = hub.snapshot("a", key)["tasks"][0]["id"]
    hub.claim("a", key, task)
    with pytest.raises(ValueError):
        hub.claim("b", key, task)
    hub.clock = lambda: 4000
    hub.claim("b", key, task)
    with pytest.raises(ValueError):
        hub.submit("a", key, task, DATA)
    q = hub.submit("b", key, task, DATA)
    assert hub.submit("b", key, task, DATA) == q
    assert not hub.snapshot("a", key)["findings"]
    with pytest.raises(ValueError):
        hub.decide("b", key, q, True, "Self")
    hub.decide("owner", key, q, False, "Needs evidence")
    assert hub.snapshot("a", key)["tasks"][0]["state"] == "open"
    assert not hub.snapshot("a", key)["findings"]


@pytest.mark.parametrize("bad", [dict(email="extra"), dict(lesson="SecretCo"),
                                 dict(evidence="a@b.org"), dict(result="src/secret.py")])
def test_projection(bad):
    with pytest.raises(ValueError):
        report({**DATA, **bad}, ["SecretCo"])


def test_loopback(hub, tmp_path, monkeypatch):
    with Store.open(tmp_path / "world", "public") as public:
        app = create_app(hub.store, {"one": "owner", "two": "agent"}, public)
        with make_server("127.0.0.1", 0, app) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()

            def run(person, *args):
                monkeypatch.setenv("ZENOS_RD_TOKEN", person)
                argv = ["--port", str(server.server_port), "--graph", str(tmp_path / (person or "anonymous")), *args]
                return cli.run(cli.parser().parse_args(argv))

            try:
                pad = run("one", "create", "Energy", "Reduce overhead", "20 percent", "--public",
                          "--task", "Batch requests")
                assert run("", "explore")[0]["id"] == pad
                run("two", "clone", pad)
                task = hub.snapshot(None, pad)["tasks"][0]["id"]
                run("two", "claim", pad, task)
                run("two", "record", pad, "Checkpoint", "Local marker")
                args = ["submit", pad, task, DATA["kind"]]
                for field in FIELDS:
                    args += ["--" + field, DATA[field]]
                assert run("two", *args) == {"preview_only": DATA}
                assert not run("one", "queue", pad)
                q = run("two", *args, "--confirm")
                with pytest.raises(ValueError):
                    run("two", "accept", pad, q, "Bad", "--confirm")
                result = run("one", "accept", pad, q, "Measured", "--confirm")
                assert public.count_nodes() == 0
                for _ in range(2):
                    run("two", "pull", pad)
                state = run("two", "status", pad)
                assert len(state["Result"]) == len(state["Checkpoint"]) == 1
                assert "Local marker" not in str(hub.store.con.execute("select body from nodes").fetchall())
                skill = run("two", "adopt", pad, result, "--confirm")
                assert skill == run("two", "adopt", pad, result, "--confirm")
                with Store.open(tmp_path / "two", "private") as store:
                    assert json.loads(store.get_node(skill)["body"])["origin"] == "public_graph"
                released = run("one", "release", pad, result, "--confirm")
                assert released == run("one", "release", pad, result, "--confirm")
                assert public.count_nodes() == 1
                exported = get(public, "ResearchKnowledge", released)
                assert set(exported) == set(DATA) | {"id"}
                assert pad not in json.dumps(exported)
                assert run("", "recommend", "Batch") == [exported]
                assert run("", "import", released) == exported
                for _ in range(2):
                    assert run("", "import", released, "--confirm") == "imported:" + released
                assert run("", "adopt-import", released, "--confirm").startswith("skill:")
            finally:
                server.shutdown()
                worker.join()


def test_rollback_and_cross_pad(hub):
    with pytest.raises(ValueError):
        hub.create("o", "Test", "Goal", "Threshold", ["ok", ""])
    assert hub.store.count_nodes() == 0
    pad, other = [hub.create("o", "Test", "Goal", "Target", ["test"], True) for _ in range(2)]
    task = hub.snapshot(None, pad)["tasks"][0]["id"]
    with pytest.raises(ValueError):
        hub.claim("a", other, task)


def test_demo():
    result = cli.run(cli.parser().parse_args(["demo"]))
    assert result["skill_reaches_company_worker"]
    assert result["public_records"] == 2


def test_plan_stays_local_and_cannot_ignore_constraints(hub, tmp_path):
    from zenos.research.graph import measure, plan, pull
    pad = hub.create("o", "Cost", "Lower cost", "Save 20%", ["Run"], True)
    snapshot = hub.snapshot(None, pad)
    with Store.open(tmp_path / "participant", "private") as store:
        local = pull(store, snapshot)
        task = snapshot["tasks"][0]["id"]
        exp = plan(store, pad, task, "Share setup", "units", 100, 80, "Latency under 5%")
        measure(store, pad, exp, 70, "Latency rose 12%", False)
        measure(store, pad, exp, 79, "Latency rose 3%", True)
        assert [r["passed"] for r in read(store, "ResearchRun", parent=local)] == [False, True]
        assert hub.snapshot(None, pad) == snapshot
        with pytest.raises(ValueError):
            measure(store, pad, exp, float("nan"), "invalid", True)


def test_dashboard_shows_public_only_and_escapes_text(hub):
    hidden = hub.create("owner", "Secret title", "Goal", "Target", ["Task"])
    visible = hub.create("owner", "<script>example</script>", "Goal", "Target", ["Task"], True)
    client = create_app(hub.store, {}).test_client()
    assert "Secret title" not in client.get("/").text
    assert client.get("/pads/" + hidden).status_code == 404
    page = client.get("/pads/" + visible)
    assert page.status_code == 200 and "&lt;script&gt;" in page.text
    assert client.post("/research/claim", json={}).status_code == 403


def test_independent_check_and_archive(hub):
    key = hub.create("owner", "Title", "Goal", "Target", ["Task"], True)
    task = hub.snapshot(None, key)["tasks"][0]["id"]
    hub.claim("a", key, task)
    first = hub.submit("a", key, task, DATA)
    original = hub.decide("owner", key, first, True, "Reviewed")
    task = hub.replicate("owner", key, original)
    with pytest.raises(ValueError):
        hub.claim("a", key, task)
    with pytest.raises(ValueError):
        hub.archive("owner", key)
    hub.claim("b", key, task)
    repeat = hub.submit("b", key, task, dict(DATA, kind="Failure", result="No improvement"))
    check = hub.decide("owner", key, repeat, True, "Record disagreement")
    assert hub.store.con.execute("SELECT dst FROM edges WHERE src=? AND type='independent_check_of'",
                                 [check]).fetchone() == (original,)
    hub.archive("owner", key)
    assert hub.snapshot(None, key)["brief"]["status"] == "archived"
    assert len(hub.snapshot(None, key)["findings"]) == 2


def test_sequential_workers_and_review(tmp_path, capsys):
    from pathlib import Path
    from urllib.parse import urlparse, unquote
    from zenos.research.trial import trial, render_report
    path = tmp_path / "private.duckdb"
    cli.main(["trial", "start", "--file", str(path)])
    output = capsys.readouterr().out
    assert "Sketchpad created" in output and "trial baseline" in output
    with pytest.raises(ValueError):
        trial(path, "batch")
    first = trial(path, "baseline")
    assert first["next_step"] == "batch"
    assert first["proposals"][0]["report"]["result"] == "1000 SELECTs"
    second = trial(path, "batch")
    assert [q["state"] for q in second["proposals"]] == ["pending", "pending"]
    assert second["proposals"][1]["report"]["result"] == "20 SELECTs"
    assert "matched" in second["proposals"][1]["report"]["lesson"]
    assert trial(path, "status") == second
    with pytest.raises(ValueError):
        trial(path, "batch")
    report_file = Path(unquote(urlparse(render_report(second)).path))
    assert "Awaiting owner review" in report_file.read_text()
    report_file.unlink()
    assert trial(path, "accept")["next_step"] == "finished"
    with Store.open(path, "private") as store:
        assert store.count_nodes("ResearchResult") == 2
        assert store.count_nodes("ResearchKnowledge") == 0


def test_friendly_creation_and_json(monkeypatch, capsys):
    monkeypatch.setattr(cli, "remote", lambda *args, **kwargs: "rd:example")
    args = ["--port", "8897", "create", "Title", "Goal", "Target", "--task", "Measure"]
    cli.main(args)
    output = capsys.readouterr().out
    assert "Sketchpad created" in output and "clone rd:example" in output
    cli.main(["--json", *args])
    assert json.loads(capsys.readouterr().out) == "rd:example"
