import numpy as np

from zenos.recommend.minilm_onnx import MiniLMOnnx


def test_encode_returns_normalized_384d_vectors():
    model = MiniLMOnnx()
    vectors = model.encode(["fix the login bug", "add pagination to the list endpoint"])
    assert vectors.shape == (2, 384)
    norms = np.linalg.norm(vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-4)


def test_encode_empty_list_returns_empty_array():
    model = MiniLMOnnx()
    vectors = model.encode([])
    assert vectors.shape == (0, 384)


def test_encode_respects_batch_size_boundary():
    model = MiniLMOnnx()
    texts = [f"task number {i}" for i in range(5)]
    whole = model.encode(texts, batch_size=32)
    batched = model.encode(texts, batch_size=2)
    assert np.allclose(whole, batched, atol=1e-5)


def test_similar_prompts_score_higher_than_unrelated_ones():
    model = MiniLMOnnx()
    vectors = model.encode([
        "fix the authentication bug in the login handler",
        "the login handler has an authentication bug to fix",
        "update the README with installation instructions",
    ])
    same_topic = float(vectors[0] @ vectors[1])
    different_topic = float(vectors[0] @ vectors[2])
    assert same_topic > different_topic
