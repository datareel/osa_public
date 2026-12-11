# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Crowdfunded origin as evidence (design rule 2026-11-14: "Crowd funded companies are also a major red flag"; "add the
crowdfunding flag"). EVIDENCE ONLY: no list, gate, size, rank or exit reads these fields; they are columns on the
internal SIP rows and fields on the trader's entry_levels ledger line. similar_features / similar_labels are the
hooks for similar setups (wired by the similar-setups patch, not on main yet); split is the replay helper.

crowdfunded_origin, keyed by the company's SEC CIK: True when its EDGAR submissions history (data.sec.gov
submissions/CIK##########.json: filings.recent and every older page listed in filings.files) has any

    Reg CF   C, C/A, C-U, C-U/A, C-AR, C-AR/A, C-TR
    Reg A+   1-A, 1-A/A, 1-A POS, 1-K, 1-K/A, 1-SA, 1-SA/A, 1-U, 1-U/A, 1-Z, 1-Z/A, DOS, DOS/A, 253G1, 253G2

False only when every page was read and none is there; None (unknown) for anything else: no CIK for the ticker, a
request that failed, a page not read, a symbol never checked. A lookup error is never False.

Where it comes from (the SIP run and the trader cycle make NO network call: they read one file):

    $OSA_DATA/news/facts/crowdfunding.json   the NIGHTLY cache (refresh below), written by `osa_news.sh facts` (cron
                                             02:40) right after the facts cache, in its own subshell with the news
                                             keys: {'version', 'updated', 'ciks': {CIK: entry}, 'tickers': {SYM: CIK}}
                                             entry = {'crowdfunded': true|false|null, 'forms': [...], 'first', 'last',
                                             'as_of', 'checked', 'error'}

The nightly refresh: the User-Agent comes ONLY from the environment (OSA_SEC_USER_AGENT; never an argument, a file
or a log line; missing = "OSA_SEC_USER_AGENT not set" and the cache is left as it is). Ticker -> CIK from the SEC
company_tickers.json (the sec API's cache in db/news/sec, read again after a day). At most RATE requests a second
(a sleep between calls), each CIK at most every FRESH_DAYS days (an unknown one is tried again the next night; a
failed recheck keeps the known value and its as_of, with last_error / last_try beside it). An SEC 403 / 429 or
STOP_AFTER errors in a row stop the whole run at once (the code is logged; what was read is kept). Only
the symbols of the recent SIP runs (candidates first, then the universe; at most max_symbols), saved every
SAVE_EVERY CIKs so a stopped run resumes; one run at a time (crowdfunding.lock).

The run reads the cache once (ensure_record: settings.crowdfunding_effective, the run's names only via restrict, so
the C++ run reads the same values from meta.json and a replay sees what the run saw). Columns on every SIP row when
the record has any symbol: Crowdfunded_Origin, Crowdfunding_Forms, Crowdfunding_First, Crowdfunding_Last,
Crowdfunding_As_Of (internal: dropped from the public files, storage.public_frame / sip_run_csv.h public_table).

    python3 -m osa_sip.crowdfunding refresh [--data DIR] [--symbols A,B] [--max-symbols N] [--days N]
    python3 -m osa_sip.crowdfunding show SYM [SYM ...] [--data DIR]          what the run would record (file only)
"""

from __future__ import annotations

import argparse
import csv
import datetime
import glob
import gzip
import json
import logging
import os
import time
import urllib.request
from pathlib import Path

log = logging.getLogger('osa_sip.crowdfunding')

VERSION = 1
UA_ENV = 'OSA_SEC_USER_AGENT'
TICKERS_URL = 'https://www.sec.gov/files/company_tickers.json'
SUBMISSIONS_URL = 'https://data.sec.gov/submissions/CIK{cik:010d}.json'
PAGE_URL = 'https://data.sec.gov/submissions/{name}'
REG_CF_FORMS = frozenset({'C', 'C/A', 'C-U', 'C-U/A', 'C-AR', 'C-AR/A', 'C-TR'})
REG_A_FORMS = frozenset({'1-A', '1-A/A', '1-A POS', '1-K', '1-K/A', '1-SA', '1-SA/A', '1-U', '1-U/A', '1-Z', '1-Z/A',
                         'DOS', 'DOS/A', '253G1', '253G2'})
FORMS = REG_CF_FORMS | REG_A_FORMS
RATE = 4.0                  # requests a second (the SEC allows 10; this job stays under 5)
FRESH_DAYS = 7              # a CIK read without error is read again after this many days
RETRY_HOURS = 20            # an unknown (error) one: the next night
TICKERS_MAX_AGE = 86400
SAVE_EVERY = 25
STOP_CODES = (403, 429)      # the SEC refusing or throttling: stop the run at once, retry the next night
STOP_AFTER = 3              # errors of any kind in a row: stop the run
COLUMNS = ('Crowdfunded_Origin', 'Crowdfunding_Forms', 'Crowdfunding_First', 'Crowdfunding_Last',
           'Crowdfunding_As_Of')
INTERNAL_COLUMNS = frozenset(COLUMNS)          # never in a public file
UNKNOWN_COLUMNS = {'Crowdfunded_Origin': None, 'Crowdfunding_Forms': '', 'Crowdfunding_First': '',
                   'Crowdfunding_Last': '', 'Crowdfunding_As_Of': ''}


# ------------------------------------------------------------------ the files
def cache_path(data) -> Path:
    return Path(data) / 'news' / 'facts' / 'crowdfunding.json'


def sec_dir(data) -> Path:
    """The sec API's company_tickers.json folder: db/news/sec, news/sec before the 2026-11-02n migration."""
    from .news_paths import news_tree_of_data
    return news_tree_of_data(data, 'sec')


def load_cache(data) -> dict:
    try:
        with open(cache_path(data), encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict):
        doc = {}
    ciks = doc.get('ciks') if isinstance(doc.get('ciks'), dict) else {}
    tickers = doc.get('tickers') if isinstance(doc.get('tickers'), dict) else {}
    return {'version': VERSION, 'updated': doc.get('updated') or '', 'ciks': ciks, 'tickers': tickers}


def save_cache(data, cache: dict) -> None:
    path = cache_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    cache['updated'] = datetime.datetime.now().isoformat(timespec='seconds')
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cache, f, sort_keys=True)
    os.replace(tmp, path)


def cik_key(cik) -> str:
    return f"{int(cik):010d}"


# ------------------------------------------------------------------ the rule (submissions JSON)
def _columns(doc) -> tuple:
    """(forms, dates) of one submissions block: the main file's filings.recent or an older page (flat arrays)."""
    if not isinstance(doc, dict):
        return [], []
    forms = doc.get('form') if isinstance(doc.get('form'), list) else []
    dates = doc.get('filingDate') if isinstance(doc.get('filingDate'), list) else []
    return forms, dates


def scan(blocks) -> dict:
    """{'forms': sorted crowdfunding forms found, 'first', 'last'} over submissions blocks."""
    found, days = set(), []
    for block in blocks:
        forms, dates = _columns(block)
        for i, form in enumerate(forms):
            f = str(form or '').strip().upper()
            if f in FORMS:
                found.add(f)
                d = str(dates[i]) if i < len(dates) and dates[i] else ''
                if len(d) >= 10:
                    days.append(d[:10])
    return {'forms': sorted(found), 'first': min(days) if days else '', 'last': max(days) if days else ''}


def older_pages(main_doc) -> list:
    """The names of the older submissions pages (filings.files[].name)."""
    files = ((main_doc or {}).get('filings') or {}).get('files') if isinstance(main_doc, dict) else None
    out = []
    for f in files if isinstance(files, list) else []:
        name = f.get('name') if isinstance(f, dict) else None
        if isinstance(name, str) and name.endswith('.json') and '/' not in name and '..' not in name:
            out.append(name)
    return out


def evaluate(main_doc, pages: dict, today: str = '') -> dict:
    """One CIK's entry from its main submissions document and {page name: doc or None (not read)}: True when any
    crowdfunding form is found (a page not read cannot undo it), False only when every listed page was read and
    none is there, else None (unknown)."""
    today = today or datetime.date.today().isoformat()
    if not isinstance(main_doc, dict) or not isinstance((main_doc.get('filings') or {}).get('recent'), dict):
        return {'crowdfunded': None, 'forms': [], 'first': '', 'last': '', 'as_of': today,
                'error': 'no filings.recent'}
    names = older_pages(main_doc)
    blocks = [main_doc['filings']['recent']] + [pages.get(n) for n in names if isinstance(pages.get(n), dict)]
    s = scan(blocks)
    missing = [n for n in names if not isinstance(pages.get(n), dict)]
    flag = True if s['forms'] else (None if missing else False)
    return {'crowdfunded': flag, **s, 'as_of': today,
            'error': f"{len(missing)} older page(s) not read" if missing and not s['forms'] else ''}


# ------------------------------------------------------------------ the nightly refresh (network: this job only)
class SecStop(Exception):
    """Stop the whole refresh: the SEC answered 403 / 429, or STOP_AFTER requests in a row failed."""


class SecGet:
    """GET with the environment's User-Agent, at most `rate` requests a second (a sleep between calls)."""

    def __init__(self, user_agent: str, rate: float = RATE, timeout: float = 20.0, opener=None, sleep=time.sleep,
                 clock=time.monotonic):
        self._ua = user_agent
        self.gap = 1.0 / rate if rate and rate > 0 else 0.25
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen
        self.sleep, self.clock = sleep, clock
        self._last = None
        self.requests = 0
        self.fails = 0              # errors in a row

    def json(self, url: str):
        if self._last is not None:
            wait = self._last + self.gap - self.clock()
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()
        self.requests += 1
        req = urllib.request.Request(url, headers={'User-Agent': self._ua, 'Accept-Encoding': 'gzip'})
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                body = resp.read()
                if (resp.headers.get('Content-Encoding') if getattr(resp, 'headers', None) else None) == 'gzip':
                    body = gzip.decompress(body)
            doc = json.loads(body.decode('utf-8'))
        except Exception as error:
            self.fails += 1
            code = getattr(error, 'code', None)
            if code in STOP_CODES:
                raise SecStop(f"SEC HTTP {code}") from None
            if self.fails >= STOP_AFTER:
                raise SecStop(f"{self.fails} errors in a row (last {type(error).__name__}"
                              f"{' HTTP %s' % code if code else ''})") from None
            raise
        self.fails = 0
        return doc


def ticker_ciks(data, get: SecGet | None, now: float | None = None) -> dict:
    """{TICKER: cik} from the sec API's company_tickers.json cache, downloaded again (with `get`) after a day; an
    old copy is used when the download fails. {} when there is none."""
    path = sec_dir(data) / 'company_tickers.json'
    now = time.time() if now is None else now
    doc = None
    try:
        if now - path.stat().st_mtime < TICKERS_MAX_AGE:
            doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        doc = None
    if doc is None and get is not None:
        try:
            doc = get.json(TICKERS_URL)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.tmp')
            tmp.write_text(json.dumps(doc), encoding='utf-8')
            os.replace(tmp, path)
        except SecStop:
            raise
        except Exception as error:      # noqa: BLE001 - an old copy is better than none
            log.warning("crowdfunding: company_tickers.json not downloaded (%s)", type(error).__name__)
            doc = None
    if doc is None:
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
    out = {}
    for row in (doc.values() if isinstance(doc, dict) else doc if isinstance(doc, list) else []):
        try:
            out.setdefault(str(row['ticker']).upper(), int(row['cik_str']))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def recent_symbols(data, days: int = 3, now: datetime.datetime | None = None) -> list:
    """The symbols of the SIP runs of the last `days` days (screeners/sip/reports/archive and archive/history):
    every candidate list first (newest first), then the universe files; the live sip_candidates.csv too."""
    now = now or datetime.datetime.now()
    cut = (now - datetime.timedelta(days=days)).strftime('%Y%m%d')
    base = Path(data) / 'screeners' / 'sip' / 'reports'
    dirs = [base / 'archive', base / 'archive' / 'history']

    def files(prefix):
        got = []
        for d in dirs:
            for fn in glob.glob(str(d / f'{prefix}_*.csv')):
                stamp = Path(fn).stem[len(prefix) + 1:][:8]
                if stamp.isdigit() and stamp >= cut:
                    got.append((stamp + Path(fn).stem[-6:], fn))
        return [fn for _, fn in sorted(got, reverse=True)]

    out = {}
    for fn in [str(base / 'sip_candidates.csv')] + files('sip_candidates') + files('sip_daytrade_top10') + \
            files('sip_universe'):
        try:
            with open(fn, newline='', encoding='utf-8', errors='replace') as f:
                for row in csv.DictReader(f):
                    t = str(row.get('Ticker') or '').strip().upper()
                    if t and not t.startswith('^'):
                        out.setdefault(t, None)
        except OSError:
            continue
    return list(out)


def _due(entry, now: float) -> bool:
    if not isinstance(entry, dict):
        return True
    try:
        checked = float(entry.get('checked') or 0)
        tried = float(entry.get('last_try') or 0)
    except (TypeError, ValueError):
        return True
    if now - tried < RETRY_HOURS * 3600:        # a failed try: not again before the next night
        return False
    age = now - checked
    return age >= (FRESH_DAYS * 86400 if entry.get('crowdfunded') in (True, False) else RETRY_HOURS * 3600)


def check_cik(get: SecGet, cik: int, today: str, deadline: float | None = None) -> dict:
    """One CIK's entry: the main submissions file and, when no crowdfunding form is in it, every older page. Any
    error = unknown (never False)."""
    try:
        main_doc = get.json(SUBMISSIONS_URL.format(cik=int(cik)))
    except SecStop:
        raise
    except Exception as error:          # noqa: BLE001 - unknown, tried again the next night
        return {'crowdfunded': None, 'forms': [], 'first': '', 'last': '', 'as_of': today,
                'error': f"submissions: {type(error).__name__}"}
    pages = {}
    if not (evaluate(main_doc, {}, today).get('forms')):
        for name in older_pages(main_doc):
            if deadline is not None and time.monotonic() >= deadline:
                break
            try:
                pages[name] = get.json(PAGE_URL.format(name=name))
            except SecStop:
                raise
            except Exception:           # noqa: BLE001 - this page unread: the CIK stays unknown unless found
                pages[name] = None
    return evaluate(main_doc, pages, today)


def refresh(data, symbols=None, max_symbols: int = 1500, days: int = 3, rate: float = RATE,
            max_minutes: float = 25, env=None, opener=None, sleep=time.sleep, now: float | None = None,
            say=None) -> dict:
    """The nightly cache refresh. Returns stats; never raises (a failure leaves the cache as it was)."""
    env = os.environ if env is None else env
    say = say or (lambda text: print(text, flush=True))
    stats = {'symbols': 0, 'no_cik': 0, 'fresh': 0, 'checked': 0, 'true': 0, 'false': 0, 'unknown': 0,
             'requests': 0, 'timed_out': False, 'skipped': '', 'stopped': '', 'kept': 0}
    ua = str(env.get(UA_ENV) or '').strip()
    if not ua:
        say(f"crowdfunding: {UA_ENV} not set (the cache is unchanged)")
        stats['skipped'] = 'no user agent'
        return stats
    import fcntl
    lock_path = cache_path(data).with_name('crowdfunding.lock')
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(lock_path, 'w')
    except OSError as error:
        say(f"crowdfunding: no cache folder ({type(error).__name__}; the cache is unchanged)")
        stats['skipped'] = 'no folder'
        return stats
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        say("crowdfunding: another refresh is running (crowdfunding.lock)")
        stats['skipped'] = 'busy'
        return stats
    try:
        return _refresh(data, symbols, max_symbols, days, rate, max_minutes, ua, opener, sleep, now, say, stats)
    except Exception as error:          # noqa: BLE001 - the nightly job goes on; the saved cache stays
        say(f"crowdfunding: stopped ({type(error).__name__}); what was read so far is saved")
        stats['skipped'] = f"error {type(error).__name__}"
        return stats
    finally:
        lock.close()


def _refresh(data, symbols, max_symbols, days, rate, max_minutes, ua, opener, sleep, now, say, stats):
    get = SecGet(ua, rate=min(rate, 5.0) if rate and rate > 0 else RATE, opener=opener, sleep=sleep)
    clock_now = time.time() if now is None else now
    today = datetime.date.fromtimestamp(clock_now).isoformat()
    deadline = time.monotonic() + max_minutes * 60 if max_minutes else None
    syms = [s.strip().upper() for s in (symbols if symbols is not None else recent_symbols(data, days)) if s and
            s.strip()]
    syms = list(dict.fromkeys(syms))[:max_symbols]
    stats['symbols'] = len(syms)
    cache = load_cache(data)
    try:
        ciks = ticker_ciks(data, get, clock_now)
    except SecStop as stop:
        say(f"crowdfunding: stopped ({stop}); the cache is unchanged, the next night tries again")
        stats.update(skipped='sec stop', stopped=str(stop), requests=get.requests)
        return stats
    if not ciks:
        say("crowdfunding: no SEC ticker list (company_tickers.json); the cache is unchanged")
        stats['skipped'] = 'no ticker list'
        stats['requests'] = get.requests
        return stats
    todo = []
    for s in syms:
        cik = ciks.get(s) or ciks.get(s.replace('.', '-'))
        if not cik:
            stats['no_cik'] += 1
            cache['tickers'].pop(s, None)       # not an SEC registrant (today): unknown, never False
            continue
        key = cik_key(cik)
        cache['tickers'][s] = key
        if _due(cache['ciks'].get(key), clock_now):
            todo.append(key)
        else:
            stats['fresh'] += 1
    todo = list(dict.fromkeys(todo))
    say(f"crowdfunding: {len(syms)} symbols, {stats['no_cik']} without a CIK, {stats['fresh']} fresh, "
        f"{len(todo)} CIKs to read (at most {rate:g} requests a second)")
    try:
        for i, key in enumerate(todo, 1):
            if deadline is not None and time.monotonic() >= deadline:
                stats['timed_out'] = True
                say(f"crowdfunding: stopped after {max_minutes:g} min, {len(todo) - i + 1} CIKs left for the next run")
                break
            try:
                entry = check_cik(get, int(key), today, deadline)
            except SecStop as stop:
                stats['stopped'] = str(stop)
                say(f"crowdfunding: stopped ({stop}); {len(todo) - i + 1} CIKs left for the next night")
                break
            old = cache['ciks'].get(key)
            if entry['crowdfunded'] is None and isinstance(old, dict) and isinstance(old.get('crowdfunded'), bool):
                # a failed recheck: the known value and its as_of stay; the failure is recorded beside them
                cache['ciks'][key] = {**old, 'last_try': clock_now, 'last_error': entry.get('error') or 'unknown'}
                stats['kept'] += 1
                stats['checked'] += 1
                continue
            if entry['crowdfunded'] is None:
                entry.update(last_try=clock_now, last_error=entry.get('error') or 'unknown')
                entry['checked'] = (old or {}).get('checked', 0) if isinstance(old, dict) else 0
            else:
                entry['checked'] = clock_now
            cache['ciks'][key] = entry
            stats['checked'] += 1
            stats['true' if entry['crowdfunded'] is True else 'false' if entry['crowdfunded'] is False
                  else 'unknown'] += 1
            if i % SAVE_EVERY == 0:
                save_cache(data, cache)
    finally:                            # a stop (Ctrl-C, an error) keeps what was read: a rerun resumes from it
        save_cache(data, cache)
    stats['requests'] = get.requests
    say(f"crowdfunding: done, {stats['checked']} read ({stats['true']} crowdfunded, {stats['false']} not, "
        f"{stats['unknown']} unknown), {stats['requests']} requests")
    return stats


# ------------------------------------------------------------------ the run record (files only)
def table(cache: dict) -> dict:
    """{SYM: [crowdfunded, forms, first, last, as_of]} from the cache (tickers -> CIK entries)."""
    out = {}
    ciks = cache.get('ciks') if isinstance(cache.get('ciks'), dict) else {}
    tickers = cache.get('tickers') if isinstance(cache.get('tickers'), dict) else {}
    for sym, key in tickers.items():
        try:
            e = ciks.get(str(key))
            if not isinstance(e, dict):
                continue
            flag = e.get('crowdfunded')
            forms = e.get('forms') if isinstance(e.get('forms'), list) else []
            out[str(sym).upper()] = [flag if isinstance(flag, bool) else None,
                                     ','.join(str(f) for f in forms),
                                     str(e.get('first') or ''), str(e.get('last') or ''), str(e.get('as_of') or '')]
        except Exception:               # noqa: BLE001 - one bad entry is a miss
            continue
    return dict(sorted(out.items()))


def read_record(data, now=None) -> dict:
    t0 = time.monotonic()
    cache = load_cache(data)
    return {'generated': (now or datetime.datetime.now()).isoformat(timespec='seconds'),
            'cache_updated': str(cache.get('updated') or ''), 'symbols': table(cache),
            'seconds': round(time.monotonic() - t0, 3)}


def restrict(settings, symbols) -> None:
    """pipeline.run, once the run's symbols are known: keep only their entries in settings.crowdfunding_effective."""
    rec = getattr(settings, 'crowdfunding_effective', None)
    if not isinstance(rec, dict) or not isinstance(rec.get('symbols'), dict):
        return
    want = {str(x).upper() for x in symbols or () if x}
    rec['symbols'] = {k: v for k, v in rec['symbols'].items() if k in want}
    rec['restricted'] = len(want)


def ensure_record(settings, data, now=None) -> None:
    """pipeline.run (a real run): settings.crowdfunding_effective, once. Never raises: no record = no columns."""
    if getattr(settings, 'crowdfunding_effective', None) is not None:
        return
    try:
        rec = read_record(data, now)
    except Exception as error:          # noqa: BLE001 - evidence only, never stops a run
        log.warning("crowdfunding: not read (%s)", error)
        return
    settings.crowdfunding_effective = rec if rec['symbols'] else None
    log.info("crowdfunding: %d symbols in the cache (%.2f s, file only)", len(rec['symbols']), rec['seconds'])


# ------------------------------------------------------------------ the row fields
def entry_of(record, symbol) -> tuple:
    """(crowdfunded, forms, first, last, as_of): crowdfunded True / False / None. A malformed entry is unknown, the
    same as the C++ run reads it (sip_run_score.h crowdfunding_columns): a JSON bool only, strings only."""
    syms = record.get('symbols') if isinstance(record, dict) else None
    e = syms.get(str(symbol or '').upper()) if isinstance(syms, dict) else None
    if not isinstance(e, (list, tuple)) or not e:
        return None, '', '', '', ''
    s = [e[i] if len(e) > i and isinstance(e[i], str) else '' for i in range(1, 5)]
    return (e[0] if isinstance(e[0], bool) else None), s[0], s[1], s[2], s[3]


def row_columns(symbol, record) -> dict:
    flag, forms, first, last, as_of = entry_of(record, symbol)
    return {'Crowdfunded_Origin': flag, 'Crowdfunding_Forms': forms, 'Crowdfunding_First': first,
            'Crowdfunding_Last': last, 'Crowdfunding_As_Of': as_of}


def add_columns(row: dict, settings) -> dict:
    """pipeline._finish_row: the columns when the run has a record (else the row is unchanged)."""
    rec = getattr(settings, 'crowdfunding_effective', None)
    if isinstance(rec, dict) and rec:          # as the C++ run: a non-empty object, else no columns
        try:
            cols = row_columns(row.get('Ticker'), rec)
        except Exception as error:      # noqa: BLE001 - evidence only: this symbol unknown, the row is kept
            log.warning("crowdfunding: %s unknown (%s)", row.get('Ticker'), error)
            cols = dict(UNKNOWN_COLUMNS)
        row.update(cols)
    return row


def flag(value):
    """A Crowdfunded_Origin cell as read back from a list CSV: True / False, else None (blank, NaN, text)."""
    if isinstance(value, bool):
        return value
    try:
        import numpy as np
        if isinstance(value, np.bool_):
            return bool(value)
    except ImportError:         # pragma: no cover
        pass
    s = str(value).strip().lower() if value is not None else ''
    return True if s == 'true' else False if s == 'false' else None


def _text(v) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return ''
    return str(v)


def ledger_fields(row: dict, ticker: str = '', record=None) -> dict:
    """The trader's entry_levels fields: crowdfunded_origin, crowdfunding_forms, crowdfunding_first,
    crowdfunding_last. A row with the columns (the SIP run's list) is taken as written; else the record (the cache
    file, read at the cycle start). Unknown: None and ''."""
    row = row or {}
    if 'Crowdfunded_Origin' in row:
        return {'crowdfunded_origin': flag(row.get('Crowdfunded_Origin')),
                'crowdfunding_forms': _text(row.get('Crowdfunding_Forms')),
                'crowdfunding_first': _text(row.get('Crowdfunding_First')),
                'crowdfunding_last': _text(row.get('Crowdfunding_Last'))}
    f, forms, first, last, _ = entry_of(record, ticker or row.get('Ticker'))
    return {'crowdfunded_origin': f, 'crowdfunding_forms': forms, 'crowdfunding_first': first,
            'crowdfunding_last': last}


# ------------------------------------------------------------------ similar setups (python/osa_sip/osa_sip/similar.py)
def similar_features(value) -> dict:
    """The similar-setups feature ('cat'): crowdfunded_origin; unknown leaves it out (never a match on unknown)."""
    f = flag(value)
    return {} if f is None else {'crowdfunded_origin': f}


def similar_labels(features: dict) -> list:
    return ['crowdfunded'] if features.get('crowdfunded_origin') is True else []


# ------------------------------------------------------------------ replay split
def split(trips: list) -> dict:
    """trips: [{'pnl', 'crowdfunded'}] -> {True|False|None: {'n', 'win', 'loss', 'flat', 'pnl'}}."""
    out = {}
    for t in trips:
        pnl = float(t.get('pnl') or 0)
        k = t.get('crowdfunded') if isinstance(t.get('crowdfunded'), bool) else None
        b = out.setdefault(k, {'n': 0, 'win': 0, 'loss': 0, 'flat': 0, 'pnl': 0.0})
        b['n'] += 1
        b['win' if pnl > 0 else 'loss' if pnl < 0 else 'flat'] += 1
        b['pnl'] = round(b['pnl'] + pnl, 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_sip.crowdfunding', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    default_data = os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or str(Path.home() / 'osa_data')
    rf = sub.add_parser('refresh', help='the nightly cache refresh (SEC EDGAR; User-Agent from the environment)')
    rf.add_argument('--data', default=default_data)
    rf.add_argument('--symbols', default='', help='these symbols (A,B) instead of the recent SIP runs')
    rf.add_argument('--max-symbols', type=int, default=1500)
    rf.add_argument('--days', type=int, default=3, help='the SIP runs of the last N days')
    rf.add_argument('--rate', type=float, default=RATE, help='requests a second (at most 5)')
    rf.add_argument('--max-minutes', type=float, default=25)
    sh = sub.add_parser('show', help='what the run would record for these symbols (file only)')
    sh.add_argument('symbols', nargs='+')
    sh.add_argument('--data', default=default_data)
    a = ap.parse_args(argv)
    if a.cmd == 'refresh':
        syms = [s for s in a.symbols.split(',') if s.strip()] or None
        refresh(a.data, syms, max_symbols=a.max_symbols, days=a.days, rate=min(max(a.rate, 0.1), 5.0),
                max_minutes=a.max_minutes)
        return 0
    rec = read_record(a.data)
    for s in a.symbols:
        f, forms, first, last, as_of = entry_of(rec, s)
        print(f"{s.upper()}: crowdfunded_origin {'unknown' if f is None else f} ({forms or '-'} {first} {last}; "
              f"as of {as_of or '-'})")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
