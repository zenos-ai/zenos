import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from zenos.connect import http_client


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/fail"):
            return self._reply({"error": "nope"}, status=500)
        if self.path.startswith("/blocked"):
            return self._reply({"error": "blocked", "leaks": ["x"]}, status=400)
        self._reply({"path": self.path, "ok": True})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/fail":
            return self._reply({"error": "nope"}, status=500)
        if self.path == "/blocked":
            return self._reply({"error": "blocked", "leaks": ["x"]}, status=400)
        self._reply({"received": body})


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def test_post_sends_json_body_and_parses_json_response(server):
    result = http_client.post(server + "/echo", {"a": 1})
    assert result == {"received": {"a": 1}}


def test_get_sends_query_params_and_parses_json_response(server):
    result = http_client.get(server + "/items", params={"q": "billing", "limit": 5})
    assert result["ok"] is True
    assert "q=billing" in result["path"]
    assert "limit=5" in result["path"]


def test_get_without_params(server):
    result = http_client.get(server + "/items")
    assert result["path"] == "/items"


def test_post_raises_connection_error_on_server_error_status(server):
    with pytest.raises(ConnectionError):
        http_client.post(server + "/fail", {})


def test_get_raises_connection_error_on_server_error_status(server):
    with pytest.raises(ConnectionError):
        http_client.get(server + "/fail")


def test_post_returns_the_error_body_on_a_4xx_instead_of_raising(server):
    """Mo, 2026-12-06: zenos push needs the real {"error", "leaks"} body a 400 carries, not a
    bare ConnectionError - a 4xx means the server understood the request and is deliberately
    saying no, with a reason; a 5xx (above) still raises, since there's no such guarantee."""
    result = http_client.post(server + "/blocked", {})
    assert result == {"error": "blocked", "leaks": ["x"]}


def test_get_returns_the_error_body_on_a_4xx_instead_of_raising(server):
    result = http_client.get(server + "/blocked")
    assert result == {"error": "blocked", "leaks": ["x"]}


def test_post_raises_connection_error_when_nothing_is_listening():
    with pytest.raises(ConnectionError):
        http_client.post("http://127.0.0.1:1", {}, timeout=1)


def test_get_raises_connection_error_when_nothing_is_listening():
    with pytest.raises(ConnectionError):
        http_client.get("http://127.0.0.1:1", timeout=1)
