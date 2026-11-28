"""Operation handlers for the generic Microsoft Graph connector."""

from __future__ import annotations

import json

from .auth import GraphAuth
from .connections import ConnectorError, GraphClient, json_object


def _client(config, connector_info=None):
    return GraphClient(config, connector_info)


def health_check(config, params=None, connector_info=None, **_):
    return _client(config, connector_info).health_check()


def _check_health(config, connector_info=None, **_):
    return health_check(config, {}, connector_info=connector_info)


def execute_graph_request(config, params, connector_info=None, **_):
    """Any Graph endpoint with any method; optional pagination and download."""
    client = _client(config, connector_info)
    return client.execute(
        method=params.get('method') or 'GET',
        url=params.get('url'),
        query_params=json_object(params.get('query_params'), 'Query Parameters') or None,
        request_body=_body(params.get('request_body')),
        extra_headers=json_object(params.get('extra_headers'), 'Extra Headers') or None,
        api_version=params.get('api_version'),
        paginate=_bool_param(params.get('paginate')),
        max_pages=_int_param(params.get('max_pages'), 10),
        download=_bool_param(params.get('download')),
    )


def execute_api_request(config, params, connector_info=None, **_):
    """Generic pass-through (the name new playbooks use); same behaviour as execute_graph_request."""
    return execute_graph_request(config, params, connector_info=connector_info)


def graph_batch(config, params, connector_info=None, **_):
    client = _client(config, connector_info)
    return client.batch(params.get('requests'), api_version=params.get('api_version'))


def start_device_login(config, params=None, connector_info=None, **_):
    auth = GraphAuth(config)
    if auth.auth_method != 'Device Code':
        raise ConnectorError('Start Device Login applies when Auth Method is '
                             'Device Code (configured: {0})'.format(auth.auth_method))
    return auth.start_device_login(connector_info)


def complete_device_login(config, params, connector_info=None, **_):
    auth = GraphAuth(config)
    if auth.auth_method != 'Device Code':
        raise ConnectorError('Complete Device Login applies when Auth Method is '
                             'Device Code (configured: {0})'.format(auth.auth_method))
    return auth.complete_device_login(connector_info,
                                      wait_seconds=_int_param(params.get('wait_seconds'), 120))


def get_auth_code_url(config, params=None, connector_info=None, **_):
    auth = GraphAuth(config)
    if auth.auth_method != 'Authorization Code':
        raise ConnectorError('Get Auth Code URL applies when Auth Method is '
                             'Authorization Code (configured: {0})'.format(auth.auth_method))
    return auth.get_auth_code_url(connector_info)


def complete_auth_login(config, params, connector_info=None, **_):
    auth = GraphAuth(config)
    if auth.auth_method != 'Authorization Code':
        raise ConnectorError('Complete Auth Login applies when Auth Method is '
                             'Authorization Code (configured: {0})'.format(auth.auth_method))
    return auth.complete_auth_login(
        connector_info,
        redirected_url=params.get('redirected_url'),
        code=params.get('code'),
    )


def _body(value):
    """A JSON body from a dict, a list, or a JSON string; text passes through."""
    if value in (None, '', 'null'):
        return None
    if isinstance(value, (dict, list, bool, int, float)):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return json.loads(text)
        except ValueError:
            return text
    return value


def _bool_param(value):
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in ('true', '1', 'yes')


def _int_param(value, default):
    if value in (None, '', 'null'):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConnectorError('expected a whole number, got {0!r}'.format(value))


operations = {
    'health_check': health_check,
    'execute_graph_request': execute_graph_request,
    'execute_api_request': execute_api_request,
    'graph_batch': graph_batch,
    'start_device_login': start_device_login,
    'complete_device_login': complete_device_login,
    'get_auth_code_url': get_auth_code_url,
    'complete_auth_login': complete_auth_login,
}
