"""zenos.manage.chat - the dashboard's "progress chat": a manager question answered only from
graph data the server itself assembles for that question (sessions, checkpoints, team status,
KPIs, audit log, costs for the chosen run) - never free-form graph access, and never the model's
own outside knowledge. Same estimate/log/call pattern as zenos.manage.attach's check_compliance
(estimate first, one live claude-haiku-5-5 call, logged before and after, client injectable for
tests), with a hard per-question cost cap enforced here, before any call is made.
"""
from __future__ import annotations

import json
from typing import Optional

from zenos.manage.attach import _log_call, _strip_markdown_fence

CHAT_SYSTEM = """You answer a manager's question about their team's work, using ONLY the graph \
context given below - sessions, checkpoints, team status, KPIs, audit log entries and costs. \
Never use outside knowledge and never guess. Answer with only a JSON object: \
{"answer": "...", "citations": ["<id>", ...]} where citations lists the exact ids (from the \
context) your answer is based on. If the context does not contain the answer, set "answer" to \
"not in the graph" and "citations" to []."""

DEFAULT_CAP_USD = 0.01


def assemble_grounding(context_items: list, budget_chars: int = 6000) -> str:
    """context_items: [{"id": str, "text": str}, ...], already gathered by the caller from the
    chosen run's own store (never computed in here - this module never opens a store itself, so
    it can be unit-tested with plain data and never widens what a chat question can read beyond
    what the caller explicitly assembled). Capped the same way build_scope caps its own context:
    a ceiling, not a target."""
    lines = [f"[{item['id']}] {item['text']}" for item in context_items]
    text = "\n".join(lines)
    return text[:budget_chars]


def estimate_chat_cost(question: str, grounding_text: str) -> dict:
    """Pre-send estimate for ask_progress() - the real question and the real assembled grounding
    text, not a guess."""
    from zenos.meter.prices import request_cost

    input_tokens = len(CHAT_SYSTEM) // 4 + len(question) // 4 + len(grounding_text) // 4
    output_tokens = 150  # a short {"answer": "...", "citations": [...]} json
    cost = request_cost("claude-haiku-5-5", {"input_tokens": input_tokens, "output_tokens": output_tokens})
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cost_usd": round(cost, 6)}


def ask_progress(question: str, context_items: list, log_path=None, client=None,
                 cap_usd: float = DEFAULT_CAP_USD) -> dict:
    """One live Haiku call (logged, estimate first), grounded only in context_items. Refuses to
    call the model at all if the estimate exceeds cap_usd (the manager's own $0.01/question cap) -
    no partial call, no silent truncation to fit under the cap. Defaults to "not in the graph" on
    any parse failure - a Haiku parsing bug must never be presented as a grounded answer."""
    import uuid

    from zenos.meter.prices import request_cost

    grounding_text = assemble_grounding(context_items)
    estimate = estimate_chat_cost(question, grounding_text)
    if estimate["cost_usd"] > cap_usd:
        return {"answer": None, "citations": [], "estimate_usd": estimate["cost_usd"],
                "cost_usd": 0.0, "capped": True,
                "error": f"estimate ${estimate['cost_usd']:.6f} exceeds the ${cap_usd:.2f} cap"}

    custom_id = "chat-" + uuid.uuid4().hex[:12]
    _log_call(log_path, {"status": "submitting", "custom_id": custom_id, "estimate_usd": estimate["cost_usd"]})

    if client is None:
        import anthropic
        client = anthropic.Anthropic()
    max_tokens = max(1024, estimate["output_tokens"] + 512)
    response = client.messages.create(
        model="claude-haiku-5-5", max_tokens=max_tokens, system=CHAT_SYSTEM,
        messages=[{"role": "user", "content": f"Graph context:\n{grounding_text}\n\nQuestion:\n{question}"}],
    )
    usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
    cost = round(request_cost("claude-haiku-5-5", usage), 6)
    raw = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "{}")
    truncated = response.stop_reason == "max_tokens"
    try:
        result = json.loads(_strip_markdown_fence(raw))
    except ValueError:
        result = {}
    if not isinstance(result, dict) or not result.get("answer"):
        answer, citations = "not in the graph", []
    else:
        answer = result["answer"]
        citations = [c for c in (result.get("citations") or []) if isinstance(c, str)]
    _log_call(log_path, {"result_type": "succeeded", "custom_id": custom_id, **usage, "cost_usd": cost,
                         "truncated": truncated, "answer": answer})
    return {"answer": answer, "citations": citations, "estimate_usd": estimate["cost_usd"],
            "cost_usd": cost, "capped": False, "truncated": truncated}
