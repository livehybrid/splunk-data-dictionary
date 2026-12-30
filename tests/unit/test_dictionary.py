"""dictionary_query.py and dictionary.py: the catalogue rows merged with governance metadata,
which the MCP tools hand to agents. The catalogue comes from `| inputlookup
data_dictionary_catalog`; the metadata from the `metadata` KV collection."""
import pytest

CATALOG = "| inputlookup data_dictionary_catalog"
ROWS = [
    {"index": "main", "sourcetype": "access_combined", "frozenTimePeriodInSecs": "7776000"},
    {"index": "main", "sourcetype": "syslog", "frozenTimePeriodInSecs": "7776000"},
    {"Index": "security", "Sourcetype": "WinEventLog", "frozenTimePeriodInSecs": "31536000"},
    "not a row",
]


@pytest.fixture
def catalog(splunkd):
    splunkd.search_results[CATALOG] = ROWS
    splunkd.seed("metadata",
                 {"_key": "index:main", "data_owner": "platform", "pii_status": "false", "updated_by": "x"},
                 {"_key": "sourcetype:syslog", "data_owner": "network", "data_category": "infra"},
                 {"_key": "index_sourcetype:main:syslog", "pii_status": "true", "data_owner": "  "},
                 {"_key": "index:security", "updated_by": "y", "updated_at": 1})
    return splunkd


@pytest.fixture
def q(load):
    return load("dictionary_query").DictionaryQueryHandler


@pytest.fixture
def idx(load):
    return load("dictionary").DictionaryIndexHandler


def _query(run, h, **params):
    return run(h, "GET", "/data_dictionary/dictionary/query", session="sk-reader",
               query=[[k, str(v)] for k, v in params.items()])


def test_query_merges_row_then_index_then_sourcetype(q, run, catalog):
    status, body = _query(run, q, index="main", sourcetype="syslog")
    assert status == 200 and body["total"] == 1
    meta = body["results"][0]["metadata"]
    # row says pii true; its blank data_owner does not hide the index's value; the
    # sourcetype only fills what neither row nor index has.
    assert meta == {"pii_status": "true", "data_owner": "platform", "data_category": "infra"}


def test_query_drops_bookkeeping_fields(q, run, catalog):
    _, body = _query(run, q, index="main", sourcetype="access_combined")
    assert body["results"][0]["metadata"] == {"data_owner": "platform", "pii_status": "false"}


def test_query_reads_capitalised_catalogue_columns_and_skips_junk_rows(q, run, catalog):
    _, body = _query(run, q)
    assert body["total"] == 3
    sec = next(r for r in body["results"] if r["index"] == "security")
    assert sec["sourcetype"] == "WinEventLog" and sec["_key"] == "index_sourcetype:security:WinEventLog"
    assert sec["metadata"] == {}, "a document with only bookkeeping fields adds nothing"


def test_free_text_matches_metadata_values_case_insensitively(q, run, catalog):
    _, body = _query(run, q, q="INFRA")
    assert [(r["index"], r["sourcetype"]) for r in body["results"]] == [("main", "syslog")]
    # The sourcetype's data_owner is hidden by the index's, so it is not searchable either.
    _, body = _query(run, q, q="network")
    assert body["total"] == 0
    _, body = _query(run, q, query="31536000")
    assert [r["index"] for r in body["results"]] == ["security"]


@pytest.mark.parametrize("limit,want", [("0", 1), ("-5", 1), ("9999", 500), ("abc", 100), ("", 100), ("2", 2)])
def test_limit_is_clamped(q, run, catalog, limit, want):
    _, body = _query(run, q, limit=limit)
    assert body["query"]["limit"] == want


def test_offset_and_limit_page_the_results(q, run, catalog):
    _, body = _query(run, q, limit=1, offset=1)
    assert body["total"] == 3 and body["returned"] == 1
    assert body["results"][0]["sourcetype"] == "syslog"


def test_flat_returns_a_bare_array_of_flattened_rows(q, run, catalog):
    status, body = _query(run, q, index="main", flat="1")
    assert status == 200 and isinstance(body, list) and len(body) == 2
    syslog = next(r for r in body if r["sourcetype"] == "syslog")
    assert syslog["data_category"] == "infra" and syslog["pii_status"] == "true"
    assert "metadata" not in syslog


def test_query_with_no_catalogue_explains_how_to_build_it(q, run, splunkd):
    splunkd.failing_searches.add(CATALOG)
    status, body = _query(run, q)
    assert status == 200 and body["total"] == 0 and body["results"] == []
    assert "catalog saved search" in body["message"]


def test_query_passes_a_kv_failure_through(q, run, catalog):
    catalog.kv_list_status = 503
    status, body = _query(run, q)
    assert status == 503 and body["error"] == "KV metadata list failed"


def test_query_is_read_only(q, run, catalog):
    status, _ = run(q, "POST", "/data_dictionary/dictionary/query", session="sk-admin")
    assert status == 405
    assert catalog.writes == []


def test_query_without_session_is_401(q, run, catalog):
    status, _ = run(q, "GET", "/data_dictionary/dictionary/query", session=None, system=None)
    assert status == 401


# ---- /dictionary/index/<index> ----
def test_index_rows_carry_their_merge_and_where_it_came_from(idx, run, catalog):
    status, body = run(idx, "GET", "/data_dictionary/dictionary/index/main", session="sk-reader")
    assert status == 200 and body["row_count"] == 2
    syslog = next(r for r in body["rows"] if r["sourcetype"] == "syslog")
    assert syslog["metadata"] == {"pii_status": "true", "data_owner": "platform", "data_category": "infra"}
    assert syslog["metadata_sources"] == {"row": True, "index": True, "sourcetype": True}
    web = next(r for r in body["rows"] if r["sourcetype"] == "access_combined")
    assert web["metadata_sources"] == {"row": False, "index": True, "sourcetype": False}
    assert body["index_metadata"]["data_owner"] == "platform"


def test_bookkeeping_only_documents_do_not_count_as_a_source(idx, run, catalog):
    _, body = run(idx, "GET", "/data_dictionary/dictionary/index/security", session="sk-reader")
    assert body["rows"][0]["metadata_sources"]["index"] is False


def test_index_flat_folds_the_index_metadata_in_with_a_prefix(idx, run, catalog):
    _, body = run(idx, "GET", "/data_dictionary/dictionary/index/main", session="sk-reader", query=[["mcp", "true"]])
    assert isinstance(body, list) and len(body) == 2
    row = body[0]
    assert row["index_data_owner"] == "platform" and row["index_pii_status"] == "false"
    assert "index_updated_by" not in row and "index__key" not in row


def test_index_name_is_url_decoded_and_required(idx, run, catalog):
    status, body = run(idx, "GET", "/data_dictionary/dictionary/index/", session="sk-reader")
    assert status == 400 and "Index name required" in body["error"]
    catalog.search_results[CATALOG] = [{"index": "a b", "sourcetype": "x"}]
    _, body = run(idx, "GET", "/dictionary/index/a%20b", session="sk-reader")
    assert body["index"] == "a b" and body["row_count"] == 1


def test_index_without_catalogue_is_an_empty_answer_not_an_error(idx, run, splunkd):
    splunkd.failing_searches.add(CATALOG)
    status, body = run(idx, "GET", "/data_dictionary/dictionary/index/main", session="sk-reader")
    assert status == 200 and body["rows"] == [] and "catalog" in body["message"]


def test_index_is_read_only(idx, run, catalog):
    status, _ = run(idx, "DELETE", "/data_dictionary/dictionary/index/main", session="sk-admin")
    assert status == 405 and catalog.writes == []
