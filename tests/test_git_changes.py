import subprocess
import textwrap

from zenos.work.git_changes import (
    changes_since, developer, diff_text, head_commit, is_test_path, sibling_test_candidates,
)


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(tmp_path, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev One")
    return repo


def _write(repo, rel, content):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    return path


def test_is_test_path():
    assert is_test_path("tests/test_foo.py")
    assert is_test_path("pkg/test_bar.py")
    assert is_test_path("pkg/bar_test.py")
    assert not is_test_path("pkg/bar.py")


def test_is_test_path_ts_js_conventions():
    assert is_test_path("src/widget.test.ts")
    assert is_test_path("src/widget.test.tsx")
    assert is_test_path("src/widget.spec.js")
    assert is_test_path("src/widget.spec.jsx")
    assert is_test_path("src/__tests__/widget.ts")
    assert not is_test_path("src/widget.ts")
    assert not is_test_path("src/widget.testing.ts")


def test_sibling_test_candidates_covers_ts_js_conventions():
    candidates = sibling_test_candidates("src/widget.ts")
    assert "src/widget.test.ts" in candidates
    assert "src/widget.spec.ts" in candidates
    assert "src/__tests__/widget.ts" in candidates


def test_sibling_test_candidates_crosses_extensions_within_the_same_family():
    """Mo, 2026-12-10: a plain .ts source file's own test is often .test.tsx (JSX needed only
    for the test) - the original version only ever tried the source file's own exact extension,
    missing src/helper/streaming/sse.ts -> sse.test.tsx on the real Hono benchmark twice."""
    ts_candidates = sibling_test_candidates("src/helper/streaming/sse.ts")
    assert "src/helper/streaming/sse.test.tsx" in ts_candidates
    assert "src/helper/streaming/sse.test.ts" in ts_candidates

    js_candidates = sibling_test_candidates("src/widget.js")
    assert "src/widget.test.jsx" in js_candidates
    assert "src/widget.test.js" in js_candidates

    # never crosses the TS family into the JS family or back
    assert "src/widget.test.ts" not in js_candidates
    assert "src/helper/streaming/sse.test.js" not in ts_candidates


def test_sibling_test_candidates_covers_python_conventions():
    candidates = sibling_test_candidates("acme/core/utils.py")
    assert "tests/test_utils.py" in candidates
    assert "tests/acme/core/utils.py" in candidates
    assert "test_utils.py" in candidates
    assert "acme/core/utils_test.py" in candidates


def test_sibling_test_candidates_empty_for_an_extensionless_path():
    assert sibling_test_candidates("Makefile") == set()


def test_developer_falls_back_to_git_user_name(tmp_path):
    repo = _init_repo(tmp_path)
    assert developer({"acme": repo}) == "Dev One"


def test_developer_env_override_wins(tmp_path):
    repo = _init_repo(tmp_path)
    assert developer({"acme": repo}, env_dev="Someone Else") == "Someone Else"


def test_changes_since_detects_added_file_and_function(tmp_path):
    repo = _init_repo(tmp_path)
    _write(repo, "pkg/mod.py", "def existing():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = head_commit(repo)

    _write(repo, "pkg/mod.py", "def existing():\n    pass\n\ndef added():\n    return 1\n")
    changes = changes_since({"acme": repo}, {"acme": base})

    file_changes = [c for c in changes if c["symbol"] is None]
    symbol_changes = [c for c in changes if c["symbol"] == "added"]
    assert file_changes and file_changes[0]["change"] == "modified"
    assert symbol_changes and symbol_changes[0]["change"] == "added"


def test_changes_since_detects_modified_function_by_content_hash(tmp_path):
    repo = _init_repo(tmp_path)
    _write(repo, "pkg/mod.py", "def f():\n    return 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = head_commit(repo)

    _write(repo, "pkg/mod.py", "def f():\n    return 2\n")
    changes = changes_since({"acme": repo}, {"acme": base})
    symbol_changes = {c["symbol"]: c["change"] for c in changes if c["symbol"]}
    assert symbol_changes.get("f") == "modified"


def test_changes_since_detects_removed_function(tmp_path):
    repo = _init_repo(tmp_path)
    _write(repo, "pkg/mod.py", "def f():\n    pass\n\ndef g():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = head_commit(repo)

    _write(repo, "pkg/mod.py", "def f():\n    pass\n")
    changes = changes_since({"acme": repo}, {"acme": base})
    symbol_changes = {c["symbol"]: c["change"] for c in changes if c["symbol"]}
    assert symbol_changes.get("g") == "removed"


def test_changes_since_includes_untracked_files(tmp_path):
    repo = _init_repo(tmp_path)
    _write(repo, "pkg/mod.py", "def f():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = head_commit(repo)

    _write(repo, "pkg/new_file.py", "def new():\n    pass\n")
    changes = changes_since({"acme": repo}, {"acme": base})
    file_changes = {c["path"]: c["change"] for c in changes if c["symbol"] is None}
    assert file_changes.get("pkg/new_file.py") == "added"


def test_changes_since_marks_test_files(tmp_path):
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "-m", "base", "--allow-empty")
    base = head_commit(repo)

    _write(repo, "tests/test_thing.py", "def test_it():\n    pass\n")
    changes = changes_since({"acme": repo}, {"acme": base})
    file_changes = [c for c in changes if c["symbol"] is None]
    assert any(c["is_test"] for c in file_changes)


def test_diff_text_includes_the_real_patch(tmp_path):
    repo = _init_repo(tmp_path)
    _write(repo, "pkg/mod.py", "def f():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = head_commit(repo)

    _write(repo, "pkg/mod.py", "def f():\n    pass\n\n\ndef g():\n    pass\n")
    text = diff_text({"acme": repo}, {"acme": base})
    assert "def g():" in text
    assert "--- acme ---" in text


def test_diff_text_empty_when_nothing_changed(tmp_path):
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "-m", "base", "--allow-empty")
    base = head_commit(repo)
    assert diff_text({"acme": repo}, {"acme": base}) == ""


def test_diff_text_caps_total_length(tmp_path):
    repo = _init_repo(tmp_path)
    _write(repo, "pkg/mod.py", "x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = head_commit(repo)

    _write(repo, "pkg/mod.py", "x = 1\n" + "\n".join(f"y{i} = {i}" for i in range(2000)))
    text = diff_text({"acme": repo}, {"acme": base}, max_chars=500)
    assert len(text) <= 500
