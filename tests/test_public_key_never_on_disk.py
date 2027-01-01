import pytest
"""Mo, 2026-12-06: "a key never appears in any file under .zns or the repo" - a real end-to-end
check, not an architectural argument: a real company server, a real .zns export, a real git
commit of the workspace, and a real (if network-faked) registered key, then grep everything on
disk for the actual key string.
"""
import socket
import subprocess
import sys

from zenos.connect import bootstrap
from zenos.public import register_cli


pytestmark = pytest.mark.timeout(300)  # starts real servers: they wait up to 300 s to be ready


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_key_never_appears_under_zns_or_the_git_repo(tmp_path, monkeypatch):
    repo = tmp_path / "widgets"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "mod.py").write_text("def do_thing():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")

    port = _free_port()
    zenos_home = tmp_path / "zh"
    try:
        boot = bootstrap.ensure_server("acme", "widgets", str(repo), zenos_home=str(zenos_home), port=port)
        server_url = boot["server_url"]

        # a real session, so there's something real for .zns to export (a Path + a Checkpoint)
        from zenos.connect import http_client
        http_client.post(server_url + "/session/start", {"session_id": "s1", "dev": "alice",
                                                          "task": "t1", "workspace": str(repo)})
        http_client.post(server_url + "/checkpoint/auto", {"session_id": "s1", "reason": "session end"})
        # Mo, 2026-12-14: "session end" now hands its own export_zns call to a background
        # thread server-side (so the hook's own request returns well inside Codex's 3s
        # SessionEnd timeout) - this test needs the export to actually be on disk before it
        # copies/commits/greps it, so it polls for the real signal instead of assuming the
        # POST above already waited for it.
        import time
        deadline = time.monotonic() + 5
        while not (zenos_home / "zns" / "manifest.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (zenos_home / "zns" / "manifest.json").exists(), "export_zns never finished in time"

        the_key = "sk-pub-REAL-SECRET-VALUE-should-never-land-on-disk"
        cred_path = tmp_path / "zh2" / "public_credentials.json"
        monkeypatch.setattr("zenos.connect.http_client.post",
                            lambda url, body, timeout=10: {"username": "alice", "api_key": the_key}
                            if url.endswith("/register") else http_client.post(url, body, timeout=timeout))
        monkeypatch.setattr(sys, "argv", ["zenos register", "--username", "alice",
                                          "--zenos-home", str(tmp_path / "zh2")])
        register_cli.main()
        assert cred_path.read_text().count(the_key) == 1  # the key really was written - somewhere

        # commit the whole workspace (including .zns, wherever zenos_home put it) to its own repo
        git_root = tmp_path / "git_root"
        git_root.mkdir()
        import shutil
        shutil.copytree(zenos_home / "zns", git_root / ".zns")
        _git(git_root, "init", "-q")
        _git(git_root, "config", "user.email", "t@example.com")
        _git(git_root, "config", "user.name", "T")
        _git(git_root, "add", "-A")
        _git(git_root, "commit", "-q", "-m", "zns export")

        for root in (git_root, repo, zenos_home):
            for path in root.rglob("*"):
                if path.is_file():
                    try:
                        text = path.read_text(errors="strict")
                    except (UnicodeDecodeError, OSError):
                        continue
                    assert the_key not in text, f"the key leaked into {path}"

        log = subprocess.run(["git", "-C", str(git_root), "log", "-p"], capture_output=True, text=True).stdout
        assert the_key not in log
    finally:
        bootstrap.stop_server(zenos_home)
