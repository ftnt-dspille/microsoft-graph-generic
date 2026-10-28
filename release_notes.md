# Release notes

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
