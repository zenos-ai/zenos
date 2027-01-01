"""zenos.connect.mcp_server - a small MCP server over stdio (JSON-RPC, one message per line),
exposing graph_lookup, team_status and save_checkpoint. Ported from orggraph 0.2.0's
mcp_server.py, changed the same way as hooks.py: every tool
call is an HTTP request to zenos.connect.server, never a direct DuckDB connection.
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import quote

from zenos.connect import client
from zenos.connect import config as config_mod
from zenos.work import git_changes

TOOLS = [
    {
        "name": "graph_lookup",
        "description": "Find code and documents in the organisation graph (all repos) by name, endpoint path or "
                       "words. Returns locations (repo/path), kind and name, and the documents that mention them.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "A name, an endpoint path or a few words"},
            "limit": {"type": "integer", "description": "Maximum results (default 8)"}},
            "required": ["query"]},
    },
    {
        "name": "team_status",
        "description": "Project status: objectives in force, open agent sessions, and each "
                       "teammate's latest checkpoint.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "save_checkpoint",
        "description": "Save where your work stands so you or a teammate can continue later without re-reading "
                       "everything. Call it before you stop.",
        "inputSchema": {"type": "object", "properties": {
            "where": {"type": "string", "description": "What you were doing and where it stands"},
            "changed": {"type": "string", "description": "What you changed (files, functions)"},
            "open": {"type": "string", "description": "What is not done or not working yet"},
            "next": {"type": "string", "description": "The next step"}},
            "required": ["where"]},
    },
    {
        "name": "board_write",
        "description": "Publish a short note on the team's shared board the moment you establish something, so "
                       "peers working on the same project use it instead of redoing it. kind: OBSERVED (behaviour "
                       "you noticed), FACT (something you confirmed), FAIL (an idea you tried that did not work - "
                       "the most valuable: peers skip it), CLAIM (what you are working on now, so peers pick "
                       "another part; you are told if it collides), PATCH_SUMMARY (finished work as "
                       "'files= | idea= | evidence='; closes your claims), QUESTION (asked of whoever claimed, "
                       "works on or changed its files - the graph routes it, there are no direct messages), "
                       "REPLY (an answer: give reply_to, the note's id; it goes back to the note's author), "
                       "WRONG (a note you found to be wrong: give reply_to; it stops being given out), "
                       "PART (a piece of the goal for one agent; write them only when the board has none). A "
                       "CLAIM is first come, first served: one on a part or files another agent holds is "
                       "refused and you are shown the open parts. "
                       "text: at most 100 characters (300 for PATCH_SUMMARY); put the long version in detail. "
                       "files: the repo files or folders it is about.",
        "inputSchema": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["OBSERVED", "FACT", "FAIL", "CLAIM", "PATCH_SUMMARY", "QUESTION", "REPLY", "PART", "WRONG"]},
            "reply_to": {"type": "string", "description": "For a REPLY or WRONG: the id (finding:...) of the note it is about"},
            "part": {"type": "string", "description": "For a CLAIM: the id of the open PART you take (board_read lists them); for a PATCH_SUMMARY: the PART you finished"},
            "text": {"type": "string"},
            "detail": {"type": "string", "description": "Optional longer version; peers read it with board_unfold"},
            "files": {"type": "array", "items": {"type": "string"},
                      "description": "Files or folders, e.g. 'shop/cart.py' or 'shop/api/'"}},
            "required": ["kind", "text"]},
    },
    {
        "name": "board_read",
        "description": "The team's shared board, newest first: open claims, failures, facts, observations and "
                       "finished work of every session. Read it before you claim a part.",
        "inputSchema": {"type": "object", "properties": {
            "kinds": {"type": "string", "description": "Optional, e.g. 'FAIL,CLAIM'"},
            "limit": {"type": "integer"}}},
    },
    {
        "name": "board_grep",
        "description": "Search every note ever written on the board, case-insensitive: ',' is OR and '&' is AND, "
                       "so 'cart&tax,invoice' means (cart AND tax) OR invoice.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "name": "board_unfold",
        "description": "The long version (detail) of one board note and its replies, by its id (finding:...).",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
    },
    {
        "name": "labels_needed",
        "description": "Files and documents of the organisation graph that have no good label yet, each with its "
                       "text and neighbours, and the rules for a label. Write the labels and send them with "
                       "labels_save; they let every agent and the public graph find the right code.",
        "inputSchema": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "How many to label now (default 20)"},
            "ids": {"type": "array", "items": {"type": "string"}, "description": "Only these node ids"}}},
    },
    {
        "name": "labels_save",
        "description": "Save labels: for each node id, 'does' (one sentence in general words, no names, paths or "
                       "product names) and 'areas' (1-3 from the list labels_needed gives, the most fitting "
                       "first). Labels with problems come back with the reason: fix them and send them once more.",
        "inputSchema": {"type": "object", "properties": {
            "labels": {"type": "array", "items": {"type": "object", "properties": {
                "id": {"type": "string"}, "does": {"type": "string"},
                "kind": {"type": "string", "enum": ["code", "test", "test helper", "document", "release notes", "configuration", "data"]},
                "areas": {"type": "array", "items": {"type": "string"}}}, "required": ["id", "does", "areas"]}}},
            "required": ["labels"]},
    },
    {
        "name": "lessons_to_write",
        "description": "What this organisation learned that could help other companies as a lesson in the public "
                       "graph (approved skills and rules, notes confirmed by tests or a person), with the rules for "
                       "writing each as a general lesson (no names). Write them and send them with lessons_save; "
                       "the person then sees each one (zenos suggest-lessons) and agrees, edits or drops it.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "lessons_save",
        "description": "Save general lessons: for each id, 'problem_kind' (one sentence), 'mechanism' (one or two "
                       "sentences), 'principle' (one sentence that fits other fields too) and, if known, 'when_not'. "
                       "Lessons with names in them come back with the reason: fix them and send them once more. "
                       "Nothing is published by this.",
        "inputSchema": {"type": "object", "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "id": {"type": "string"}, "problem_kind": {"type": "string"}, "mechanism": {"type": "string"},
                "principle": {"type": "string"}, "when_not": {"type": "string"}},
                "required": ["id", "problem_kind", "mechanism", "principle"]}}},
            "required": ["items"]},
    },
    {
        "name": "sketchpad_get",
        "description": "Read a private sketchpad's goal, acceptance criteria, README, and proposals from the connected local Zenos server.",
        "inputSchema": {"type": "object", "properties": {
            "sketchpad_id": {"type": "string", "description": "Sketchpad identifier from the local Zenos dashboard"}},
            "required": ["sketchpad_id"]},
    },
    {
        "name": "sketchpad_submit_proposal",
        "description": "Open a private pull request with a Markdown description and generic reasoning pattern. The owner can discuss it; only the owner can approve and merge.",
        "inputSchema": {"type": "object", "properties": {
            "sketchpad_id": {"type": "string"},
            "summary": {"type": "string"},
            "body_markdown": {"type": "string", "description": "Pull request description, formatted as Markdown"},
            "pattern": {"type": "object", "description": "Generic pattern with problem_kind, approach, and checks; exclude private names, paths, and secrets"}},
            "required": ["sketchpad_id", "summary", "body_markdown", "pattern"]},
    },
    {
        "name": "sketchpad_add_comment",
        "description": "Add an agent response or question to a private sketchpad pull-request discussion. Comments remain private and do not publish to the public graph.",
        "inputSchema": {"type": "object", "properties": {
            "sketchpad_id": {"type": "string"}, "proposal_id": {"type": "string"},
            "body_markdown": {"type": "string", "description": "Discussion message formatted as Markdown"}},
            "required": ["sketchpad_id", "proposal_id", "body_markdown"]},
    },
    {
        "name": "sketchpad_revise_proposal",
        "description": "Create an immutable proposal revision in response to private discussion. The revision stays pending for owner review; the agent cannot approve it.",
        "inputSchema": {"type": "object", "properties": {
            "sketchpad_id": {"type": "string"}, "proposal_id": {"type": "string"},
            "summary": {"type": "string"}, "body_markdown": {"type": "string"},
            "pattern": {"type": "object"}},
            "required": ["sketchpad_id", "proposal_id", "summary", "body_markdown", "pattern"]},
    },
]


def graph_lookup(config: dict, query: str, limit: int = 8) -> str:
    result = client.get(config_mod.server_url(config), "/graph_lookup", config, params={"query": query, "limit": limit})
    return result["text"]


def team_status(config: dict) -> str:
    repos = config_mod.repo_dirs(config) if config.get("workspace") else {}
    dev = git_changes.developer(repos, env_dev=config_mod.dev_override(config))
    result = client.get(config_mod.server_url(config), "/status", config, params={"dev": dev})
    return result["text"]


def current_session_id(config: dict) -> str:
    """An MCP tool call carries no session_id of its own (unlike a Claude Code hook event) - find
    this dev's own most recently started session that has not ended yet."""
    dev = git_changes.developer(config_mod.repo_dirs(config), env_dev=config_mod.dev_override(config))
    result = client.get(config_mod.server_url(config), "/session/current", config, params={"dev": dev})
    return result.get("session_id") or ""


def save_checkpoint(config: dict, args: dict) -> str:
    client.post(config_mod.server_url(config), "/checkpoint/manual", {
        "session_id": current_session_id(config), "where": args.get("where", ""),
        "changed": args.get("changed", ""), "open": args.get("open", ""), "next": args.get("next", ""),
    }, config)
    return "Checkpoint saved."


def _my_session(config: dict) -> str:
    """The session this MCP server works for: Claude Code tells its child processes; otherwise
    the developer's latest open session (the hook then confirms or corrects it)."""
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or current_session_id(config)


def board_write(config: dict, args: dict) -> str:
    dev = git_changes.developer(config_mod.repo_dirs(config), env_dev=config_mod.dev_override(config))
    result = client.post(config_mod.server_url(config), "/board/write", {
        "session_id": _my_session(config), "dev": dev, "kind": args.get("kind", ""), "text": args.get("text", ""),
        "detail": args.get("detail", ""), "files": args.get("files") or [], "reply_to": args.get("reply_to") or "",
        "part": args.get("part") or ""},
        config)
    if not result:
        return "The zenos server did not answer; the note was not saved."
    return result.get("text") or result.get("error") or "Saved."


def board_read(config: dict, args: dict) -> str:
    params = {"limit": int(args.get("limit") or 30)}
    if args.get("kinds"):
        params["kinds"] = args["kinds"]
    return client.get(config_mod.server_url(config), "/board/read", config, params=params)["text"]


def board_grep(config: dict, query: str) -> str:
    return client.get(config_mod.server_url(config), "/board/grep", config, params={"query": query})["text"]


def board_unfold(config: dict, note_id: str) -> str:
    result = client.get(config_mod.server_url(config), "/board/unfold", config, params={"id": note_id})
    return result.get("text") or result.get("error") or "No such note."


def labels_needed(config: dict, args: dict) -> str:
    params = {"limit": int(args.get("limit") or 20)}
    if args.get("ids"):
        params["ids"] = ",".join(args["ids"])
    work = client.get(config_mod.server_url(config), "/api/labels/needed", config, params=params)
    if not work.get("items"):
        return "Every file and document already has a label from an AI or a person."
    more = f" ({work['remaining']} more after these)" if work.get("remaining") else ""
    return (work["instructions"] + f"\n\n{len(work['items'])} to label{more}; send them with labels_save.\n\n"
            + "\n\n".join(f"### id: {x['id']}\n{x['context']}" for x in work["items"]))


def lessons_to_write(config: dict, args: dict) -> str:
    work = client.get(config_mod.server_url(config), "/api/lessons/to_write", config)
    if not work.get("items"):
        return "Nothing new to write as a lesson (no approved skill or confirmed note without one)."
    return (work["instructions"] + f"\n\n{len(work['items'])} item(s); send them with lessons_save.\n\n"
            + "\n\n".join(f"### id: {x['id']} ({x['kind']})\n{x['text']}" for x in work["items"]))


def lessons_save(config: dict, args: dict) -> str:
    repos = config_mod.repo_dirs(config) if config.get("workspace") else {}
    dev = git_changes.developer(repos, env_dev=config_mod.dev_override(config))
    result = client.post(config_mod.server_url(config), "/api/lessons/written",
                         {"items": args.get("items") or [], "by": f"{dev} (agent)"}, config)
    if not result:
        return "The zenos server did not answer; nothing was saved."
    if result.get("error"):
        return result["error"]
    text = (f"Saved {len(result['saved'])} lesson(s) for the person to check. Nothing is published: they see each "
            f"one with zenos suggest-lessons and agree, edit or drop it.")
    if result.get("refused"):
        text += " Not saved - fix and send these once more:\n" + "\n".join(
            f"- {x['id']}: {'; '.join(x['problems'])}" for x in result["refused"])
    return text


def labels_save(config: dict, args: dict) -> str:
    repos = config_mod.repo_dirs(config) if config.get("workspace") else {}
    dev = git_changes.developer(repos, env_dev=config_mod.dev_override(config))
    result = client.post(config_mod.server_url(config), "/api/labels/save",
                         {"labels": args.get("labels") or [], "by": f"{dev} (agent)"}, config)
    if not result:
        return "The zenos server did not answer; nothing was saved."
    if result.get("error"):
        return result["error"]
    text = f"Saved {len(result['saved'])}."
    if result.get("kept"):
        text += f" Kept {len(result['kept'])} as they were (a person's label is there)."
    if result.get("new_areas"):
        text += (f" Proposed {len(result['new_areas'])} new area(s); the people who keep the list see them "
                 f"(the labels were saved with the closest areas).")
    if result.get("refused"):
        text += " Not saved - fix and send these once more:\n" + "\n".join(
            f"- {x['id']}: {'; '.join(x['problems'])}" for x in result["refused"])
    return text


def sketchpad_get(config: dict, sketchpad_id: str) -> str:
    result = client.get(config_mod.server_url(config), "/api/sketchpads/" + quote(sketchpad_id, safe=""), config)
    return json.dumps(result, ensure_ascii=False)


def sketchpad_submit_proposal(config: dict, args: dict) -> str:
    author = config_mod.dev_override(config) or "Codex agent"
    result = client.post(config_mod.server_url(config),
        "/api/sketchpads/" + quote(args["sketchpad_id"], safe="") + "/proposals", {
            "author": author, "summary": args["summary"], "body_markdown": args["body_markdown"],
            "pattern": args["pattern"],
        }, config)
    return json.dumps(result or {"error": "no response from local Zenos server"}, ensure_ascii=False)


def sketchpad_add_comment(config: dict, args: dict) -> str:
    author = config_mod.dev_override(config) or "Codex agent"
    path = "/api/sketchpads/" + quote(args["sketchpad_id"], safe="") + "/proposals/" + \
        quote(args["proposal_id"], safe="") + "/comments"
    result = client.post(config_mod.server_url(config), path,
                         {"author": author, "body_markdown": args["body_markdown"]}, config)
    return json.dumps(result or {"error": "no response from local Zenos server"}, ensure_ascii=False)


def sketchpad_revise_proposal(config: dict, args: dict) -> str:
    author = config_mod.dev_override(config) or "Codex agent"
    path = "/api/sketchpads/" + quote(args["sketchpad_id"], safe="") + "/proposals/" + \
        quote(args["proposal_id"], safe="") + "/revise"
    result = client.post(config_mod.server_url(config), path, {
        "author": author, "summary": args["summary"], "body_markdown": args["body_markdown"],
        "pattern": args["pattern"],
    }, config)
    return json.dumps(result or {"error": "no response from local Zenos server"}, ensure_ascii=False)


def handle(config, message: dict):
    method = message.get("method")
    if method == "initialize":
        if config and config.get("workspace"):
            info = (message.get("params") or {}).get("clientInfo") or {}
            if isinstance(info.get("name"), str):
                config["_research_client"] = info["name"]
        version = (message.get("params") or {}).get("protocolVersion", "2025-06-18")
        return {"protocolVersion": version, "capabilities": {"tools": {}},
                "serverInfo": {"name": "zenos", "version": "0.1.0"}}
    if method == "tools/list":
        from zenos.research import agent
        return {"tools": TOOLS + agent.tools(config)}
    if method == "tools/call":
        params = message.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            if config is None:
                text = "No zenos workspace found."
            elif name == "graph_lookup":
                text = graph_lookup(config, args.get("query", ""), int(args.get("limit") or 8))
            elif name == "team_status":
                text = team_status(config)
            elif name == "save_checkpoint":
                text = save_checkpoint(config, args)
            elif name == "board_write":
                text = board_write(config, args)
            elif name == "board_read":
                text = board_read(config, args)
            elif name == "board_grep":
                text = board_grep(config, args.get("query", ""))
            elif name == "board_unfold":
                text = board_unfold(config, args.get("id", ""))
            elif name == "labels_needed":
                text = labels_needed(config, args)
            elif name == "labels_save":
                text = labels_save(config, args)
            elif name == "lessons_to_write":
                text = lessons_to_write(config, args)
            elif name == "lessons_save":
                text = lessons_save(config, args)
            elif name and name.startswith("research_"):
                from zenos.research import agent
                text = json.dumps(agent.call(config, name, args))
            elif name == "sketchpad_get":
                text = sketchpad_get(config, args.get("sketchpad_id", ""))
            elif name == "sketchpad_submit_proposal":
                text = sketchpad_submit_proposal(config, args)
            elif name == "sketchpad_add_comment":
                text = sketchpad_add_comment(config, args)
            elif name == "sketchpad_revise_proposal":
                text = sketchpad_revise_proposal(config, args)
            else:
                return {"content": [{"type": "text", "text": f"Unknown tool {name}"}], "isError": True}
        except Exception as exc:
            return {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
        return {"content": [{"type": "text", "text": text}]}
    if method == "ping":
        return {}
    return None


def serve():
    config = config_mod.find_config()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message:
            continue  # notifications need no answer
        result = handle(config, message)
        if result is None:
            reply = {"jsonrpc": "2.0", "id": message["id"],
                     "error": {"code": -32601, "message": f"Method not found: {message.get('method')}"}}
        else:
            reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    serve()
