from zenos.connect import mcp_server


def test_handle_initialize():
    result = mcp_server.handle({}, {"method": "initialize", "params": {}})
    assert result["serverInfo"]["name"] == "zenos"


def test_handle_tools_list_returns_graph_and_sketchpad_tools():
    result = mcp_server.handle({}, {"method": "tools/list"})
    names = {t["name"] for t in result["tools"]}
    assert names == {"graph_lookup", "team_status", "save_checkpoint", "sketchpad_get",
                     "sketchpad_submit_proposal", "sketchpad_add_comment", "sketchpad_revise_proposal",
                     "board_write", "board_read", "board_grep", "board_unfold",  # PLAN.md section 16
                     "labels_needed", "labels_save",  # section 17, 7b
                     "lessons_to_write", "lessons_save"}


def test_handle_no_workspace_returns_message(monkeypatch):
    result = mcp_server.handle(None, {"method": "tools/call", "params": {"name": "team_status"}})
    assert "No zenos workspace found" in result["content"][0]["text"]


def test_handle_graph_lookup_calls_server_and_returns_text(monkeypatch):
    monkeypatch.setattr(mcp_server.client.http_client, "get", lambda url, params=None, timeout=10:
                        {"text": "- acme/pkg/billing.py  module billing"})
    result = mcp_server.handle({}, {"method": "tools/call",
                                    "params": {"name": "graph_lookup", "arguments": {"query": "billing"}}})
    assert "billing.py" in result["content"][0]["text"]


def test_handle_team_status(monkeypatch):
    monkeypatch.setattr(mcp_server.client.http_client, "get", lambda url, params=None, timeout=10: {"text": "- bob: ..."})
    result = mcp_server.handle({}, {"method": "tools/call", "params": {"name": "team_status"}})
    assert "bob" in result["content"][0]["text"]


def test_handle_save_checkpoint_resolves_session_and_posts(monkeypatch, tmp_path):
    calls = {}

    def fake_get(url, params=None, timeout=10):
        calls["get"] = (url, params)
        return {"session_id": "s1"}

    def fake_post(url, body, timeout=10):
        calls["post"] = (url, body)
        return {}

    monkeypatch.setattr(mcp_server.client.http_client, "get", fake_get)
    monkeypatch.setattr(mcp_server.client.http_client, "post", fake_post)
    monkeypatch.setattr(mcp_server.config_mod, "repo_dirs", lambda config: {})
    monkeypatch.setattr(mcp_server.config_mod, "dev_override", lambda config: "alice")

    config = {"workspace": str(tmp_path)}
    result = mcp_server.handle(config, {"method": "tools/call",
                                        "params": {"name": "save_checkpoint", "arguments": {"where": "stopped here"}}})
    assert "Checkpoint saved" in result["content"][0]["text"]
    assert calls["post"][1]["session_id"] == "s1"
    assert calls["post"][1]["where"] == "stopped here"


def test_sketchpad_get_reads_private_sketchpad_through_local_server(monkeypatch):
    monkeypatch.setattr(mcp_server.client.http_client, "get",
        lambda url, params=None, timeout=10: {"id": "sketchpad:abc", "goal": "goal"})
    result = mcp_server.handle({"server_url": "http://127.0.0.1:8787"}, {"method": "tools/call",
        "params": {"name": "sketchpad_get", "arguments": {"sketchpad_id": "sketchpad:abc"}}})
    assert '"goal": "goal"' in result["content"][0]["text"]


def test_sketchpad_proposal_tool_submits_pending_work_without_approval(monkeypatch):
    calls = {}
    monkeypatch.setattr(mcp_server.client.http_client, "post",
        lambda url, body, timeout=10: calls.update(url=url, body=body) or {"id": "proposal:1", "status": "pending"})
    monkeypatch.setattr(mcp_server.config_mod, "dev_override", lambda config: "codex-agent")
    result = mcp_server.handle({"server_url": "http://127.0.0.1:8787"}, {"method": "tools/call",
        "params": {"name": "sketchpad_submit_proposal", "arguments": {
            "sketchpad_id": "sketchpad:abc", "summary": "reviewed evidence scope",
            "body_markdown": "## Evidence\n\nReview sources and uncertainty.",
            "pattern": {"problem_kind": "research objective", "approach": "scope evidence", "checks": "review criteria"},
        }}})
    assert '"status": "pending"' in result["content"][0]["text"]
    assert calls["body"]["author"] == "codex-agent"
    assert calls["url"].endswith("/api/sketchpads/sketchpad%3Aabc/proposals")
    assert calls["body"]["body_markdown"].startswith("## Evidence")


def test_sketchpad_discussion_and_revision_tools_use_agent_identity(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_server.client.http_client, "post",
        lambda url, body, timeout=10: calls.append((url, body)) or {"status": "recorded"})
    monkeypatch.setattr(mcp_server.config_mod, "dev_override", lambda config: "codex-agent")
    config = {"server_url": "http://127.0.0.1:8787"}
    comment = mcp_server.handle(config, {"method": "tools/call", "params": {"name": "sketchpad_add_comment",
        "arguments": {"sketchpad_id": "sketchpad:1", "proposal_id": "proposal:1",
                      "body_markdown": "I addressed your question."}}})
    revised = mcp_server.handle(config, {"method": "tools/call", "params": {"name": "sketchpad_revise_proposal",
        "arguments": {"sketchpad_id": "sketchpad:1", "proposal_id": "proposal:1",
            "summary": "Updated proposal", "body_markdown": "## Updated", "pattern": {}}}})
    assert "recorded" in comment["content"][0]["text"]
    assert "recorded" in revised["content"][0]["text"]
    assert calls[0][1]["author"] == calls[1][1]["author"] == "codex-agent"
    assert calls[0][0].endswith("/comments") and calls[1][0].endswith("/revise")


def test_handle_unknown_tool_is_an_error():
    result = mcp_server.handle({}, {"method": "tools/call", "params": {"name": "nonexistent"}})
    assert result["isError"] is True


def test_handle_ping_returns_empty_dict():
    assert mcp_server.handle({}, {"method": "ping"}) == {}


def test_handle_unknown_method_returns_none():
    assert mcp_server.handle({}, {"method": "nonexistent/method"}) is None


def test_handle_tool_error_is_caught_and_reported(monkeypatch):
    def raising_get(*a, **k):
        raise RuntimeError("server unreachable")

    monkeypatch.setattr(mcp_server.client.http_client, "get", raising_get)
    result = mcp_server.handle({}, {"method": "tools/call",
                                    "params": {"name": "graph_lookup", "arguments": {"query": "x"}}})
    assert result["isError"] is True
    assert "server unreachable" in result["content"][0]["text"]
