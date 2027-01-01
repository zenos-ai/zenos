"""zenos.connect.adapters - per-coding-agent config writers, so `zenos init` can wire a workspace
for Codex, Antigravity or Grok Build the same way zenos.connect.init.init_workspace already
wires it for Claude Code (hooks + .mcp.json): each command sets ZENOS_TOOL=<name>,
tool_detect normalizes host payloads, and hooks.py translates shared Zenos responses back to
the host protocol. Live smoke tests are still needed to confirm each host end to end.

Roadmap item 3 (Mo, 2026-12-10, go-ahead with corrections). Every exported write_*_config
function returns {"workspace", <file label>: <path>, ...} - the same shape init_workspace itself
returns - so a caller can report what was written the same way for every tool.
"""
from __future__ import annotations

from zenos.connect.adapters.antigravity import write_antigravity_config
from zenos.connect.adapters.codex import write_codex_config
from zenos.connect.adapters.grok_build import write_grok_build_config

AGENT_NAMES = ("claude_code", "codex", "antigravity", "grok_build")

WRITERS = {
    "codex": write_codex_config,
    "antigravity": write_antigravity_config,
    "grok_build": write_grok_build_config,
}

# Host-specific setup notes printed by `zenos init` right after
# "Also wired for <name>: ...".
SETUP_NOTES = {
    "codex": (
        "Codex project hooks require review and trust in `/hooks`. A local Codex CLI 0.177.3 "
        "smoke test on 2026-12-15 did not execute project hooks (the recorded result was "
        "'does not execute project hooks'), including a diagnostic hook, "
        "even after trust was accepted; current Codex docs describe project hook support, so "
        "repeat a smoke test before relying on automatic injection. The zenos MCP server and "
        "AGENTS.md graph_lookup fallback provide private-graph context if hooks are unavailable."
    ),
    "antigravity": (
        "Antigravity CLI hooks use native named hooks and camelCase payloads; zenos adapts both "
        "to the shared private-graph scope and checkpoint handlers. The prior live smoke test "
        "did not observe hooks firing. Antigravity MCP also requires a separate sign-in; "
        "confirm with `agy mcp list` and repeat a live smoke test before relying on it."
    ),
}
