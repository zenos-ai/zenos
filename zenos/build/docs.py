"""zenos.build.docs - M2: splits a documentation file into sections (no model).

Markdown: split on ATX headers ("# ", "## ", ...). RST: split on a title line followed by an
underline of =, -, ~, ^ or " (Sphinx convention). Anything that matches neither (plain text,
unrecognized format) becomes one whole-file section.
"""
from __future__ import annotations

import json
import re
import uuid
import io
import zipfile
from contextlib import nullcontext
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional, Union

from zenos.build.sources import source_filter
from zenos.store.schema import Store, now

PathLike = Union[str, Path]


class _VisibleHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def document_text(filename: str, raw: bytes) -> str:
    """Extract readable text from common document formats without changing the source file."""
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        from xml.etree import ElementTree
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                xml = archive.read("word/document.xml")
            root = ElementTree.fromstring(xml)
        except (KeyError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
            raise ValueError("could not read this DOCX document") from exc
        paragraphs = []
        for paragraph in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
            words = [node.text or "" for node in paragraph.iter(
                "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")]
            line = "".join(words).strip()
            if line:
                paragraphs.append(line)
        return "\n\n".join(paragraphs)
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            return "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except ImportError as exc:
            raise ValueError("PDF import needs the pypdf package in this Zenos installation") from exc
        except Exception as exc:
            raise ValueError("could not extract text from this PDF") from exc
    text = raw.decode("utf-8-sig", errors="replace")
    if suffix in (".html", ".htm"):
        parser = _VisibleHTML()
        parser.feed(text)
        return "\n".join(parser.parts)
    if suffix not in (".md", ".markdown", ".txt", ".rst"):
        raise ValueError("supported documents are Markdown, text, RST, HTML, PDF, and DOCX")
    return text

_MD_HEADER = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_RST_UNDERLINE = re.compile(r"^([=\-~^\"'])\1{2,}\s*$")

DOC_GLOBS = ("*.rst", "*.md")
DOC_DIRS = (".", "docs")


def find_doc_files(repo_root: PathLike) -> list:
    """README/CHANGELOG/etc at repo root, plus anything under docs/ - *.rst and *.md."""
    repo_root = Path(repo_root)
    files = []
    for d in DOC_DIRS:
        base = repo_root / d
        if not base.is_dir():
            continue
        for pattern in DOC_GLOBS:
            files += list(base.glob(pattern) if d == "." else base.rglob(pattern))
    return list(filter(source_filter(repo_root), files))


def split_sections(text: str, filename: str = "") -> list:
    """[{"title": str, "body": str}, ...]. Falls back to one section (title=filename) if no
    headers are recognized."""
    lines = text.splitlines()
    is_markdown = filename.lower().endswith((".md", ".markdown"))

    sections = []
    title, body = None, []

    def flush():
        if title is not None or body:
            sections.append({"title": title or filename or "(untitled)", "body": "\n".join(body).strip()})

    if is_markdown:
        for line in lines:
            m = _MD_HEADER.match(line)
            if m:
                flush()
                title, body = m.group(2), []
            else:
                body.append(line)
        flush()
    else:
        i = 0
        while i < len(lines):
            line = lines[i]
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if line.strip() and _RST_UNDERLINE.match(nxt) and len(nxt.strip()) >= len(line.strip()) - 2:
                flush()
                title, body = line.strip(), []
                i += 2
                continue
            body.append(line)
            i += 1
        flush()

    sections = [s for s in sections if s["body"] or s["title"] != filename]
    return sections or [{"title": filename or "(untitled)", "body": text.strip()}]


def split_file(path: PathLike) -> list:
    path = Path(path)
    return split_sections(path.read_text(errors="replace"), filename=path.name)


def import_docs(repo_root: PathLike, store: Store, repo_name: str, lock=None) -> dict:
    """Imports every doc file's sections under repo_root into store (scope='private') as
    Document nodes (part='private', card added later by zenos.build.haiku_cards).

    lock, if given, is held only around the final store write - see import_repo's own docstring
    for why."""
    if store.scope != "private":
        raise ValueError("import_docs writes private nodes; open the store with scope='private'")
    repo_root = Path(repo_root)
    ts = now()
    rows = []
    for path in find_doc_files(repo_root):
        rel = str(path.relative_to(repo_root))
        for i, section in enumerate(split_file(path)):
            if not section["body"].strip():
                continue
            rows.append({
                "id": f"{repo_name}:{rel}#{i}", "part": "private", "type": "Document",
                "title": section["title"],
                "body": json.dumps({"repo": repo_name, "file": rel, "section": i, "text": section["body"]}),
                "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
            })
    with lock or nullcontext():
        store.insert_nodes(rows)
    return {"Document": len(rows)}


def import_doc_file(path: PathLike, store: Store, lock=None) -> dict:
    """`zenos import path/to/file.md` (Mo, 2026-12-06): one standalone Markdown file, added to
    the graph at any time - not tied to a connected repo's own tree (import_docs's own job), so
    its Document nodes carry no "repo" (never swept into a per-repo /repos/<name>/cards run;
    zenos.build.run_cards' whole-company run still picks them up, since that one has no repo
    filter). Raises ValueError for anything other than a real .md/.markdown file - only .md is
    accepted, per the spec.

    Re-importing the same path first removes every Document node this file produced last time
    (matched by body.file, since these carry no repo to key off like Store.delete_repo's own
    reindex does) - no PRIMARY KEY is declared on nodes, so inserting again without this would
    double up every still-present section instead of updating it, and a section removed from the
    file would never go away.

    lock, if given, is held around the delete and the final write together, not the parse above
    them - see import_repo's own docstring for why."""
    if store.scope != "private":
        raise ValueError("import_doc_file writes private nodes; open the store with scope='private'")
    path = Path(path)
    if path.suffix.lower() not in (".md", ".markdown"):
        raise ValueError(f"only .md files are accepted, got {path.suffix!r}")
    if not path.is_file():
        raise ValueError(f"{path} is not a file")

    abs_path = str(path.resolve())
    with lock or nullcontext():
        store.con.execute(
            "DELETE FROM nodes WHERE type = 'Document' AND source = 'import' "
            "AND json_extract_string(body, '$.file') = ?", [abs_path],
        )
        result = import_doc_text(path.name, path.read_text(errors="replace"), store,
                                 import_id=abs_path, file_ref=abs_path, source="import")
    return {"Document": len(result["ids"])}


def import_doc_text(filename: str, text: str, store: Store, import_id: Optional[str] = None,
                    file_ref: Optional[str] = None, source: str = "import") -> dict:
    """Insert sections from supplied text into the private graph; the caller owns file transfer."""
    if store.scope != "private":
        raise ValueError("import_doc_text writes private nodes; open the store with scope='private'")
    ts = now()
    rows = []
    for i, section in enumerate(split_sections(text, filename=filename)):
        if not section["body"].strip():
            continue
        node_id = f"import:{import_id or uuid.uuid4().hex}#{i}"
        body = {"file": file_ref or filename, "section": i, "text": section["body"]}
        rows.append({
            "id": node_id, "part": "private", "type": "Document",
            "title": section["title"],
            "body": json.dumps(body, ensure_ascii=False), "source": source,
            "created_at": ts, "visibility": "normal",
        })
    store.insert_nodes(rows)
    return {"ids": [row["id"] for row in rows]}
