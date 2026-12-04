"""Offline tests for the entity resolver, on a fixture of real labels."""

import json
import os
import time
from pathlib import Path

import pytest

from sparql_llm.entity_resolver import EntityResolver, normalise
from sparql_llm.project import get_projects

ROWS = [
    {"uri": "u:brenner", "label": "Brenner, Ernst", "type": "Person", "birth": "1856", "death": "1911"},
    {"uri": "u:brunner", "label": "Brunner, Ernst", "type": "Person"},
    {"uri": "u:adele1", "label": "Burckhardt, Adèle", "type": "Person", "birth": "1880"},
    {"uri": "u:ogi", "label": "Ogi, Adolf", "type": "Person", "birth": "1942"},
    {"uri": "u:derogis", "label": "Derogis, Sophie", "type": "Person"},
    {"uri": "u:forrer", "label": "Forrer, Ludwig", "type": "Person"},
    {"uri": "u:forrer2", "label": "Forrer-Dändliker, Ludwig", "type": "Person"},
    *[{"uri": f"u:weber{i}", "label": "Weber, Heinrich", "type": "Person", "birth": str(1800 + i)} for i in range(7)],
    *[{"uri": f"u:wx{i}", "label": f"Weber, Name{i}", "type": "Person"} for i in range(5)],
    *[{"uri": f"u:geneva{i}", "label": "Geneva", "type": "Place"} for i in range(4)],
    {"uri": "u:cf", "label": "Conseil fédéral", "type": "Group"},
    {"uri": "u:unibe", "label": "Universität Bern", "type": "Group"},
    {"uri": "u:bergen", "label": "University of Bergen", "type": "Group"},
    {"uri": "u:bern", "label": "Bern", "type": "Place"},
    {"uri": "u:zurich", "label": "Zurich", "type": "Place"},
]


@pytest.fixture
def resolver(tmp_path: Path) -> EntityResolver:
    path = tmp_path / "entity_names.json"
    path.write_text(json.dumps({"entities": ROWS}), encoding="utf-8")
    return EntityResolver(path)


def uris(resolution):
    return [c.uri for c in resolution.candidates]


def test_normalise_folds_accents_case_and_punctuation():
    assert normalise("Burckhardt, Adèle") == "burckhardt adele"
    assert normalise("  Forrer-Dändliker,  Ludwig ") == "forrer dandliker ludwig"


def test_word_order_does_not_matter(resolver):
    assert uris(resolver.resolve("Ernst Brenner")) == ["u:brenner"]


def test_accents_do_not_matter(resolver):
    assert uris(resolver.resolve("Adele Burckhardt")) == ["u:adele1"]


def test_a_typo_still_finds_the_person_first(resolver):
    assert uris(resolver.resolve("Brener Ernst"))[0] == "u:brenner"


def test_exact_matches_hide_near_misses(resolver):
    assert "u:brunner" not in uris(resolver.resolve("Ernst Brenner"))


def test_surname_alone_finds_the_person_but_not_substrings(resolver):
    assert uris(resolver.resolve("Ogi")) == ["u:ogi"]


def test_double_names_are_both_candidates(resolver):
    assert set(uris(resolver.resolve("Ludwig Forrer"))) == {"u:forrer", "u:forrer2"}


def test_homonyms_come_back_with_their_years(resolver):
    res = resolver.resolve("Heinrich Weber")
    assert res.total == 7
    assert len(res.candidates) == 7
    assert {c.years for c in res.candidates} == {f"b. {1800 + i}" for i in range(7)}


def test_many_matches_are_capped_with_the_total(resolver):
    res = resolver.resolve("Weber")
    assert len(res.candidates) == 8
    assert res.total == 12


def test_identical_place_labels_are_all_returned(resolver):
    assert len(resolver.resolve("Geneva").candidates) == 4


def test_no_match_is_an_empty_resolution(resolver):
    res = resolver.resolve("Xyzzy Quux")
    assert res.candidates == [] and res.total == 0


def test_numbers_and_dates_are_skipped(resolver):
    assert resolver.resolve("1950") is None
    assert resolver.resolve("21.08.1842") is None
    assert resolver.resolve("  ") is None


def test_missing_file_is_unavailable_not_an_error(tmp_path):
    resolver = EntityResolver(tmp_path / "absent.json")
    assert resolver.available is False
    assert resolver.resolve("Ernst Brenner") is None


def test_corrupt_file_is_unavailable(tmp_path):
    path = tmp_path / "entity_names.json"
    path.write_text("{not json", encoding="utf-8")
    assert EntityResolver(path).resolve("Ernst Brenner") is None


def test_reloads_when_file_changes(resolver, tmp_path):
    assert resolver.resolve("Ernst Brenner").candidates
    path = tmp_path / "entity_names.json"
    path.write_text(json.dumps({"entities": [{"uri": "u:new", "label": "Neu, Anna", "type": "Person"}]}), encoding="utf-8")
    later = time.time() + 5
    os.utime(path, (later, later))
    assert uris(resolver.resolve("Anna Neu")) == ["u:new"]
    assert resolver.resolve("Ernst Brenner").candidates == []


def test_tool_text_lists_candidates_with_years(resolver):
    from sparql_llm.entity_resolver import describe_for_tool

    text = describe_for_tool(resolver, "Heinrich Weber", get_projects()[0], limit=3)
    assert text.count("- <u:weber") == 3
    assert "b. 18" in text
    # Seven "Weber, Heinrich": query them all, ask the user only if the results don't decide.
    assert "AMBIGUOUS: 3 entities" in text and "ask the user" in text


def test_tool_text_filters_by_type(resolver):
    from sparql_llm.entity_resolver import describe_for_tool

    text = describe_for_tool(resolver, "Geneva", get_projects()[0], entity_type="person")
    assert "No entity matching 'Geneva'" in text


def test_tool_text_without_file_points_to_the_fallback(tmp_path):
    from sparql_llm.entity_resolver import describe_for_tool

    text = describe_for_tool(EntityResolver(tmp_path / "absent.json"), "Ernst Brenner", get_projects()[0])
    # The name format is the dataset's business (dataset.md); the hint names the label property.
    assert "not been built" in text and "sdh-short:P9" in text


def test_a_label_that_is_only_part_of_the_name_does_not_hide_the_others(resolver):
    res = resolver.resolve("University of Bern")
    assert len(res.candidates) > 1
    bern = next(c for c in res.candidates if c.uri == "u:bern")
    assert bern.match == "partial"


def test_only_partial_matches_are_marked_as_such(resolver):
    res = resolver.resolve("ETH Zürich")
    assert [c.uri for c in res.candidates] == ["u:zurich"]
    assert res.candidates[0].match == "partial"


def test_match_kinds_for_full_and_contained_names(resolver):
    assert resolver.resolve("Ernst Brenner").candidates[0].match == "exact"
    assert resolver.resolve("Ogi").candidates[0].match == "contains the name"
    assert resolver.resolve("Brener Ernst").candidates[0].match == "similar spelling"


def test_a_row_without_a_label_makes_the_file_unavailable_not_a_crash(tmp_path):
    path = tmp_path / "entity_names.json"
    path.write_text(json.dumps({"entities": [{"uri": "u:x", "type": "Person"}]}), encoding="utf-8")
    assert EntityResolver(path).resolve("Ernst Brenner") is None


def test_real_people_rank_before_placeholder_labels(tmp_path):
    path = tmp_path / "entity_names.json"
    rows = [
        {"uri": "u:q", "label": "Weber, ??", "type": "Person"},
        {"uri": "u:f", "label": "Weber, F", "type": "Person"},
        {"uri": "u:j", "label": "Weber, J.", "type": "Person"},
        {"uri": "u:otto", "label": "Weber, Otto", "type": "Person"},
        {"uri": "u:hans", "label": "Weber, Hans", "type": "Person", "birth": "1901"},
    ]
    path.write_text(json.dumps({"entities": rows}), encoding="utf-8")
    ranked = [c.uri for c in EntityResolver(path).resolve("Weber").candidates]
    assert ranked[:2] == ["u:hans", "u:otto"]
    assert set(ranked[2:]) == {"u:q", "u:f", "u:j"}


JUNOD = [
    {"uri": "u:junod", "label": "Junod, Henri", "type": "Person"},
    {"uri": "u:junod-ha", "label": "Junod, Henri-Alexandre", "type": "Person"},
    {"uri": "u:junod-anne", "label": "Junod, Anne-Marie", "type": "Person"},
]


def junod_resolver(tmp_path: Path) -> EntityResolver:
    path = tmp_path / "entity_names.json"
    path.write_text(json.dumps({"entities": JUNOD}), encoding="utf-8")
    return EntityResolver(path)


def test_an_exact_match_does_not_hide_others_carrying_the_whole_name(tmp_path):
    """'Henri Junod' is also Henri-Alexandre: the tool must not let "exact" settle it."""
    from sparql_llm.entity_resolver import describe_for_tool

    text = describe_for_tool(junod_resolver(tmp_path), "Henri Junod", get_projects()[0])
    assert "AMBIGUOUS: 2 entities" in text
    assert "VALUES ?entity { <u:junod> <u:junod-ha> }" in text
    assert "u:junod-anne" not in text


def test_one_whole_name_match_is_not_ambiguous(resolver):
    from sparql_llm.entity_resolver import describe_for_tool

    # "Ernst Brenner": one exact match; "Brunner, Ernst" is only a similar spelling.
    text = describe_for_tool(resolver, "Ernst Brenner", get_projects()[0])
    assert "AMBIGUOUS" not in text


def test_pipeline_message_marks_ambiguous_names(tmp_path):
    from sparql_llm.agent.nodes.retrieval_entities import format_entities_message

    res = junod_resolver(tmp_path).resolve("Henri Junod")
    text = format_entities_message([res], get_projects()[0])
    assert "AMBIGUOUS: 2 entities carry the name 'Henri Junod'" in text
