"""permissions.py (the UI's hint) and build_catalog.py (dispatching the catalogue search)."""
import pytest

SAVED_SEARCH = "Data Dictionary - Build Catalog"


@pytest.fixture
def perms(load):
    return load("permissions").PermissionsHandler


@pytest.fixture
def build(load):
    return load("build_catalog").BuildCatalogHandler


@pytest.mark.parametrize("who,user,can", [("sk-reader", "rita", False), ("sk-editor", "eddie", True),
                                          ("sk-admin", "alice", True)])
def test_permissions_reports_the_callers_rights(perms, run, splunkd, who, user, can):
    status, body = run(perms, "GET", "/data_dictionary/permissions", session=who)
    assert status == 200
    assert (body["username"], body["can_edit"], body["capability"]) == (user, can, "edit_data_dictionary")


def test_permissions_without_session_is_401(perms, run, splunkd):
    assert run(perms, "GET", "/data_dictionary/permissions", session=None, system=None)[0] == 401


def test_reader_cannot_build_the_catalogue_and_nothing_is_dispatched(build, run, splunkd):
    status, body = run(build, "POST", "/data_dictionary/build-catalog", session="sk-reader")
    assert status == 403 and body["error"] == "forbidden"
    assert splunkd.dispatches == []


def test_editor_dispatches_the_saved_search_with_the_system_token(build, run, splunkd):
    status, body = run(build, "POST", "/data_dictionary/build-catalog", session="sk-editor")
    assert status == 200 and body == {"dispatched": True, "sid": "sched_sid_1", "saved_search": SAVED_SEARCH}
    assert len(splunkd.dispatches) == 1
    name, sk, args = splunkd.dispatches[0]
    assert (name, sk, args["trigger_actions"]) == (SAVED_SEARCH, "sk-system", "0")


def test_dispatch_failure_reports_the_status_and_a_short_detail(build, run, splunkd):
    splunkd.dispatch_status = 404
    splunkd.dispatch_body = {"messages": [{"text": "x" * 2000}]}
    status, body = run(build, "POST", "/data_dictionary/build-catalog", session="sk-admin")
    assert status == 404 and body["error"] == "Failed to dispatch saved search"
    assert len(body["detail"]) == 500


def test_dispatch_non_error_non_success_status_becomes_500(build, run, splunkd):
    splunkd.dispatch_status = 302
    status, body = run(build, "POST", "/data_dictionary/build-catalog", session="sk-admin")
    assert status == 500 and body["status"] == 302


def test_build_catalog_refuses_other_methods(build, run, splunkd):
    status, _ = run(build, "DELETE", "/data_dictionary/build-catalog", session="sk-admin")
    assert status == 405 and splunkd.dispatches == []
