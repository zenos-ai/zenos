import pytest
import socket

from zenos.connect import bootstrap


pytestmark = pytest.mark.timeout(300)  # starts real servers: they wait up to 300 s to be ready


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_stop_server_is_a_noop_when_nothing_is_running(tmp_path):
    bootstrap.stop_server(tmp_path)  # no pid file at all - must not raise


def test_ensure_server_starts_a_fresh_server_and_registers_the_repo(tmp_path):
    port = _free_port()
    try:
        result = bootstrap.ensure_server("acme", "widgets", str(tmp_path / "widgets-repo"),
                                         zenos_home=str(tmp_path), port=port)
        assert result["started"] is True
        assert result["repo_added"] is True
        assert bootstrap.is_ready(result["server_url"])

        import json
        config = json.loads((tmp_path / "config.json").read_text())
        assert config["org"] == "acme"
        assert config["repos"]["widgets"] == str(tmp_path / "widgets-repo")
        assert config["zns_dir"] == str(tmp_path / "zns")
        assert (tmp_path / "zns" / ".gitattributes").read_text() == "*.jsonl merge=union\n"
    finally:
        bootstrap.stop_server(tmp_path)


def test_ensure_server_is_idempotent_when_nothing_changed(tmp_path):
    port = _free_port()
    try:
        first = bootstrap.ensure_server("acme", "widgets", "/x/widgets", zenos_home=str(tmp_path), port=port)
        pid_after_first = bootstrap._read_pid(tmp_path)
        second = bootstrap.ensure_server("acme", "widgets", "/x/widgets", zenos_home=str(tmp_path), port=port)
        assert first["started"] is True
        assert second["started"] is False
        assert second["repo_added"] is False
        assert bootstrap._read_pid(tmp_path) == pid_after_first  # same process, never restarted
    finally:
        bootstrap.stop_server(tmp_path)


def test_ensure_server_registers_a_new_repo_live_without_restarting(tmp_path):
    """Mo, 2026-12-06: adding a repo must not restart the server - a session already running
    against another repo must keep running."""
    port = _free_port()
    try:
        first = bootstrap.ensure_server("acme", "widgets", "/x/widgets", zenos_home=str(tmp_path), port=port)
        pid_after_first = bootstrap._read_pid(tmp_path)
        second = bootstrap.ensure_server("acme", "gadgets", "/x/gadgets", zenos_home=str(tmp_path), port=port)
        assert first["started"] is True
        assert second["started"] is False  # registered live, not restarted
        assert second["repo_added"] is True
        assert second["index"] is not None  # the new repo's own code/docs counts came back
        assert bootstrap._read_pid(tmp_path) == pid_after_first  # same process throughout

        import json
        config = json.loads((tmp_path / "config.json").read_text())
        assert set(config["repos"]) == {"widgets", "gadgets"}
    finally:
        bootstrap.stop_server(tmp_path)


# The literal "a session active in repo A while repo B is added" scenario, with a controllable
# artificial delay in repo B's own import, is tested in test_connect_server.py against the app
# directly (a real HTTP server in-process, so the delay can be monkeypatched deterministically) -
# bootstrap.ensure_server's own subprocess-based server can't have its import delayed from here.


def test_ensure_server_without_a_repo_just_starts_it(tmp_path):
    port = _free_port()
    try:
        result = bootstrap.ensure_server("acme", zenos_home=str(tmp_path), port=port)
        assert result["started"] is True
        assert result["repo_added"] is False
        assert bootstrap.is_ready(result["server_url"])
    finally:
        bootstrap.stop_server(tmp_path)
