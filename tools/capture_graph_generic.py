#!/usr/bin/env python3
"""Capture live responses of the generic Graph connector from a FortiSOAR box.

Runs each operation through the box's installed connector (pyfsr
client.connectors.execute), so the captures are exactly what a playbook gets.
Writes sanitised JSON to fixtures/live/<operation>.json (success), fixtures/live/errors/<operation>.json
(one live error per operation) and fixtures/live/status/<code>.json (one per HTTP status class).

Usage (run from a shell that has the lab env loaded, never source the file):
  envrun <env-file> -- python tools/capture_graph_generic.py config    # create/refresh lab configurations
  envrun <env-file> -- python tools/capture_graph_generic.py capture   # every op, success and error mocks
  envrun <env-file> -- python tools/capture_graph_generic.py install-verify  # installed 3.0.1 vs this repo
  envrun <env-file> -- python tools/capture_graph_generic.py sweep     # every op live at 3.0.1 -> docs/live-record.json
  envrun <env-file> -- python tools/capture_graph_generic.py branches  # the sample playbooks' branches live
  python tools/capture_graph_generic.py sanitize-check                 # fail if real tenant strings are in fixtures

Env keys read (never printed): M365_TENANT_ID, M365_CLIENT_ID, M365_CLIENT_SECRET, M365_TEST_USER_UPN,
GENERIC_GRAPH_REAL_STRINGS (comma list of extra strings the sanitise-check must refuse). The box alias
defaults to 159 (override with PYFSR_INSTANCE).

sweep and branches read LIVE_PARAMS (a gitignored JSON file: test_user_upn, missing_user_upn) and write
LIVE_RUNS_DIR/<connector>-runs.json (local, with timestamps). The tracked record docs/live-record.json holds
no timestamps and no tenant values.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "live"
CONNECTOR = "microsoft-graph-generic-v2"
VERSION = "3.0.1"
CONFIG_SECRET = "M365 Lab client secret"
CONFIG_DEVICE = "M365 Lab device code"
CONFIG_AUTHCODE = "M365 Lab auth code"
CONFIG_BAD_SECRET = "M365 Lab bad secret (capture)"
PLACEHOLDER_TENANT = "contoso.example"
TRANSPORT_MARKERS = ("502", "Bad Gateway", "timed out", "Connection refused", "Read timed out")


def client():
    from pyfsr.instances import InstanceRegistry
    return InstanceRegistry.load().client(os.environ.get("PYFSR_INSTANCE", "159"))


def real_strings() -> list[str]:
    values = [os.environ.get("M365_TENANT_ID", ""), os.environ.get("M365_CLIENT_ID", "")]
    upn = os.environ.get("M365_TEST_USER_UPN", "")
    if "@" in upn:
        domain = upn.split("@", 1)[1]
        values += [upn, domain, domain.split(".")[0]]  # the tenant label also names the SharePoint host
    values += [x for x in os.environ.get("GENERIC_GRAPH_REAL_STRINGS", "").split(",") if x.strip()]
    return [v.strip().lower() for v in values if v and v.strip()]


def sanitize(obj):
    """Replace tenant, client, test user and every GUID with neutral placeholders."""
    text = json.dumps(obj, indent=2, default=str)
    for value in real_strings():
        text = re.sub(re.escape(value), "redacted", text, flags=re.I)
    text = re.sub(r"(?i)[a-z0-9-]+\.onmicrosoft\.com", PLACEHOLDER_TENANT, text)
    text = re.sub(r"(?i)[a-z0-9-]+\.sharepoint\.com", "contoso.sharepoint.com", text)
    text = re.sub(r"(?i)[a-z0-9._%+-]+@" + re.escape(PLACEHOLDER_TENANT), "user@" + PLACEHOLDER_TENANT, text)
    text = re.sub(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
                  lambda m: str(uuid.uuid5(uuid.NAMESPACE_URL, m.group(0).lower())), text)
    text = re.sub(r"(?i)(bearer |access_token\"?\s*:\s*\")[^\"\s]+", r"\1<redacted>", text)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "192.0.2.1", text)  # documentation range
    text = re.sub(r"\b20\d{2}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?", "2000-01-01 00:00:00Z", text)  # capture dates
    return json.loads(text)


def assert_clean(path: Path) -> None:
    text = path.read_text().lower()
    leaks = [v for v in real_strings() if v and v in text]
    if leaks:
        sys.exit("real tenant string found in %s (%d hits): refusing" % (path, len(leaks)))


def _config_body(secret: bool = True) -> dict:
    cfg = {"auth_method": "Client Secret", "tenant_id": os.environ["M365_TENANT_ID"],
           "client_id": os.environ["M365_CLIENT_ID"], "api_version": "v1.0",
           "verify_ssl": True, "timeout": 30}
    cfg["client_secret"] = os.environ["M365_CLIENT_SECRET"] if secret else "not-the-secret"
    return cfg


def cmd_config() -> None:
    c = client()
    specs = [
        (CONFIG_SECRET, _config_body()),
        (CONFIG_DEVICE, {k: v for k, v in dict(_config_body(), auth_method="Device Code").items()
                         if k != "client_secret"}),
        (CONFIG_AUTHCODE, {k: v for k, v in dict(_config_body(), auth_method="Authorization Code",
                                                 redirect_url="http://localhost").items()
                           if k != "client_secret"}),
    ]
    for name, body in specs:
        try:
            c.connectors.create_configuration(CONNECTOR, body, name=name, default=(name == CONFIG_SECRET))
            print("CREATED", name)
        except Exception as error:  # an existing name is fine on a refresh
            print("CONFIG", name, type(error).__name__, str(error)[:160])


def _run(c, op, params, config, log, attempts: int = 5):
    """Run one call; every error (not transport noise) is appended to log as (op, config, text)."""
    import time
    msg = ""
    for attempt in range(attempts):
        try:
            res = c.connectors.execute(CONNECTOR, op, version=VERSION, config=config, params=params)
            return {"ok": True, "data": getattr(res, "data", res)}
        except Exception as error:
            msg = str(error)[:800]
            if not any(marker in msg for marker in TRANSPORT_MARKERS):
                log.append((op, config, msg))
                return {"ok": False, "error": msg}
            time.sleep(min(60, 5 * 2 ** attempt))
    log.append((op, config, "transport: " + msg[:200]))
    return {"ok": False, "error": msg}


def _status_of(text: str) -> str:
    match = re.search(r"HTTP (\d{3})", text)
    if match:
        return match.group(1)
    if "invalid_client" in text or "AADSTS" in text:
        return "401"  # Entra rejected the client credentials
    return "other"


def _write_error(op: str, config: str, msg: str) -> None:
    body = {"op": op, "source": "live", "config": config,
            "error": sanitize(msg.split("  Connector ::")[0].strip())}
    out = FIXTURES / "errors" / (op + ".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, indent=2) + "\n")
    assert_clean(out)


def _write_status(code: str, op: str, config: str, msg: str) -> None:
    body = {"status": code, "op": op, "source": "live", "config": config,
            "error": sanitize(msg.split("  Connector ::")[0].strip())}
    out = FIXTURES / "status" / (code + ".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, indent=2) + "\n")
    assert_clean(out)


def _write_success(op: str, data) -> None:
    out = FIXTURES / (op + ".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(sanitize(data), indent=2) + "\n")
    assert_clean(out)


def cmd_capture() -> None:
    c = client()
    log: list = []

    def call(op, params, config=CONFIG_SECRET, success=True):
        out = _run(c, op, params, config, log)
        if out["ok"] and success:
            _write_success(op, out["data"])
        print("OK  " if out["ok"] else "ERR ", op, config, "" if out["ok"] else out["error"][:120].replace("\n", " "))
        return out

    # success captures (one per operation)
    call("health_check", {})
    call("execute_graph_request", {"url": "/v1.0/users?$top=3&$select=id,displayName,userPrincipalName",
                                   "method": "GET", "paginate": True, "max_pages": 2})
    call("execute_api_request", {"url": "/v1.0/sites/root?$select=id,displayName,webUrl", "method": "GET"})
    call("graph_batch", {"requests": [
        {"id": "1", "method": "GET", "url": "/organization?$select=displayName"},
        {"id": "2", "method": "GET", "url": "/domains?$select=id,isDefault"},
    ]})
    call("start_device_login", {}, config=CONFIG_DEVICE)
    call("get_auth_code_url", {}, config=CONFIG_AUTHCODE)

    # deliberate errors (live text, all statuses)
    call("execute_graph_request", {"url": "/v1.0/users?$filter=bogus((", "method": "GET"}, success=False)
    call("execute_api_request", {"url": "/v1.0/users/no-such-user@" + PLACEHOLDER_TENANT,
                                 "method": "GET"}, success=False)
    call("execute_api_request", {"url": "/v1.0/deviceManagement/managedDevices?$top=1", "method": "GET"},
         success=False)  # the lab app has no Intune permission: 403
    call("start_device_login", {}, success=False)                     # wrong auth method on the secret config
    call("get_auth_code_url", {}, success=False)                      # wrong auth method on the secret config
    call("complete_device_login", {"wait_seconds": 1}, config=CONFIG_DEVICE, success=False)
    call("complete_auth_login", {"redirected_url": "http://localhost/?code=abc&state=zzz"},
         config=CONFIG_AUTHCODE, success=False)
    call("graph_batch", {"requests": [{"id": "1", "method": "GET",
                                       "url": "https://graph.microsoft.com/v1.0/users"}]},
         success=False)  # absolute URL: refused before any call (live text)

    # 401: a throwaway configuration with a wrong secret, removed afterwards
    try:
        body = dict(_config_body(), client_secret="not-the-secret")
        c.connectors.create_configuration(CONNECTOR, body, name=CONFIG_BAD_SECRET, default=False)
        call("health_check", {}, config=CONFIG_BAD_SECRET, success=False)
    finally:
        try:
            cfg_id = c.connectors.resolve_config(CONNECTOR, CONFIG_BAD_SECRET)
            if cfg_id:
                c.connectors.delete_configuration(cfg_id)
                print("REMOVED", CONFIG_BAD_SECRET)
        except Exception as error:
            print("CLEANUP", type(error).__name__, str(error)[:160])

    first_per_op: dict = {}
    first_per_status: dict = {}
    for op, config, text in log:
        first_per_op.setdefault(op, (config, text))
        first_per_status.setdefault(_status_of(text), (op, config, text))
    for op, (config, text) in first_per_op.items():
        _write_error(op, config, text)
    for code, (op, config, text) in first_per_status.items():
        if code in ("400", "401", "403", "404", "429", "500", "502"):
            _write_status(code, op, config, text)
    print("error ops:", sorted(first_per_op))
    print("status classes:", sorted(first_per_status))


def cmd_sanitize_check() -> None:
    bad = []
    for path in sorted(FIXTURES.rglob("*.json")):
        text = path.read_text().lower()
        if any(v in text for v in real_strings()):
            bad.append(str(path))
    if bad:
        sys.exit("real strings in: " + ", ".join(bad))
    print("sanitize-check clean:", len(list(FIXTURES.rglob("*.json"))), "files")


# --- live sweep at the connector version: every operation, then the sample playbooks' branches ---

LIVE_PARAMS_DEFAULT = (Path.home() / "PycharmProjects" / "Miscellaneous" / "fortisoar" / "scratch"
                       / "live-params" / "microsoft-graph-generic-v2.json")
LIVE_RUNS_DIR = (Path.home() / "PycharmProjects" / "Miscellaneous" / "fortisoar" / "scratch" / "live-runs")
RECORD = ROOT / "docs" / "live-record.json"
INTERACTIVE_OPS = {"complete_device_login", "complete_auth_login"}  # need a person to sign in in a browser
PARAM_KEYS = ("test_user_upn", "missing_user_upn", "test_user_name_prefix")

#: (operation, configuration, params); {test_user_upn} and {missing_user_upn} come from LIVE_PARAMS.
SWEEP = [
    ("health_check", CONFIG_SECRET, {}),
    ("execute_graph_request", CONFIG_SECRET, {"url": "/v1.0/users", "method": "GET",
                                              "query_params": {"$top": "3", "$select": "id,displayName"},
                                              "paginate": True, "max_pages": 2}),
    ("execute_graph_request", CONFIG_SECRET, {"url": "/v1.0/users/{test_user_upn}", "method": "GET",
                                              "query_params": {"$select": "id,displayName,userPrincipalName"}}),
    ("execute_api_request", CONFIG_SECRET, {"url": "/v1.0/sites/root", "method": "GET",
                                            "query_params": {"$select": "id,displayName,webUrl"}}),
    ("graph_batch", CONFIG_SECRET, {"requests": [
        {"id": "org", "method": "GET", "url": "/organization?$select=displayName"},
        {"id": "user", "method": "GET", "url": "/users/{test_user_upn}?$select=id"},
    ]}),
    ("start_device_login", CONFIG_DEVICE, {}),
    ("complete_device_login", CONFIG_DEVICE, {"wait_seconds": 1}),
    ("get_auth_code_url", CONFIG_AUTHCODE, {}),
    ("complete_auth_login", CONFIG_AUTHCODE, {"redirected_url": "http://localhost/?code=abc&state=zzz"}),
]

#: playbook name -> cases (inputs) to run; each case is one live run.
#: "{...}" tokens come from LIVE_PARAMS. A case that is expected to fail says why in KNOWN_FAILURES.
BRANCHES = [
    ("Graph Batch - Directory Lookups", [
        {"upn_a": "{test_user_upn}", "upn_b": "{test_user_upn}"},
        {"upn_a": "{test_user_upn}", "upn_b": "{missing_user_upn}"},
    ]),
    ("Graph User Enrichment", [
        {"upn": "{test_user_upn}"},
        {"upn": "{missing_user_upn}"},
        {"upn": "{test_user_upn}", "select_fields": "id,("},  # a malformed $select: Graph answers 400
    ]),
    ("Graph Paginated User Listing", [
        {"name_prefix": "{test_user_name_prefix}", "max_pages": "2"},
        {"name_prefix": "zz-no-such-prefix", "max_pages": "2"},
        {"name_prefix": "", "max_pages": "2"},
    ]),
]

#: (playbook, case index) -> the reason a run is expected to fail, verified by a direct call of the same
#: connector step with the same parameters
KNOWN_FAILURES = {
    ("Graph Paginated User Listing", 2): "Graph rejects startswith(displayName,'') with HTTP 400 "
                                         "Request_UnsupportedQuery, so an empty Name Prefix cannot list every "
                                         "user as the playbook description says",
}


def _describe(value: str) -> str:
    return {"{test_user_upn}": "test user", "{missing_user_upn}": "missing user",
            "{test_user_name_prefix}": "prefix of test user's name", "": "empty",
            "zz-no-such-prefix": "prefix matching no user", "id,(": "malformed $select",
            "2": "2"}.get(value, value)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_params() -> dict:
    path = Path(os.environ.get("LIVE_PARAMS", str(LIVE_PARAMS_DEFAULT)))
    values = json.loads(path.read_text())
    missing = [k for k in PARAM_KEYS if not values.get(k)]
    if missing:
        sys.exit("LIVE_PARAMS is missing: " + ", ".join(missing))
    return values


def _fill(value, values: dict):
    """Replace {test_user_upn}-style tokens in strings, recursively. Values never leave the process."""
    if isinstance(value, str):
        for key in PARAM_KEYS:
            value = value.replace("{" + key + "}", values[key])
        return value
    if isinstance(value, dict):
        return {k: _fill(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, values) for v in value]
    return value


def _scrub(text: str, secrets: list[str]) -> str:
    """A one-line reason safe for tracked files: no tenant values, GUIDs, UPNs, IPs, tokens or dates."""
    text = str(text).split("  Connector ::")[0].strip()
    for value in secrets:
        if value:
            text = re.sub(re.escape(value), "<redacted>", text, flags=re.I)
    text = re.sub(r"(?i)(bearer |access_token\"?\s*:\s*\")[^\"\s,}]+", r"\1<redacted>", text)
    text = re.sub(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "<guid>", text)
    text = re.sub(r"(?i)[a-z0-9._%+-]+@[a-z0-9.-]+", "<upn>", text)
    text = re.sub(r"(?i)[a-z0-9-]+\.onmicrosoft\.com", "<tenant>", text)
    text = re.sub(r"(?i)[a-z0-9-]+\.sharepoint\.com", "<tenant>", text)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", text)
    text = re.sub(r"\b20\d{2}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?", "<timestamp>", text)
    return re.sub(r"\s+", " ", text)[:300]


def _shape(data) -> str:
    """What a result looks like without its values: type and key names only."""
    if isinstance(data, dict):
        keys = sorted(data)[:8]
        return "object with keys: " + ", ".join(keys)
    if isinstance(data, list):
        return "list of %d" % len(data)
    return type(data).__name__


def _execute(c, op: str, config: str, params: dict, attempts: int = 4):
    """One live call; transport noise is retried, every other error is returned as text."""
    msg = ""
    for attempt in range(attempts):
        try:
            res = c.connectors.execute(CONNECTOR, op, version=VERSION, config=config, params=params)
            return True, getattr(res, "data", res)
        except Exception as error:
            msg = str(error)
            if not any(marker in msg for marker in TRANSPORT_MARKERS):
                return False, msg
            time.sleep(min(60, 5 * 2 ** attempt))
    return False, msg


def _config_ids(c) -> dict[str, str]:
    """Configuration name -> UUID for the installed VERSION. The server rejects a configuration named by
    display name while two versions of the connector each have a default configuration (INTEGRATION-13),
    so the sweep names configurations by UUID."""
    rows = [i for i in c.connectors.list_configured(refresh=True)
            if i.name == CONNECTOR and i.version == VERSION]
    if len(rows) != 1:
        sys.exit("expected one installed %s %s, found %d" % (CONNECTOR, VERSION, len(rows)))
    return {cf.name: cf.config_id for cf in rows[0].configurations}


def _op_order() -> list[str]:
    info = json.loads((ROOT / "info.json").read_text())
    return [o["operation"] if "operation" in o else o["name"] for o in info["operations"]]


def _write_record(update: dict) -> None:
    record = json.loads(RECORD.read_text()) if RECORD.exists() else {}
    record.update(update)
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps(record, indent=2) + "\n")
    assert_clean(RECORD)


def _append_local(entry: dict) -> Path:
    """Timestamped local run log (gitignored location, never tracked)."""
    LIVE_RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = LIVE_RUNS_DIR / (CONNECTOR + "-runs.json")
    runs = json.loads(path.read_text()) if path.exists() else []
    runs.append(entry)
    path.write_text(json.dumps(runs, indent=2) + "\n")
    return path


def cmd_install_verify() -> None:
    """Installed 3.0.1 on the box against this repo: operations, parameters and configuration fields."""
    c = client()
    rows = [i for i in c.connectors.list_configured(refresh=True)
            if i.name == CONNECTOR and i.version == VERSION]
    if len(rows) != 1:
        sys.exit("expected one installed %s %s, found %d" % (CONNECTOR, VERSION, len(rows)))
    row = rows[0]
    print("installed", row.name, row.version, "active=%s" % row.active, "status=%s" % row.status)
    print("configurations:", ", ".join(sorted(cf.name for cf in row.configurations)))
    info = json.loads((ROOT / "info.json").read_text())
    if info["version"] != VERSION:
        sys.exit("repo info.json is %s, not %s" % (info["version"], VERSION))
    repo_ops = _op_order()
    box_ops = []
    for op in c.connectors.operations(CONNECTOR, version=VERSION):
        box_ops.append(getattr(op, "name", None) or getattr(op, "operation", None)
                       or (op.get("name") if isinstance(op, dict) else str(op)))
    print("operations match repo:", sorted(box_ops) == sorted(repo_ops), len(box_ops), "installed /", len(repo_ops), "repo")
    repo_fields = sorted(f["name"] for f in info["configuration"]["fields"])
    box_fields = sorted(f.get("name") for f in c.connectors.config_schema(CONNECTOR, version=VERSION))
    print("configuration fields match repo:", box_fields == repo_fields, len(box_fields), "fields")
    if sorted(box_ops) != sorted(repo_ops) or box_fields != repo_fields:
        sys.exit("installed package differs from the repo: do not run the sweep against it")


def cmd_sweep() -> None:
    values = _load_params()
    secrets = real_strings() + [values[k] for k in PARAM_KEYS]
    c = client()
    ids = _config_ids(c)
    started = _now()
    calls: list[dict] = []
    per_op: dict[str, list[dict]] = {}
    for op, config, params in SWEEP:
        ok, out = _execute(c, op, ids[config], _fill(params, values))
        text = "" if ok else _scrub(out, secrets)
        call = {"op": op, "config": config, "at": _now(), "ok": ok,
                "result": "" if not ok else _shape(out), "error": text}
        calls.append(call)
        per_op.setdefault(op, []).append(call)
        print("OK  " if ok else "ERR ", op, "|", config, "|", call["result"] or text[:140])

    ops = []
    for op in _op_order():
        calls_for = per_op.get(op, [])
        cfg = calls_for[0]["config"] if calls_for else ""
        if op in INTERACTIVE_OPS:
            err = next((x["error"] for x in calls_for if not x["ok"]), "")
            ops.append({"op": op, "version": VERSION, "status": "blocked",
                        "reason": "needs a person to sign in in a browser; the live call made without that "
                                  "sign-in returned: " + err})
        elif calls_for and all(x["ok"] for x in calls_for):
            ops.append({"op": op, "version": VERSION, "status": "pass",
                        "reason": "live call(s) at %s returned data (%s): %s" % (
                            VERSION, cfg, "; ".join(sorted({x["result"] for x in calls_for})))})
        else:
            err = next((x["error"] for x in calls_for if not x["ok"]), "not called")
            ops.append({"op": op, "version": VERSION, "status": "fail", "reason": err})

    _write_record({"connector": CONNECTOR, "version": VERSION, "ops": ops})
    _append_local({"kind": "sweep", "version": VERSION, "started_at": started, "finished_at": _now(),
                   "ops": ops, "calls": calls})
    print("ops:", sum(o["status"] == "pass" for o in ops), "pass of", len(ops),
          "| blocked:", [o["op"] for o in ops if o["status"] == "blocked"])


def cmd_branches() -> None:
    values = _load_params()
    secrets = real_strings() + [values[k] for k in PARAM_KEYS]
    c = client()
    results: list[dict] = []
    runs_log: list[dict] = []
    for name, cases in BRANCHES:
        rows = c.playbooks.find(name=name) or []
        if len(rows) != 1:
            for _ in cases:
                results.append({"playbook": name, "case": "", "status": "blocked", "run_pk": None,
                                "branch": None, "reason": "playbook not found on the box (%d matches)" % len(rows)})
            continue
        uuid_ = rows[0]["uuid"]
        for index, case in enumerate(cases):
            inputs = _fill(case, values)
            describe = ", ".join("%s=%s" % (k, _describe(v)) for k, v in case.items())
            started = _now()
            try:
                run = c.playbooks.run_and_wait(playbook_uuid=uuid_, env=inputs, timeout=300, poll_interval=3)
            except Exception as error:
                results.append({"playbook": name, "case": describe, "status": "fail", "run_pk": None,
                                "branch": None, "reason": _scrub(str(error), secrets)})
                runs_log.append({"playbook": name, "case": describe, "started_at": started,
                                 "error": _scrub(str(error), secrets)})
                continue
            steps = [(s.name, s.status) for s in (run.steps or [])]
            mark = next((n for n, st in steps if n and n.startswith("Mark") and st == "finished"), None)
            failed = next(((s.name, s.result_preview) for s in (run.steps or []) if s.status == "failed"),
                          (None, None))
            failed_step = failed[0]
            finished = run.status == "finished"
            if finished and mark:
                reason = "finished; branch taken: " + mark
            elif (name, index) in KNOWN_FAILURES:
                reason = "status %s at step %s: %s" % (run.status, failed_step, KNOWN_FAILURES[(name, index)])
            else:
                reason = "status %s at step %s: %s" % (run.status, failed_step,
                                                       _scrub(failed[1] or "no step text", secrets))
            results.append({"playbook": name, "case": describe, "status": "pass" if finished else "fail",
                            "run_pk": run.pk, "branch": mark, "reason": reason})
            runs_log.append({"playbook": name, "case": describe, "started_at": started,
                             "finished_at": _now(), "run_pk": run.pk, "status": run.status,
                             "steps": steps, "branch": mark, "reason": reason})
            print("RUN", name, "|", describe, "|", run.pk, run.status, mark)
    _write_record({"connector": CONNECTOR, "version": VERSION, "branches": results})
    _append_local({"kind": "branches", "version": VERSION, "runs": runs_log})
    print("branches:", sum(r["status"] == "pass" for r in results), "pass of", len(results))


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    {"config": cmd_config, "capture": cmd_capture, "sanitize-check": cmd_sanitize_check,
     "install-verify": cmd_install_verify, "sweep": cmd_sweep, "branches": cmd_branches}.get(
        command, lambda: sys.exit(__doc__))()
