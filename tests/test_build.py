import json
import textwrap

from zenos.build.ast_facts import extract_defs, extract_module
from zenos.build.code import import_repo
from zenos.build.docs import split_sections
from zenos.store.schema import Store


def _write(tmp_path, rel, content):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


# ---------------------------------------------------------------- ast_facts.extract_module
def test_extract_module_summary_and_imports():
    info = extract_module('"""a module."""\nimport os\nfrom collections import Counter\n')
    assert info["summary"] == "a module."
    assert "os" in info["imports"]
    assert "collections.Counter" in info["imports"]


# ---------------------------------------------------------------- ast_facts.extract_defs is_method
def test_extract_defs_marks_methods_vs_functions():
    defs = extract_defs(textwrap.dedent('''
        def top_level():
            pass

        class Foo:
            def method(self):
                pass
    '''))
    assert defs["top_level"]["is_method"] is False
    assert defs["Foo.method"]["is_method"] is True


# ---------------------------------------------------------------- build.code.import_repo
def test_import_repo_builds_module_and_def_nodes_with_contains_edges(tmp_path):
    _write(tmp_path, "pkg/__init__.py", '"""pkg."""\n')
    _write(tmp_path, "pkg/mod.py", '''
        """does a thing."""
        import os

        def helper():
            """a helper."""
            return os.getcwd()

        class Widget:
            """a widget."""
            def render(self):
                """renders it."""
                pass
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        counts = import_repo(tmp_path, store, repo_name="acme")
        assert counts["module"] == 2
        assert counts["function"] == 1
        assert counts["class"] == 1
        assert counts["method"] == 1
        assert counts["skipped_syntax_error"] == 0

        mod_body = json.loads(store.con.execute(
            "SELECT body FROM nodes WHERE id = 'acme:pkg/mod.py'"
        ).fetchall()[0][0])
        assert mod_body["doc"] == "does a thing."

        helper_id = "acme:pkg/mod.py::helper"
        contains = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='contains' AND src='acme:pkg/mod.py' AND dst=?",
            [helper_id],
        ).fetchall()[0][0]
        assert contains == 1

        render_id = "acme:pkg/mod.py::Widget.render"
        widget_id = "acme:pkg/mod.py::Widget"
        contains_method = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='contains' AND src=? AND dst=?",
            [widget_id, render_id],
        ).fetchall()[0][0]
        assert contains_method == 1

        n_imports = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='imports' AND src='acme:pkg/mod.py'"
        ).fetchall()[0][0]
        assert n_imports == 1


def test_import_repo_skips_migrations_and_vendored_dirs(tmp_path):
    _write(tmp_path, "app/migrations/0001_initial.py", "def upgrade():\n    pass\n")
    _write(tmp_path, ".tox/env/lib/thing.py", "def f():\n    pass\n")
    _write(tmp_path, "app/real.py", "def real():\n    pass\n")
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        counts = import_repo(tmp_path, store, repo_name="acme")
        assert counts["module"] == 1  # only app/real.py


def test_import_repo_counts_syntax_errors_without_crashing(tmp_path):
    _write(tmp_path, "bad.py", "def f(:\n")
    _write(tmp_path, "good.py", "def g():\n    pass\n")
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        counts = import_repo(tmp_path, store, repo_name="acme")
        assert counts["skipped_syntax_error"] == 1
        assert counts["module"] == 1


# ---------------------------------------------------------------- build.code.import_repo: calls edges
def test_import_repo_resolves_same_file_call_by_bare_name(tmp_path):
    _write(tmp_path, "pkg/mod.py", '''
        def helper():
            return 1

        def caller():
            return helper()
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        import_repo(tmp_path, store, repo_name="acme")
        n = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='calls' AND src='acme:pkg/mod.py::caller' "
            "AND dst='acme:pkg/mod.py::helper'"
        ).fetchall()[0][0]
    assert n == 1


def test_import_repo_resolves_self_call_within_same_class(tmp_path):
    _write(tmp_path, "pkg/mod.py", '''
        class Widget:
            def helper(self):
                return 1

            def render(self):
                return self.helper()
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        import_repo(tmp_path, store, repo_name="acme")
        n = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='calls' AND src='acme:pkg/mod.py::Widget.render' "
            "AND dst='acme:pkg/mod.py::Widget.helper'"
        ).fetchall()[0][0]
    assert n == 1


def test_import_repo_resolves_cross_file_call_through_import_alias_and_reexport(tmp_path):
    """cli.py imports Client from the package's own __init__, which itself re-exports it from
    client.py - the call must follow that re-export, not just the first alias hop."""
    _write(tmp_path, "pkg/__init__.py", "from .client import Client\n")
    _write(tmp_path, "pkg/client.py", '''
        class Client:
            def connect(self):
                pass
    ''')
    _write(tmp_path, "pkg/cli.py", '''
        from . import Client

        def make():
            return Client()
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        import_repo(tmp_path, store, repo_name="acme")
        n = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='calls' AND src='acme:pkg/cli.py::make' "
            "AND dst='acme:pkg/client.py::Client'"
        ).fetchall()[0][0]
    assert n == 1


def test_import_repo_resolves_rare_attribute_name_with_no_resolvable_base(tmp_path):
    """user.py calls client.freeze_collection() where "client" is a plain local variable (not an
    import, not self/cls) - should still resolve, since "freeze_collection" is distinctive enough
    to name only one thing in the repo (orggraph's own fallback)."""
    _write(tmp_path, "pkg/client.py", '''
        class Client:
            def freeze_collection(self):
                pass
    ''')
    _write(tmp_path, "pkg/user.py", '''
        def use(client):
            return client.freeze_collection()
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        import_repo(tmp_path, store, repo_name="acme")
        n = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='calls' AND src='acme:pkg/user.py::use' "
            "AND dst='acme:pkg/client.py::Client.freeze_collection'"
        ).fetchall()[0][0]
    assert n == 1


def test_import_repo_does_not_resolve_generic_attribute_names(tmp_path):
    """"get" is in _GENERIC_NAMES - too common to mean just one thing, even if it happens to be
    distinctive in this tiny fixture; must not create a calls edge for it."""
    _write(tmp_path, "pkg/client.py", '''
        class Client:
            def get(self):
                pass
    ''')
    _write(tmp_path, "pkg/user.py", '''
        def use(client):
            return client.get()
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        import_repo(tmp_path, store, repo_name="acme")
        n = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='calls' AND src='acme:pkg/user.py::use'"
        ).fetchall()[0][0]
    assert n == 0


# ---------------------------------------------------------------- build.code: src/ layout package roots
def test_module_dotted_strips_a_src_layout_wrapper_for_import_alias_resolution(tmp_path):
    """A repo that keeps its code under src/ (no src/__init__.py) must resolve dotted import
    names as if src/ were not there - that's what real Python import statements mean. If
    _module_dotted mistakenly kept "src" in the dotted path, this cross-file call would not
    resolve at all."""
    _write(tmp_path, "src/pkg/__init__.py", "")
    _write(tmp_path, "src/pkg/mod.py", '''
        from . import helper

        def use():
            return helper.go()
    ''')
    _write(tmp_path, "src/pkg/helper.py", '''
        def go():
            return 1
    ''')
    with Store.open(tmp_path / "s.duckdb", scope="private") as store:
        import_repo(tmp_path, store, repo_name="acme")
        n = store.con.execute(
            "SELECT count(*) FROM edges WHERE type='calls' AND src='acme:src/pkg/mod.py::use' "
            "AND dst='acme:src/pkg/helper.py::go'"
        ).fetchall()[0][0]
    assert n == 1


# ---------------------------------------------------------------- build.docs.split_sections
def test_split_sections_markdown():
    text = "# Title\n\nintro text\n\n## Sub\n\nsub body\n"
    sections = split_sections(text, filename="x.md")
    assert [s["title"] for s in sections] == ["Title", "Sub"]
    assert sections[0]["body"] == "intro text"
    assert sections[1]["body"] == "sub body"


def test_split_sections_rst():
    text = "Title\n=====\n\nintro\n\nSub\n---\n\nbody\n"
    sections = split_sections(text, filename="x.rst")
    assert [s["title"] for s in sections] == ["Title", "Sub"]
    assert sections[0]["body"] == "intro"
    assert sections[1]["body"] == "body"


def test_split_sections_falls_back_to_whole_file_when_no_headers():
    text = "just some plain text\nwith no headers at all\n"
    sections = split_sections(text, filename="plain.txt")
    assert len(sections) == 1
    assert sections[0]["title"] == "plain.txt"
    assert "just some plain text" in sections[0]["body"]
