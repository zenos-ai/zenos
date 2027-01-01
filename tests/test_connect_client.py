import pytest
import socket

from zenos.connect import bootstrap, client


pytestmark = pytest.mark.timeout(300)  # starts real servers: they wait up to 300 s to be ready


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_self_heals_and_retries_when_the_local_server_is_not_running(tmp_path):
    """Mo, 2026-12-06: "if the server is not running (e.g. after a reboot), the first hook or
    CLI call starts it and waits for ready, instead of failing"."""
    port = _free_port()
    server_url = f"http://127.0.0.1:{port}"
    config = {"org": "acme", "zenos_home": str(tmp_path)}
    try:
        assert not bootstrap.is_listening(server_url)  # nothing running yet - this call must start it
        result = client.get(server_url, "/healthz", config)
        assert result["ok"] is True
        assert bootstrap.is_listening(server_url)
    finally:
        bootstrap.stop_server(tmp_path)


def test_does_not_self_heal_without_a_zenos_home(tmp_path):
    """A workspace connected to someone else's server (--server-url given explicitly) has no
    zenos_home - nothing local to restart, so this must fail as before, not try to start one."""
    port = _free_port()
    server_url = f"http://127.0.0.1:{port}"
    config = {"org": "acme"}  # no zenos_home
    try:
        raised = False
        try:
            client.get(server_url, "/healthz", config)
        except ConnectionError:
            raised = True
        assert raised
        assert not bootstrap.is_listening(server_url)  # confirms nothing was started
    finally:
        bootstrap.stop_server(tmp_path)


def test_does_not_self_heal_for_a_remote_host(tmp_path):
    config = {"org": "acme", "zenos_home": str(tmp_path)}
    raised = False
    try:
        client.get("http://example.invalid:9", "/healthz", config, timeout=1)
    except ConnectionError:
        raised = True
    assert raised


def test_post_also_self_heals(tmp_path):
    port = _free_port()
    server_url = f"http://127.0.0.1:{port}"
    config = {"org": "acme", "zenos_home": str(tmp_path)}
    try:
        assert not bootstrap.is_listening(server_url)
        result = client.post(server_url, "/repos", {"name": "x", "path": str(tmp_path / "x")}, config)
        assert result["name"] == "x"
        assert bootstrap.is_listening(server_url)
    finally:
        bootstrap.stop_server(tmp_path)
