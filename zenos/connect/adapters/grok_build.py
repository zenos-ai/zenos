"""zenos.connect.adapters.grok_build - wires a workspace for xAI/SpaceX's Grok Build (formerly
Cursor) the same way zenos.connect.init.init_workspace already wires one for Claude Code.

Grok Build's own UserPromptSubmit can only block - the reason is never added to the model's own
context (checked against Grok Build's docs, 2026-12-10) - so no UserPromptSubmit hook is written
here at all: zenos.connect.hooks.prompt_submit is already a no-op for tool="grok_build" even if
one fires anyway (Grok Build also replays Claude Code's own .claude/settings.json hooks verbatim
- zenos.connect.tool_detect's own job is to recognize that and translate its payload). In its
place, AGENTS.md gets a short, idempotent instruction telling the agent to call the zenos
graph_lookup MCP tool itself at the start of each task - the same scope-finding zenos would
otherwise have injected automatically.

Grok Build's Stop hook is documented as block/log only - zenos.connect.hooks.stop already knows
to log a compliance miss there instead of emitting decision:"block" for tool="grok_build".

No separate MCP registration file is written: Grok Build's own docs confirm it also reads
.mcp.json (the same file init_workspace already writes for Claude Code) as a compatibility
fallback, so nothing new is needed here for that part.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from zenos.connect.adapters._util import (
    AGENTS_MD_MARKER, AGENTS_MD_MARKER_END, AGENTS_MD_SNIPPET, absolute_python,
    write_graph_lookup_instruction,
)

HOOK_EVENTS = {
    "SessionStart": 30, "SessionEnd": 60, "PreToolUse": 30, "PostToolUse": 30, "Stop": 60,
}
_NAME_BY_EVENT = {
    "SessionStart": "session-start", "SessionEnd": "session-end",
    "PreToolUse": "pre-tool-use", "PostToolUse": "post-tool-use", "Stop": "stop",
}

def write_grok_build_config(workspace_path: Path, python: str) -> dict:
    """Writes <workspace>/.grok/hooks/zenos.json (needs a one-time trust via /hooks-trust or
    --trust in Grok Build itself) and appends the graph_lookup instruction to AGENTS.md,
    idempotently (a repeat zenos init replaces the marked block in place, never duplicates it)."""
    python = absolute_python(python)
    hooks_dir = workspace_path / ".grok" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hooks_path = hooks_dir / "zenos.json"
    hooks = {}
    for event, timeout in HOOK_EVENTS.items():
        name = _NAME_BY_EVENT[event]
        command = f"env ZENOS_TOOL=grok_build {python} -m zenos.connect.hooks {name}"
        hooks[event] = [{"hooks": [{"type": "command", "command": command, "timeout": timeout}]}]
    hooks_path.write_text(json.dumps(hooks, indent=2))

    agents_md_path = write_graph_lookup_instruction(workspace_path)

    return {"workspace": str(workspace_path), "grok_hooks_json": str(hooks_path),
           "agents_md": str(agents_md_path)}
