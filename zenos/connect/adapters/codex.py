"""zenos.connect.adapters.codex - wires a workspace for OpenAI's Codex CLI the same way
zenos.connect.init.init_workspace already wires one for Claude Code.

hooks.json's real top-level shape (Mo, 2026-12-13, confirmed against a real Codex 0.177.3 run,
toy-repo smoke test): {"hooks": {<event>: [{"hooks": [<handler>]}]}} - a bare {<event>: [...]}
at the top level (this file's own first version) parses with a warning and loads nothing
("unknown field `SessionStart`, expected `description` or `hooks`"). Fixed below.

Earlier local smoke tests (Codex CLI 0.177.3, 2026-12-15) found that no project hook fired,
including a trivial diagnostic hook, even after trust was granted. Current OpenAI documentation
describes project `.codex/hooks.json` support and requires explicit review/trust through `/hooks`.
Keep the local failure as an unresolved smoke-test result; MCP plus AGENTS.md is the fallback.

additionalContextLimit (Mo, 2026-12-10, correction checked against Codex's docs that day): Codex
caps SessionStart/UserPromptSubmit's own additionalContext at ~2,500 tokens by default,
replacing anything over that with a preview - our own scope text can run up to BUDGET_CHARS
(9000) characters, which needs a real token cap comfortably above that to arrive whole. Set
generously here (code-like text can run closer to 2 chars/token in the worst case, so 9000
chars could be ~4500 tokens) - moot for the same reason, kept for whenever hooks are revisited.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from zenos.connect.adapters._util import absolute_python, write_codex_skill, write_graph_lookup_instruction

CODEX_ADDITIONAL_CONTEXT_LIMIT_TOKENS = 8000

CODEX_SESSION_END_TIMEOUT = 3  # Codex's own hard max for SessionEnd (Mo, 2026-12-14, confirmed:
# a requested 60 was clamped to 3 with a warning) - matched here exactly so there's no warning,
# and zenos.connect.server's own /checkpoint/auto hands the slow part (a transcript read, a full
# .zns export) to a background thread so the hook's own request returns well inside it.

HOOK_EVENTS = {
    "SessionStart": 30, "SessionEnd": CODEX_SESSION_END_TIMEOUT, "UserPromptSubmit": 30,
    "PreToolUse": 30, "PostToolUse": 30, "Stop": 60,
}
_NAME_BY_EVENT = {
    "SessionStart": "session-start", "SessionEnd": "session-end", "UserPromptSubmit": "prompt-submit",
    "PreToolUse": "pre-tool-use", "PostToolUse": "post-tool-use", "Stop": "stop",
}
_INJECTS_CONTEXT = {"SessionStart", "UserPromptSubmit"}


def write_codex_config(workspace_path: Path, python: str, home: Optional[Path] = None) -> dict:
    """Writes <workspace>/.codex/hooks.json (project-level, needs a one-time trust via `/hooks`
    in Codex itself - zenos can't grant that from here), adds an AGENTS.md MCP fallback, and
    registers the zenos MCP server in <home or ~/.codex>/config.toml. Idempotent: re-running
    replaces only zenos's own entries, same convention as init_workspace's own hooks/MCP writers."""
    python = absolute_python(python)  # a relative venv path resolves against the HOOK's own
    # cwd (the workspace), not this repo - found testing (Mo, 2026-12-15); see _util's own doc
    hooks_path = workspace_path / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    doc = json.loads(hooks_path.read_text()) if hooks_path.exists() else {}
    # A real smoke test's own trust prompt showed this file as "unnamed" (Mo, 2026-12-15) - the
    # earlier parse-error message ("unknown field SessionStart, expected description or hooks")
    # already named "description" as a real top-level field; set it so a future trust prompt
    # names the file, even though hooks themselves were never observed to fire either way.
    doc.setdefault("description", "zenos - organisation graph integration")
    events = doc.setdefault("hooks", {})
    for event, timeout in HOOK_EVENTS.items():
        name = _NAME_BY_EVENT[event]
        command = f"env ZENOS_TOOL=codex {python} -I -m zenos.connect.hooks {name}"
        handler = {"type": "command", "command": command, "timeout": timeout}
        if event in _INJECTS_CONTEXT:
            handler["additionalContextLimit"] = CODEX_ADDITIONAL_CONTEXT_LIMIT_TOKENS
        group = {"hooks": [handler]}
        existing = [g for g in events.get(event, []) if "zenos.connect.hooks" not in json.dumps(g)]
        events[event] = existing + [group]
    hooks_path.write_text(json.dumps(doc, indent=2))

    config_toml = (home or Path.home() / ".codex") / "config.toml"
    config_toml.parent.mkdir(parents=True, exist_ok=True)
    _upsert_toml_mcp_server(config_toml, "zenos", python, ["-I", "-m", "zenos.connect.mcp_server"])

    agents_md = write_graph_lookup_instruction(workspace_path)
    skill = write_codex_skill(workspace_path)
    return {"workspace": str(workspace_path), "codex_hooks_json": str(hooks_path), "codex_skill": str(skill),
           "codex_config_toml": str(config_toml), "agents_md": str(agents_md)}


def _upsert_toml_mcp_server(config_toml: Path, name: str, command: str, args: list) -> None:
    """Appends (or replaces) [mcp_servers.<name>] in config_toml - hand-written, not parsed: this
    repo has no TOML dependency yet and the values here are fully controlled (a python path, a
    module arg list), so a minimal writer is safer than adding one just for this. TOML's basic
    string syntax is a compatible subset of JSON's own escaping, so json.dumps() is a valid way
    to quote a string value here."""
    text = config_toml.read_text() if config_toml.exists() else ""
    marker_start = f"[mcp_servers.{name}]"
    lines = text.splitlines()
    kept = []
    skipping = False
    for line in lines:
        if line.strip() == marker_start:
            skipping = True
            continue
        if skipping and line.strip().startswith("[") and line.strip() != marker_start:
            skipping = False
        if not skipping:
            kept.append(line)
    args_toml = "[" + ", ".join(json.dumps(a) for a in args) + "]"
    block = f"{marker_start}\ncommand = {json.dumps(command)}\nargs = {args_toml}\n"
    if name == "zenos":
        block += 'env_vars = ["ZENOS_SERVER_URL", "ZENOS_RD_TOKEN", "ZENOS_RD_PAD"]\n'
    new_text = "\n".join(kept).rstrip() + ("\n\n" if kept else "") + block
    config_toml.write_text(new_text)
