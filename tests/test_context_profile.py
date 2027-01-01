from zenos.connect import server as server_module
from zenos.connect.context_profile import get_context_policy
from zenos.connect.server import create_app, _checkpoint_text
from zenos.store.schema import Store


def test_full_profile_matches_existing_scope_and_checkpoint_limits():
    policy = get_context_policy("full")
    assert policy["session_context_budget_chars"] == 9000
    assert policy["scope_budget_chars"] == 9000
    assert policy["scope_max_files"] == 25
    assert policy["team_status_limit"] == 6
    assert policy["checkpoint_include_last_thought"] is True


def test_selective_profile_is_a_bounded_opt_in():
    policy = get_context_policy("selective-v1")
    assert policy["session_context_budget_chars"] < 9000
    assert policy["scope_budget_chars"] < 9000
    assert policy["scope_max_files"] < 25
    assert policy["team_status_limit"] < 6
    assert policy["checkpoint_rich_limit"] < 3000
    assert policy["checkpoint_include_last_thought"] is False
    assert get_context_policy(None) == get_context_policy("full")


def test_prompt_uses_configured_selective_scope_budget_and_file_cap(tmp_path, monkeypatch):
    store = Store.open(tmp_path / "selective.duckdb", scope="private")
    app = create_app({"org": "acme", "repos": {}}, store)
    observed = []

    def fake_build_scope(_store, prompt, **kwargs):
        observed.append(kwargs)
        return {"text": "small context", "items": [], "item_info": {}, "truncated": False}

    monkeypatch.setattr(server_module, "build_scope", fake_build_scope)
    client = app.test_client()
    client.post("/session/start", json={"session_id": "selective", "dev": "alice",
                                       "workspace": str(tmp_path), "base_commits": {},
                                       "context_profile": "selective-v1"})
    result = client.post("/prompt", json={"session_id": "selective", "prompt": "fix invoice rounding"})
    assert result.status_code == 200
    assert observed[-1]["budget_chars"] == 2400
    assert observed[-1]["max_files"] == 5
    assert observed[-1]["strict_budget"] is True
    assert observed[-1]["prioritize_requirements"] is True

    client.post("/session/start", json={"session_id": "full", "dev": "bob",
                                       "workspace": str(tmp_path), "base_commits": {}})
    client.post("/prompt", json={"session_id": "full", "prompt": "fix invoice rounding"})
    assert observed[-1]["budget_chars"] == 9000
    assert observed[-1]["max_files"] == 25
    assert observed[-1]["strict_budget"] is False
    store.close()


def test_session_start_rejects_unknown_context_profile(tmp_path):
    store = Store.open(tmp_path / "invalid-profile.duckdb", scope="private")
    client = create_app({"org": "acme", "repos": {}}, store).test_client()
    result = client.post("/session/start", json={"session_id": "invalid", "dev": "alice",
                                                  "context_profile": "unknown"})
    assert result.status_code == 400
    assert "unknown context profile" in result.get_json()["error"]
    store.close()


def test_selective_checkpoint_render_keeps_objective_evidence_and_tests_but_drops_noise():
    policy = get_context_policy("selective-v1")
    checkpoint = {
        "author": "tier_guard",
        "task": "T11",
        "task_prompts": ["objective and acceptance criteria", "intermediate update", "latest next action"],
        "rules": ["Preserve existing tests."],
        "guard_refusals": ["Do not overwrite tests."],
        "where_text": "tier guard: continue task",
        "changed": "updated policy checks",
        "open_text": "last test: pytest -q -> 12 passed",
        "next_text": "Side note (a thought mid-session, not the plan): speculative tangent",
        "files": ["acme/api.py"],
        "files_read": [{"file": f"module{i}.py", "finding": f"evidence {i}"} for i in range(6)],
    }

    text = _checkpoint_text(checkpoint, "Your last checkpoint", policy)
    assert "Task: objective and acceptance criteria / latest next action" in text
    assert "intermediate update" not in text
    assert "Preserve existing tests." in text
    assert "12 passed" in text
    assert "Side note" not in text
    assert "module3.py" in text
    assert "module4.py" not in text


def test_selective_checkpoint_budget_trims_tail_after_objective_and_test_evidence():
    policy = get_context_policy("selective-v1")
    checkpoint = {
        "author": "tier_guard", "task": "T11",
        "task_prompts": ["Objective: preserve auth behavior and pass the regression suite."],
        "rules": ["Keep existing tests."], "open_text": "pytest -q -> 12 passed",
        "where_text": "working" * 800, "files_read": [],
    }
    text = _checkpoint_text(checkpoint, "Your last checkpoint", policy)
    assert len(text) == policy["checkpoint_rich_limit"]
    assert "Objective: preserve auth behavior" in text
    assert "12 passed" in text


def test_unknown_context_profile_fails_clearly():
    import pytest

    with pytest.raises(ValueError, match="unknown context profile"):
        get_context_policy("invented")
