from zenos.connect.tool_detect import detect_tool, namespaced_session_id, normalize_payload


def test_detect_tool_defaults_to_claude_code():
    assert detect_tool({"session_id": "s1"}) == "claude_code"


def test_detect_tool_trusts_an_explicit_zenos_tool_env_var(monkeypatch):
    monkeypatch.setenv("ZENOS_TOOL", "codex")
    assert detect_tool({"session_id": "s1"}) == "codex"


def test_detect_tool_recognizes_grok_env_vars(monkeypatch):
    monkeypatch.delenv("ZENOS_TOOL", raising=False)
    monkeypatch.setenv("GROK_SESSION_ID", "abc")
    assert detect_tool({"session_id": "s1"}) == "grok_build"


def test_detect_tool_recognizes_groks_own_camelcase_shape(monkeypatch):
    monkeypatch.delenv("ZENOS_TOOL", raising=False)
    for key in list(__import__("os").environ):
        if key.startswith("GROK_"):
            monkeypatch.delenv(key, raising=False)
    assert detect_tool({"sessionId": "s1", "toolName": "Write"}) == "grok_build"


def test_normalize_payload_passes_claude_code_through_unchanged():
    data = {"session_id": "s1", "tool_name": "Write", "transcript_path": "/x.jsonl"}
    assert normalize_payload(data, "claude_code") is data


def test_normalize_payload_returns_none_without_any_session_id():
    assert normalize_payload({"tool_name": "Write"}, "claude_code") is None
    assert normalize_payload({"toolName": "Write"}, "grok_build") is None


def test_normalize_payload_translates_groks_camelcase_fields():
    grok_payload = {
        "sessionId": "s1", "toolName": "Write", "toolInput": {"file_path": "a.py"},
        "hookEventName": "PreToolUse", "workspaceRoot": "/ws",
    }
    normalized = normalize_payload(grok_payload, "grok_build")
    assert normalized["session_id"] == "s1"
    assert normalized["tool_name"] == "Write"
    assert normalized["tool_input"] == {"file_path": "a.py"}
    assert normalized["cwd"] == "/ws"
    assert normalized["transcript_path"] is None  # Grok's own payload never carries one


def test_namespaced_session_id_leaves_claude_code_unprefixed():
    """The meter's own transcript lookup matches a session's .jsonl filename to this id
    verbatim - prefixing Claude Code's own session_id would break that."""
    assert namespaced_session_id("s1", "claude_code") == "s1"


def test_namespaced_session_id_prefixes_every_other_tool():
    assert namespaced_session_id("s1", "codex") == "codex:s1"
    assert namespaced_session_id("s1", "grok_build") == "grok_build:s1"


def test_namespaced_session_id_prevents_a_collision_across_tools():
    a = namespaced_session_id("same-id", "codex")
    b = namespaced_session_id("same-id", "antigravity")
    assert a != b
