import subprocess

from zenos.connect.guard import check, count_tests, protected
from zenos.connect.guard import test_names as names_in


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo_with_test(tmp_path):
    repo = tmp_path / "acme"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev One")
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_thing.py").write_text("def test_one():\n    assert True\n\ndef test_two():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def test_count_tests_counts_def_test_and_class_test():
    text = "def test_a():\n    pass\n\nclass TestFoo:\n    pass\n\ndef test_b():\n    pass\n"
    assert count_tests(text) == 3


def test_protected_true_for_tracked_test_file(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    assert protected(str(repo / "tests" / "test_thing.py"), str(repo)) is True


def test_protected_false_for_untracked_new_test_file(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    (repo / "tests" / "test_new.py").write_text("def test_new():\n    pass\n")
    assert protected(str(repo / "tests" / "test_new.py"), str(repo)) is False


def test_protected_false_for_non_test_file(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    (repo / "pkg.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add pkg")
    assert protected(str(repo / "pkg.py"), str(repo)) is False


def test_protected_false_outside_workspace(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    outside = tmp_path.parent / "elsewhere"
    outside.mkdir(exist_ok=True)
    assert protected(str(outside), str(repo)) is False


def test_check_blocks_bash_rm_of_protected_test(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    reason = check("Bash", {"command": "rm tests/test_thing.py"}, str(repo), cwd=str(repo))
    assert reason is not None
    assert "test_thing.py" in reason


def test_check_allows_bash_rm_of_untracked_file(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    (repo / "scratch.txt").write_text("x")
    reason = check("Bash", {"command": "rm scratch.txt"}, str(repo), cwd=str(repo))
    assert reason is None


def test_check_blocks_write_that_removes_tests(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    reason = check("Write", {"file_path": str(repo / "tests" / "test_thing.py"), "content": "x = 1\n"}, str(repo))
    assert reason is not None
    assert "existing test" in reason


def test_check_allows_write_that_adds_tests(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    original = (repo / "tests" / "test_thing.py").read_text()
    reason = check("Write", {"file_path": str(repo / "tests" / "test_thing.py"),
                             "content": original + "\ndef test_three():\n    assert True\n"}, str(repo))
    assert reason is None


def test_check_blocks_edit_that_removes_a_test(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    reason = check("Edit", {"file_path": str(repo / "tests" / "test_thing.py"),
                            "old_string": "def test_two():\n    assert True\n", "new_string": ""}, str(repo))
    assert reason is not None


def test_check_ignores_non_guarded_tool(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    reason = check("Read", {"file_path": str(repo / "tests" / "test_thing.py")}, str(repo))
    assert reason is None


# ---------------------------------------------------------------- by name, not count (S6 item 3's T3 gap)
def test_names_extracts_identifiers_not_just_a_count():
    text = "def test_a():\n    pass\n\nclass TestFoo:\n    pass\n\nit('does a thing', () => {})\n"
    assert names_in(text) == {"test_a", "TestFoo", "does a thing"}


def _init_repo_with_diff_style_test(tmp_path):
    """Reproduces the real T3 file shape closely enough: two existing tests, one of which (the
    one that actually disappeared in the real S6 run) gets replaced by a differently-named test
    in the same edit - the count never changes."""
    repo = tmp_path / "acme"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev One")
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_diff.py").write_text(
        "def test_write_not_in_file_is_not_compared():\n    assert True\n\n"
        "def test_write_in_file_is_compared():\n    assert True\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def test_check_blocks_edit_that_replaces_a_named_test_even_when_the_count_stays_the_same(tmp_path):
    """The real gap: count_tests(before) == count_tests(after) (2 == 2), so the old count-based
    check allowed this - test_write_not_in_file_is_not_compared still disappeared."""
    repo = _init_repo_with_diff_style_test(tmp_path)
    reason = check("Edit", {
        "file_path": str(repo / "tests" / "test_diff.py"),
        "old_string": "def test_write_not_in_file_is_not_compared():\n    assert True\n",
        "new_string": "def test_write_renamed_case():\n    assert True\n",
    }, str(repo))
    assert reason is not None
    assert "test_write_not_in_file_is_not_compared" in reason


def test_check_allows_edit_that_keeps_every_existing_name_and_adds_one_more(tmp_path):
    repo = _init_repo_with_diff_style_test(tmp_path)
    reason = check("Edit", {
        "file_path": str(repo / "tests" / "test_diff.py"),
        "old_string": "def test_write_in_file_is_compared():\n    assert True\n",
        "new_string": "def test_write_in_file_is_compared():\n    assert True\n\n"
                      "def test_write_extra_case():\n    assert True\n",
    }, str(repo))
    assert reason is None


def test_check_blocks_bash_sed_inplace_rewrite_of_protected_test(tmp_path):
    repo = _init_repo_with_test(tmp_path)
    reason = check("Bash", {"command": "sed -i '' -e 's/test_two/test_renamed/' tests/test_thing.py"},
                  str(repo), cwd=str(repo))
    assert reason is not None
    assert "test_thing.py" in reason


def test_check_allows_bash_sed_without_inplace_flag(tmp_path):
    """A plain sed with no -i only prints to stdout - it never touches the file, so it must not
    be blocked (this is the same file a 'cat tests/test_thing.py' or a grep would also read)."""
    repo = _init_repo_with_test(tmp_path)
    reason = check("Bash", {"command": "sed -e 's/test_two/test_renamed/' tests/test_thing.py"},
                  str(repo), cwd=str(repo))
    assert reason is None


# ----------------------------------------------------------- TS/JS: full names from nested blocks

def test_names_in_ts_gives_the_full_path_through_nested_describe():
    text = """
describe('TrieRouter', () => {
  describe('alternation', () => {
    it('matches a static segment', () => {});
  });
  it('top level test', () => {});
});
"""
    names = names_in(text, path="router.test.ts")
    assert names == {"TrieRouter > alternation > matches a static segment", "TrieRouter > top level test"}


def test_names_in_ts_handles_it_each():
    text = "it.each(['a', 'b'])('handles %s', () => {});"
    assert names_in(text, path="a.test.ts") == {"handles %s"}


def test_names_in_ts_bare_test_with_no_describe():
    text = "test('adds numbers', () => { expect(1 + 1).toBe(2); });"
    assert names_in(text, path="a.test.js") == {"adds numbers"}


def test_names_in_ts_two_describes_with_the_same_inner_name_are_different_tests():
    text = """
describe('A', () => { it('works', () => {}); });
describe('B', () => { it('works', () => {}); });
"""
    assert names_in(text, path="a.test.ts") == {"A > works", "B > works"}


def test_count_tests_uses_the_ts_path_too():
    text = "describe('S', () => { it('one', () => {}); it('two', () => {}); });"
    assert count_tests(text, path="a.test.ts") == 2


def test_check_blocks_dropping_one_nested_test_in_a_ts_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    test_file = repo / "widget.test.ts"
    test_file.write_text("describe('Widget', () => {\n  it('one', () => {});\n  it('two', () => {});\n});\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)

    new_content = "describe('Widget', () => {\n  it('one', () => {});\n});\n"  # dropped "two"
    reason = check("Write", {"file_path": str(test_file), "content": new_content}, str(repo))
    assert reason is not None
    assert "Widget > two" in reason
