from __future__ import annotations

import json

import pytest

from zenos.connect.server import create_app
from zenos.store.schema import Store


@pytest.fixture
def sketchpad_client(tmp_path):
    with Store.open(tmp_path / "private.duckdb", "private") as private:
        with Store.open(tmp_path / "public.duckdb", "public", read_only=False) as public:
            app = create_app({"org": "test", "repos": {}, "zenos_home": str(tmp_path / "home")},
                             private, public)
            yield app.test_client(), private


def _create(client):
    return client.post("/api/sketchpads", json={
        "title": "Local graph collaboration", "goal": "Check the local merge path",
        "acceptance_criteria": ["Owner approves", "Public graph receives a generic pattern"],
        "owner": "mo",
    })


def _proposal(client, sketchpad_id, pattern=None):
    return client.post(f"/api/sketchpads/{sketchpad_id}/proposals", json={
        "author": "agent-1", "summary": "Used a focused local workflow",
        "pattern": pattern or {"problem_kind": "bug: graph sync", "approach": "read -> edit -> run_tests",
                              "checks": "2 test runs", "areas": ["database"], "outcome": "finished"},
    })


def test_private_sketchpad_draft_and_proposal_stay_local_until_owner_approves(sketchpad_client):
    client, private = sketchpad_client
    created = _create(client)
    assert created.status_code == 201
    sketchpad_id = created.json["id"]
    assert created.json["visibility"] == "private"
    proposal = _proposal(client, sketchpad_id)
    assert proposal.status_code == 201
    detail = client.get(f"/api/sketchpads/{sketchpad_id}").json
    assert detail["readme"].startswith("# Local graph collaboration")
    assert detail["proposals"][0]["status"] == "pending"
    types = {row[0] for row in private.con.execute(
        "SELECT DISTINCT type FROM nodes WHERE part='private'").fetchall()}
    assert {"Sketchpad", "Proposal", "ProposalRevision"} <= types


def test_only_owner_can_approve_and_approve_requires_local_merge_credentials(sketchpad_client):
    client, _ = sketchpad_client
    sketchpad_id = _create(client).json["id"]
    proposal_id = _proposal(client, sketchpad_id).json["id"]
    denied = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/approve",
                         json={"actor": "agent-1"})
    assert denied.status_code == 403
    missing = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/approve",
                          json={"actor": "mo"})
    assert missing.status_code == 503


def test_owner_approval_pushes_then_accepts_only_sanitized_pattern(sketchpad_client, tmp_path, monkeypatch):
    client, private = sketchpad_client
    home = tmp_path / "home"
    home.mkdir()
    (home / "public_credentials.json").write_text(json.dumps({
        "username": "mo", "api_key": "test-key", "public_url": "http://127.0.0.1:8989",
    }))
    monkeypatch.setenv("ZENOS_PUBLIC_ADMIN_TOKEN", "admin-test")
    import zenos.connect.sketchpads as sketchpads
    calls = []

    def fake_post(url, payload, timeout=10, *, bearer=None):
        calls.append((url, payload, bearer))
        if url.endswith("/push"):
            return {"id": "pattern:accepted-draft", "status": "pending"}
        return {"id": "pattern:accepted-draft", "status": "accepted"}

    monkeypatch.setattr(sketchpads.http_client, "post", fake_post)
    sketchpad_id = _create(client).json["id"]
    proposal_id = _proposal(client, sketchpad_id).json["id"]
    client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/comments", json={
        "author": "mo", "body_markdown": "Private note: please explain the evidence boundary.",
    })
    approved = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/approve",
                           json={"actor": "mo"})
    assert approved.status_code == 200
    assert approved.json == {"id": proposal_id, "status": "merged", "public_pattern_id": "pattern:accepted-draft"}
    assert calls[0][0].endswith("/push") and calls[0][1]["username"] == "mo"
    assert calls[1][0].endswith("/patterns/pattern:accepted-draft/accept")
    assert calls[1][2] == "admin-test"
    assert calls[0][1]["pattern"] == {
        "problem_kind": "bug: graph sync", "approach": "read -> edit -> run_tests",
        "checks": "2 test runs", "areas": ["database"], "outcome": "finished",
    }
    assert "body_markdown" not in calls[0][1]["pattern"]
    assert "Private note" not in json.dumps(calls[0][1])
    saved = client.get(f"/api/sketchpads/{sketchpad_id}").json["proposals"][0]
    assert saved["status"] == "merged"
    assert private.con.execute("SELECT COUNT(*) FROM nodes WHERE part='public'").fetchone()[0] == 0
    private_proposal = json.loads(private.get_node(proposal_id)["body"])
    assert private_proposal["status"] == "merged"


def test_proposal_privacy_check_blocks_before_public_push(sketchpad_client, tmp_path, monkeypatch):
    client, private = sketchpad_client
    private.insert_nodes([{"id": "code:secret", "part": "private", "type": "CodeEntity",
                           "title": "AcmeBilling", "body": "{}"}])
    home = tmp_path / "home"
    home.mkdir()
    (home / "public_credentials.json").write_text(json.dumps({"username": "mo", "api_key": "x"}))
    monkeypatch.setenv("ZENOS_PUBLIC_ADMIN_TOKEN", "admin-test")
    import zenos.connect.sketchpads as sketchpads
    calls = []
    monkeypatch.setattr(sketchpads.http_client, "post", lambda *a, **k: calls.append(a))
    sketchpad_id = _create(client).json["id"]
    proposal_id = _proposal(client, sketchpad_id, {
        "problem_kind": "AcmeBilling bug", "approach": "read -> edit", "checks": "one test",
    }).json["id"]
    blocked = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/approve",
                          json={"actor": "mo"})
    assert blocked.status_code == 422
    assert blocked.json["leaks"][0]["kind"] == "internal_name"
    assert calls == []


def test_initial_release_rejects_public_visibility(sketchpad_client):
    client, _ = sketchpad_client
    response = client.post("/api/sketchpads", json={"title": "public", "goal": "goal",
        "acceptance_criteria": ["done"], "visibility": "public"})
    assert response.status_code == 400


def test_discussion_and_revisions_are_private_graph_records_until_owner_accepts(sketchpad_client):
    client, private = sketchpad_client
    sketchpad_id = _create(client).json["id"]
    proposal_id = _proposal(client, sketchpad_id).json["id"]
    comment = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/comments", json={
        "author": "mo", "body_markdown": "Please **define the evidence cutoff** and record uncertainty.",
    })
    assert comment.status_code == 201 and comment.json["role"] == "user"
    revised = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/revise", json={
        "author": "codex-agent", "summary": "Focused evidence review",
        "body_markdown": "## Evidence\n\n- Record search date\n- Report uncertainty",
        "pattern": {"problem_kind": "research process", "approach": "scope -> review -> report",
                    "checks": "verify evidence and uncertainty"},
    })
    assert revised.status_code == 200 and revised.json["revision"] == 2
    detail = client.get(f"/api/sketchpads/{sketchpad_id}").json
    proposal = detail["proposals"][0]
    assert proposal["status"] == "pending"
    assert len(proposal["revisions"]) == 2
    assert proposal["discussion"][0]["body_markdown"].startswith("Please **define")
    graph_types = {row[0] for row in private.con.execute(
        "SELECT DISTINCT type FROM nodes WHERE part='private'").fetchall()}
    assert {"Sketchpad", "Proposal", "ProposalRevision", "Discussion"} <= graph_types
    assert private.con.execute("SELECT COUNT(*) FROM nodes WHERE part='public'").fetchone()[0] == 0


def test_proposal_cannot_be_discussed_after_merge(sketchpad_client, tmp_path, monkeypatch):
    client, _ = sketchpad_client
    home = tmp_path / "home"
    home.mkdir()
    (home / "public_credentials.json").write_text(json.dumps({
        "username": "mo", "api_key": "test-key", "public_url": "http://127.0.0.1:8989",
    }))
    monkeypatch.setenv("ZENOS_PUBLIC_ADMIN_TOKEN", "admin-test")
    import zenos.connect.sketchpads as sketchpads
    monkeypatch.setattr(sketchpads.http_client, "post", lambda url, payload, timeout=10, *, bearer=None:
        {"id": "pattern:accepted", "status": "accepted"} if "/accept" in url else
        {"id": "pattern:accepted", "status": "pending"})
    sketchpad_id = _create(client).json["id"]
    proposal_id = _proposal(client, sketchpad_id).json["id"]
    accepted = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/approve", json={"actor": "mo"})
    assert accepted.status_code == 200
    closed = client.post(f"/api/sketchpads/{sketchpad_id}/proposals/{proposal_id}/comments", json={
        "author": "mo", "body_markdown": "This discussion is now closed.",
    })
    assert closed.status_code == 409
