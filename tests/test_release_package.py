"""Release package (RELEASE_PLAN.md, R1): one version shown by the CLI, a source package with only
what a user installs from, and the installer sending Windows users to WSL."""
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)


def test_the_cli_shows_the_package_version():
    for arg in ("--version", "version"):
        out = subprocess.run([sys.executable, "-m", "zenos", arg], capture_output=True, text=True, cwd=ROOT)
        assert out.returncode == 0 and out.stdout.strip() == f"zenos {VERSION}", out.stdout + out.stderr
    assert VERSION in (ROOT / "CHANGELOG.md").read_text()


@pytest.mark.skipif(not shutil.which("uv"), reason="uv builds the packages")
def test_the_packages_hold_only_what_a_user_installs_from(tmp_path):
    done = subprocess.run(["uv", "build", "--sdist", "--wheel", "-o", str(tmp_path)], capture_output=True,
                          text=True, cwd=ROOT, env={**os.environ, "UV_OFFLINE": "1"})
    assert done.returncode == 0, done.stderr[-2000:]
    sdist = next(tmp_path.glob("*.tar.gz"))
    tops = {n.split("/")[1] for n in tarfile.open(sdist).getnames() if n.count("/") >= 1}
    assert tops <= {"zenos", "pyproject.toml", "README.md", "CHANGELOG.md", "install.sh", "PKG-INFO", ".gitignore"}, tops
    assert sdist.stat().st_size < 5_000_000
    wheel = next(tmp_path.glob("*.whl"))
    assert wheel.name.startswith(f"zenos-{VERSION}-")
    names = zipfile.ZipFile(wheel).namelist()
    assert all(n.startswith(("zenos/", f"zenos-{VERSION}.dist-info/")) for n in names)
    assert not any("__pycache__" in n for n in names)


def test_the_installer_sends_windows_users_to_wsl(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "uname").write_text("#!/bin/sh\necho MINGW64_NT-10.0\n")
    (fake / "uname").chmod(0o755)
    out = subprocess.run(["sh", str(ROOT / "install.sh")], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "ZENOS_HOME": str(tmp_path / "z")})
    assert out.returncode != 0 and "WSL" in out.stderr and not (tmp_path / "z").exists()
