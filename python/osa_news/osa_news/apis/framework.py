# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news API interface every module of the stack implements.

  NAME, TITLE   short name (its settings folder $OSA_DATA/news/<NAME>) and display name
  IMPLEMENTED   False: a framework only (settings and key names in place, fetch() not written yet)
  KIND          per_symbol   one request per symbol
                batch        one request for up to batch_size symbols
                market_wide  one request for the whole market; the items name their symbols
  KEYS          the secrets it needs (secrets.py); missing -> skipped quietly ("no key")
  DEFAULTS      its settings; $OSA_DATA/news/<NAME>/api_settings.json overrides any of them:
                  enabled         read it at all
                  poll_sec        seconds between polls 4:00-20:00 ET on weekdays (the fast window)
                  slow_poll_sec   seconds between polls overnight and on weekends
                  rate_per_min    requests a minute at most (spaced evenly)
                  batch_size      symbols per request (batch)
                  max_symbols     symbols per poll at most (per_symbol / batch; the manager rotates the rest)
                  timeout_sec     time limit of one request
                  lookback_hours  how far back a poll asks for (where the API takes a start time)
                  sip_direct      SIP may call it itself when the news manager is not running
                  max_requests_per_day   > 0: a daily request budget (free tiers: Alpha Vantage 25, Marketaux
                                  100), counted in $OSA_DATA/news/<NAME>/budget.json across processes
  fetch(symbols, since) -> Result: items (items.py), errors [(symbol or '', message)], requests made
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import xml.etree.ElementTree as ET

from .. import paths
from ..httpget import Http, HttpError, RateLimit, redact
from ..items import utc_now
from ..secrets import Secrets

log = logging.getLogger('osa_news.apis')

KINDS = ('per_symbol', 'batch', 'market_wide')
BASE_DEFAULTS = {
    'enabled': True,
    'poll_sec': 300,
    'slow_poll_sec': 3600,
    'rate_per_min': 30,
    'batch_size': 1,
    'max_symbols': 50,
    'timeout_sec': 20,
    'lookback_hours': 72,
    'sip_direct': False,
    'max_requests_per_day': 0,
}


class ApiError(Exception):
    pass


class Result:
    def __init__(self):
        self.items = []
        self.errors = []
        self.requests = 0
        self.symbols = []          # the symbols it was asked for (and answered, even with no news)

    def add(self, item):
        if item is not None:
            self.items.append(item)

    def as_dict(self):
        return {'items': len(self.items), 'errors': len(self.errors), 'requests': self.requests}


def load_settings(name: str, defaults: dict, data=None) -> dict:
    out = dict(BASE_DEFAULTS)
    out.update(defaults)
    path = paths.api_settings_file(name, data)
    try:
        with open(path, encoding='utf-8') as handle:
            mine = json.load(handle)
    except FileNotFoundError:
        return out
    except (OSError, ValueError) as error:
        log.warning("%s: bad settings file %s (%s): using the defaults", name, path, error)
        return out
    unknown = sorted(k for k in mine if k not in out and not k.startswith('_'))
    if unknown:
        log.warning("%s: unknown settings ignored: %s", name, ', '.join(unknown))
    out.update({k: v for k, v in mine.items() if k in out})
    return out


class NewsApi:
    NAME = ''
    TITLE = ''
    IMPLEMENTED = True
    KIND = 'per_symbol'
    KEYS = ()
    DEFAULTS: dict = {}
    DOC = ''

    def __init__(self, settings: dict | None = None, secrets: Secrets | None = None, http=None, data=None,
                 clock=utc_now):
        self.data = data
        self.settings = settings if settings is not None else load_settings(self.NAME, self.DEFAULTS, data)
        self.secrets = secrets or Secrets()
        self.clock = clock
        self._http = http
        self.cancel = False             # set by the manager when it stops: a poll ends after its current request

    # ---- helpers for the modules ----
    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http(secrets=self.secret_values(), user_agent=self.user_agent(),
                              rate=RateLimit(self.settings.get('rate_per_min') or 0))
        return self._http

    def user_agent(self) -> str:
        from ..httpget import BROWSER_UA
        return BROWSER_UA

    def secret_values(self) -> list:
        return [self.secrets.get(k) for k in self.KEYS if self.secrets.get(k)]

    def get(self, url, headers=None, params=None) -> bytes:
        status, body, _ = self.http.get(url, headers=headers, timeout=float(self.settings['timeout_sec']),
                                        params=params)
        return body

    def get_json(self, url, headers=None, params=None):
        body = self.get(url, headers={'Accept': 'application/json', **(headers or {})}, params=params)
        try:
            return json.loads(body.decode('utf-8-sig', errors='replace'))
        except ValueError:
            raise ApiError(f"{self.NAME}: answer is not JSON ({body[:80]!r})") from None

    def redact(self, text) -> str:
        return redact(text, self.secret_values())

    # ---- the interface ----
    def available(self) -> str:
        """'' when it can be read now, else why not (disabled, not implemented, no key)."""
        if not self.IMPLEMENTED:
            return 'not implemented (framework only)'
        if not self.settings.get('enabled', True):
            return 'disabled in its api_settings.json'
        missing = [k for k in self.required_keys() if not self.secrets.get(k)]
        if missing:
            return f"no key ({', '.join(missing)})"
        if self.budget_left() <= 0:
            return f"daily budget of {self.settings.get('max_requests_per_day')} requests spent"
        return self.configured()

    def required_keys(self):
        return self.KEYS

    def configured(self) -> str:
        """'' or what is missing besides keys (a module may override)."""
        return ''

    def since_default(self) -> datetime.datetime:
        return self.clock() - datetime.timedelta(hours=float(self.settings.get('lookback_hours') or 72))

    def fetch(self, symbols=(), since=None) -> Result:
        res = Result()
        if not self.IMPLEMENTED:
            raise NotImplementedError(f"{self.NAME}: framework only")
        since = since or self.since_default()
        symbols = list(dict.fromkeys(symbols or []))
        res.symbols = symbols
        if self.KIND == 'market_wide':
            self._guard(res, '', lambda: self.fetch_market(res, since))
        elif self.KIND == 'batch':
            size = max(1, int(self.settings.get('batch_size') or 1))
            for i in range(0, len(symbols), size):
                if self.cancel:
                    break
                chunk = symbols[i:i + size]
                self._guard(res, ','.join(chunk), lambda c=chunk: self.fetch_batch(res, c, since))
        else:
            for symbol in symbols:
                if self.cancel:
                    break
                self._guard(res, symbol, lambda s=symbol: self.fetch_symbol(res, s, since))
        if res.errors and not res.items and len(res.errors) >= max(1, res.requests):
            raise ApiError(f"{self.NAME}: every request failed, the last: {res.errors[-1][1]}")
        return res

    # ---- the daily request budget ----
    def _budget_file(self) -> str:
        return os.path.join(paths.api_dir(self.NAME, self.data), 'budget.json')

    def budget_used(self) -> int:
        try:
            with open(self._budget_file(), encoding='utf-8') as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            return 0
        return int(doc.get('count') or 0) if doc.get('day') == self.clock().strftime('%Y-%m-%d') else 0

    def budget_left(self) -> float:
        cap = int(self.settings.get('max_requests_per_day') or 0)
        return float('inf') if cap <= 0 else max(0, cap - self.budget_used())

    def spend(self, n: int = 1) -> None:
        if int(self.settings.get('max_requests_per_day') or 0) <= 0:
            return
        path = self._budget_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        doc = {'day': self.clock().strftime('%Y-%m-%d'), 'count': self.budget_used() + n}
        with open(path + '.tmp', 'w', encoding='utf-8') as handle:
            json.dump(doc, handle)
        os.replace(path + '.tmp', path)

    def _guard(self, res: Result, what: str, call) -> None:
        if self.budget_left() <= 0:
            return                          # today's budget is spent: the rest waits for tomorrow
        self.spend()
        res.requests += 1
        try:
            call()
        except (HttpError, ApiError, ValueError, KeyError, TypeError, ET.ParseError) as error:
            res.errors.append((what, self.redact(f"{type(error).__name__}: {error}")))

    def fetch_symbol(self, res: Result, symbol: str, since) -> None:
        raise NotImplementedError

    def fetch_batch(self, res: Result, symbols: list, since) -> None:
        raise NotImplementedError

    def fetch_market(self, res: Result, since) -> None:
        raise NotImplementedError

    def describe(self) -> dict:
        return {'name': self.NAME, 'title': self.TITLE, 'implemented': self.IMPLEMENTED, 'kind': self.KIND,
                'keys': list(self.KEYS), 'available': self.available() or 'yes', 'settings': self.settings,
                'settings_file': paths.api_settings_file(self.NAME, self.data)}


class Framework(NewsApi):
    """An API whose settings and keys are in place but whose fetch() is not written yet."""
    IMPLEMENTED = False
    DEFAULTS = {'enabled': False}


# ---- RSS / Atom ----
def _local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag


def parse_feed(body: bytes) -> list:
    """RSS 2.0 or Atom entries as dicts: title, link, summary, time (text), source, id, categories, and every
    other child element by its local name (namespaced elements too, e.g. ndaq:IssueSymbol -> IssueSymbol)."""
    root = ET.fromstring(body.lstrip(b'\xef\xbb\xbf').strip())
    out = []
    entries = [e for e in root.iter() if _local(e.tag) in ('item', 'entry')]
    for e in entries:
        rec = {'categories': []}
        for child in e:
            name = _local(child.tag)
            text = (child.text or '').strip()
            if name == 'link':
                href = child.get('href')
                if href and (child.get('rel') in (None, 'alternate') or 'link' not in rec):
                    rec['link'] = href
                elif text:
                    rec['link'] = text
            elif name == 'category':
                rec['categories'].append(child.get('term') or text)
            elif name == 'source':
                rec['source'] = text or child.get('url') or ''
            else:
                rec.setdefault(name, text)
        rec['title'] = rec.get('title', '')
        rec['summary'] = rec.get('description') or rec.get('summary') or rec.get('content') or ''
        rec['time'] = rec.get('pubDate') or rec.get('published') or rec.get('updated') or rec.get('date') or ''
        out.append(rec)
    return out


def settings_template(api: NewsApi) -> dict:
    """What `osa_news.sh apis --init` writes: every setting with its default."""
    return {'_about': f"{api.TITLE} ({api.KIND}). {api.DOC}".strip(), **api.settings}


def write_settings(api: NewsApi, force: bool = False) -> str:
    path = paths.api_settings_file(api.NAME, api.data)
    if os.path.exists(path) and not force:
        return ''
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(settings_template(api), handle, indent=1)
        handle.write('\n')
    os.replace(tmp, path)
    return path
