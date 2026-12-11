# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Webull API of the SIP trader: Webull OpenAPI through the official SDK (webull-openapi-python-sdk),
paper (the sandbox) or live. The only code that imports the Webull SDK.

Its credentials come from the environment only (WEBULL_<MODE>_APP_KEY / _APP_SECRET / _ACCOUNT_ID,
WEBULL_OPENAPI_TOKEN_DIR); its data stays in $OSA_DATA/trading/webull/<mode>. The 2FA token (a session
token is a key: encrypted at rest) lives only in OSA's encrypted key store (osa_sip.keys, record
webull/<mode>/token); the SDK, which must have a file, gets it only while TradeClient starts, in the user's own
memory folder /dev/shm/osa-<uid>/webull/<mode> (0700, the file 0600), wiped right after (and on SIGTERM / SIGINT /
SIGHUP / exit), the refreshed token written back to the store. A plain token.txt left in the old token dir is
refused (never read) and names the one-time migration (automate/osa_webull_2fa_migrate.sh).
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import math
import os
import random
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import settings as trade_settings
from ..base import (CANCEL_FINAL_STATUSES, CANCEL_REFUSED_CODE, BrokerError, EndpointLimiter, RateBudget, _f, _items,
                    install_redaction)
from ..planner import price_text
from ..settings import TradeConfigError

log = logging.getLogger('osa_sip.broker')

NAME = 'webull'
TITLE = 'WeBull'
IMPLEMENTED = True
DOCS = 'https://developer.webull.com/'
# The host is picked from the mode here, never from config, so paper keys can't reach the live host
HOSTS = {'paper': 'api.sandbox.webull.com', 'live': 'api.webull.com'}
REGION = 'us'


@dataclass
class Credentials:
    """Webull app credentials from the environment. Never printed: repr hides the key and secret."""
    app_key: str = field(repr=False)
    app_secret: str = field(repr=False)
    account_id: str = ''
    token_dir: str = ''
    host: str = ''

    def secrets(self) -> list[str]:
        return [s for s in (self.app_key, self.app_secret) if s]


def credentials_from_env(mode: str, paths, env=None) -> Credentials:
    """WEBULL_<MODE>_APP_KEY / _APP_SECRET / _ACCOUNT_ID and WEBULL_OPENAPI_TOKEN_DIR. The live keys are in the
    environment only on the primary node while the live switch is not off (automate/osa_keys.sh; make_broker refuses
    live while the switch is off); no source switch and no owner's record (12/10/2026)."""
    env = os.environ if env is None else env
    if mode not in HOSTS:
        raise TradeConfigError(f"mode {mode!r} uses no credentials")
    prefix = f"WEBULL_{mode.upper()}_"
    # the keys only through keys.key_source.live_key() (the environment, then OSA's encrypted key store; never a plain
    # file; 12/10/2026, as OOA and the C++ broker); a given env (tests) is read as it is. The account id and the token
    # folder are settings, from the environment
    from .oauth_http import key as broker_key
    given = None if env is os.environ else env
    key = broker_key(prefix + 'APP_KEY', given)
    secret = broker_key(prefix + 'APP_SECRET', given) if key else ''
    if not key or not secret:
        raise TradeConfigError(f"set {prefix}APP_KEY and {prefix}APP_SECRET in the environment or OSA's key store")
    account_id = env.get(prefix + 'ACCOUNT_ID', '').strip()
    if mode == 'live' and not account_id:       # real money: never "the first account in the list"
        raise TradeConfigError(f"set {prefix}ACCOUNT_ID in the environment (the live cash account to trade)")
    # live keeps its own token dir: the shared WEBULL_OPENAPI_TOKEN_DIR is for paper only
    token_dir = ((env.get('WEBULL_OPENAPI_TOKEN_DIR', '').strip() if mode == 'paper' else '')
                 or str(paths.token_dir(mode)))
    return Credentials(app_key=key, app_secret=secret, account_id=account_id, token_dir=token_dir, host=HOSTS[mode])


RATE_BUDGET_FILE = 'rate_budget.json'      # the app key's shared request budget (trading/webull/rate/<key>/)

# Webull's published limits, "N/Ts" = at most N calls in any T seconds, per endpoint and per app key
# (developer.webull.com Trading API overview and Rate Limits, checked 2026-10-29). Snapshot quotes are
# lower in the sandbox (30/60 s) than in production (60/60 s display, 300/60 s non-display).
ENDPOINT_LIMITS = {
    'account list': (10, 30), 'balance': (2, 2), 'positions': (2, 2),
    'open orders': (2, 2), 'order detail': (2, 2), 'order history': (2, 2),
    'preview': (150, 10), 'place': (600, 60), 'replace': (600, 60), 'cancel': (600, 60),
}
QUOTE_LIMITS = {'sandbox': (30, 60), 'production': (60, 60)}


def endpoint_limits(host: str, share: float = 1.0) -> dict:
    """Webull's limits for the host, each cut to `share` of its calls (at least one a window)."""
    env = 'sandbox' if 'sandbox' in (host or '') else 'production'
    limits = {**ENDPOINT_LIMITS, 'quotes': QUOTE_LIMITS[env], 'instruments': QUOTE_LIMITS[env],   # no published limit: as quotes
              'depth': QUOTE_LIMITS[env], 'ticks': QUOTE_LIMITS[env]}     # the shadow depth / tape reads (broker/depth.py)
    return {k: (max(1, int(n * share)), t) for k, (n, t) in limits.items()} if share < 1 else limits


# The Webull API settings (trading/webull/api_settings.json, apis.load_settings): with no file, or a key
# left out, the values below, which are the values the code used before the settings existed.
API_DEFAULTS = {
    'enabled': True,                # off: no new entries through WeBull (exits and the flatten still run)
    'retry_sec': 2.5,               # WebullBroker.RETRY_SEC: the first wait after an HTTP 429 on a read
    'backoff_max_sec': 30.0,        # RATE_BACKOFF_MAX: the longest wait between 429 retries
    'retries_flatten': 4,           # RATE_RETRIES by priority: 429 retries of a read
    'retries_cycle': 3,
    'retries_manual': 2,
    'retries_fast': 1,
    'cache_sec': 30.0,              # CACHE_SEC: balance and positions reused within a run
    'open_orders_cache_sec': 1.5,   # OPEN_ORDERS_CACHE_SEC: the open order list reused within a run
    'rate_limit_share': 1.0,        # share of Webull's published per-endpoint limits the trader uses
    'use_quotes': True,             # Webull quote snapshots for the fast pass (else Yahoo bars)
    'depth_shadow': True,           # allows the in-memory book reads of book_narrative + Alpaca tape fields (broker/depth.py)
    'depth_levels': 20,             # order book levels asked for (Webull: 1 with Nasdaq Basic, up to 50 with TotalView)
}
API_LIMITS = {
    'enabled': ('bool', None, None),
    'retry_sec': ('float', 0.5, 30), 'backoff_max_sec': ('float', 1, 120),
    'retries_flatten': ('int', 0, 8), 'retries_cycle': ('int', 0, 8), 'retries_manual': ('int', 0, 8),
    'retries_fast': ('int', 0, 8), 'cache_sec': ('float', 0, 120), 'open_orders_cache_sec': ('float', 0, 10),
    'rate_limit_share': ('float', 0.25, 1.0), 'use_quotes': ('bool', None, None),
    'depth_shadow': ('bool', None, None), 'depth_levels': ('int', 1, 50),
}


def rate_dir(paths, mode: str, app_key: str) -> Path:
    """trading/webull/rate/<app key hash>: Webull counts per app key, so two modes on one key share it."""
    key = hashlib.sha256((app_key or '').encode()).hexdigest()[:12]
    return Path(paths.mode_dir(mode)).parent / 'rate' / key


def _retry_after(headers) -> float | None:
    """Seconds from a Retry-After header (a number of seconds), else None."""
    try:
        value = float((headers or {}).get('Retry-After'))
    except (TypeError, ValueError, AttributeError):
        return None
    return min(value, 120.0) if value >= 0 else None


def _order_fields(node: dict) -> dict:
    return {'status': node.get('status'),
            'filled_qty': _f(node.get('filled_quantity', node.get('filled_qty')), 0) or 0,
            'filled_price': _f(node.get('filled_price', node.get('avg_filled_price'))),
            'order_id': node.get('order_id')}


def make_broker(mode: str, paths, env=None, read_only: bool = False, client_cache: dict | None = None,
                kill_path: bool = False) -> 'WebullBroker':
    """The paper or live Webull broker, its key and secret redacted from every log line. client_cache (the
    trader's persistent fast pass worker): the SDK client (whose start contacts the host) is kept there and
    reused; the broker around it, with its caches and counters, is new each time. kill_path (`kill`, review 12/10
    PI2-1): made at every live switch level, and a cancel goes whatever the level (allow_kill_cancels); place and
    replace stay read-only unless the switch is on."""
    from . import load_settings
    options = load_settings(NAME, paths)      # trading/webull/api_settings.json, before any credentials
    from .. import live_switch
    live_level = live_switch.level(paths.root, NAME, 'live') if mode == 'live' else ''
    if mode == 'live' and live_switch.real_env(env) and live_level == 'off' and not kill_path:
        raise TradeConfigError('Webull live: the live switch is off: nothing is sent to the live host ('
                               + live_switch.enable_hint(NAME, 'live', 'view') + ')')
    creds = credentials_from_env(mode, paths, env)
    install_redaction(creds.secrets())
    folder = rate_dir(paths, mode, creds.app_key)
    key = (mode, creds.app_key, creds.host, creds.token_dir)
    client = client_cache.get(key) if client_cache is not None else None
    broker = WebullBroker(creds, mode, client=client, read_only=read_only,
                          budget=RateBudget(folder / RATE_BUDGET_FILE),
                          limiter=EndpointLimiter(folder, endpoint_limits(creds.host, options['rate_limit_share'])),
                          options=options, live_on=live_level == 'on')
    if kill_path:
        broker.allow_kill_cancels()
    if client_cache is not None:
        client_cache[key] = broker.trade
    return broker


def parse_settled_cash(balance: dict) -> float | None:
    """USD settled cash from account_currency_assets (cash accounts can only spend this). When the asset
    also shows the cash balance and the unsettled cash, never more than the balance less the unsettled
    part, so a lagging or differently defined settled field can't let a buy use unsettled proceeds."""
    for asset in balance.get('account_currency_assets') or []:
        if asset.get('currency', 'USD') == 'USD' and _f(asset.get('settled_cash')) is not None:
            settled = _f(asset['settled_cash'])
            total, unsettled = _f(asset.get('cash_balance')), _f(asset.get('unsettled_cash'))
            if total is not None and unsettled is not None:
                settled = min(settled, total - unsettled)
            return max(0.0, settled)
    return None


def parse_cash(balance: dict) -> dict:
    """The USD cash of a balance response: settled (spendable in a cash account), unsettled (sale proceeds
    waiting for T+1) and the cash balance (both). A field the response doesn't show is None."""
    for asset in balance.get('account_currency_assets') or []:
        if asset.get('currency', 'USD') == 'USD':
            return {'settled': parse_settled_cash(balance), 'unsettled': _f(asset.get('unsettled_cash')),
                    'cash_balance': _f(asset.get('cash_balance'))}
    return {'settled': None, 'unsettled': None, 'cash_balance': None}


def parse_positions(data) -> dict:
    """{symbol: shares} of equity positions."""
    out = {}
    for p in _items(data):
        if p.get('instrument_type', 'EQUITY') == 'EQUITY' and p.get('symbol'):
            out[str(p['symbol']).upper()] = out.get(str(p['symbol']).upper(), 0) + (_f(p.get('quantity'), 0) or 0)
    return out


def parse_account_type(account: dict) -> str | None:
    """'CASH' or 'MARGIN' from an account list entry (account_type / account_class / ...), else None."""
    for key in ('account_type', 'account_class', 'account_category', 'type'):
        text = str(account.get(key) or '').upper()
        if 'MARGIN' in text:
            return 'MARGIN'
        if 'CASH' in text:
            return 'CASH'
    return None


def balance_summary(balance: dict) -> dict:
    """The USD numbers of a balance response that matter to a cash account, for check and the pinning
    of field names on the live account (the top-level fields and the USD currency asset's fields)."""
    out = {k: v for k, v in balance.items() if not isinstance(v, (list, dict))}
    for asset in balance.get('account_currency_assets') or []:
        if asset.get('currency', 'USD') == 'USD':
            out.update({f"usd.{k}": v for k, v in asset.items() if not isinstance(v, (list, dict))})
    return out


def parse_tradability(data) -> dict:
    """{SYMBOL: trading status} from a list_instruments answer ('OC', 'CO', 'NT', ...); no status, left out."""
    out = {}
    for q in _items(data):
        status = str(q.get('status') or '').strip().upper()
        if q.get('symbol') and status:
            out[str(q['symbol']).upper()] = status
    return out


def parse_open_orders(data) -> dict:
    """{client_order_id: normalized order} for every order (OCO legs too) in an open-orders response."""
    out, stack = {}, [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get('client_order_id') and 'status' in node:
                out[node['client_order_id']] = _order_fields(node)
            stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend(node)
    return out


def parse_open_order_details(data) -> dict:
    """{client_order_id: the order's own fields} for every order in an open-orders response: what the trader
    needs to put an order missing from its ledger back in it (Trader._reconcile_open_orders, after a failover
    the ledger can be a file sync behind the account). Missing fields are None."""
    out, stack = {}, [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            cid = node.get('client_order_id')
            if cid and 'status' in node:
                qty = _f(node.get('total_quantity', node.get('quantity', node.get('qty'))))
                out[cid] = {**_order_fields(node), 'client_order_id': cid,
                            'symbol': node.get('symbol') or (node.get('instrument') or {}).get('symbol'),
                            'side': node.get('side'), 'order_type': node.get('order_type'),
                            'quantity': int(qty) if qty is not None else None,
                            'limit_price': _f(node.get('limit_price')), 'stop_price': _f(node.get('stop_price')),
                            'combo_type': node.get('combo_type'),
                            'session': node.get('support_trading_session')}
            stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend(node)
    return out


def find_order(data, client_order_id: str) -> dict:
    """The order with this client_order_id anywhere in a detail / list response, normalized."""
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get('client_order_id') == client_order_id and 'status' in node:
                return _order_fields(node)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return {}


TOKEN_LOCK_WAIT_SEC = 320.0
TOKEN_LOCK_POLL_SEC = 0.5


class _sdk_token_file:
    """The SDK's token.txt in the memory folder only while TradeClient starts: written from the store (mode 600, a new
    file), wiped (zeros, then removed) on leaving, at exit and on SIGTERM / SIGINT / SIGHUP (the handlers are put back
    after). read() gives what the SDK left there (the refreshed token) before the wipe."""

    SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

    def __init__(self, path, saved):
        self.path, self.saved, self.old = str(path), saved, {}

    def _wipe(self, *_):
        _key_source().wipe_file(self.path)

    def _on_signal(self, signum, frame):
        self._wipe()
        old = self.old.get(signum)
        if callable(old):
            old(signum, frame)
        raise SystemExit(128 + signum)

    def __enter__(self):
        import atexit
        self._wipe()                                    # a leftover of a killed run: never reused
        if self.saved:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            try:
                os.write(fd, (self.saved.rstrip('\n') + '\n').encode())
            finally:
                os.close(fd)
        atexit.register(self._wipe)
        if threading.current_thread() is threading.main_thread():
            for sig in self.SIGNALS:
                self.old[sig] = signal.signal(sig, self._on_signal)
        return self

    def read(self):
        try:
            with open(self.path, encoding='utf-8') as handle:
                return handle.read().rstrip()
        except OSError:
            return ''

    def __exit__(self, *exc):
        import atexit
        self._wipe()
        for sig, old in self.old.items():
            signal.signal(sig, old)
        atexit.unregister(self._wipe)
        return False


def _key_source():
    from ...keys import key_source
    return key_source


# the 2FA token's expiry and status (never the token) per mode, for check_lines (C++: token_expires_ / token_status_)
TOKEN_INFO = {}


class _token_lock:
    """token_dir/token.lock (0600) held while the SDK reads or writes token.txt; waits at most TOKEN_LOCK_WAIT_SEC."""

    def __init__(self, token_dir):
        self.path = Path(token_dir) / 'token.lock'
        self.fd = None

    def __enter__(self):
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        except OSError:
            return self                     # no lock file possible: go on as before
        waited = 0.0
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if waited >= TOKEN_LOCK_WAIT_SEC:
                    os.close(self.fd)
                    self.fd = None
                    raise BrokerError("ClientException: SDK.HttpError the 2FA token is busy in another run "
                                      f"(token.lock held {TOKEN_LOCK_WAIT_SEC:.0f} s)", None, 'SDK.HttpError')
                time.sleep(TOKEN_LOCK_POLL_SEC)
                waited += TOKEN_LOCK_POLL_SEC

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
        return False


class WebullBroker:
    """
    Webull OpenAPI through the official SDK (webull-openapi-python-sdk): paper (the sandbox) or live.

    Live is read-only unless live_on (the broker's live switch is on, broker/live_switch.py): preview, place,
    replace and cancel raise before any call, so `check --mode live` (switch view) can verify the keys and the
    account while live trading stays off. The one exception is the kill path (allow_kill_cancels, review 12/10
    PI2-1): its cancels go at every switch level.
    """

    # HTTP 429 retries of a read, by priority. A fast pass retries once (the next pass is 30 s away and
    # the cycle comes first); backoff RETRY_SEC, then 5, 10, 20 s (x 0.5-1.5 jitter), at most 30 s.
    RATE_RETRIES = {'flatten': 4, 'cycle': 3, 'manual': 2, 'fast': 1}
    RATE_BACKOFF_MAX = 30.0

    def __init__(self, creds: Credentials, mode: str, client=None, read_only: bool = False,
                 budget: RateBudget | None = None, priority: str = 'cycle', sleep=time.sleep,
                 limiter: EndpointLimiter | None = None, options: dict | None = None, live_on: bool = False):
        if mode not in ('paper', 'live'):
            raise TradeConfigError(f"WebullBroker runs in paper or live mode (asked for {mode!r})")
        if mode == 'live' and not creds.account_id:
            raise TradeConfigError("live mode needs WEBULL_LIVE_ACCOUNT_ID")
        self.mode = mode
        self.read_only = read_only or (mode == 'live' and not live_on)
        self.cancel_ok = False              # the kill path only (allow_kill_cancels)
        self.live_on = live_on
        self.creds = creds
        self._account_id = creds.account_id
        self._accounts = None
        self._cache: dict = {}
        self._market = None                 # Webull quote snapshots (MarketData), made on first use
        self.quotes_off = ''                # why quotes are not used (no subscription), once known
        self.budget = budget                # shared per-account request budget (None: no budget)
        self.limiter = limiter              # Webull's per-endpoint limits, per app key (None: none)
        self.priority = priority            # 'cycle', 'fast', 'flatten' or 'manual' (set by the CLI)
        self.sleep = sleep
        self.rate_waits = 0.0               # seconds this run waited for the budget or a 429 backoff
        self.calls = 0                      # broker calls this run (after retries)
        if options:                         # the Webull API settings (API_DEFAULTS when there is no file)
            self.RETRY_SEC, self.RATE_BACKOFF_MAX = options['retry_sec'], options['backoff_max_sec']
            self.RATE_RETRIES = {p: options[f'retries_{p}'] for p in ('flatten', 'cycle', 'manual', 'fast')}
            self.CACHE_SEC, self.OPEN_ORDERS_CACHE_SEC = options['cache_sec'], options['open_orders_cache_sec']
            if not options['use_quotes']:
                self.quotes_off = 'Webull quotes are off in the Webull API settings'
        self.depth_options = {k: (options or API_DEFAULTS).get(k, API_DEFAULTS[k])
                              for k in ('depth_shadow', 'depth_levels')}
        self.trade = client if client is not None else self._make_client(creds)

    # Balance, positions and open orders allow 2 requests per 2 s: a cycle asks for them several times
    # (settled cash for every entry candidate, positions for the mismatch and account-held checks, the open
    # order list for each sync), so the answers are reused for the run (CACHE_SEC) and dropped when they can
    # have changed: positions and balance when the trader records a fill, the balance after any order
    # change (reserved cash), the open order list after any order change and after OPEN_ORDERS_CACHE_SEC
    # (a sync that waits for fills must see them)
    CACHE_SEC = 30.0
    OPEN_ORDERS_CACHE_SEC = 1.5

    def invalidate_cache(self) -> None:
        """Forget balance, positions and open orders (the trader calls it when it records a fill)."""
        self._cache.clear()

    def _order_changed(self) -> None:
        self._cache.pop('balance', None)
        self._cache.pop('open orders', None)
        self._cache.pop('positions', None)      # positions too (PROD broker_webull.h 11/20)

    def _cached(self, name: str, fetch, max_age: float | None = None):
        hit = self._cache.get(name)
        if hit and time.monotonic() - hit[0] < (self.CACHE_SEC if max_age is None else max_age):
            return hit[1]
        value = fetch()
        self._cache[name] = (time.monotonic(), value)
        return value

    def allow_kill_cancels(self) -> None:
        """The kill path (`kill`, review 12/10 PI2-1): a cancel goes whatever the live switch level, so after a halt
        OSA can still cancel its own working orders; place / replace stay read-only unless the switch is on (and the
        gate, broker/live_switch.py, still sends no new order)."""
        self.cancel_ok = True

    def _writable(self, what: str) -> None:
        if self.read_only and not (what == 'cancel' and getattr(self, 'cancel_ok', False)):
            raise TradeConfigError(f"{what} refused: the {self.mode} broker is read-only"
                                   + ('' if self.live_on or self.mode != 'live' else ' (the live switch is not on)'))

    @staticmethod
    def _make_client(creds: Credentials):
        try:
            from webull.core.client import ApiClient
            from webull.trade.trade_client import TradeClient
        except ImportError as error:
            raise TradeConfigError("the Webull SDK is not installed: pip install -r requirements-trading.txt") from error
        api = ApiClient(creds.app_key, creds.app_secret, REGION)
        api.add_endpoint(REGION, creds.host)
        # The SDK otherwise adds its own stdout handler and a webull_trade_sdk.log in the working directory,
        # both printing request headers (the app key and signatures). Mark its loggers as configured so it
        # adds neither: its records go to our handlers, which redact them (install_redaction).
        api._stream_logger_set = api._file_logger_set = True
        logging.getLogger('webull').setLevel(logging.WARNING)
        ks = _key_source()
        mode = 'live' if creds.host == HOSTS['live'] else 'paper'
        record = ks.session_token_record('webull', mode)
        # a plain token.txt from before the encrypted store: refused unread (auth: no phone prompt), the migration named
        plain = os.path.join(creds.token_dir, 'token.txt')
        if os.path.lexists(plain):
            raise BrokerError(f"connect to {creds.host}: ClientException: ERROR_PLAIN_TOKEN a plain text Webull 2FA token "
                              f"file is at {plain}: tokens are kept only in OSA's encrypted key store now. Run the one-time "
                              "migration (it imports the file, checks it and shreds it): automate/osa_webull_2fa_migrate.sh "
                              "--dry-run, then automate/osa_webull_2fa_migrate.sh", 401, 'ERROR_PLAIN_TOKEN')
        # the SDK's token folder: memory only (never the SDK default ./conf, never the data folder)
        token_dir, why = ks.runtime_dir('webull/' + mode)
        if not token_dir:
            raise BrokerError(f"connect to {creds.host}: ClientException: SDK.HttpError the 2FA token folder: {why}",
                              None, 'SDK.HttpError')
        api.set_token_dir(token_dir)
        # token.lock: the cycle, fast, flatten, manual and status runs never read the token while another rewrites it
        # (PROD broker_webull.h 11/20: an empty read started a new 2FA wait); at most TOKEN_LOCK_WAIT_SEC (another
        # run's 2FA wait), then an infra error
        with _token_lock(token_dir):
            ok, saved, why = ks.session_token_get(record)
            if not ok:
                raise BrokerError(f"connect to {creds.host}: ClientException: ERROR_LOAD_TOKEN the 2FA token store: {why}",
                                  401, 'ERROR_LOAD_TOKEN')
            with _sdk_token_file(os.path.join(token_dir, 'token.txt'), saved) as tf:
                try:
                    client = TradeClient(api)     # contacts the host (config, and the 2FA token when it is on)
                except Exception as error:
                    # the class stays the error's own (PROD 11/20): a 401 / 403 is auth, a timeout / 5xx infra
                    status = getattr(error, 'http_status', None)
                    raise BrokerError(f"connect to {creds.host}: {type(error).__name__}: {error}",
                                      int(status) if str(status).isdigit() else None,
                                      str(getattr(error, 'error_code', '') or '')) from error
                fresh = tf.read()
            if fresh and fresh != saved.rstrip():
                ok, why = ks.session_token_put(record, fresh)
                if not ok:
                    raise BrokerError(f"connect to {creds.host}: ClientException: ERROR_SAVE_TOKEN save_token_to_local failed "
                                      f"(OSA's encrypted key store: {why})")
            lines = (fresh or '').split('\n')
            TOKEN_INFO[mode] = (lines[1].strip(), lines[2].strip()) if fresh and len(lines) > 2 else None
            return client

    # Reads Webull rate limits to 2 per 2 s (order detail, balance, positions): a 429 on a read is retried
    # (first after RETRY_SEC, then exponential backoff with jitter or the server's Retry-After, as many
    # times as RATE_RETRIES gives the run's priority). A place, replace or cancel is never retried.
    READS = ('order detail', 'balance', 'positions', 'open orders', 'account list', 'quotes', 'instruments')
    WRITES = ('preview', 'place', 'replace', 'cancel')
    RETRY_SEC = 2.5

    def _call(self, what: str, fn, *args, **kwargs):
        """One broker call under the rate budget, with 429 backoff for reads (RATE_RETRIES by priority)."""
        retries = self.RATE_RETRIES.get(self.priority, 0) if what in self.READS else 0
        for attempt in range(retries + 1):
            if self.limiter is not None:     # the endpoint's own window first (every priority waits)
                self.rate_waits += self.limiter.take(what)
            if self.budget is not None:
                self.rate_waits += self.budget.take(self.priority)
            self.calls += 1
            try:
                return self._call_once(what, fn, *args, **kwargs)
            except BrokerError as error:
                if not error.rate_limited:
                    raise
                if self.budget is not None:
                    self.budget.drain()
                if attempt >= retries:
                    raise
                wait = error.retry_after or (self.RETRY_SEC if attempt == 0 else
                                             min(self.RATE_BACKOFF_MAX, self.RETRY_SEC * 2 ** attempt)
                                             * (0.5 + random.random()))
                log.warning("%s: HTTP 429 (too many requests), retry %d of %d in %.1f s", what, attempt + 1,
                            retries, wait)
                self.sleep(wait)
                self.rate_waits += wait

    def _call_once(self, what: str, fn, *args, **kwargs):
        try:
            res = fn(*args, **kwargs)
        except Exception as error:      # the SDK raises its own client / server exceptions
            status = getattr(error, 'http_status', None)
            raise BrokerError(f"{what}: {type(error).__name__}: {error}",
                              int(status) if str(status).isdigit() else None,
                              str(getattr(error, 'error_code', '') or '')) from error
        status = getattr(res, 'status_code', None)
        if status != 200:
            code, message = '', getattr(res, 'text', '')
            try:
                body = res.json()
                code, message = body.get('error_code', ''), body.get('message', message)
            except Exception:
                pass
            # a 2xx that is not 200 on an order call may have been taken: class infra (no code), so the trader keeps
            # it as place_unknown and asks again (PROD broker_webull.h 11/20), never a reject
            write_2xx = isinstance(status, int) and 200 <= status < 300 and what in self.WRITES
            error = BrokerError(f"{what}: HTTP {status} {code} {message}".strip(), status, '' if write_2xx else code)
            error.retry_after = _retry_after(getattr(res, 'headers', None))
            raise error
        # a 200 whose body is empty or not JSON (a proxy page, a cut answer) is an infra error, never "no positions /
        # no orders" (PROD broker_webull.h 11/20; this used to read it as {})
        try:
            data = res.json()
        except Exception:
            data = None
        if data is None:
            text = getattr(res, 'text', '')
            raise BrokerError(f"{what}: HTTP 200 with " + ('an empty body' if not text else 'a body that is not JSON'))
        return data

    def accounts(self) -> list[dict]:
        if self._accounts is None:
            self._accounts = _items(self._call('account list', self.trade.account_v2.get_account_list))
        return self._accounts

    def account(self) -> dict:
        """Our account's entry in the account list ({} when the list doesn't show it)."""
        return next((a for a in self.accounts() if str(a.get('account_id')) == self.account_id()), {})

    def account_type(self) -> str | None:
        return parse_account_type(self.account())

    def balance(self) -> dict:
        return self._cached('balance', lambda: self._call('balance', self.trade.account_v2.get_account_balance,
                                                          self.account_id()))

    def open_order_map(self, max_pages: int = 10) -> dict:
        """Every working order in one or a few calls (the order list pages itself), so a sync of many orders
        doesn't spend Webull's 2 per 2 s order query budget on one detail call each."""
        return dict(self._cached('open orders', lambda: self._open_order_map(max_pages), self.OPEN_ORDERS_CACHE_SEC))

    def open_order_details(self, max_pages: int = 10) -> dict:
        """Every working order with its symbol, side, type, quantity and prices (the same cached list call as
        open_order_map): {client_order_id: fields}, see parse_open_order_details."""
        self.open_order_map(max_pages)
        return dict(getattr(self, '_open_details', {}) or {})

    def _open_order_map(self, max_pages: int) -> dict:
        out, key = {}, None
        self._open_details = {}
        for _ in range(max_pages):
            data = self._call('open orders', self.trade.order_v3.list_order_open, self.account_id(),
                              **({'pagination_key': key} if key else {}))
            out.update(parse_open_orders(data))
            self._open_details.update(parse_open_order_details(data))
            key = data.get('pagination_key') if isinstance(data, dict) else None
            if not key:
                break
            self.sleep(1.0)
        return out

    def open_orders(self) -> list:
        return _items(self._call('open orders', self.trade.order_v3.get_order_open, self.account_id()))

    def quotes(self, symbols) -> dict:
        """{symbol: last price}: quote_details' prices."""
        return {k: v['price'] for k, v in self.quote_details(symbols).items()}

    def quote_details(self, symbols) -> dict:
        """
        {symbol: {'price', 'time'[, 'bid', 'ask', 'close', 'prev_close']}} from Webull's quote snapshot, extended hours included (up to 100 a call); time is
        the epoch seconds of the trade behind the price (extend_hour_last_trade_time for an extended-hours price,
        else last_trade_time; None when Webull gives none). Overnight the snapshot keeps the after-hours price: the
        night trader checks the time (broker/night.py, night_quote_max_age_min).
        {} when the account has no OpenAPI quote subscription (live returns MARKET_DATA_NOT_SUBSCRIBED
        until it is bought; the paper sandbox has quotes) or the call fails: the caller then uses bars.
        """
        symbols = sorted({str(s).upper() for s in symbols if s})
        if not symbols or self.quotes_off:
            return {}
        if self._market_data() is None:
            self.quotes_off = 'no quote client'
            return {}
        try:
            data = self._call('quotes', self._market.get_snapshot, ','.join(symbols[:100]), 'US_STOCK',
                              extend_hour_required=True)
        except BrokerError as error:
            if error.status == 403 or 'NOT_SUBSCRIBED' in str(error):
                self.quotes_off = 'no OpenAPI quote subscription'
                log.warning("Webull quotes unavailable (%s): using bars", self.quotes_off)
            else:
                log.warning("Webull quotes failed (%s): using bars this time", error)
            return {}
        out = {}
        for q in _items(data):
            price = _f(q.get('price')) or _f(q.get('extend_hour_last_price')) or _f(q.get('close'))
            if q.get('symbol') and price:
                ext = _f(q.get('extend_hour_last_price'))
                ms = _f(q.get('extend_hour_last_trade_time')) if ext and abs(ext - price) < 1e-9 else None
                ms = ms or _f(q.get('last_trade_time'))
                row = {'price': price, 'time': ms / 1000 if ms else None}
                # the flatten's sanity band (broker/flatten_price.py): the bid and the prior close, when given
                for key, names in (('bid', ('bid',)), ('ask', ('ask',)), ('close', ('close',)),
                                   ('prev_close', ('pre_close', 'prev_close'))):
                    v = next((_f(q.get(n)) for n in names if _f(q.get(n))), None)
                    if v:
                        row[key] = v
                out[str(q['symbol']).upper()] = row
        return out

    def _market_data(self):
        """The SDK's MarketData on the trade client's API client (made on first use), None without one."""
        if self._market is None:
            api = getattr(getattr(self.trade, 'account_v2', None), 'client', None)
            try:
                from webull.data.quotes.market_data import MarketData
            except ImportError:
                return None
            if api is None:
                return None
            self._market = MarketData(api)
        return self._market

    # Shadow-only reads (broker/depth.py): never wait for the endpoint window or the account budget, never retry a
    # 429, and leave the budget's reserve to the cycle, the fast pass and the flatten. SHADOW_FLOOR: the tokens a
    # shadow read leaves in the shared budget.
    SHADOW_FLOOR = 4.0

    def _try_call(self, what: str, fn, *args, **kwargs):
        """One shadow read when the endpoint window and the budget have room now; None when they don't (skipped,
        never waited for). A 429 drains the budget like any read and raises."""
        if self.limiter is not None and not self.limiter.try_take(what):
            return None
        if self.budget is not None and not self.budget.try_take(self.SHADOW_FLOOR):
            return None
        self.calls += 1
        try:
            return self._call_once(what, fn, *args, **kwargs)
        except BrokerError as error:
            if error.rate_limited and self.budget is not None:
                self.budget.drain()
            raise

    def depth_quote(self, symbol: str, depth: int, overnight: bool = True):
        """The raw get_quotes body (asks / bids, up to `depth` levels a side) for one symbol; None when the rate
        window has no room (skipped). Raises BrokerError on a refusal (HTTP 417 ILLEGAL_PARAMETER "depth not more
        than 1" without a Level 2 / TotalView subscription)."""
        md = self._market_data()
        if md is None:
            raise BrokerError('depth: no quote client')
        return self._try_call('depth', md.get_quotes, str(symbol).upper(), 'US_STOCK', depth=int(depth),
                              overnight_required=bool(overnight))

    def ticks(self, symbol: str, count: int = 200):
        """The raw get_tick body (the latest prints: time ms, price, volume, side) for one symbol; None when the rate
        window has no room. Raises BrokerError when refused."""
        md = self._market_data()
        if md is None:
            raise BrokerError('ticks: no quote client')
        return self._try_call('ticks', md.get_tick, str(symbol).upper(), 'US_STOCK', count=str(int(count)))

    def overnight_supported(self, symbols) -> dict:
        """{symbol: True | False}: whether Webull trades the stock in its overnight session (the instrument's
        overnight_trading_supported), up to 100 symbols a call; a symbol Webull does not answer for is left out,
        and {} when the call fails (the caller then learns from refused orders)."""
        symbols = sorted({str(s).upper() for s in symbols if s})
        if not symbols:
            return {}
        api = getattr(getattr(self.trade, 'account_v2', None), 'client', None)
        try:
            from webull.data.quotes.instrument import Instrument
        except ImportError:
            return {}
        if api is None:
            return {}
        out = {}
        for i in range(0, len(symbols), 100):
            try:
                data = self._call('instruments', Instrument(api).list_instruments, ','.join(symbols[i:i + 100]))
            except BrokerError as error:
                log.warning("Webull instruments failed (%s): overnight support unknown", error)
                return out
            for q in _items(data):
                flag = q.get('overnight_trading_supported')
                if q.get('symbol') and isinstance(flag, bool):
                    out[str(q['symbol']).upper()] = flag
        return out

    def borrow_status(self, symbols) -> dict:
        """{symbol: {'shortable', 'easy_to_borrow', 'htb'}} from the instrument record (htb: shortable but not easy to
        borrow - the app's HTB badge). Recorded for the shorts design, never a gate; {} when the call fails."""
        symbols = sorted({str(s).upper() for s in symbols if s})
        api = getattr(getattr(self.trade, 'account_v2', None), 'client', None)
        if not symbols or api is None:
            return {}
        try:
            from webull.data.quotes.instrument import Instrument
            data = self._call('instruments', Instrument(api).list_instruments, ','.join(symbols[:100]))
        except Exception as error:      # noqa: BLE001 - unknown then
            log.info("Webull instruments failed (%s): borrow status unknown", error)
            return {}
        out = {}
        for q in _items(data):
            if q.get('symbol'):
                sh, etb = q.get('shortable'), q.get('easy_to_borrow')
                out[str(q['symbol']).upper()] = {'shortable': sh, 'easy_to_borrow': etb,
                                                 'htb': bool(sh) and etb is False}
        return out

    def tradability(self, symbols) -> dict:
        """{symbol: status} from the instrument record's trading status (list_instruments, up to 100 symbols a
        call): 'OC' open and close, 'CO' closing orders only, 'NT' not tradable (seen 11/14: TNXP, SMX, CDT,
        RETO, FRGT were CO; the four restricted rejects in the paper ledgers were all CO symbols). A symbol
        Webull does not answer for is left out. Raises BrokerError when a call fails (the caller decides)."""
        symbols = sorted({str(s).upper() for s in symbols if s})
        api = getattr(getattr(self.trade, 'account_v2', None), 'client', None)
        if not symbols:
            return {}
        if api is None:
            raise BrokerError('instruments: no market data client for the tradability lookup')
        from webull.data.quotes.instrument import Instrument
        out = {}
        for i in range(0, len(symbols), 100):
            out.update(parse_tradability(self._call('instruments', Instrument(api).list_instruments,
                                                    ','.join(symbols[i:i + 100]))))
        return out

    def account_id(self) -> str:
        if not self._account_id:
            accounts = self.accounts()
            if not accounts:
                raise BrokerError('account list: no accounts for these credentials')
            self._account_id = str(accounts[0].get('account_id'))
            log.info("Using account %s (first of %d)", self._account_id, len(accounts))
        return self._account_id

    def settled_cash(self) -> float | None:
        return parse_settled_cash(self.balance())

    def cash_balances(self) -> dict:
        return parse_cash(self.balance())

    def positions(self) -> dict:
        return self._cached('positions', lambda: parse_positions(
            self._call('positions', self.trade.account_v2.get_account_position, self.account_id())))

    def preview(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self._writable('preview')
        return self._call('preview', self.trade.order_v3.preview_order, self.account_id(), orders,
                          client_combo_order_id=combo_id)

    def place(self, orders: list[dict], combo_id: str | None = None) -> dict:
        self._writable('place')
        self._order_changed()
        return self._call('place', self.trade.order_v3.place_order, self.account_id(), orders,
                          client_combo_order_id=combo_id)

    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict:
        self._writable('replace')
        for what, v in (('quantity', quantity), ('limit_price', limit_price), ('stop_price', stop_price)):
            if v is None:
                continue
            try:
                x = float(v)
            except (TypeError, ValueError):
                x = float('nan')
            if not math.isfinite(x) or x <= 0:      # a finite value above 0 only (PROD 11/20): never sent
                raise BrokerError(f"replace {what} must be a number above 0, not {v!r}")
        self._order_changed()
        change = {'client_order_id': client_order_id}
        if quantity is not None:
            change['quantity'] = str(int(quantity))
        if limit_price is not None:
            change['limit_price'] = price_text(limit_price)
        if stop_price is not None:
            change['stop_price'] = price_text(stop_price)
        return self._call('replace', self.trade.order_v3.replace_order, self.account_id(), [change])

    CANCEL_RECHECK_SEC = 1.0                # the wait before the one status re-read after a refused cancel

    def cancel(self, client_order_id: str) -> dict:
        """Cancels one order. Webull answers HTTP 417 OPENAPI_ORDER_CAN_NOT_BE_CANCEL when the order filled, or a
        fill / replace is in flight (11/09 SERV, XHLD, TLS): the order is then read again ONCE after
        CANCEL_RECHECK_SEC. A final status (FILLED / CANCELLED / FAILED) is no refusal: the answer is
        {'client_order_id', 'cancel_refused': True, 'final': <order detail>}. Still working (or the re-read
        fails): the 417 is raised as before, with the status seen; the next cycle tries again (no retry here)."""
        self._writable('cancel')
        self._order_changed()
        try:
            return self._call('cancel', self.trade.order_v3.cancel_order, self.account_id(), client_order_id)
        except BrokerError as error:
            if error.code != CANCEL_REFUSED_CODE:
                raise
            self.sleep(self.CANCEL_RECHECK_SEC)
            try:
                detail = self.order(client_order_id)
            except BrokerError as again:
                log.warning("cancel %s refused (%s); the status re-read failed: %s", client_order_id, error.code, again)
                raise error from None
            status = str((detail or {}).get('status') or '').upper()
            if status in CANCEL_FINAL_STATUSES:
                log.info("cancel %s: Webull says it can not be cancelled; it is %s already", client_order_id, status)
                return {'client_order_id': client_order_id, 'cancel_refused': True, 'final': {**detail, 'status': status}}
            error.args = (f"{error} (status re-read: {status or 'unknown'})",)
            error.order_status = status or None
            raise error from None

    def order(self, client_order_id: str) -> dict:
        data = self._call('order detail', self.trade.order_v3.get_order_detail, self.account_id(), client_order_id)
        return find_order(data, client_order_id)

    def check_lines(self, mode: str) -> list[str]:
        """check: the Webull account record, balance, open orders and connection (read-only)."""
        account = self.account()
        lines = [f"  broker API webull: account type {self.account_type() or 'unknown'} "
                 f"(record fields: {', '.join(f'{k}={v}' for k, v in sorted(account.items()) if k != 'account_id')})",
                 '  balance: ' + ', '.join(f"{k}={v}" for k, v in sorted(balance_summary(self.balance()).items())),
                 # every working order and OCO leg, paged, as the trader's sync counts them (the one-page
                 # get_order_open list groups combos and showed 11 for 13 working orders on 2026-10-30)
                 f"  open orders at Webull: {len(self.open_order_map())}",
                 f"  host {self.creds.host}, token store webull/{self.mode}/token, "
                 f"{'read-only' if self.read_only else 'trading enabled'}"]
        info = TOKEN_INFO.get(self.mode)
        lines.append(f"  2FA token: expires {info[0]} status {info[1]}" if info else '  2FA token: off (2FA is off for this app)')
        if mode == 'live' and self.account_type() != 'CASH':
            lines.append('  WARNING: not shown as a cash account: live cycles will refuse to trade it')
        return lines
