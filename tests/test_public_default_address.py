"""The command line reaches the hosted public graph by default (Mo, 2027-01-01); tests never do."""
import ast
from pathlib import Path

from zenos.connect import config
from zenos.public import register_cli

ROOT = Path(__file__).resolve().parents[1]


def _constant(path: str) -> str:
    for node in ast.parse((ROOT / path).read_text()).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "DEFAULT_PUBLIC_URL" for t in node.targets):
            return node.value.value
    raise AssertionError(f"no DEFAULT_PUBLIC_URL in {path}")


def test_users_reach_the_hosted_public_graph_by_default():
    assert _constant("zenos/connect/config.py") == "https://graph.zenos.ai"
    assert _constant("zenos/public/register_cli.py") == "https://graph.zenos.ai"


def test_the_server_side_admin_tool_stays_on_the_local_port():
    assert _constant("zenos/public/admin_cli.py") == "http://127.0.0.1:8989"


def test_no_test_can_reach_the_live_public_graph(monkeypatch):
    monkeypatch.delenv("ZENOS_PUBLIC_URL", raising=False)
    assert config.public_url({}) == "http://127.0.0.1:9"
    assert register_cli.DEFAULT_PUBLIC_URL == "http://127.0.0.1:9"
    assert config.public_url({"public_url": "https://example.test/"}) == "https://example.test"
