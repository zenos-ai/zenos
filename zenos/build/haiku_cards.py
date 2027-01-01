"""zenos.build.haiku_cards - M2: Haiku cards for code files and document sections (paid, logged).

Follows Phase 13's own conventions
exactly: up to ITEMS_PER_REQUEST items per batch request, "### id: <id>\\n<text>" joined by a
blank line as the user message, the model asked to answer with one JSON array ("one object per
item, each with its 'id'"). Model is claude-haiku-5-5 (same model Phase 12/13 used - confirmed
live against the Models API and platform.claude.com/docs/en/pricing: standard $0.10/$0.50 per
MTok in/out, Batch API 50% off = $0.05/$0.25, matching Phase 13's own constants exactly). Every
request is logged (custom_id, ids, tokens, cost) to a JSONL call log before any cost is counted
as spent - "every Haiku call is logged" (CLAUDE.md rule 5).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Optional, Union

PathLike = Union[str, Path]

MODEL = "claude-haiku-5-5"
PRICE_IN, PRICE_OUT = 0.05, 0.25  # $/M tokens, Batch API (50% of standard $0.10/$0.50)
CHARS_PER_TOKEN = 3.5
OUT_TOKENS_PER_ITEM = 120
MAX_TOKENS_PER_ITEM = 250
ITEMS_PER_REQUEST = 20

# The areas come from the one area list (zenos.share.area_list): the shipped list here, a store's
# synced copy through files_prompt/docs_prompt. "other" is for a card no area fits.
from zenos.share import area_list as _area_list  # noqa: E402

AREAS = ", ".join(_area_list.ids()) + ", other"
AREA_SET = {a.strip() for a in AREAS.split(",")}  # the shipped list
GENERIC_CONCEPTS = {"bug", "error", "issue", "code", "function", "python", "github", "value", "utils", "helpers",
                     "base", "module", "class", "fix", "problem", "file", "method"}

# Verbatim from Phase 13's prepare_cards.py - the proven, already-in-use file-card prompt.
SYSTEM_FILES = f"""You label source files for a knowledge graph. Each item is a file path and an outline (docstrings, classes, functions). For each item return:
- "does": one sentence, at most 20 words, saying what the file is responsible for
- "areas": 1-2 values from this fixed list: {AREAS}
- "concepts": 3-6 short lowercase noun phrases (1-3 words) naming what the code handles, specific and reusable across projects (e.g. "currency formatting", "http retry", "timezone conversion"). No generic words (utils, helpers, base, module, function, class, code).
Never leave "concepts" empty: if the outline is short, infer the concepts from the file path and names.
Answer with only a JSON array, one object per item, each with its "id"."""

# New (Phase 13 never carded documents) - same shape so embed.py's card parsing applies unchanged.
SYSTEM_DOCS = f"""You label documentation sections for a knowledge graph. Each item is a document section's title and body text. For each item return:
- "does": one sentence, at most 20 words, saying what this section documents or explains
- "areas": 1-2 values from this fixed list: {AREAS}
- "concepts": 3-6 short lowercase noun phrases (1-3 words) naming what the section is about, specific and reusable across projects. No generic words (docs, documentation, section, readme, changelog, guide).
Never leave "concepts" empty: if the text is short, infer the concepts from the title.
Answer with only a JSON array, one object per item, each with its "id"."""


def _with_areas(prompt: str, store) -> str:
    return prompt.replace(AREAS, ", ".join(_area_list.ids(store)) + ", other")


def files_prompt(store=None) -> str:
    """SYSTEM_FILES with the store's area list."""
    return _with_areas(SYSTEM_FILES, store)


def docs_prompt(store=None) -> str:
    """SYSTEM_DOCS with the store's area list."""
    return _with_areas(SYSTEM_DOCS, store)


def build_requests(items: list, system: str, kind: str, items_per_request: int = ITEMS_PER_REQUEST) -> list:
    """items: [(id, text), ...]. Returns [{"custom_id", "ids", "system", "user"}, ...]."""
    requests = []
    for i in range(0, len(items), items_per_request):
        group = items[i:i + items_per_request]
        body = "\n\n".join(f"### id: {iid}\n{text}" for iid, text in group)
        requests.append({
            "custom_id": f"{kind}-{i // items_per_request:06d}",
            "ids": [iid for iid, _ in group],
            "system": system, "user": body,
        })
    return requests


def estimate_requests(requests: list) -> dict:
    tin = sum(len(r["system"]) + len(r["user"]) for r in requests) / CHARS_PER_TOKEN
    tout = sum(len(r["ids"]) for r in requests) * OUT_TOKENS_PER_ITEM
    cost = tin / 1e6 * PRICE_IN + tout / 1e6 * PRICE_OUT
    return {"requests": len(requests), "input_tokens": round(tin), "output_tokens": tout, "cost": round(cost, 4)}


def parse_array(text: str) -> Optional[list]:
    """JSON array from the answer; if cut off, every complete object before the cut."""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    try:
        v = json.loads(t)
        if isinstance(v, list):
            return v
    except ValueError:
        pass
    start = t.find("[")
    if start < 0:
        return None
    dec, i, out = json.JSONDecoder(), start + 1, []
    while i < len(t):
        while i < len(t) and t[i] in " \t\r\n,":
            i += 1
        if i >= len(t) or t[i] == "]":
            break
        try:
            obj, i = dec.raw_decode(t, i)
        except ValueError:
            break
        out.append(obj)
    return out if out else None


def clean_card(raw: dict, known=None) -> Optional[dict]:
    """known: the area ids allowed (default: the shipped list)."""
    if not isinstance(raw, dict) or not raw.get("does"):
        return None
    known = set(known) | {"other"} if known is not None else AREA_SET
    areas = [a for a in (raw.get("areas") or []) if a in known][:2] or ["other"]
    concepts = []
    for c in raw.get("concepts") or []:
        if not isinstance(c, str):
            continue
        c = re.sub(r"\s+", " ", c.strip().lower())
        if c and c not in GENERIC_CONCEPTS and len(c) <= 40 and len(c.split()) <= 4 and c not in concepts:
            concepts.append(c)
    return {"does": str(raw["does"])[:200], "areas": areas, "concepts": concepts[:6]}


def submit_batch(client, requests: list, log_path: PathLike) -> str:
    """Submits one Batch API call per element of `requests` (all in one batch), logging each
    sub-request to log_path before the batch is sent. Returns the batch id."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(log_path, "a") as f:
        for r in requests:
            f.write(json.dumps({
                "ts": ts, "custom_id": r["custom_id"], "ids": r["ids"], "model": MODEL,
                "system_chars": len(r["system"]), "user_chars": len(r["user"]), "status": "submitting",
            }) + "\n")

    batch = client.messages.batches.create(requests=[
        Request(
            custom_id=r["custom_id"],
            params=MessageCreateParamsNonStreaming(
                model=MODEL, max_tokens=MAX_TOKENS_PER_ITEM * len(r["ids"]) + 300,
                system=r["system"], messages=[{"role": "user", "content": r["user"]}],
            ),
        )
        for r in requests
    ])
    return batch.id


def wait_for_batch(client, batch_id: str, poll_seconds: int = 10, timeout_seconds: int = 1800):
    start = time.time()
    while True:
        batch = client.messages.batches.retrieve(batch_id)
        if batch.processing_status == "ended":
            return batch
        if time.time() - start > timeout_seconds:
            raise TimeoutError(f"batch {batch_id} did not end within {timeout_seconds}s")
        time.sleep(poll_seconds)


def collect_results(client, batch_id: str, requests_by_id: dict, log_path: PathLike) -> dict:
    """requests_by_id: {custom_id: request dict (for its "ids")}. Returns
    {"cards": {item_id: card_dict}, "real_input_tokens", "real_output_tokens", "real_cost",
    "n_parsed", "n_failed"}."""
    cards = {}
    real_in = real_out = n_parsed = n_failed = 0
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    with open(log_path, "a") as f:
        for result in client.messages.batches.results(batch_id):
            cid = result.custom_id
            entry = {"ts": ts, "custom_id": cid, "batch_id": batch_id, "result_type": result.result.type}
            if result.result.type == "succeeded":
                msg = result.result.message
                usage = msg.usage
                real_in += usage.input_tokens
                real_out += usage.output_tokens
                entry["input_tokens"] = usage.input_tokens
                entry["output_tokens"] = usage.output_tokens
                text = next((b.text for b in msg.content if b.type == "text"), "")
                arr = parse_array(text) or []
                ids = requests_by_id.get(cid, {}).get("ids", [])
                for raw in arr:
                    item_id = raw.get("id")
                    if item_id not in ids:
                        continue
                    card = clean_card(raw)
                    if card:
                        cards[item_id] = card
                        n_parsed += 1
                    else:
                        n_failed += 1
                entry["n_items"] = len(ids)
                entry["n_cards"] = sum(1 for i in ids if i in cards)
            else:
                entry["error"] = str(getattr(result.result, "error", result.result.type))
                n_failed += len(requests_by_id.get(cid, {}).get("ids", []))
            f.write(json.dumps(entry) + "\n")

    real_cost = real_in / 1e6 * PRICE_IN + real_out / 1e6 * PRICE_OUT
    return {
        "cards": cards, "real_input_tokens": real_in, "real_output_tokens": real_out,
        "real_cost": round(real_cost, 4), "n_parsed": n_parsed, "n_failed": n_failed,
    }
