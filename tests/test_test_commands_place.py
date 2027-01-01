"""A test command learned in one workspace names that place's programs: an agent in another
workspace is not handed it (Mo, 2026-12-30: the next-agent run's agents were handed the history's
test venv, which they were not allowed to run)."""
import json

from zenos.connect.server import create_app
from zenos.store.schema import Store
from zenos.work import layer


def learned(store, sid, workspace, commands):
    store.insert_nodes([
        {"id": f"session:{sid}", "part": "private", "type": "Session", "title": sid,
         "body": json.dumps({"workspace": workspace}), "source": "test"},
        {"id": f"path:{sid}", "part": "private", "type": "Path", "title": sid,
         "body": json.dumps({"session_id": sid, "test_commands": commands, "updated": "2026-12-28T10:00:00"}),
         "source": "test"}])


def test_a_command_with_paths_stays_with_its_workspace_and_a_plain_one_travels(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    learned(store, "old", "/work/team", {"lib": "/work/.venv-team/bin/python -m pytest -q", "cli": "pytest -q tests"})
    assert set(layer.learned_test_commands(store)) == {"lib", "cli"}  # no workspace given: all, as before
    assert set(layer.learned_test_commands(store, "/work/team")) == {"lib", "cli"}  # the same place
    assert set(layer.learned_test_commands(store, "/elsewhere/next")) == {"cli"}  # another place
    for cmd in ("cd /work/x && pytest", "PY=/opt/py pytest", "~/venv/bin/pytest", r"C:\venv\python -m pytest"):
        assert not layer._usable_in(cmd, "/a", "/b"), cmd
    assert layer._usable_in("python -m pytest -q tests/test_x.py", "/a", "/b")
    store.close()


def test_an_agent_in_another_workspace_is_not_told_the_other_place_s_command(tmp_path):
    store = Store.open(tmp_path / "s.duckdb", scope="private")
    learned(store, "old", "/work/team", {"lib": "/work/.venv-team/bin/python -m pytest -q"})
    app = create_app({"org": "acme", "repos": {}}, store)
    http = app.test_client()
    here = http.post("/session/start", json={"session_id": "s1", "dev": "mo", "workspace": "/work/team"}).get_json()
    there = http.post("/session/start", json={"session_id": "s2", "dev": "mo", "workspace": "/next/zenos"}).get_json()
    assert "/work/.venv-team/bin/python" in (here["context"] or "") and here["test_commands"] == {
        "lib": "/work/.venv-team/bin/python -m pytest -q"}
    assert ".venv-team" not in (there["context"] or "") and there["test_commands"] == {}
    for thread in app.extensions["zenos_session_end_threads"]:
        thread.join()
    store.close()
