"""zenos.connect.adapters._util - shared helpers for the per-tool config writers."""
from __future__ import annotations

import os
from pathlib import Path


AGENTS_MD_MARKER = "<!-- zenos: graph_lookup instruction (do not edit between these markers) -->"
AGENTS_MD_MARKER_END = "<!-- /zenos -->"
AGENTS_MD_SNIPPET = (
    f"{AGENTS_MD_MARKER}\n"
    "At the start of each task, call the `graph_lookup` MCP tool (server `zenos`) with a few "
    "words describing the task. Use relevant private graph context to guide the work, then "
    "continue with the repository's own instructions and checks.\n"
    f"{AGENTS_MD_MARKER_END}\n"
)


def absolute_python(python: str) -> str:
    """Resolves python to an absolute path, UNLESS it's a bare command name meant for a $PATH
    lookup (no directory separator in it, e.g. "python3") - os.path.abspath on a bare name would
    wrongly turn it into a path relative to this PROCESS's own cwd, not a real executable (Mo,
    2026-12-15, found testing: a hook command's own cwd is the TOOL's workspace, e.g.
    ~/zenos-smoke/codex-repo, not this repo - a relative venv path like ".venv313/bin/python"
    silently fails to start at all there). A real path (has a separator) is made absolute so it
    resolves the same way regardless of the hook's own cwd; a bare name is left for $PATH, which
    resolves correctly regardless of cwd already."""
    if os.sep in python or (os.altsep and os.altsep in python):
        return os.path.abspath(python)
    return python


def write_graph_lookup_instruction(workspace_path: Path) -> Path:
    """Keep a marked MCP fallback in AGENTS.md when automatic context hooks are unavailable."""
    path = workspace_path / "AGENTS.md"
    text = path.read_text() if path.exists() else ""
    if AGENTS_MD_MARKER in text:
        start = text.index(AGENTS_MD_MARKER)
        end = text.index(AGENTS_MD_MARKER_END) + len(AGENTS_MD_MARKER_END)
        text = text[:start] + AGENTS_MD_SNIPPET.rstrip("\n") + text[end + 1:]
    else:
        text = (text.rstrip() + "\n\n" if text.strip() else "") + AGENTS_MD_SNIPPET
    path.write_text(text)
    return path


# The user-only `zenos` command inside the agents (Mo, 2026-12-22): status and goals on request.
# Not loaded into the model's context until the user calls it, so a session that never uses it
# pays nothing for it.
SKILL_DESCRIPTION = "Show this project's zenos status: objectives and KPIs in force, open agent sessions, latest checkpoints."


def write_claude_skill(workspace_path: Path, python: str) -> Path:
    """/zenos in Claude Code. The status is put in before the model reads the request, so it
    costs no tool call; the model only answers the user's question about it."""
    path = workspace_path / ".claude" / "skills" / "zenos" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    command = f"{absolute_python(python)} -I -m zenos status"
    path.write_text(
        "---\nname: zenos\n"
        f"description: {SKILL_DESCRIPTION}\n"
        "disable-model-invocation: true\n"
        f"allowed-tools: Bash({command})\n"
        "---\n\n"
        "The zenos status of this project, read just now:\n\n"
        f"!`{command}`\n\n"
        "Show the user this status, short and as it is. Then answer what they asked about it, if anything: "
        "$ARGUMENTS\n\n"
        "Never add or withdraw an objective or KPI yourself. If the user wants one added, give them the "
        "command to run in a terminal: zenos kpi add \"...\" (or the dashboard).\n")
    return path


def write_codex_skill(workspace_path: Path) -> Path:
    """$zenos in Codex: a skill the user calls; Codex is not allowed to start it on its own. It
    uses the zenos MCP status tool, which works inside Codex's sandbox."""
    folder = workspace_path / ".agents" / "skills" / "zenos"
    (folder / "agents").mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\nname: zenos\n"
        f"description: {SKILL_DESCRIPTION}\n"
        "---\n\n"
        "Call the `team_status` tool of the `zenos` MCP server and show the user its answer, short and as "
        "it is. Then answer what they asked about it, if anything.\n\n"
        "Never add or withdraw an objective or KPI yourself. If the user wants one added, give them the "
        "command to run in a terminal: zenos kpi add \"...\" (or the dashboard).\n")
    (folder / "agents" / "openai.yaml").write_text("policy:\n  allow_implicit_invocation: false\n")
    return folder / "SKILL.md"
