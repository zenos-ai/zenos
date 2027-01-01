"""Mo, 2026-12-17: what running zenos on a real repo needs - a sources file, rules that reach a new
session and survive a split, hooks that use the installed copy, commit-pinned installs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from zenos.build.code import import_repo
from zenos.build.cost_estimate import estimate_code_file_cards
from zenos.build.docs import find_doc_files
from zenos.build.ts_code import _iter_ts_files
from zenos.connect import bootstrap
from zenos.connect.init import init_workspace
from zenos.connect.server import create_app
from zenos.manage.kpi import add_rule
from zenos.store.schema import Store
from zenos.work import layer

ROOT = Path(__file__).resolve().parents[1]
RULES = [f"Rule number {i}: never do thing {i}." for i in range(8)]


@pytest.fixture
def store(tmp_path):
    with Store.open(tmp_path / "s.duckdb", scope="private") as s:
        yield s


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    for rel in ("pkg/__init__.py", "pkg/a.py", "pkg/gen/b.py", "var/c.py", "other/d.py", "pkg/ui.js",
                "var/e.js", "README.md"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Title\n\ntext\n" if rel.endswith(".md") else "x = 1\n")
    return root


def _files(store):
    return {json.loads(b).get("file") for (b,) in store.con.execute(
        "SELECT body FROM nodes WHERE type = 'CodeEntity'").fetchall()} - {None}


def test_sources_file_decides_what_is_indexed_and_estimated(store, repo):
    (repo / ".zenos-sources").write_text("# comment\npkg/\n!pkg/gen\n")
    import_repo(repo, store, "r")
    assert _files(store) == {"pkg/__init__.py", "pkg/a.py"}
    assert [p.name for p in _iter_ts_files(repo)] == ["ui.js"]
    assert estimate_code_file_cards({"r": repo})["items"] == 2  # python files only, as before
    assert find_doc_files(repo) == []


def test_exclude_only_and_no_sources_file(store, repo):
    import_repo(repo, store, "r")
    assert {"var/c.py", "other/d.py", "pkg/gen/b.py"} <= _files(store)
    assert [f.name for f in find_doc_files(repo)] == ["README.md"]
    store.delete_repo("r")
    (repo / ".zenos-sources").write_text("!var/\n!*.js\n")
    import_repo(repo, store, "r")
    assert _files(store) == {"pkg/__init__.py", "pkg/a.py", "pkg/gen/b.py", "other/d.py"}


def _add_rules(store):
    for i, text in enumerate(RULES):
        add_rule(store, f"r{i}", text)


def _start(client, session_id):
    return client.post("/session/start", json={"session_id": session_id, "dev": "a", "task": "T1",
                                               "source": "startup"}).get_json()["context"]


def test_rules_reach_a_new_session_and_scoped_ones_do_not(store):
    _add_rules(store)
    add_rule(store, "ui", "Only for the ui.", areas=["ui"])
    context = _start(create_app({"org": "o", "repos": {}}, store, None).test_client(), "s1")
    assert all(context.count(r) == 1 for r in RULES) and "Only for the ui." not in context


def test_every_rule_survives_a_split_even_behind_very_long_prompts(store, tmp_path):
    _add_rules(store)
    transcript = tmp_path / "t.jsonl"
    rows = [{"type": "user", "message": {"content": f"prompt {i} " + "x" * 3000}} for i in range(6)]
    rows.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "key sk-ant-api03-abcDEF123456789"}]}})
    transcript.write_text("\n".join(map(json.dumps, rows)))
    client = create_app({"org": "o", "repos": {}}, store, None).test_client()
    _start(client, "s1")
    assert client.post("/tier_guard/split", json={
        "session_id": "s1", "transcript_path": str(transcript)}).status_code == 200
    saved = store.con.execute("SELECT body FROM nodes WHERE type = 'Checkpoint'").fetchall()
    assert len(saved) == 1 and "sk-ant" not in saved[0][0]
    assert set(RULES) < set(json.loads(saved[0][0])["rules"])
    context = _start(client, "s2")
    assert all(context.count(r) == 1 for r in RULES)
    assert layer.BUILTIN_RULES[0] in json.loads(saved[0][0])["rules"]


def test_hooks_import_the_installed_package_not_one_in_the_workspace(tmp_path):
    fake = tmp_path / "zenos" / "connect"
    fake.mkdir(parents=True)
    for d in (fake, fake.parent):
        (d / "__init__.py").write_text("")
    (fake / "hooks.py").write_text("print('WORKSPACE COPY')")
    init_workspace(str(tmp_path), "o", {}, python=sys.executable, task="T9")
    assert json.loads((tmp_path / ".zenos.json").read_text())["task"] == "T9"
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    command = settings["hooks"]["PreCompact"][0]["hooks"][0]["command"]
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path)}
    out = subprocess.run(command, shell=True, cwd=tmp_path, input="{}", capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "WORKSPACE COPY" not in out.stdout + out.stderr


def test_restart_does_nothing_without_a_running_server(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(bootstrap, "start_server", lambda *a, **k: started.append(a))
    assert bootstrap.restart(str(tmp_path), port=1) is False
    (tmp_path / "server.pid").write_text("999999")
    assert bootstrap.restart(str(tmp_path), port=1) is False and started == []


@pytest.mark.parametrize("source, spec", [
    ("git+file:///x/y@abc123", "zenos[connect] @ git+file:///x/y@abc123"),
    ("/x/y", "/x/y[connect]"), ("zenos", "zenos[connect]")])
def test_install_script_builds_a_valid_requirement(tmp_path, source, spec):
    """Runs the real script against a fake environment whose pip only logs its arguments."""
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    log = tmp_path / "pip.log"
    for name, body in (("python", "exit 0"), ("pip", f'printf "%s\\n" "$*" >> "{log}"')):
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    subprocess.run(["sh", str(ROOT / "install.sh")], check=True, capture_output=True,
                   env={**os.environ, "ZENOS_HOME": str(tmp_path), "ZENOS_SOURCE": source})
    installs = [l for l in log.read_text().splitlines() if "upgrade pip" not in l]
    assert installs == [f"install --quiet {spec}", f"install --quiet --force-reinstall --no-deps {spec}"]


def test_tokenizers_is_capped_below_the_release_that_breaks_the_embed_model():
    """A fresh install resolved 1.0.0 and its server never became ready (2026-12-17)."""
    assert '"tokenizers>=0.20,<1"' in (ROOT / "pyproject.toml").read_text()


def test_a_failed_first_index_is_not_remembered_as_done(tmp_path, monkeypatch):
    """Indexing this repo took longer than the default 10 s request limit, and the next init then
    skipped it as already connected (2026-12-17)."""
    from zenos.connect import http_client

    calls = []

    def post(url, body, timeout=10):
        calls.append(timeout)
        if len(calls) == 1:
            raise ConnectionError("timed out")
        return {"name": "r"}

    monkeypatch.setattr(http_client, "post", post)
    monkeypatch.setattr(bootstrap, "is_listening", lambda *a, **k: True)
    monkeypatch.setattr(bootstrap, "_wait_ready", lambda *a, **k: None)
    with pytest.raises(ConnectionError):
        bootstrap.ensure_server("o", "r", "/r", zenos_home=str(tmp_path))
    assert json.loads((tmp_path / "config.json").read_text())["repos"] == {}
    assert bootstrap.ensure_server("o", "r", "/r", zenos_home=str(tmp_path))["index"] == {"name": "r"}
    assert json.loads((tmp_path / "config.json").read_text())["repos"] == {"r": "/r"}
    assert min(calls) >= 600


def test_background_task_notices_are_not_treated_as_prompts(monkeypatch):
    from zenos.connect import hooks

    sent = []
    monkeypatch.setattr(hooks, "_post", lambda url, path, body, *a, **k: sent.append(body["prompt"]))
    for prompt in ("<task-notification>\n<task-id>x", "[SYSTEM NOTIFICATION - NOT USER INPUT]\n...", "fix it"):
        hooks.prompt_submit({"session_id": "s", "prompt": prompt}, {"workspace": "/x"})
    assert sent == ["fix it"]


def test_the_model_loads_from_the_cache_without_asking_the_network(monkeypatch):
    from zenos.recommend import minilm_onnx

    asked = []
    monkeypatch.setattr("huggingface_hub.hf_hub_download",
                        lambda repo, name, local_files_only=False: asked.append(local_files_only) or f"/c/{name}")
    assert minilm_onnx._model_file("tokenizer.json") == "/c/tokenizer.json" and asked == [True]


def test_the_model_is_downloaded_once_when_it_is_not_cached(monkeypatch):
    from zenos.recommend import minilm_onnx

    def download(repo, name, local_files_only=False):
        if local_files_only:
            raise FileNotFoundError(name)
        return f"/new/{name}"
    monkeypatch.setattr("huggingface_hub.hf_hub_download", download)
    assert minilm_onnx._model_file("tokenizer.json") == "/new/tokenizer.json"


def test_test_time_limits_are_set():
    from tests import conftest

    assert "timeout = 120" in (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    assert 0 < conftest.RUN_CAP_SECONDS <= 3600 and conftest.SERVER_TEST_TIMEOUT == 300


def test_cost_parts_add_up_and_price_steps_are_listed():
    from zenos.meter.prices import price_steps, request_cost, request_cost_parts

    usage = {"input_tokens": 10, "output_tokens": 2_000, "cache_creation_input_tokens": 5_000,
             "cache_read_input_tokens": 400_000}
    parts = request_cost_parts("claude-sonnet-5", usage)
    assert abs(sum(parts.values()) - request_cost("claude-sonnet-5", usage)) < 1e-12
    assert parts["cache_read"] == 400_000 * 0.20 / 1_000_000
    assert price_steps("claude-sonnet-5") == [] and price_steps("claude-haiku-5-5") == [100_000]
    # Haiku's higher row applies to every part of a request over the step
    assert request_cost_parts("claude-haiku-5-5", usage)["output"] == 2_000 * 2.50 / 1_000_000
