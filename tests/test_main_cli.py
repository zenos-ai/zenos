import pytest

import zenos.__main__ as cli


def test_no_args_prints_usage(capsys):
    cli.main([])
    out = capsys.readouterr().out
    assert "Commands:" in out


def test_unknown_command_exits_with_code_2(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["bogus"])
    assert exc.value.code == 2
    assert "Unknown command" in capsys.readouterr().err


def test_hook_dispatches_to_hooks_run(monkeypatch):
    called = {}
    monkeypatch.setattr("zenos.connect.hooks.run", lambda event: called.setdefault("event", event))
    cli.main(["hook", "session-start"])
    assert called["event"] == "session-start"


def test_mcp_dispatches_to_mcp_server_serve(monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr("zenos.connect.mcp_server.serve", lambda: called.__setitem__("ran", True))
    cli.main(["mcp"])
    assert called["ran"] is True


def test_export_dispatches_to_export_cli_main(monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr("zenos.connect.export_cli.main", lambda: called.__setitem__("ran", True))
    cli.main(["export"])
    assert called["ran"] is True


def test_rebuild_dispatches_to_zns_rebuild_main(monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr("zenos.store.zns_rebuild.main", lambda: called.__setitem__("ran", True))
    cli.main(["rebuild"])
    assert called["ran"] is True


def test_register_dispatches_to_register_cli_main(monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr("zenos.public.register_cli.main", lambda: called.__setitem__("ran", True))
    cli.main(["register"])
    assert called["ran"] is True


def test_push_dispatches_to_push_cli_main(monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr("zenos.public.push_cli.main", lambda: called.__setitem__("ran", True))
    cli.main(["push"])
    assert called["ran"] is True


def test_publicserve_dispatches_to_public_server_main(monkeypatch):
    called = {"ran": False}
    monkeypatch.setattr("zenos.public.server.main", lambda: called.__setitem__("ran", True))
    cli.main(["publicserve"])
    assert called["ran"] is True
