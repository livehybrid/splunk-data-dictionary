"""common.py: request parsing and the capability test every write handler relies on."""
import json


def test_session_key_from_every_shape_splunkd_uses(load):
    c = load("common")
    assert c.get_session_key({"session": {"authtoken": "a"}}) == "a"
    assert c.get_session_key({"session": {"sessionKey": "b"}}) == "b"
    assert c.get_session_key({"sessionKey": "c"}) == "c"
    assert c.get_session_key({"headers": {"Authorization": "Splunk d"}}) == "d"
    assert c.get_session_key({"headers": {"authorization": "Splunk  e "}}) == "e"


def test_no_session_key_is_none(load):
    c = load("common")
    for req in ({}, {"session": {}}, {"headers": {"Authorization": "Bearer x"}}, {"headers": {"Authorization": "Splunk "}},
                {"session": {"authtoken": 7}}, "not a dict", None):
        assert c.get_session_key(req) is None, req


def test_system_key_preferred_for_writes_falls_back_to_the_callers(load):
    c = load("common")
    assert c.get_system_key({"system_authtoken": "sys", "session": {"authtoken": "usr"}}) == "sys"
    assert c.get_system_key({"system_authtoken": "", "session": {"authtoken": "usr"}}) == "usr"


def test_query_params_from_pairs_string_and_path(load):
    c = load("common")
    assert c.query_params({"query": [["q", "web"], ["q", "db"], ["flat", None], ["solo"]]}) == {
        "q": ["web", "db"], "flat": [""], "solo": [""]}
    assert c.query_params({"query": "index=main&limit=5"}) == {"index": ["main"], "limit": ["5"]}
    assert c.query_params({"query": b"index=main"}) == {"index": ["main"]}
    assert c.query_params({"query_string": "a=1"}) == {"a": ["1"]}
    assert c.query_params({"path_info": "/data_dictionary/dictionary/query?q=x%20y"}) == {"q": ["x y"]}
    assert c.query_params({}) == {}


def test_parse_body_json_form_and_junk(load):
    c = load("common")
    assert c.parse_body({"payload": json.dumps({"data_owner": "ops"})}) == {"data_owner": "ops"}
    assert c.parse_body({"payload": b'{"a": 1}'}) == {"a": 1}
    assert c.parse_body({"payload": "data_owner=ops&pii_status="}) == {"data_owner": "ops", "pii_status": ""}
    assert c.parse_body({"payload": "   "}) == {}
    assert c.parse_body({}) == {}
    assert c.parse_body({"payload": 42}) == {}


def test_user_can_edit_needs_the_capability_or_admin_all_objects(splunkd, load):
    c = load("common")
    assert c.user_can_edit("sk-editor") is True
    assert c.user_can_edit("sk-admin") is True
    assert c.user_can_edit("sk-reader") is False


def test_user_can_edit_fails_closed_when_current_context_fails(splunkd, load):
    c = load("common")
    splunkd.context_status = 503
    assert c.user_can_edit("sk-admin") is False
    assert c.current_context("sk-admin") == ("", [], [])


def test_forbidden_response_names_the_capability(splunkd, load):
    c = load("common")
    assert c.forbidden_if_cannot_edit("sk-editor") is None
    out = c.forbidden_if_cannot_edit("sk-reader")
    assert out["status"] == 403
    body = json.loads(out["payload"])
    assert body["error"] == "forbidden" and body["capability"] == "edit_data_dictionary"
    assert "edit_data_dictionary" in body["message"]


def test_json_response_shape(load):
    c = load("common")
    out = c.json_response({"x": 1}, status=201)
    assert out == {"status": 201, "payload": '{"x": 1}', "headers": {"Content-Type": "application/json"}}
