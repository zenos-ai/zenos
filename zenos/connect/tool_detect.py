"""zenos.connect.tool_detect - which coding agent is calling a zenos hook, and normalizing its
own hook-payload shape onto the one zenos.connect.hooks' own handlers already read (Claude
Code's own: session_id, tool_name, tool_input, transcript_path, cwd, prompt, source).

Mo, 2026-12-10 (roadmap item 3, go-ahead with corrections): Grok Build also replays Claude
Code's own .claude/settings.json hooks verbatim - a config zenos does not control for Grok, so a
workspace wired for Claude Code gets its hooks invoked by Grok too, with Grok's own camelCase
payload (sessionId, toolName, toolInput, hookEventName, workspaceRoot) and no transcript_path at
all. The translation layer here must detect which tool is actually calling and never crash, never
post a request for a session it can't identify, and log any shape it can't place.
"""
from __future__ import annotations

import os
from typing import Optional

TOOL_DISPLAY_NAMES = {
    "claude_code": "Claude Code", "codex": "Codex", "antigravity": "Antigravity",
    "grok_build": "Grok Build",
}


def detect_tool(data: dict) -> str:
    """codex/antigravity's own zenos adapter sets ZENOS_TOOL explicitly on the hook command line
    - a choke point zenos controls, so trust it first. Grok Build is the one tool whose hooks
    zenos does NOT register itself (it reuses Claude Code's own .claude/settings.json) - detected
    from its own runtime signals instead: GROK_* env vars (confirmed present for a real Grok
    session), or, failing that, its distinctive camelCase payload shape (a "sessionId" key with
    no "session_id" key - Claude Code, Codex and Antigravity's own payloads all use the latter)."""
    explicit = os.environ.get("ZENOS_TOOL")
    if explicit:
        return explicit
    if any(k.startswith("GROK_") for k in os.environ):
        return "grok_build"
    if "sessionId" in data and "session_id" not in data:
        return "grok_build"
    return "claude_code"


def normalize_payload(data: dict, tool: str) -> Optional[dict]:
    """Returns a dict using zenos.connect.hooks' own existing field names, or None when there is
    no usable session id at all - the caller must never post a request for a session it cannot
    identify. Grok Build's own field names are confirmed (checked against its docs, 2026-12-10);
    Codex uses the same snake_case hook fields as Claude Code. Antigravity's native hooks use
    camelCase fields and wrap tool details under toolCall; normalize those documented fields
    here so the graph and recommendation layer remain shared and tool-neutral."""
    if tool == "grok_build":
        session_id = data.get("sessionId") or data.get("session_id")
        if not session_id:
            return None
        return {
            "session_id": session_id,
            "tool_name": data.get("toolName", data.get("tool_name", "")),
            "tool_input": data.get("toolInput") or data.get("tool_input") or {},
            "transcript_path": None,  # Grok Build's own hook payload never carries one
            "cwd": data.get("workspaceRoot") or data.get("cwd"),
            "prompt": data.get("prompt", ""),
            "source": data.get("source"),
        }
    if tool == "antigravity":
        session_id = data.get("conversationId") or data.get("session_id")
        if not session_id:
            return None
        tool_call = data.get("toolCall") or {}
        workspace_paths = data.get("workspacePaths") or []
        tool_name = tool_call.get("name", data.get("tool_name", ""))
        tool_input = tool_call.get("args") or data.get("tool_input") or {}
        aliases = {
            "write_file": "Write", "replace_file_content": "Edit",
            "multi_edit": "MultiEdit", "read_file": "Read", "run_command": "Bash",
        }
        tool_name = aliases.get(tool_name, tool_name)
        tool_input = dict(tool_input)
        if tool_name == "Bash" and "command" not in tool_input:
            tool_input["command"] = tool_input.get("CommandLine", "")
        if tool_name in ("Write", "Edit", "MultiEdit"):
            if "file_path" not in tool_input and "path" in tool_input:
                tool_input["file_path"] = tool_input["path"]
            if tool_name == "Edit":
                tool_input.setdefault("old_string", tool_input.get("oldString") or
                                      tool_input.get("expected_replacement", ""))
                tool_input.setdefault("new_string", tool_input.get("newString") or
                                      tool_input.get("replacement", ""))
        return {
            "session_id": session_id,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_result": data.get("result", ""),
            "transcript_path": data.get("transcriptPath"),
            "cwd": data.get("cwd") or (workspace_paths[0] if workspace_paths else None),
            "prompt": data.get("lastUserInput") or data.get("prompt", ""),
            "source": data.get("source"),
            "model": data.get("modelName"),
        }
    session_id = data.get("session_id")
    if not session_id:
        return None
    return data


def namespaced_session_id(session_id: str, tool: str) -> str:
    """Claude Code's own session_id stays exactly as given (the meter's own transcript lookup
    matches a session's own .jsonl filename to this id verbatim - prefixing it would break
    that); every other tool's own id is namespaced so two tools' own session ids can never
    collide in the same graph (Mo, 2026-12-10, roadmap item 3)."""
    return session_id if tool == "claude_code" else f"{tool}:{session_id}"
