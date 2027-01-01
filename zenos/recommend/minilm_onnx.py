"""zenos.recommend.minilm_onnx - MiniLM sentence embeddings via onnxruntime, no PyTorch.

Swapped in for zenos.recommend.scope's own embed model (Mo, 2026-12-06), so a real zenos
install's default dependencies stay light: torch + transformers + sentence-transformers add
about 670MB; onnxruntime + tokenizers + huggingface_hub add about 95MB. Verified first (same
model weights, same tokenizer, mean pooling + L2 normalize, matching sentence-transformers'
own pipeline for this model): cosine similarity against the torch-based vectors was >= 0.99999
on both short prompts and real code/doc text samples, so the switch changes nothing else -
zenos.link's own public-graph/patent build scripts are ours, not shipped in a user's install,
and keep using sentence-transformers (the "embed" extra) unchanged.
"""
from __future__ import annotations

import os

import numpy as np

MODEL_REPO = "sentence-transformers/all-MiniLM-L6-v2"
_MAX_LENGTH = 256
_DIM = 384

_session = None
_tokenizer = None

# huggingface_hub's newer "xet" chunked-CDN transfer stalled outright (no progress for minutes,
# not just slow) downloading this model's onnx file over a constrained/sandboxed connection -
# plain HTTPS worked every time, just slower - so this one-time download defaults to plain HTTPS.
# setdefault, not direct assignment: a caller that wants xet can still set it before importing.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def _model_file(name: str) -> str:
    """The cached copy when there is one, without asking the network first: a server start, and
    with it every hook's self-heal, must not wait on huggingface.co (Mo, 2026-12-18 - a slow
    connection stalled test runs that start real servers). Downloaded only when missing."""
    from huggingface_hub import hf_hub_download

    try:
        return hf_hub_download(MODEL_REPO, name, local_files_only=True)
    except Exception:  # not cached yet (LocalEntryNotFoundError) - the one-time download
        return hf_hub_download(MODEL_REPO, name)


def _load():
    global _session, _tokenizer
    if _session is not None:
        return
    from huggingface_hub import hf_hub_download
    import onnxruntime as ort
    from tokenizers import Tokenizer

    onnx_path, tokenizer_path = (_model_file(f) for f in ("onnx/model.onnx", "tokenizer.json"))
    tok = Tokenizer.from_file(tokenizer_path)
    tok.enable_padding()
    tok.enable_truncation(max_length=_MAX_LENGTH)
    _tokenizer = tok
    _session = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])


class MiniLMOnnx:
    """Drop-in for the one SentenceTransformer method this codebase actually calls:
    encode(texts, normalize_embeddings=True, batch_size=..., show_progress_bar=...).

    Loads the tokenizer and the onnx session eagerly, in __init__ - SentenceTransformer did the
    same (downloading and loading its weights as soon as it was constructed), and
    zenos.recommend.scope.warm_embed_model()'s whole point is to pay that cost once at server
    startup, off the first live request, by constructing this early; a lazy load here would
    silently defeat that (Mo, 2026-12-02's original cold-load timeout, re-introduced)."""

    def __init__(self):
        _load()

    def encode(self, texts, normalize_embeddings=True, batch_size=32, show_progress_bar=False):
        texts = list(texts)
        if not texts:
            return np.zeros((0, _DIM), dtype="float32")
        batches = [self._encode_batch(texts[start:start + batch_size])
                   for start in range(0, len(texts), batch_size)]
        out = np.concatenate(batches, axis=0)
        if normalize_embeddings:
            norms = np.linalg.norm(out, axis=1, keepdims=True)
            out = out / np.clip(norms, 1e-9, None)
        return out

    def _encode_batch(self, texts: list) -> np.ndarray:
        encodings = _tokenizer.encode_batch(texts)
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
        token_type_ids = np.zeros_like(input_ids)
        last_hidden = _session.run(
            None, {"input_ids": input_ids, "attention_mask": attention_mask, "token_type_ids": token_type_ids},
        )[0]
        mask = attention_mask[:, :, None].astype(np.float32)
        summed = (last_hidden * mask).sum(axis=1)
        counts = np.clip(mask.sum(axis=1), 1e-9, None)
        return summed / counts
