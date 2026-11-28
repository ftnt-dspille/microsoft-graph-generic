"""Offline tests for the generic Microsoft Graph connector.

Runs against a loopback TLS server that plays both the Entra ID authority
and the Graph endpoint, so the real MSAL library performs real token
requests (client credentials, device code, authorization code, refresh)
without touching the network.
"""

from __future__ import annotations

import ast
import base64
import json
from pathlib import Path

import pytest
from conftest import (CONNECTOR_DIR, GRAPH_HOST, PHOTO_BYTES, TENANT, saved_configs)

from msgraph_generic.auth import GraphAuth
from msgraph_generic.connections import (ConnectorError, GraphClient,
                                         normalize_graph_url, validate_batch)
from msgraph_generic.operations import operations


# --- structural ------------------------------------------------------------

def test_info_json_and_operations_agree():
    info = json.loads((CONNECTOR_DIR / 'info.json').read_text())
    declared = {op['operation'] for op in info['operations']}
    assert declared == set(operations), 'info.json and operations.py disagree'
    assert info['name'] == 'microsoft-graph-generic-v2'


def test_client_boundary_methods_exist():
    """Every GraphClient/GraphAuth method called from operations.py exists."""
    source = (CONNECTOR_DIR / 'operations.py').read_text()
    tree = ast.parse(source)
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and isinstance(node.func.value, ast.Name) \
                and node.func.value.id in ('client', 'auth'):
            called.add(node.func.attr)
    missing = sorted(c for c in called
                     if not callable(getattr(GraphClient, c, None))
                     and not callable(getattr(GraphAuth, c, None)))
    assert not missing, 'operations.py calls missing methods: {0}'.format(missing)


# --- auth methods ------------------------------------------------------------

def test_client_secret_health_check(config, fake):
    from msgraph_generic.operations import health_check
    result = health_check(config, {})
    assert result['connected'] is True
    assert result['auth_method'] == 'Client Secret'
    assert any(grant == 'client_credentials' for _, _, grant in fake.requests)


def test_missing_secret_is_a_clear_error(config):
    auth = GraphAuth(dict(config, client_secret=''))
    with pytest.raises(ConnectorError) as excinfo:
        auth.acquire_token({})
    assert 'Client Secret' in str(excinfo.value)


def test_certificate_authentication(config, fake, tls_cert_paths):
    from msgraph_generic.operations import health_check
    private_key = Path(tls_cert_paths[0]).read_text()
    public_cert = Path(tls_cert_paths[1]).read_text()
    result = health_check(dict(config, auth_method='Client Certificate',
                               client_secret='', private_key=private_key,
                               public_certificate=public_cert), {})
    assert result['auth_method'] == 'Client Certificate'
    assert result['connected'] is True


def test_certificate_requires_thumbprint_or_public_cert(config, fake, tls_cert_paths):
    private_key = Path(tls_cert_paths[0]).read_text()
    auth = GraphAuth(dict(config, auth_method='Client Certificate',
                          client_secret='', private_key=private_key))
    with pytest.raises(ConnectorError) as excinfo:
        auth.acquire_token({})
    assert 'thumbprint' in str(excinfo.value)


def test_device_code_flow_end_to_end(config, fake, connector_info):
    from msgraph_generic.operations import complete_device_login, start_device_login
    device_config = dict(config, auth_method='Device Code')
    started = start_device_login(device_config, {}, connector_info)
    assert started['user_code'] == 'FSR-USER-CODE'
    assert started['verification_uri'] == 'https://microsoft.com/devicelogin'
    assert 'msal_device_flow' in device_config
    completed = complete_device_login(device_config, {'wait_seconds': 30},
                                      connector_info)
    assert completed['signed_in'] is True
    assert completed['username'] == 'analyst@contoso.example'
    grants = [grant for _, _, grant in fake.requests if grant]
    assert 'urn:ietf:params:oauth:grant-type:device_code' in grants


def test_device_flow_requires_start_first(config, fake):
    auth = GraphAuth(dict(config, auth_method='Device Code'))
    with pytest.raises(ConnectorError) as excinfo:
        auth.complete_device_login({})
    assert 'Start Device Login' in str(excinfo.value)


def test_delegated_token_survives_between_operations(config, fake, connector_info):
    from msgraph_generic.operations import (complete_device_login,
                                            execute_graph_request,
                                            start_device_login)
    device_config = dict(config, auth_method='Device Code')
    start_device_login(device_config, {}, connector_info)
    complete_device_login(device_config, {'wait_seconds': 30}, connector_info)
    assert saved_configs, 'auth state must be persisted to the configuration'
    assert 'msal_token_cache' in device_config
    token_calls_before = fake.token_hits
    result = execute_graph_request(device_config, {'url': '/v1.0/me'},
                                   connector_info)
    assert result['status_code'] == 200
    # the serialized MSAL cache travelled through the connector configuration,
    # so the follow-up operation signs in without any new token request
    assert fake.token_hits == token_calls_before


def test_delegated_without_login_explains_the_login_operations(config, fake):
    auth = GraphAuth(dict(config, auth_method='Device Code'))
    with pytest.raises(ConnectorError) as excinfo:
        auth.acquire_token({})
    assert 'Start Device Login' in str(excinfo.value)


def test_auth_code_flow_end_to_end(config, fake, connector_info):
    from msgraph_generic.operations import complete_auth_login, get_auth_code_url
    auth_config = dict(config, auth_method='Authorization Code')
    started = get_auth_code_url(auth_config, {}, connector_info)
    assert started['authorization_url'].startswith(
        'https://127.0.0.1:{0}/{1}'.format(fake.port, TENANT))
    flow = auth_config['msal_auth_flow']
    # a real STS knows the nonce from the authorize request; the fake gets it here
    fake.pending_nonce = flow['nonce']
    redirected = 'http://localhost/?code=AUTH-CODE-1&state={0}'.format(flow['state'])
    completed = complete_auth_login(auth_config, {'redirected_url': redirected},
                                    connector_info)
    assert completed['signed_in'] is True
    grants = [grant for _, _, grant in fake.requests if grant]
    assert 'authorization_code' in grants


def test_auth_code_state_mismatch_is_rejected(config, fake, connector_info):
    from msgraph_generic.operations import complete_auth_login, get_auth_code_url
    auth_config = dict(config, auth_method='Authorization Code')
    get_auth_code_url(auth_config, {}, connector_info)
    fake.pending_nonce = auth_config['msal_auth_flow']['nonce']
    redirected = 'http://localhost/?code=AUTH-CODE-1&state=tampered-state'
    with pytest.raises(ConnectorError):
        complete_auth_login(auth_config, {'redirected_url': redirected},
                            connector_info)


def test_offline_login_ops_guard_against_wrong_auth_method(config):
    from msgraph_generic.operations import get_auth_code_url, start_device_login
    with pytest.raises(ConnectorError):
        start_device_login(dict(config, auth_method='Client Secret'), {}, None)
    with pytest.raises(ConnectorError):
        get_auth_code_url(dict(config, auth_method='Client Secret'), {}, None)


def test_scopes_add_offline_access_for_delegated(config):
    # MSAL reserves offline_access and adds it itself for delegated flows;
    # the connector must not pass it (that raises a ValueError).
    auth = GraphAuth(dict(config, auth_method='Device Code'))
    assert 'offline_access' not in auth.scopes
    auth = GraphAuth(dict(config, auth_method='Client Secret'))
    assert 'offline_access' not in auth.scopes


def test_managed_identity_config_is_accepted(config):
    auth = GraphAuth(dict(config, auth_method='Managed Identity',
                          tenant_id='', client_id='',
                          managed_identity_client_id='mi-client'))
    assert auth.client_id == 'mi-client'
    assert auth.scopes == ['https://graph.microsoft.com/.default'] or \
        auth.scopes == ['https://{0}/.default'.format(GRAPH_HOST)]


def test_managed_identity_system_assigned(config):
    auth = GraphAuth(dict(config, auth_method='Managed Identity',
                          tenant_id='', client_id=''))
    assert auth.auth_method == 'Managed Identity'


# --- execute_graph_request -----------------------------------------------------

def test_get_request_returns_response(config, fake):
    from msgraph_generic.operations import execute_graph_request
    result = execute_graph_request(config, {'url': '/v1.0/users?$top=2'})
    assert result['status_code'] == 200
    assert result['response']['value'][0]['displayName'] == 'Alice'


def test_post_request_carries_body(config, fake):
    from msgraph_generic.operations import execute_graph_request
    result = execute_graph_request(config, {
        'url': '/v1.0/me/sendMail',
        'method': 'POST',
        'request_body': {'message': {'subject': 'hi'}},
    })
    assert result['status_code'] == 202
    assert result['response']['echo'] == {'message': {'subject': 'hi'}}


def test_pagination_merges_pages(config, fake):
    from msgraph_generic.operations import execute_graph_request
    result = execute_graph_request(config, {
        'url': '/v1.0/users', 'paginate': True, 'max_pages': 5})
    assert result['pages'] == 2
    assert result['count'] == 4
    assert [u['displayName'] for u in result['items']] == \
        ['Alice', 'Bob', 'Alice', 'Bob']


def test_pagination_refuses_foreign_next_link(config, fake):
    from msgraph_generic.operations import execute_graph_request
    fake.evil_next_link = True
    with pytest.raises(ConnectorError) as excinfo:
        execute_graph_request(config, {'url': '/v1.0/users', 'paginate': True})
    assert 'nextLink' in str(excinfo.value)


def test_download_returns_base64(config, fake):
    from msgraph_generic.operations import execute_graph_request
    result = execute_graph_request(config, {'url': '/v1.0/files/photo',
                                            'download': True})
    assert result['content_type'] == 'image/png'
    assert base64.b64decode(result['content_base64']) == PHOTO_BYTES
    assert result['size'] == len(PHOTO_BYTES)


def test_download_requires_get(config):
    from msgraph_generic.operations import execute_graph_request
    with pytest.raises(ConnectorError) as excinfo:
        execute_graph_request(config, {'url': '/v1.0/me', 'method': 'POST',
                                       'download': True})
    assert 'GET' in str(excinfo.value)


def test_graph_error_is_normalized(config, fake):
    from msgraph_generic.operations import execute_graph_request
    with pytest.raises(ConnectorError) as excinfo:
        execute_graph_request(config, {'url': '/v1.0/nonexistent'})
    assert 'NotFound' in str(excinfo.value)


def test_url_guards(config):
    from msgraph_generic.operations import execute_graph_request
    with pytest.raises(ConnectorError) as excinfo:
        execute_graph_request(config, {'url': 'https://evil.example.com/v1.0/users'})
    assert 'not a full URL' in str(excinfo.value)
    with pytest.raises(ConnectorError):
        execute_graph_request(config, {'url': '/v1.0/../admin/users'})


def test_url_version_prefix_overrides_config(config, fake):
    from msgraph_generic.operations import execute_graph_request
    with pytest.raises(ConnectorError):
        # the fake serves v1.0 only, but the version prefix must be honored
        execute_graph_request(config, {'url': '/beta/me'})
    paths = [path for _, path, _ in fake.requests if path.startswith('/')]
    assert paths[-1] == '/beta/me'


# --- batch ----------------------------------------------------------------------

def test_batch_round_trip(config, fake):
    from msgraph_generic.operations import graph_batch
    result = graph_batch(config, {'requests': [
        {'id': '1', 'method': 'GET', 'url': '/me'},
        {'id': '2', 'method': 'GET', 'url': '/users'},
    ]})
    assert result['total'] == 2
    assert result['failed_count'] == 0
    assert result['responses'][0]['body']['echo']['url'] == '/me'


def test_batch_rejects_more_than_twenty(config):
    from msgraph_generic.operations import graph_batch
    requests = [{'id': str(i), 'method': 'GET', 'url': '/users'} for i in range(21)]
    with pytest.raises(ConnectorError) as excinfo:
        graph_batch(config, {'requests': requests})
    assert '20' in str(excinfo.value)


def test_batch_rejects_absolute_urls(config):
    from msgraph_generic.operations import graph_batch
    with pytest.raises(ConnectorError) as excinfo:
        graph_batch(config, {'requests': [
            {'id': '1', 'method': 'GET', 'url': 'https://evil.example.com/me'}]})
    assert 'relative' in str(excinfo.value)


def test_validate_batch_normalizes():
    cleaned = validate_batch([
        {'method': 'get', 'url': 'users'},
        {'id': 'x', 'method': 'POST', 'url': '/me/sendMail', 'body': {'a': 1}},
    ])
    assert cleaned[0]['id'] == '0'
    assert cleaned[0]['method'] == 'GET'
    assert cleaned[1]['body'] == {'a': 1}


# --- url normalization ------------------------------------------------------------

def test_normalize_graph_url():
    host = 'graph.microsoft.com'
    assert normalize_graph_url('users', host, 'v1.0') == '/v1.0/users'
    assert normalize_graph_url('/users', host, 'v1.0') == '/v1.0/users'
    assert normalize_graph_url('/v1.0/users', host, 'beta') == '/v1.0/users'
    assert normalize_graph_url('/beta/users', host, 'v1.0') == '/beta/users'
    with pytest.raises(ConnectorError):
        normalize_graph_url('https://graph.microsoft.com/v1.0/users', host, 'v1.0')
    with pytest.raises(ConnectorError):
        normalize_graph_url('/v1.0/../users', host, 'v1.0')


# --- persistence -------------------------------------------------------------------

def test_persist_without_connector_info_is_memory_only(config):
    from msgraph_generic.auth import persist
    updates = {'msal_token_cache': '{"x": 1}'}
    persist(config, None, updates)
    assert config['msal_token_cache'] == '{"x": 1}'
    assert saved_configs == []


def test_persist_calls_the_platform_writer(config, connector_info, monkeypatch):
    import msgraph_generic.auth as auth_module
    calls = []
    monkeypatch.setattr(auth_module, 'update_connnector_config',
                        lambda *a, **k: calls.append(a))
    auth_module.persist(config, connector_info, {'msal_token_cache': '{}'})
    assert len(calls) == 1
    name, version, saved, config_id = calls[0]
    assert name == 'microsoft-graph-generic-v2'
    assert version == '2.0.0'
    assert config_id == 'cfg-123'
    assert saved['msal_token_cache'] == '{}'


# --- execute_api_request (generic pass-through) and body handling ------------

def test_execute_api_request_is_the_generic_get(config, fake):
    from msgraph_generic.operations import execute_api_request
    result = execute_api_request(config, {'url': '/v1.0/users?$top=2', 'method': 'GET'})
    assert result['status_code'] == 200
    assert result['response']['value'][0]['displayName'] == 'Alice'


def test_execute_api_request_matches_execute_graph_request(config, fake):
    from msgraph_generic.operations import execute_api_request, execute_graph_request
    params = {'url': '/v1.0/users?$top=2', 'method': 'GET'}
    assert execute_api_request(config, params) == execute_graph_request(config, params)


def test_execute_api_request_post_body(config, fake):
    from msgraph_generic.operations import execute_api_request
    result = execute_api_request(config, {'url': '/v1.0/me/sendMail', 'method': 'POST',
                                          'request_body': {'message': {'subject': 'hi'}}})
    assert result['response']['echo'] == {'message': {'subject': 'hi'}}


def test_json_string_body_is_parsed(config, fake):
    """A playbook variable arrives as text: it must be sent as JSON, not as a plain string."""
    from msgraph_generic.operations import execute_api_request
    result = execute_api_request(config, {'url': '/v1.0/me/sendMail', 'method': 'POST',
                                          'request_body': '{"message": {"subject": "from text"}}'})
    assert result['response']['echo'] == {'message': {'subject': 'from text'}}


def test_plain_text_body_passes_through(config, fake):
    from msgraph_generic.operations import execute_api_request
    result = execute_api_request(config, {'url': '/v1.0/me/sendMail', 'method': 'POST',
                                          'request_body': 'not json at all'})
    assert result['response']['echo'] == 'not json at all'
