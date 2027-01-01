"""Sorting short texts by meaning (zenos.share.meaning): the examples are data, not word lists."""

import pytest

from zenos.share import meaning



def test_team_coordination_is_told_from_facts_about_the_code_without_shared_words():
    texts = ["Agent 3 is on the payments part; stay out of it",      # no word of the old list in most of these
             "I'll go after you finish the migration",
             "handing over: my part is finished",
             "cart_total takes prices in cents not euros",
             "uploads larger than 10 MB are rejected by the proxy"]
    assert meaning.is_kind(texts, "coordination") == [True, True, True, False, False]


def test_a_rule_the_user_set_is_told_from_a_one_off_request():
    texts = ["never delete user data without a backup", "no paid model call without my go",
             "dates are always stored in UTC", "please make the logo bigger", "why is the page slow?",
             "first have a look at the folder"]
    assert meaning.is_kind(texts, "standing_rule") == [True, True, True, False, False, False]


def test_every_kind_has_examples_on_both_sides():
    for kind, sets in meaning.examples().items():
        assert len(sets["yes"]) >= 8 and len(sets["no"]) >= 8, kind
