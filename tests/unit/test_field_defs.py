"""field_defs.py: the governance field definitions (standard defaults merged with KV overrides)."""
import json

import pytest

PATH = "/data_dictionary/field-defs"
STANDARD_KEYS = ["data_owner", "data_category", "pii_status", "export_classification", "service_owner",
                 "security_owner", "escalation_contacts"]


@pytest.fixture
def mod(load):
    return load("field_defs")


@pytest.fixture
def h(mod):
    return mod.FieldDefsHandler


def _fd_writes(splunkd):
    return [w for w in splunkd.writes if w[1].startswith("field_defs")]


def test_get_with_nothing_stored_returns_the_seven_standard_fields_in_order(h, run, splunkd):
    status, body = run(h, "GET", PATH, session="sk-reader")
    assert status == 200
    assert [f["_key"] for f in body["field_defs"]] == STANDARD_KEYS
    assert all(f["standard"] is True for f in body["field_defs"])
    pii = next(f for f in body["field_defs"] if f["_key"] == "pii_status")
    assert pii["type"] == "boolean"


def test_kv_override_wins_but_keeps_the_field_standard(h, run, splunkd):
    splunkd.seed("field_defs", {"_key": "data_owner", "label": "Owner (team)", "order": 5, "standard": False,
                                "hidden": True, "options": '["a", "b"]'})
    _, body = run(h, "GET", PATH)
    owner = body["field_defs"][0]
    assert owner["_key"] == "data_owner"
    assert owner["label"] == "Owner (team)" and owner["hidden"] is True and owner["standard"] is True
    assert owner["options"] == ["a", "b"], "options stored as a JSON string must come back as a list"
    # Not overridden: the default macro source survives.
    assert owner["options_source"] == {"type": "macro", "name": "data_owner_list"}


def test_custom_fields_are_listed_after_and_sorted_by_order_then_key(h, run, splunkd):
    splunkd.seed("field_defs",
                 {"_key": "zz_retention", "label": "Retention", "type": "select", "order": 15},
                 {"_key": "aa_noorder", "label": "No order"},
                 {"_key": "bb_noorder", "label": "No order either"})
    _, body = run(h, "GET", PATH)
    keys = [f["_key"] for f in body["field_defs"]]
    assert keys.index("zz_retention") == 1, "order 15 sorts between 10 and 20"
    assert keys[-2:] == ["aa_noorder", "bb_noorder"], "no order sorts last, then by key"
    custom = {f["_key"]: f for f in body["field_defs"] if not f["standard"]}
    assert set(custom) == {"zz_retention", "aa_noorder", "bb_noorder"}


def test_options_that_are_not_json_come_back_as_stored(mod):
    out = mod._kv_doc_to_def({"_key": "x", "options": "not json", "options_source": ""})
    assert out["options"] == "not json"
    assert out["options_source"] == "", "an empty string is kept as is (only None is dropped)"


def test_reader_cannot_define_a_field_and_nothing_is_written(h, run, splunkd):
    status, body = run(h, "POST", PATH + "/retention", session="sk-reader", payload={"label": "Retention"})
    assert status == 403 and body["error"] == "forbidden"
    assert _fd_writes(splunkd) == []


def test_reader_cannot_delete_a_field(h, run, splunkd):
    splunkd.seed("field_defs", {"_key": "retention", "label": "Retention"})
    status, _ = run(h, "DELETE", PATH + "/retention", session="sk-reader")
    assert status == 403
    assert _fd_writes(splunkd) == [] and "retention" in splunkd.coll("field_defs")


def test_editor_defines_a_field_with_defaults_and_json_encoded_options(h, run, splunkd):
    status, _ = run(h, "POST", PATH + "/retention", session="sk-editor",
                    payload={"options": ["30d", "1y"], "options_source": {"type": "lookup", "name": "ret"}})
    assert status == 200
    doc = splunkd.coll("field_defs")["retention"]
    assert doc["label"] == "retention" and doc["type"] == "select", "label defaults to the key, type to select"
    assert doc["standard"] is False and doc["hidden"] is False
    assert json.loads(doc["options"]) == ["30d", "1y"]
    assert json.loads(doc["options_source"]) == {"type": "lookup", "name": "ret"}
    assert doc["updated_by"] == "eddie"
    assert [w[2] for w in _fd_writes(splunkd)] == ["sk-system"]


def test_a_defined_field_reads_back_through_get(h, run, splunkd):
    run(h, "POST", PATH + "/retention", session="sk-editor",
        payload={"label": "Retention", "type": "boolean", "order": 25, "options": ["x"]})
    _, body = run(h, "GET", PATH, session="sk-reader")
    f = next(f for f in body["field_defs"] if f["_key"] == "retention")
    assert (f["label"], f["type"], f["order"], f["options"], f["standard"]) == ("Retention", "boolean", 25, ["x"], False)


def test_editor_delete_reverts_a_standard_field(h, run, splunkd):
    splunkd.seed("field_defs", {"_key": "data_owner", "label": "Renamed"})
    status, _ = run(h, "DELETE", PATH + "/data_owner", session="sk-editor")
    assert status == 200
    _, body = run(h, "GET", PATH)
    assert body["field_defs"][0]["label"] == "Data Owner"


def test_bare_key_path_from_the_wildcard_stanza(h, run, splunkd):
    run(h, "PUT", "retention", session="sk-editor", payload={"label": "R"})
    assert splunkd.coll("field_defs")["retention"]["label"] == "R"


def test_write_to_the_collection_root_is_405(h, run, splunkd):
    status, _ = run(h, "POST", PATH, session="sk-editor", payload={"label": "x"})
    assert status == 405 and _fd_writes(splunkd) == []
