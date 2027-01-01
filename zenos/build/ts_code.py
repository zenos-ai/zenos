"""zenos.build.ts_code - M2 for TypeScript/JavaScript (step 5, Mo, 2026-12-08): files, classes,
functions, methods, imports and calls, structurally - tree-sitter, no model, same contract as
zenos.build.code.import_repo (same node/edge shape, same counts dict) so everything downstream
(M3 embeddings, M5 ranking, M8 attachment, zenos.store.zns) works unchanged on a mixed-language
repo.

Only the TypeScript and JavaScript grammars are installed (tree-sitter-typescript,
tree-sitter-javascript) - not tree-sitter-language-pack, which bundles dozens of languages this
product doesn't use yet. Generic across any TS/JS repo, same as import_repo is generic across any
Python one - nothing here names a company or a specific project.

Imports are resolved to real file ids where possible (unlike import_repo's own Python imports,
which stay bare module-name edges) - relative specifiers, tsconfig path aliases
(compilerOptions.paths + baseUrl, following one level of "extends"), and index.ts/index.tsx
barrel re-exports (export * from / export { x } from, followed a few levels deep). An
unresolvable specifier (a bare package name - "hono", "zod", a Node builtin) is kept as a plain
label edge, the same shape import_repo already uses for its own unresolved imports.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable, Optional, Union

from zenos.build.code import _GENERIC_NAMES, _SKIP_DIRS
from zenos.build.ts_facts import facts_of
from zenos.build.sources import source_filter
from zenos.store.schema import Store, now

PathLike = Union[str, Path]

EXTENSIONS = {".ts": "typescript", ".tsx": "tsx", ".mts": "typescript", ".cts": "typescript",
             ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript"}
_INDEX_NAMES = ("index.ts", "index.tsx", "index.js", "index.jsx")
_DEF_NODE_TYPES = {
    "function_declaration": "function", "generator_function_declaration": "function",
    "method_definition": "method", "class_declaration": "class",
}
_EXPORTED_FUNCTION_EXPR = {"arrow_function", "function_expression"}

_parsers: dict = {}


def _parser(language: str):
    if language not in _parsers:
        import tree_sitter_javascript as tsjs
        import tree_sitter_typescript as tsts
        from tree_sitter import Language, Parser

        lang_obj = {
            "typescript": tsts.language_typescript, "tsx": tsts.language_tsx,
            "javascript": tsjs.language,
        }[language]()
        _parsers[language] = Parser(Language(lang_obj))
    return _parsers[language]


def _is_test_rel(rel: str) -> bool:
    from zenos.work.git_changes import is_test_path

    return is_test_path(rel)


def _iter_ts_files(repo_root: Path) -> Iterable[Path]:
    wanted = source_filter(repo_root)
    for ext in EXTENSIONS:
        for path in sorted(repo_root.rglob(f"*{ext}")):
            parts = path.relative_to(repo_root).parts
            if any(p in _SKIP_DIRS for p in parts) or any(p.startswith(".") for p in parts[:-1]):
                continue
            if path.name.endswith(".d.ts") or not wanted(path):
                continue
            yield path


def _text(source: bytes, node) -> str:
    return source[node.start_byte:node.end_byte].decode("utf8", "replace")


def _child_text(source: bytes, node, field: str) -> Optional[str]:
    child = node.child_by_field_name(field)
    return _text(source, child) if child is not None else None


# --------------------------------------------------------------------------------- tsconfig paths

def load_path_aliases(repo_root: Path, tsconfig_name: str = "tsconfig.json") -> dict:
    """{alias_pattern_without_star: [target_prefixes_without_star]}, resolved relative to
    repo_root - compilerOptions.baseUrl + paths, following one level of "extends" (Mo,
    2026-12-08: enough for the common case of a base tsconfig the real one extends; a longer
    chain is not chased)."""
    path = repo_root / tsconfig_name
    if not path.is_file():
        return {}
    try:
        raw = re.sub(r"//.*", "", path.read_text())  # tsconfig.json commonly has // comments
        config = json.loads(raw)
    except (json.JSONDecodeError, OSError):
        return {}

    merged_opts = {}
    extends = config.get("extends")
    if isinstance(extends, str):
        merged_opts.update(load_path_aliases(repo_root, extends) and {} or {})
        base_path = repo_root / extends
        if base_path.is_file():
            try:
                base_raw = re.sub(r"//.*", "", base_path.read_text())
                base_config = json.loads(base_raw)
                merged_opts.update(base_config.get("compilerOptions") or {})
            except (json.JSONDecodeError, OSError):
                pass
    merged_opts.update(config.get("compilerOptions") or {})

    base_url = merged_opts.get("baseUrl") or "."
    paths = merged_opts.get("paths") or {}
    aliases = {}
    for pattern, targets in paths.items():
        key = pattern.rstrip("*")
        resolved_targets = [str(Path(base_url) / t.rstrip("*")) for t in targets if isinstance(t, str)]
        if resolved_targets:
            aliases[key] = resolved_targets
    return aliases


def _apply_alias(specifier: str, aliases: dict) -> Optional[str]:
    for pattern, targets in aliases.items():
        if specifier == pattern.rstrip("/") or specifier.startswith(pattern):
            rest = specifier[len(pattern):]
            return str(Path(targets[0]) / rest) if rest else targets[0]
    return None


def _probe_extensions(repo_root: Path, candidate: str) -> Optional[str]:
    """candidate (no extension, relative to repo_root) -> the real file's own relative path, by
    trying each known extension, then candidate/index.*."""
    base = repo_root / candidate
    for ext in EXTENSIONS:
        if (repo_root / f"{candidate}{ext}").is_file():
            return f"{candidate}{ext}"
    if base.is_dir():
        for name in _INDEX_NAMES:
            if (base / name).is_file():
                return str(Path(candidate) / name)
    return None


def resolve_import(from_rel: str, specifier: str, repo_root: Path, aliases: dict) -> Optional[str]:
    """specifier, as written in an import/require/export-from - the real file's own path
    relative to repo_root, or None if it isn't resolvable here (a bare package name, a Node
    builtin, or genuinely missing)."""
    if specifier.startswith("."):
        candidate = str((Path(from_rel).parent / specifier).as_posix())
        candidate = re.sub(r"/\./", "/", candidate)
        while "/../" in candidate:
            candidate = re.sub(r"[^/]+/\.\./", "", candidate, count=1)
    else:
        aliased = _apply_alias(specifier, aliases)
        if aliased is None:
            return None
        candidate = aliased
    for ext in EXTENSIONS:
        if candidate.endswith(ext) and (repo_root / candidate).is_file():
            return candidate
    return _probe_extensions(repo_root, candidate)


def _reexport_targets(source: bytes, tree) -> list:
    """Every "export ... from './x'" (export * from, export {a, b} from) in one file's own top
    level - the specifiers a barrel (index.ts) file re-exports from, so an import of the barrel
    can be followed through to what it actually re-exports."""
    targets = []
    for node in tree.root_node.children:
        if node.type != "export_statement":
            continue
        source_field = node.child_by_field_name("source")
        if source_field is not None:
            specifier = _text(source, source_field).strip("'\"")
            targets.append(specifier)
    return targets


def follow_reexports(repo_root: Path, rel: str, aliases: dict, depth: int = 0) -> list:
    """rel (already resolved to a real file) -> [rel] plus, if rel is itself a barrel re-
    exporting other local files, those files' own rel paths too (a few levels deep, Mo,
    2026-12-08 - "index.ts re-exports")."""
    if depth > 4:
        return [rel]
    path = repo_root / rel
    if path.name not in _INDEX_NAMES or not path.is_file():
        return [rel]
    try:
        source = path.read_bytes()
    except OSError:
        return [rel]
    ext = path.suffix
    language = "tsx" if ext == ".tsx" else EXTENSIONS.get(ext, "typescript")
    tree = _parser(language).parse(source)
    out = [rel]
    for specifier in _reexport_targets(source, tree):
        target = resolve_import(rel, specifier, repo_root, aliases)
        if target and target != rel:
            out.extend(follow_reexports(repo_root, target, aliases, depth + 1))
    return out


# -------------------------------------------------------------------------------- file extraction

def _imports_of(source: bytes, tree) -> list:
    """[(specifier, is_type_only), ...] - every import_statement's own source string, plus bare
    `require("...")` calls (CommonJS)."""
    out = []
    for node in tree.root_node.children:
        if node.type == "import_statement":
            source_field = node.child_by_field_name("source")
            if source_field is not None:
                is_type_only = any(c.type == "type" for c in node.children)
                out.append((_text(source, source_field).strip("'\""), is_type_only))
        elif node.type == "export_statement":
            source_field = node.child_by_field_name("source")
            if source_field is not None:
                out.append((_text(source, source_field).strip("'\""), False))

    def walk_requires(node):
        if node.type == "call_expression":
            func = node.child_by_field_name("function")
            if func is not None and func.type == "identifier" and _text(source, func) == "require":
                args = node.child_by_field_name("arguments")
                if args is not None and args.named_child_count >= 1:
                    first = args.named_children[0]
                    if first.type == "string":
                        out.append((_text(source, first).strip("'\""), False))
        for child in node.children:
            walk_requires(child)

    walk_requires(tree.root_node)
    return out


def _named_imports_of(source: bytes, tree) -> dict:
    """local binding name -> (specifier, exported_name) for every named/default import at the
    top level - Mo, 2026-12-09, found free-analyzing TS recall: import_repo_js's own call
    resolution only ever looked inside the SAME file's own defs, or fell back to a repo-wide
    "distinctive bare name, 1-2 candidates" guess; it never used the import statement actually
    naming where a call's own function lives, unlike import_repo's own Python aliases_by_module/
    resolve_dotted. exported_name is None for a default import (import Foo from './foo') since
    the target file's own export may use a different declared name - the call-resolution side
    falls back to matching by the local name there too."""
    out = {}
    for node in tree.root_node.children:
        if node.type != "import_statement":
            continue
        source_field = node.child_by_field_name("source")
        if source_field is None or any(c.type == "type" for c in node.children):
            continue
        specifier = _text(source, source_field).strip("'\"")
        clause = node.child_by_field_name("import")
        if clause is None:
            for child in node.children:
                if child.type == "import_clause":
                    clause = child
                    break
        if clause is None:
            continue
        for child in clause.children:
            if child.type == "identifier":
                out[_text(source, child)] = (specifier, None)
            elif child.type == "named_imports":
                for spec in child.named_children:
                    if spec.type != "import_specifier":
                        continue
                    name_node = spec.child_by_field_name("name")
                    alias_node = spec.child_by_field_name("alias")
                    if name_node is None:
                        continue
                    exported_name = _text(source, name_node)
                    local_name = _text(source, alias_node) if alias_node is not None else exported_name
                    out[local_name] = (specifier, exported_name)
    return out


def _definitions_of(source: bytes, tree) -> dict:
    """qual (dotted, "Class.method" for a method) -> {"kind", "signature", "doc", "facts",
    "is_method"} - functions, generator functions, classes and their methods. Arrow functions/
    function expressions assigned to a top-level const (export const x = () => ...) count as
    functions too, same as orggraph's own extract_treesitter.py treats them."""
    defs = {}

    def jsdoc(node):
        """The /** ... */ comment immediately before node, or before node's own enclosing
        export_statement (an exported def's comment precedes the "export" keyword, not the def
        itself) - Mo, 2026-12-09, found free-analyzing TS recall: zenos.recommend.search's own
        indexing already reads body["doc"] for rare-word matching (ast.get_docstring, for
        Python); TS/JS defs had no equivalent text source at all, only a bare signature line."""
        target = node
        if target.parent is not None and target.parent.type == "export_statement":
            target = target.parent
        parent = target.parent
        if parent is None:
            return None
        siblings = parent.children
        idx = next((i for i, c in enumerate(siblings) if c.id == target.id), None)
        if not idx:
            return None
        prev = siblings[idx - 1]
        if prev.type != "comment":
            return None
        text = _text(source, prev)
        if not text.startswith("/**"):
            return None
        lines = [line.strip().lstrip("*").strip() for line in text.strip("/").strip("*").splitlines()]
        doc = " ".join(line for line in lines if line and not line.startswith("@"))
        return doc[:300] or None

    def walk(node, prefix, in_class):
        kind = _DEF_NODE_TYPES.get(node.type)
        child_prefix, child_in_class = prefix, in_class
        if kind:
            name_node = node.child_by_field_name("name")
            name = _text(source, name_node) if name_node is not None else None
            if name:
                if kind == "function" and in_class:
                    kind = "method"
                qual = prefix + name
                first_line = _text(source, node).split("\n", 1)[0].strip()[:160]
                # A class's own "facts" stays empty, same as ast_facts.extract_defs's own
                # convention - only a function/method body's calls/throws/etc are real facts
                # about what it does; a class is just a container.
                facts = None if kind == "class" else (facts_of(source, node) or None)
                defs[qual] = {"kind": kind, "signature": first_line, "doc": jsdoc(node),
                             "facts": facts, "is_method": kind == "method"}
                child_prefix, child_in_class = qual + ".", kind == "class"
        elif node.type == "variable_declarator" and not in_class:
            value = node.child_by_field_name("value")
            name_node = node.child_by_field_name("name")
            if value is not None and value.type in _EXPORTED_FUNCTION_EXPR and name_node is not None:
                name = _text(source, name_node)
                qual = prefix + name
                first_line = _text(source, node).split("\n", 1)[0].strip()[:160]
                defs[qual] = {"kind": "function", "signature": first_line, "doc": jsdoc(node),
                             "facts": facts_of(source, value) or None, "is_method": False}
        for child in node.children:
            walk(child, child_prefix, child_in_class)

    walk(tree.root_node, "", False)
    return defs


def _calls_of(source: bytes, node) -> list:
    """[(kind, base, name), ...] under node - "name" for a bare call, "attr" for obj.method() -
    the same shape zenos.build.ast_facts' own calls extraction (inside code.py) produces, so
    import_repo's own resolution logic patterns could be reused if this is ever merged with it."""
    out = []

    def walk(n):
        if n.type == "call_expression":
            func = n.child_by_field_name("function")
            if func is not None:
                if func.type == "identifier":
                    out.append(("name", None, _text(source, func)))
                elif func.type == "member_expression":
                    obj = func.child_by_field_name("object")
                    prop = func.child_by_field_name("property")
                    if obj is not None and prop is not None:
                        out.append(("attr", _text(source, obj)[:40], _text(source, prop)))
        for child in n.children:
            walk(child)

    walk(node)
    return out


def extract_file(path: Path, repo_root: Path) -> dict:
    """{"imports": [(specifier, is_type_only), ...], "defs": {qual: {...}}, "calls": {qual: [...]}}"""
    ext = path.suffix
    language = "tsx" if ext == ".tsx" else EXTENSIONS.get(ext, "typescript")
    source = path.read_bytes()
    tree = _parser(language).parse(source)
    defs = _definitions_of(source, tree)
    calls = {}

    def find_def_node(node, prefix, in_class, target_qual):
        kind = _DEF_NODE_TYPES.get(node.type)
        child_prefix, child_in_class = prefix, in_class
        matched = None
        if kind:
            name_node = node.child_by_field_name("name")
            name = _text(source, name_node) if name_node is not None else None
            if name:
                qual = prefix + name
                if qual == target_qual:
                    matched = node
                child_prefix, child_in_class = qual + ".", kind == "class"
        for child in node.children:
            found = find_def_node(child, child_prefix, child_in_class, target_qual)
            if found is not None:
                return found
        return matched

    for qual, info in defs.items():
        if info["kind"] == "class":
            continue  # a class is a container, not a caller - same as ast_facts' own convention
        def_node = find_def_node(tree.root_node, "", False, qual)
        if def_node is not None:
            body = def_node.child_by_field_name("body")
            calls[qual] = _calls_of(source, body if body is not None else def_node)
    return {"imports": _imports_of(source, tree), "named_imports": _named_imports_of(source, tree),
           "defs": defs, "calls": calls}


# ------------------------------------------------------------------------------------- the import

def import_repo_js(repo_root: PathLike, store: Store, repo_name: str, lock=None, with_repo_node: bool = True) -> dict:
    """Imports every .ts/.tsx/.js/.jsx file under repo_root into store (scope='private') - the
    same contract as zenos.build.code.import_repo (node/edge shape, counts dict), for TypeScript/
    JavaScript instead of Python. lock: see import_repo's own docstring."""
    if store.scope != "private":
        raise ValueError("import_repo_js writes private nodes; open the store with scope='private'")
    repo_root = Path(repo_root)
    ts = now()
    node_rows, edge_rows = [], []
    counts = {"module": 0, "class": 0, "function": 0, "method": 0, "skipped_syntax_error": 0}
    aliases = load_path_aliases(repo_root)

    def_index = {}      # file_rel::qual -> node id
    name_index = {}     # bare name -> [node id, ...], non-test only
    files_info = []     # (file_id, rel, defs, containers, calls, import_map)

    for path in _iter_ts_files(repo_root):
        rel = str(path.relative_to(repo_root))
        try:
            extracted = extract_file(path, repo_root)
        except Exception:
            counts["skipped_syntax_error"] += 1
            continue

        file_id = f"{repo_name}:{rel}"
        is_test = _is_test_rel(rel)
        node_rows.append({
            "id": file_id, "part": "private", "type": "CodeEntity", "title": rel,
            "body": json.dumps({"kind": "module", "repo": repo_name, "file": rel, "language": "ts/js"}),
            "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
        })
        counts["module"] += 1

        resolved_specifiers = {}  # specifier -> [target file rel, ...] (after barrels), this file only
        for specifier, is_type_only in extracted["imports"]:
            if is_type_only:
                continue
            resolved_rel = resolve_import(rel, specifier, repo_root, aliases)
            targets = follow_reexports(repo_root, resolved_rel, aliases) if resolved_rel else [specifier]
            if resolved_rel:
                resolved_specifiers[specifier] = targets
            for target in targets:
                dst = f"{repo_name}:{target}" if resolved_rel else target
                edge_rows.append({
                    "src": file_id, "dst": dst, "type": "imports",
                    "why": f"import in {rel}", "source": f"build:{repo_name}", "created_at": ts,
                })
        import_map = {}  # local call name -> [(target file rel, exported_name), ...]
        for local_name, (specifier, exported_name) in extracted["named_imports"].items():
            for target_rel in resolved_specifiers.get(specifier, []):
                import_map.setdefault(local_name, []).append((target_rel, exported_name or local_name))

        containers = {}
        for qual, info in extracted["defs"].items():
            node_id = f"{file_id}::{qual}"
            counts[info["kind"]] += 1
            node_rows.append({
                "id": node_id, "part": "private", "type": "CodeEntity", "title": qual.rsplit(".", 1)[-1],
                "body": json.dumps({"kind": info["kind"], "repo": repo_name, "file": rel,
                                    "signature": info["signature"], "doc": info.get("doc"),
                                    "facts": info["facts"]}),
                "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
            })
            containers[qual] = node_id
            def_index[f"{rel}::{qual}"] = node_id
            if not is_test:
                name_index.setdefault(qual.rsplit(".", 1)[-1], []).append(node_id)
            parts = qual.split(".")
            parent = file_id if len(parts) == 1 else containers.get(".".join(parts[:-1]), file_id)
            edge_rows.append({
                "src": parent, "dst": node_id, "type": "contains",
                "why": f"defined in {rel}", "source": f"build:{repo_name}", "created_at": ts,
            })
        files_info.append((file_id, rel, extracted["defs"], containers, extracted["calls"], import_map))

    for file_id, rel, defs, containers, calls_by_qual, import_map in files_info:
        for qual in defs:
            node_id = containers[qual]
            class_name = qual.rsplit(".", 1)[0] if defs[qual]["is_method"] else None
            for kind, base, name in calls_by_qual.get(qual) or []:
                target = None
                if kind == "name":
                    target = containers.get(name)
                elif kind == "attr" and base in ("this",) and class_name:
                    target = containers.get(f"{class_name}.{name}")
                targets = [target] if target else []
                if not targets and kind == "name" and name in import_map:
                    targets = [def_index[f"{target_rel}::{exported_name}"]
                              for target_rel, exported_name in import_map[name]
                              if f"{target_rel}::{exported_name}" in def_index]
                if not targets and name not in _GENERIC_NAMES and len(name) >= 5:
                    candidates = name_index.get(name, [])
                    if 1 <= len(candidates) <= 2:
                        targets = candidates
                for target in targets:
                    if not target or target == node_id:
                        continue
                    edge_rows.append({
                        "src": node_id, "dst": target, "type": "calls",
                        "why": f"call in {rel}", "source": f"build:{repo_name}", "created_at": ts,
                    })

    repo_id = f"repo:{repo_name}"
    if with_repo_node:
        node_rows.append({
            "id": repo_id, "part": "private", "type": "CodeEntity", "title": repo_name,
            "body": json.dumps({"kind": "repo", "repo": repo_name}),
            "source": f"build:{repo_name}", "created_at": ts, "visibility": "normal",
        })
    for file_id, *_ in files_info:
        edge_rows.append({
            "src": repo_id, "dst": file_id, "type": "contains",
            "why": f"file in {repo_name}", "source": f"build:{repo_name}", "created_at": ts,
        })
    counts["repo"] = 1 if with_repo_node else 0

    from contextlib import nullcontext
    with lock or nullcontext():
        store.insert_nodes(node_rows)
        store.insert_edges(edge_rows)
    counts["edges"] = len(edge_rows)
    return counts
