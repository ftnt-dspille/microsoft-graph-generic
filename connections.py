"""Generic Microsoft Graph client used by the connector operations.

Every call carries a Bearer token acquired through auth.GraphAuth. URLs are
relative to the configured Graph host and API version (for example
https://graph.microsoft.com/v1.0/users); a full URL is refused so the token
only ever goes to the configured Graph endpoint. @odata.nextLink pagination
is followed only while the next link points at the same Graph host.

Binary downloads are returned base64-encoded; $batch requests are validated
against Graph's 20-request limit before they are sent.
"""

from __future__ import annotations

import base64
import json
import uuid
from urllib.parse import unquote, urlparse

import requests
from connectors.core.connector import ConnectorError, get_logger

from .auth import GraphAuth

logger = get_logger('microsoft-graph-generic-v2')

DEFAULT_TIMEOUT = 30
MAX_BATCH_REQUESTS = 20
ALLOWED_METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')
VERSIONS = ('v1.0', 'beta')


def json_object(value, name: str) -> dict:
    """A dict from a dict or a JSON object string, or an error."""
    if value in (None, '', 'null'):
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            raise ConnectorError('{0} must be a JSON object'.format(name))
        if isinstance(parsed, dict):
            return parsed
    raise ConnectorError('{0} must be a JSON object'.format(name))


def normalize_graph_url(url: str, graph_host: str, api_version: str) -> str:
    """A path under https://{graph_host}, or an error.

    Accepts "users", "/users" or "/v1.0/users"; a leading version segment
    that differs from the configured one is honored. A full URL, a ".."
    segment (also percent-encoded, up to three layers) or a backslash is
    refused, so the Graph token can never be sent to another host.
    """
    url = str(url or '').strip()
    if not url:
        raise ConnectorError('URL is required')
    decoded = url
    for _ in range(3):
        decoded = unquote(decoded)
    if urlparse(url).scheme or urlparse(url).netloc or '..' in decoded.split('/') \
            or '\\' in decoded:
        raise ConnectorError('URL must be a Graph path such as /v1.0/users or '
                             'me/messages - not a full URL')
    path = url if url.startswith('/') else '/' + url
    for version in VERSIONS:
        prefix = '/' + version
        if path == prefix or path.startswith(prefix + '/'):
            api_version = version
            path = path[len(prefix):] or '/'
            break
    return '/{0}{1}'.format(api_version, path if path != '/' else '')


def check_next_link(next_link: str, graph_host: str) -> str:
    """A next-link URL, only when it points at the configured Graph host."""
    next_link = str(next_link or '').strip()
    if not next_link:
        raise ConnectorError('Empty nextLink')
    parsed = urlparse(next_link)
    if parsed.netloc.lower() != graph_host.lower():
        raise ConnectorError('nextLink points at {0!r}, not the configured Graph '
                             'host; refusing to follow it'.format(parsed.netloc))
    return next_link


def validate_batch(requests_list) -> list:
    """Graph $batch payload checks: a list of <= 20 relative requests."""
    if isinstance(requests_list, str):
        try:
            requests_list = json.loads(requests_list)
        except ValueError:
            raise ConnectorError('Requests must be a JSON array of batch requests')
    if not isinstance(requests_list, list) or not requests_list:
        raise ConnectorError('Requests must be a non-empty JSON array of batch requests')
    if len(requests_list) > MAX_BATCH_REQUESTS:
        raise ConnectorError('A Graph batch carries at most {0} requests; got '
                             '{1}'.format(MAX_BATCH_REQUESTS, len(requests_list)))
    cleaned = []
    for index, item in enumerate(requests_list):
        if not isinstance(item, dict):
            raise ConnectorError('Request {0} of the batch must be an object'.format(index))
        url = str(item.get('url') or '')
        if urlparse(url).scheme or urlparse(url).netloc:
            raise ConnectorError('Request {0}: batch URLs must be relative '
                                 '(for example /users)'.format(index))
        cleaned.append({
            'id': str(item.get('id') or index),
            'method': str(item.get('method') or 'GET').upper(),
            'url': url if url.startswith('/') else '/' + url,
            **({'body': item['body']} if 'body' in item and item['body'] is not None else {}),
            **({'headers': item['headers']} if isinstance(item.get('headers'), dict) else {}),
        })
    return cleaned


class GraphClient:
    """Bearer-token client for the Microsoft Graph REST API."""

    def __init__(self, config: dict, connector_info: dict = None):
        self.auth = GraphAuth(config)
        self.verify_ssl = self.auth.verify_ssl
        self.timeout = self.auth.timeout
        self.connector_info = connector_info
        self.session = requests.Session()

    def _bearer(self) -> str:
        token = self.auth.acquire_token(self.connector_info)
        return 'Bearer {0}'.format(token['access_token'])

    def request(self, method: str, url: str, query_params: dict = None,
                request_body=None, extra_headers: dict = None,
                api_version: str = None) -> requests.Response:
        method = (method or 'GET').upper()
        if method not in ALLOWED_METHODS:
            raise ConnectorError('method must be one of: {0}'.format(', '.join(ALLOWED_METHODS)))
        api_version = api_version if api_version in VERSIONS else self.auth.config.get(
            'api_version') or 'v1.0'
        path = normalize_graph_url(url, self.auth.graph_host, api_version)
        full_url = 'https://{0}{1}'.format(self.auth.graph_host, path)
        headers = {
            'Authorization': self._bearer(),
            'Accept': 'application/json',
            'client-request-id': str(uuid.uuid4()),
        }
        if extra_headers:
            headers.update({str(k): str(v) for k, v in extra_headers.items()})
        kwargs = {'params': query_params, 'headers': headers,
                  'timeout': self.timeout, 'verify': self.verify_ssl}
        if request_body is not None and method not in ('GET', 'DELETE'):
            if isinstance(request_body, (dict, list)):
                kwargs['json'] = request_body
            else:
                headers['Content-Type'] = 'text/plain'
                kwargs['data'] = str(request_body)
        try:
            return self.session.request(method, full_url, **kwargs)
        except requests.RequestException as error:
            raise ConnectorError('{0} {1} failed: {2}'.format(method, full_url, error))

    def _error(self, method: str, url: str, response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return '{0} {1} returned HTTP {2}: {3}'.format(
                method, url, response.status_code, response.text[:200])
        error = payload.get('error') if isinstance(payload, dict) else None
        if isinstance(error, dict):
            return '{0} {1} returned HTTP {2} {3}: {4}'.format(
                method, url, response.status_code, error.get('code', ''),
                error.get('message', ''))
        return '{0} {1} returned HTTP {2}: {3}'.format(
            method, url, response.status_code, json.dumps(payload)[:300])

    def execute(self, method: str, url: str, query_params: dict = None,
                request_body=None, extra_headers: dict = None,
                api_version: str = None, paginate: bool = False,
                max_pages: int = 10, download: bool = False) -> dict:
        """One Graph call, optionally paged or downloaded."""
        method = (method or 'GET').upper()
        if download and method != 'GET':
            raise ConnectorError('Download applies to GET requests only')
        response = self.request(method, url, query_params=query_params,
                                request_body=request_body, extra_headers=extra_headers,
                                api_version=api_version)
        if response.status_code >= 400:
            raise ConnectorError(self._error(method, url, response))
        if download:
            return {
                'content_base64': base64.b64encode(response.content).decode('ascii'),
                'content_type': response.headers.get('Content-Type', ''),
                'size': len(response.content),
                'status_code': response.status_code,
            }
        try:
            payload = response.json()
        except ValueError:
            return {'status_code': response.status_code, 'response_text': response.text[:10000]}
        if paginate and method == 'GET' and isinstance(payload, dict):
            return self._paginate(payload, max_pages)
        return {'status_code': response.status_code, 'response': payload}

    def _paginate(self, first_payload: dict, max_pages: int = 10) -> dict:
        try:
            max_pages = max(1, min(int(max_pages or 10), 100))
        except (TypeError, ValueError):
            max_pages = 10
        items = []
        pages = 0
        payload = first_payload
        next_link = None
        while pages < max_pages:
            items.extend(payload.get('value') or [])
            pages += 1
            next_link = payload.get('@odata.nextLink')
            if not next_link:
                break
            next_link = check_next_link(next_link, self.auth.graph_host)
            try:
                response = self.session.get(
                    next_link, timeout=self.timeout, verify=self.verify_ssl,
                    headers={'Authorization': self._bearer(),
                             'Accept': 'application/json'})
            except requests.RequestException as error:
                raise ConnectorError('Following nextLink failed: {0}'.format(error))
            if response.status_code >= 400:
                raise ConnectorError(self._error('GET', next_link, response))
            try:
                payload = response.json()
            except ValueError:
                raise ConnectorError('nextLink response was not JSON')
        result = {'items': items, 'count': len(items), 'pages': pages}
        if '@odata.count' in first_payload:
            result['total_count'] = first_payload.get('@odata.count')
        return result

    def batch(self, requests_list, api_version: str = None) -> dict:
        cleaned = validate_batch(requests_list)
        response = self.request('POST', '/$batch', request_body={'requests': cleaned},
                                api_version=api_version)
        if response.status_code >= 400:
            raise ConnectorError(self._error('POST', '/$batch', response))
        try:
            payload = response.json()
        except ValueError:
            raise ConnectorError('$batch returned a non-JSON response')
        responses = payload.get('responses') or []
        failed = [r for r in responses if int(r.get('status', 500) or 500) >= 400]
        return {'status_code': response.status_code,
                'responses': responses,
                'total': len(responses),
                'failed_count': len(failed),
                'failed_ids': [str(r.get('id')) for r in failed]}

    def health_check(self) -> dict:
        """Token acquisition plus a cheap authenticated GET of the metadata doc."""
        response = self.request('GET', '/$metadata')
        if response.status_code >= 400:
            raise ConnectorError(self._error('GET', '/$metadata', response))
        return {'connected': True,
                'graph_host': self.auth.graph_host,
                'api_version': self.auth.config.get('api_version') or 'v1.0',
                'auth_method': self.auth.auth_method,
                'scopes': self.auth.scopes}
