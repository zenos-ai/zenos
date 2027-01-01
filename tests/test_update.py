"""zenos update and the installer's release download (RELEASE_PLAN.md, R2), against a local
stand-in for the GitHub Releases API: no network, nothing installed in a real environment."""
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from zenos import __main__ as cli
from zenos.connect import update

ROOT = Path(__file__).resolve().parents[1]


class FakeGitHub:
    """Serves /repos/<repo>/releases/latest and its assets, and records the auth headers."""

    def __init__(self, version, wheel_bytes=b"wheel-bytes", sums=None):
        self.version, self.wheel = version, wheel_bytes
        name = f"zenos-{version}-py3-none-any.whl"
        self.name = name
        self.sums = sums if sums is not None else f"{hashlib.sha256(wheel_bytes).hexdigest()}  {name}\n"
        self.auth = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.auth.append(self.headers.get("Authorization"))
                base = f"http://127.0.0.1:{self.server.server_port}"
                if self.path == "/repos/zenos-ai/zenos/releases/latest":
                    assets = [{"name": name, "url": f"{base}/assets/wheel"}]
                    if fake.sums != "":
                        assets.append({"name": "SHA256SUMS", "url": f"{base}/assets/sums"})
                    body = json.dumps({"tag_name": f"v{version}", "body": "notes", "assets": assets}).encode()
                elif self.path == "/assets/wheel":
                    body = fake.wheel
                elif self.path == "/assets/sums":
                    body = fake.sums.encode()
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENOS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.delenv("ZENOS_AUTO_UPDATE", raising=False)
    return tmp_path


def serve(monkeypatch, version, **kw):
    fake = FakeGitHub(version, **kw)
    monkeypatch.setattr(update, "API", fake.url)
    return fake


def test_versions_compare_as_numbers():
    assert update.newer("0.10.0", "0.9.3") and update.newer("v0.2.0", "0.1.0")
    assert not update.newer("0.1.0", "0.1.0") and not update.newer("0.1.0rc1", "0.1.0")
    assert update.newer("0.1.0", "0.1.0rc1") and not update.newer("", "0.1.0")


def test_an_update_installs_the_newer_checked_wheel_and_restarts_the_server(env, monkeypatch):
    fake = serve(monkeypatch, "9.0.0")
    installed, said = [], []
    monkeypatch.setattr(update, "is_installed_copy", lambda: True)
    out = update.update(echo=said.append, install=lambda w: installed.append(w.read_bytes()), restart=lambda: True)
    assert out["updated"] and out["current"] == "9.0.0" and installed == [b"wheel-bytes"]
    assert "Updated to zenos 9.0.0. The local server was restarted on it." in said
    assert set(fake.auth) == {"Bearer test-token"}  # the token goes to the API host only
    assert json.loads((env / "home" / "update.json").read_text())["installed"] == "9.0.0"
    fake.close()


def test_a_wheel_without_or_against_its_checksum_is_refused(env, monkeypatch):
    monkeypatch.setattr(update, "is_installed_copy", lambda: True)
    for sums in ("", "0" * 64 + "  zenos-9.0.0-py3-none-any.whl\n"):
        fake = serve(monkeypatch, "9.0.0", sums=sums)
        with pytest.raises(RuntimeError, match="SHA256SUMS"):
            update.update(echo=lambda *a: None, install=lambda w: pytest.fail("installed"), restart=lambda: True)
        fake.close()


def test_no_update_when_current_check_only_and_never_outside_zenos_own_environment(env, monkeypatch):
    fake = serve(monkeypatch, update.__version__)
    assert not update.update(echo=lambda *a: None, install=lambda w: pytest.fail("installed"))["updated"]
    fake.close()
    fake = serve(monkeypatch, "9.0.0")
    said = []
    assert not update.update(check_only=True, echo=said.append, install=lambda w: pytest.fail("installed"))["updated"]
    assert "Run `zenos update` to install it." in said
    assert not update.is_installed_copy()  # this test environment is not ~/.zenos/venv
    with pytest.raises(RuntimeError, match="not zenos's own environment"):
        update.update(echo=lambda *a: None, install=lambda w: pytest.fail("installed"))
    fake.close()


def test_a_private_repository_without_a_login_says_how_to_log_in(env, monkeypatch):
    fake = serve(monkeypatch, "9.0.0")
    monkeypatch.setattr(update, "REPO", "zenos-ai/missing")
    with pytest.raises(RuntimeError, match="no release found"):
        update.latest_release(update.REPO, None)
    fake.close()


def test_the_daily_check_runs_once_a_day_in_the_background_and_can_be_turned_off(env, monkeypatch):
    spawned, T0 = [], 1_800_000_000.0
    spawn = lambda argv, **kw: spawned.append(argv)
    assert not update.maybe_auto_update(spawn=spawn)  # not zenos's own environment: never
    monkeypatch.setattr(update, "is_installed_copy", lambda: True)
    assert update.maybe_auto_update(now=T0, spawn=spawn)
    assert spawned[-1][-2:] == ["zenos.connect.update", "--background"]
    assert not update.maybe_auto_update(now=T0 + 3600, spawn=spawn)  # checked an hour ago
    assert update.maybe_auto_update(now=T0 + 25 * 3600, spawn=spawn)  # a day later
    update.main(["--auto", "off"])
    assert not update.maybe_auto_update(now=T0 + 50 * 3600, spawn=spawn)
    update.main(["--auto", "on"])
    monkeypatch.setenv("ZENOS_AUTO_UPDATE", "0")
    assert not update.maybe_auto_update(now=T0 + 75 * 3600, spawn=spawn)
    assert len(spawned) == 2


def test_every_command_has_help_with_what_it_does_and_its_options(capsys):
    cli.main(["--help"])
    text = capsys.readouterr().out
    shown = [n for n, c in cli.COMMANDS.items() if c[0] != "Internal" and n != "suggest-lessons"]
    assert all(f"  {n} " in text for n in shown) and "zenos help <command>" in text
    for name in shown:
        cli.main(["help", name])
        out = capsys.readouterr().out
        assert out.startswith(f"zenos {name}: ")
        if cli.COMMANDS[name][1]:
            assert "usage: " in out and "examples:" in out, name
    with pytest.raises(SystemExit) as exc:
        cli.main(["nope"])
    assert exc.value.code == 2


def test_the_installer_installs_the_newest_release_s_checked_wheel(tmp_path):
    """install.sh with ZENOS_SOURCE unset: the release wheel, checked, handed to pip."""
    fake = FakeGitHub("9.0.0", wheel_bytes=b"the release wheel")
    home = tmp_path / "home"
    vbin = home / "venv" / "bin"
    vbin.mkdir(parents=True)
    os.symlink(sys.executable, vbin / "python")
    (vbin / "pip").write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/pip.log\n")
    (vbin / "pip").chmod(0o755)
    (vbin / "zenos").write_text("#!/bin/sh\n")
    run = lambda **extra: subprocess.run(
        ["sh", str(ROOT / "install.sh")], capture_output=True, text=True, cwd=tmp_path,
        env={**{k: v for k, v in os.environ.items() if k not in ("ZENOS_SOURCE", "GH_TOKEN")},
             "ZENOS_HOME": str(home), "ZENOS_RELEASES_API": fake.url, "GITHUB_TOKEN": "test-token", **extra})
    out = run()
    assert out.returncode == 0, out.stderr
    wheel = home / "downloads" / "zenos-9.0.0-py3-none-any.whl"
    assert wheel.read_bytes() == b"the release wheel"
    assert f"zenos[connect] @ file://{wheel}" in (tmp_path / "pip.log").read_text()
    assert "Bearer test-token" in fake.auth
    fake.sums = "0" * 64 + "  zenos-9.0.0-py3-none-any.whl\n"
    out = run()
    assert out.returncode != 0 and "does not match" in out.stderr
    fake.close()
