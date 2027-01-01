import json
import stat
import sys

from zenos.public import register_cli


def test_register_main_stores_the_key_with_owner_only_permissions(tmp_path, monkeypatch, capsys):
    zenos_home = tmp_path / "zh"

    def fake_post(url, body, timeout=10):
        assert url.endswith("/register")
        assert body == {"username": "alice"}
        return {"username": "alice", "api_key": "sk-pub-abc123"}

    monkeypatch.setattr("zenos.connect.http_client.post", fake_post)
    monkeypatch.setattr(sys, "argv", ["zenos register", "--username", "alice",
                                      "--zenos-home", str(zenos_home)])
    register_cli.main()

    cred_path = zenos_home / register_cli.CREDENTIALS_NAME
    creds = json.loads(cred_path.read_text())
    assert creds["username"] == "alice"
    assert creds["api_key"] == "sk-pub-abc123"

    mode = stat.S_IMODE(cred_path.stat().st_mode)
    assert mode == stat.S_IRUSR | stat.S_IWUSR  # 0600 - owner read/write only, nothing else

    out = capsys.readouterr().out
    assert "not in .zns" in out or "never in" in out


def test_register_main_fails_clearly_when_username_is_taken(tmp_path, monkeypatch, capsys):
    import pytest

    monkeypatch.setattr("zenos.connect.http_client.post",
                        lambda url, body, timeout=10: {"error": "username 'alice' is already taken"})
    monkeypatch.setattr(sys, "argv", ["zenos register", "--username", "alice",
                                      "--zenos-home", str(tmp_path / "zh")])
    with pytest.raises(SystemExit) as exc:
        register_cli.main()
    assert exc.value.code == 1
    assert "already taken" in capsys.readouterr().err
    assert not (tmp_path / "zh" / register_cli.CREDENTIALS_NAME).exists()


def test_register_main_fails_clearly_when_the_public_service_is_unreachable(tmp_path, monkeypatch, capsys):
    import pytest

    def raising_post(url, body, timeout=10):
        raise ConnectionError("refused")

    monkeypatch.setattr("zenos.connect.http_client.post", raising_post)
    monkeypatch.setattr(sys, "argv", ["zenos register", "--username", "alice",
                                      "--zenos-home", str(tmp_path / "zh")])
    with pytest.raises(SystemExit) as exc:
        register_cli.main()
    assert exc.value.code == 1
    assert "could not reach" in capsys.readouterr().err
