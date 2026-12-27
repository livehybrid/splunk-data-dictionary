"""Self-registration endpoint for the Data Dictionary's MCP tools, fired by
app.conf [triggers] when tools.conf is (re)loaded (install / enable / upgrade).

Cloud vs Enterprise aware:
  * Splunk Cloud (server/info instance_type == "cloud"): a native synced-apps
    registrar already registers MCP tools on install, so this no-ops.
  * Splunk Enterprise (instance_type is None / not "cloud"): older MCP servers have
    no tool_registration endpoint and no native registrar, so register the tools by
    upserting them into the Splunk MCP Server's mcp_tools + mcp_tools_enabled KV
    collections from this app's signatures file. Idempotent (full-doc replace by _key).

Also callable directly (POST /services/data_dictionary/autoregister) as a one-shot.
Runs with passSystemAuth=true (system session key), so the CALLER is checked before
anything is written: it needs edit_data_dictionary (or admin_all_objects), the same
test every other write handler in this app applies (common.user_can_edit).
"""
import importlib.util
import json
import os
import time
import urllib.parse

from splunk.persistconn.application import PersistentServerConnectionApplication

try:
    import splunk.rest as rest
except Exception:  # pragma: no cover - only importable inside splunkd
    rest = None

_bin_dir = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("common", os.path.join(_bin_dir, "common.py"))
common = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(common)

APP = "data_dictionary_for_splunk"
SIG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "appserver", "static", "tool_input_payload_signatures.json")
KV = "/servicesNS/nobody/Splunk_MCP_Server/storage/collections/data"


def _audit(line):
    """One line per call in $SPLUNK_HOME/var/log/splunk/data_dictionary_autoregister.log
    (who called, allowed or refused). Never raises: the log must not break a reload."""
    try:
        path = os.path.join(os.environ.get("SPLUNK_HOME", "/opt/splunk"), "var", "log", "splunk",
                            "data_dictionary_autoregister.log")
        with open(path, "a") as fh:
            fh.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), line))
    except Exception:  # noqa: BLE001
        pass


def _status(resp):
    try:
        return int(getattr(resp, "status", resp.get("status") if isinstance(resp, dict) else 500))
    except Exception:
        return 500


def _instance_type(sk):
    resp, content = rest.simpleRequest(
        "/services/server/info?output_mode=json", sessionKey=sk, method="GET", raiseAllErrors=False)
    try:
        return (json.loads(content).get("entry") or [{}])[0].get("content", {}).get("instance_type")
    except Exception:
        return None


def _post(sk, url, doc):
    # simpleRequest may RAISE on 4xx even with raiseAllErrors=False; swallow it and
    # signal "needs fallback" with None.
    try:
        resp, _ = rest.simpleRequest(url, sessionKey=sk, method="POST",
                                     jsonargs=json.dumps(doc), raiseAllErrors=False)
        return _status(resp)
    except Exception:
        return None


def _upsert(sk, collection, key, doc):
    enc = urllib.parse.quote(key, safe="")
    st = _post(sk, f"{KV}/{collection}/{enc}", doc)   # update existing
    if st is not None and st < 400:
        return st
    return _post(sk, f"{KV}/{collection}", doc) or 0  # insert new (doc carries _key)


def mcp_name(tool):
    """The name the MCP Server will advertise for this tool, and therefore the
    _key it looks the tool up by in mcp_tools_enabled on tools/call.

    Mirrors Tool._convert_from_new_schema in the MCP Server: the stored `name` is
    prefixed with `_meta.name_prefix` (falling back to `_meta.external_app_id`)
    unless it already carries that prefix. Registering the enabled row under the
    bare `name` instead makes tools/list advertise a name that tools/call then
    rejects with -32004 Tool not found.
    """
    meta = tool.get("_meta") or {}
    prefix = meta.get("name_prefix")
    if not isinstance(prefix, str) or not prefix.strip():
        prefix = meta.get("external_app_id") or ""
    prefix = prefix.strip()
    name = tool.get("name") or ""
    if prefix and not name.startswith(prefix + "_"):
        return prefix + "_" + name
    return name


def _register_kv(sk):
    with open(SIG) as fh:
        tools = json.load(fh)
    out = []
    for t in tools:
        tid = t["tool_id"]
        name = mcp_name(t)
        doc = dict(t)
        doc["_key"] = tid
        s1 = _upsert(sk, "mcp_tools", tid, doc)
        s2 = _upsert(sk, "mcp_tools_enabled", name,
                     {"_key": name, "tool_id": tid, "collision_ids": []})
        out.append({"name": name, "mcp_tools": s1, "enabled": s2})
    return out


class AutoRegisterHandler(PersistentServerConnectionApplication):
    def __init__(self, command_line=None, command_arg=None):
        super(AutoRegisterHandler, self).__init__()

    def handle(self, in_string):
        try:
            req = json.loads(in_string) if in_string else {}
            caller_key = common.get_session_key(req)
            who, roles, caps = common.current_context(caller_key) if caller_key else ("", [], [])
            allowed = common.EDIT_CAPABILITY in caps or "admin_all_objects" in caps
            _audit("%s autoregister user=%r session_user=%r roles=%r method=%r allowed=%s" % (
                "ALLOWED" if allowed else "REFUSED", who, (req.get("session") or {}).get("user"), roles,
                req.get("method"), allowed))
            if not allowed:
                return common.json_response({
                    "error": "forbidden",
                    "message": "You do not have permission to register the Data Dictionary MCP tools. "
                               'Ask an administrator to grant the "{}" capability to your role.'.format(common.EDIT_CAPABILITY),
                    "capability": common.EDIT_CAPABILITY,
                }, status=403)
            sk = req.get("system_authtoken") or (req.get("session") or {}).get("authtoken")
            if rest is None or not sk:
                return {"payload": json.dumps({"ok": False, "error": "no system session key"}), "status": 200}
            itype = _instance_type(sk)
            if itype == "cloud":
                return {"payload": json.dumps({"ok": True, "instance_type": itype,
                        "action": "skipped (native Cloud synced-apps registrar handles it)"}), "status": 200}
            return {"payload": json.dumps({"ok": True, "instance_type": itype,
                    "action": "kv_upsert", "results": _register_kv(sk)}), "status": 200}
        except Exception as exc:  # noqa: BLE001 - never raise out of a reload trigger
            return {"payload": json.dumps({"ok": False, "error": str(exc)}), "status": 200}
