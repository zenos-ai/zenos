"""zenos.build.ast_facts - what a function does, from its code: effects, errors, checks,
settings, return shape. No model needed (M2: "Code without a model (AST, tree-sitter)").

Ported from orggraph 0.2.0's extract_python.py, trimmed to
what M3's embedding fallback needs: per-qualname signature, docstring and facts. Generic Python
AST analysis - no company or repo specific logic.
"""
from __future__ import annotations

import ast
import re

EFFECT_VERBS = ("create", "update", "delete", "remove", "patch", "put", "post", "save", "write", "send", "insert",
                "upsert", "flush", "purge", "commit", "set_", "add_", "register", "notify", "emit", "publish", "upload")
CHECK_WORDS = ("permission", "authoriz", "authenticat", "check", "validate", "verify", "allowed", "forbidden")
_ROUTE_RE = re.compile(r"^/[\w{}:<>.\-/]*$")


def _signature(node) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:  # pragma: no cover
        args = "..."
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    returns = ""
    if node.returns is not None:
        try:
            returns = " -> " + ast.unparse(node.returns)
        except Exception:  # pragma: no cover
            pass
    text = "{}{}({}){}".format(prefix, node.name, args, returns)
    return text if len(text) <= 160 else text[:157] + "..."


def _unique(items, limit=8):
    out = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out[:limit]


def facts_of(node) -> dict:
    """node: an ast.FunctionDef/AsyncFunctionDef. Returns only the non-empty keys among
    effects/raises/checks/settings/returns."""
    effects, raises, checks, settings, returns = [], [], [], [], []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            base = ""
            if isinstance(func, ast.Attribute):
                try:
                    base = ast.unparse(func.value)[:40]
                except Exception:  # pragma: no cover
                    base = ""
            low = name.lower()
            if low.startswith(EFFECT_VERBS):
                effects.append("{}.{}".format(base, name) if base else name)
            if any(w in low for w in CHECK_WORDS):
                checks.append(name)
            if low in ("get", "setdefault") and "setting" in base.lower() and sub.args and \
                    isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str):
                settings.append(sub.args[0].value)
        elif isinstance(sub, ast.Raise) and sub.exc is not None:
            target = sub.exc.func if isinstance(sub.exc, ast.Call) else sub.exc
            try:
                raises.append(ast.unparse(target)[:60])
            except Exception:  # pragma: no cover
                pass
        elif isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant) and isinstance(sub.slice.value, str):
            try:
                if "setting" in ast.unparse(sub.value).lower():
                    settings.append(sub.slice.value)
            except Exception:  # pragma: no cover
                pass
        elif isinstance(sub, ast.Return) and sub.value is not None:
            value = sub.value
            if isinstance(value, ast.Dict):
                keys = [k.value for k in value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                returns.append("{" + ", ".join(keys[:6]) + "}")
            elif isinstance(value, ast.Call):
                try:
                    returns.append(ast.unparse(value.func)[:40] + "(...)")
                except Exception:  # pragma: no cover
                    pass

    out = {"effects": _unique(effects), "raises": _unique(raises, 6), "checks": _unique(checks, 6),
           "settings": _unique(settings, 8), "returns": _unique(returns, 3)}
    return {k: v for k, v in out.items() if v}


def literals_of(node) -> list:
    """String constants that look like URL paths/endpoints ("/...") anywhere under node - just
    the string shape, no framework-specific decorator parsing (Flask, Django, DRF, custom
    routers all pass endpoints as plain string literals somewhere in or near the function)."""
    out = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and len(sub.value) > 1 \
                and _ROUTE_RE.match(sub.value):
            if sub.value not in out:
                out.append(sub.value)
    return out[:12]


def calls_of(node) -> list:
    """[("name", None, called_name), ("attr", base_name, called_attr)] for every call directly
    inside node - just enough (direct Name() calls, and base.attr() where base is itself a bare
    name) to resolve same-file and import-alias cross-file calls in zenos.build.code; no self/cls
    or inheritance resolution here, that needs the repo-wide def index code.py builds."""
    out = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            if isinstance(func, ast.Name):
                out.append(("name", None, func.id))
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                out.append(("attr", func.value.id, func.attr))
    return out


def import_aliases(source: str, module_dotted: str, is_package: bool) -> dict:
    """{local_alias: dotted_target} for every import in source, resolving relative imports
    ("from . import x", "from ..pkg import y") against the module's own dotted path - the alias
    table zenos.build.code resolves cross-file calls through."""
    tree = ast.parse(source)
    package = module_dotted if is_package else module_dotted.rsplit(".", 1)[0] if "." in module_dotted else ""
    aliases = {}
    for sub in ast.walk(tree):
        if isinstance(sub, ast.Import):
            for alias in sub.names:
                aliases[(alias.asname or alias.name).split(".")[0]] = alias.name
        elif isinstance(sub, ast.ImportFrom):
            if sub.level == 0:
                base = sub.module or ""
            else:
                parts = package.split(".") if package else []
                if sub.level > 1:
                    parts = parts[: len(parts) - (sub.level - 1)]
                base = ".".join(parts + ([sub.module] if sub.module else []))
            for alias in sub.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                aliases[local] = f"{base}.{alias.name}" if base else alias.name
    return aliases


def extract_defs(source: str) -> dict:
    """{qualname: {"signature": str, "summary": str, "facts": dict}} for every function, method
    and class in source. qualname matches the dotted "Class.method" convention cg_nodes.id uses
    after its "file::" prefix."""
    tree = ast.parse(source)
    out = {}

    def visit(body, prefix, class_name=None):
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = prefix + stmt.name
                out[qual] = {
                    "signature": _signature(stmt),
                    "summary": ast.get_docstring(stmt) or "",
                    "facts": facts_of(stmt),
                    "is_method": class_name is not None,
                    "literals": literals_of(stmt),
                    "calls": calls_of(stmt),
                }
                visit(stmt.body, qual + ".", class_name=None)
            elif isinstance(stmt, ast.ClassDef):
                qual = prefix + stmt.name
                bases = []
                for base in stmt.bases:
                    try:
                        bases.append(ast.unparse(base))
                    except Exception:  # pragma: no cover
                        pass
                out[qual] = {
                    "signature": "class {}({})".format(stmt.name, ", ".join(bases))[:160],
                    "summary": ast.get_docstring(stmt) or "",
                    "facts": {},
                    "literals": literals_of(stmt),
                }
                visit(stmt.body, qual + ".", class_name=stmt.name)

    visit(tree.body, "")
    return out


def extract_module(source: str) -> dict:
    """{"summary": module docstring, "imports": [dotted_name, ...], "literals": [...]} for the
    module as a whole - the file-level counterpart to extract_defs's per-definition entries."""
    tree = ast.parse(source)
    imports = []
    for sub in ast.walk(tree):
        if isinstance(sub, ast.Import):
            imports += [alias.name for alias in sub.names]
        elif isinstance(sub, ast.ImportFrom) and sub.module:
            imports += [f"{sub.module}.{alias.name}" for alias in sub.names if alias.name != "*"]
    return {"summary": ast.get_docstring(tree) or "", "imports": _unique(imports, 40),
            "literals": literals_of(tree)}
