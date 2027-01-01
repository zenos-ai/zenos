"""zenos.meter.prices - official list prices in USD per million tokens. Ported from Phase 12's
own bench/prices.py, checked 2026-11-20 on
platform.claude.com/docs/en/about-claude/pricing. Added Llama 3.3 70B (OpenRouter) for the
open-model part of the demo - not in Phase 12's own table, which never used an open model.

Claude Haiku 5.5 is priced by prompt length per request: over 100,000 prompt tokens
(input + cache writes + cache reads) the higher row applies to the whole request.
"""
from __future__ import annotations

PRICES = {
    "claude-haiku-5-5": [
        # (max prompt tokens, input, output, cache write 5m, cache write 1h, cache read)
        (100_000, 0.10, 0.50, 0.125, 0.20, 0.01),
        (None, 0.50, 2.50, 0.625, 1.00, 0.05),
    ],
    "claude-sonnet-5-5": [(None, 2.00, 10.00, 2.50, 4.00, 0.10)],
    # Needed to price real Claude Code transcripts (Mo, 2026-12-17). Sonnet 5 must stay below
    # Sonnet 5.5: request_cost falls back to the first name a model id starts with.
    "claude-sonnet-5": [(None, 2.00, 10.00, 2.50, 4.00, 0.20)],
    "claude-opus-5-5": [(None, 4.00, 20.00, 5.00, 8.00, 0.20)],
    # Flat rate, no prompt-length tiers, no cache pricing published - OpenRouter's own figure.
    "llama-3.3-70b": [(None, 0.10, 0.32, 0.10, 0.10, 0.10)],
    # gpt-6-luna (Mo, 2026-12-13, Codex smoke test): Standard tier, checked against OpenAI's own
    # developers.openai.com/api/docs/pricing - input $0.10, cached input $0.01, output $0.50 per
    # million tokens (short context, <=272K input tokens; no cache-write tier published for this
    # family, unlike Claude's - write_5m/write_1h columns both 0.0, never hit since Codex's own
    # usage never reports cache_creation_input_tokens).
    "gpt-6-luna": [(None, 0.10, 0.50, 0.0, 0.0, 0.01)],
    # qwen2.5-coder:7b (Mo, 2026-12-16, C3: Ollama locally, cost shown as an API-price estimate
    # since the real run is free/local) - OpenRouter's own published rate for qwen/qwen2.5-
    # coder-7b-instruct, checked via web search (2026-12-16) against OpenRouter's activity page
    # for this model, not independently re-fetched (a direct fetch of the model page 404'd at
    # the time of checking - flagged, not silently trusted as fully confirmed): $0.03 input /
    # $0.09 output per million tokens. Flat rate, no cache pricing published.
    "qwen2.5-coder:7b": [(None, 0.03, 0.09, 0.03, 0.03, 0.03)],
}


def price_steps(model: str) -> list:
    """Prompt sizes at which this model's price per token goes up; [] for a flat rate."""
    return [limit for limit, *_ in _rows(model) if limit is not None]


def _rows(model: str) -> list:
    rows = PRICES.get(model)
    if rows is None:
        for name, value in PRICES.items():
            if model and model.startswith(name):
                rows = value
                break
    if rows is None:
        raise KeyError("no price for model " + str(model))
    return rows


def request_cost_parts(model: str, usage: dict) -> dict:
    """Cost of one API request split by kind of token: input, output, cache_write, cache_read."""
    rows = _rows(model)
    inp = usage.get("input_tokens", 0) or 0
    out = usage.get("output_tokens", 0) or 0
    read = usage.get("cache_read_input_tokens", 0) or 0
    write = usage.get("cache_creation_input_tokens", 0) or 0
    detail = usage.get("cache_creation") or {}
    write_1h = detail.get("ephemeral_1h_input_tokens", 0) or 0
    write_5m = write - write_1h
    prompt = inp + read + write
    for limit, p_in, p_out, p_w5, p_w1, p_read in rows:
        if limit is None or prompt <= limit:
            return {"input": inp * p_in / 1_000_000, "output": out * p_out / 1_000_000,
                    "cache_write": (write_5m * p_w5 + write_1h * p_w1) / 1_000_000,
                    "cache_read": read * p_read / 1_000_000}
    raise AssertionError("unreachable")


def request_cost(model: str, usage: dict) -> float:
    """Cost of one API request from its usage block."""
    return sum(request_cost_parts(model, usage).values())
