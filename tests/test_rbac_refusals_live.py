"""
Live RBAC refusals: every write path, for every kind of caller without
edit_data_dictionary, is refused AND leaves nothing behind.

test_mcp_live.py checks the status code of four writes by one role. That cannot
tell a handler that refuses before writing from one that writes and then answers
403, and it does not cover PUT, DELETE of a field definition, GET on the
build-catalog endpoint or a caller with no Splunk credentials at all. This file
reads the KV collections and the catalog saved search's history straight from
splunkd (as admin), a route the app's handlers never use, before and after each
refused request.

Gating as test_mcp_live.py: SPLUNK_MGMT_URL + SPLUNK_PASSWORD, else skipped.
Stdlib only.
"""
from __future__ import annotations

import base64
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

MGMT = (os.environ.get("SPLUNK_MGMT_URL") or "").rstrip("/")
PW = os.environ.get("SPLUNK_PASSWORD") or ""
ADMIN = os.environ.get("SPLUNK_USER") or "admin"
APP = "data_dictionary_for_splunk"
KV = f"/servicesNS/nobody/{APP}/storage/collections/data"
CATALOG_SEARCH = "Data Dictionary - Build Catalog"

EDIT_ROLE = "dd_rf_editor_role"
CHILD_ROLE = "dd_rf_child_role"      # inherits the editor role: capability by inheritance
BARE_ROLE = "dd_rf_bare_role"        # no imports, a capability that is not ours
USERS = {  # name -> role
    "dd_rf_user": "user",
    "dd_rf_bare": BARE_ROLE,
    "dd_rf_power": "power",
    "dd_rf_editor": EDIT_ROLE,
    "dd_rf_child": CHILD_ROLE,
}
USER_PW = "dd-RF-passw0rd!"
REFUSED_CALLERS = ["dd_rf_user", "dd_rf_bare", "dd_rf_power"]
ALLOWED_CALLERS = ["dd_rf_editor", "dd_rf_child"]
KEY = "index:rf_guarded"
FIELD = "rf_guarded_field"
ENC_KEY = urllib.parse.quote(KEY, safe="")

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

pytestmark = pytest.mark.skipif(not (MGMT and PW), reason="SPLUNK_MGMT_URL + SPLUNK_PASSWORD not set")


def req(method, path, *, user=ADMIN, pw=None, data=None, form=None, params=None, anonymous=False):
    url = MGMT + path
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    body, headers = None, {}
    if not anonymous:
        creds = f"{user}:{PW if pw is None else pw}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(creds).decode()
    if form is not None:
        body = urllib.parse.urlencode(form, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    elif method in ("POST", "PUT"):
        body = b""
    r = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, context=CTX, timeout=60) as resp:
            raw, status = resp.read().decode("utf-8", "replace"), resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode("utf-8", "replace"), e.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def as_user(name):
    return {"user": name, "pw": USER_PW}


def kv(collection):
    """Every document in an app collection, read straight from splunkd as admin."""
    st, body = req("GET", f"{KV}/{collection}", params={"output_mode": "json", "limit": 1000})
    assert st == 200, f"KV {collection} -> {st}: {str(body)[:200]}"
    return {d["_key"]: d for d in body}


def catalog_dispatches():
    """How many search jobs and history entries the catalog saved search has.
    Read as admin straight from splunkd; a dispatch made with the system token
    shows up in the job list (label = the saved search name) at once and in the
    saved search's history once the job is done."""
    st, body = req("GET", f"/servicesNS/nobody/{APP}/saved/searches/{urllib.parse.quote(CATALOG_SEARCH, safe='')}/history",
                   params={"output_mode": "json", "count": 0})
    assert st == 200, f"saved search history -> {st}: {str(body)[:200]}"
    history = len(body.get("entry", []))
    st, body = req("GET", "/services/search/jobs", params={"output_mode": "json", "count": 0})
    assert st == 200, f"search jobs -> {st}: {str(body)[:200]}"
    jobs = len([e for e in body.get("entry", []) if e["content"].get("label") == CATALOG_SEARCH])
    return history + jobs


def state():
    return {"metadata": kv("metadata"), "field_defs": kv("field_defs"), "dispatches": catalog_dispatches()}


@pytest.fixture(scope="module", autouse=True)
def env():
    req("POST", "/services/authorization/roles",
        form={"name": EDIT_ROLE, "imported_roles": "user", "capabilities": "edit_data_dictionary"})
    req("POST", "/services/authorization/roles", form={"name": CHILD_ROLE, "imported_roles": EDIT_ROLE})
    req("POST", "/services/authorization/roles", form={"name": BARE_ROLE, "capabilities": "search"})
    for name, role in USERS.items():
        st, body = req("POST", "/services/authentication/users",
                       form={"name": name, "password": USER_PW, "roles": role, "force-change-pass": "false"})
        assert st in (200, 201), f"create {name} -> {st}: {str(body)[:200]}"
    st, body = req("POST", "/services/data_dictionary/metadata/" + ENC_KEY, data={"data_owner": "original"})
    assert st == 200, body
    st, body = req("POST", "/services/data_dictionary/field-defs/" + FIELD, data={"label": "Original", "type": "select"})
    assert st == 200, body
    yield
    for name in USERS:
        req("DELETE", "/services/authentication/users/" + name)
    for role in (CHILD_ROLE, BARE_ROLE, EDIT_ROLE):
        req("DELETE", "/services/authorization/roles/" + role)
    req("DELETE", "/services/data_dictionary/metadata/" + ENC_KEY)
    req("DELETE", "/services/data_dictionary/field-defs/" + FIELD)


# Every write the app exposes: (method, path, body). A new write endpoint that is
# not in this list is not guarded by this file; the count test below pins the list
# against restmap.conf so that does not go unnoticed.
WRITES = [
    ("POST", "/services/data_dictionary/metadata/" + ENC_KEY, {"data_owner": "changed"}),
    ("PUT", "/services/data_dictionary/metadata/" + ENC_KEY, {"data_owner": "changed"}),
    ("DELETE", "/services/data_dictionary/metadata/" + ENC_KEY, None),
    ("POST", "/services/data_dictionary/metadata/index%3Arf_new", {"data_owner": "new"}),
    ("POST", "/services/data_dictionary/field-defs/" + FIELD, {"label": "Changed", "type": "select"}),
    ("PUT", "/services/data_dictionary/field-defs/" + FIELD, {"label": "Changed", "type": "select"}),
    ("DELETE", "/services/data_dictionary/field-defs/" + FIELD, None),
    ("POST", "/services/data_dictionary/field-defs/rf_new_field", {"label": "New", "type": "select"}),
    ("POST", "/services/data_dictionary/build-catalog", None),
    ("GET", "/services/data_dictionary/build-catalog", None),
]


@pytest.mark.parametrize("caller", REFUSED_CALLERS)
@pytest.mark.parametrize("method,path,data", WRITES, ids=[f"{m} {p.split('/services/data_dictionary/')[1]}" for m, p, _ in WRITES])
def test_a_caller_without_the_capability_is_refused_and_nothing_changes(caller, method, path, data):
    before = state()
    status, body = req(method, path, data=data, **as_user(caller))
    assert status == 403, f"{caller} {method} {path} -> {status}: {str(body)[:200]}"
    assert isinstance(body, dict) and body.get("capability") == "edit_data_dictionary", body
    after = state()
    assert after["metadata"] == before["metadata"], f"{caller} {method} {path} changed the metadata collection"
    assert after["field_defs"] == before["field_defs"], f"{caller} {method} {path} changed the field definitions"
    assert after["dispatches"] == before["dispatches"], f"{caller} {method} {path} dispatched the catalog search"


@pytest.mark.parametrize("caller", ALLOWED_CALLERS)
def test_positive_control_the_same_requests_work_with_the_capability(caller):
    """Without this, a 403 above could be a wrong URL or a broken fixture, not RBAC."""
    status, body = req("POST", "/services/data_dictionary/metadata/" + ENC_KEY, data={"data_owner": f"by-{caller}"}, **as_user(caller))
    assert status == 200, (status, body)
    assert kv("metadata")[KEY]["data_owner"] == f"by-{caller}"
    assert kv("metadata")[KEY]["updated_by"] == caller
    status, body = req("POST", "/services/data_dictionary/field-defs/" + FIELD, data={"label": f"By {caller}", "type": "select"}, **as_user(caller))
    assert status == 200, (status, body)
    assert kv("field_defs")[FIELD]["label"] == f"By {caller}"
    before = catalog_dispatches()
    status, body = req("POST", "/services/data_dictionary/build-catalog", **as_user(caller))
    assert status in (200, 201, 202), (status, body)
    deadline = time.time() + 40
    while time.time() < deadline and catalog_dispatches() <= before:
        time.sleep(2)
    assert catalog_dispatches() > before, "the permitted build-catalog did not dispatch the search"


@pytest.mark.parametrize("caller", REFUSED_CALLERS)
def test_autoregister_is_refused_to_a_caller_without_the_capability(caller):
    status, body = req("POST", "/services/data_dictionary/autoregister", **as_user(caller))
    assert status == 403, f"{caller} triggered a system-privileged registration: {status} {str(body)[:200]}"
    assert isinstance(body, dict) and body.get("capability") == "edit_data_dictionary", body


@pytest.mark.parametrize("caller", ALLOWED_CALLERS + [ADMIN])
def test_positive_control_autoregister_runs_for_a_capable_caller(caller):
    """Without this, the 403 above could be a wrong URL, not the check. (The MCP
    Server is absent in this job, so only the answer is checked here; that the
    KV is written or left alone is proved in test_mcp_server_live.py.)"""
    kwargs = {} if caller == ADMIN else as_user(caller)
    status, body = req("POST", "/services/data_dictionary/autoregister", **kwargs)
    assert status == 200 and isinstance(body, dict) and body.get("ok") is True, (caller, status, str(body)[:200])


def test_the_capability_is_inherited_through_imported_roles():
    status, body = req("GET", "/services/data_dictionary/permissions", **as_user("dd_rf_child"))
    assert status == 200 and body["can_edit"] is True, body


@pytest.mark.parametrize("caller", REFUSED_CALLERS)
def test_reads_stay_open_to_a_caller_without_the_capability(caller):
    for path in ("/services/data_dictionary/metadata", "/services/data_dictionary/metadata/" + ENC_KEY,
                 "/services/data_dictionary/field-defs", "/services/data_dictionary/permissions"):
        status, body = req("GET", path, **as_user(caller))
        if caller == "dd_rf_bare" and status in (401, 403):
            continue  # a role with no read capability at all may be refused by splunkd itself
        assert status == 200, (caller, path, status, str(body)[:200])
        if path.endswith("/permissions"):
            assert body["can_edit"] is False and body["username"] == caller, body


@pytest.mark.parametrize("method,path,data", WRITES[:3] + WRITES[8:9],
                         ids=["POST metadata", "PUT metadata", "DELETE metadata", "POST build-catalog"])
def test_no_credentials_or_a_wrong_password_never_reaches_the_handler(method, path, data):
    before = state()
    status, _ = req(method, path, data=data, anonymous=True)
    assert status == 401, f"anonymous {method} {path} -> {status}"
    status, _ = req(method, path, data=data, user="dd_rf_editor", pw="not-the-password")
    assert status == 401, f"wrong password {method} {path} -> {status}"
    assert state() == before


def test_the_write_list_covers_every_write_route_in_restmap():
    """Each persistent handler that can write is exercised above; a new restmap
    route that is not must be added to WRITES (or be read-only on purpose)."""
    here = os.path.dirname(os.path.abspath(__file__))
    text = open(os.path.join(here, os.pardir, "ucc-app", "default", "restmap.conf")).read()
    routes = {m.split("/")[2] for m in __import__("re").findall(r"^match\s*=\s*(\S+)", text, __import__("re").M)}
    exercised = {p.split("/")[3] for _, p, _ in WRITES}
    read_only = {"ping", "discovery", "options", "permissions", "dictionary"}
    assert routes - read_only == exercised | {"autoregister"}, f"restmap routes {sorted(routes)} vs exercised {sorted(exercised)}"
