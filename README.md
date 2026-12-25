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

Mock server override: Authority Host and Graph Host also accept a full URL, for example
`https://mock.example.com:8765/msgraph/login` and `https://mock.example.com:8765/msgraph/graph`. Leave them at
the defaults for the real service; set them to a mock server for demos and tests (MSAL needs an https authority).

## App registration quick start (client secret)

1. Entra ID > App registrations > New registration.
2. API permissions > add the Graph application permissions your playbooks
   need (for example User.Read.All, Mail.Send) > Grant admin consent.
3. Certificates & secrets > New client secret.
4. Configure this connector with tenant ID, client ID and secret, then run
   Health Check.

Health Check acquires a token and GETs `/$metadata`, the one endpoint any
valid Graph token can read.

## Use-case playbooks

| Playbook | What it does | Stops without a change when | Permission (application) |
|---|---|---|---|
| Graph Batch - Contain an Account | Reads the account and its latest sign-ins in one batch, asks an analyst, disables it and signs it out in a second batch, then reads it back | the analyst declines, or the account is unknown, already disabled or badly written | read: `User.Read.All`, `AuditLog.Read.All`; contain: `User.EnableDisableAccount.All`, `User.RevokeSessions.All` |
| Graph Batch - Directory Lookups | Looks two users up in one call | | `User.Read.All` |
| Graph User Enrichment | Reads a user and the manager | | `User.Read.All` |
| Graph Paginated User Listing | Lists users page by page | | `User.Read.All` |

Without `AuditLog.Read.All` the containment still works and says that the sign-ins are not readable. It ran on a FortiSOAR box
against a stateful mock server, not against a real tenant. The permissions come from the Graph reference.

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

## Setting up a test environment

1. Tenant: any Microsoft Entra tenant. The lab used a Microsoft 365 E5 trial tenant with three test
   users (`user@example.com` style UPNs in your own env file, never in tracked files).
2. Entra ID > App registrations > New registration (single tenant). Name it for the lab, for example
   `graph-generic-lab`.
3. Certificates & secrets > New client secret. Copy the value into your gitignored env file only.
4. API permissions > Microsoft Graph > Application permissions. The connector itself needs none; add
   the roles for the endpoints you call. The lab captures and the branch "Mark Found No Manager" read
   users and their managers, so they need `User.Read.All`. Click Grant admin consent. A 403 from Graph
   names the missing role, so add roles from that message rather than guessing.
5. Configure the connector: Authentication Method `Client Secret`, Tenant ID, Client ID, Client
   Secret, API Version `v1.0`, Verify SSL on. Run Health Check. It reads `/$metadata`, which any valid
   token can read.
6. Offline tests, from the repository root: `python3 -m venv .venv`, then
   `.venv/bin/pip install -r requirements.txt pytest`, then `.venv/bin/python -m pytest tests`. The suite
   runs the real MSAL library against a loopback TLS fake of the authority and Graph; no network is used.
7. Live captures: `tools/capture_graph_generic.py` runs each operation through the installed connector
   on the box (`config`, then `capture`, then `install-verify`). Credentials come from the environment,
   for example through `envrun <env-file> -- python tools/capture_graph_generic.py capture`.
8. Known limits: the device-code and authorization-code methods need an interactive sign-in and are
   covered by the offline suite only. The 429 mock is synthetic. The "Mark Found No Manager" branch has
   no live run on record, so run it on your box before relying on it.

### Make targets

- `make test`: offline suite with the coverage gate (`COV_MIN`, default 80). No network.
- `make seed`: writes `scratch/seed.json` (the test and missing user UPNs and a name prefix) from the local
  params file (`LIVE_PARAMS`). Nothing is created in the tenant.
- `make warm INSTANCE=<alias>`: writes `.cache/fsr_reference.db`, the box's catalog copy that `fsrpb` needs to
  compile the playbooks. Run it once per box.
- `make live INSTANCE=<alias>`: installs the staged connector if the box does not serve it yet, compiles
  `playbooks/playbooks.yaml`, deploys the collection, and runs every operation and branch in `live.yaml`.
  Writes `docs/live-record.json`. Add `LIVE_ENV=<envrun file>` to load credentials through `envrun`, and
  `PYFSR="-e /path/to/pyfsr"` for a local pyfsr build with the live harness; the box alias is the pyfsr registry name.

The exact permission each operation needs, with the requests it makes: [docs/permissions.md](docs/permissions.md).
