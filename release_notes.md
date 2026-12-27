# Release notes

## 3.0.4

- New playbook "Graph Batch - Contain an Account": reads an account and its latest sign-ins in one batch, asks an analyst, disables the account and signs it out, then reads it back.
- "Graph User Enrichment" reads batch answers by request id. Before, it went by position, and Graph can answer in another order.
- Not proven live: the new playbook ran on a FortiSOAR box against a mock server, not against a real tenant.

## 3.0.3

- Optional base-URL override fields (leave empty for the real service; set to a mock server for demos and tests). With the fields empty nothing changes.

## 3.0.2

Sample playbooks now cover every operation: 6 per-operation playbooks were added beside the existing use-case playbooks. Each one takes its operation's parameters as typed inputs, makes one connector call and returns a summary. Operations whose fields depend on a type are pinned to their first type in the sample. The sample collection is renamed to "Sample - Microsoft Graph (Generic) v2 - 3.0.2".

No connector code changed. Verification: offline tests and compile/validate. The new playbooks have not been run against a live box.

## 3.0.1

- Execute Graph Request and Execute API Request: Max Pages defaults to 10 and Complete Device Login wait defaults to 120; the Method and Max Pages tooltips say when they apply. Parameter names and values are unchanged.

## 3.0.0

- Operation Execute API Request (`execute_api_request`): the generic Graph pass-through under the name the v2 connectors use. Same behaviour as Execute Graph Request, which stays for existing playbooks.
- Pydantic input and output models for all eight operations (`typed/models.py`). Live-captured sanitised mocks for six operations and the status classes 400, 401, 403 and 404; synthetic mocks (labelled in `fixtures/registry.py`) for the two device and browser sign-in completions and for HTTP 429.
- Offline coverage gate (`tests/test_operation_coverage.py`): every operation needs models, a mock that validates, an error mock and an offline test.
- Fix: a JSON string request body (for example from a playbook variable) raised NameError in `operations.py`; it is parsed as JSON now.

## 2.0.0

- Renamed the connector to `microsoft-graph-generic-v2` (label "Microsoft Graph (Generic) v2"). It was `microsoft-graph-generic`. Install `microsoft-graph-generic-v2` alongside `microsoft-graph-generic`: this is a separate connector, not an upgrade in place, and `microsoft-graph-generic` and its configurations are left as they are.

## 1.0.0

Initial release.

- Execute Graph Request: any endpoint, any method, with optional
  @odata.nextLink pagination (merged items), binary download as base64,
  and a version override (v1.0 / beta) per request.
- Graph Batch: up to 20 requests per $batch POST with failed-id reporting.
- Five authentication methods through MSAL: client secret, client
  certificate (PEM key with thumbprint or public certificate, including
  Subject Name/Issuer), device code (Start Device Login / Complete Device
  Login), authorization code with PKCE (Get Auth Code URL / Complete Auth
  Login), and Azure managed identity (system- or user-assigned).
- Delegated tokens and pending flows persist in the connector configuration
  between playbook runs; MSAL refreshes them silently.
- Sovereign cloud support through configurable authority and Graph hosts.
