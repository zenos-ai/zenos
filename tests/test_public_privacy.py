from zenos.public import privacy


def test_finds_a_path():
    leaks = privacy.find_leaks("see acme/acme/views/records.py for details")
    assert any(l["kind"] == "path" for l in leaks)


def test_finds_an_email():
    leaks = privacy.find_leaks("contact dev@acme.com about this")
    assert any(l["kind"] == "email" and l["match"] == "dev@acme.com" for l in leaks)


def test_finds_a_url():
    leaks = privacy.find_leaks("see https://internal.acme.example/wiki/x for context")
    assert any(l["kind"] == "url" for l in leaks)


def test_finds_a_secret_shaped_token():
    leaks = privacy.find_leaks("key sk-abcdefgh12345678 was used")
    assert any(l["kind"] == "secret" for l in leaks)


def test_finds_a_dictionary_identifier():
    leaks = privacy.find_leaks("fixed the _internal_helper function", dictionary=["_internal_helper"])
    assert any(l["kind"] == "internal_name" and l["match"] == "_internal_helper" for l in leaks)


def test_dictionary_term_must_match_a_whole_word():
    leaks = privacy.find_leaks("fixed the _internal_helpers function", dictionary=["_internal_helper"])
    assert not any(l["kind"] == "internal_name" for l in leaks)


def test_clean_generic_text_has_no_leaks():
    assert privacy.is_clean("read the relevant code, made a targeted edit, ran the tests",
                            dictionary=["widgets", "build_scope"])


def test_is_clean_false_when_any_check_fails():
    assert not privacy.is_clean("contact dev@acme.com", dictionary=[])


def test_empty_dictionary_does_not_crash():
    assert privacy.find_leaks("plain generic text", dictionary=[]) == []
    assert privacy.find_leaks("plain generic text", dictionary=None) == []


# -------------------------------------------- Mo, 2026-12-07: common-word dictionary filtering

def _public_store_with_titles(tmp_path, common_titles, rare_titles, common_count):
    from zenos.store.schema import Store, now

    store = Store.open(tmp_path / "pub.duckdb", scope="public")
    rows = []
    for i in range(common_count):
        title = common_titles[i % len(common_titles)]
        rows.append({"id": f"public:common:{i}", "part": "public", "type": "CodeEntity", "title": title,
                     "body": "{}", "source": "test", "created_at": now(), "visibility": "normal"})
    for i, title in enumerate(rare_titles):
        rows.append({"id": f"public:rare:{i}", "part": "public", "type": "CodeEntity", "title": title,
                     "body": "{}", "source": "test", "created_at": now(), "visibility": "normal"})
    store.insert_nodes(rows)
    return store


def test_filter_drops_a_bare_word_common_in_the_public_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy, "_PUBLIC_COMMON_POOL_FLOOR", 10)
    monkeypatch.setattr(privacy, "_PUBLIC_COMMON_RATIO", 0.1)
    store = _public_store_with_titles(tmp_path, ["utils"], ["acme_internal_widget"], common_count=50)

    filtered = privacy.filter_common_dictionary_terms(["utils", "acme_internal_widget"], store)
    assert "utils" not in filtered
    assert "acme_internal_widget" in filtered
    store.close()


def test_filter_never_touches_a_multi_word_identifier_even_if_one_part_is_common(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy, "_PUBLIC_COMMON_POOL_FLOOR", 10)
    monkeypatch.setattr(privacy, "_PUBLIC_COMMON_RATIO", 0.1)
    store = _public_store_with_titles(tmp_path, ["utils"], [], common_count=50)

    # "_compute_internal_billing_total" tokenizes to several words, not just "utils" - untouched
    filtered = privacy.filter_common_dictionary_terms(["_internal_utils_total"], store)
    assert "_internal_utils_total" in filtered
    store.close()


def test_filter_keeps_everything_when_the_public_pool_is_too_small_to_trust(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy, "_PUBLIC_COMMON_POOL_FLOOR", 1000)
    store = _public_store_with_titles(tmp_path, ["utils"], [], common_count=5)
    filtered = privacy.filter_common_dictionary_terms(["utils"], store)
    assert filtered == ["utils"]
    store.close()


def test_filter_against_the_real_public_graph_keeps_a_distinguishing_term():
    """The actual measurement that picked this module's own constants: against the real public
    store, a generic word is dropped and a company-specific-looking one survives."""
    import os

    from zenos.store.schema import Store

    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "var", "public.duckdb")
    if not os.path.isfile(path):
        import pytest
        pytest.skip(f"{path} not found")
    store = Store.open(path, scope="public", read_only=True)
    filtered = privacy.filter_common_dictionary_terms(["utils", "acmezzz_distinguishing_term"], store)
    assert "utils" not in filtered
    assert "acmezzz_distinguishing_term" in filtered
    store.close()
