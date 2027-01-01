"""zenos.build.tree_code - files, types, functions, methods, imports and calls of Java and Go code,
structurally (tree-sitter, no model), with the same node and edge shape and counts as
zenos.build.code.import_repo, so everything downstream works unchanged on a mixed-language repo.

Each language is a small table (LANGUAGES): which syntax nodes are types, functions and methods,
how a call and an import look. Another tree-sitter language is one more entry, nothing else.

Imports are resolved to files of the repo where the language makes that possible from the path
alone: a Java import "a.b.C" is the file a/b/C.java under any source root; a Go import is a folder
of the module named in go.mod. Anything else (a library, the standard library) stays a plain label
edge, as zenos.build.code does for its own unresolved imports.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional, Union

from zenos.build.code import _GENERIC_NAMES, _SKIP_DIRS
from zenos.build.sources import source_filter
from zenos.store.schema import Store, now

PathLike = Union[str, Path]

LANGUAGES = {
    "java": {
        "extensions": (".java",),
        "module": "tree_sitter_java",
        "types": {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
                  "annotation_type_declaration"},
        "functions": set(),
        "methods": {"method_declaration", "constructor_declaration"},
        "call": "method_invocation",
        "self_names": ("this",),
    },
    "go": {
        "extensions": (".go",),
        "module": "tree_sitter_go",
        "types": {"type_spec"},
        "functions": {"function_declaration"},
        "methods": {"method_declaration"},
        "call": "call_expression",
        "self_names": (),  # a Go method's receiver has its own name, read per method
    },
}
EXTENSIONS = {ext: lang for lang, spec in LANGUAGES.items() for ext in spec["extensions"]}
_parsers: dict = {}


def _parser(language: str):
    if language not in _parsers:
        import importlib

        from tree_sitter import Language, Parser

        module = importlib.import_module(LANGUAGES[language]["module"])
        _parsers[language] = Parser(Language(module.language()))
    return _parsers[language]


def _text(source: bytes, node) -> str:
    return source[node.start_byte:node.end_byte].decode("utf8", "replace") if node is not None else ""


def _doc(source: bytes, node) -> Optional[str]:
    """The comment right before a definition (Javadoc /** */, or Go's // lines), first 300 chars."""
    lines, prev = [], node.prev_sibling
    while prev is not None and prev.type in ("comment", "block_comment", "line_comment"):
        text = _text(source, prev).strip()
        if text.startswith("/**") or text.startswith("//"):
            lines.insert(0, text)
            prev = prev.prev_sibling
            if text.startswith("/**"):
                break
        else:
            break
    words = []
    for line in "\n".join(lines).splitlines():
        line = line.strip().lstrip("/").lstrip("*").strip()
        line = line[:-2].rstrip() if line.endswith("*/") else line
        if line and not line.startswith("@"):
            words.append(line)
    return " ".join(words)[:300] or None


def _receiver(source: bytes, node) -> tuple:
    """A Go method's (receiver type, receiver name): func (s *Store) Get() -> ("Store", "s")."""
    receiver = node.child_by_field_name("receiver")
    for param in (receiver.named_children if receiver is not None else []):
        kind = param.child_by_field_name("type")
        name = param.child_by_field_name("name")
        type_text = _text(source, kind).lstrip("*").split("[", 1)[0].strip()
        return type_text, _text(source, name)
    return "", ""


def _definitions(source: bytes, tree, language: str) -> dict:
    """qual ("Type.method" for a method) -> {"kind", "signature", "doc", "facts", "is_method",
    "node", "self"}."""
    spec = LANGUAGES[language]
    defs = {}

    def add(qual, kind, node, self_name=""):
        defs[qual] = {"kind": kind, "signature": _text(source, node).split("\n", 1)[0].strip()[:160],
                      "doc": _doc(source, node if node.type != "type_spec" else node.parent),
                      "facts": None, "is_method": kind == "method", "node": node, "self": self_name}

    def walk(node, prefix):
        child_prefix = prefix
        name = _text(source, node.child_by_field_name("name"))
        if node.type in spec["types"] and name:
            if language == "go" and (node.child_by_field_name("type") is None or
                                     node.child_by_field_name("type").type not in ("struct_type", "interface_type")):
                pass  # a Go type that is not a struct or interface (type ID string) holds no code
            else:
                add(prefix + name, "class", node)
                child_prefix = prefix + name + "."
        elif node.type in spec["methods"] and name:
            if language == "go":
                owner, self_name = _receiver(source, node)
                add((owner + "." if owner else "") + name, "method" if owner else "function", node, self_name)
            else:
                add(prefix + name, "method" if prefix else "function", node)
        elif node.type in spec["functions"] and name:
            add(prefix + name, "function", node)
        for child in node.children:
            walk(child, child_prefix)

    walk(tree.root_node, "")
    return defs


def _calls(source: bytes, node, language: str) -> list:
    """[(kind, base, name)]: "name" for a bare call, "attr" for obj.name() - code.py's own shape."""
    out, call_type = [], LANGUAGES[language]["call"]

    def walk(n):
        if n.type == call_type:
            if language == "java":
                obj, name = n.child_by_field_name("object"), _text(source, n.child_by_field_name("name"))
                if name:
                    out.append(("attr", _text(source, obj)[:40], name) if obj is not None else ("name", None, name))
            else:
                func = n.child_by_field_name("function")
                if func is not None and func.type == "identifier":
                    out.append(("name", None, _text(source, func)))
                elif func is not None and func.type == "selector_expression":
                    out.append(("attr", _text(source, func.child_by_field_name("operand"))[:40],
                                _text(source, func.child_by_field_name("field"))))
        for child in n.children:
            walk(child)

    walk(node)
    return out


def _imports(source: bytes, tree, language: str) -> list:
    out = []

    def walk(n):
        if language == "java" and n.type == "import_declaration":
            text = _text(source, n).removeprefix("import").strip().rstrip(";").strip()
            out.append(text.removeprefix("static ").strip())
            return
        if language == "go" and n.type == "import_spec":
            out.append(_text(source, n.child_by_field_name("path")).strip("\"`"))
            return
        for child in n.children:
            walk(child)

    walk(tree.root_node)
    return out


def extract_file(path: Path) -> dict:
    language = EXTENSIONS[path.suffix]
    source = path.read_bytes()
    tree = _parser(language).parse(source)
    if tree.root_node.has_error and not tree.root_node.named_children:
        raise SyntaxError(str(path))
    defs = _definitions(source, tree, language)
    calls = {qual: _calls(source, info["node"].child_by_field_name("body") or info["node"], language)
             for qual, info in defs.items() if info["kind"] != "class"}
    return {"language": language, "imports": _imports(source, tree, language), "defs": defs, "calls": calls}


def _iter_files(repo_root: Path) -> Iterable[Path]:
    wanted = source_filter(repo_root)
    for ext in EXTENSIONS:
        for path in sorted(repo_root.rglob(f"*{ext}")):
            parts = path.relative_to(repo_root).parts
            if any(p in _SKIP_DIRS for p in parts) or any(p.startswith(".") for p in parts[:-1]):
                continue
            if wanted(path):
                yield path


def _go_module(repo_root: Path) -> str:
    mod = repo_root / "go.mod"
    if mod.is_file():
        for line in mod.read_text(errors="replace").splitlines():
            if line.startswith("module "):
                return line.split(None, 1)[1].strip()
    return ""


def _resolver(repo_root: Path, rels: list):
    """import text -> [file rel, ...] of this repo, [] when it is not the repo's own code."""
    java_by_suffix: dict = {}
    go_by_dir: dict = {}
    for rel in rels:
        if rel.endswith(".java"):
            parts = rel[:-5].split("/")
            for i in range(len(parts)):
                java_by_suffix.setdefault(".".join(parts[i:]), []).append(rel)
        elif rel.endswith(".go"):
            go_by_dir.setdefault(rel.rsplit("/", 1)[0] if "/" in rel else "", []).append(rel)
    module = _go_module(repo_root)

    def resolve(language: str, text: str) -> list:
        if language == "java":
            if text.endswith(".*"):  # a whole package: its files
                package = text[:-2]
                return sorted({r for key, files in java_by_suffix.items() if key.rsplit(".", 1)[0] == package
                               for r in files})
            hit = java_by_suffix.get(text) or java_by_suffix.get(text.rsplit(".", 1)[0])  # a static member
            return list(hit or [])
        if module and (text == module or text.startswith(module + "/")):
            return list(go_by_dir.get(text[len(module):].lstrip("/"), []))
        return []
    return resolve


def import_repo_tree(repo_root: PathLike, store: Store, repo_name: str, lock=None, with_repo_node: bool = True) -> dict:
    """Imports the repo's Java and Go files into store (scope='private'); the same contract as
    zenos.build.code.import_repo."""
    if store.scope != "private":
        raise ValueError("import_repo_tree writes private nodes; open the store with scope='private'")
    from zenos.work.git_changes import is_test_path

    repo_root = Path(repo_root)
    ts = now()
    node_rows, edge_rows = [], []
    counts = {"module": 0, "class": 0, "function": 0, "method": 0, "skipped_syntax_error": 0}
    extracted = []
    for path in _iter_files(repo_root):
        try:
            extracted.append((path.relative_to(repo_root).as_posix(), extract_file(path)))
        except Exception:
            counts["skipped_syntax_error"] += 1
    resolve = _resolver(repo_root, [rel for rel, _ in extracted])
    def_index, name_index, infos = {}, {}, []

    def edge(src, dst, kind, why):
        edge_rows.append({"src": src, "dst": dst, "type": kind, "why": why, "source": f"build:{repo_name}",
                          "created_at": ts})

    for rel, info in extracted:
        file_id = f"{repo_name}:{rel}"
        node_rows.append({"id": file_id, "part": "private", "type": "CodeEntity", "title": rel,
                          "body": json.dumps({"kind": "module", "repo": repo_name, "file": rel,
                                              "language": info["language"]}),
                          "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal"})
        counts["module"] += 1
        imported = []
        for text in info["imports"]:
            targets = resolve(info["language"], text)
            imported += targets
            for target in targets or [text]:
                if target != rel:
                    edge(file_id, f"{repo_name}:{target}" if targets else target, "imports", f"import in {rel}")
        containers = {}
        for qual, d in info["defs"].items():
            node_id = f"{file_id}::{qual}"
            counts[d["kind"]] += 1
            node_rows.append({"id": node_id, "part": "private", "type": "CodeEntity", "title": qual.rsplit(".", 1)[-1],
                              "body": json.dumps({"kind": d["kind"], "repo": repo_name, "file": rel,
                                                  "signature": d["signature"], "doc": d["doc"], "facts": None}),
                              "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal"})
            containers[qual] = node_id
            def_index[f"{rel}::{qual}"] = node_id
            if not is_test_path(rel):
                name_index.setdefault(qual.rsplit(".", 1)[-1], []).append(node_id)
            parent = containers.get(qual.rsplit(".", 1)[0], file_id) if "." in qual else file_id
            edge(parent, node_id, "contains", f"defined in {rel}")
        infos.append((rel, info, containers, set(imported)))

    for rel, info, containers, imported in infos:
        for qual, found in info["calls"].items():
            node_id, d = containers[qual], info["defs"][qual]
            owner = qual.rsplit(".", 1)[0] if d["is_method"] else None
            selves = set(LANGUAGES[info["language"]]["self_names"]) | ({d["self"]} if d["self"] else set())
            for kind, base, name in found:
                target = containers.get(name) if kind == "name" else (
                    containers.get(f"{owner}.{name}") if owner and base in selves else None)
                targets = [target] if target else []
                if not targets:  # a definition of that name in a file this one imports
                    targets = [def_index[k] for k in (f"{r}::{name}" for r in imported) if k in def_index] or \
                              [v for r in imported for k, v in def_index.items()
                               if k.startswith(r + "::") and k.endswith("." + name)][:2]
                if not targets and name not in _GENERIC_NAMES and len(name) >= 5:
                    candidates = name_index.get(name, [])
                    targets = candidates if 1 <= len(candidates) <= 2 else []
                for t in targets:
                    if t and t != node_id:
                        edge(node_id, t, "calls", f"call in {rel}")

    if with_repo_node:
        node_rows.append({"id": f"repo:{repo_name}", "part": "private", "type": "CodeEntity", "title": repo_name,
                          "body": json.dumps({"kind": "repo", "repo": repo_name}),
                          "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal"})
        counts["repo"] = 1
    for rel, *_ in infos:
        edge(f"repo:{repo_name}", f"{repo_name}:{rel}", "contains", f"file in {repo_name}")

    from contextlib import nullcontext
    with lock or nullcontext():
        store.insert_nodes(node_rows)
        store.insert_edges(edge_rows)
    counts["edges"] = len(edge_rows)
    return counts
