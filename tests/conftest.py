import faulthandler
import os
import shutil
import sys
from pathlib import Path

import pytest

@pytest.fixture(autouse=True)
def _never_the_real_workspace(request, monkeypatch, tmp_path_factory):
    """This checkout is itself a zenos workspace (Mo, 2026-12-17), and zenos looks for .zenos.json
    in these variables and then upwards from the current folder - so a test could reach, and write
    to, the developer's own live server. Tests that go through that lookup run from elsewhere."""
    for name in ("ZENOS_WORKSPACE", "CLAUDE_PROJECT_DIR", "ZENOS_SERVER_URL"):
        monkeypatch.delenv(name, raising=False)
    # Never the developer's own Codex or Claude Code session logs (Mo, 2026-12-22).
    monkeypatch.setenv("ZENOS_AGENT_LOGS_HOME", str(tmp_path_factory.mktemp("agent_logs")))
    # Never the developer's own person key (~/.zenos/person).
    monkeypatch.setenv("ZENOS_PERSON_HOME", str(tmp_path_factory.mktemp("person") / "person"))
    # Never the developer's own team runs (~/.zenos/team-runs): read once at import, so set here.
    from zenos.work import team_run
    monkeypatch.setattr(team_run, "RUNS_HOME", tmp_path_factory.mktemp("team_runs"))
    # Never the live public graph (Mo, 2027-01-01): its address is the default, so a test that sets
    # none would reach it. Tests get a closed local port instead; ZENOS_PUBLIC_URL is dropped too.
    from zenos.connect import config as zenos_config
    from zenos.public import register_cli
    monkeypatch.delenv("ZENOS_PUBLIC_URL", raising=False)
    for module in (zenos_config, register_cli):
        monkeypatch.setattr(module, "DEFAULT_PUBLIC_URL", "http://127.0.0.1:9")
    if request.path.name.startswith(("test_connect_", "test_public_", "test_dogfood_", "test_private_", "test_research")):
        monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


# Whole-run cap (Mo, 2026-12-18): one run stalled for 12 hours. A full run takes about 20-30
# minutes; past the cap every thread's stack is printed and the run exits with an error.
RUN_CAP_SECONDS = int(os.environ.get("ZENOS_TEST_RUN_CAP", 45 * 60))
SERVER_TEST_TIMEOUT = 300  # tests that start a real server (it waits up to 300 s to be ready)


def _terminal_stderr(config):
    """pytest captures fd 2 during the run, so a dump written there would be lost. Use the
    terminal's stderr that pytest saved, when it can be found."""
    try:
        saved = config.pluginmanager.getplugin("capturemanager")._global_capturing.err.targetfd_save
        return os.fdopen(os.dup(saved), "w")
    except Exception:
        return sys.stderr


def pytest_configure(config):
    if RUN_CAP_SECONDS > 0:
        config._zenos_cap_file = _terminal_stderr(config)
        faulthandler.dump_traceback_later(RUN_CAP_SECONDS, exit=True, file=config._zenos_cap_file)


def pytest_unconfigure(config):
    faulthandler.cancel_dump_traceback_later()
