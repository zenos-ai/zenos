import json
import os

from zenos.connect.config import dev_override, find_config, public_url, repo_dirs, server_url


def test_find_config_walks_up_from_a_nested_directory(tmp_path):
    (tmp_path / ".zenos.json").write_text(json.dumps({"org": "acme"}))
    nested = tmp_path / "a" / "b" / "c"
    nested.mkdir(parents=True)
    config = find_config(str(nested))
    assert config["org"] == "acme"
    assert config["workspace"] == str(tmp_path.resolve())


def test_find_config_returns_none_when_not_found(tmp_path):
    assert find_config(str(tmp_path)) is None


def test_find_config_env_workspace_override(tmp_path, monkeypatch):
    (tmp_path / ".zenos.json").write_text(json.dumps({"org": "acme"}))
    monkeypatch.setenv("ZENOS_WORKSPACE", str(tmp_path))
    config = find_config(start="/somewhere/else/that/does/not/have/a/config")
    assert config["org"] == "acme"


def test_server_url_defaults(monkeypatch):
    monkeypatch.delenv("ZENOS_SERVER_URL", raising=False)
    assert server_url({}) == "http://127.0.0.1:8787"


def test_server_url_env_override(monkeypatch):
    monkeypatch.setenv("ZENOS_SERVER_URL", "http://example.com:9999")
    assert server_url({"server_url": "http://127.0.0.1:1"}) == "http://example.com:9999"


def test_public_url_defaults_and_workspace_config(monkeypatch):
    monkeypatch.delenv("ZENOS_PUBLIC_URL", raising=False)
    from zenos.connect import config
    assert public_url({}) == config.DEFAULT_PUBLIC_URL  # tests/conftest.py points it at a closed port
    assert public_url({"public_url": "https://graph.example/"}) == "https://graph.example"


def test_public_url_environment_override(monkeypatch):
    monkeypatch.setenv("ZENOS_PUBLIC_URL", "https://graph.override/")
    assert public_url({"public_url": "https://graph.workspace"}) == "https://graph.override"


def test_dev_override_prefers_env(monkeypatch):
    monkeypatch.setenv("ZENOS_DEV", "alice")
    assert dev_override({"dev": "bob"}) == "alice"


def test_dev_override_falls_back_to_config(monkeypatch):
    monkeypatch.delenv("ZENOS_DEV", raising=False)
    assert dev_override({"dev": "bob"}) == "bob"


def test_repo_dirs_only_includes_git_checkouts(tmp_path):
    (tmp_path / "with_git" / ".git").mkdir(parents=True)
    (tmp_path / "without_git").mkdir()
    config = {"workspace": str(tmp_path), "repos": {"a": "with_git", "b": "without_git"}}
    dirs = repo_dirs(config)
    assert list(dirs) == ["a"]
