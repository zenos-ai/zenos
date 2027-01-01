"""zenos status / zenos kpi, the user-only zenos command in the agents, and the guard that keeps
agents from setting goals (Mo, 2026-12-22)."""
import json

import pytest

from zenos.connect import hooks, init, mcp_server, status_cli
from zenos.connect.adapters import codex as codex_adapter
from zenos.connect.server import create_app
from zenos.store.schema import Store


@pytest.fixture
def served(tmp_path, monkeypatch):
    store = Store.open(tmp_path / "p.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {"app": str(tmp_path)}}, store)
    http = app.test_client()

    def get(url, path, config, params=None, timeout=10):
        return http.get(path, query_string=params or {}).get_json()

    def post(url, path, body, config, timeout=10, as_person=False):
        from zenos.connect import person
        return http.post(path, json=body, headers=person.headers() if as_person else {}).get_json()
    for module in (status_cli, mcp_server):
        monkeypatch.setattr(module.client, "get", get)
    monkeypatch.setattr(status_cli.client, "post", post)
    (tmp_path / ".zenos.json").write_text(json.dumps({"org": "acme", "repos": {"app": "."}, "dev": "mo"}))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZENOS_WORKSPACE", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    yield http
    store.close()


def run(capsys, main, *argv):
    main(list(argv))
    return capsys.readouterr().out


def test_objective_add_list_withdraw_and_status(served, capsys):
    served.post("/session/start", json={"session_id": "codex:1", "dev": "ann", "task": "t", "tool": "Codex"})
    assert "No objectives" in run(capsys, status_cli.objective_main)
    added = run(capsys, status_cli.objective_main, "add", "Peak memory under 40 MB.")
    first = added.split()[1].rstrip(".")
    run(capsys, status_cli.objective_main, "add", "Stream the history file.")
    listed = run(capsys, status_cli.objective_main, "list")
    assert "Peak memory under 40 MB." in listed and "Stream the history file." in listed and "KPI" not in listed
    assert "Codex" in listed and "waiting for its next step" in listed
    served.post("/posttool", json={"session_id": "codex:1", "tool_name": "Bash"})
    status = run(capsys, status_cli.status_main)
    assert "Objectives in force (2)" in status and "received by 1 of 1 open session(s)" in status
    assert "Open sessions (1)" in status and "Codex (ann)" in status and "KPI" not in status
    run(capsys, status_cli.objective_main, "withdraw", first)
    assert "Objectives in force (1)" in run(capsys, status_cli.status_main)


def test_objective_errors_are_plain(served, capsys):
    with pytest.raises(SystemExit, match="write the goal"):
        status_cli.objective_main(["add", " "])
    with pytest.raises(SystemExit, match="no such objective"):
        status_cli.objective_main(["withdraw", "objective:none"])
    with pytest.raises(SystemExit, match="KPIs are set by the managers"):
        status_cli.objective_main(["add", "x", "--kpi", "kpi:none"])


def test_mcp_status_tool_shows_the_same_text(served):
    served.post("/api/goals", json={"text": "Peak memory under 40 MB."})
    text = mcp_server.handle({"repos": {}, "dev": "mo"}, {"method": "tools/call", "params": {"name": "team_status"}})
    assert "Peak memory under 40 MB." in text["content"][0]["text"]


def test_no_workspace_is_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("ZENOS_WORKSPACE", "CLAUDE_PROJECT_DIR"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit, match="zenos init"):
        status_cli.status_main([])


@pytest.mark.parametrize("tool,tool_input,denied", [
    ("Bash", {"command": "zenos kpi add 'use less memory'"}, True),
    ("Bash", {"command": "zenos objective add 'use less memory'"}, True),
    ("Bash", {"command": "zenos objective withdraw objective:x"}, True),
    ("Bash", {"command": "zenos objective list"}, False),
    ("Bash", {"command": "~/.zenos/venv/bin/python -I -m zenos kpi withdraw kpi:x"}, True),
    ("Bash", {"command": "curl -X POST http://127.0.0.1:8792/api/goals -d '{}'"}, True),
    ("exec", {"input": "await tools.exec_command({cmd:'zenos kpi add x'})"}, True),
    ("Bash", {"command": "zenos kpi list && zenos status"}, False),
    ("Bash", {"command": "curl -s localhost:8792/api/goals | head\ndocker compose up -d --no-build"}, False),
    ("Bash", {"command": "curl -s localhost:8792/api/goals; docker compose up -d"}, False),
    ("Bash", {"command": "cd x && curl -s -d '{}' localhost:8792/api/goals/withdraw"}, True),
    ("Bash", {"command": "curl -s http://127.0.0.1:8792/api/goals"}, False),
    ("Edit", {"file_path": "README.md", "old_string": "a", "new_string": "run zenos kpi add \"x\""}, False),
    ("apply_patch", {"input": "+ requestJSON(\"/api/goals\", {...}) POST"}, False),
])
def test_agents_cannot_set_goals(tmp_path, monkeypatch, tool, tool_input, denied):
    printed = []
    monkeypatch.setattr(hooks, "_out", lambda event, text=None, extra=None, **k: printed.append(extra))
    monkeypatch.setattr(hooks.guard, "check", lambda *a, **k: None)
    hooks.pre_tool_use({"tool_name": tool, "tool_input": tool_input}, {"workspace": str(tmp_path)})
    assert bool(printed) is denied


def test_init_writes_the_user_only_zenos_command_for_both_agents(tmp_path):
    result = init.init_workspace(str(tmp_path), "acme", {"app": "."}, python="/opt/py/bin/python3",
                                 server_url="http://127.0.0.1:1")
    claude = (tmp_path / ".claude/skills/zenos/SKILL.md").read_text()
    assert result["claude_skill"].endswith("SKILL.md")
    assert "disable-model-invocation: true" in claude
    assert "!`/opt/py/bin/python3 -I -m zenos status`" in claude
    assert "allowed-tools: Bash(/opt/py/bin/python3 -I -m zenos status)" in claude
    codex_adapter.write_codex_config(tmp_path, "/opt/py/bin/python3", home=tmp_path / "home")
    assert "team_status" in (tmp_path / ".agents/skills/zenos/SKILL.md").read_text()
    assert "allow_implicit_invocation: false" in (tmp_path / ".agents/skills/zenos/agents/openai.yaml").read_text()
