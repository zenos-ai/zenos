import json
import sys

import pytest

from zenos.public import push_cli

GOOD_PATTERN = {"step_types": ["read", "edit"], "areas": [], "tests_run": False, "outcome": "unknown"}


def _write_zenos_json(workspace, server_url="http://company:1"):
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / ".zenos.json").write_text(json.dumps({
        "org": "acme", "server_url": server_url, "repos": {},
    }))


def _write_creds(path, username="alice", api_key="sk-pub-secret", public_url="http://public:1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"username": username, "api_key": api_key, "public_url": public_url}))


def test_push_main_fails_clearly_without_a_zenos_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["zenos push", "path:s1", "--workspace", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        push_cli.main()
    assert exc.value.code == 1
    assert "zenos init" in capsys.readouterr().err


def test_push_main_fails_clearly_without_registering_first(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "ws"
    _write_zenos_json(workspace)
    monkeypatch.setattr(sys, "argv", ["zenos push", "path:s1", "--workspace", str(workspace),
                                      "--zenos-home", str(tmp_path / "zh")])
    with pytest.raises(SystemExit) as exc:
        push_cli.main()
    assert exc.value.code == 1
    assert "zenos register" in capsys.readouterr().err


def test_push_main_is_blocked_client_side_by_a_leaking_pattern_never_reaching_push(tmp_path, monkeypatch, capsys):
    """The literal scenario Mo asked for, on the client side: a pattern containing a private
    function name must be blocked here, before any preview and before /push is ever called."""
    workspace = tmp_path / "ws"
    _write_zenos_json(workspace)
    cred_path = tmp_path / "zh" / "public_credentials.json"
    _write_creds(cred_path)
    monkeypatch.setattr("zenos.public.register_cli.credentials_path", lambda zenos_home=None: cred_path)

    leaking_pattern = {**GOOD_PATTERN, "note": "approach touched _internal_billing_total"}

    def fake_client_get(server_url, path, config, params=None, timeout=10):
        if path == "/generate_pattern":
            return {"pattern": leaking_pattern, "llm_estimate": {"cost": 0.0, "input_tokens": 0, "output_tokens": 0}}
        if path == "/privacy_dictionary":
            return {"terms": ["_internal_billing_total"]}
        raise AssertionError(f"unexpected GET {path}")

    push_was_called = {"value": False}

    def fail_if_push_called(url, body, timeout=10):
        push_was_called["value"] = True
        raise AssertionError("push must never be called once the client-side check fails")

    monkeypatch.setattr("zenos.connect.client.get", fake_client_get)
    monkeypatch.setattr("zenos.connect.http_client.post", fail_if_push_called)

    monkeypatch.setattr(sys, "argv", ["zenos push", "path:s1", "--workspace", str(workspace),
                                      "--zenos-home", str(tmp_path / "zh")])
    with pytest.raises(SystemExit) as exc:
        push_cli.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "blocked" in err
    assert "_internal_billing_total" in err
    assert push_was_called["value"] is False


def test_push_main_shows_preview_and_pushes_on_confirm(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "ws"
    _write_zenos_json(workspace)
    cred_path = tmp_path / "zh" / "public_credentials.json"
    _write_creds(cred_path)
    monkeypatch.setattr("zenos.public.register_cli.credentials_path", lambda zenos_home=None: cred_path)

    def fake_client_get(server_url, path, config, params=None, timeout=10):
        if path == "/generate_pattern":
            return {"pattern": GOOD_PATTERN, "llm_estimate": {"cost": 0.0, "input_tokens": 0, "output_tokens": 0}}
        if path == "/privacy_dictionary":
            return {"terms": []}
        raise AssertionError(f"unexpected GET {path}")

    pushed = {}

    def fake_http_post(url, body, timeout=10):
        pushed["url"], pushed["body"] = url, body
        return {"status": "pending", "id": "pattern:abc123"}

    monkeypatch.setattr("zenos.connect.client.get", fake_client_get)
    monkeypatch.setattr("zenos.connect.http_client.post", fake_http_post)
    monkeypatch.setattr("builtins.input", lambda *a: "y")

    monkeypatch.setattr(sys, "argv", ["zenos push", "path:s1", "--workspace", str(workspace),
                                      "--zenos-home", str(tmp_path / "zh")])
    push_cli.main()

    assert pushed["url"] == "http://public:1/push"
    assert pushed["body"]["username"] == "alice"
    assert pushed["body"]["api_key"] == "sk-pub-secret"
    assert pushed["body"]["pattern"] == GOOD_PATTERN
    out = capsys.readouterr().out
    assert "pending" in out


def test_push_main_with_yes_skips_the_confirmation_prompt(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    _write_zenos_json(workspace)
    cred_path = tmp_path / "zh" / "public_credentials.json"
    _write_creds(cred_path)
    monkeypatch.setattr("zenos.public.register_cli.credentials_path", lambda zenos_home=None: cred_path)

    def fake_client_get(server_url, path, config, params=None, timeout=10):
        if path == "/generate_pattern":
            return {"pattern": GOOD_PATTERN, "llm_estimate": {"cost": 0.0, "input_tokens": 0, "output_tokens": 0}}
        return {"terms": []}

    def fail_if_called(*a, **k):
        raise AssertionError("input() must not be called with --yes")

    monkeypatch.setattr("zenos.connect.client.get", fake_client_get)
    monkeypatch.setattr("zenos.connect.http_client.post",
                        lambda url, body, timeout=10: {"status": "pending", "id": "pattern:x"})
    monkeypatch.setattr("builtins.input", fail_if_called)

    import sys as _sys
    monkeypatch.setattr(_sys, "argv", ["zenos push", "path:s1", "--workspace", str(workspace), "--yes",
                                       "--zenos-home", str(tmp_path / "zh")])
    push_cli.main()


def test_push_main_reports_duplicate(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "ws"
    _write_zenos_json(workspace)
    cred_path = tmp_path / "zh" / "public_credentials.json"
    _write_creds(cred_path)
    monkeypatch.setattr("zenos.public.register_cli.credentials_path", lambda zenos_home=None: cred_path)

    def fake_client_get(server_url, path, config, params=None, timeout=10):
        if path == "/generate_pattern":
            return {"pattern": GOOD_PATTERN, "llm_estimate": {"cost": 0.0, "input_tokens": 0, "output_tokens": 0}}
        return {"terms": []}

    monkeypatch.setattr("zenos.connect.client.get", fake_client_get)
    monkeypatch.setattr("zenos.connect.http_client.post",
                        lambda url, body, timeout=10: {"status": "duplicate", "id": "pattern:x"})
    monkeypatch.setattr("builtins.input", lambda *a: "y")

    monkeypatch.setattr(sys, "argv", ["zenos push", "path:s1", "--workspace", str(workspace),
                                      "--zenos-home", str(tmp_path / "zh")])
    push_cli.main()
    assert "Already published" in capsys.readouterr().out
