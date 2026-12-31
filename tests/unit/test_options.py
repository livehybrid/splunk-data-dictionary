"""options.py: dropdown suggestions from a macro or a lookup (first column, or "Name (email)")."""
import pytest


@pytest.fixture
def h(load):
    return load("options").OptionsHandler


def test_needs_macro_or_lookup(h, run, splunkd):
    status, body = run(h, "GET", "/data_dictionary/options", session="sk-reader")
    assert status == 400 and "macro=" in body["error"]
    assert splunkd.searches == []


def test_macro_name_cannot_break_out_of_its_backticks(h, run, splunkd):
    run(h, "GET", "/data_dictionary/options", session="sk-reader", query="macro=data_owner_list`%20|%20delete%20`")
    assert splunkd.searches == ["| `data_owner_list | delete `"]


def test_lookup_name_loses_its_spaces(h, run, splunkd):
    run(h, "GET", "/data_dictionary/options?lookup=export%20classification%20options", session="sk-reader")
    assert splunkd.searches == ["| inputlookup exportclassificationoptions"]


def test_name_and_email_become_one_sorted_deduplicated_label(h, run, splunkd):
    splunkd.search_results["| `operation_contacts_list`"] = [
        {"name": "Zoe", "email": "zoe@example.com"}, {"name": "Adam", "email": ""},
        {"name": "Zoe", "email": "zoe@example.com"}, {"name": "", "email": ""}, {"name": "", "email": "x@example.com"}]
    status, body = run(h, "GET", "/data_dictionary/options", session="sk-reader", query="macro=operation_contacts_list")
    assert status == 200
    assert body["options"] == [" (x@example.com)", "Adam", "Zoe (zoe@example.com)"]


@pytest.mark.parametrize("rows,want", [
    ([{"value": "b"}, {"value": "a"}, {"value": "a"}, {"value": None}, {"value": "  "}], ["a", "b"]),
    ([{"other": "x", "title": "T2"}, {"other": "y", "title": "T1"}], ["T1", "T2"]),
    ([{"first": "only"}], ["only"]),
    ([], []),
])
def test_single_column_picks_a_sensible_column(h, run, splunkd, rows, want):
    splunkd.search_results["| inputlookup opts"] = rows
    _, body = run(h, "GET", "/data_dictionary/options", session="sk-reader", query="lookup=opts")
    assert body["options"] == want


def test_search_failure_is_a_500_with_no_options(h, run, splunkd):
    splunkd.failing_searches.add("| inputlookup broken")
    status, body = run(h, "GET", "/data_dictionary/options", session="sk-reader", query="lookup=broken")
    assert status == 500 and body == {"error": "Search failed", "options": []}


def test_runs_as_the_caller(h, run, splunkd):
    run(h, "GET", "/data_dictionary/options", session="sk-reader", query="lookup=opts")
    assert {sk for m, p, sk in splunkd.calls if p.startswith("/services/search/jobs")} == {"sk-reader"}
