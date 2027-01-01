"""A company's zenos server (RELEASE_PLAN.md, R4): a key per member, the person's own key per
member, the server's own copies of several repos, backups, and the member's side (join, keys
sent with every request, the dashboard). Local only: git repos in tmp, no network."""
import http.server
import json
import os
import stat
import subprocess
import threading

import pytest

from zenos.connect import company, http_client, init, members, person, repo_sync, status_cli, team_cli, team_keys
from zenos.connect.server import create_app
from zenos.store import backup
from zenos.store.schema import Store

ADMIN = {"Authorization": "Bearer admin-token"}
GOAL = {"kind": "KPI", "text": "Checkout under 2 s", "actor": "mo"}


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})


@pytest.fixture
def company_app(tmp_path):
    store = Store.open(tmp_path / "company.duckdb", scope="private")
    config = {"org": "acme", "repos": {}, "members_required": True, "team_admin_token": "admin-token",
              "backup_dir": str(tmp_path / "backups")}
    app = create_app(config, store)
    yield app, app.test_client(), store, config
    store.close()


def add(client, name, **extra):
    return client.post("/api/team/members/add", json={"name": name, **extra}, headers=ADMIN).get_json()


def as_member(key):
    return {"Authorization": f"Bearer {key}"}


def test_only_members_reach_a_company_servers_data(company_app):
    app, client, store, config = company_app
    assert client.get("/healthz").status_code == 200 and client.get("/").status_code == 200
    refused = client.get("/api/goals")
    assert refused.status_code == 401 and "zenos join" in refused.get_json()["error"]
    assert client.post("/session/start", json={"session_id": "s"}).status_code == 401  # agents' hooks too
    alice = add(client, "Alice")
    assert alice["name"] == "alice"
    assert client.get("/api/goals", headers=as_member(alice["key"])).status_code == 200
    assert client.get("/api/team/whoami", headers=as_member(alice["key"])).get_json() == {"member": "alice",
                                                                                          "role": "member"}
    assert client.get("/api/goals", headers=as_member("a guess")).status_code == 401
    assert client.post("/api/team/members/add", json={"name": "eve"}).status_code == 401  # admin only
    assert client.post("/api/team/members/add", json={"name": "eve"}, headers=as_member(alice["key"])).status_code == 401
    assert client.post("/api/team/members/add", json={"name": "alice"}, headers=ADMIN).status_code == 409
    renewed = add(client, "alice", replace=True)
    assert client.get("/api/goals", headers=as_member(alice["key"])).status_code == 401  # the old key stops
    assert client.get("/api/goals", headers=as_member(renewed["key"])).status_code == 200
    assert [m["name"] for m in client.get("/api/team/members", headers=ADMIN).get_json()["members"]] == ["alice"]
    assert client.post("/api/team/members/remove", json={"name": "alice"}, headers=ADMIN).status_code == 200
    assert client.get("/api/goals", headers=as_member(renewed["key"])).status_code == 401
    kept = json.dumps(store.con.execute("SELECT * FROM members").fetchall(), default=str)
    assert renewed["key"] not in kept


def test_each_member_has_their_own_person_key(company_app):
    app, client, store, config = company_app
    alice, bob = add(client, "alice")["key"], add(client, "bob", manager=True)["key"]  # a manager sets KPIs
    for key, secret in ((alice, "alice-person"), (bob, "bob-person")):
        assert client.post("/api/person/register", json={"sha256": person.digest(secret)},
                           headers=as_member(key)).get_json() == {"ok": True}
    assert client.post("/api/goals", json=GOAL, headers={**as_member(bob), person.HEADER: "alice-person"}).status_code == 403
    assert client.post("/api/goals", json=GOAL, headers=as_member(bob)).status_code == 403
    assert client.post("/api/goals", json=GOAL, headers={**as_member(bob), person.HEADER: "bob-person"}).status_code == 200


def test_a_server_for_one_person_is_unchanged(tmp_path):
    store = Store.open(tmp_path / "p.duckdb", scope="private")
    client = create_app({"org": "acme", "repos": {}}, store).test_client()
    assert client.get("/api/goals").status_code == 200
    assert client.post("/api/team/members/add", json={"name": "x"}, headers=ADMIN).status_code == 404
    store.close()


def test_the_server_keeps_its_own_copies_of_several_repos_and_reads_them_again_on_change(company_app, tmp_path):
    app, client, store, config = company_app
    sources = {}
    for name in ("backend", "web"):
        work = tmp_path / f"{name}-work"
        work.mkdir()
        git("init", "-q", "-b", "main", cwd=work)
        (work / "app.py").write_text(f"def {name}_handler():\n    return 1\n")
        git("add", ".", cwd=work)
        git("commit", "-qm", "first", cwd=work)
        git("clone", "-q", "--bare", str(work), str(tmp_path / f"{name}.git"))
        git("remote", "add", "origin", str(tmp_path / f"{name}.git"), cwd=work)
        sources[name] = str(tmp_path / f"{name}.git")
    config["repo_sources"] = sources
    config["repos"].update({n: str(tmp_path / "copies" / n) for n in sources})
    lock, index = app.extensions["zenos_store_lock"], app.extensions["zenos_index_repo"]
    first = repo_sync.sync_once(config, store, lock, index)
    assert [r["ok"] and r.get("indexed") for r in first] == [True, True]
    ids = {r[0] for r in store.con.execute("SELECT id FROM nodes WHERE type = 'CodeEntity'").fetchall()}
    assert any(i.startswith("backend:") for i in ids) and any(i.startswith("web:") for i in ids)
    assert not any(r.get("indexed") for r in repo_sync.sync_once(config, store, lock, index))  # nothing new
    work = tmp_path / "backend-work"
    (work / "jobs.py").write_text("def nightly_job():\n    return 2\n")
    git("add", ".", cwd=work)
    git("commit", "-qm", "second", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    again = {r["name"]: r.get("indexed") for r in repo_sync.sync_once(config, store, lock, index)}
    assert again == {"backend": True, "web": None}
    names = json.dumps(store.con.execute("SELECT id, body FROM nodes WHERE type = 'CodeEntity'").fetchall())
    assert "nightly_job" in names
    member = add(client, "alice")["key"]
    refused = client.post("/repos", json={"name": "x", "path": str(tmp_path)}, headers=as_member(member))
    assert refused.status_code == 409  # a member's own folder never becomes the server's repo
    listed = client.get("/api/team/repos", headers=as_member(member)).get_json()["repos"]
    assert listed == [{"name": "backend", "repo": "backend"}, {"name": "web", "repo": "web"}]


def test_a_git_token_reaches_git_only_through_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENOS_GIT_TOKEN", "secret-token-value")
    env = repo_sync.git_env()
    assert "secret-token-value" not in open(env["GIT_ASKPASS"]).read()
    out = subprocess.run([env["GIT_ASKPASS"], "Password for 'https://x@github.com': "], env=env,
                         capture_output=True, text=True)
    assert out.stdout.strip() == "secret-token-value"
    failed = repo_sync.fetch("x", str(tmp_path / "missing.git"), tmp_path / "copy")
    assert not failed["ok"] and "secret-token-value" not in failed["error"]
    assert repo_sync.parse_sources(" a=https://h/a.git, b = git@h:o/b.git ,bad") == {
        "a": "https://h/a.git", "b": "git@h:o/b.git"}


def test_the_company_settings_come_from_the_environment_and_keep_the_rest(tmp_path, monkeypatch):
    monkeypatch.delenv("ZENOS_ORG", raising=False)
    with pytest.raises(SystemExit):
        company.write_config(tmp_path)
    monkeypatch.setenv("ZENOS_ORG", "acme")
    monkeypatch.setenv("ZENOS_REPOS", "backend=https://h/backend.git,web=https://h/web.git")
    monkeypatch.setenv("ZENOS_REPO_PULL_MINUTES", "30")
    path = company.write_config(tmp_path)
    config = json.loads(path.read_text())
    assert config["members_required"] and config["repos"] == {"backend": "repos/backend", "web": "repos/web"}
    assert config["repo_pull_interval_seconds"] == 1800 and config["private"] == "private.duckdb"
    config["settings"] = {"kept": True}
    path.write_text(json.dumps(config))
    monkeypatch.setenv("ZENOS_REPOS", "backend=https://h/backend.git")
    config = json.loads(company.write_config(tmp_path).read_text())
    assert config["settings"] == {"kept": True} and list(config["repos"]) == ["backend"]


def test_backups_of_a_company_server_need_the_admin_and_restore(company_app, tmp_path):
    app, client, store, config = company_app
    add(client, "alice")
    assert client.post("/api/team/backup", json={}).status_code == 401
    name = client.post("/api/team/backup", json={}, headers=ADMIN).get_json()["backup"]
    counts = backup.restore(tmp_path / "backups" / name, tmp_path / "restored.duckdb", "private")
    assert counts["members"] == 1


class Recorder:
    def __init__(self):
        self.auth = []
        rec = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok(self):
                rec.auth.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = _ok

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self._ok()

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


def test_a_joined_servers_key_goes_with_every_request_to_it_and_nowhere_else(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENOS_HOME", str(tmp_path / "home"))
    joined, other = Recorder(), Recorder()
    team_keys.save(joined.url + "/", "member-key")
    assert stat.S_IMODE(os.stat(team_keys.path()).st_mode) == 0o600
    http_client.post(joined.url + "/session/start", {})
    http_client.get(joined.url + "/api/goals")
    http_client.post(other.url + "/session/start", {})
    http_client.post(joined.url + "/x", {}, bearer="explicit")
    assert joined.auth == ["Bearer member-key", "Bearer member-key", "Bearer explicit"] and other.auth == [None]
    assert team_keys.remove(joined.url) and team_keys.key_for(joined.url) is None
    joined.httpd.shutdown()
    other.httpd.shutdown()


def test_zenos_join_keeps_a_key_only_when_the_server_accepts_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZENOS_HOME", str(tmp_path / "home"))
    answers = {"good": {"member": "alice"}, "bad": {"error": "this zenos server is for its team members"}}
    monkeypatch.setattr(http_client, "get", lambda url, bearer=None, **kw: answers[bearer])
    with pytest.raises(SystemExit):
        team_cli.join_main(["https://zenos.example"], read_key=lambda: "bad")
    assert team_keys.key_for("https://zenos.example") is None
    team_cli.join_main(["https://zenos.example/"], read_key=lambda: "good")
    assert "Joined https://zenos.example as alice" in capsys.readouterr().out
    assert team_keys.key_for("https://zenos.example:443/api") == "good"


def test_zenos_members_needs_the_admin_token(monkeypatch, capsys):
    monkeypatch.delenv("ZENOS_TEAM_ADMIN_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        team_cli.members_main(["list"])
    monkeypatch.setenv("ZENOS_TEAM_ADMIN_TOKEN", "admin-token")
    sent = []
    monkeypatch.setattr(http_client, "post", lambda url, body, bearer=None, **kw: sent.append((url, body, bearer))
                        or {"name": "alice", "key": "k"})
    team_cli.members_main(["add", "alice", "--server-url", "https://zenos.example"])
    assert sent == [("https://zenos.example/api/team/members/add", {"name": "alice", "replace": False, "manager": False}, "admin-token")]
    assert "zenos join https://zenos.example" in capsys.readouterr().out


def test_zenos_init_names_the_project_as_the_server_does(tmp_path, monkeypatch):
    work = tmp_path / "my-checkout"
    work.mkdir()
    git("init", "-q", cwd=work)
    git("remote", "add", "origin", "https://github.com/acme/backend.git", cwd=work)
    monkeypatch.setattr(http_client, "get", lambda url, **kw: {"repos": [{"name": "api", "repo": "backend"}]})
    assert init._server_repo_name("https://zenos.example", work) == {"api": "."}
    monkeypatch.setattr(http_client, "get", lambda url, **kw: {"repos": [{"name": "web", "repo": "web"}]})
    assert init._server_repo_name("https://zenos.example", work) is None


def test_the_dashboard_opens_with_the_member_key(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENOS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(status_cli, "_config", lambda: {"server_url": "https://zenos.example"})
    team_keys.save("https://zenos.example", "member key")
    opened = []
    status_cli.dashboard_main([], open_browser=opened.append)
    assert opened[0].startswith("https://zenos.example/#") and "member=member%20key" in opened[0]
