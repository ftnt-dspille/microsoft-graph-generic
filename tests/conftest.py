"""Test fixtures for the generic Microsoft Graph connector.

- Stubs the FortiSOAR connector SDK (including the configuration writer the
  official connectors use to persist auth state).
- Registers the hyphenated connector directory as the importable virtual
  package ``msgraph_generic``.
- Serves one loopback TLS server as BOTH the Entra ID authority and the
  Graph endpoint:

  * /{tenant}/v2.0/.well-known/openid-configuration (MSAL tenant discovery)
  * /{tenant}/oauth2/v2.0/token (client credentials, refresh token,
    authorization code and device code grants, with a pending-poll window)
  * /{tenant}/oauth2/v2.0/devicecode (device flow start)
  * Graph: /v1.0/$metadata, /v1.0/users (2 pages via nextLink),
    /v1.0/me (echo POST), /v1.0/$batch, /v1.0/files/photo (binary)

The certificate is generated with openssl at session start; clients run with
verification disabled. No real network is touched.
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

CONNECTOR_DIR = Path(__file__).resolve().parent.parent

saved_configs = []          # every update_connnector_config call


def record_config(name, version, config, config_id):
    saved_configs.append({'connector_name': name, 'connector_version': version,
                          'config_id': config_id,
                          'keys': sorted(config.keys())})

# --- stub the FortiSOAR SDK so the connector imports standalone ----------
if "connectors" not in sys.modules:
    _connectors = types.ModuleType("connectors")
    _connectors.__path__ = []
    _core = types.ModuleType("connectors.core")
    _core.__path__ = []
    _connector_mod = types.ModuleType("connectors.core.connector")

    class ConnectorError(Exception):
        pass

    import logging

    def get_logger(name):
        return logging.getLogger(name)

    class Connector:
        pass

    _connector_mod.ConnectorError = ConnectorError
    _connector_mod.get_logger = get_logger
    _connector_mod.Connector = Connector
    _core.connector = _connector_mod

    _utils_mod = types.ModuleType("connectors.core.utils")
    _utils_mod.update_connnector_config = record_config
    _core.utils = _utils_mod

    _integrations = types.ModuleType("integrations")
    _integrations.__path__ = []
    _crudhub = types.ModuleType("integrations.crudhub")
    _crudhub.make_request = lambda *a, **k: ''
    _integrations.crudhub = _crudhub

    sys.modules["connectors"] = _connectors
    sys.modules["connectors.core"] = _core
    sys.modules["connectors.core.connector"] = _connector_mod
    sys.modules["connectors.core.utils"] = _utils_mod
    sys.modules["integrations"] = _integrations
    sys.modules["integrations.crudhub"] = _crudhub

# --- make the hyphenated dir importable as a package ----------------------
if "msgraph_generic" not in sys.modules:
    _pkg = types.ModuleType("msgraph_generic")
    _pkg.__path__ = [str(CONNECTOR_DIR)]
    sys.modules["msgraph_generic"] = _pkg

TENANT = 'testtenant'
CLIENT_ID = 'graph-app-client-id'
CLIENT_SECRET = 'graph-app-secret'
SCOPE = 'https://{0}/.default'.format('graph.local.test')
PHOTO_BYTES = b'\x89PNG\r\n\x1a\n' + b'fortisoar-test-photo' * 20


class FakeState:
    def __init__(self):
        self.port = 0
        self.cert_paths = None
        self.reset()

    def reset(self):
        self.requests = []              # (method, path, grant or None)
        self.token_hits = 0
        self.device_pending_polls = 1   # polls answered with authorization_pending
        self.authorize_fail_next = False
        self.evil_next_link = False
        self.batch_seen = []
        self.pending_nonce = None       # raw authorize nonce the STS would know


STATE = FakeState()

GRAPH_HOST = 'graph.local.test'   # only used inside tokens/scopes, not routing


def _make_jwt(claims: dict) -> str:
    def b64(payload):
        return base64.urlsafe_b64encode(
            json.dumps(payload).encode()).decode().rstrip('=')
    header = b64({'alg': 'none', 'typ': 'JWT'})
    body = b64(claims)
    return '{0}.{1}.{2}'.format(header, body, 'sig')


ID_TOKEN_CLAIMS = {'sub': 'user-1',
                   'preferred_username': 'analyst@contoso.example',
                   'aud': CLIENT_ID,
                   'iss': 'https://login.microsoftonline.com/{0}/v2.0'.format(TENANT),
                   'exp': 4102444800, 'iat': 1600000000}

TOKEN_RESPONSE = {
    'access_token': 'graph-access-token',
    'refresh_token': 'graph-refresh-token',
    'expires_in': 3600,
    'token_type': 'Bearer',
    'scope': SCOPE + ' offline_access',
    'id_token': _make_jwt(ID_TOKEN_CLAIMS),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body, content_type='application/json'):
        payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _form(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length).decode()
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _json(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:  # plain-text bodies echo back as text
            return raw.decode('utf-8', 'replace')

    def do_GET(self):
        path = urlparse(self.path).path
        grant = None
        STATE.requests.append((self.command, path, grant))
        if path.endswith('/.well-known/openid-configuration'):
            self._openid_configuration()
            return
        if not self._authorized():
            self._send(401, {'error': {'code': 'InvalidAuthenticationToken',
                                       'message': 'Bad token'}})
            return
        if path.endswith('/$metadata'):
            self._send(200, b'<edmx>graph-metadata</edmx>', 'application/xml')
            return
        if path.endswith('/users'):
            self._users_page()
            return
        if path == '/v1.0/me':
            self._send(200, {'displayName': 'Analyst One',
                             'userPrincipalName': 'analyst@contoso.example',
                             'id': 'user-1'})
            return
        if path.endswith('/files/photo'):
            self._send(200, PHOTO_BYTES, 'image/png')
            return
        self._send(404, {'error': {'code': 'NotFound',
                                   'message': 'No such endpoint'}})

    def do_POST(self):
        path = urlparse(self.path).path
        grant = None
        body = None
        if path.endswith('/token'):
            body = self._form()
            grant = body.get('grant_type', '')
        STATE.requests.append((self.command, path, grant))
        if path.endswith('/devicecode'):
            self._devicecode_start()
            return
        if path.endswith('/token'):
            self._token_endpoint(body)
            return
        if not self._authorized():
            self._send(401, {'error': {'code': 'InvalidAuthenticationToken',
                                       'message': 'Bad token'}})
            return
        if path.endswith('/$batch'):
            body = self._json()
            STATE.batch_seen.append(body)
            responses = []
            for item in body.get('requests', []):
                responses.append({'id': item.get('id'), 'status': 200,
                                  'body': {'echo': {'url': item.get('url'),
                                                    'method': item.get('method')}}})
            self._send(200, {'responses': responses})
            return
        if path.endswith('/me/sendMail'):
            self._send(202, {'echo': self._json()})
            return
        self._send(404, {'error': {'code': 'NotFound',
                                   'message': 'No such endpoint'}})

    def _authorized(self):
        return self.headers.get('Authorization') == 'Bearer graph-access-token'

    # --- authority ----------------------------------------------------------

    def _openid_configuration(self):
        base = 'https://127.0.0.1:{0}'.format(STATE.port)
        self._send(200, {
            'issuer': '{0}/{1}/v2.0'.format(base, TENANT),
            'authorization_endpoint': '{0}/{1}/oauth2/v2.0/authorize'.format(base, TENANT),
            'token_endpoint': '{0}/{1}/oauth2/v2.0/token'.format(base, TENANT),
            'device_authorization_endpoint':
                '{0}/{1}/oauth2/v2.0/devicecode'.format(base, TENANT),
            'response_types_supported': ['code'],
            'grant_types_supported': ['authorization_code', 'client_credentials',
                                      'refresh_token', 'urn:ietf:params:oauth:grant-type:device_code'],
        })

    def _devicecode_start(self):
        self._send(200, {
            'device_code': 'DEVICE-CODE-123',
            'user_code': 'FSR-USER-CODE',
            'verification_uri': 'https://microsoft.com/devicelogin',
            'expires_in': 900,
            'interval': 1,
            'message': 'To sign in, use a web browser to open '
                       'https://microsoft.com/devicelogin and enter the code '
                       'FSR-USER-CODE to authenticate.',
        })

    def _token_endpoint(self, body):
        STATE.token_hits += 1
        grant = body.get('grant_type')
        if grant == 'client_credentials':
            self._send(200, {'access_token': 'graph-access-token',
                             'expires_in': 3600, 'token_type': 'Bearer',
                             'scope': SCOPE})
            return
        if grant == 'refresh_token':
            self._send(200, dict(TOKEN_RESPONSE, refresh_token='graph-refresh-token-2'))
            return
        if grant == 'authorization_code':
            if STATE.authorize_fail_next:
                STATE.authorize_fail_next = False
                self._send(400, {'error': 'invalid_grant',
                                 'error_description': 'AADSTS50196: code already redeemed'})
                return
            # the id_token must carry the hash of the authorize-request nonce,
            # exactly as a real STS embeds it
            claims = dict(ID_TOKEN_CLAIMS)
            if STATE.pending_nonce:
                from msal.oauth2cli.oidc import _nonce_hash
                claims['nonce'] = _nonce_hash(STATE.pending_nonce)
            response = dict(TOKEN_RESPONSE)
            response['id_token'] = _make_jwt(claims)
            self._send(200, response)
            return
        if grant == 'urn:ietf:params:oauth:grant-type:device_code':
            if STATE.device_pending_polls:
                STATE.device_pending_polls -= 1
                self._send(400, {'error': 'authorization_pending',
                                 'error_description': 'Pending'})
                return
            self._send(200, TOKEN_RESPONSE)
            return
        self._send(400, {'error': 'unsupported_grant_type',
                         'error_description': 'Unknown grant'})

    # --- graph ----------------------------------------------------------------

    def _users_page(self):
        query = parse_qs(urlparse(self.path).query)
        if STATE.evil_next_link:
            next_link = 'https://evil.example.com/v1.0/users?$skiptoken=2'
            STATE.evil_next_link = False
        elif not query.get('$skiptoken'):
            next_link = 'https://127.0.0.1:{0}/v1.0/users?$skiptoken=2'.format(STATE.port)
        else:
            next_link = None
        page = {'value': [{'displayName': 'Alice'},
                          {'displayName': 'Bob'}]}
        if next_link:
            page['@odata.nextLink'] = next_link
        self._send(200, page)


@pytest.fixture(scope='session')
def tls_server():
    workdir = tempfile.mkdtemp(prefix='msgraph-generic-tests-')
    key = os.path.join(workdir, 'key.pem')
    cert = os.path.join(workdir, 'cert.pem')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048',
                    '-keyout', key, '-out', cert, '-days', '2', '-nodes',
                    '-subj', '/CN=127.0.0.1'],
                   check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    STATE.port = server.server_address[1]
    STATE.cert_paths = (key, cert)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield STATE
    server.shutdown()
    server.server_close()


@pytest.fixture(scope='session')
def tls_cert_paths(tls_server):
    return tls_server.cert_paths


@pytest.fixture()
def fake(tls_server):
    tls_server.reset()
    saved_configs.clear()
    return tls_server


@pytest.fixture()
def config(fake):
    port = STATE.port
    return {
        'auth_method': 'Client Secret',
        'tenant_id': TENANT,
        'client_id': CLIENT_ID,
        'client_secret': CLIENT_SECRET,
        'authority_host': 'https://127.0.0.1:{0}'.format(port),
        'graph_host': '127.0.0.1:{0}'.format(port),
        'api_version': 'v1.0',
        'scopes': 'https://{0}/.default'.format(GRAPH_HOST),
        'redirect_url': 'http://localhost',
        'verify_ssl': False,
        'timeout': '15',
    }


@pytest.fixture()
def connector_info():
    return {'connector_name': 'microsoft-graph-generic-v2',
            'connector_version': '2.0.0', 'config_id': 'cfg-123'}


def make_client(config, connector_info=None, **overrides):
    merged = dict(config)
    merged.update(overrides)
    from msgraph_generic.connections import GraphClient
    return GraphClient(merged, connector_info)
