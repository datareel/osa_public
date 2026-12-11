# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The shared pieces of the SIP trader's OAuth REST brokers (Schwab, TradeStation), ported from PROD's
cpp/osa_trader/broker_http.h with the same behaviour: one HTTPS call (no redirects, TLS checked, the answer's
headers kept), form encoding, the OAuth 2 token store + refresh both brokers use, and the order map.

Tokens (design rule 11/18: Schwab and TradeStation log in with OAuth): the account owner logs in once in a browser
(osa_broker_login.py, automate/osa_broker_login.sh), the access + refresh tokens go to
OSA's encrypted key store (record <api>/<mode>/oauth; a session token is a key: encrypted at rest; a plain
trading/<api>/<mode>/token/oauth.json is refused and named for automate/osa_webull_2fa_migrate.sh), the client id /
secret stay in the secrets database (environment only, never a file, argv or log). The trader refreshes the access
token itself; when the refresh token is gone or expired, the broker raises an auth error naming osa_broker_login,
and the trader takes no new orders (exits and the flatten keep trying).

A transport is a callable (method, url, headers: list of "Name: value", body: str) -> Reply; the tests use a fake one
(never a real broker), the brokers urllib_transport.
"""

from __future__ import annotations

import base64 as _b64
import json
import logging
import math
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from ..base import BrokerError, RedactFilter

USER_AGENT = 'osa_trader/1.0'


def py_str(v) -> str:
    """str() of a JSON value as Python prints it (PROD's reg::py_str)."""
    if v is None:
        return 'None'
    if isinstance(v, bool):
        return 'True' if v else 'False'
    if isinstance(v, float):
        if math.isnan(v):
            return 'nan'
        if math.isinf(v):
            return 'inf' if v > 0 else '-inf'
        return repr(v)
    if isinstance(v, (int, str)):
        return str(v)
    return json.dumps(v)


def get(d, key):
    """d[key] of an object, else None (PROD's get)."""
    return d.get(key) if isinstance(d, dict) else None


def upper(s: str) -> str:
    return ''.join(chr(ord(c) - 32) if 'a' <= c <= 'z' else c for c in s)


def lower(s: str) -> str:
    return ''.join(chr(ord(c) + 32) if 'A' <= c <= 'Z' else c for c in s)


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def num(o, key):
    """A number field (a number or a number text), else None (PROD's http::num)."""
    if not isinstance(o, dict) or key not in o:
        return None
    v = o[key]
    if is_num(v):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def fnum(v, what: str = '') -> float:
    """float(v) (PROD's fnum): a bad value raises."""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v)


def dumps(v) -> str:
    """json.dumps(v) (PROD's dumps_compact: ', ' and ': ' separators, ASCII escapes, insertion order)."""
    return json.dumps(v)


@dataclass
class Reply:
    status: int = 0                      # 0 = no answer (error says why)
    body: object = None                  # the parsed JSON body (None when empty / not JSON)
    text: str = ''                       # the raw body
    headers: dict = field(default_factory=dict)      # lower-case names
    error: str = ''

    def retry_after(self) -> float:
        v = self.headers.get('retry-after')
        if v is None:
            return -1
        try:
            return float(v.strip())
        except ValueError:
            return -1


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects are not followed (curl FOLLOWLOCATION 0): the 3xx comes back as the answer."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urllib_transport(timeout_sec: float):
    """HTTPS calls with the standard library: TLS checked (the default context), no redirects, the answer's headers
    kept with lower-case names. Network errors and timeouts come back as status 0 with the reason."""
    opener = urllib.request.build_opener(_NoRedirect())

    def call(method: str, url: str, headers: list, body: str) -> Reply:
        hdr = {'User-Agent': USER_AGENT}
        for h in headers:
            name, _, value = h.partition(':')
            hdr[name.strip()] = value.strip()
        data = body.encode() if (body or method in ('POST', 'PUT')) else None
        req = urllib.request.Request(url, data=data, method=method, headers=hdr)
        r = Reply()
        try:
            res = opener.open(req, timeout=timeout_sec)
        except urllib.error.HTTPError as error:
            res = error
        except (socket.timeout, TimeoutError) as error:
            r.error = f"timeout: {error}"
            return r
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, 'reason', error)
            r.error = ('timeout: ' if isinstance(reason, (socket.timeout, TimeoutError)) else 'network: ') + str(reason)
            return r
        try:
            r.status = int(res.status if hasattr(res, 'status') else res.code)
            raw = res.read() or b''
        except (OSError, ValueError) as error:
            return Reply(error=f"network: {error}")
        finally:
            try:
                res.close()
            except Exception:       # noqa: BLE001
                pass
        r.text = raw.decode('utf-8', 'replace')
        t = r.text.strip()
        if t:
            try:
                r.body = json.loads(t)
            except ValueError:
                r.body = None
        for k, v in (res.headers.items() if res.headers else []):
            r.headers[k.strip().lower()] = v.strip()
        return r

    return call


def urlq(s: str) -> str:
    """Percent-encoding of everything but A-Z a-z 0-9 - _ . ~ (upper-case hex)."""
    return urllib.parse.quote(s, safe='-_.~')


def urldecode(s: str) -> str:
    out = bytearray()
    i, b = 0, s.encode()
    while i < len(b):
        c = b[i]
        if c == ord('+'):
            out += b' '
        elif c == ord('%') and i + 2 < len(b):
            out.append(int(b[i + 1:i + 3], 16))
            i += 2
        else:
            out.append(c)
        i += 1
    return out.decode('utf-8', 'replace')


def form(kv) -> str:
    return '&'.join(f"{urlq(k)}={urlq(v)}" for k, v in kv)


def base64(s: str) -> str:
    return _b64.b64encode(s.encode()).decode()


def redact(text: str, secrets) -> str:
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, '<redacted>')
    return text


def env(name: str, environ=None) -> str:
    environ = os.environ if environ is None else environ
    return (environ.get(name) or '').strip()


def key(name: str, environ=None) -> str:
    """A broker key (app key / secret, OAuth client id / secret): only through keys.key_source.live_key() (the
    environment, then OSA's encrypted key store; never a plain file), as the C++ broker code (12/10/2026, as OOA).
    environ: tests only (a dict of made-up keys, read as it is)."""
    if environ is not None:
        return env(name, environ)
    from ...keys import key_source
    return (key_source.live_key(name)[0] or '').strip()


# ---- OAuth 2: the token file and the refresh
@dataclass
class OAuthConfig:
    api: str = ''                        # 'schwab'
    title: str = ''                      # 'Schwab'
    token_url: str = ''                  # the token endpoint
    authorize_url: str = ''              # the browser login page (osa_broker_login)
    client_id: str = field(default='', repr=False)
    client_secret: str = field(default='', repr=False)
    redirect_uri: str = ''
    scope: str = ''
    extra_query: str = ''                # more authorize parameters (TradeStation: audience=...)
    basic_auth: bool = True              # client id:secret as HTTP Basic (Schwab) or in the form (TradeStation)
    refresh_life_sec: float = 0.0        # > 0: the refresh token's own life (Schwab 7 days), for the warning


class MemoryTokenStore:
    """The token store on a dict (tests; C++ session_tokens::memory_store)."""
    name = 'memory'

    def __init__(self, values=None):
        self.values = {} if values is None else values

    def get(self, record):
        return True, self.values.get(record, ''), ''

    def put(self, record, value):
        self.values[record] = value
        return True, ''


class EncryptedTokenStore:
    """OSA's encrypted key store (osa_sip.keys; C++ session_tokens::encrypted_store)."""
    name = "OSA's encrypted key store"

    def get(self, record):
        from ...keys import key_source
        return key_source.session_token_get(record)

    def put(self, record, value):
        from ...keys import key_source
        return key_source.session_token_put(record, value)


# tests set a MemoryTokenStore here so that no test ever opens a real key database
DEFAULT_STORE = None


def plaintext_refusal(path, what) -> str:
    """'' unless a plain token file from before the encrypted store is at path (never read): then the refusal, naming
    the one-time migration (C++ session_tokens::plaintext_refusal)."""
    if not path or not os.path.lexists(path):
        return ''
    return (f"a plain text {what} file is at {path}: tokens are kept only in OSA's encrypted key store now. Run the "
            "one-time migration (it imports the file, checks it and shreds it): automate/osa_webull_2fa_migrate.sh "
            "--dry-run, then automate/osa_webull_2fa_migrate.sh")


class OAuth:
    """The tokens in OSA's encrypted key store (record <api>/<mode>/oauth) and the refresh (PROD's http::OAuth).
    token_file: where the plain file used to be (trading/<api>/<mode>/token/oauth.json): only checked, never read or
    written; its mode folder names the record. store: tests give MemoryTokenStore()."""

    def __init__(self, cfg: OAuthConfig, token_file, http, clock=None, store=None):
        self.cfg, self.file, self.http = cfg, str(token_file), http
        self.clock = clock or time.time
        self.store = store if store is not None else (DEFAULT_STORE or EncryptedTokenStore())
        self.record = f"{cfg.api}/{Path(self.file).parent.parent.name}/oauth"
        self._cache = None
        self.load_error = ''

    def __repr__(self) -> str:
        return f"OAuth({self.cfg.api}, {self.file})"

    def secrets(self) -> list:
        s = [self.cfg.client_secret]
        t = self.load()
        for k in ('access_token', 'refresh_token'):
            if k in t:
                s.append(py_str(t[k]))
        return s

    def access_token(self) -> str:
        """A valid access token (refreshed when under 2 minutes are left); raises an auth BrokerError naming the
        login."""
        t = self.load()
        if self.load_error:
            raise BrokerError(f"{self.cfg.title} token: {self.load_error}", 401, 'AUTH')
        now = float(self.clock())
        if 'access_token' in t and is_num(t.get('expires_at')) and t['expires_at'] - 120 > now:
            return py_str(t['access_token'])
        # about to refresh: read the store again first (another run may have refreshed it meanwhile)
        self._cache = None
        t = self.load()
        if self.load_error:
            raise BrokerError(f"{self.cfg.title} token: {self.load_error}", 401, 'AUTH')
        if 'access_token' in t and is_num(t.get('expires_at')) and t['expires_at'] - 120 > now:
            return py_str(t['access_token'])
        if not t.get('refresh_token'):
            raise self._need_login('no token yet')
        if is_num(t.get('refresh_expires_at')) and t['refresh_expires_at'] <= now:
            raise self._need_login('the refresh token expired')
        return self._exchange([('grant_type', 'refresh_token'), ('refresh_token', py_str(t['refresh_token']))], t)

    def login_url(self, state: str) -> str:
        """The browser login: the URL to open (then login_with the redirect URL the owner pastes back)."""
        u = (f"{self.cfg.authorize_url}?response_type=code&client_id={urlq(self.cfg.client_id)}"
             f"&redirect_uri={urlq(self.cfg.redirect_uri)}")
        if self.cfg.scope:
            u += '&scope=' + urlq(self.cfg.scope)
        if self.cfg.extra_query:
            u += '&' + self.cfg.extra_query
        return u + '&state=' + urlq(state)

    def login_with(self, pasted: str) -> None:
        code = pasted
        p = pasted.find('code=')
        if p >= 0:
            code = pasted[p + 5:]
            amp = code.find('&')
            code = urldecode(code if amp < 0 else code[:amp])
        code = code.strip()
        if not code:
            raise BrokerError(f"{self.cfg.title} login: no code in what was pasted", None, 'AUTH')
        self._exchange([('grant_type', 'authorization_code'), ('code', code), ('redirect_uri', self.cfg.redirect_uri)],
                       {}, fresh=True)

    def refresh_days_left(self) -> float:
        """Days left on the refresh token (-1 unknown): check_lines warns before the weekly re-login."""
        t = self.load()
        if not is_num(t.get('refresh_expires_at')):
            return -1
        return (t['refresh_expires_at'] - float(self.clock())) / 86400.0

    def expire(self) -> None:
        """The access token was refused (HTTP 401): the next access_token() refreshes it."""
        t = self.load()
        if 'access_token' in t:
            t['expires_at'] = 0.0
            self._save(t)

    def _need_login(self, why: str) -> BrokerError:
        return BrokerError(f"{self.cfg.title} login needed ({why}): run osa_broker_login --api {self.cfg.api} "
                           "and sign in", 401, 'AUTH')

    def _exchange(self, kv: list, old, fresh: bool = False) -> str:
        kv = list(kv)
        h = ['Content-Type: application/x-www-form-urlencoded', 'Accept: application/json']
        if self.cfg.basic_auth:
            h.append('Authorization: Basic ' + base64(f"{self.cfg.client_id}:{self.cfg.client_secret}"))
        else:
            kv += [('client_id', self.cfg.client_id), ('client_secret', self.cfg.client_secret)]
        r = self.http('POST', self.cfg.token_url, h, form(kv))
        if r.status != 200 or not isinstance(r.body, dict) or 'access_token' not in r.body:
            why = f"HTTP {r.status}" if r.status else r.error
            if isinstance(r.body, dict) and 'error' in r.body:
                why += ' ' + py_str(r.body['error'])
            if r.status in (400, 401):
                raise self._need_login('token refresh refused: ' + redact(why, self.secrets()))
            raise BrokerError(redact(f"{self.cfg.title} token: {why}", self.secrets()), r.status or None)
        now = float(self.clock())
        t = dict(old) if isinstance(old, dict) else {}
        t['access_token'] = r.body['access_token']
        life = float(r.body['expires_in']) if is_num(r.body.get('expires_in')) else 1200.0
        t['expires_at'] = now + life
        if r.body.get('refresh_token'):
            rotated = 'refresh_token' not in t or t['refresh_token'] != r.body['refresh_token']
            t['refresh_token'] = r.body['refresh_token']
            if (fresh or rotated) and self.cfg.refresh_life_sec > 0:
                t['refresh_expires_at'] = now + float(self.cfg.refresh_life_sec)
        if fresh:
            t['login_time'] = now
        self._save(t)
        return py_str(t['access_token'])

    def load(self) -> dict:
        """The tokens from the store, held in memory for the run (never raises: a refused plain file or a store that
        cannot be read leaves load_error, which access_token() raises as an auth error)."""
        if self._cache is not None:
            return self._cache
        self._cache = {}
        self.load_error = plaintext_refusal(self.file, self.cfg.title + ' OAuth token')
        if self.load_error:
            return self._cache
        ok, v, why = self.store.get(self.record)
        if not ok:
            self.load_error = f"the token store ({self.store.name}): {why}"
            return self._cache
        try:
            d = json.loads(v) if v else {}
        except ValueError:
            d = {}
        self._cache = d if isinstance(d, dict) else {}
        return self._cache

    def _save(self, t: dict) -> None:
        ok, why = self.store.put(self.record, dumps(t))
        if not ok:
            raise BrokerError(f"{self.cfg.title} token: cannot save it in the token store ({self.store.name}): {why}")
        self._cache = t


class TokenRedactFilter(RedactFilter):
    """The log redaction of an OAuth broker: the client secret and the token file's current tokens (they change
    with every refresh, so they are read at each record) never reach a log line."""

    def __init__(self, auth: OAuth):
        super().__init__([])
        self.auth = auth

    def filter(self, record: logging.LogRecord) -> bool:
        self.secrets = [s for s in self.auth.secrets() + [self.auth.cfg.client_id] if s and len(s) >= 4]
        return super().filter(record)


def install_token_redaction(auth: OAuth) -> None:
    flt = TokenRedactFilter(auth)
    for handler in logging.getLogger().handlers:
        handler.addFilter(flt)


class OrderMap:
    """Brokers without a client order id: our client_order_id -> the broker's order ids (newest last), in
    trading/<api>/<mode>/order_map.json (ids only, no secrets)."""

    def __init__(self, file):
        self.file = str(file)

    def load(self) -> dict:
        try:
            with open(self.file) as fh:
                d = json.loads(fh.read())
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def ids(self, cid: str) -> list:
        d = self.load()
        return [py_str(x) for x in d[cid]] if isinstance(d.get(cid), list) else []

    def remember(self, cid: str, oid: str, replaced: bool) -> None:
        d = self.load()
        chain = list(d[cid]) if replaced and isinstance(d.get(cid), list) else []
        chain.append(oid)
        d[cid] = chain
        Path(self.file).parent.mkdir(parents=True, exist_ok=True)
        tmp = f"{self.file}.tmp.{os.getpid()}"
        try:
            with open(tmp, 'w') as fh:
                fh.write(dumps(d))
            os.replace(tmp, self.file)
        except OSError as error:
            raise BrokerError(f"order map: cannot write {self.file}: {error}") from error

    def reverse_single(self) -> dict:
        """Our id of a broker order id (a single-order chain only, as Alpaca's open_order_map)."""
        return {py_str(v[0]): k for k, v in self.load().items() if isinstance(v, list) and len(v) == 1}


def read_json_object(file) -> dict:
    try:
        with open(file) as fh:
            d = json.loads(fh.read())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def write_json_quiet(file, d: dict) -> None:
    """PROD's save_spec: write and rename, a failure ignored."""
    tmp = f"{file}.tmp.{os.getpid()}"
    try:
        Path(file).parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, 'w') as fh:
            fh.write(dumps(d))
        os.replace(tmp, file)
    except OSError:
        pass
