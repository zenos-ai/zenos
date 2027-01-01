"""zenos.build.outline_text - the exact per-file text sent to Haiku for a file card (M2), ported
from Phase 13's prepare_cards.py:outline() so our own cost estimate and later card calls use the
same convention: docstring + classes (bases, methods) + functions (args), first docstring line
only, capped at OUTLINE_CAP characters.
"""
from __future__ import annotations

import ast
import re

OUTLINE_CAP = 1800


def _first_line(doc: str) -> str:
    return (doc or "").strip().split("\n", 1)[0][:160]


def file_outline(source: str, path: str) -> str:
    out = [path]
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        names = re.findall(r"^(?:class|def|async def)\s+\w+[^\n:]*", source, re.M)
        return "\n".join(out + ["(not parseable; signatures)"] + names)[:OUTLINE_CAP]
    doc = _first_line(ast.get_docstring(tree))
    if doc:
        out.append(f'"""{doc}"""')
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)[:80]
            line = f"class {node.name}({bases})"
            cdoc = _first_line(ast.get_docstring(node))
            if cdoc:
                line += f": {cdoc}"
            out.append(line)
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if methods:
                out.append("  methods: " + ", ".join(methods[:20]))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = ", ".join(a.arg for a in node.args.args)[:80]
            line = f"def {node.name}({args})"
            fdoc = _first_line(ast.get_docstring(node))
            if fdoc:
                line += f": {fdoc}"
            out.append(line)
    text = "\n".join(out)
    return text if len(text) <= OUTLINE_CAP else text[:OUTLINE_CAP] + "\n..."
