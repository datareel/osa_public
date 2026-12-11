# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The market reader in Python: the reads of the yfinance child from Alpaca market data and Finviz Elite, with the same
modes, arguments and answers as osa_prod's C++ cpp/osa_market_reader (osa_public is Python; osa_prod docs/
DEVELOPMENT_MODEL.md). market_reader.run_reader calls dispatch() in this process; yfinance stays the backup.

    yahoo_info TICKER                       Finviz Elite + Alpaca corporate actions (the last split of 10 years)
    bars SYMBOL PERIOD INTERVAL             Alpaca bars, adjustment all, extended hours
    slot SYMBOL PERIOD START [END]          Alpaca 5Min volumes, START <= time < END, ET ISO times
    news_bars SYMBOL TIMEOUT                Alpaca 1Min, the last session day
    news_options SYMBOL TODAY [NEAR MAX]    Alpaca option contracts (open interest) + OPRA snapshots (today's volume)
    news_runner_bars SYMBOL ...             Alpaca 1Min, split adjusted, 2 session days
    news_info SYMBOL / engine_info SYMBOL   Finviz Elite in yfinance .info names
    news_daily START END TIMEOUT SYMBOL ... Alpaca 1Day, split adjusted, START <= day < END
    hold_history INTERVAL START DELAY SYMBOL ...  Alpaca, adjustment all, regular hours, 100 symbols a request
    day SYMBOL DAY INTERVAL                 Alpaca, the day 0:00-24:00 ET, extended hours
    refresh-finviz                          the Finviz table cache's download (var/osa_market_reader/finviz_info.csv)

An empty answer is a DataError (the caller's backup asks); a multi-symbol answer names the symbols without bars in
"missing". Answers carry "source" (alpaca_sip, alpaca_iex, alpaca_opra, alpaca_indicative, finviz); Finviz answers
carry "source_age" (s) and "source_stale" over the max age (prices / volumes then left out). With the free data feeds
the volume modes answer FreeFeedError and the info modes NoSourceError. Failures raise ReaderError(type, message).

Keys come from the environment only (APCA_API_KEY_ID, APCA_API_SECRET_KEY, FINVIZ_AUTH_TOKEN): in headers (Alpaca) or
the export URL (Finviz), never in a log, a fixture or an error text. OSA_MARKET_READER_NOW (the clock),
OSA_MARKET_READER_RECORD / _REPLAY (every HTTP answer to / from a folder, named by the FNV-1a hash of the URL without
its auth parameter: the same fixture files as osa_prod's automate/tests/market_reader), OSA_MARKET_READER_FINVIZ_CACHE
and _FINVIZ_MAX_AGE, OSA_MARKET_READER_NO_REFRESH and OSA_ALPACA_TRADING_URL work as in osa_prod.
"""

from __future__ import annotations

import datetime
import fcntl
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from . import market_reader as MR

ET = ZoneInfo('America/New_York')
BARS_URL = 'https://data.alpaca.markets/v2/stocks/bars'
EXPORT_URL = 'https://elite.finviz.com/export'
FV_CODES = '1,2,3,4,5,6,11,16,24,25,30,31,63,65,67,74,76,81,84,134'
_PY = Path(__file__).resolve().parents[1]


class ReaderError(Exception):
    def __init__(self, type_: str, message: str):
        super().__init__(message)
        self.type = type_


class FetchError(ReaderError):
    def __init__(self, message: str):
        super().__init__('FetchError', message)


def env_or(n: str, d: str = '') -> str:
    v = os.environ.get(n)
    return v if v else d


def now_s() -> int:
    n = env_or('OSA_MARKET_READER_NOW')
    return int(n) if n else int(time.time())


# ---------------------------------------------------------------------------------------------------- HTTP
def sanitize(url: str) -> str:
    """The URL without its auth=... parameter (Finviz's token)."""
    return re.sub(r'[?&]auth=[^&]*', '', url)


def fnv_hex(s: str) -> str:
    h = 1469598103934665603
    for c in s.encode():
        h = ((h ^ c) * 1099511628211) % 2 ** 64
    return f"{h:016x}"


def query(q: list) -> str:
    return '&'.join(f"{urllib.parse.quote_plus(k, safe='-_.~')}={urllib.parse.quote_plus(v, safe='-_.~')}" for k, v in q)


def redact(text: str, secrets) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, '<redacted>')
    return text


def retryable(w: str) -> bool:
    return w.startswith(('timeout', 'network', 'HTTP 429', 'HTTP 5'))


def atomic_write(path: str, body: str) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, 'w', encoding='utf-8', newline='') as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def _record(record: str, key: str, text: str) -> None:
    atomic_write(f"{record}/{fnv_hex(key)}.txt", text)
    try:
        with open(f"{record}/index.tsv", 'a') as fh:
            fh.write(f"{fnv_hex(key)}\t{key}\n")
    except OSError:
        pass


def http_get(url: str, headers: dict, timeout: float, secrets) -> str:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode('utf-8', 'replace')
        except Exception:      # noqa: BLE001
            body = ''
        raise FetchError(f"HTTP {e.code}: {redact(body, secrets)[:300]}") from None
    except (socket.timeout, TimeoutError):
        raise FetchError(f"timeout after {int(timeout)}s") from None
    except (urllib.error.URLError, OSError) as e:
        raise FetchError(f"network: {redact(str(getattr(e, 'reason', e)), secrets)[:200]}") from None


class Reader:
    """One call's state (the C++ program's globals): the feeds, the retries, the deadline, the Finviz answer's age."""

    def __init__(self, deadline: float = 0.0, free: bool | None = None):
        self.deadline = deadline
        self.free = MR.mode() == 'free' if free is None else free
        self.retries = 0
        self.fv_age = 0.0
        self.fv_stale = False

    # ---- HTTP: one GET, recorded or replayed (tests)
    def http(self, url: str, headers: dict, timeout: float, secrets) -> str:
        key, replay, record = sanitize(url), env_or('OSA_MARKET_READER_REPLAY'), env_or('OSA_MARKET_READER_RECORD')
        if replay:
            try:
                with open(f"{replay}/{fnv_hex(key)}.txt", encoding='utf-8', newline='') as fh:
                    text = fh.read()
            except OSError:
                raise FetchError(f"replay: no answer recorded for {key}") from None
            status, _, body = text.partition('\n')
            if status.startswith('HTTP '):
                raise FetchError(f"{status}: {body[:200]}")
            return body
        wait = 2.0
        attempt = 0
        while True:
            try:
                body = http_get(url, headers, timeout, secrets)
                break
            except FetchError as e:
                w = str(e)
                deadline = self.deadline or float(env_or('OSA_MARKET_READER_DEADLINE', '0') or 0)
                time_left = deadline <= 0 or time.time() + wait + 3.0 <= deadline
                if attempt < self.retries and retryable(w) and time_left:
                    time.sleep(wait)
                    wait *= 2
                    attempt += 1
                    continue
                if record and w.startswith('HTTP 4'):
                    _record(record, key, w[:w.find(':')] + '\n' + redact(w[w.find(':') + 2:], secrets))
                raise
        if record:
            _record(record, key, 'OK\n' + redact(body, secrets))
        return body

    def alpaca_keys(self):
        k, s = env_or('APCA_API_KEY_ID').strip(), env_or('APCA_API_SECRET_KEY').strip()
        if (not k or not s) and not env_or('OSA_MARKET_READER_REPLAY'):
            raise ReaderError('FetchError', 'no Alpaca keys (APCA_API_KEY_ID / APCA_API_SECRET_KEY)')
        return k, s

    def alpaca_get(self, url: str, q: list, timeout: float):
        k, s = self.alpaca_keys()
        body = self.http(url + ('?' + query(q) if q else ''),
                         {'APCA-API-KEY-ID': k, 'APCA-API-SECRET-KEY': s, 'Accept': 'application/json'}, timeout, (k, s))
        try:
            return json.loads(body)
        except ValueError:
            raise ReaderError('JSONDecodeError', 'Alpaca answered no JSON') from None

    # ---- Alpaca bars
    def stock_feed(self) -> str:
        return 'iex' if self.free else 'sip'

    def bars_source(self) -> str:
        return 'alpaca_iex' if self.free else 'alpaca_sip'

    def bars_request(self, keys: list, tf: str, start: int, end: int, adj: str, timeout: float, raw: dict) -> None:
        syms = ','.join(keys)
        token = ''
        try:
            for _ in range(200):
                q = [('symbols', syms), ('timeframe', tf), ('start', iso_z(start))]
                if end > 0:
                    q.append(('end', iso_z(end)))
                q += [('limit', '10000'), ('feed', self.stock_feed()), ('adjustment', adj), ('sort', 'asc')]
                if token:
                    q.append(('page_token', token))
                doc = self.alpaca_get(BARS_URL, q, timeout)
                bars = doc.get('bars') if isinstance(doc, dict) else None
                if isinstance(bars, dict):
                    for k, v in bars.items():
                        if isinstance(v, list):
                            raw.setdefault(k, []).extend(v)
                token = doc.get('next_page_token') if isinstance(doc, dict) else None
                token = token if isinstance(token, str) else ''
                if not token:
                    return
        except FetchError as e:
            if len(keys) > 1 and str(e).startswith('HTTP 400') and not token:
                h = len(keys) // 2
                self.bars_request(keys[:h], tf, start, end, adj, timeout, raw)
                self.bars_request(keys[h:], tf, start, end, adj, timeout, raw)
                return
            if len(keys) == 1 and str(e).startswith('HTTP 400'):
                return              # a symbol Alpaca does not take
            raise

    def alpaca_bars(self, symbols, iv: dict, start: int, end: int, adj: str, prepost: bool, timeout: float,
                    chunk: int = 100, delay: float = 0, failed: list | None = None) -> dict:
        names: dict = {}
        keys = []
        for s in symbols:
            a = alpaca_symbol(s)
            if not a:
                continue
            if a not in names:
                keys.append(a)
            names.setdefault(a, []).append(s)
        raw: dict = {}
        for i in range(0, len(keys), chunk):
            if i and delay > 0:
                time.sleep(delay)
            part = keys[i:i + chunk]
            if failed is None:
                self.bars_request(part, iv['tf'], start, end, adj, timeout, raw)
                continue
            try:
                self.bars_request(part, iv['tf'], start, end, adj, timeout, raw)
            except Exception as e:      # noqa: BLE001 - one bad chunk never stops the others
                w = ' '.join(s for p in part for s in names[p])
                t = e.type if isinstance(e, ReaderError) else 'FetchError'
                failed.append(f"{w}: {t}: {str(e)[:120]}")
        lo, hi = (240, 1200) if prepost else (570, 960)
        out: dict = {}
        for k, rows in raw.items():
            keyed: dict = {}
            for r in rows:
                if not isinstance(r, dict) or 't' not in r:
                    continue
                t = utc_of(str(r.get('t') or ''))
                o, h, l, c, v = (num(r.get(x)) for x in ('o', 'h', 'l', 'c', 'v'))
                if math.isnan(h) or math.isnan(l) or math.isnan(c):
                    continue
                if math.isnan(v):
                    v = 0.0
                if iv['daily']:
                    t = et_epoch(et_day_of(t), 0, 0)
                    keyed[t] = [t, o, h, l, c, v]
                    continue
                m = minute_of_day(t)
                if m < lo or m >= hi:
                    continue
                agg = iv['agg']
                if agg:
                    bucket = m // 60 * 60 if m < 570 else 570 + (m - 570) // agg * agg if m < 960 else 960 + (m - 960) // agg * agg
                    if m < 570 and bucket + 60 > 570:
                        bucket = min(bucket, 570 - 30)
                    bt = t - (m - bucket) * 60
                    a = keyed.get(bt)
                    if a is None:
                        keyed[bt] = [bt, o, h, l, c, v]
                    else:
                        a[2], a[3], a[4], a[5] = max(a[2], h), min(a[3], l), c, a[5] + v
                    continue
                keyed[t] = [t, o, h, l, c, v]
            if not keyed:
                continue
            for s in names.get(k, []):
                out.setdefault(s, []).extend(keyed[x] for x in sorted(keyed))
        return out

    def period_start(self, period: str, iv: dict) -> int:
        """The first day of a period (yfinance's "today" is the last session until 04:00 ET: the clock counts from 4
        hours back)."""
        if period == 'max':
            first = datetime.date(2015, 1, 1)
        else:
            first = period_first_day(period, now_s() - 4 * 3600)
        if first is None:
            raise ReaderError('ValueError', f"period {period} is not a Yahoo period")
        return et_epoch(first, 0 if iv['daily'] else 4, 0)

    def refuse_iex_volumes(self, mode: str) -> None:
        if self.free:
            raise ReaderError('FreeFeedError', f"{mode}: IEX volumes only (free data feeds), not used for volumes")

    def with_missing(self, out: dict, syms) -> dict:
        miss = []
        for s in syms:
            if s not in out['bars'] and s not in miss:
                miss.append(s)
        if not out['bars']:
            no_bars(' '.join(miss))
        if miss:
            out['missing'] = miss
        out['source'] = self.bars_source()
        return out

    # ---- the bars modes
    def m_bars(self, sym, period, interval):
        iv = interval_of(interval)
        m = self.alpaca_bars([sym], iv, self.period_start(period, iv), 0, 'all', True, 30)
        if sym not in m:
            no_bars(sym)
        return {'bars': rows6(m[sym]), 'source': self.bars_source()}

    def m_slot(self, sym, period, start, end):
        self.refuse_iex_volumes('slot')
        lo, hi = parse_iso(start), (parse_iso(end) if end else 0)
        iv = interval_of('5m')
        m = self.alpaca_bars([sym], iv, self.period_start(period, iv), 0, 'all', True, 10)
        if sym not in m:
            no_bars(sym)
        rows = [[iso_et(b[0]), float(b[5])] for b in m[sym] if b[0] >= lo and (not hi or b[0] < hi)]
        return {'rows': rows, 'source': self.bars_source()}

    def m_news_bars(self, sym, timeout):
        self.refuse_iex_volumes('news_bars')
        iv = interval_of('1m')
        m = self.alpaca_bars([sym], iv, self.period_start('1d', iv), 0, 'all', True, timeout)
        if sym not in m:
            no_bars(sym)
        bars = [{'t': iso_z(b[0]), 'o': b[1], 'h': b[2], 'l': b[3], 'c': b[4], 'v': float(b[5])} for b in m[sym]]
        return {'bars': bars, 'source': self.bars_source()}

    def m_news_runner_bars(self, syms):
        out: dict = {}
        if not syms:
            return {'bars': out}
        self.refuse_iex_volumes('news_runner_bars')
        iv = interval_of('1m')
        m = self.alpaca_bars(syms, iv, self.period_start('2d', iv), 0, 'split', True, 60)
        for s in syms:
            if s in m and s not in out:
                out[s] = rows6(m[s])
        return self.with_missing({'bars': out}, syms)

    def m_news_daily(self, start, end, timeout, syms):
        d0, d1 = parse_day(start), parse_day(end)
        iv = interval_of('1d')
        m = self.alpaca_bars(syms, iv, et_epoch(d0, 0, 0), et_epoch(d1, 0, 0) - 1, 'split', False, timeout)
        out: dict = {}
        for s in syms:
            if s not in m or s in out:
                continue
            rows = []
            for b in m[s]:
                d = et_day_of(b[0])
                if d0 <= d < d1:
                    rows.append([d.isoformat(), b[1], b[2], b[3], b[4]])
            if rows:
                out[s] = rows
        return self.with_missing({'bars': out}, syms)

    def m_hold_history(self, interval, start, delay, syms):
        u = []
        for s in syms:
            if s not in u:
                u.append(s)
        iv = interval_of(interval)
        failed: list = []
        m = self.alpaca_bars(u, iv, et_epoch(parse_day(start), 0 if iv['daily'] else 4, 0), 0, 'all', False, 30, 100,
                             delay, failed)
        out: dict = {}
        for s in u:
            if s not in m:
                continue
            out[s] = [[et_day_of(b[0]).isoformat() if interval == '1d' else int(b[0]), b[1], b[2], b[3], b[4], float(b[5])]
                      for b in m[s]]
        if not out and failed:
            raise ReaderError('FetchError', failed[0])
        doc = self.with_missing({'bars': out}, u)
        doc['failed'] = failed
        return doc

    def m_day(self, sym, day, interval):
        d = parse_day(day)
        iv = interval_of(interval)
        m = self.alpaca_bars([sym], iv, et_epoch(d, 0, 0), et_epoch(d + datetime.timedelta(days=1), 0, 0) - 1, 'all', True,
                             30)
        if sym not in m:
            no_bars(f"{sym} {day}")
        return {'bars': rows6(m[sym]), 'source': self.bars_source()}

    # ---- options (Alpaca: contracts with the open interest, OPRA snapshots for today's volume)
    def trading_get(self, path: str, q: list, timeout: float):
        base = env_or('OSA_ALPACA_TRADING_URL')
        if base:
            return self.alpaca_get(base + path, q, timeout)
        try:
            return self.alpaca_get('https://api.alpaca.markets' + path, q, timeout)
        except FetchError as e:     # paper keys: the paper trading API
            if not str(e).startswith(('HTTP 401', 'HTTP 403')):
                raise
            return self.alpaca_get('https://paper-api.alpaca.markets' + path, q, timeout)

    def m_news_options(self, sym, today, near_days, max_expiries):
        day = parse_day(today)
        under = alpaca_symbol(sym)
        if not under:
            raise ReaderError('DataError', f"no option contracts for {sym} (not an Alpaca symbol)")
        by_exp: dict = {}
        other_roots: dict = {}
        windows = [(day, min(day + datetime.timedelta(days=7), day + datetime.timedelta(days=near_days)))]
        if near_days > 7:
            windows.append((day + datetime.timedelta(days=8), day + datetime.timedelta(days=near_days)))
        for w0, w1 in windows:
            if len(by_exp) >= max_expiries:
                break
            token = ''
            for _ in range(20):
                q = [('underlying_symbols', under), ('expiration_date_gte', w0.isoformat()),
                     ('expiration_date_lte', w1.isoformat()), ('limit', '10000')]
                if token:
                    q.append(('page_token', token))
                try:
                    doc = self.trading_get('/v2/options/contracts', q, 8)
                except FetchError as e:     # 422 "invalid underlying symbols": no contracts
                    if str(e).startswith('HTTP 422'):
                        raise ReaderError('DataError', f"no option contracts for {sym} (not an optionable symbol)") from None
                    raise
                for r in (doc.get('option_contracts') if isinstance(doc.get('option_contracts'), list) else []):
                    exp = parse_day(str(r.get('expiration_date', '1970-01-01')))
                    c = {'occ': str(r.get('symbol', '')), 'type': 'P' if r.get('type', '') == 'put' else 'C', 'exp': exp,
                         'strike': num_of(r.get('strike_price')), 'oi': num_of(r.get('open_interest'))}
                    std_root = r.get('root_symbol', '') == r.get('underlying_symbol', '')
                    (by_exp if std_root else other_roots).setdefault(exp, []).append(c)
                token = doc.get('next_page_token')
                token = token if isinstance(token, str) else ''
                if not token:
                    break
        if not by_exp:
            by_exp = other_roots            # only adjusted contracts: those
        exps = []
        for e in sorted(by_exp):
            if len(exps) < max_expiries and (e - day).days <= near_days:
                exps.append(e)
        if not exps:
            raise ReaderError('DataError', f"no option contracts for {sym} within {near_days} days")
        vol: dict = {}
        token = ''
        for _ in range(20):
            q = [('feed', 'indicative' if self.free else 'opra'), ('limit', '1000'),
                 ('expiration_date_gte', exps[0].isoformat()), ('expiration_date_lte', exps[-1].isoformat())]
            if token:
                q.append(('page_token', token))
            doc = self.alpaca_get('https://data.alpaca.markets/v1beta1/options/snapshots/' + under, q, 8)
            snaps = doc.get('snapshots')
            if isinstance(snaps, dict):
                for k, v in snaps.items():
                    bar = v.get('dailyBar') if isinstance(v, dict) else None
                    vol[k] = num_of(bar['v']) if isinstance(bar, dict) and 'v' in bar else 0.0
            token = doc.get('next_page_token')
            token = token if isinstance(token, str) else ''
            if not token:
                break
        out = []
        for e in exps:
            for c in sorted(by_exp[e], key=lambda c: (c['type'], c['strike'])):
                out.append({'type': c['type'], 'expiry': e.isoformat(), 'strike': c['strike'],
                            'volume': vol.get(c['occ'], 0.0), 'oi': c['oi']})
        return {'contracts': out, 'source': 'alpaca_indicative' if self.free else 'alpaca_opra'}

    # ---- Finviz Elite: the profile fields in yfinance .info names
    def finviz_get(self, tickers: str, timeout: float) -> str:
        auth = env_or('FINVIZ_AUTH_TOKEN').strip()
        if not auth and not env_or('OSA_MARKET_READER_REPLAY'):
            raise ReaderError('FetchError', 'no Finviz Elite auth token (set FINVIZ_AUTH_TOKEN)')
        body = self.http(finviz_url(tickers, auth), {'User-Agent': 'OSA market data (Finviz Elite export)'}, timeout,
                         (auth,))
        if not table_head_ok(body):
            raise ReaderError('FetchError', 'no table in the Finviz export (check the auth token or subscription)')
        return body

    def m_refresh_finviz(self):
        d = fv_dir()
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        if not os.access(d, os.W_OK):
            raise ReaderError('PermissionError', f"{d} is not writable: the Finviz table cannot be cached")
        try:
            fd = os.open(f"{d}/finviz_info.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        except OSError:
            raise ReaderError('PermissionError', f"cannot open {d}/finviz_info.lock") from None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return {'ok': True, 'note': 'another refresh is running'}
            if file_age(fv_file()) <= min(fv_max_age(), 120.0):
                return {'ok': True, 'note': 'the table is fresh'}
            body = self.finviz_get('', 120)
            if not atomic_write(fv_file(), body):
                raise ReaderError('OSError', f"cannot write {fv_file()}")
            return {'ok': True, 'rows': body.count('\n'), 'file': fv_file()}
        finally:
            os.close(fd)

    def finviz_row(self, sym_in: str) -> dict:
        if self.free:
            raise ReaderError('NoSourceError', 'free data feeds: no Finviz Elite (the yfinance child answers)')
        sym = sym_in.upper()
        self.fv_age, self.fv_stale = 0.0, False
        if env_or('OSA_MARKET_READER_FINVIZ_CACHE') == '0':
            return row_of(self.finviz_get(sym, 15), sym)
        age = file_age(fv_file())
        if age > fv_max_age():
            start_refresher()
        if age <= 3 * 86400:
            try:
                with open(fv_file(), encoding='utf-8', errors='replace', newline='') as fh:
                    text = fh.read()
            except OSError:
                text = None
            if text is not None and table_head_ok(text):
                self.fv_age, self.fv_stale = age, age > fv_max_age()
                return row_of(text, sym)
        return row_of(self.finviz_get(sym, 15), sym)    # no usable table: one ticker's export

    def info_of(self, r: dict) -> dict:
        o: dict = {}
        if not r:
            return o

        def text(k, col):
            v = fv_text(r, col)
            if v:
                o[k] = v

        def count(k, col, scale):
            v = fv_num(r, col, scale)
            if v is not None:
                o[k] = int(c_round(v))

        def real(k, col):
            v = fv_num(r, col)
            if v is not None:
                o[k] = round6(v)

        text('longName', 'Company'); text('shortName', 'Company'); text('sector', 'Sector'); text('industry', 'Industry')
        text('country', 'Country')
        count('marketCap', 'Market Cap', 1e6); count('sharesOutstanding', 'Shares Outstanding', 1e6)
        count('floatShares', 'Shares Float', 1e6); count('sharesShort', 'Short Interest', 1e6)
        real('shortPercentOfFloat', 'Short Float'); real('shortRatio', 'Short Ratio')
        count('averageVolume', 'Average Volume', 1e3); count('averageDailyVolume3Month', 'Average Volume', 1e3)
        if not self.fv_stale:      # a stale table's prices / volumes are not passed on
            count('regularMarketVolume', 'Volume', 1)
            real('regularMarketPrice', 'Price'); real('currentPrice', 'Price'); real('previousClose', 'Prev Close')
        real('priceToBook', 'P/B'); real('trailingEps', 'EPS (ttm)')
        count('fullTimeEmployees', 'Employees', 1)
        cash, sh = fv_num(r, 'Cash/sh'), fv_num(r, 'Shares Outstanding', 1e6)
        if cash is not None and sh is not None:
            o['totalCash'] = int(c_round(cash * sh))
        rng = fv_text(r, '52-Week Range')
        if ' - ' in rng:
            a, b = rng.split(' - ', 1)
            lo, hi = parse_number(a), parse_number(b)
            if not math.isnan(lo):
                o['fiftyTwoWeekLow'] = lo
            if not math.isnan(hi):
                o['fiftyTwoWeekHigh'] = hi
        return o

    def last_split(self, sym: str, fund: dict) -> None:
        a = alpaca_symbol(sym)
        if not a:
            return
        today = et_day_of(now_s())
        try:
            doc = self.alpaca_get('https://data.alpaca.markets/v1/corporate-actions',
                                  [('symbols', a), ('types', 'forward_split,reverse_split'),
                                   ('start', (today - datetime.timedelta(days=3652)).isoformat()),
                                   ('end', today.isoformat())], 8)
            ca = doc.get('corporate_actions') if isinstance(doc, dict) else None
            best = None
            for k in ('forward_splits', 'reverse_splits'):
                if isinstance(ca, dict) and isinstance(ca.get(k), list):
                    for r in ca[k]:
                        if best is None or str(r.get('ex_date', '')) > str(best.get('ex_date', '')):
                            best = r
            if best is None:
                return
            fund['Last_Split_Factor'] = f"{rate_text(best.get('new_rate'))}:{rate_text(best.get('old_rate'))}"
            fund['Last_Split_Date'] = str(best.get('ex_date', ''))[:10]
        except Exception:      # noqa: BLE001 - nothing on a failure
            return

    def tagged(self, doc: dict) -> dict:
        doc['source'] = 'finviz'
        doc['source_age'] = int(self.fv_age)
        if self.fv_stale:
            doc['source_stale'] = True
        return doc

    def m_yahoo_info(self, tk):
        info = self.info_of(self.finviz_row(tk))
        fund: dict = {}
        for k, f in (('marketCap', 'Market_Cap'), ('floatShares', 'Float_Shares'), ('sharesOutstanding', 'Shares_Outstanding'),
                     ('fiftyTwoWeekHigh', 'High_52W'), ('trailingEps', 'EPS_TTM'), ('country', 'Country'),
                     ('regularMarketVolume', 'Volume'), ('averageDailyVolume3Month', 'Avg_Volume_3M'),
                     ('priceToBook', 'Price_To_Book')):
            if k in info:
                fund[f] = info[k]
        split: dict = {}
        self.last_split(tk, split)
        if 'Last_Split_Factor' in split:
            fund['Last_Split_Factor'] = split['Last_Split_Factor']
        if 'regularMarketPrice' in info:
            fund['Price_Now'] = info['regularMarketPrice']
        if 'Last_Split_Date' in split:
            fund['Last_Split_Date'] = split['Last_Split_Date']
        out = {'ok': bool(fund), 'fund': fund}
        if not fund:
            out['note'] = 'no quote summary'
        return self.tagged(out)

    def m_news_info(self, s):
        return self.tagged({'info': pick(self.info_of(self.finviz_row(s)), MR.INFO_FIELDS['news_info'])})

    def m_engine_info(self, s):
        return self.tagged({'info': pick(self.info_of(self.finviz_row(s)), MR.INFO_FIELDS['engine_info'])})

    # ---- the command line
    def dispatch(self, a: list) -> dict:
        mode = a[0] if a else ''
        n = len(a)
        rest = a[1:]
        if mode == 'refresh-finviz' and n == 1:
            return self.m_refresh_finviz()
        if mode == 'yahoo_info' and n == 2:
            return self.m_yahoo_info(a[1])
        if mode == 'bars' and n == 4:
            self.retries = 3
            return self.m_bars(a[1], a[2], a[3])
        if mode == 'slot' and n in (4, 5):
            return self.m_slot(a[1], a[2], a[3], a[4] if n == 5 else '')
        if mode == 'news_bars' and n == 3:
            return self.m_news_bars(a[1], to_float(a[2]))
        if mode == 'news_options' and n in (3, 5):
            return self.m_news_options(a[1], a[2], to_int(a[3]) if n == 5 else 30, to_int(a[4]) if n == 5 else 3)
        if mode == 'news_runner_bars':
            return self.m_news_runner_bars(rest)
        if mode == 'news_info' and n == 2:
            return self.m_news_info(a[1])
        if mode == 'hold_history' and n >= 5:
            self.retries = 3
            return self.m_hold_history(a[1], a[2], to_float(a[3]), a[4:])
        if mode == 'day' and n == 4:
            self.retries = 3
            return self.m_day(a[1], a[2], a[3])
        if mode == 'engine_info' and n == 2:
            return self.m_engine_info(a[1])
        if mode == 'news_daily' and n >= 5:
            return self.m_news_daily(a[1], a[2], to_float(a[3]), a[4:])
        raise ReaderError('ValueError', 'usage: osa_market_reader yahoo_info TICKER | bars SYMBOL PERIOD INTERVAL | slot SYMBOL '
                                        'PERIOD START [END] | news_bars SYMBOL TIMEOUT | news_options SYMBOL TODAY [NEAR_DAYS '
                                        'MAX_EXPIRIES] | news_runner_bars SYMBOL ... | news_info SYMBOL | news_daily START END '
                                        'TIMEOUT SYMBOL ... | engine_info SYMBOL | hold_history INTERVAL START DELAY SYMBOL ... '
                                        '| day SYMBOL DAY INTERVAL')


# ---------------------------------------------------------------------------------------------------- helpers
def alpaca_symbol(s: str) -> str:
    if not s or re.search(r'[\^=/]', s) or re.search(r'\.[A-Z]{1,3}$', s):
        return ''
    return s.replace('-', '.').upper()


def interval_of(iv: str) -> dict:
    if iv in ('1d', '1wk', '1mo'):
        return {'tf': {'1d': '1Day', '1wk': '1Week', '1mo': '1Month'}[iv], 'agg': 0, 'daily': True}
    if iv in ('60m', '1h'):
        return {'tf': '30Min', 'agg': 60, 'daily': False}
    if iv == '90m':
        return {'tf': '30Min', 'agg': 90, 'daily': False}
    m = re.fullmatch(r'([1-9][0-9]?)m', iv or '')
    if m and 1 <= int(m.group(1)) <= 59:
        return {'tf': f"{int(m.group(1))}Min", 'agg': 0, 'daily': False}
    raise ReaderError('ValueError', f"interval {iv} has no Alpaca timeframe")


def is_trading_day(d: datetime.date) -> bool:
    if str(_PY / 'osa_hold') not in sys.path:
        sys.path.insert(0, str(_PY / 'osa_hold'))
    from osa_hold.market_days import is_trading_day as itd
    return itd(d)


def period_first_day(period: str, now: int):
    today = et_day_of(now)
    if period == 'ytd':
        return datetime.date(today.year, 1, 1)
    m = re.fullmatch(r'(\d+)(d|wk|mo|y)', period or '')
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    if unit == 'd':
        d, got = today, 0
        while True:
            if is_trading_day(d):
                got += 1
                if got >= n:
                    return d
            d -= datetime.timedelta(days=1)
    if unit == 'wk':
        return today - datetime.timedelta(days=7 * n)
    months = n if unit == 'mo' else 12 * n
    total = today.year * 12 + (today.month - 1) - months
    ny, nm = total // 12, total % 12 + 1
    mdays = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    lim = mdays[nm - 1] + (1 if nm == 2 and ((ny % 4 == 0 and ny % 100 != 0) or ny % 400 == 0) else 0)
    return datetime.date(ny, nm, min(today.day, lim)) - datetime.timedelta(days=1)


def et_epoch(day: datetime.date, hour: int, minute: int) -> int:
    return int(datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET).timestamp())


def et_day_of(t: int) -> datetime.date:
    return datetime.datetime.fromtimestamp(t, ET).date()


def minute_of_day(t: int) -> int:
    x = datetime.datetime.fromtimestamp(t, ET)
    return x.hour * 60 + x.minute


def iso_z(t: int) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def iso_et(t: int) -> str:
    return datetime.datetime.fromtimestamp(t, ET).isoformat()


def utc_of(s: str) -> int:
    try:
        return int(datetime.datetime.strptime(s[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=datetime.timezone.utc).timestamp())
    except ValueError:
        return 0


def parse_day(s: str) -> datetime.date:
    m = re.match(r'^\s*([+-]?\d+)-([+-]?\d+)-([+-]?\d+)', s or '')
    try:
        if not m:
            raise ValueError
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise ReaderError('ValueError', f"Invalid isoformat string: '{s}'") from None


def parse_iso(s: str) -> int:
    """datetime.fromisoformat(...) -> UTC seconds (naive = US Eastern, the C++ program's local time)."""
    try:
        d = datetime.datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        raise ReaderError('ValueError', f"Invalid isoformat string: '{s}'") from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=ET)
    return int(d.timestamp())


def num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan


def num_of(v) -> float:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            x = float(v.strip())
        except ValueError:
            return 0.0
        return 0.0 if math.isnan(x) else x
    return 0.0


def rows6(v) -> list:
    return [[float(b[0]), b[1], b[2], b[3], b[4], float(b[5])] for b in v]


def no_bars(what: str):
    raise ReaderError('DataError', f"no price history returned for {what}")


def parse_number(t) -> float:
    o = str(t if t is not None else '').strip().replace(',', '').replace('$', '')
    if o in ('', '-', '--', 'N/A', 'NA', 'nan', 'NaN', 'None'):
        return math.nan
    scale = 1.0
    if o.endswith('%'):
        o, scale = o[:-1], 0.01
    elif o[-1:] in ('K', 'M', 'B', 'T'):
        scale = {'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}[o[-1]]
        o = o[:-1]
    try:
        return float(o) * scale
    except ValueError:
        return math.nan


def c_round(v: float) -> float:
    """std::llround: half away from zero."""
    return math.floor(abs(v) + 0.5) * (1 if v >= 0 else -1)


def round6(v: float) -> float:
    return c_round(v * 1e6) / 1e6


def fv_num(r: dict, col: str, scale: float = 1.0):
    if col not in r:
        return None
    v = parse_number(r[col])
    return None if math.isnan(v) else v * scale


def fv_text(r: dict, col: str) -> str:
    v = str(r.get(col, '')).strip()
    return '' if v == '-' else v


def pick(info: dict, keys) -> dict:
    return {k: info[k] for k in keys if info.get(k) is not None}


def rate_text(v) -> str:
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    x = num_of(v)
    if x == math.floor(x) and abs(x) < 1e15:
        return str(int(x))
    return f"{x:g}"


def to_float(s: str) -> float:
    try:
        return float(s)
    except ValueError:
        raise ReaderError('ValueError', f"could not convert string to float: '{s}'") from None


def to_int(s: str) -> int:
    try:
        return int(s, 10)
    except ValueError:
        raise ReaderError('ValueError', f"invalid literal for int() with base 10: '{s}'") from None


# ---- Finviz table helpers
def var_dir() -> str:
    v = env_or('OSAvar')
    return v if v else os.path.join(MR.data_dir(), 'var')


def fv_dir() -> str:
    return os.path.join(var_dir(), 'osa_market_reader')


def fv_file() -> str:
    return os.path.join(fv_dir(), 'finviz_info.csv')


def fv_max_age() -> float:
    try:
        return float(env_or('OSA_MARKET_READER_FINVIZ_MAX_AGE', '900'))
    except ValueError:
        return 900.0


def file_age(f: str) -> float:
    try:
        return float(int(time.time()) - int(os.stat(f).st_mtime))
    except OSError:
        return 1e18


def finviz_url(tickers: str, auth: str) -> str:
    q = [('v', '152')]
    if tickers:
        q.append(('t', tickers))
    q += [('c', FV_CODES), ('auth', auth)]
    return f"{EXPORT_URL}?{query(q)}"


def table_head_ok(body: str) -> bool:
    b = body[1:] if body.startswith('﻿') else body
    return b.startswith('"Ticker",') or b.startswith('Ticker,')


def parse_table(text: str) -> dict:
    import csv
    import io
    t = text[1:] if text.startswith('﻿') else text
    rows = list(csv.reader(io.StringIO(t)))
    out: dict = {}
    if not rows:
        return out
    head = rows[0]
    if 'Ticker' not in head:
        return out
    tick = max(i for i, h in enumerate(head) if h == 'Ticker')
    for r in rows[1:]:
        sym = (r[tick].strip() if tick < len(r) else '').upper()
        if not sym or sym in out:
            continue
        out[sym] = {h: (r[i] if i < len(r) else '') for i, h in enumerate(head)}
    return out


def row_of(text: str, sym: str) -> dict:
    eol = text.find('\n')
    if eol >= 0 and text.startswith('"Ticker",'):
        at = text.find(f'\n"{sym}",', eol)
        if at < 0:
            return {}
        end = text.find('\n', at + 1)
        t = parse_table(text[:eol + 1] + (text[at + 1:] if end < 0 else text[at + 1:end + 1]))
        return t.get(sym, {})
    return parse_table(text).get(sym, {})


def start_refresher() -> None:
    """`refresh-finviz` detached (its own session, no stdio), never waited for."""
    if env_or('OSA_MARKET_READER_NO_REFRESH') == '1':
        return
    try:
        subprocess.Popen([sys.executable, '-m', 'get_market_data.alpaca_reader', 'refresh-finviz'], cwd=str(_PY),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------------- entry points
def dispatch(args: list, deadline: float = 0.0) -> dict:
    """MODE ARGS... -> the answer dict; ReaderError(type, message) on a failure (FetchError for HTTP)."""
    return Reader(deadline=deadline).dispatch([str(a) for a in args])


def answer(args: list, deadline: float = 0.0) -> tuple[dict, int]:
    """The C++ program's stdout document and exit code: {"error": "<Type>: <message>"} with 1 on a failure."""
    try:
        return dispatch(args, deadline), 0
    except ReaderError as e:
        return {'error': f"{e.type}: {str(e)[:200]}"}, 1
    except Exception as e:      # noqa: BLE001
        return {'error': f"RuntimeError: {str(e)[:200]}"}, 1


def main(argv=None) -> int:
    doc, rc = answer(sys.argv[1:] if argv is None else argv)
    sys.stdout.write(json.dumps(doc, separators=(',', ':')) + '\n')
    sys.stdout.flush()
    return rc


if __name__ == '__main__':
    sys.exit(main())
