import json
import stat
import sys

from zenos.public import key_cli
from zenos.public.register_cli import credentials_path


def _credentials(home):
    path = credentials_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"username": "alice", "api_key": "old", "public_url": "https://graph.test"}))
    return path


def test_rotate_replaces_private_local_credential(monkeypatch, tmp_path, capsys):
    path = _credentials(tmp_path)
    seen = {}

    def post(url, body, timeout=10, *, bearer=None):
        seen.update(url=url, body=body)
        return {"status": "rotated", "username": "alice", "api_key": "new"}

    monkeypatch.setattr("zenos.connect.http_client.post", post)
    monkeypatch.setattr(sys, "argv", ["zenos key", "rotate", "--zenos-home", str(tmp_path)])
    key_cli.main()
    saved = json.loads(path.read_text())
    assert seen["url"] == "https://graph.test/account/rotate"
    assert seen["body"]["api_key"] == "old"
    assert saved["api_key"] == "new"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "new" not in capsys.readouterr().out


def test_revoke_removes_local_credential_after_server_success(monkeypatch, tmp_path):
    path = _credentials(tmp_path)
    monkeypatch.setattr("zenos.connect.http_client.post", lambda *a, **kw: {"status": "revoked"})
    monkeypatch.setattr(sys, "argv", ["zenos key", "revoke", "--zenos-home", str(tmp_path)])
    key_cli.main()
    assert not path.exists()
