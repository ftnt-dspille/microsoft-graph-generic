"""Microsoft Entra ID authentication for the generic Microsoft Graph connector.

Five auth methods, all through MSAL:

- **Client Secret**: ConfidentialClientApplication.acquire_token_for_client.
- **Client Certificate**: the same, with a client_credential dict built from
  a PEM private key plus either a thumbprint or the public certificate
  (MSAL 1.35+ computes the SHA-256 thumbprint itself when the public
  certificate is given; Subject Name/Issuer auth also works).
- **Device Code**: PublicClientApplication.initiate_device_flow, then
  acquire_token_by_device_flow. The flow dict is stored in the connector
  configuration between the two operations.
- **Authorization Code** (delegated, PKCE): initiate_auth_code_flow, the
  user signs in at the returned URL, and complete_auth_login hands the
  redirected URL back to acquire_token_by_auth_code_flow.
- **Managed Identity**: msal.ManagedIdentityClient with a system-assigned or
  user-assigned identity, for FortiSOAR running in an Azure VM or Arc server.

Delegated and interactive tokens must survive between playbook runs, so the
serialized MSAL token cache and the pending flow dicts are stored in the
connector configuration itself (the pattern the official Fortinet Microsoft
connectors use via connectors.core.utils.update_connnector_config). Note the
triple n in that function name: it is Fortinet's published API.
"""

from __future__ import annotations

import json
import time
from urllib.parse import parse_qs, urlparse

import msal
from connectors.core.connector import ConnectorError, get_logger

try:
    from connectors.core.utils import update_connnector_config
except ImportError:  # offline test stubs provide their own
    def update_connnector_config(*args, **kwargs):
        raise ConnectorError('update_connnector_config is unavailable outside FortiSOAR')

logger = get_logger('microsoft-graph-generic-v2')

DEFAULT_AUTHORITY = 'https://login.microsoftonline.com'
DEFAULT_GRAPH_HOST = 'graph.microsoft.com'
DEFAULT_REDIRECT = 'http://localhost'
AUTH_METHODS = ('Client Secret', 'Client Certificate', 'Device Code',
                'Authorization Code', 'Managed Identity')
DELEGATED_METHODS = ('Device Code', 'Authorization Code')
CONFIG_KEYS = ('msal_token_cache', 'msal_device_flow', 'msal_auth_flow')


def persist(config: dict, connector_info: dict, updates: dict) -> None:
    """Store auth state in the connector configuration, in place and on the box."""
    config.update(updates)
    if not connector_info:
        return
    name = connector_info.get('connector_name')
    version = connector_info.get('connector_version')
    config_id = connector_info.get('config_id') or config.get('config_id')
    if not (name and version and config_id):
        logger.debug('connector_info incomplete; auth state kept in memory only')
        return
    try:
        update_connnector_config(name, version, config, config_id)
    except Exception as error:  # never fail an operation because of a save
        logger.error('Could not persist connector configuration: {0}'.format(error))


def _bool_param(value):
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in ('true', '1', 'yes')


def _override_url(value: str, label: str) -> str:
    """An http(s) URL (path allowed) with no credentials, query or fragment, without a trailing slash."""
    try:
        parts = urlparse(value)
        valid = (parts.scheme in ('http', 'https') and bool(parts.hostname) and not parts.username
                 and not parts.password and not parts.query and not parts.fragment and '\\' not in value)
    except ValueError:
        valid = False
    if not valid:
        raise ConnectorError('{0} must be an http or https URL without credentials, query or '
                             'fragment: {1!r}'.format(label, value))
    return value.rstrip('/')


def graph_base(host: str, default: str, label: str) -> tuple:
    """(host, base URL) for the Graph Host field.

    A bare hostname (optionally host:port) or an https URL without a path keeps today's behavior:
    base is https://<host>. An http URL or a URL with a path is the mock/proxy override (for
    example a mock server pack URL); it is used as the API base as given.
    """
    host = (host or '').strip().rstrip('/')
    if not host:
        return default, 'https://' + default
    if '://' in host:
        parsed = urlparse(host)
        if parsed.scheme == 'https' and parsed.netloc and not parsed.path:
            return normalize_host(host, default, label), 'https://' + parsed.netloc
        base = _override_url(host, label)
        return urlparse(base).netloc, base
    host = normalize_host(host, default, label)
    return host, 'https://' + host


def normalize_host(host: str, default: str, label: str) -> str:
    """A bare hostname (optionally host:port), or an error.

    A scheme with no path is tolerated and reduced to its netloc, so
    https://graph.microsoft.com works as well as graph.microsoft.com.
    """
    host = (host or '').strip().rstrip('/')
    if not host:
        return default
    if '://' in host:
        parsed = urlparse(host)
        if parsed.scheme != 'https' or not parsed.netloc or parsed.path:
            raise ConnectorError('{0} must be a bare https hostname, for example {1}'.format(
                label, default))
        host = parsed.netloc
    if not host or '@' in host or '/' in host or '\\' in host or ' ' in host:
        raise ConnectorError('{0} must be a bare hostname, for example {1}'.format(label, default))
    return host


def normalize_authority(authority_host: str) -> str:
    host = (authority_host or '').strip().rstrip('/') or DEFAULT_AUTHORITY
    if '://' not in host:
        host = 'https://' + host
    parsed = urlparse(host)
    if parsed.scheme == 'https' and parsed.netloc and not parsed.path:
        return host
    # A path or plain http is the mock/proxy override; MSAL itself still requires https.
    return _override_url(host, 'Authority Host')


class GraphAuth:
    """Token acquisition for one connector configuration."""

    def __init__(self, config: dict):
        self.config = config
        self.auth_method = (config.get('auth_method') or 'Client Secret').strip()
        if self.auth_method not in AUTH_METHODS:
            raise ConnectorError('auth_method must be one of: {0}'.format(', '.join(AUTH_METHODS)))
        self.authority_host = normalize_authority(config.get('authority_host'))
        self.graph_host, self.graph_base = graph_base(config.get('graph_host'), DEFAULT_GRAPH_HOST, 'Graph Host')
        # Scopes name the real Graph resource unless a host name was configured (sovereign clouds).
        self._scope_host = DEFAULT_GRAPH_HOST if self.graph_base != 'https://' + self.graph_host else self.graph_host
        self.tenant_id = (config.get('tenant_id') or '').strip()
        self.client_id = (config.get('client_id') or '').strip()
        self.verify_ssl = _bool_param(config.get('verify_ssl'))
        self.timeout = int(config.get('timeout') or 30)
        if self.auth_method == 'Managed Identity':
            if not self.client_id:
                # user-assigned identity id may come from its own field
                self.client_id = (config.get('managed_identity_client_id') or '').strip()
        elif not self.tenant_id:
            raise ConnectorError('Tenant ID is required for {0} authentication'.format(
                self.auth_method))
        if self.auth_method != 'Managed Identity' and not self.client_id:
            raise ConnectorError('Client ID is required for {0} authentication'.format(
                self.auth_method))
        self.authority = '{0}/{1}'.format(self.authority_host, self.tenant_id or 'organizations')
        self.scopes = self._scopes()

    def _scopes(self) -> list:
        configured = (self.config.get('scopes') or '').strip()
        if configured:
            parts = [part for part in
                     configured.replace(',', ' ').split(' ') if part.strip()]
            scopes = [part if '://' in part
                      else 'https://{0}/{1}'.format(self._scope_host, part.lstrip('/'))
                      for part in parts]
        else:
            scopes = ['https://{0}/.default'.format(self._scope_host)]
        # offline_access is a reserved scope MSAL adds itself for the
        # delegated (public client) flows; passing it raises a ValueError.
        return scopes

    # --- MSAL apps --------------------------------------------------------

    def _msal_kwargs(self, token_cache=None) -> dict:
        return {'authority': self.authority, 'token_cache': token_cache,
                'verify': self.verify_ssl, 'timeout': self.timeout,
                'instance_discovery': False}

    def _cca(self, token_cache=None) -> msal.ConfidentialClientApplication:
        credential = self.config.get('client_secret')
        if self.auth_method == 'Client Certificate':
            credential = self._certificate_credential()
        if not credential:
            raise ConnectorError('Client Secret or a client certificate is required '
                                 'for {0} authentication'.format(self.auth_method))
        return msal.ConfidentialClientApplication(
            self.client_id, client_credential=credential, **self._msal_kwargs(token_cache))

    def _certificate_credential(self) -> dict:
        private_key = self.config.get('private_key') or ''
        if isinstance(private_key, dict):
            # a File-type configuration field resolves to {'@type': 'File', '@id': ...}
            private_key = self._load_file_iri(private_key)
        private_key = (private_key or '').strip()
        if 'PRIVATE KEY' not in private_key:
            raise ConnectorError('Private Key must contain a PEM private key')
        credential = {'private_key': private_key}
        thumbprint = (self.config.get('thumbprint') or '').strip()
        public_certificate = (self.config.get('public_certificate') or '').strip()
        passphrase = self.config.get('certificate_passphrase')
        if public_certificate:
            credential['public_certificate'] = public_certificate
        if thumbprint:
            credential['thumbprint'] = thumbprint
        if passphrase:
            credential['passphrase'] = passphrase
        if not (thumbprint or public_certificate):
            raise ConnectorError('Provide the certificate thumbprint or the public '
                                 'certificate alongside the private key')
        return credential

    @staticmethod
    def _load_file_iri(field) -> str:
        from integrations.crudhub import make_request
        iri = field.get('@id')
        logger.debug('Loading private key file iri: {0}'.format(iri))
        data = make_request(iri, 'GET')
        try:
            import base64
            return base64.b64decode(data, validate=True).decode('utf-8')
        except Exception:
            return data

    def _pca(self, token_cache=None) -> msal.PublicClientApplication:
        return msal.PublicClientApplication(self.client_id, **self._msal_kwargs(token_cache))

    # --- token acquisition --------------------------------------------------

    def acquire_token(self, connector_info: dict = None) -> dict:
        """A token response (access_token included) for the configured method."""
        if self.auth_method == 'Client Secret' or self.auth_method == 'Client Certificate':
            result = self._cca().acquire_token_for_client(scopes=self.scopes)
            return self._checked(result)
        if self.auth_method == 'Managed Identity':
            return self._acquire_managed_identity()
        return self._acquire_delegated(connector_info)

    def _acquire_managed_identity(self) -> dict:
        from requests import Session
        identity = msal.UserAssignedManagedIdentity(client_id=self.client_id) \
            if self.client_id else msal.SystemAssignedManagedIdentity()
        client = msal.ManagedIdentityClient(identity, http_client=Session())
        result = client.get_token('https://{0}/.default'.format(self._scope_host))
        return self._checked(result)

    def _acquire_delegated(self, connector_info: dict) -> dict:
        cache = self._load_cache()
        app = self._pca(cache)
        accounts = app.get_accounts()
        if accounts:
            result = app.acquire_token_silent(self.scopes, account=accounts[0])
            if result and 'access_token' in result:
                self._save_cache(app, connector_info)
                return result
            if result and result.get('error') not in (None, 'interaction_required',
                                                      'invalid_grant'):
                return self._checked(result)
        raise ConnectorError('No signed-in user for this configuration. Run '
                             'Start Device Login and Complete Device Login (or '
                             'Get Auth Code URL and Complete Auth Login) first.')

    @staticmethod
    def _checked(result: dict) -> dict:
        if result.get('access_token'):
            return result
        description = result.get('error_description') or json.dumps(result)[:300]
        raise ConnectorError('Authentication failed ({0}): {1}'.format(
            result.get('error'), description))

    # --- device code flow ---------------------------------------------------

    def start_device_login(self, connector_info: dict) -> dict:
        flow = self._pca().initiate_device_flow(scopes=self.scopes)
        if not flow or flow.get('error'):
            raise ConnectorError('Could not start device login: {0}'.format(
                flow.get('error_description') if flow else 'no flow returned'))
        persist(self.config, connector_info, {'msal_device_flow': flow})
        return {
            'user_code': flow.get('user_code'),
            'verification_uri': flow.get('verification_uri'),
            'expires_in': flow.get('expires_in'),
            'message': flow.get('message') or
            'Sign in at {0} and enter code {1}'.format(
                flow.get('verification_uri'), flow.get('user_code')),
            'scopes': self.scopes,
        }

    def complete_device_login(self, connector_info: dict,
                              wait_seconds: int = 120) -> dict:
        flow = self.config.get('msal_device_flow')
        if not flow:
            raise ConnectorError('No pending device login. Run Start Device Login first.')
        wait_seconds = max(5, min(int(wait_seconds or 120), 600))
        # bound MSAL's blocking poll loop to the requested wait
        flow['expires_at'] = min(flow.get('expires_at') or time.time() + wait_seconds,
                                 time.time() + wait_seconds)
        app = self._pca(self._load_cache())
        result = app.acquire_token_by_device_flow(flow)
        self._checked(result)
        self._save_cache(app, connector_info)
        persist(self.config, connector_info, {'msal_device_flow': None})
        return self._login_result(result)

    # --- authorization code flow --------------------------------------------

    def get_auth_code_url(self, connector_info: dict) -> dict:
        redirect_uri = (self.config.get('redirect_url') or DEFAULT_REDIRECT).strip()
        flow = self._pca().initiate_auth_code_flow(scopes=self.scopes,
                                                   redirect_uri=redirect_uri)
        persist(self.config, connector_info, {'msal_auth_flow': flow})
        return {'authorization_url': flow.get('auth_uri'),
                'redirect_uri': redirect_uri,
                'instructions': 'Open the URL, sign in, and pass the address you '
                                'were redirected to (including ?code=...) to '
                                'Complete Auth Login.'}

    def complete_auth_login(self, connector_info: dict, redirected_url: str = None,
                            code: str = None) -> dict:
        flow = self.config.get('msal_auth_flow')
        if not flow:
            raise ConnectorError('No pending auth-code login. Run Get Auth Code URL first.')
        auth_response = self._auth_response(redirected_url, code)
        if not auth_response.get('code'):
            raise ConnectorError('No authorization code found. Pass the full '
                                 'redirected URL or the code itself.')
        app = self._pca(self._load_cache())
        try:
            result = app.acquire_token_by_auth_code_flow(flow, auth_response)
        except ValueError as error:
            # MSAL signals CSRF/state mismatches as ValueError
            raise ConnectorError('Sign-in could not be completed: {0}'.format(error))
        self._checked(result)
        self._save_cache(app, connector_info)
        persist(self.config, connector_info, {'msal_auth_flow': None})
        return self._login_result(result)

    @staticmethod
    def _auth_response(redirected_url: str, code: str) -> dict:
        text = (redirected_url or '').strip()
        if text and 'code=' in text:
            query = urlparse(text).query or text.split('?', 1)[-1]
            parsed = parse_qs(query)
            response = {key: values[0] for key, values in parsed.items() if values}
            if response.get('code'):
                return response
        return {'code': (code or '').strip()}

    # --- cache plumbing -------------------------------------------------------

    def _load_cache(self):
        cache = msal.SerializableTokenCache()
        saved = self.config.get('msal_token_cache')
        if saved:
            try:
                cache.deserialize(saved)
            except Exception as error:
                logger.error('Stored token cache was unreadable and is discarded: '
                             '{0}'.format(error))
        return cache

    def _save_cache(self, app, connector_info: dict) -> None:
        cache = app.token_cache
        updates = {}
        if hasattr(cache, 'serialize'):
            updates['msal_token_cache'] = cache.serialize()
        persist(self.config, connector_info, updates)

    @staticmethod
    def _login_result(result: dict) -> dict:
        return {
            'signed_in': True,
            'username': (result.get('id_token_claims') or {}).get('preferred_username'),
            'scopes': result.get('scope'),
            'expires_on': int(time.time() + int(result.get('expires_in') or 0)),
        }
