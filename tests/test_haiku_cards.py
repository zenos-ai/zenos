from zenos.build.haiku_cards import (
    SYSTEM_FILES, build_requests, clean_card, estimate_requests, parse_array,
)


def test_build_requests_groups_by_items_per_request():
    items = [(f"id{i}", f"text{i}") for i in range(25)]
    reqs = build_requests(items, SYSTEM_FILES, "files", items_per_request=20)
    assert len(reqs) == 2
    assert reqs[0]["custom_id"] == "files-000000"
    assert reqs[0]["ids"] == [f"id{i}" for i in range(20)]
    assert reqs[1]["ids"] == [f"id{i}" for i in range(20, 25)]
    assert "### id: id0\ntext0" in reqs[0]["user"]
    assert reqs[0]["system"] == SYSTEM_FILES


def test_estimate_requests_matches_cost_row_shape():
    items = [(f"id{i}", "x" * 100) for i in range(5)]
    reqs = build_requests(items, SYSTEM_FILES, "files")
    est = estimate_requests(reqs)
    assert est["requests"] == 1
    assert est["output_tokens"] == 5 * 120
    assert est["input_tokens"] > 0
    assert est["cost"] > 0


def test_parse_array_plain_json():
    arr = parse_array('[{"id": "a", "does": "x"}, {"id": "b", "does": "y"}]')
    assert arr == [{"id": "a", "does": "x"}, {"id": "b", "does": "y"}]


def test_parse_array_strips_code_fence():
    arr = parse_array('```json\n[{"id": "a", "does": "x"}]\n```')
    assert arr == [{"id": "a", "does": "x"}]


def test_parse_array_recovers_from_truncated_output():
    text = '[{"id": "a", "does": "x"}, {"id": "b", "does'  # cut off mid-object
    arr = parse_array(text)
    assert arr == [{"id": "a", "does": "x"}]


def test_parse_array_returns_none_for_garbage():
    assert parse_array("not json at all") is None
    assert parse_array("") is None


def test_clean_card_filters_invalid_areas_and_generic_concepts():
    raw = {
        "does": "parses config files",
        "areas": ["config/settings", "not-a-real-area"],
        "concepts": ["config parsing", "utils", "config parsing", "YAML LOADING", "a" * 50],
    }
    card = clean_card(raw)
    assert card["does"] == "parses config files"
    assert card["areas"] == ["config/settings"]
    assert card["concepts"] == ["config parsing", "yaml loading"]  # dedup, lowercased, "utils" dropped


def test_clean_card_defaults_area_to_other_when_none_valid():
    card = clean_card({"does": "x", "areas": ["bogus"], "concepts": ["thing one"]})
    assert card["areas"] == ["other"]


def test_clean_card_rejects_missing_does():
    assert clean_card({"areas": ["cli"], "concepts": ["x"]}) is None
    assert clean_card({}) is None
