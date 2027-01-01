"""zenos.recommend.textutil - text helpers shared by the M5 scope search.

Exact port of orggraph 0.2.0's textutil.py -
generic tokenization only, no company or repo specific logic.
"""
from __future__ import annotations

import re

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")

STOPWORDS = set(
    """a an and are as at be been but by can could do does for from had has have how i if in into
    is it its just like make me my need needs new no not of on one only or our out please same so
    some than that the their them then there these they this those to too up us use used using
    want was we what when where which while who will with without would you your also each every
    other others all any add adds added should must may way thing things work works working like
    test tests testing""".split()
)


def split_identifier(name: str) -> list:
    """`get_records_timestamp` -> [get, records, timestamp]; `AsyncClient` -> [async, client]."""
    words = []
    for part in re.split(r"[_\W]+", name or ""):
        if not part:
            continue
        for piece in _CAMEL.split(part):
            if piece:
                words.append(piece.lower())
    return words


def words_of(text: str) -> list:
    """All identifier-like tokens of a text, split into lower-case words, keeping the joined form too."""
    out = []
    for token in _WORD.findall(text or ""):
        parts = split_identifier(token)
        out.extend(parts)
        if len(parts) > 1:
            out.append(token.lower().strip("_"))
    return out


def estimate_tokens(text: str) -> int:
    return max(1, len(text or "") // 4)


def normalize_route(path: str) -> str:
    """`/items/{item_id}/stats`, `/items/(item_id)/stats`, `/items/<id>/stats` -> `/items/{}/stats`."""
    path = (path or "").strip()
    path = re.sub(r"\{\{?[^}]*\}?\}|\([^)]*\)|<[^>]*>", "{}", path)
    path = re.sub(r"/v\d+(?=/)", "", path)
    path = re.sub(r"^\{\}(?=/)", "", path)
    return path.rstrip("/") or "/"
