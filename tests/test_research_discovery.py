import json
import secrets
import threading

from werkzeug.serving import make_server

from zenos.connect.mcp_server import handle
from zenos.connect.server import create_app
from zenos.research import cli
from zenos.store.schema import Store


def test_two_unassigned_clients(tmp_path, monkeypatch):
    keys = {actor: secrets.token_urlsafe() for actor in ("owner", "a", "b", "guest")}
    monkeypatch.setenv("ZENOS_RD_SESSIONS", json.dumps({k: v for v, k in keys.items()}))
    monkeypatch.delenv("ZENOS_RD_PAD", raising=False)
    monkeypatch.chdir(tmp_path)
    with Store.open(tmp_path / "host.duckdb", "private") as store:
        app = create_app(dict(org="test", repos={}, zenos_home=str(tmp_path)), store)
        with make_server("127.0.0.1", 0, app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            monkeypatch.setenv("ZENOS_SERVER_URL", f"http://127.0.0.1:{server.server_port}")

            def owner(*args):
                monkeypatch.setenv("ZENOS_RD_TOKEN", keys["owner"])
                return cli.run(cli.parser().parse_args(args))

            def call(who, method, fail=False, **args):
                monkeypatch.setenv("ZENOS_RD_TOKEN", keys[who])
                reply = handle({}, dict(method="tools/call", params=dict(
                    name="research_" + method, arguments=args)))
                assert bool(reply.get("isError")) == fail, reply
                if not fail:
                    return json.loads(reply["content"][0]["text"])

            try:
                owner("create", "Internal", "Goal", "Target", "--task", "First", "--task", "Verify",
                      "--member", "a", "--member", "b")
                shared = owner("create", "Open", "Public goal", "Target", "--task", "Compare", "--public")
                assert [p["title"] for p in call("guest", "discover")] == ["Open"]
                pad = next(p["id"] for p in call("a", "discover") if p["title"] == "Internal")
                call("guest", "join", fail=True, sketchpad_id=pad)
                a, b = call("a", "join", sketchpad_id=pad)["tasks"]
                args = dict(sketchpad_id=pad, task=a["id"])
                chosen = call("a", "next", sketchpad_id=pad)
                assert chosen["task"] == a["id"] and chosen["status"] == "claimed"
                plan = call("a", "plan", **args, hypothesis="Batch", constraint="Same rows",
                            metric="queries", baseline="100", target="20")["plan"]
                result = call("a", "measure", **args, plan=plan, value="12", evidence="Trace",
                              constraint_met="no")
                assert result["met_target"] and not result["passed"]
                resumed = call("a", "next", sketchpad_id=pad)
                assert resumed["status"] == "resumed" and resumed["plans"][0]["runs"][0]["value"] == 12
                call("a", "handoff", **args, text="Row order differed")
                report = dict(kind="Failure", approach="Batch", baseline="100", result="12",
                              evidence="Trace", limitations="Order", lesson="Sort first")
                proposal = call("a", "submit", **args, **report)
                assert next(p for p in call("b", "discover") if p["id"] == pad)["open_tasks"] == 1
                state = call("b", "join", sketchpad_id=pad)
                assert state["handoffs"][0]["text"] == "Row order differed"
                assert not state["findings"] and not state["my_proposals"]
                from zenos.manage.kpi import add_skill
                skill = add_skill(store, "verify", "Verify row order")
                claim = call("b", "next", sketchpad_id=pad)
                assert claim["task"] == b["id"] and claim["handoffs"] == state["handoffs"]
                assert claim["recommendations"][0]["id"] == skill
                assert call("b", "feedback", sketchpad_id=pad, task=b["id"], recommendation=skill,
                            outcome="helpful")["outcome"] == "helpful"
                call("b", "measure", fail=True, sketchpad_id=pad, task=b["id"], plan=plan,
                     value="2", evidence="fake", constraint_met="yes")
                monkeypatch.setenv("ZENOS_RD_TOKEN", keys["b"])
                design = cli.run(cli.parser().parse_args(["plan", pad, b["id"], "Sort", "queries",
                                                         "Same rows", "--baseline", "100", "--target", "20"]))
                assert cli.run(cli.parser().parse_args(["measure", pad, design["plan"], "19", "Trace",
                                                       "--task", b["id"], "--constraint", "met"]))["passed"]
                call("b", "submit", sketchpad_id=pad, task=b["id"], **report)
                assert len(owner("queue", pad)) == 2
                assert owner("accept", pad, proposal, "Checked", "--confirm")["result"]
                reviewed = call("b", "join", sketchpad_id=pad)
                assert reviewed["findings"][0]["kind"] == "Failure"
                assert any(h["label"] == "Prior failure" for h in reviewed["recommendations"])
                task = call("guest", "join", sketchpad_id=shared)["tasks"][0]["id"]
                call("guest", "claim", sketchpad_id=shared, task=task)
                call("guest", "handoff", fail=True, sketchpad_id=shared, task=task, text="Private")
                call("guest", "submit", sketchpad_id=shared, task=task, **report)
                public = call("a", "join", sketchpad_id=shared)
                assert not public["handoffs"] and not public["findings"] and not public["my_proposals"]
                assert len(list(tmp_path.glob("*.duckdb"))) == 1
            finally:
                server.shutdown()
                thread.join()


def test_registered_person_launches_contributors(tmp_path, monkeypatch):
    import subprocess
    import pytest
    from zenos.connect import person
    from zenos.research import agent

    monkeypatch.chdir(tmp_path)
    for name in ("ZENOS_RD_SESSIONS", "ZENOS_RD_TOKEN", "ZENOS_RD_PAD"):
        monkeypatch.delenv(name, raising=False)
    secret = secrets.token_urlsafe()
    monkeypatch.setattr(person, "headers", lambda: {person.HEADER: secret})
    with Store.open(tmp_path / "private.duckdb", "private") as store:
        app = create_app(dict(org="test", repos={}, zenos_home=str(tmp_path)), store)
        client = app.test_client()
        payload = dict(client="codex")
        assert client.post("/api/research/delegate", json=payload, headers=person.headers()).status_code == 403
        assert client.post("/api/person/register", json=dict(sha256=person.digest(secret))).status_code == 200
        assert client.post("/api/research/delegate", json=payload, headers={person.HEADER: "wrong"}).status_code == 403
        with make_server("127.0.0.1", 0, app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            monkeypatch.setenv("ZENOS_SERVER_URL", f"http://127.0.0.1:{server.server_port}")
            tokens = []

            def launch(cmd, env):
                assert secret not in env.values()
                assert "ZENOS_RD_SESSIONS" not in env and "ZENOS_PUBLIC_ADMIN_TOKEN" not in env
                tokens.append(env["ZENOS_RD_TOKEN"])
                with monkeypatch.context() as child:
                    child.setenv("ZENOS_RD_TOKEN", tokens[-1])
                    child.setenv("ZENOS_DEV", "owner")
                    assert [p["id"] for p in agent.call({}, "research_discover", {})] == [pad]
                    state = agent.call({}, "research_join", dict(sketchpad_id=pad))
                    task = next(t for t in state["tasks"] if t["state"] == "open")
                    agent.call({}, "research_claim", dict(sketchpad_id=pad, task=task["id"]))
                    for forbidden in ("delegate", "create", "review", "queue"):
                        with pytest.raises(ValueError, match="403"):
                            agent.send({}, forbidden, payload)
                return 0

            monkeypatch.setenv("ZENOS_RD_SESSIONS", "server-only")
            monkeypatch.setenv("ZENOS_PUBLIC_ADMIN_TOKEN", "server-only")
            monkeypatch.setattr(subprocess, "call", launch)
            try:
                pad = cli.run(cli.parser().parse_args(["create", "Shared", "Goal", "Target", "--task", "Try",
                              "--task", "Verify", "--member", "agent:codex", "--member", "agent:claude"]))
                cli.run(cli.parser().parse_args(["create", "Hidden", "Goal", "Target", "--task", "Try"]))
                for name in ("codex", "claude"):
                    with pytest.raises(SystemExit) as result:
                        cli.main(["connect", name])
                    assert result.value.code == 0
                    with pytest.raises(ValueError, match="403"):
                        agent.send({}, "discover", {}, credential=tokens[-1])
                assert len(set(tokens)) == 2
            finally:
                server.shutdown()
                thread.join()


def test_pair_transport_without_provider(tmp_path, monkeypatch):
    import sys
    from scripts import research_pair as pair

    prompts = []

    def fake_response(client, model, prompt, folder):
        prompts.append(prompt)
        designs = [["team"], ["active"]] if client == "Codex" else [["team", "active"], ["score"]]
        return dict(designs=designs, hypothesis="Filter earlier", limitation="Generated rows"), {}

    monkeypatch.delenv("ZENOS_RD_SESSIONS", raising=False)
    monkeypatch.setattr(pair, "ask", fake_response)
    monkeypatch.setattr(sys, "argv", ["pair", "--run-paid", "--output", str(tmp_path / "test.duckdb")])
    pair.main()
    assert len(prompts) == 2 and "team took" in prompts[1]


def test_delegation_expires_and_follows_person_key_rotation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from zenos.connect import person
    from zenos.research import connect

    monkeypatch.delenv("ZENOS_RD_SESSIONS", raising=False)
    clock = [0]
    monkeypatch.setattr(connect, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    with Store.open(tmp_path / "host.duckdb", "private") as store:
        client = create_app(dict(org="test", repos={}, zenos_home=str(tmp_path)), store).test_client()
        secret = secrets.token_urlsafe()
        headers = {person.HEADER: secret}
        assert client.post("/api/person/register", json=dict(sha256=person.digest(secret))).status_code == 200

        def issue():
            reply = client.post("/api/research/delegate", headers=headers, json=dict(client="claude"))
            return {"Authorization": "Bearer " + reply.get_json()["token"]}

        access = issue()
        clock[0] = 3599
        assert client.post("/api/research/discover", headers=access, json={}).status_code == 200
        clock[0] += 1
        assert client.post("/api/research/discover", headers=access, json={}).status_code == 403
        access = issue()
        assert client.post("/api/person/register", headers=headers,
                           json=dict(sha256=person.digest(secrets.token_urlsafe()))).status_code == 200
        assert client.post("/api/research/discover", headers=access, json={}).status_code == 403
