"""Build a private document graph from Zenos's existing documentation cards.

The same per-section card contract used by run_cards (does, areas, concepts) is stored on each
Document node. A document-level AI pass then links those cards to a subject and the goals stated
in the source. The selected provider can be the user's local agent CLI or an API provider.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from zenos.build.docs import import_doc_text, split_sections
from zenos.build.haiku_cards import (CHARS_PER_TOKEN, ITEMS_PER_REQUEST, MODEL, OUT_TOKENS_PER_ITEM,
                                    SYSTEM_DOCS, build_requests, clean_card, estimate_requests, parse_array)
from zenos.store.schema import now

MAX_SOURCE_CHARS = 200_000
MAX_IMPORT_SECTIONS = 120
MAX_GOALS = 40
MAX_CONCEPTS = 120

MAP_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["subject", "goals", "related_sections"],
    "properties": {
        "subject": {"type": "object", "additionalProperties": False,
            "required": ["title", "description"], "properties": {
                "title": {"type": "string"}, "description": {"type": "string"}}},
        "goals": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["id", "title", "description", "section_ids"], "properties": {
                "id": {"type": "string"}, "title": {"type": "string"},
                "description": {"type": "string"},
                "section_ids": {"type": "array", "items": {"type": "string"}}}}},
        "related_sections": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["from", "to", "why"], "properties": {
                "from": {"type": "string"}, "to": {"type": "string"}, "why": {"type": "string"}}}},
    },
}

MAP_SYSTEM = """Build a document map from the source and its Zenos section cards. Return the exact
JSON schema. Identify the document's central subject and goals that the document itself states or
clearly proposes. A goal extracted from a document is knowledge about that document, not a company
Objective or KPI. Do not invent goals. Link each goal only to section ids that explain, support,
measure, or qualify it. Add a related_sections link only when two sections have a meaningful
conceptual relationship; do not connect sections just because they are adjacent. Keep titles and
descriptions concise and specific. The cards' concepts and areas are the shared vocabulary used to
connect sections, not a substitute for reading the source."""


def _user_prompt(system: str, prompt: str) -> str:
    return system + "\n\n" + prompt


def _anthropic(system: str, prompt: str, settings: dict, schema: dict | None = None) -> str:
    key = settings.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ValueError("ANTHROPIC_API_KEY is required for the Anthropic provider")
    payload = {"model": settings.get("model") or MODEL, "max_tokens": 12000,
               "system": system, "messages": [{"role": "user", "content": prompt}]}
    if schema:
        payload["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
    request = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(),
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Anthropic import request failed ({exc.code})") from exc
    return next((part.get("text", "") for part in data.get("content", []) if part.get("type") == "text"), "")


def _openrouter(system: str, prompt: str, settings: dict, schema: dict | None = None) -> str:
    key = settings.get("api_key") or os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise ValueError("OPENROUTER_API_KEY is required for the OpenRouter provider")
    model = settings.get("model") or "openai/gpt-4.1-mini"
    payload = {"model": model, "messages": [{"role": "system", "content": system},
                                               {"role": "user", "content": prompt}]}
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "zenos_document_map", "strict": True, "schema": schema}}
    request = urllib.request.Request(settings.get("base_url") or "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"OpenRouter import request failed ({exc.code})") from exc
    return data["choices"][0]["message"]["content"]


def _openai(system: str, prompt: str, settings: dict, schema: dict | None = None) -> str:
    key = settings.get("api_key") or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ValueError("OPENAI_API_KEY is required for the OpenAI provider")
    model = settings.get("model") or "gpt-4.1-mini"
    payload = {"model": model, "messages": [{"role": "system", "content": system},
                                               {"role": "user", "content": prompt}]}
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "zenos_document_map", "strict": True, "schema": schema}}
    request = urllib.request.Request(settings.get("base_url") or "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"OpenAI import request failed ({exc.code})") from exc
    return data["choices"][0]["message"]["content"]


def _codex(system: str, prompt: str, settings: dict, schema: dict | None = None) -> str:
    with tempfile.TemporaryDirectory(prefix="zenos-import-") as temp:
        root = Path(temp)
        output_path = root / "result.json"
        command = [settings.get("command") or "codex", "exec", "--ephemeral", "--skip-git-repo-check",
                   "--sandbox", "read-only", "--cd", temp]
        if schema:
            schema_path = root / "schema.json"
            schema_path.write_text(json.dumps(schema))
            command += ["--output-schema", str(schema_path)]
        command += ["--output-last-message", str(output_path), "-"]
        result = subprocess.run(command, input=_user_prompt(system, prompt), text=True,
            capture_output=True, timeout=int(settings.get("timeout_seconds", 300)), check=False)
        if result.returncode or not output_path.exists():
            error = (result.stderr or result.stdout or "no structured response").strip()[-1200:]
            raise RuntimeError(f"Codex import request failed: {error}")
        return output_path.read_text()


def _claude(system: str, prompt: str, settings: dict, schema: dict | None = None) -> str:
    command = [settings.get("command") or "claude", "-p", "--strict-mcp-config",
               "--system-prompt", system, "--disallowedTools", "Bash", "Write", "Edit", "Read", "Glob", "Grep"]
    if schema:
        command += ["--output-format", "json", "--json-schema", json.dumps(schema)]
    else:
        command += ["--output-format", "text"]
    # An empty folder, so the user's own project hooks and CLAUDE.md are not loaded into it.
    with tempfile.TemporaryDirectory(prefix="zenos-import-") as temp:
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "ZENOS_WORKSPACE")}
        result = subprocess.run(command, input=prompt, text=True, capture_output=True, cwd=temp, env=env,
            timeout=int(settings.get("timeout_seconds", 300)), check=False)
    if result.returncode:
        error = (result.stderr or result.stdout or "no structured response").strip()[-1200:]
        raise RuntimeError(f"Claude Code import request failed: {error}")
    if not schema:
        return result.stdout
    data = json.loads(result.stdout)
    return data.get("structured_output") or data.get("result") or ""


PROVIDERS = {"anthropic": _anthropic, "openai": _openai, "openrouter": _openrouter,
             "codex": _codex, "claude": _claude}


def _request(provider: str, system: str, prompt: str, settings: dict, schema: dict | None = None) -> str:
    try:
        return PROVIDERS[provider](system, prompt, settings, schema)
    except (ValueError, RuntimeError):
        raise
    except Exception as exc:
        raise RuntimeError(f"{provider} import failed ({type(exc).__name__})") from exc


def _json_object(text: str) -> dict:
    value = (text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value, flags=re.I)
    try:
        result = json.loads(value)
    except ValueError as exc:
        raise ValueError("AI helper returned invalid JSON; Zenos did not write this import") from exc
    if not isinstance(result, dict):
        raise ValueError("AI helper must return a JSON object")
    return result


def _parse_section_cards(sections: list, provider: str, settings: dict) -> tuple[list, dict]:
    from pathlib import Path
    items = [(section["id"], section["title"] + "\n\n" + section["text"]) for section in sections]
    requests = build_requests(items, SYSTEM_DOCS, "docsections", items_per_request=ITEMS_PER_REQUEST)
    cards_by_id = {}
    card_usage = {}
    if provider == "anthropic":
        import anthropic
        from zenos.build.haiku_cards import collect_results, submit_batch, wait_for_batch

        key = settings.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise ValueError("ANTHROPIC_API_KEY is required for the Anthropic provider")
        log_path = Path(settings.get("log_path") or (Path.home() / ".zenos" / "haiku_import_calls.jsonl"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        client = anthropic.Anthropic(api_key=key)
        batch_id = submit_batch(client, requests, log_path)
        wait_for_batch(client, batch_id)
        result = collect_results(client, batch_id, {r["custom_id"]: r for r in requests}, log_path)
        cards_by_id.update(result["cards"])
        card_usage = {"real_cost_usd": result["real_cost"], "input_tokens": result["real_input_tokens"],
                      "output_tokens": result["real_output_tokens"]}
    else:
        for request in requests:
            raw = _request(provider, request["system"], request["user"], settings)
            items_out = parse_array(raw)
            if not items_out:
                raise ValueError("AI helper did not return section cards; Zenos did not write this import")
            wanted = set(request["ids"])
            for item in items_out:
                if not isinstance(item, dict) or item.get("id") not in wanted:
                    continue
                card = clean_card(item)
                if card:
                    cards_by_id[item["id"]] = card
    missing = [item_id for item_id, _ in items if item_id not in cards_by_id]
    if missing:
        raise ValueError(f"AI helper returned {len(missing)} incomplete section card(s); Zenos did not write this import")
    return [{**section, "card": cards_by_id[section["id"]]} for section in sections], card_usage


def validate_graph(raw: dict, section_ids: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("AI document map must be a JSON object")
    subject = raw.get("subject")
    if not isinstance(subject, dict) or not str(subject.get("title") or "").strip() or not str(subject.get("description") or "").strip():
        raise ValueError("AI document map needs a subject title and description")
    goals = raw.get("goals") or []
    if not isinstance(goals, list) or len(goals) > MAX_GOALS:
        raise ValueError(f"document map can contain at most {MAX_GOALS} goals")
    goal_ids, clean_goals = set(), []
    for goal in goals:
        if not isinstance(goal, dict):
            raise ValueError("AI document map contains a malformed goal")
        goal_id = str(goal.get("id") or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{1,64}", goal_id) or goal_id in goal_ids:
            raise ValueError("goal ids must be unique lowercase identifiers")
        title, description = str(goal.get("title") or "").strip(), str(goal.get("description") or "").strip()
        linked = goal.get("section_ids") or []
        if not title or not description or not isinstance(linked, list) or not set(linked) <= section_ids:
            raise ValueError("goal needs a description and valid source section links")
        goal_ids.add(goal_id)
        clean_goals.append({"id": goal_id, "title": title[:240], "description": description[:4000],
                            "section_ids": list(dict.fromkeys(linked))})
    related = raw.get("related_sections") or []
    if not isinstance(related, list):
        raise ValueError("related_sections must be a list")
    clean_related = []
    for edge in related:
        if not isinstance(edge, dict):
            raise ValueError("AI document map contains a malformed section link")
        src, dst, why = str(edge.get("from") or ""), str(edge.get("to") or ""), str(edge.get("why") or "").strip()
        if src not in section_ids or dst not in section_ids or src == dst or not why:
            raise ValueError("AI document map contains an invalid section relationship")
        clean_related.append({"from": src, "to": dst, "why": why[:1000]})
    return {"subject": {"title": str(subject["title"]).strip()[:240],
                        "description": str(subject["description"]).strip()[:6000]},
            "goals": clean_goals, "related_sections": clean_related}


def _source_sections(filename: str, content: str) -> list:
    return [{"id": f"section_{i}", "title": section["title"], "text": section["body"]}
            for i, section in enumerate(split_sections(content, filename=filename)) if section["body"].strip()]


def estimate_import(filename: str, content: str, provider: str, model: str | None = None) -> dict:
    """What an AI import will use, counted from the text alone: no model is called. Dollars only
    where this repo has a checked price (Claude Haiku through the API)."""
    from zenos.meter.prices import request_cost

    sections = _source_sections(filename, content)
    cards = estimate_requests(build_requests([(s["id"], s["title"] + "\n\n" + s["text"]) for s in sections],
                                             SYSTEM_DOCS, "docsections"))
    map_in = round((len(MAP_SYSTEM) + len(content)) / CHARS_PER_TOKEN) + len(sections) * OUT_TOKENS_PER_ITEM
    map_out = 1500 + 60 * len(sections)
    cost = None
    if provider == "anthropic" and (model or MODEL) == MODEL:
        cost = round(cards["cost"] + request_cost(MODEL, {"input_tokens": map_in, "output_tokens": map_out}), 4)
    return {"provider": provider, "sections": len(sections), "requests": cards["requests"] + 1,
            "input_tokens": cards["input_tokens"] + map_in, "output_tokens": cards["output_tokens"] + map_out,
            "cost_usd": cost}


def estimate_text(estimate: dict) -> str:
    text = (f"Estimate: {estimate['sections']} sections, {estimate['requests']} requests to {estimate['provider']}, "
            f"about {estimate['input_tokens']:,} input and {estimate['output_tokens']:,} output tokens")
    if estimate["cost_usd"] is not None:
        return text + f", about ${estimate['cost_usd']:.4f}."
    if estimate["provider"] in ("codex", "claude"):
        return text + (", plus that tool's own instructions on every request. It counts against your "
                       f"{estimate['provider']} plan.")
    return text + ". Zenos has no checked price for this provider's model."


def generate_graph(filename: str, content: str, settings: dict) -> dict:
    if len(content) > MAX_SOURCE_CHARS:
        raise ValueError(f"document exceeds the {MAX_SOURCE_CHARS:,} character import limit")
    provider = str(settings.get("provider") or "").lower()
    if provider not in PROVIDERS:
        raise ValueError("Choose an import AI provider: anthropic, openai, openrouter, codex, or claude")
    sections = _source_sections(filename, content)
    if not sections or len(sections) > MAX_IMPORT_SECTIONS:
        raise ValueError(f"document must contain between 1 and {MAX_IMPORT_SECTIONS} non-empty sections")

    # Keep run_cards' per-section card shape and cleaner as the source of searchable concepts.
    try:
        sections, card_usage = _parse_section_cards(sections, provider, settings)
    except (ValueError, RuntimeError):
        raise
    except Exception as exc:
        raise RuntimeError(f"{provider} section-card generation failed ({type(exc).__name__})") from exc
    card_context = [{"id": section["id"], "title": section["title"], "card": section["card"]}
                    for section in sections]
    prompt = (f"Document filename: {filename}\n\nSection cards from Zenos's existing card pipeline:\n" +
              json.dumps(card_context, ensure_ascii=False) +
              "\n\nOriginal source document:\n" + content +
              "\n\nReturn the central subject, document-stated goals with the section ids that explain them, "
              "and only meaningful relationships between sections. Valid section ids: " +
              ", ".join(section["id"] for section in sections))
    overview = _json_object(_request(provider, MAP_SYSTEM, prompt, settings, MAP_SCHEMA))
    overview = validate_graph(overview, {section["id"] for section in sections})
    return {"provider": provider, "subject": overview["subject"], "goals": overview["goals"],
            "sections": sections, "related_sections": overview["related_sections"], "card_usage": card_usage}


def validate_import_graph(raw: dict, filename: str, content: str) -> dict:
    """Validate an import graph submitted by a client-side Codex/Claude/API helper."""
    if not isinstance(raw, dict):
        raise ValueError("AI import must be a structured document graph")
    provider = str(raw.get("provider") or "").lower()
    if provider not in PROVIDERS:
        raise ValueError("AI import did not identify a supported provider")
    source_sections = [{"id": f"section_{i}", "title": section["title"], "text": section["body"]}
                       for i, section in enumerate(split_sections(content, filename=filename))
                       if section["body"].strip()]
    raw_sections = raw.get("sections")
    if not isinstance(raw_sections, list) or len(raw_sections) != len(source_sections):
        raise ValueError("AI import cards do not match the document sections")
    source_by_id = {section["id"]: section for section in source_sections}
    clean_sections = []
    for section in raw_sections:
        section_id = section.get("id") if isinstance(section, dict) else None
        source = source_by_id.get(section_id)
        card = clean_card(section.get("card")) if isinstance(section, dict) else None
        if not source or not card:
            raise ValueError("AI import contains an invalid section card")
        clean_sections.append({**source, "card": card})
    overview = validate_graph({"subject": raw.get("subject"), "goals": raw.get("goals"),
                               "related_sections": raw.get("related_sections")}, set(source_by_id))
    return {"provider": provider, **overview, "sections": clean_sections,
            "card_usage": raw.get("card_usage") or {}}


def _delete_earlier_import(store, source_ref: str) -> None:
    """Importing the same document again replaces it. source_ref is its path on the user's
    machine, so two files that share a name are kept apart."""
    store.con.execute("DELETE FROM nodes WHERE type = 'Document' AND source = 'import' "
                      "AND json_extract_string(body, '$.file') = ?", [source_ref])
    old = [r[0] for r in store.con.execute(
        "SELECT json_extract_string(body, '$.import_id') FROM nodes WHERE type = 'Knowledge' "
        "AND json_extract_string(body, '$.kind') = 'subject' "
        "AND json_extract_string(body, '$.source_ref') = ?", [source_ref]).fetchall()]
    for import_id in old:
        match = "starts_with({0}, ?) OR starts_with({0}, ?)"
        prefixes = [f"import:{import_id}#", f"knowledge:{import_id}:"]
        store.con.execute(f"DELETE FROM edges WHERE {match.format('src')} OR {match.format('dst')}", prefixes * 2)
        store.con.execute(f"DELETE FROM nodes WHERE {match.format('id')}", prefixes)


def store_graph(store, filename: str, content: str, graph: dict, source_ref: str | None = None) -> dict:
    """Store source-section cards and the document subject/goals/concepts as private graph data."""
    source_ref = source_ref or filename
    import_id = uuid.uuid4().hex
    ts = now()
    store.con.execute("BEGIN TRANSACTION")
    try:
        _delete_earlier_import(store, source_ref)
        document_result = import_doc_text(filename, content, store, import_id=import_id,
                                          file_ref=f"import:{import_id}", source="ai_import")
        document_rows = []
        if document_result["ids"]:
            marks = ",".join("?" for _ in document_result["ids"])
            document_rows = store.con.execute(
                f"SELECT id, title, body FROM nodes WHERE id IN ({marks})", document_result["ids"]).fetchall()
        section_nodes = {}
        cards_to_store = []
        for node_id, title, body_s in document_rows:
            body = json.loads(body_s or "{}")
            section_key = f"section_{body.get('section', 0)}"
            section_nodes[section_key] = node_id
        cards_by_id = {section["id"]: section["card"] for section in graph["sections"]}
        for section_key, node_id in section_nodes.items():
            if section_key in cards_by_id:
                cards_to_store.append((node_id, json.dumps(cards_by_id[section_key], ensure_ascii=False)))
        store.update_cards(cards_to_store)

        nodes, edges = [], []
        subject_id = f"knowledge:{import_id}:subject"
        subject = graph["subject"]
        nodes.append({"id": subject_id, "part": "private", "type": "Knowledge", "title": subject["title"],
            "body": json.dumps({"kind": "subject", "text": subject["description"], "source_file": filename,
                                "source_ref": source_ref,
                                "import_id": import_id, "ai_provider": graph["provider"]}, ensure_ascii=False),
            "source": f"ai_import:{import_id}", "created_at": ts, "visibility": "normal"})

        for section in graph["sections"]:
            node_id = section_nodes.get(section["id"])
            if node_id:
                edges.append({"src": subject_id, "dst": node_id, "type": "contains",
                              "why": "section belongs to this document subject", "source": "ai_import",
                              "created_at": ts})

        concept_sections = {}
        for section in graph["sections"]:
            for concept in section["card"].get("concepts", []):
                concept_sections.setdefault(concept, []).append(section["id"])
        for index, (concept, section_ids) in enumerate(sorted(concept_sections.items())[:MAX_CONCEPTS]):
            concept_id = f"knowledge:{import_id}:concept_{index}"
            nodes.append({"id": concept_id, "part": "private", "type": "Knowledge", "title": concept,
                "body": json.dumps({"kind": "concept", "text": f"Concept identified in {len(section_ids)} section card(s).",
                                    "source_file": filename, "source_section_ids": section_ids,
                                    "import_id": import_id, "ai_provider": graph["provider"]}, ensure_ascii=False),
                "source": f"ai_import:{import_id}", "created_at": ts, "visibility": "normal"})
            for section_id in section_ids:
                if section_id in section_nodes:
                    edges.append({"src": section_nodes[section_id], "dst": concept_id, "type": "contains",
                                  "why": "concept extracted from the section's Zenos card", "source": "ai_import",
                                  "created_at": ts})

        for goal in graph["goals"]:
            goal_id = f"knowledge:{import_id}:goal_{goal['id']}"
            linked_nodes = [section_nodes[section_id] for section_id in goal["section_ids"]
                            if section_id in section_nodes]
            nodes.append({"id": goal_id, "part": "private", "type": "Knowledge", "title": goal["title"],
                "body": json.dumps({"kind": "goal", "text": goal["description"], "source_file": filename,
                                    "source_section_ids": goal["section_ids"], "import_id": import_id,
                                    "ai_provider": graph["provider"]}, ensure_ascii=False),
                "source": f"ai_import:{import_id}", "created_at": ts, "visibility": "normal"})
            edges.append({"src": subject_id, "dst": goal_id, "type": "contains",
                          "why": "goal identified in this document", "source": "ai_import", "created_at": ts})
            for section_node in linked_nodes:
                edges.append({"src": goal_id, "dst": section_node, "type": "covers",
                              "why": "document section explains or supports this stated goal",
                              "source": "ai_import", "created_at": ts})

        for relation in graph["related_sections"]:
            src, dst = section_nodes.get(relation["from"]), section_nodes.get(relation["to"])
            if src and dst:
                edges.append({"src": src, "dst": dst, "type": "related", "why": relation["why"],
                              "source": "ai_import", "created_at": ts})
        store.insert_nodes(nodes)
        store.insert_edges(edges)
        store.con.execute("COMMIT")
    except Exception:
        store.con.execute("ROLLBACK")
        raise
    return {"import_id": import_id, "documents": len(document_rows), "cards": len(cards_to_store),
            "nodes": len(nodes), "edges": len(edges), "knowledge_nodes": len(nodes),
            "card_usage": graph.get("card_usage") or {}}
