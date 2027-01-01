import json

import pytest

from zenos.build.docs import import_doc_file
from zenos.store.schema import Store


def test_import_doc_file_splits_markdown_sections(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    md = tmp_path / "notes.md"
    md.write_text("# Title\n\nIntro text.\n\n## Section Two\n\nMore text.\n")

    result = import_doc_file(md, store)
    assert result["Document"] == 2

    rows = store.con.execute("SELECT title, body FROM nodes WHERE type = 'Document'").fetchall()
    titles = {title for title, _ in rows}
    assert titles == {"Title", "Section Two"}
    for _, body_s in rows:
        body = json.loads(body_s)
        assert body["file"] == str(md.resolve())
        assert "repo" not in body
    store.close()


def test_import_doc_file_rejects_non_markdown(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    other = tmp_path / "notes.txt"
    other.write_text("hello")
    with pytest.raises(ValueError, match=r"\.md"):
        import_doc_file(other, store)
    store.close()


def test_import_doc_file_rejects_a_missing_file(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    with pytest.raises(ValueError, match="not a file"):
        import_doc_file(tmp_path / "nope.md", store)
    store.close()


def test_import_doc_file_rejects_a_public_store(tmp_path):
    public = Store.open(tmp_path / "pub.duckdb", scope="public")
    md = tmp_path / "notes.md"
    md.write_text("# Title\n\ntext\n")
    with pytest.raises(ValueError, match="private nodes"):
        import_doc_file(md, public)
    public.close()


# --------------------------- Mo, 2026-12-06 (b): re-import updates in place, no duplicates

def test_reimporting_the_same_file_unchanged_does_not_duplicate(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    md = tmp_path / "notes.md"
    md.write_text("# Title\n\nIntro text.\n\n## Section Two\n\nMore text.\n")

    import_doc_file(md, store)
    import_doc_file(md, store)

    rows = store.con.execute("SELECT title FROM nodes WHERE type = 'Document'").fetchall()
    assert sorted(t for t, in rows) == ["Section Two", "Title"]
    store.close()


def test_reimporting_an_edited_file_updates_a_changed_section(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    md = tmp_path / "notes.md"
    md.write_text("# Title\n\nOriginal text.\n")
    import_doc_file(md, store)

    md.write_text("# Title\n\nEdited text.\n")
    import_doc_file(md, store)

    rows = store.con.execute("SELECT title, body FROM nodes WHERE type = 'Document'").fetchall()
    assert len(rows) == 1
    body = json.loads(rows[0][1])
    assert body["text"] == "Edited text."
    store.close()


def test_reimporting_removes_a_deleted_section(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    md = tmp_path / "notes.md"
    md.write_text("# Title\n\nIntro.\n\n## Section Two\n\nMore.\n")
    import_doc_file(md, store)

    md.write_text("# Title\n\nIntro.\n")
    result = import_doc_file(md, store)

    assert result["Document"] == 1
    rows = store.con.execute("SELECT title FROM nodes WHERE type = 'Document'").fetchall()
    assert [t for t, in rows] == ["Title"]
    store.close()


def test_reimporting_adds_a_new_section(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    md = tmp_path / "notes.md"
    md.write_text("# Title\n\nIntro.\n")
    import_doc_file(md, store)

    md.write_text("# Title\n\nIntro.\n\n## New Section\n\nNew text.\n")
    result = import_doc_file(md, store)

    assert result["Document"] == 2
    rows = store.con.execute("SELECT title FROM nodes WHERE type = 'Document'").fetchall()
    assert sorted(t for t, in rows) == ["New Section", "Title"]
    store.close()


def test_reimporting_one_file_does_not_touch_another_files_sections(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text("# A\n\ntext a\n")
    b.write_text("# B\n\ntext b\n")
    import_doc_file(a, store)
    import_doc_file(b, store)

    import_doc_file(a, store)  # re-import a only

    rows = store.con.execute("SELECT title FROM nodes WHERE type = 'Document'").fetchall()
    assert sorted(t for t, in rows) == ["A", "B"]
    store.close()
