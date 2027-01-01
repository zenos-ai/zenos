import pytest
import json
import subprocess
import sys

from zenos.connect import init as init_module
from zenos.connect.init import DEFAULT_TIER_GUARD_TOKENS, HOOK_EVENTS, init_workspace


pytestmark = pytest.mark.timeout(300)  # starts real servers: they wait up to 300 s to be ready


def test_init_workspace_writes_zenos_json(tmp_path):
    result = init_workspace(str(tmp_path), "acme", {"acme": "repo"}, server_url="http://x:1")
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["org"] == "acme"
    assert config["server_url"] == "http://x:1"
    assert config["repos"] == {"acme": "repo"}
    assert result["missing_repos"] == ["acme"]  # repo folder doesn't actually exist in tmp_path


def test_init_workspace_writes_tier_guard_tokens_when_given(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, tier_guard_tokens=90000)
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["tier_guard_tokens"] == 90000


def test_init_workspace_defaults_tier_guard_tokens_on(tmp_path):
    """On by default as of Mo, 2026-12-06 (threshold 88,000): a real guard-on vs. guard-off full
    sprint on today's code found 12/12 tasks finished vs. 10/12, $0.6783 vs. $1.4041, and 0% of
    cost from over-tier requests vs. 51.8%, with no regression in turns."""
    init_workspace(str(tmp_path), "acme", {})
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["tier_guard_tokens"] == DEFAULT_TIER_GUARD_TOKENS == 88_000


def test_init_workspace_omits_tier_guard_tokens_when_explicitly_turned_off(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, tier_guard_tokens=None)
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert "tier_guard_tokens" not in config

    (tmp_path / "b").mkdir()
    init_workspace(str(tmp_path / "b"), "acme", {}, tier_guard_tokens=0)
    config_b = json.loads((tmp_path / "b" / ".zenos.json").read_text())
    assert "tier_guard_tokens" not in config_b


def test_init_cli_defaults_tier_guard_tokens_on(tmp_path):
    # --server-url given (an existing server, not this machine's own) so the CLI never tries to
    # bootstrap a real local server - that path has its own tests in test_connect_bootstrap.py.
    result = subprocess.run(
        [sys.executable, "-m", "zenos.connect.init", "--workspace", str(tmp_path), "--org", "acme", "--repos", "{}",
         "--server-url", "http://x:1"],
        capture_output=True, text=True, check=True,
    )
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["tier_guard_tokens"] == DEFAULT_TIER_GUARD_TOKENS
    assert result.returncode == 0


def test_init_cli_tier_guard_tokens_zero_turns_it_off(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "zenos.connect.init", "--workspace", str(tmp_path), "--org", "acme", "--repos", "{}",
         "--server-url", "http://x:1", "--tier-guard-tokens", "0"],
        capture_output=True, text=True, check=True,
    )
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert "tier_guard_tokens" not in config


def test_init_cli_without_repos_registers_the_workspace_folder_itself(tmp_path):
    workspace = tmp_path / "my-repo"
    workspace.mkdir()
    subprocess.run(
        [sys.executable, "-m", "zenos.connect.init", "--workspace", str(workspace), "--org", "acme",
         "--server-url", "http://x:1"],
        capture_output=True, text=True, check=True,
    )
    config = json.loads((workspace / ".zenos.json").read_text())
    assert config["repos"] == {"my-repo": "."}


def test_init_cli_without_org_defaults_to_something_nonempty(tmp_path):
    # --org is a real subprocess arg here, so getpass can't be monkeypatched from this process -
    # this only checks that omitting it doesn't error and still writes a usable value.
    import getpass

    result = subprocess.run(
        [sys.executable, "-m", "zenos.connect.init", "--workspace", str(tmp_path), "--repos", "{}",
         "--server-url", "http://x:1"],
        capture_output=True, text=True, check=True,
    )
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["org"] == getpass.getuser()
    assert result.returncode == 0


def test_init_workspace_warns_about_missing_repo_folders_but_still_writes(tmp_path):
    (tmp_path / "exists").mkdir()
    result = init_workspace(str(tmp_path), "acme", {"a": "exists", "b": "missing"})
    assert result["missing_repos"] == ["b"]
    assert (tmp_path / ".zenos.json").exists()


def test_init_workspace_writes_all_hook_events_to_settings_json(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, python="/usr/bin/python3")
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert set(settings["hooks"]) == set(HOOK_EVENTS)
    for event in HOOK_EVENTS:
        command = settings["hooks"][event][0]["hooks"][0]["command"]
        assert "/usr/bin/python3 -I -m zenos.connect.hooks" in command
    assert settings["enableAllProjectMcpServers"] is True


def test_init_workspace_sets_pre_tool_use_matcher(tmp_path):
    init_workspace(str(tmp_path), "acme", {})
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "Read|Write|Edit|MultiEdit|NotebookEdit|Bash|Grep|Glob"


def test_init_workspace_sets_post_tool_use_matcher(tmp_path):
    init_workspace(str(tmp_path), "acme", {})
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert settings["hooks"]["PostToolUse"][0]["matcher"] == "Read|Write|Edit|MultiEdit|Bash"


def test_init_workspace_writes_mcp_json(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, python="/usr/bin/python3")
    mcp = json.loads((tmp_path / ".mcp.json").read_text())
    assert mcp["mcpServers"]["zenos"]["command"] == "/usr/bin/python3"
    assert mcp["mcpServers"]["zenos"]["args"] == ["-I", "-m", "zenos.connect.mcp_server"]


def test_init_workspace_preserves_existing_unrelated_hooks(tmp_path):
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command",
                                                                                "command": "echo other"}]}]}}))
    init_workspace(str(tmp_path), "acme", {})
    settings = json.loads(settings_path.read_text())
    commands = [h["hooks"][0]["command"] for h in settings["hooks"]["SessionStart"]]
    assert "echo other" in commands
    assert any("zenos.connect.hooks" in c for c in commands)


def test_init_workspace_rerun_replaces_its_own_hook_without_duplicating(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, python="/usr/bin/python3")
    init_workspace(str(tmp_path), "acme", {}, python="/usr/bin/python3")
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert len(settings["hooks"]["SessionStart"]) == 1


def test_init_workspace_dev_override_written_when_given(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, dev="alice")
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["dev"] == "alice"


def test_init_workspace_task_written_when_given(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, task="t1")
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["task"] == "t1"


def test_init_workspace_task_omitted_when_not_given(tmp_path):
    init_workspace(str(tmp_path), "acme", {})
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert "task" not in config


def test_init_workspace_rerun_updates_task(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, task="t1")
    init_workspace(str(tmp_path), "acme", {}, task="t2")
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["task"] == "t2"


def test_init_workspace_writes_selected_context_profile(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, context_profile="selective-v1")
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["context_profile"] == "selective-v1"


def test_init_workspace_rejects_unknown_context_profile(tmp_path):
    with pytest.raises(ValueError, match="unknown context profile"):
        init_workspace(str(tmp_path), "acme", {}, context_profile="not-a-profile")


def test_init_workspace_writes_zenos_home_when_given(tmp_path):
    init_workspace(str(tmp_path), "acme", {}, zenos_home="/home/x/.zenos")
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert config["zenos_home"] == "/home/x/.zenos"


def test_init_workspace_omits_zenos_home_when_not_given(tmp_path):
    init_workspace(str(tmp_path), "acme", {})
    config = json.loads((tmp_path / ".zenos.json").read_text())
    assert "zenos_home" not in config


# --------------------------------------------------------- fix 3 (2026-12-06): report + gate cards

def test_report_build_mentions_the_free_code_structure(capsys):
    init_module._report_build({"name": "widgets",
                               "code": {"module": 2, "class": 1, "function": 5, "method": 0, "edges": 7},
                               "docs": {"Document": 3}})
    out = capsys.readouterr().out
    assert "widgets" in out
    assert "free" in out
    assert "2 module" in out and "5 function" in out
    assert "3 doc sections" in out


def test_offer_cards_shows_the_estimate_and_skips_without_the_cards_flag(tmp_path, capsys):
    (tmp_path / "x.py").write_text("def f():\n    pass\n")
    init_module._offer_cards("http://x:1", "widgets", str(tmp_path), run=False, skip_confirm=False, api_key=None)
    out = capsys.readouterr().out
    assert "estimated $" in out
    assert "Skipped (pass --cards" in out


def test_offer_cards_skips_without_an_api_key_even_with_the_flag(tmp_path, capsys):
    init_module._offer_cards("http://x:1", "widgets", str(tmp_path), run=True, skip_confirm=False, api_key=None)
    out = capsys.readouterr().out
    assert "needs ANTHROPIC_API_KEY" in out
    assert "zenos never uses its own" in out


def test_offer_cards_skips_when_the_user_declines(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "n")
    init_module._offer_cards("http://x:1", "widgets", str(tmp_path), run=True, skip_confirm=False, api_key="sk-mine")
    out = capsys.readouterr().out
    assert "Skipped." in out.splitlines()[-1]


def test_offer_cards_runs_on_confirm_using_the_users_own_key_never_a_server_side_one(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    seen = {}

    def fake_post(url, body, timeout=10):
        seen["url"], seen["body"] = url, body
        return {"real_cost": 0.01, "code": {"items": 1}, "docs": {"items": 0}}

    monkeypatch.setattr("zenos.connect.http_client.post", fake_post)
    init_module._offer_cards("http://x:1", "widgets", str(tmp_path), run=True, skip_confirm=False, api_key="sk-mine")
    out = capsys.readouterr().out
    assert seen["url"] == "http://x:1/repos/widgets/cards"
    assert seen["body"]["api_key"] == "sk-mine"
    assert "real cost $0.0100" in out


def test_offer_cards_with_yes_skips_the_confirmation_prompt(tmp_path, capsys, monkeypatch):
    def fail_if_called(*a, **k):
        raise AssertionError("input() must not be called with --yes")

    monkeypatch.setattr("builtins.input", fail_if_called)
    monkeypatch.setattr("zenos.connect.http_client.post", lambda *a, **k: {"real_cost": 0.0,
                                                                            "code": {"items": 0}, "docs": {"items": 0}})
    init_module._offer_cards("http://x:1", "widgets", str(tmp_path), run=True, skip_confirm=True, api_key="sk-mine")
