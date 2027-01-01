import json
from unittest.mock import MagicMock

from zenos.manage.chat import ask_progress, assemble_grounding, estimate_chat_cost

_CONTEXT = [
    {"id": "session:s1", "text": "session s1 (dev alice, task T1): cost $0.05, 10 turns, ended, finished=True"},
    {"id": "checkpoint:c1", "text": "checkpoint for alice/T1: implemented billing fix"},
]


def _fake_client(answer_json_text, output_tokens=20):
    fake_client = MagicMock()
    fake_response = MagicMock()
    fake_response.usage.input_tokens = 300
    fake_response.usage.output_tokens = output_tokens
    fake_response.stop_reason = "end_turn"
    fake_response.content = [MagicMock(type="text", text=answer_json_text)]
    fake_client.messages.create.return_value = fake_response
    return fake_client


def test_assemble_grounding_includes_every_item_id_and_text():
    text = assemble_grounding(_CONTEXT)
    assert "[session:s1]" in text
    assert "finished=True" in text
    assert "[checkpoint:c1]" in text


def test_assemble_grounding_truncates_to_budget():
    items = [{"id": f"x{i}", "text": "y" * 100} for i in range(200)]
    text = assemble_grounding(items, budget_chars=500)
    assert len(text) == 500


def test_estimate_chat_cost_is_a_tiny_fraction_of_a_cent():
    estimate = estimate_chat_cost("Which tasks finished?", assemble_grounding(_CONTEXT))
    assert 0 < estimate["cost_usd"] < 0.001


def test_ask_progress_answers_grounded_and_cites_context_ids():
    fake_client = _fake_client(json.dumps({"answer": "T1 finished.", "citations": ["session:s1"]}))
    result = ask_progress("Did T1 finish?", _CONTEXT, client=fake_client)
    assert result["answer"] == "T1 finished."
    assert result["citations"] == ["session:s1"]
    assert result["capped"] is False
    assert result["cost_usd"] > 0


def test_ask_progress_says_not_in_the_graph_when_the_model_says_so():
    fake_client = _fake_client(json.dumps({"answer": "not in the graph", "citations": []}))
    result = ask_progress("What is the capital of France?", _CONTEXT, client=fake_client)
    assert result["answer"] == "not in the graph"
    assert result["citations"] == []


def test_ask_progress_defaults_to_not_in_the_graph_on_a_parse_failure():
    """A Haiku parsing bug must never be presented as a grounded answer - same safe-failure
    direction as zenos.manage.attach.check_compliance's own default."""
    fake_client = _fake_client("not json at all")
    result = ask_progress("Did T1 finish?", _CONTEXT, client=fake_client)
    assert result["answer"] == "not in the graph"
    assert result["citations"] == []


def test_ask_progress_drops_a_citation_not_given_as_a_string():
    fake_client = _fake_client(json.dumps({"answer": "x", "citations": ["session:s1", 42]}))
    result = ask_progress("q", _CONTEXT, client=fake_client)
    assert result["citations"] == ["session:s1"]


def test_ask_progress_refuses_to_call_the_model_when_the_estimate_exceeds_the_cap():
    fake_client = _fake_client(json.dumps({"answer": "x", "citations": []}))
    result = ask_progress("q", _CONTEXT, client=fake_client, cap_usd=0.0)
    assert result["capped"] is True
    assert result["cost_usd"] == 0.0
    assert "error" in result
    fake_client.messages.create.assert_not_called()


def test_ask_progress_logs_before_and_after(tmp_path):
    fake_client = _fake_client(json.dumps({"answer": "T1 finished.", "citations": ["session:s1"]}))
    log_path = tmp_path / "chat_calls.jsonl"
    ask_progress("Did T1 finish?", _CONTEXT, log_path=log_path, client=fake_client)
    lines = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert lines[0]["status"] == "submitting"
    assert lines[1]["result_type"] == "succeeded"
    assert lines[1]["answer"] == "T1 finished."


def test_ask_progress_handles_a_markdown_fenced_response():
    fake_client = _fake_client('```json\n{"answer": "T1 finished.", "citations": ["session:s1"]}\n```')
    result = ask_progress("Did T1 finish?", _CONTEXT, client=fake_client)
    assert result["answer"] == "T1 finished."
