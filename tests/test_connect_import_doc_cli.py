import json
import subprocess
import sys

import pytest

from zenos.connect import bootstrap, import_doc


pytestmark = pytest.mark.timeout(300)  # starts real servers: they wait up to 300 s to be ready


def _free_port():
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_import_doc_main_rejects_an_unsupported_format(tmp_path, monkeypatch, capsys):
    other = tmp_path / "x.exe"
    other.write_text("hi")
    monkeypatch.setattr(sys, "argv", ["zenos import", str(other)])
    with pytest.raises(SystemExit) as exc:
        import_doc.main()
    assert exc.value.code == 2
    assert "unsupported document format" in capsys.readouterr().err


def test_import_doc_main_rejects_a_missing_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["zenos import", str(tmp_path / "nope.md")])
    with pytest.raises(SystemExit) as exc:
        import_doc.main()
    assert exc.value.code == 2


def test_import_doc_main_fails_clearly_without_a_zenos_json(tmp_path, monkeypatch, capsys):
    md = tmp_path / "x.md"
    md.write_text("# X\n\ntext\n")
    monkeypatch.setattr(sys, "argv", ["zenos import", str(md), "--workspace", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        import_doc.main()
    assert exc.value.code == 1
    assert "zenos init" in capsys.readouterr().err


def test_import_doc_main_end_to_end_against_a_real_bootstrapped_server(tmp_path, monkeypatch, capsys):
    """The fix-2 self-heal path matters here too: this CLI goes through zenos.connect.client,
    so it starts the server itself if it's not already running."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    port = _free_port()
    server_url = f"http://127.0.0.1:{port}"
    (workspace / ".zenos.json").write_text(json.dumps({
        "org": "acme", "server_url": server_url, "repos": {}, "zenos_home": str(tmp_path / "zh"),
    }))

    md = workspace / "notes.md"
    md.write_text("# Notes\n\nSomething worth keeping.\n")

    try:
        monkeypatch.setattr(sys, "argv", ["zenos import", str(md), "--workspace", str(workspace), "--provider", "none"])
        import_doc.main()
        out = capsys.readouterr().out
        assert "1 section(s), without AI" in out
        assert bootstrap.is_listening(server_url)
    finally:
        bootstrap.stop_server(tmp_path / "zh")


def test_zenos_import_cli_dispatch(tmp_path):
    md = tmp_path / "x.exe"
    md.write_text("hi")
    result = subprocess.run([sys.executable, "-m", "zenos", "import", str(md)],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert "unsupported document format" in result.stderr
