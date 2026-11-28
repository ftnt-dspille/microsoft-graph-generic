# Microsoft Graph (Generic) - FortiSOAR connector

A FortiSOAR connector for the whole Microsoft Graph REST API: one generic
request operation reaches every endpoint your tenant's permissions allow,
plus pagination, $batch and binary download helpers, with five ways to
authenticate through MSAL.

## Why a generic connector

The official microsoft-graph connector ships a fixed set of security-alert
operations. Graph is far bigger than that: users, groups, mail, Teams,
Intune, Sentinel, sign-ins, directory objects... This connector makes all of
it reachable from playbooks without connector updates:

- **Execute Graph Request** (`execute_graph_request`): any method against any
  path (for example `/v1.0/users`, `/beta/identity/...`), JSON body, query
  parameters, extra headers. **Paginate** follows `@odata.nextLink` and merges
  every page's `value` array into one `items` list (bounded by Max Pages, at
  most 100). **Download** returns a binary GET response as base64.
- **Execute API Request** (`execute_api_request`): the same generic pass-through
  under the name new playbooks should use. `execute_graph_request` stays so
  existing playbooks keep working.
- **Graph Batch** (`graph_batch`): up to 20 requests in one $batch POST;
  returns every individual response plus the failed ids.

A full URL is refused so the Graph token only ever goes to the configured
Graph host. nextLinks are followed only when they point at the same host.

## Authentication (MSAL, five methods)

| Method | Permissions | Setup |
|---|---|---|
| Client Secret | Application | App registration + client secret; grant application permissions and admin-consent |
| Client Certificate | Application | Upload the certificate's public key to the app; paste the PEM private key and either the thumbprint or the public certificate (MSAL 1.35+ computes the SHA-256 thumbprint from the certificate; Subject Name/Issuer also works) |
| Device Code | Delegated | Run Start Device Login, open microsoft.com/devicelogin on any device, enter the code, then Complete Device Login |
| Authorization Code | Delegated | Register a "Mobile and desktop applications" redirect URI (default `http://localhost`); run Get Auth Code URL, sign in, paste the redirected URL into Complete Auth Login |
| Managed Identity | Application | FortiSOAR on an Azure VM or Arc-enabled server; leave empty for system-assigned, set the client ID for user-assigned |

Delegated methods (Device Code, Authorization Code) store the serialized MSAL
token cache and pending flow state in the connector configuration - the same
pattern the official Fortinet Microsoft connectors use - so one sign-in
serves every later playbook run, with MSAL refreshing tokens silently.

Sovereign clouds: set Authority Host (for example
`https://login.microsoftonline.us`) and Graph Host (for example
`graph.microsoft.us`). Scopes default to `https://<graph host>/.default`;
MSAL adds `offline_access` itself for the delegated flows.

## App registration quick start (client secret)

1. Entra ID > App registrations > New registration.
2. API permissions > add the Graph application permissions your playbooks
   need (for example User.Read.All, Mail.Send) > Grant admin consent.
3. Certificates & secrets > New client secret.
4. Configure this connector with tenant ID, client ID and secret, then run
   Health Check.

Health Check acquires a token and GETs `/$metadata`, the one endpoint any
valid Graph token can read.

## Tests

```
pytest tests/test_offline.py     # loopback TLS fake AAD + fake Graph, no network
pytest tests                     # adds the coverage gate (models, mocks, error mocks, offline calls)
```

Mocks live in `fixtures/live/` (captured from a FortiSOAR box with
`tools/capture_graph_generic.py`, sanitised, error text kept verbatim). The
operations that a person has to complete in a browser or device sign-in, and
the HTTP 429 mock, are synthetic and listed in `fixtures/registry.py`.

The suite runs the real MSAL library against a loopback TLS server playing
both the authority (tenant discovery, device code endpoint, token endpoint
with client-credentials / device-code / authorization-code / refresh-token
grants) and the Graph endpoint (metadata, users with a two-page nextLink, me,
$batch, a binary download). It covers all five auth methods end to end
(certificate included), cache persistence through the connector
configuration, pagination, batch validation, download, and the URL guards.

## Packaging

`scripts/package.sh` builds `dist/microsoft-graph-generic-v2-<version>.tgz`
(single top-level `microsoft-graph-generic-v2/` directory). Prefers git-tracked
files, falls back to the working tree excluding tests / scripts / dist /
caches.
