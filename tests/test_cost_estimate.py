from pathlib import Path

from zenos.build.cost_estimate import (
    estimate_checkpoint_cards, estimate_code_file_cards, estimate_document_cards,
)


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def test_estimate_code_file_cards_counts_items_and_cost(tmp_path):
    _write(tmp_path / "pkg" / "a.py", '"""module a."""\ndef f():\n    """does f."""\n    pass\n')
    _write(tmp_path / "pkg" / "b.py", '"""module b."""\n')
    row = estimate_code_file_cards({"acme": tmp_path})
    assert row["items"] == 2
    assert row["input_tokens"] > 0
    assert row["output_tokens"] == 2 * 120
    assert row["cost"] > 0
    assert row["requests"] == 1  # 2 items, 20 per request


def test_estimate_code_file_cards_zero_files(tmp_path):
    row = estimate_code_file_cards({"acme": tmp_path})
    assert row == {"items": 0, "requests": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0}


def test_estimate_document_cards_counts_sections(tmp_path):
    _write(tmp_path / "README.md", "# Title\n\nintro\n\n## Sub\n\nbody\n")
    row = estimate_document_cards({"acme": tmp_path})
    assert row["items"] == 2
    assert row["output_tokens"] == 2 * 120


def test_estimate_document_cards_reads_docs_subdir(tmp_path):
    _write(tmp_path / "docs" / "guide.rst", "Title\n=====\n\nbody text\n")
    row = estimate_document_cards({"acme": tmp_path})
    assert row["items"] == 1


def test_estimate_checkpoint_cards_zero():
    row = estimate_checkpoint_cards(0)
    assert row == {"items": 0, "requests": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0}


def test_estimate_checkpoint_cards_nonzero():
    row = estimate_checkpoint_cards(5)
    assert row["items"] == 5
    assert row["output_tokens"] == 5 * 120
    assert row["input_tokens"] == 0  # no checkpoint text modeled here, cost from output only
    assert row["cost"] > 0
