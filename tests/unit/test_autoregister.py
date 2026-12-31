"""autoregister.py: registers the app's MCP tools in the Splunk MCP Server's KV store.

It runs with the system token, so the caller's own rights are the only gate: a refused
caller must write nothing, and every call leaves one audit line."""
import json
import os

import pytest

SIG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                   "ucc-app", "appserver", "static", "tool_input_payload_signatures.json")


@pytest.fixture
def mod(load):
    return load("autoregister")


def _mcp_writes(splunkd):
    return [w for w in splunkd.writes if w[1].startswith(("mcp_tools", "mcp_tools_enabled"))]


def _audit(splunkd):
    p = splunkd.home / "var" / "log" / "splunk" / "data_dictionary_autoregister.log"
    return p.read_text().splitlines() if p.exists() else []


def test_reader_is_refused_writes_nothing_and_is_audited(mod, run, splunkd):
    status, body = run(mod.AutoRegisterHandler, "POST", "/data_dictionary/autoregister", session="sk-reader")
    assert status == 403 and body["capability"] == "edit_data_dictionary"
    assert _mcp_writes(splunkd) == []
    lines = _audit(splunkd)
    assert len(lines) == 1 and "REFUSED" in lines[0] and "'rita'" in lines[0]


def test_no_session_is_refused(mod, run, splunkd):
    status, _ = run(mod.AutoRegisterHandler, "POST", "/data_dictionary/autoregister", session=None)
    assert status == 403 and _mcp_writes(splunkd) == []


def test_enterprise_upserts_every_tool_under_its_advertised_name(mod, run, splunkd):
    with open(SIG) as fh:
        tools = json.load(fh)
    status, body = run(mod.AutoRegisterHandler, "POST", "/data_dictionary/autoregister", session="sk-editor")
    assert status == 200 and body["ok"] is True and body["action"] == "kv_upsert"
    stored = splunkd.coll("mcp_tools", app="Splunk_MCP_Server")
    enabled = splunkd.coll("mcp_tools_enabled", app="Splunk_MCP_Server")
    assert set(stored) == {t["tool_id"] for t in tools}
    assert set(enabled) == {mod.mcp_name(t) for t in tools}
    for t in tools:
        assert enabled[mod.mcp_name(t)]["tool_id"] == t["tool_id"]
    assert {w[2] for w in _mcp_writes(splunkd)} == {"sk-system"}
    assert "ALLOWED" in _audit(splunkd)[0]


def test_second_run_updates_in_place(mod, run, splunkd):
    run(mod.AutoRegisterHandler, "POST", "/data_dictionary/autoregister", session="sk-admin")
    n = len(splunkd.coll("mcp_tools", app="Splunk_MCP_Server"))
    run(mod.AutoRegisterHandler, "POST", "/data_dictionary/autoregister", session="sk-admin")
    assert len(splunkd.coll("mcp_tools", app="Splunk_MCP_Server")) == n


def test_cloud_is_skipped(mod, run, splunkd):
    splunkd.instance_type = "cloud"
    status, body = run(mod.AutoRegisterHandler, "POST", "/data_dictionary/autoregister", session="sk-admin")
    assert status == 200 and body["instance_type"] == "cloud" and "skipped" in body["action"]
    assert _mcp_writes(splunkd) == []


@pytest.mark.parametrize("tool,want", [
    ({"name": "data_dictionary_query", "_meta": {"name_prefix": "data_dictionary"}}, "data_dictionary_query"),
    ({"name": "query", "_meta": {"name_prefix": "dd"}}, "dd_query"),
    ({"name": "query", "_meta": {"name_prefix": " ", "external_app_id": "app"}}, "app_query"),
    ({"name": "query", "_meta": {}}, "query"),
    ({"name": "query"}, "query"),
])
def test_mcp_name_mirrors_the_mcp_server(mod, tool, want):
    assert mod.mcp_name(tool) == want
