#!/usr/bin/env python3
"""Capture live responses of the generic Graph connector from a FortiSOAR box.

Runs each operation through the box's installed connector (pyfsr
client.connectors.execute), so the captures are exactly what a playbook gets.
Writes sanitised JSON to fixtures/live/<operation>.json (success), fixtures/live/errors/<operation>.json
(one live error per operation) and fixtures/live/status/<code>.json (one per HTTP status class).

Usage (run from a shell that has the lab env loaded, never source the file):
  envrun <env-file> -- python tools/capture_graph_generic.py config    # create/refresh lab configurations
  envrun <env-file> -- python tools/capture_graph_generic.py capture   # every op, success and error mocks
  python tools/capture_graph_generic.py sanitize-check                 # fail if real tenant strings are in fixtures

Env keys read (never printed): M365_TENANT_ID, M365_CLIENT_ID, M365_CLIENT_SECRET, M365_TEST_USER_UPN,
GENERIC_GRAPH_REAL_STRINGS (comma list of extra strings the sanitise-check must refuse). The box alias
defaults to 159 (override with PYFSR_INSTANCE).
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "live"
CONNECTOR = "microsoft-graph-generic-v2"
VERSION = "3.0.0"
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


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    {"config": cmd_config, "capture": cmd_capture, "sanitize-check": cmd_sanitize_check}.get(
        command, lambda: sys.exit(__doc__))()
