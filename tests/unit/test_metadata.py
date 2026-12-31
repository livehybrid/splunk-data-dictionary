"""metadata.py: governance metadata CRUD over the `metadata` KV collection.

Writes are gated by edit_data_dictionary (or admin_all_objects) and then made with the
system token, because the collection ACL is admin-only. Every refusal is checked against
the fake KV's write log, with the allowed case as the positive control.
"""
import time

import pytest

PATH = "/data_dictionary/metadata"


@pytest.fixture
def h(load):
    return load("metadata").MetadataHandler


def _metadata_writes(splunkd):
    return [w for w in splunkd.writes if w[1].startswith("metadata")]


def test_missing_session_key_is_401(h, run, splunkd):
    status, body = run(h, "GET", PATH, session=None, system=None)
    assert status == 401 and body == {"error": "Missing session key"}
    assert splunkd.calls == []


def test_list_returns_every_document(h, run, splunkd):
    splunkd.seed("metadata", {"_key": "index:main", "data_owner": "ops"}, {"_key": "sourcetype:syslog"})
    status, body = run(h, "GET", PATH, session="sk-reader")
    assert status == 200
    assert sorted(d["_key"] for d in body["metadata"]) == ["index:main", "sourcetype:syslog"]


def test_list_passes_a_kv_error_through(h, run, splunkd):
    splunkd.kv_list_status = 503
    status, body = run(h, "GET", PATH)
    assert status == 503 and "initializing" in str(body)


def test_write_to_the_collection_root_is_405(h, run, splunkd):
    status, _ = run(h, "POST", PATH, payload={"data_owner": "x"})
    assert status == 405
    assert _metadata_writes(splunkd) == []


def test_get_of_an_unknown_key_is_an_empty_document(h, run, splunkd):
    status, body = run(h, "GET", PATH + "/index%3Anope", session="sk-reader")
    assert (status, body) == (200, {"_key": "index:nope"})


def test_get_of_a_known_key(h, run, splunkd):
    splunkd.seed("metadata", {"_key": "index:main", "data_owner": "ops"})
    status, body = run(h, "GET", PATH + "/index:main", session="sk-reader")
    assert status == 200 and body["data_owner"] == "ops"


def test_reader_cannot_save_and_nothing_is_written(h, run, splunkd):
    status, body = run(h, "POST", PATH + "/index:main", session="sk-reader", payload={"data_owner": "mallory"})
    assert status == 403 and body["capability"] == "edit_data_dictionary"
    assert _metadata_writes(splunkd) == []
    assert splunkd.coll("metadata") == {}


@pytest.mark.parametrize("who", ["sk-editor", "sk-admin"])
def test_editor_save_shapes_the_document(h, run, splunkd, who):
    before = int(time.time())
    status, _ = run(h, "PUT", PATH + "/index_sourcetype%3Amain%3Aaccess_combined", session=who,
                    payload={"data_owner": "web team", "pii_status": "true", "_key": "index:other"})
    assert status == 200
    doc = splunkd.coll("metadata")["index_sourcetype:main:access_combined"]
    # The key comes from the path (decoded), never from the body.
    assert doc["_key"] == "index_sourcetype:main:access_combined"
    assert "index:other" not in splunkd.coll("metadata")
    assert doc["data_owner"] == "web team" and doc["pii_status"] == "true"
    assert doc["updated_by"] == {"sk-editor": "eddie", "sk-admin": "alice"}[who]
    assert before <= doc["updated_at"] <= int(time.time())


def test_save_is_made_with_the_system_token_not_the_callers(h, run, splunkd):
    run(h, "POST", PATH + "/index:main", session="sk-editor", payload={"data_owner": "ops"})
    writes = _metadata_writes(splunkd)
    assert len(writes) == 1 and writes[0][2] == "sk-system", writes


def test_save_is_an_upsert(h, run, splunkd):
    splunkd.seed("metadata", {"_key": "index:main", "data_owner": "old", "data_category": "logs"})
    run(h, "POST", PATH + "/index:main", session="sk-editor", payload={"data_owner": "new"})
    doc = splunkd.coll("metadata")["index:main"]
    assert doc["data_owner"] == "new"
    assert "data_category" not in doc, "a save replaces the whole document (the page sends every field)"


def test_reader_cannot_delete_and_the_document_stays(h, run, splunkd):
    splunkd.seed("metadata", {"_key": "index:main", "data_owner": "ops"})
    status, _ = run(h, "DELETE", PATH + "/index:main", session="sk-reader")
    assert status == 403
    assert _metadata_writes(splunkd) == []
    assert "index:main" in splunkd.coll("metadata")


def test_editor_delete_uses_the_system_token(h, run, splunkd):
    splunkd.seed("metadata", {"_key": "index:main", "data_owner": "ops"})
    status, _ = run(h, "DELETE", PATH + "/index:main", session="sk-editor")
    assert status == 200
    assert "index:main" not in splunkd.coll("metadata")
    assert [w[2] for w in _metadata_writes(splunkd)] == ["sk-system"]


def test_unknown_method_on_a_key_is_405(h, run, splunkd):
    status, _ = run(h, "PATCH", PATH + "/index:main", session="sk-editor")
    assert status == 405
    assert _metadata_writes(splunkd) == []


def test_bare_metadata_prefix_is_also_understood(h, run, splunkd):
    run(h, "POST", "/metadata/sourcetype:syslog", session="sk-editor", payload={"data_owner": "net"})
    assert splunkd.coll("metadata")["sourcetype:syslog"]["data_owner"] == "net"


def test_a_crash_is_a_500_with_the_error(h, run, splunkd, monkeypatch):
    import splunk.rest

    def boom(*a, **k):
        raise RuntimeError("splunkd went away")
    monkeypatch.setattr(splunk.rest, "simpleRequest", boom)
    status, body = run(h, "GET", PATH, session="sk-reader")
    assert status == 500 and "splunkd went away" in body["error"]
