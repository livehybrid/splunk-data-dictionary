"""
Unit-test harness for the Data Dictionary REST handlers (ucc-app/bin), no Splunk needed.

The handlers import ``splunk.rest`` and ``splunk.persistconn.application``, which only
exist inside splunkd, and write to the KV store through ``http.client.HTTPSConnection``
(``common._kvstore_post_json``). This file puts a fake splunkd behind both:

  * ``splunk.rest.simpleRequest`` and ``HTTPSConnection`` are served by one ``FakeSplunkd``
    that keeps the KV collections, the search jobs and the saved-search dispatches in plain
    dicts and lists, and records every call with the session key it carried;
  * each handler module is loaded fresh from ucc-app/bin for every test (the handlers load
    their own copy of common.py by file path, so a shared import would leak state).

Tests assert on ``FakeSplunkd`` state (``kv``, ``writes``, ``calls``), never on anything the
handler reports about itself, and every "nothing was written" has a positive control that
the same write is seen when it is allowed.

Session keys name their caller (see USERS): ``sk-admin`` holds admin_all_objects,
``sk-editor`` holds edit_data_dictionary only, ``sk-reader`` holds neither, ``sk-system``
is the system token splunkd passes with passSystemAuth = true.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import sys
import types
from urllib.parse import parse_qs, unquote, urlparse

import pytest

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "ucc-app", "bin")
APP = "data_dictionary_for_splunk"
KV_PREFIX = "/servicesNS/nobody/%s/storage/collections/data/" % APP
MCP_KV_PREFIX = "/servicesNS/nobody/Splunk_MCP_Server/storage/collections/data/"

USERS = {
    "sk-admin": ("alice", ["admin"], ["admin_all_objects", "list_settings"]),
    "sk-editor": ("eddie", ["dd_editor"], ["edit_data_dictionary", "search"]),
    "sk-reader": ("rita", ["user"], ["search"]),
    "sk-system": ("splunk-system-user", ["admin"], ["admin_all_objects"]),
}


class Resp:
    def __init__(self, status):
        self.status = status


class FakeSplunkd:
    def __init__(self):
        self.kv = {}  # (app, collection) -> {key: doc}
        self.calls = []  # (method, path, session_key)
        self.writes = []  # (method, path, session_key, body) for every KV / dispatch write
        self.searches = []  # SPL text of every search job created
        self.search_results = {}  # SPL -> rows (default: [])
        self.failing_searches = set()
        self.dispatches = []
        self.dispatch_status = 201
        self.dispatch_body = {"sid": "sched_sid_1"}
        self.instance_type = None
        self.indexes = []
        self.context_status = 200
        self.kv_list_status = 200
        self._jobs = {}

    # ---- KV helpers for tests ----
    def coll(self, name, app=APP):
        return self.kv.setdefault((app, name), {})

    def seed(self, name, *docs, app=APP):
        c = self.coll(name, app)
        for d in docs:
            c[d["_key"]] = dict(d)

    # ---- splunk.rest.simpleRequest ----
    def simple_request(self, path, sessionKey=None, method="GET", getargs=None, postargs=None, jsonargs=None,
                       raiseAllErrors=False, **_kw):
        method = (method or "GET").upper()
        url = urlparse(path)
        p = url.path
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        q.update(getargs or {})
        self.calls.append((method, p, sessionKey))
        status, body = self._route(method, p, q, sessionKey, postargs or {}, jsonargs)
        return Resp(status), json.dumps(body).encode()

    def _route(self, method, p, q, sk, postargs, jsonargs):
        if sk not in USERS:
            return 401, {"messages": [{"type": "ERROR", "text": "call not properly authenticated"}]}
        if p == "/services/authentication/current-context":
            if self.context_status != 200:
                return self.context_status, {"messages": [{"text": "boom"}]}
            user, roles, caps = USERS[sk]
            return 200, {"entry": [{"content": {"username": user, "roles": roles, "capabilities": caps}}]}
        if p == "/services/server/info":
            return 200, {"entry": [{"content": {"instance_type": self.instance_type}}]}
        if p == "/services/data/indexes":
            return 200, {"entry": [{"name": n, "content": c} for n, c in self.indexes]}
        if p == "/services/search/jobs" and method == "POST":
            spl = postargs.get("search")
            self.searches.append(spl)
            if spl in self.failing_searches:
                return 400, {"messages": [{"text": "Error in search"}]}
            sid = "sid%d" % (len(self._jobs) + 1)
            self._jobs[sid] = spl
            return 201, {"sid": sid}
        if p.startswith("/services/search/jobs/"):
            rest_ = p[len("/services/search/jobs/"):].split("/")
            spl = self._jobs.get(rest_[0])
            if spl is None:
                return 404, {}
            if len(rest_) == 1:
                return 200, {"entry": [{"content": {"isDone": True}}]}
            return 200, {"results": self.search_results.get(spl, [])}
        if p.startswith("/servicesNS/nobody/%s/saved/searches/" % APP) and p.endswith("/dispatch"):
            name = unquote(p.split("/saved/searches/")[1][: -len("/dispatch")])
            self.dispatches.append((name, sk, dict(postargs)))
            self.writes.append(("POST", p, sk, dict(postargs)))
            return self.dispatch_status, self.dispatch_body
        for prefix, app in ((KV_PREFIX, APP), (MCP_KV_PREFIX, "Splunk_MCP_Server")):
            if p.startswith(prefix):
                return self._kv(method, app, p[len(prefix):], sk, postargs, jsonargs)
        return 404, {"messages": [{"text": "no route for %s %s in the fake" % (method, p)}]}

    def _kv(self, method, app, tail, sk, postargs, jsonargs):
        parts = tail.split("/", 1)
        coll = self.coll(parts[0], app)
        key = unquote(parts[1]) if len(parts) > 1 else None
        if method == "GET":
            if key is None:
                if self.kv_list_status != 200:
                    return self.kv_list_status, {"messages": [{"text": "KV Store is initializing"}]}
                return 200, list(coll.values())
            if key in coll:
                return 200, coll[key]
            return 404, {"messages": [{"text": "Could not find object."}]}
        if method == "DELETE" and key is not None:
            self.writes.append(("DELETE", tail, sk, None))
            if coll.pop(key, None) is None:
                return 404, {"messages": [{"text": "Could not find object."}]}
            return 200, {}
        if method == "POST":
            doc = json.loads(jsonargs) if jsonargs else json.loads(postargs.get("__json", "{}"))
            self.writes.append(("POST", tail, sk, doc))
            if key is None:
                coll[doc["_key"]] = dict(doc)
                return 201, {"_key": doc["_key"]}
            if key not in coll:
                return 404, {"messages": [{"text": "Could not find object."}]}
            coll[key] = dict(doc)
            return 200, {"_key": key}
        return 405, {}

    # ---- http.client.HTTPSConnection (common._kvstore_post_json: batch_save) ----
    def connection_class(self):
        fake = self

        class Conn:
            def __init__(self, host, port=None, timeout=None, context=None):
                self.host, self.port = host, port
                self._resp = None

            def request(self, method, path, body=None, headers=None):
                headers = headers or {}
                auth = headers.get("Authorization", "")
                sk = auth[len("Splunk "):] if auth.startswith("Splunk ") else None
                fake.calls.append((method, path, sk))
                status, out = 404, {}
                if sk not in USERS:
                    status, out = 401, {"messages": [{"text": "unauthenticated"}]}
                elif path.startswith(KV_PREFIX) and path.endswith("/batch_save") and method == "POST":
                    assert headers.get("Content-Type") == "application/json", "KV batch_save needs JSON"
                    docs = json.loads(body.decode())
                    coll_name = path[len(KV_PREFIX):].split("/")[0]
                    fake.writes.append(("POST", path[len(KV_PREFIX):], sk, docs))
                    coll = fake.coll(coll_name)
                    for d in docs:
                        coll[d["_key"]] = dict(d)
                    status, out = 200, [d["_key"] for d in docs]
                self._resp = (status, json.dumps(out).encode())

            def getresponse(self):
                status, data = self._resp
                return types.SimpleNamespace(status=status, read=lambda: data)

            def close(self):
                pass

        return Conn


class _PersistentServerConnectionApplication:
    def __init__(self, *a, **kw):
        pass


@pytest.fixture
def splunkd(monkeypatch, tmp_path):
    fake = FakeSplunkd()
    splunk = types.ModuleType("splunk")
    rest = types.ModuleType("splunk.rest")
    rest.simpleRequest = fake.simple_request
    persistconn = types.ModuleType("splunk.persistconn")
    application = types.ModuleType("splunk.persistconn.application")
    application.PersistentServerConnectionApplication = _PersistentServerConnectionApplication
    splunk.rest, splunk.persistconn, persistconn.application = rest, persistconn, application
    for name, mod in (("splunk", splunk), ("splunk.rest", rest), ("splunk.persistconn", persistconn),
                      ("splunk.persistconn.application", application)):
        monkeypatch.setitem(sys.modules, name, mod)
    # common.py binds HTTPSConnection at import, so patch before any handler loads.
    monkeypatch.setattr(http.client, "HTTPSConnection", fake.connection_class())
    monkeypatch.setenv("SPLUNK_HOME", str(tmp_path))
    (tmp_path / "var" / "log" / "splunk").mkdir(parents=True)
    fake.home = tmp_path
    return fake


@pytest.fixture
def load(splunkd):
    """load("metadata") -> a fresh copy of ucc-app/bin/metadata.py, wired to the fake splunkd."""
    def _load(name):
        spec = importlib.util.spec_from_file_location("dd_unit_" + name, os.path.join(BIN, name + ".py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    return _load


def request(method="GET", path="/", session="sk-admin", system="sk-system", query=None, payload=None, **extra):
    """The JSON splunkd hands a persistent handler (passPayload = true, passSystemAuth = true)."""
    req = {"method": method, "path_info": path, "query": query or [], "headers": {}}
    if session is not None:
        req["session"] = {"authtoken": session, "user": USERS.get(session, ("?",))[0]}
    if system is not None:
        req["system_authtoken"] = system
    if payload is not None:
        req["payload"] = payload if isinstance(payload, str) else json.dumps(payload)
    req.update(extra)
    return json.dumps(req)


def call(handler_cls, *args, **kwargs):
    """Run handler_cls().handle(request(...)) and return (status, decoded payload)."""
    out = handler_cls().handle(request(*args, **kwargs))
    return out["status"], json.loads(out["payload"])


@pytest.fixture
def req():
    return request


@pytest.fixture
def run():
    return call
