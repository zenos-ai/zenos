"""zenos.meter.transcripts - cost of a Claude Code session from its real transcript, request by
request. Ported from Phase 12's own bench/meter.py.

transcript_requests() de-duplicates by message id - the "cumulative-cost fix": a continued/
resumed session's transcript file re-lists earlier turns on every update, so counting every line
naively would double (or triple, or more) count the same request.
"""
from __future__ import annotations

import glob
import json
import os
from typing import Union

from zenos.meter.prices import request_cost

PathLike = Union[str, os.PathLike]


def transcript_requests(path: PathLike) -> list:
    """One entry per API request (de-duplicated by message id), with model and usage."""
    seen = {}
    with open(path) as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") != "assistant":
                continue
            message = row.get("message") or {}
            usage = message.get("usage")
            if not usage or message.get("model") in (None, "<synthetic>"):
                continue
            seen[message.get("id") or len(seen)] = {"model": message.get("model"), "usage": usage}
    return list(seen.values())


def latest_prompt_size(path: PathLike) -> int:
    """The most recent individual API request's own prompt size (input + cache-read + cache-
    creation tokens) in this transcript - never a cumulative total summed across a call's many
    turns. Claude's own pricing tiers (zenos.meter.prices) apply per request - a prompt over
    100,000 tokens costs 5x for that one request - so a trigger meant to catch an over-tier
    request has to look at one request's own size, not a sum.

    This matters because the Claude Code CLI's own final "result" event for a `claude -p` call
    reports a usage figure that IS cumulative across every request the call made (the same way
    its own total_cost_usd sums cost across the whole call) - comparing that against a
    per-request threshold like 90,000 over-triggers on any call with more than a few turns.
    Confirmed on the real guarded-16-session benchmark (Mo, 2026-12-05): every one of its 36
    calls crossed a 90,000 cumulative check, yet the real per-request max across all of them
    (read here, from the transcript) never exceeded about 65,000 - the guard was firing on every
    single call regardless of whether any one request in it was ever actually over-tier.

    Reads the transcript backward for the last assistant row's own usage field, which the
    Messages API always reports per request - the same approach zenos.connect.hooks's own
    mid-call check already used correctly; zenos.demo.runner's end-of-call check is the one that
    needs this instead of the CLI's cumulative figure."""
    try:
        with open(path, errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return 0
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("type") != "assistant":
            continue
        usage = (row.get("message") or {}).get("usage")
        if not usage:
            continue
        return sum(usage.get(k, 0) or 0 for k in
                  ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return 0


def find_transcripts(home: PathLike, session_id: str) -> list:
    """The session's transcript and those of its subagents."""
    pattern = os.path.join(str(home), ".claude", "projects", "*", "**", "*.jsonl")
    out = []
    for path in glob.glob(pattern, recursive=True):
        if session_id in path:
            out.append(path)
            continue
        try:
            with open(path) as f:
                head = f.read(4000)
        except OSError:
            continue
        if session_id in head and ("subagent" in path or "agent-" in os.path.basename(path)):
            out.append(path)
    return sorted(set(out))


def session_cost(home: PathLike, session_id: str, strict: bool = True) -> dict:
    """strict: a model missing from the price table is an error (spending caps rely on the cost).
    Otherwise its requests are counted in unpriced_requests and cost_usd leaves them out."""
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0, "cost_usd": 0.0, "over_100k_requests": 0, "max_prompt": 0,
              "unpriced_requests": 0, "unpriced_models": []}
    for path in find_transcripts(home, session_id):
        for request in transcript_requests(path):
            usage = request["usage"]
            totals["requests"] += 1
            for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                totals[key] += usage.get(key, 0) or 0
            prompt = sum(usage.get(k, 0) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                        "cache_creation_input_tokens"))
            totals["max_prompt"] = max(totals["max_prompt"], prompt)
            totals["over_100k_requests"] += 1 if prompt > 100_000 else 0
            try:
                totals["cost_usd"] += request_cost(request["model"], usage)
            except KeyError:
                if strict:
                    raise
                # A model newer than the price table: its tokens still count, its cost is left
                # out and said to be, rather than the whole panel failing (2026-12-22).
                totals["unpriced_requests"] += 1
                if request["model"] not in totals["unpriced_models"]:
                    totals["unpriced_models"].append(request["model"])
    totals["cost_usd"] = round(totals["cost_usd"], 6)
    return totals


def session_ids_under(home: PathLike) -> list:
    """Every distinct session id with its own transcript file directly under home's own Claude
    Code project directories (not a subagent's - find_transcripts finds those by content, from
    whichever of these ids is the one driving them)."""
    pattern = os.path.join(str(home), ".claude", "projects", "*", "*.jsonl")
    ids = []
    for path in glob.glob(pattern):
        name = os.path.basename(path)
        if name.endswith(".jsonl"):
            ids.append(name[:-len(".jsonl")])
    return sorted(set(ids))


def home_cost(home: PathLike) -> dict:
    """Total cost of every session transcript found under home (each own top-level session plus
    its own subagents) - a whole run's own sessions_cost, Phase 12's own report.py sense."""
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0, "cost_usd": 0.0, "sessions": 0}
    for session_id in session_ids_under(home):
        cost = session_cost(home, session_id)
        totals["sessions"] += 1
        for key in ("requests", "input_tokens", "output_tokens", "cache_read_input_tokens",
                    "cache_creation_input_tokens"):
            totals[key] += cost[key]
        totals["cost_usd"] += cost["cost_usd"]
    totals["cost_usd"] = round(totals["cost_usd"], 6)
    return totals
