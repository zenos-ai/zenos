import json
import socket
import sys

import pytest

from zenos.connect import bootstrap, export_cli


pytestmark = pytest.mark.timeout(300)  # starts real servers: they wait up to 300 s to be ready


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_export_main_fails_clearly_without_a_zenos_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["zenos export", "--workspace", str(tmp_path)])
    import pytest
    with pytest.raises(SystemExit) as exc:
        export_cli.main()
    assert exc.value.code == 1
    assert "zenos init" in capsys.readouterr().err


def test_export_main_end_to_end_against_a_real_bootstrapped_server(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    port = _free_port()
    server_url = f"http://127.0.0.1:{port}"
    zenos_home = tmp_path / "zh"
    (workspace / ".zenos.json").write_text(json.dumps({
        "org": "acme", "server_url": server_url, "repos": {}, "zenos_home": str(zenos_home),
    }))

    try:
        monkeypatch.setattr(sys, "argv", ["zenos export", "--workspace", str(workspace)])
        export_cli.main()
        out = capsys.readouterr().out
        assert "Exported" in out
        assert (zenos_home / "zns" / "manifest.json").exists()
    finally:
        bootstrap.stop_server(zenos_home)
