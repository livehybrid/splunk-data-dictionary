"""
Upgrade from the latest GitHub release to this build, on a running Splunk.

Not collected by `pytest tests/` (the file name does not start with test_):
CI runs it on its own, in the `upgrade` job, because it installs and restarts
the app twice.

  1. Start from a Splunk with no Data Dictionary. Install the latest release
     tarball with Splunk's own `splunk install app -update 1` and restart.
  2. With the released code, through its own REST handlers: create a role that
     holds edit_data_dictionary and two users, a custom field definition and an
     override of a standard one, 57 metadata documents (index, sourcetype and
     index_sourcetype keys, colons in the key, non-ASCII and markup in the
     values), edit the data_owner_list macro (written to local/macros.conf) and
     build the catalog lookup.
  3. Install this build over it the same way and restart.

What the user stored in the KV store, the role's capability and the edited
macro must all still be there, the new handlers must read the old documents,
and the editor and viewer users must still get the right answers. The oracle is
splunkd's own KV and config REST, read directly, not through this app.

Environment: UPGRADE_FROM (the release tarball) and NEW_BUILD (this build's
tarball), SPLUNK_MGMT_URL, SPLUNK_PASSWORD, CONTAINER (default
dd_upgrade_splunk).
"""
from __future__ import annotations

import base64
import json
import os
import ssl
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

import release_skip

APP = "data_dictionary_for_splunk"
MGMT = (os.environ.get("SPLUNK_MGMT_URL") or "https://127.0.0.1:8089").rstrip("/")
PW = os.environ.get("SPLUNK_PASSWORD") or "Changeme1!"
CONTAINER = os.environ.get("CONTAINER", "dd_upgrade_splunk")
RELEASE = os.environ.get("UPGRADE_FROM", "")
NEW_BUILD = os.environ.get("NEW_BUILD", "")
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

ROLE, EDITOR, VIEWER, USER_PW = "dd_up_editor_role", "dd_up_editor", "dd_up_viewer", "dd-UP-passw0rd!"
CUSTOM = "up_tier"
MACRO = "data_owner_list"
MACRO_VALUE = 'inputlookup all_contacts.csv | eval upgrade_marker="kept" | fields *'
BULK = 55
SPECIAL = {
    "sourcetype:cisco:asa": {"data_owner": "Zo\u00eb O'Brien <b>&amp;</b>", "pii_status": "Yes", CUSTOM: "Hot"},
    "index_sourcetype:_internal:splunkd": {"export_classification": "Restricted", CUSTOM: "Cold"},
}


def _basic(user, pw):
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


def req(method, path, *, user="admin", pw=None, data=None, form=None, params=None):
    """(status, parsed-or-text). Never raises on an HTTP error."""
    url = MGMT + path
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    body, headers = None, {"Authorization": _basic(user, PW if pw is None else pw)}
    if form is not None:
        body = urllib.parse.urlencode(form, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, context=CTX, timeout=120) as resp:
            raw, status = resp.read().decode("utf-8", "replace"), resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode("utf-8", "replace"), e.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def _docker(*args, user="root", timeout=900):
    p = subprocess.run(["docker", "exec", "-u", user, CONTAINER, *args], capture_output=True, text=True,
                       timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def _tar_version(tarball):
    """[launcher] version from the app.conf inside a tarball (no extraction to disk)."""
    with tarfile.open(tarball) as t:
        names = t.getnames()
        assert all(not (n.startswith("/") or ".." in n.split("/")) for n in names), "unsafe member in " + tarball
        raw = t.extractfile(f"{APP}/default/app.conf").read().decode()
    section = None
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[launcher]" and line.replace(" ", "").startswith("version="):
            return line.split("=", 1)[1].strip()
    raise AssertionError(f"no [launcher] version in {tarball}")


KV_URL = f"/servicesNS/nobody/{APP}/storage/collections/data"


def _app_kv_reads_ok(n=3):
    ok = 0
    deadline = time.time() + 300
    while time.time() < deadline and ok < n:
        try:
            st, _ = req("GET", f"{KV_URL}/metadata", params={"output_mode": "json", "limit": 1})
        except Exception:
            st = 0
        ok = ok + 1 if st == 200 else 0
        time.sleep(5)
    assert ok >= n, "the app's KV collection never served three reads in a row"


def _wait_ready(app_expected):
    """Management API answers three times running, KV store ready, and (once the
    app is installed) its own collection serving reads."""
    deadline, good = time.time() + 900, 0
    while time.time() < deadline and good < 3:
        try:
            st, _ = req("GET", "/services/server/info", params={"output_mode": "json"})
            good = good + 1 if st == 200 else 0
        except Exception:
            good = 0
        time.sleep(5)
    assert good >= 3, "Splunk did not come back"
    while time.time() < deadline:
        try:
            st, body = req("GET", "/services/kvstore/status", params={"output_mode": "json"})
            if st == 200 and body["entry"][0]["content"]["current"]["status"] == "ready":
                break
        except Exception:
            pass
        time.sleep(5)
    else:
        raise AssertionError("KV store not ready")
    if app_expected:
        _app_kv_reads_ok()


def install(tarball, label):
    """Splunk's own update path: `splunk install app <tarball> -update 1`, then restart."""
    rc, out = _docker("sh", "-c", "mkdir -p /tmp/upgrade && chmod 777 /tmp/upgrade")
    assert rc == 0, out
    p = subprocess.run(["docker", "cp", tarball, f"{CONTAINER}:/tmp/upgrade/{label}.tar.gz"], capture_output=True,
                       text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    rc, out = _docker("/opt/splunk/bin/splunk", "install", "app", f"/tmp/upgrade/{label}.tar.gz", "-update", "1",
                      "-auth", f"admin:{PW}", user="splunk")
    assert rc == 0, f"splunk install app {label} failed: {out[-1500:]}"
    rc, out = _docker("/opt/splunk/bin/splunk", "restart", "--accept-license", "--answer-yes", "--no-prompt",
                      user="splunk")
    assert rc == 0, f"splunk restart failed: {out[-1500:]}"
    _wait_ready(app_expected=True)
    st, body = req("GET", f"/services/apps/local/{APP}", params={"output_mode": "json"})
    assert st == 200, f"{APP} not installed after {label}: {st} {str(body)[:300]}"
    return body["entry"][0]["content"].get("version")


def _wait_container_ready():
    deadline = time.time() + 900
    while time.time() < deadline:
        out = subprocess.run(["docker", "inspect", "-f", "{{.State.Health.Status}}", CONTAINER],
                             capture_output=True, text=True).stdout.strip()
        if out == "healthy":
            break
        time.sleep(6)
    else:
        raise AssertionError("container never became healthy")
    _wait_ready(app_expected=False)


def kv_docs(collection):
    st, body = req("GET", f"{KV_URL}/{collection}", params={"output_mode": "json", "limit": 1000})
    assert st == 200, f"KV read {collection} -> {st}: {str(body)[:300]}"
    return {d["_key"]: d for d in body}


def _enc(key):
    return urllib.parse.quote(key, safe="")


def seed_keys():
    return [f"index:up_idx_{i:02d}" for i in range(BULK)] + list(SPECIAL)


def _catalog_rows():
    st, body = req("GET", "/services/data_dictionary/dictionary/query", params={"flat": 1, "index": "_internal", "limit": 5})
    return body if st == 200 and isinstance(body, list) else []


@pytest.fixture(scope="module")
def upgrade():
    release_skip.skip_if_build_is_release()  # this build IS the latest release: nothing to upgrade from
    assert RELEASE and os.path.isfile(RELEASE), "set UPGRADE_FROM to the release tarball"
    assert NEW_BUILD and os.path.isfile(NEW_BUILD), "set NEW_BUILD to this build's tarball"
    out = {"release_version": _tar_version(RELEASE), "new_version": _tar_version(NEW_BUILD)}
    _wait_container_ready()

    # 1-2: the release, used through its own handlers.
    out["installed_release"] = install(RELEASE, "release")
    st, body = req("POST", "/services/authorization/roles",
                   form={"name": ROLE, "imported_roles": "user", "capabilities": "edit_data_dictionary"})
    assert st in (200, 201), f"create role -> {st}: {str(body)[:300]}"
    for u, role in ((EDITOR, ROLE), (VIEWER, "user")):
        st, body = req("POST", "/services/authentication/users",
                       form={"name": u, "password": USER_PW, "roles": role, "force-change-pass": "false"})
        assert st in (200, 201), f"create user {u} -> {st}: {str(body)[:300]}"
    st, body = req("POST", "/services/data_dictionary/field-defs/" + CUSTOM,
                   data={"label": "Up Tier", "type": "select", "options": ["Hot", "Cold", "Warm"], "order": 91})
    assert st == 200, f"custom field -> {st}: {body}"
    st, body = req("POST", "/services/data_dictionary/field-defs/data_category",
                   data={"label": "Category (renamed)", "type": "select", "standard": True, "hidden": True, "order": 20})
    assert st == 200, f"standard override -> {st}: {body}"
    for i in range(BULK):
        st, body = req("POST", "/services/data_dictionary/metadata/" + _enc(f"index:up_idx_{i:02d}"),
                       data={"data_owner": f"owner{i}", CUSTOM: "Hot" if i % 2 else "Cold"})
        assert st == 200, f"seed {i} -> {st}: {body}"
    for key, doc in SPECIAL.items():
        st, body = req("POST", "/services/data_dictionary/metadata/" + _enc(key), data=doc)
        assert st == 200, f"seed {key} -> {st}: {body}"
    st, body = req("POST", f"/servicesNS/nobody/{APP}/configs/conf-macros/{MACRO}", form={"definition": MACRO_VALUE})
    assert st == 200, f"edit macro -> {st}: {str(body)[:300]}"
    st, body = req("POST", "/services/data_dictionary/build-catalog")
    out["build_catalog_release"] = st
    deadline = time.time() + 120
    while time.time() < deadline and not _catalog_rows():
        time.sleep(5)
    out["catalog_before"] = bool(_catalog_rows())
    out["kv_before"] = kv_docs("metadata")
    out["defs_before"] = kv_docs("field_defs")
    out["handler_list_before"] = req("GET", "/services/data_dictionary/metadata")[1]

    # 3: this build over it.
    out["installed_new"] = install(NEW_BUILD, "new")
    out["kv_after"] = kv_docs("metadata")
    out["defs_after"] = kv_docs("field_defs")
    out["handler_list_after"] = req("GET", "/services/data_dictionary/metadata")
    out["handler_docs"] = {k: req("GET", "/services/data_dictionary/metadata/" + _enc(k)) for k in seed_keys()}
    out["field_defs"] = req("GET", "/services/data_dictionary/field-defs")
    out["perm_editor"] = req("GET", "/services/data_dictionary/permissions", user=EDITOR, pw=USER_PW)
    out["perm_viewer"] = req("GET", "/services/data_dictionary/permissions", user=VIEWER, pw=USER_PW)
    out["perm_admin"] = req("GET", "/services/data_dictionary/permissions")
    out["role"] = req("GET", "/services/authorization/roles/" + ROLE, params={"output_mode": "json"})
    out["macro"] = req("GET", f"/servicesNS/nobody/{APP}/configs/conf-macros/{MACRO}", params={"output_mode": "json"})
    out["catalog_after"] = bool(_catalog_rows())
    print(f"UPGRADE-OBSERVATION catalog lookup rows before={out['catalog_before']} after={out['catalog_after']} "
          f"release={out['release_version']} build={out['new_version']}", flush=True)
    out["rebuild_after"] = req("POST", "/services/data_dictionary/build-catalog")[0]
    yield out

    for u in (EDITOR, VIEWER):
        req("DELETE", "/services/authentication/users/" + u)
    req("DELETE", "/services/authorization/roles/" + ROLE)


def _diag(u):
    return (f"\nrelease {u.get('release_version')} -> build {u.get('new_version')} "
            f"(installed {u.get('installed_release')} then {u.get('installed_new')})"
            f"\nKV docs before {len(u.get('kv_before', {}))}, after {len(u.get('kv_after', {}))}"
            f"\ncatalog before {u.get('catalog_before')}, after {u.get('catalog_after')}")


def test_each_version_was_really_installed(upgrade):
    assert upgrade["installed_release"] == upgrade["release_version"], _diag(upgrade)
    assert upgrade["installed_new"] == upgrade["new_version"], _diag(upgrade)
    assert upgrade["release_version"] != upgrade["new_version"], "release and build have the same version"


def test_the_release_stored_what_the_test_relies_on(upgrade):
    # Precondition: without it every "survived" check below is vacuous.
    before = upgrade["kv_before"]
    assert set(seed_keys()) <= set(before), sorted(set(seed_keys()) - set(before))
    assert len(before) >= BULK + len(SPECIAL), _diag(upgrade)
    assert CUSTOM in upgrade["defs_before"] and "data_category" in upgrade["defs_before"], upgrade["defs_before"].keys()
    assert upgrade["build_catalog_release"] in (200, 201, 202), upgrade["build_catalog_release"]


def test_every_kv_document_survived_unchanged(upgrade):
    before, after = upgrade["kv_before"], upgrade["kv_after"]
    lost = sorted(set(before) - set(after))
    changed = sorted(k for k in before if k in after and before[k] != after[k])
    assert not lost and not changed, f"lost {lost[:5]}, changed {changed[:5]}" + _diag(upgrade)
    assert upgrade["defs_before"] == upgrade["defs_after"], "field definitions changed over the upgrade"


def test_new_handlers_read_the_old_documents(upgrade):
    status, body = upgrade["handler_list_after"]
    assert status == 200, body
    listed = {d["_key"]: d for d in body["metadata"]}
    assert set(seed_keys()) <= set(listed), sorted(set(seed_keys()) - set(listed))[:5]
    assert len(listed) == len(upgrade["kv_before"]), "the list endpoint no longer returns every document"
    for key, (st, doc) in upgrade["handler_docs"].items():
        assert st == 200, (key, st, doc)
        assert {k: v for k, v in doc.items() if not k.startswith("_") or k == "_key"} == \
            {k: v for k, v in upgrade["kv_before"][key].items() if not k.startswith("_") or k == "_key"}, key
    st, doc = upgrade["handler_docs"]["sourcetype:cisco:asa"]
    assert doc["data_owner"] == SPECIAL["sourcetype:cisco:asa"]["data_owner"]


def test_field_definitions_still_apply(upgrade):
    status, body = upgrade["field_defs"]
    assert status == 200, body
    by_key = {d["_key"]: d for d in body["field_defs"]}
    assert CUSTOM in by_key and by_key[CUSTOM].get("standard") is False, list(by_key)
    options = by_key[CUSTOM].get("options")
    options = json.loads(options) if isinstance(options, str) else options
    assert options == ["Hot", "Cold", "Warm"], by_key[CUSTOM]
    assert by_key["data_category"]["label"] == "Category (renamed)" and by_key["data_category"].get("hidden") is True


def test_the_role_keeps_its_capability_and_users_get_the_right_answers(upgrade):
    st, role = upgrade["role"]
    assert st == 200, role
    assert "edit_data_dictionary" in role["entry"][0]["content"]["capabilities"], \
        "the capability the role held is no longer defined by the upgraded app"
    assert upgrade["perm_editor"][0] == 200 and upgrade["perm_editor"][1]["can_edit"] is True, upgrade["perm_editor"]
    assert upgrade["perm_viewer"][0] == 200 and upgrade["perm_viewer"][1]["can_edit"] is False, upgrade["perm_viewer"]
    assert upgrade["perm_admin"][1]["can_edit"] is True, upgrade["perm_admin"]


def test_the_upgraded_app_still_enforces_and_allows_writes(upgrade):
    key = "index:up_idx_00"
    before = kv_docs("metadata")[key]
    st, body = req("POST", "/services/data_dictionary/metadata/" + _enc(key), user=VIEWER, pw=USER_PW,
                   data={"data_owner": "viewer-was-here"})
    assert st == 403, (st, body)
    assert kv_docs("metadata")[key] == before, "a refused write still changed the document"
    st, body = req("POST", "/services/data_dictionary/metadata/" + _enc(key), user=EDITOR, pw=USER_PW,
                   data={"data_owner": "editor-after-upgrade", CUSTOM: "Warm"})
    assert st == 200, (st, body)
    after = kv_docs("metadata")[key]
    assert after["data_owner"] == "editor-after-upgrade" and after["updated_by"] == EDITOR, after
    assert len(kv_docs("metadata")) == len(upgrade["kv_before"]), "the write created a duplicate instead of updating"


def test_the_edited_macro_in_local_survived(upgrade):
    st, body = upgrade["macro"]
    assert st == 200, body
    assert body["entry"][0]["content"]["definition"] == MACRO_VALUE


def test_the_built_catalog_lookup_survived(upgrade):
    assert upgrade["catalog_before"], "precondition: the release built no catalog" + _diag(upgrade)
    assert upgrade["catalog_after"], "the upgrade wiped the catalog lookup; nothing rebuilds it (no schedule)" + _diag(upgrade)


def test_the_catalog_can_be_rebuilt_after_the_upgrade(upgrade):
    assert upgrade["rebuild_after"] in (200, 201, 202), upgrade["rebuild_after"]
    deadline = time.time() + 120
    while time.time() < deadline and not _catalog_rows():
        time.sleep(5)
    assert _catalog_rows(), "no catalog rows after rebuilding on the upgraded app" + _diag(upgrade)
