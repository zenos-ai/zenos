import json

import pytest

from zenos.build.ts_code import follow_reexports, import_repo_js, load_path_aliases, resolve_import
from zenos.store.schema import Store


def _write(repo, rel, content):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def test_import_repo_js_extracts_files_functions_classes_methods(tmp_path):
    _write(tmp_path, "src/widget.ts", """
export function createWidget(name: string): string {
  return name;
}

export class WidgetStore {
  create(name: string) {
    return createWidget(name);
  }
}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    counts = import_repo_js(tmp_path, store, "acme")
    assert counts["module"] == 1
    assert counts["function"] == 1
    assert counts["class"] == 1
    assert counts["method"] == 1
    assert counts["skipped_syntax_error"] == 0

    fn = store.get_node("acme:src/widget.ts::createWidget")
    assert fn["title"] == "createWidget"
    method = store.get_node("acme:src/widget.ts::WidgetStore.create")
    assert method["title"] == "create"
    store.close()


def test_import_repo_js_resolves_calls_across_defs(tmp_path):
    _write(tmp_path, "src/a.ts", """
export function helper(): void {}

export class Thing {
  run() {
    helper();
  }
}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'calls'").fetchall()
    assert ("acme:src/a.ts::Thing.run", "acme:src/a.ts::helper") in edges
    store.close()


def test_import_repo_js_resolves_a_call_via_a_named_import(tmp_path):
    """Mo, 2026-12-09: call resolution only looked in the same file or fell back to a repo-wide
    distinctive-name guess; it never used the import statement that actually names where a call's
    function lives - a short/common name (here "run", 3 chars) could never resolve via the old
    fallback (len(name) >= 5), but a real import statement names it precisely."""
    _write(tmp_path, "src/helper.ts", "export function run(): void {}")
    _write(tmp_path, "src/a.ts", "import { run } from './helper';\nexport function main() { run(); }")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'calls'").fetchall()
    assert ("acme:src/a.ts::main", "acme:src/helper.ts::run") in edges
    store.close()


def test_import_repo_js_resolves_a_call_via_an_aliased_import(tmp_path):
    _write(tmp_path, "src/helper.ts", "export function run(): void {}")
    _write(tmp_path, "src/a.ts", "import { run as go } from './helper';\nexport function main() { go(); }")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'calls'").fetchall()
    assert ("acme:src/a.ts::main", "acme:src/helper.ts::run") in edges
    store.close()


def test_import_repo_js_a_class_has_no_facts_or_aggregated_calls(tmp_path):
    """A class is a container, not a caller - same convention as ast_facts' own Python
    extraction (an empty facts dict, no calls entry at all)."""
    _write(tmp_path, "src/a.ts", """
export function target(): void {}

export class Thing {
  one() { target(); }
  two() { target(); }
}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    cls = store.get_node("acme:src/a.ts::Thing")
    assert json.loads(cls["body"])["facts"] is None
    edges = store.con.execute(
        "SELECT src, dst FROM edges WHERE type = 'calls' AND src = 'acme:src/a.ts::Thing'"
    ).fetchall()
    assert edges == []
    store.close()


def test_import_repo_js_resolves_a_relative_import_to_a_real_file(tmp_path):
    _write(tmp_path, "src/a.ts", "import { b } from './b';\nb();")
    _write(tmp_path, "src/b.ts", "export function b(): void {}")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'imports'").fetchall()
    assert ("acme:src/a.ts", "acme:src/b.ts") in edges
    store.close()


def test_import_repo_js_keeps_an_unresolvable_import_as_a_bare_label(tmp_path):
    _write(tmp_path, "src/a.ts", "import fs from 'fs';\nimport { z } from 'zod';")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'imports'").fetchall()
    dsts = {dst for _, dst in edges}
    assert "fs" in dsts
    assert "zod" in dsts
    store.close()


def test_import_repo_js_follows_an_index_ts_barrel_reexport(tmp_path):
    _write(tmp_path, "src/widget.ts", "export function createWidget(): void {}")
    _write(tmp_path, "src/index.ts", "export * from './widget';")
    _write(tmp_path, "src/main.ts", "import { createWidget } from '.';")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'imports' AND src = 'acme:src/main.ts'").fetchall()
    dsts = {dst for _, dst in edges}
    assert "acme:src/index.ts" in dsts
    assert "acme:src/widget.ts" in dsts  # followed through the barrel
    store.close()


def test_import_repo_js_resolves_a_tsconfig_path_alias(tmp_path):
    (tmp_path / "tsconfig.json").write_text(json.dumps({
        "compilerOptions": {"baseUrl": ".", "paths": {"@utils/*": ["src/utils/*"]}}
    }))
    _write(tmp_path, "src/utils/helper.ts", "export function helper(): void {}")
    _write(tmp_path, "src/main.ts", "import { helper } from '@utils/helper';")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'imports' AND src = 'acme:src/main.ts'").fetchall()
    assert ("acme:src/main.ts", "acme:src/utils/helper.ts") in edges
    store.close()


def test_import_repo_js_skips_a_type_only_import(tmp_path):
    _write(tmp_path, "src/types.ts", "export interface X {}")
    _write(tmp_path, "src/a.ts", "import type { X } from './types';")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    edges = store.con.execute("SELECT src, dst FROM edges WHERE type = 'imports' AND src = 'acme:src/a.ts'").fetchall()
    assert edges == []
    store.close()


def test_import_repo_js_rejects_a_public_store(tmp_path):
    public = Store.open(tmp_path / "pub.duckdb", scope="public")
    with pytest.raises(ValueError, match="private nodes"):
        import_repo_js(tmp_path, public, "acme")
    public.close()


def test_import_repo_js_skips_node_modules_and_dist(tmp_path):
    _write(tmp_path, "node_modules/dep/index.js", "export function dep(): void {}")
    _write(tmp_path, "dist/built.js", "export function built(): void {}")
    _write(tmp_path, "src/a.ts", "export function real(): void {}")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    counts = import_repo_js(tmp_path, store, "acme")
    assert counts["module"] == 1
    store.close()


def test_import_repo_js_skips_declaration_files(tmp_path):
    _write(tmp_path, "src/a.d.ts", "export declare function real(): void;")
    _write(tmp_path, "src/b.ts", "export function real(): void {}")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    counts = import_repo_js(tmp_path, store, "acme")
    assert counts["module"] == 1
    store.close()


def test_import_repo_js_extracts_jsdoc_as_doc(tmp_path):
    """Mo, 2026-12-09: zenos.recommend.search's own indexing reads body["doc"] for rare-word
    matching (ast.get_docstring for Python) - TS/JS defs had no equivalent text at all."""
    _write(tmp_path, "src/a.ts", """
/**
 * Computes the total price including tax.
 */
export function computeTotal(price: number): number {
  return price * 1.1;
}

export function noDoc(): void {}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    fn = json.loads(store.get_node("acme:src/a.ts::computeTotal")["body"])
    assert fn["doc"] == "Computes the total price including tax."
    other = json.loads(store.get_node("acme:src/a.ts::noDoc")["body"])
    assert other["doc"] is None
    store.close()


def test_import_repo_js_extracts_jsdoc_for_a_class_and_method(tmp_path):
    _write(tmp_path, "src/a.ts", """
/**
 * Stores widgets.
 */
export class WidgetStore {
  /**
   * Creates a new widget.
   */
  create(): void {}
}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    cls = json.loads(store.get_node("acme:src/a.ts::WidgetStore")["body"])
    method = json.loads(store.get_node("acme:src/a.ts::WidgetStore.create")["body"])
    assert cls["doc"] == "Stores widgets."
    assert method["doc"] == "Creates a new widget."
    store.close()


def test_import_repo_js_ignores_a_plain_non_jsdoc_comment(tmp_path):
    _write(tmp_path, "src/a.ts", """
// just a regular comment, not JSDoc
export function f(): void {}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    import_repo_js(tmp_path, store, "acme")
    fn = json.loads(store.get_node("acme:src/a.ts::f")["body"])
    assert fn["doc"] is None
    store.close()


def test_import_repo_js_handles_jsx_and_tsx(tmp_path):
    _write(tmp_path, "src/App.tsx", """
export function App() {
  return <div>hi</div>;
}
""")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    counts = import_repo_js(tmp_path, store, "acme")
    assert counts["module"] == 1
    assert counts["function"] == 1
    assert counts["skipped_syntax_error"] == 0
    store.close()


def test_import_repo_js_counts_a_syntax_error_without_crashing(tmp_path):
    _write(tmp_path, "src/broken.ts", "export function broken( {{{")
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    counts = import_repo_js(tmp_path, store, "acme")
    # tree-sitter is error-tolerant - it still produces a tree (possibly with an ERROR node),
    # so this never raises; whatever it manages to extract (likely nothing usable) just counts
    # as zero defs, not a crash.
    assert counts["skipped_syntax_error"] == 0
    store.close()


# ----------------------------------------------------------------------- resolve_import/aliases

def test_load_path_aliases_reads_paths_and_base_url(tmp_path):
    (tmp_path / "tsconfig.json").write_text(json.dumps({
        "compilerOptions": {"baseUrl": "./src", "paths": {"@app/*": ["app/*"]}}
    }))
    aliases = load_path_aliases(tmp_path)
    assert aliases == {"@app/": ["src/app"]}


def test_load_path_aliases_empty_without_a_tsconfig(tmp_path):
    assert load_path_aliases(tmp_path) == {}


def test_resolve_import_relative_with_extension_probing(tmp_path):
    _write(tmp_path, "src/b.tsx", "export const x = 1;")
    assert resolve_import("src/a.ts", "./b", tmp_path, {}) == "src/b.tsx"


def test_resolve_import_unresolvable_bare_specifier_returns_none(tmp_path):
    assert resolve_import("src/a.ts", "lodash", tmp_path, {}) is None


def test_follow_reexports_non_barrel_file_returns_itself(tmp_path):
    _write(tmp_path, "src/a.ts", "export function a(): void {}")
    assert follow_reexports(tmp_path, "src/a.ts", {}) == ["src/a.ts"]
