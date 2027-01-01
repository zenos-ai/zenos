"""zenos.share.meaning - sorting short texts by what they mean, not by the words in them.

A text goes to the kind whose examples it is closest to in meaning (the local MiniLM embeddings,
free, no model call), and only when it is clearly closer to that kind than to the other one; the
examples are data (meaning_examples.json, English for now), so a kind is taught by giving it more
examples, never by adding a word to a list.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

EXAMPLES_FILE = Path(__file__).with_name("meaning_examples.json")
# A text belongs to a kind when its best match there beats its best match in the other kind by this.
MARGIN = 0.05


@lru_cache(maxsize=1)
def examples() -> dict:
    return json.loads(EXAMPLES_FILE.read_text())["kinds"]


def _model(model):
    if model is not None:
        return model
    from zenos.recommend.scope import _embed_model
    return _embed_model()


_vectors: dict = {}


def _example_vectors(model, kind: str):
    key = (id(model), kind)
    if key not in _vectors:
        sets = examples()[kind]
        _vectors[key] = {side: model.encode(sets[side], normalize_embeddings=True) for side in ("yes", "no")}
    return _vectors[key]


def is_kind(texts: list, kind: str, model=None, margin: Optional[float] = None) -> list:
    """For each text: whether it means what the kind's "yes" examples mean, rather than its "no" ones."""
    if not texts:
        return []
    model = _model(model)
    sides = _example_vectors(model, kind)
    vectors = model.encode(list(texts), normalize_embeddings=True)
    margin = MARGIN if margin is None else margin
    out = []
    for vector in vectors:
        yes = float(max(sides["yes"] @ vector))
        no = float(max(sides["no"] @ vector))
        out.append(yes - no >= margin)
    return out
