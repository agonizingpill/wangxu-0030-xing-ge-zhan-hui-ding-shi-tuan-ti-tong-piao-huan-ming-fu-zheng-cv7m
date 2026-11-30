"""Unit tests for partial encoding, blank-field skipping and question scoring."""
import pytest

from domain.comparison_fields import PartialClaim, normalize, partial_encoding
from domain.record_linkage import expected_information_gain, partial_select

PEOPLE = [
    {"code": "VIS-A1", "name": "Li Ma", "origin": "Ninth Studio", "contact_suffix": "0437"},
    {"code": "VIS-A2", "name": "Li Mao", "origin": "Ninth Studio", "contact_suffix": "0437"},
    {"code": "VIS-ESC", "name": "Xu Nie", "origin": "North Studio", "contact_suffix": "7856"},
]


def _history():
    rows = []
    for index in range(40):
        truth = index < 20
        flags = (index % 8 != 0, index % 7 != 0, index % 6 != 0) if truth else (
            index % 7 == 0, index % 6 == 0, index % 8 == 0)
        rows.append({"code": f"PAIR-{index:02}", "name_agrees": flags[0],
                     "origin_agrees": flags[1], "contact_agrees": flags[2], "same_person": truth})
    return rows


def test_partial_claim_requires_a_field():
    with pytest.raises(ValueError):
        PartialClaim()


def test_blank_fields_are_skipped_not_disagreements():
    claim = PartialClaim(origin="Ninth Studio", contact_suffix="0437")
    encoding = partial_encoding(claim, PEOPLE[0])
    assert encoding == (None, True, True)


def test_normalize_handles_unicode_and_padding():
    assert normalize("  Li  Ma ") == normalize("lima")
    assert normalize(None) == ""


def test_partial_select_ranks_using_only_provided_fields():
    claim = PartialClaim(origin="Ninth Studio", contact_suffix="0437")
    ranking, _digest, all_scores = partial_select(claim, PEOPLE, _history())
    codes = [candidate["code"] for candidate in ranking]
    # Name is unknown, so both near-name candidates survive on origin + contact.
    assert "VIS-A1" in codes and "VIS-A2" in codes
    # The clearly different companion never clears the gate.
    assert "VIS-ESC" not in codes
    assert all(item["agreement"][0] is None for item in all_scores)


def test_expected_gain_prefers_question_that_splits_tied_candidates():
    claim = PartialClaim(origin="Ninth Studio", contact_suffix="0437")
    options = expected_information_gain(claim, PEOPLE, _history())
    # Only the blank name field can be asked, and it has positive gain.
    assert [option["field"] for option in options] == ["name"]
    assert options[0]["expected_gain"] > 0


def test_no_question_when_every_field_is_known():
    claim = PartialClaim(name="Li Ma", origin="Ninth Studio", contact_suffix="0437")
    assert expected_information_gain(claim, PEOPLE, _history()) == []
