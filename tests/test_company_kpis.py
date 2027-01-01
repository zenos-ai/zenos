"""KPIs belong to a company's server (Mo, 2027-01-01): its managers set them; anyone sets
objectives, each serving one of them; agents get the objectives, each with the KPI it serves. A
person's own server sets objectives only (test_project_goals.py)."""
import pytest

from zenos.connect import person, status_cli, team_cli
from zenos.connect.server import create_app
from zenos.store.schema import Store

ADMIN = {"Authorization": "Bearer admin-token"}
KPI = "Checkout answers in under 2 s"
OBJECTIVE = "Cache the product list on the checkout page"


@pytest.fixture
def company(tmp_path):
    store = Store.open(tmp_path / "company.duckdb", scope="private")
    config = {"org": "acme", "repos": {}, "members_required": True, "team_admin_token": "admin-token"}
    client = create_app(config, store).test_client()
    people = {}
    for name, manager in (("maya", True), ("sam", False)):
        key = client.post("/api/team/members/add", json={"name": name, "manager": manager},
                          headers=ADMIN).get_json()["key"]
        client.post("/api/person/register", json={"sha256": person.digest(name + "-person")},
                    headers={"Authorization": "Bearer " + key})
        people[name] = {"Authorization": "Bearer " + key, person.HEADER: name + "-person"}
    yield client, store, people
    store.close()


def post(client, who, path, **body):
    response = client.post(path, json=body, headers=who)
    return response.status_code, response.get_json()


def test_managers_set_kpis_and_anyone_sets_objectives_that_serve_one(company):
    client, store, people = company
    maya, sam = people["maya"], people["sam"]
    assert client.get("/api/goals", headers=maya).get_json()["manager"] is True
    listed = client.get("/api/goals", headers=sam).get_json()
    assert listed["company"] is True and listed["manager"] is False

    code, answer = post(client, sam, "/api/goals", kind="KPI", text=KPI)
    assert code == 403 and "manager" in answer["error"]
    code, answer = post(client, sam, "/api/goals", text=OBJECTIVE)
    assert code == 400 and "ask a manager to add one" in answer["error"]

    code, answer = post(client, maya, "/api/goals", kind="KPI", text=KPI)
    assert code == 200
    kpi = answer["id"]
    code, answer = post(client, sam, "/api/goals", text=OBJECTIVE)
    assert code == 400 and "choose the KPI" in answer["error"] and "ask a manager" not in answer["error"]
    code, answer = post(client, sam, "/api/goals", text=OBJECTIVE, parent="kpi:none")
    assert code == 400
    code, answer = post(client, sam, "/api/goals", text=OBJECTIVE, parent=kpi)
    assert code == 200
    objective = answer["id"]
    assert store.con.execute("SELECT actor FROM audit_log WHERE target = ?", [objective]).fetchone() == ("sam",)

    goals = client.get("/api/goals", headers=sam).get_json()["goals"]
    assert [(g["type"], g["parent"]) for g in goals] == [("KPI", None), ("Objective", kpi)]
    assert goals[0]["sessions"] == []  # a KPI is not sent itself

    # agents get the objective with the KPI it serves; not the KPI on its own
    told = client.post("/session/start", json={"session_id": "a1", "dev": "sam", "task": "t"},
                       headers=sam).get_json()["context"]
    assert f"- {OBJECTIVE} (it serves the company KPI: {KPI})" in told
    assert told.count(KPI) == 1

    # a KPI is withdrawn by a manager, once no objective serves it
    assert post(client, sam, "/api/goals/withdraw", id=kpi)[0] == 403
    code, answer = post(client, maya, "/api/goals/withdraw", id=kpi)
    assert code == 400 and "withdraw them first" in answer["error"]
    assert post(client, sam, "/api/goals/withdraw", id=objective)[0] == 200
    assert post(client, maya, "/api/goals/withdraw", id=kpi)[0] == 200


def test_the_administrator_gives_and_takes_the_manager_role(company):
    client, store, people = company
    members = client.get("/api/team/members", headers=ADMIN).get_json()["members"]
    assert {m["name"]: m["role"] for m in members} == {"maya": "manager", "sam": "member"}
    assert client.post("/api/team/members/role", json={"name": "sam", "role": "manager"},
                       headers=people["maya"]).status_code == 401  # the administrator only
    assert client.post("/api/team/members/role", json={"name": "sam", "role": "boss"}, headers=ADMIN).status_code == 400
    assert client.post("/api/team/members/role", json={"name": "nobody", "role": "manager"},
                       headers=ADMIN).status_code == 404
    assert client.post("/api/team/members/role", json={"name": "sam", "role": "manager"}, headers=ADMIN).status_code == 200
    assert post(client, people["sam"], "/api/goals", kind="KPI", text=KPI)[0] == 200
    renewed = client.post("/api/team/members/add", json={"name": "sam", "replace": True}, headers=ADMIN).get_json()
    assert renewed["role"] == "manager"  # a new key keeps the role


def test_the_kpi_command_is_for_company_servers_and_objectives_have_their_own(monkeypatch, capsys):
    monkeypatch.setattr(status_cli, "_config", lambda: {"server_url": "http://s"})
    monkeypatch.setattr(status_cli, "_get", lambda config, path: {"goals": [], "company": False, "manager": False})
    with pytest.raises(SystemExit) as stop:
        status_cli.kpi_main(["list"])
    assert stop.value.code == 2 and "zenos objective add" in capsys.readouterr().err
    sent = []
    monkeypatch.setattr(status_cli, "_post", lambda config, path, body: sent.append(body) or {"id": "objective:x"})
    status_cli.objective_main(["add", "Every public function has a test"])
    assert sent == [{"kind": "Objective", "text": "Every public function has a test", "parent": None,
                     "actor": "terminal"}]
    status_cli.objective_main(["list"])
    out = capsys.readouterr().out
    assert "No objectives yet" in out and "KPI" not in out


def test_members_command_sets_a_role(monkeypatch, capsys):
    from zenos.connect import http_client
    sent = []
    monkeypatch.setenv("ZENOS_TEAM_ADMIN_TOKEN", "t")
    monkeypatch.setattr(http_client, "post", lambda url, body, bearer=None: sent.append((url, body)) or
                        {"name": body["name"], "role": body.get("role", "manager"), "key": "k"})
    team_cli.members_main(["role", "sam", "manager"])
    team_cli.members_main(["add", "bo", "--manager"])
    assert sent[0] == ("http://127.0.0.1:8787/api/team/members/role", {"name": "sam", "role": "manager"})
    assert sent[1][1] == {"name": "bo", "replace": False, "manager": True}
    out = capsys.readouterr().out
    assert "sam is now a manager" in out and "As a manager they set the company's KPIs" in out
