"""Fair comparison runs: the same base in every arm, nothing carried outside zenos (Mo, 2026-12-28)."""
import json
import os
import subprocess

import pytest

from zenos.work import isolate, team_run


def make_folder(tmp_path):
    root = tmp_path / "work"
    (root / "repo" / ".git").mkdir(parents=True)
    (root / "repo" / ".git" / "CLAUDE.md").write_text("git internals are not instructions")
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text("{}")
    (root / ".mcp.json").write_text("{}")
    (root / "repo" / "AGENTS.md").write_text("how to work")
    (root / "repo" / "code.py").write_text("x = 1")
    return root


def test_the_snapshot_finds_instruction_files_of_every_agent_and_only_those(tmp_path):
    root = make_folder(tmp_path)
    snap = isolate.instruction_snapshot(root)
    assert set(snap) == {".claude/settings.json", ".mcp.json", "repo/AGENTS.md"}


def test_a_change_an_addition_and_a_removal_are_all_seen(tmp_path):
    root = make_folder(tmp_path)
    before = isolate.instruction_snapshot(root)
    (root / "repo" / "AGENTS.md").write_text("how to work, and what I learned")
    (root / "repo" / "CLAUDE.md").write_text("new notes")
    (root / ".mcp.json").unlink()
    (root / "repo" / "code.py").write_text("x = 2")  # code is the work, not an instruction
    assert isolate.compare(before, isolate.instruction_snapshot(root)) == {
        "added": ["repo/CLAUDE.md"], "removed": [".mcp.json"], "changed": ["repo/AGENTS.md"]}


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_locked_instruction_files_cannot_be_written_and_are_writable_again_after(tmp_path):
    root = make_folder(tmp_path)
    restore = isolate.lock(root)
    with pytest.raises(PermissionError):
        (root / "repo" / "AGENTS.md").write_text("changed")
    with pytest.raises(PermissionError):
        (root / ".claude" / "settings.local.json").write_text("{}")  # nothing new in the folder either
    (root / "repo" / "code.py").write_text("x = 2")  # the code stays writable
    isolate.unlock(restore)
    (root / "repo" / "AGENTS.md").write_text("changed")
    (root / ".claude" / "settings.local.json").write_text("{}")


def test_a_tool_call_naming_the_test_material_is_found_and_a_mention_in_text_is_not(tmp_path):
    secret = tmp_path / "hidden"
    agent = isolate.config_dir(tmp_path / "run", 0, "s1")
    assert agent.is_dir() and not any(agent.iterdir())  # new and empty
    rows = [{"type": "user", "message": {"content": f"do not look in {secret}"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": f"I will not read {secret}"}]}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": f"{secret}/N1/test.py"}}]}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "pytest tests"}}]}}]
    (agent / "projects" / "p").mkdir(parents=True)
    (agent / "projects" / "p" / "s1.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    found = isolate.forbidden_uses([agent], [str(secret)])
    assert found == [{"agent": "1-s1", "tool": "Read", "path": str(secret)}]
    assert isolate.forbidden_uses([agent], []) == []


def test_both_arms_get_the_same_base_and_only_the_zenos_arm_gets_zenos(tmp_path):
    bare, team = isolate.claude_args("bare", tmp_path), isolate.claude_args("team", tmp_path)
    assert bare == ["--setting-sources", "", "--strict-mcp-config"]
    assert team[:3] == bare and team[3:] == ["--settings", str(tmp_path / ".claude" / "settings.json"),
                                             "--mcp-config", str(tmp_path / ".mcp.json")]
    assert isolate.missing_setup("team", tmp_path) and not isolate.missing_setup("bare", tmp_path)


# ---- the launcher with --isolated ----

@pytest.fixture(autouse=True)
def runs_home(tmp_path, monkeypatch):
    monkeypatch.setattr(team_run, "RUNS_HOME", tmp_path / "runs")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(path), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "first"], check=True)
    return str(path)


def make_plan(repo, **kw):
    args = dict(goal="fix things", agents=1, agent="claude", arm="team", turns=1, repo_dir=repo, test=None,
                per_turn={"usd": 0.4, "source": "test"})
    args.update(kw)
    return team_run.plan(**args)


TASKS = [{"task_id": "N1", "text": "fix a", "files": [], "depends_on": []},
         {"task_id": "N2", "text": "fix b", "files": [], "depends_on": []}]


class IsolatedAgent:
    """Stands in for `claude -p`: looks at its configuration folder, tries to change the folder's
    instructions, leaves a memory and a transcript."""
    calls = []

    def __init__(self, argv, cwd=None, env=None, **kw):
        sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
        config = env.get("CLAUDE_CONFIG_DIR")
        seen = sorted(os.listdir(config)) if config and os.path.isdir(config) else None
        try:
            with open(os.path.join(cwd, ".claude", "settings.json"), "a") as f:
                f.write("learned")
            locked = False
        except (PermissionError, FileNotFoundError):
            locked = True
        if config:
            os.makedirs(os.path.join(config, "projects", "p", "memory"), exist_ok=True)
            open(os.path.join(config, "projects", "p", "memory", "MEMORY.md"), "w").write("what I learned")
            tool = {"type": "tool_use", "name": "Read", "input": {"file_path": env.get("PEEK", "src.py")}}
            open(os.path.join(config, "projects", "p", f"{sid}.jsonl"), "w").write(
                json.dumps({"type": "assistant", "message": {"content": [tool]}}))
        if env.get("WRITE_CLAUDE_MD"):
            open(os.path.join(cwd, "CLAUDE.md"), "w").write("notes for the next agent")
        IsolatedAgent.calls.append({"argv": argv, "config": config, "seen": seen, "locked": locked})
        self.pid, self.returncode = 0, 0
        self.out = json.dumps({"session_id": sid, "result": "done\nTEAM-DONE", "total_cost_usd": 0.3,
                               "usage": {"input_tokens": 100, "output_tokens": 10}})

    def communicate(self):
        return self.out, ""


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_an_isolated_relay_gives_every_agent_the_same_base_and_nothing_of_another(repo):
    """Mo, 2026-12-28: a fair test of what zenos adds; nothing learned travels outside zenos."""
    os.makedirs(os.path.join(repo, ".claude"))
    open(os.path.join(repo, ".claude", "settings.json"), "w").write("{}")
    open(os.path.join(repo, ".mcp.json"), "w").write("{}")
    IsolatedAgent.calls = []
    p = make_plan(repo, arm="team", relay=True, parts=TASKS, isolated=True, forbid=["/secret/tests"])
    assert "a new empty configuration folder for each agent" in team_run.describe(p)
    head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    result = team_run.execute(p, lambda on: False, runner=IsolatedAgent, echo=lambda *_: None, poll_seconds=0.01,
                              put_parts=lambda run, ps: ["finding:1", "finding:2"])
    first, second = IsolatedAgent.calls
    assert first["config"] != second["config"] and first["seen"] == [] and second["seen"] == []  # no memory carried
    assert all(c["locked"] for c in IsolatedAgent.calls)  # instruction files read-only during the run
    assert "--bare" not in first["argv"] and first["argv"][first["argv"].index("--setting-sources") + 1] == ""
    assert first["argv"][first["argv"].index("--settings") + 1] == os.path.join(repo, ".claude", "settings.json")
    assert result["start_commits"] == {repo: head} and result["void"] == []
    open(os.path.join(repo, ".claude", "settings.json"), "a").write("")  # writable again after the run
    assert len(os.listdir(os.path.join(team_run.run_dir(p["run"]), "agents"))) == 2  # kept with the run

    subprocess.run(["git", "-C", repo, "switch", "-q", "main"], check=True)
    IsolatedAgent.calls = []
    bare = make_plan(repo, arm="bare", relay=True, parts=TASKS, isolated=True, forbid=["/secret/tests"])
    result = team_run.execute(bare, lambda on: False, runner=IsolatedAgent, echo=lambda *_: None, poll_seconds=0.01,
                              extra_env={"WRITE_CLAUDE_MD": "1", "PEEK": "/secret/tests/N1/test_x.py"})
    argv = IsolatedAgent.calls[0]["argv"]
    assert "--bare" not in argv and "--settings" not in argv and "--mcp-config" not in argv
    i = argv.index("--setting-sources")
    assert argv[i:i + 3] == ["--setting-sources", "", "--strict-mcp-config"]
    assert result["instructions"]["added"] == ["CLAUDE.md"]
    assert len(result["forbidden_uses"]) == 2 and len(result["void"]) == 2  # both reasons void the run


def test_isolated_runs_need_claude_code_and_the_zenos_arm_needs_its_hooks(repo):
    with pytest.raises(ValueError):
        make_plan(repo, agent="codex", isolated=True)
    p = make_plan(repo, arm="team", relay=True, isolated=True, parts=TASKS[:1])
    with pytest.raises(RuntimeError, match="zenos init"):
        team_run.execute(p, lambda on: False, runner=IsolatedAgent, echo=lambda *_: None, poll_seconds=0.01)
