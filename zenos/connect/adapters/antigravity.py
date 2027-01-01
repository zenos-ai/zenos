"""zenos.connect.adapters.antigravity - wires a workspace for Google's Antigravity the same way
zenos.connect.init.init_workspace already wires one for Claude Code.

Antigravity CLI 1.5.30 uses native named hooks and camelCase payloads. The adapter writes the
documented native shape; tool_detect normalizes the payload and hooks.py translates Zenos's
shared context, guard, and compliance responses to Antigravity's own output contract. Its
PreInvocation event fires before every model call, so server-side per-session dedup prevents
repeated context delivery. Antigravity MCP still requires a separate sign-in, and a live smoke
test is needed to confirm this adapter end to end.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from zenos.connect.adapters._util import absolute_python, write_graph_lookup_instruction

HOOK_EVENTS = {
    "SessionStart": 30, "PreInvocation": 30, "PostInvocation": 30,
    "PreToolUse": 30, "PostToolUse": 30, "Stop": 60,
}
_NAME_BY_EVENT = {
    "SessionStart": "session-start", "PreInvocation": "prompt-submit",
    "PreToolUse": "pre-tool-use", "PostToolUse": "post-tool-use", "Stop": "stop",
}


def write_antigravity_config(workspace_path: Path, python: str) -> dict:
    """Writes <workspace>/.agents/hooks.json and <workspace>/.agents/mcp_config.json. No
    PostInvocation handler is actually registered (SessionEnd-equivalent checkpointing already
    happens via Stop/SessionStart's own idempotent start_session - PostInvocation would just fire
    once per model call for no benefit zenos needs). Idempotent re-run, same convention as
    init_workspace's own writers."""
    python = absolute_python(python)
    agents_dir = workspace_path / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)

    hooks_path = agents_dir / "hooks.json"
    hooks = json.loads(hooks_path.read_text()) if hooks_path.exists() else {}
    # Remove entries from the adapter's earlier flat format while preserving user hooks.
    for event in HOOK_EVENTS:
        if event in hooks and "ZENOS_TOOL=antigravity" in json.dumps(hooks[event]):
            del hooks[event]
    zenos_hooks = {}
    for event, timeout in HOOK_EVENTS.items():
        if event not in _NAME_BY_EVENT:
            continue
        name = _NAME_BY_EVENT[event]
        command = f"env ZENOS_TOOL=antigravity {python} -I -m zenos.connect.hooks {name}"
        handler = {"type": "command", "command": command, "timeout": timeout}
        if event in ("PreToolUse", "PostToolUse"):
            zenos_hooks[event] = [{"matcher": "*", "hooks": [handler]}]
        else:
            zenos_hooks[event] = [handler]
    hooks["zenos"] = zenos_hooks
    hooks_path.write_text(json.dumps(hooks, indent=2))

    mcp_path = agents_dir / "mcp_config.json"
    mcp = json.loads(mcp_path.read_text()) if mcp_path.exists() else {}
    mcp.setdefault("mcpServers", {})["zenos"] = {"command": python, "args": ["-I", "-m", "zenos.connect.mcp_server"]}
    mcp_path.write_text(json.dumps(mcp, indent=2))
    agents_md = write_graph_lookup_instruction(workspace_path)

    return {"workspace": str(workspace_path), "agents_hooks_json": str(hooks_path),
           "agents_mcp_config_json": str(mcp_path), "agents_md": str(agents_md)}
