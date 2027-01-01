"""zenos.build.ts_facts - what a TypeScript/JavaScript function does, from its code (step 5,
Mo, 2026-12-08): "start with fs writes/deletes, throw, zod/joi validation, common DB create/
delete calls" - no model needed, tree-sitter only. Same output shape as zenos.build.ast_facts.
facts_of (effects/raises/checks, only non-empty keys) so haiku_cards/embed.py's own
_facts_text() reads a TS fact dict exactly the way it already reads a Python one - unchanged.
"""
from __future__ import annotations

from zenos.build.ast_facts import EFFECT_VERBS

FS_EFFECT_CALLS = {
    "writeFile", "writeFileSync", "appendFile", "appendFileSync", "unlink", "unlinkSync", "rm",
    "rmSync", "rmdir", "rmdirSync", "mkdir", "mkdirSync", "rename", "renameSync", "truncate",
    "truncateSync", "copyFile", "copyFileSync",
}
VALIDATION_CALLS = {"parse", "safeParse", "parseAsync", "safeParseAsync", "validate",
                   "validateAsync", "attempt", "assert"}


def _unique(items, limit=8):
    out = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out[:limit]


def _callee(source: bytes, node):
    """node: a call_expression. ("name", None, bare_name) or ("attr", base_text, prop_name)."""
    func = node.child_by_field_name("function")
    if func is None:
        return None
    if func.type == "identifier":
        return "name", None, source[func.start_byte:func.end_byte].decode("utf8", "replace")
    if func.type == "member_expression":
        obj, prop = func.child_by_field_name("object"), func.child_by_field_name("property")
        if obj is not None and prop is not None:
            return ("attr", source[obj.start_byte:obj.end_byte].decode("utf8", "replace")[:40],
                   source[prop.start_byte:prop.end_byte].decode("utf8", "replace"))
    return None


def facts_of(source: bytes, node) -> dict:
    """node: a function/method/arrow-function body's AST node (or the def node itself). Returns
    only the non-empty keys among effects/raises/checks - same convention as ast_facts.facts_of,
    "settings"/"returns" left out for this first TS/JS pass (not asked for yet)."""
    effects, raises, checks = [], [], []

    def walk(n):
        if n.type == "call_expression":
            callee = _callee(source, n)
            if callee:
                kind, base, name = callee
                low = name.lower()
                label = f"{base}.{name}" if base else name
                if name in FS_EFFECT_CALLS or low.startswith(EFFECT_VERBS):
                    effects.append(label)
                if name in VALIDATION_CALLS:
                    checks.append(label)
        elif n.type == "throw_statement":
            arg = n.named_children[0] if n.named_children else None
            if arg is not None:
                text = source[arg.start_byte:arg.end_byte].decode("utf8", "replace")
                raises.append(text[:60])
        for child in n.children:
            walk(child)

    walk(node)
    out = {"effects": _unique(effects), "raises": _unique(raises, 6), "checks": _unique(checks, 6)}
    return {k: v for k, v in out.items() if v}
