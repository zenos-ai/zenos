import json
import subprocess
import sys

from zenos.connect.adapters import SETUP_NOTES
from zenos.connect.adapters.antigravity import write_antigravity_config
from zenos.connect.adapters.codex import CODEX_ADDITIONAL_CONTEXT_LIMIT_TOKENS, write_codex_config
from zenos.connect.adapters.grok_build import AGENTS_MD_MARKER, write_grok_build_config
from zenos.connect.init import init_workspace


# --------------------------------------------------------------------------------------- Codex

def test_write_codex_config_resolves_a_relative_venv_python_to_absolute(tmp_path, monkeypatch):
    """Mo, 2026-12-15, found testing: a hook command's own cwd is the TOOL's workspace, not
    this repo - a relative venv path like ".venv313/bin/python" silently never starts there.
    Regression test for the real bug, not a hypothetical."""
    monkeypatch.chdir(tmp_path)
    write_codex_config(tmp_path, ".venv313/bin/python", home=tmp_path / "home")
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text())["hooks"]
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    import os
    expected_python = os.path.abspath(str(tmp_path / ".venv313" / "bin" / "python"))
    assert expected_python in command, f"expected the resolved absolute path in {command!r}"


def test_write_codex_config_leaves_a_bare_command_name_alone(tmp_path):
    """A bare name like "python3" is meant for a $PATH lookup, which already resolves correctly
    regardless of the hook's own cwd - os.path.abspath on a bare name would wrongly turn it into
    a path relative to THIS process's own cwd instead."""
    write_codex_config(tmp_path, "python3", home=tmp_path / "home")
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text())["hooks"]
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    assert "python3 -I -m zenos.connect.hooks" in command


def test_write_codex_config_writes_hooks_and_mcp(tmp_path):
    """hooks.json's real top-level shape (Mo, 2026-12-13, confirmed against a real Codex run):
    {"hooks": {<event>: [{"hooks": [<handler>]}]}} - a bare {<event>: [...]} at the top level
    (this adapter's first version) parses with a warning and loads nothing."""
    home = tmp_path / "home"
    result = write_codex_config(tmp_path, "python3", home=home)
    doc = json.loads((tmp_path / ".codex" / "hooks.json").read_text())
    hooks = doc["hooks"]
    assert "SessionStart" in hooks and "UserPromptSubmit" in hooks and "Stop" in hooks
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    assert "ZENOS_TOOL=codex" in command and "zenos.connect.hooks session-start" in command
    assert doc.get("description"), "Mo, 2026-12-15: a real trust prompt showed this file unnamed"
    assert result["codex_hooks_json"] == str(tmp_path / ".codex" / "hooks.json")


def test_write_codex_config_sets_additional_context_limit_on_injecting_events(tmp_path):
    write_codex_config(tmp_path, "python3", home=tmp_path / "home")
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text())["hooks"]
    assert hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"] == CODEX_ADDITIONAL_CONTEXT_LIMIT_TOKENS
    assert hooks["UserPromptSubmit"][0]["hooks"][0]["additionalContextLimit"] == CODEX_ADDITIONAL_CONTEXT_LIMIT_TOKENS
    assert "additionalContextLimit" not in hooks["PreToolUse"][0]["hooks"][0]


def test_write_codex_config_registers_the_mcp_server_in_config_toml(tmp_path):
    home = tmp_path / "home"
    write_codex_config(tmp_path, "python3", home=home)
    toml_text = (home / "config.toml").read_text()
    assert "[mcp_servers.zenos]" in toml_text
    assert "zenos.connect.mcp_server" in toml_text


def test_write_codex_config_is_idempotent_and_does_not_duplicate_the_mcp_entry(tmp_path):
    home = tmp_path / "home"
    write_codex_config(tmp_path, "python3", home=home)
    write_codex_config(tmp_path, "python3", home=home)
    toml_text = (home / "config.toml").read_text()
    assert toml_text.count("[mcp_servers.zenos]") == 1
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text())["hooks"]
    assert len(hooks["SessionStart"]) == 1


def test_write_codex_config_preserves_an_existing_unrelated_mcp_server(tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text('[mcp_servers.other]\ncommand = "node"\nargs = ["server.js"]\n')
    write_codex_config(tmp_path, "python3", home=home)
    toml_text = (home / "config.toml").read_text()
    assert "[mcp_servers.other]" in toml_text
    assert "[mcp_servers.zenos]" in toml_text


# ---------------------------------------------------------------------------------- Antigravity

def test_write_antigravity_config_resolves_a_relative_venv_python_to_absolute(tmp_path, monkeypatch):
    import os
    monkeypatch.chdir(tmp_path)
    write_antigravity_config(tmp_path, ".venv313/bin/python")
    hooks = json.loads((tmp_path / ".agents" / "hooks.json").read_text())
    expected_python = os.path.abspath(str(tmp_path / ".venv313" / "bin" / "python"))
    assert expected_python in hooks["zenos"]["SessionStart"][0]["command"]


def test_write_antigravity_config_maps_preinvocation_to_prompt_submit(tmp_path):
    """Each event's own value is a single hook object, not a list (Mo, 2026-12-13, confirmed
    against a real `agy` run: a list there fails to parse - "cannot unmarshal array into Go
    struct field .SessionStart" - and loads zero hooks)."""
    write_antigravity_config(tmp_path, "python3")
    hooks = json.loads((tmp_path / ".agents" / "hooks.json").read_text())
    command = hooks["zenos"]["PreInvocation"][0]["command"]
    assert "zenos.connect.hooks prompt-submit" in command
    assert "ZENOS_TOOL=antigravity" in command


def test_write_antigravity_config_writes_an_mcp_config_with_stdio_server(tmp_path):
    write_antigravity_config(tmp_path, "python3")
    mcp = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text())
    assert mcp["mcpServers"]["zenos"]["command"] == "python3"
    assert mcp["mcpServers"]["zenos"]["args"] == ["-I", "-m", "zenos.connect.mcp_server"]


def test_write_antigravity_config_is_idempotent(tmp_path):
    write_antigravity_config(tmp_path, "python3")
    write_antigravity_config(tmp_path, "python3")
    hooks = json.loads((tmp_path / ".agents" / "hooks.json").read_text())
    assert len(hooks["zenos"]["PreInvocation"]) == 1
    assert hooks["zenos"]["PreInvocation"][0]["type"] == "command"


# ----------------------------------------------------------------------------------- Grok Build

def test_write_grok_build_config_resolves_a_relative_venv_python_to_absolute(tmp_path, monkeypatch):
    import os
    monkeypatch.chdir(tmp_path)
    write_grok_build_config(tmp_path, ".venv313/bin/python")
    hooks = json.loads((tmp_path / ".grok" / "hooks" / "zenos.json").read_text())
    expected_python = os.path.abspath(str(tmp_path / ".venv313" / "bin" / "python"))
    assert expected_python in hooks["SessionStart"][0]["hooks"][0]["command"]


def test_write_grok_build_config_never_registers_user_prompt_submit(tmp_path):
    """Grok Build's own UserPromptSubmit can only block, never inject - registering it would
    waste a hook call for nothing."""
    write_grok_build_config(tmp_path, "python3")
    hooks = json.loads((tmp_path / ".grok" / "hooks" / "zenos.json").read_text())
    assert "UserPromptSubmit" not in hooks
    assert "SessionStart" in hooks and "Stop" in hooks


def test_write_grok_build_config_appends_a_graph_lookup_instruction_to_agents_md(tmp_path):
    write_grok_build_config(tmp_path, "python3")
    text = (tmp_path / "AGENTS.md").read_text()
    assert "graph_lookup" in text
    assert AGENTS_MD_MARKER in text


def test_write_grok_build_config_preserves_existing_agents_md_content(tmp_path):
    (tmp_path / "AGENTS.md").write_text("# Project rules\n\nAlways run the tests.\n")
    write_grok_build_config(tmp_path, "python3")
    text = (tmp_path / "AGENTS.md").read_text()
    assert "Always run the tests." in text
    assert "graph_lookup" in text


def test_write_grok_build_config_updates_in_place_on_a_second_call_not_duplicate(tmp_path):
    write_grok_build_config(tmp_path, "python3")
    write_grok_build_config(tmp_path, "python3")
    text = (tmp_path / "AGENTS.md").read_text()
    assert text.count(AGENTS_MD_MARKER) == 1


# ------------------------------------------------------------------------- init_workspace(agents=)

def test_init_workspace_wires_claude_code_always_and_agents_when_given(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    result = init_workspace(str(tmp_path), "acme", {}, agents=["codex", "grok_build"])
    assert (tmp_path / ".claude" / "settings.json").exists()  # Claude Code, always
    assert "codex" in result["agents"] and "grok_build" in result["agents"]
    assert (tmp_path / ".codex" / "hooks.json").exists()
    assert (tmp_path / ".grok" / "hooks" / "zenos.json").exists()


def test_init_workspace_agents_defaults_to_empty(tmp_path):
    result = init_workspace(str(tmp_path), "acme", {})
    assert result["agents"] == {}
    assert not (tmp_path / ".codex").exists()


def test_init_workspace_accepts_claude_code_by_name(tmp_path):
    """claude_code is one of the listed names; it is always wired, so naming it changes nothing."""
    result = init_workspace(str(tmp_path), "acme", {}, agents=["claude_code", "codex"])
    assert (tmp_path / ".claude" / "settings.json").exists() and list(result["agents"]) == ["codex"]


def test_init_workspace_rejects_an_unknown_agent_name(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="unknown agent"):
        init_workspace(str(tmp_path), "acme", {}, agents=["not_a_real_tool"])


# -------------------------------------------------------------------- SETUP_NOTES (roadmap item,
# smoke test, Mo, 2026-12-13): one manual step every real user hits, found by running the real
# smoke test, not guessed - printed by `zenos init` right after "Also wired for <name>: ...".

def test_setup_notes_cover_every_adapter_that_has_an_open_manual_step():
    assert "codex" in SETUP_NOTES and "does not execute project hooks" in SETUP_NOTES["codex"]
    assert "antigravity" in SETUP_NOTES and "sign-in" in SETUP_NOTES["antigravity"]
    assert "grok_build" not in SETUP_NOTES  # nothing open there as of this writing


def test_init_cli_prints_the_setup_note_for_each_wired_agent(tmp_path):
    import os
    result = subprocess.run(
        [sys.executable, "-m", "zenos.connect.init", "--workspace", str(tmp_path), "--org", "acme", "--repos", "{}",
         "--server-url", "http://x:1", "--agents", "codex,antigravity"],
        capture_output=True, text=True, check=True,
        env={**os.environ, "HOME": str(tmp_path / "home")},
    )
    assert "One more step for codex:" in result.stdout
    assert "One more step for antigravity:" in result.stdout
