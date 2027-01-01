"""zenos.build.cost_estimate - prints the Haiku card cost estimate before any paid call.

Pricing and token-count constants come from zenos.build.haiku_cards (Claude Haiku 5.5 Batch API
rate: $0.05/M input tokens, $0.25/M output tokens - 50% of standard pricing, same model and rate
Phase 13 used; input tokens = characters/3.5, output = 120 tokens/item, both conservative
constants Phase 13 measured for this exact card format/prompt). No model calls are made here -
this only counts items and characters already on disk.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Union

from zenos.build.code import _iter_python_files
from zenos.build.docs import find_doc_files, split_file
from zenos.build.haiku_cards import CHARS_PER_TOKEN, ITEMS_PER_REQUEST, OUT_TOKENS_PER_ITEM, PRICE_IN, PRICE_OUT
from zenos.build.outline_text import OUTLINE_CAP, file_outline

PathLike = Union[str, Path]


def _cost_row(n_items: int, total_chars: int) -> dict:
    input_tok = total_chars / CHARS_PER_TOKEN
    output_tok = n_items * OUT_TOKENS_PER_ITEM
    cost = input_tok / 1e6 * PRICE_IN + output_tok / 1e6 * PRICE_OUT
    return {
        "items": n_items, "requests": math.ceil(n_items / ITEMS_PER_REQUEST) if n_items else 0,
        "input_tokens": round(input_tok), "output_tokens": output_tok, "cost": round(cost, 4),
    }


def estimate_code_file_cards(repos: dict) -> dict:
    """repos: {repo_name: repo_root}. One card per source file (module-level outline text)."""
    n_items, total_chars = 0, 0
    for repo_name, root in repos.items():
        for path in _iter_python_files(Path(root)):
            rel = str(path.relative_to(root))
            text = file_outline(path.read_text(errors="replace"), rel)[:OUTLINE_CAP]
            n_items += 1
            total_chars += len(text)
    return _cost_row(n_items, total_chars)


def estimate_document_cards(repos: dict) -> dict:
    """repos: {repo_name: repo_root}. One card per document section."""
    n_items, total_chars = 0, 0
    for repo_name, root in repos.items():
        for f in find_doc_files(root):
            for section in split_file(f):
                text = section["body"][:OUTLINE_CAP]
                if not text.strip():
                    continue
                n_items += 1
                total_chars += len(text)
    return _cost_row(n_items, total_chars)


def estimate_checkpoint_cards(n_checkpoints: int) -> dict:
    return _cost_row(n_checkpoints, 0)


def print_estimate(repos: dict, n_checkpoints: int = 0):
    code = estimate_code_file_cards(repos)
    docs = estimate_document_cards(repos)
    chk = estimate_checkpoint_cards(n_checkpoints)
    total_cost = code["cost"] + docs["cost"] + chk["cost"]

    print(f"{'part':<12} {'items':>7} {'requests':>9} {'input tok':>12} {'output tok':>11} {'cost $':>8}")
    for name, row in (("code files", code), ("documents", docs), ("checkpoints", chk)):
        print(f"{name:<12} {row['items']:>7} {row['requests']:>9} {row['input_tokens']:>12,} "
              f"{row['output_tokens']:>11,} {row['cost']:>8.4f}")
    print(f"{'total':<12} {'':<7} {'':<9} {'':<12} {'':<11} {total_cost:>8.4f}")
    print(f"(Claude Haiku 5.5 Batch API: input ${PRICE_IN}/M, output ${PRICE_OUT}/M; "
          f"input = characters/{CHARS_PER_TOKEN}, output = {OUT_TOKENS_PER_ITEM} tokens per item; "
          f"nothing was sent to a model)")
    return {"code_files": code, "documents": docs, "checkpoints": chk, "total_cost": round(total_cost, 4)}
