# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Hard toxicity flags (design rule 11/02, "I would have never bought"): facts that alone make a stock a no-buy on every
paper / virtual path (list, news book, runner, candles, cores, night), day trades included. 11/02 the paper news
book bought 10,000 WETO at 0.99 with toxicity 25 ("price under $1" only) while the company had filed an NT 20-F
(10/29), raised its authorised share capital to 2 trillion shares (6-K 10/27), paused its ATM (10/15) and had a
$75M ATM prospectus out (424B5 08/26).

  late_filing    a late ANNUAL report - SEC NT 10-K / NT 20-F, or a headline "delays annual report", "delays ...
                 20-F / 10-K filing", "audit remains incomplete", "late filing", "Nasdaq deficiency notice ... periodic
                 filing": a no-buy until the 10-K / 20-F (or /A) is filed after it (EDGAR) plus 30 days. EDGAR not
                 reached: it stays on. A late QUARTERLY report (NT 10-Q, a "10-Q" headline): 90 days.
  share_capital  an authorised share / share capital increase or a reverse split (headline, or the text of a
                 6-K / 8-K) in the last 90 days
  atm            an at-the-market program active or paused in the last 180 days ("at-the-market", "ATM offering",
                 "ATM share sales", a sales agreement to sell up to $X, a 424B5 whose text says "at the market")
  shelf          a shelf S-3 / F-3 / S-3ASR / F-3ASR filed or declared effective (EFFECT) in the last 90 days

Each flag adds FLAG_POINTS (60) to the toxicity score, so one alone is at the threshold, and its date and form /
headline go into Toxicity_Reasons.

Sources, per ticker, right before an order (only for candidates that passed every other check):
  - the news database (db/news/by_symbol/<SYM>.json; news/ before the 2026-11-02n migration): local, no wait
  - a fresh pull (cached CACHE_SEC, 15 min, in db/news/tox_flags/<SYM>.json): SEC EDGAR submissions (the company's
    recent filings, with the 6-K / 8-K / 424B5 texts, each cached for good by accession in db/news/tox_flags/docs.json)
    and the per-symbol headline APIs of osa_news (finnhub, alpaca, yahoo - those with keys). The Webull OpenAPI
    news endpoint (get_stock_news) answers 404 on the paper sandbox, GlobeNewswire 403 and Accesswire has no
    search: not used.
The pull runs in a small thread pool: the order path waits at most WAIT_SEC (2 s) for it; what is still running
finishes in the background and fills the cache for the next cycle. Market-wide items (more than 3 symbols and the
title naming neither the ticker nor the company) are ignored. No source answering in time: 'unknown' - a sub-$1 or
non-US stock is then not bought (paper); any other stock fails open. Never raises.
"""
from __future__ import annotations

import concurrent.futures
import datetime
import gzip
import html
import json
import logging
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

from .news_paths import news_tree

log = logging.getLogger('osa_sip.tox_flags')

FLAG_POINTS = 60
WAIT_SEC = 2.0
CACHE_SEC = 900
QUARTERLY_DAYS = 90
ANNUAL_CLEAR_DAYS = 30
ANNUAL_LOOKBACK_DAYS = 400          # an NT 10-K / NT 20-F older than this is not looked for
SHARE_DAYS = 90
ATM_DAYS = 180
SHELF_DAYS = 90
MAX_SYMBOLS = 3                     # an item listing more symbols is a market-wide roundup (unless it names us)
DOC_VERSION = 4                     # the text rules' version: a docs.json entry of another version is read again
MAX_DOCS = 8                        # 6-K / 8-K / 424B5 texts read a pull (each read once, ever)
DOC_BYTES = 60000                   # the start of a document is enough (a 424B5 cover page says "at the market")
HEADLINE_APIS = ('finnhub', 'alpaca', 'yahoo')
FLAGS = ('late_filing', 'share_capital', 'atm', 'shelf', 'bankruptcy', 'going_concern', 'delisting', 'auditor_change')
# the windows of the distress flags (design rule 11/02: "no long, all models"): a bankruptcy a year, a going concern warning a
# year (one annual report), a delisting notice 180 days unless the company regained compliance after it, an auditor
# change 180 days
EXTRA_DAYS = {'bankruptcy': 365, 'going_concern': 365, 'delisting': 180, 'auditor_change': 180}
ITEM_FLAGS = {'1.03': 'bankruptcy', '3.01': 'delisting', '4.01': 'auditor_change'}

# ---- matching ----

LATE_ANNUAL_RX = re.compile(
    r"(delay\w*|late|postpone\w*|unable to (timely )?file|not (timely )?file\w*)\b[^.;]{0,60}"
    r"\b(annual report|20-F|10-K|form 20-F|form 10-K)|"
    r"(annual report|20-F|10-K)\b[^.;]{0,40}\b(delay\w*|late)\b|"
    r"audit\b[^.;]{0,30}\b(remains |is |still )?(incomplete|not (yet )?(complete|completed|finished))|"
    r"\bNT ?(10-K|20-F)\b", re.I)
LATE_QUARTERLY_RX = re.compile(
    r"(delay\w*|late|postpone\w*|unable to (timely )?file)\b[^.;]{0,60}\b(quarterly report|10-Q)|"
    r"\b(quarterly report|10-Q)\b[^.;]{0,40}\b(delay\w*|late)\b|\bNT ?10-Q\b", re.I)
LATE_GENERIC_RX = re.compile(
    r"\blate (periodic )?filing\b|"
    r"\b(nasdaq|nyse)\b[^.;]{0,60}\b(deficiency|non-?compliance|notice|letter)\b[^.;]{0,60}\b(periodic|filing|"
    r"report)\w*", re.I)
SHARE_RX = re.compile(
    r"\b(increase|increases|increased|boost\w*|rais\w*|expand\w*)\b[^.;]{0,60}\b(authori[sz]ed|share capital)|"
    r"\b(authori[sz]ed|share) capital (increase|to )|"
    r"\bauthori[sz]ed (share capital|shares?|capital)\b[^.;]{0,60}\b(increase\w*|to (us)?\$?[\d.,]+ ?(billion|trillion|"
    r"million)?)|"
    r"\b(approv\w*|authori[sz]\w*|effect\w*|announc\w*|implement\w*)\b[^.;]{0,60}\breverse (stock |share )?split|"
    r"\b(\d+|one)[- ]for[- ](\d+|\w+)\b[^.;]{0,20}\breverse (stock |share )?split|"
    r"\breverse (stock |share )?split\b[^.;]{0,30}\b(effective|approved|ratio|takes? effect)", re.I)
# a share capital / reverse split mention that is only a possibility or boilerplate (warrant adjustments, a plan to
# cure a bid price deficiency "if necessary")
HEDGE_RX = re.compile(r"if necessary|if needed|\bmay\b|\bcould\b|consider\w*|intention|in the event|"
                      r"any (share|stock) split|warrants?\b|adjust\w*|such as", re.I)


def share_hit(text: str) -> str:
    """The first share capital increase / reverse split statement in the text that is not hedged ('' when none)."""
    for m in SHARE_RX.finditer(text or ''):
        ctx = text[max(0, m.start() - 120):m.end() + 60]
        if not HEDGE_RX.search(ctx):
            return m.group(0)
    return ''


ATM_RX = re.compile(
    r"\bat[- ]the[- ]market (offering|program|equity|facility|sales?|issuance|distribution)|"
    r"\bATM (share sales|sales|offering|program|equity|facility)\b|"
    r"\bsales agreement\b[^.;]{0,80}\bsell up to\b", re.I)
ATM_TEXT_RX = re.compile(r"\bat[- ]the[- ]market offerings?\b|\bsales agreement\b", re.I)
NEGATIVE_RX = re.compile(r"\b(completes?|completed|files?|filed|regains? compliance|timely filed)\b[^.;]{0,40}"
                         r"\b(annual report|20-F|10-K)\b", re.I)
ANNUAL_FORMS = ('10-K', '20-F', '10-K/A', '20-F/A', '10-KT', '20-FR')
SHELF_FORMS = ('S-3', 'F-3', 'S-3ASR', 'F-3ASR', 'S-3/A', 'F-3/A', 'EFFECT')
TEXT_FORMS = ('6-K', '8-K', '6-K/A', '8-K/A')


CATEGORIES = {'late_filing': ('late_filing', 'annual'), 'late_annual_filing': ('late_filing', 'annual'),
              'late_quarterly_filing': ('late_filing', 'quarterly'), 'authorized_share_increase': ('share_capital', ''),
              'share_capital_increase': ('share_capital', ''), 'reverse_split': ('share_capital', ''),
              'atm': ('atm', ''), 'atm_program': ('atm', ''), 'shelf': ('shelf', ''), 'bankruptcy': ('bankruptcy', ''),
              'going_concern': ('going_concern', ''), 'delisting': ('delisting', ''),
              'delisting_notice': ('delisting', ''), 'auditor_change': ('auditor_change', '')}


BANKRUPTCY_RX = re.compile(r"\b(files?|filing|filed|enters?|entered|seeks?|emerg\w*)\b[^.;]{0,30}\bchapter\s*(11|7)\b|"
                           r"\bchapter\s*(11|7)\s+(bankruptcy|protection|petition|proceedings?|case|filing)|"
                           r"\bfiles? for bankruptcy|bankruptcy protection|voluntary petition|\bitem 1\.03\b", re.I)
GOING_CONCERN_RX = re.compile(r"\bgoing[- ]concern\b", re.I)
GOING_CONCERN_NEG = re.compile(r"\b(remov|alleviat|eliminat|resolv)\w*\b[^.;]{0,40}going[- ]concern|no longer[^.;]{0,30}"
                               r"going[- ]concern", re.I)
DELISTING_RX = re.compile(r"\bdelisting (notice|determination)|\bitem 3\.01\b|\b(to|will) be delisted|"
                          r"\bsuspension and delisting|\bnotice of delisting", re.I)
EXCHANGE_NOTICE = (re.compile(r"\b(nasdaq|nyse)\b", re.I), re.compile(r"\b(notice|letter|notification)\b", re.I),
                   re.compile(r"deficien\w*|non-?compliance|minimum (bid|share) price|delist\w*|listing rule|"
                              r"continued listing", re.I))
COMPLIANCE_RX = re.compile(r"\bregain\w* compliance\b", re.I)
AUDITOR_RX = re.compile(r"\bauditor\b[^.;]{0,20}\b(resign\w*|quits?|dismiss\w*|chang\w*)|\bchange (of|in) (the )?"
                        r"(independent )?(registered public )?(accounting firm|auditors?)|\bdismiss\w*\b[^.;]{0,80}\b"
                        r"(auditors?|independent registered public accounting firm)|\bitem 4\.01\b", re.I)


def distress_flags(text: str) -> list:
    """[flag] of bankruptcy / going concern / delisting notice / auditor change statements in a text."""
    t = str(text or '')
    out = []
    if BANKRUPTCY_RX.search(t):
        out.append('bankruptcy')
    if GOING_CONCERN_RX.search(t) and not GOING_CONCERN_NEG.search(t):
        out.append('going_concern')
    if (DELISTING_RX.search(t) or all(rx.search(t) for rx in EXCHANGE_NOTICE)) and not COMPLIANCE_RX.search(t):
        out.append('delisting')
    if AUDITOR_RX.search(t):
        out.append('auditor_change')
    return out


def headline_flags(title: str) -> list:
    """[(flag, kind)] a headline raises: kind 'annual' / 'quarterly' for late_filing, '' otherwise."""
    t = str(title or '')
    out = []
    if LATE_QUARTERLY_RX.search(t):
        out.append(('late_filing', 'quarterly'))
    elif LATE_ANNUAL_RX.search(t) and (re.search(r'\bNT ?(10-K|20-F)\b', t) or not NEGATIVE_RX.search(t)):
        out.append(('late_filing', 'annual'))
    elif LATE_GENERIC_RX.search(t):
        out.append(('late_filing', 'annual'))           # unknown report: treated as annual (until a 10-K / 20-F)
    if share_hit(t):
        out.append(('share_capital', ''))
    if ATM_RX.search(t):
        out.append(('atm', ''))
    out += [(f, '') for f in distress_flags(t)]
    return out


def text_flags(form: str, text: str) -> list:
    """Flags in a filing's text: a 6-K / 8-K's share capital increase or reverse split, a 424B5's ATM."""
    form = str(form or '').upper()
    out = []
    if form.startswith('424B'):
        if ATM_TEXT_RX.search(text or ''):
            out.append('atm')
    elif form in TEXT_FORMS:
        if share_hit(text or ''):
            out.append('share_capital')
        if ATM_RX.search(text or ''):
            out.append('atm')
        out += [f for f in distress_flags(text or '') if f in ('bankruptcy', 'auditor_change')]
    return out


def _day(v) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def relevant(item: dict, ticker: str, names=()) -> bool:
    """Not a market-wide roundup: a short symbols list, or the title naming the ticker or the company."""
    if item.get('manual'):
        return True                         # an item a person added (the Webull app): never market-wide
    n = item.get('symbols_n')
    if n is None:
        n = len(item.get('symbols') or [])
    if n and n <= MAX_SYMBOLS:
        return True
    title = str(item.get('title') or '')
    if re.search(r'(?<![A-Za-z])' + re.escape(ticker.upper()) + r'(?![A-Za-z])', title):
        return True
    return any(nm and re.search(r'\b' + re.escape(nm) + r'\b', title, re.I) for nm in names)


def company_words(names) -> list:
    """The distinctive first word of each company name ('Wetour Robotics Ltd' -> 'Wetour')."""
    out = []
    for nm in names or ():
        for w in re.findall(r"[A-Za-z][A-Za-z&'-]+", str(nm)):
            if len(w) >= 4 and w.lower() not in ('the', 'corp', 'holdings', 'group', 'international', 'limited',
                                                 'global', 'technologies', 'technology', 'inc.'):
                out.append(w)
                break
    return list(dict.fromkeys(out))


def evaluate(ticker: str, today: datetime.date, headlines=(), filings=(), edgar_ok: bool = False,
             names=()) -> list:
    """[{'flag', 'date', 'what'}] for the ticker on `today` from headlines [{'date', 'title', 'symbols_n'}] and EDGAR
    filings [{'date', 'form', 'flags'}] (only those on or before today count). Pure."""
    words = company_words(names)
    found = {}

    def add(flag, day, what, kind=''):
        prev = found.get(flag)
        rank = (kind == 'annual', day)          # a late annual report outranks a late quarterly one
        if prev is None or rank > (prev.get('kind') == 'annual', prev['date']):
            found[flag] = {'flag': flag, 'date': day, 'what': what[:80], **({'kind': kind} if kind else {})}
    filings = [dict(f, _d=_day(f.get('date'))) for f in filings or ()]
    filings = [f for f in filings if f['_d'] and f['_d'] <= today]
    annual_filed = sorted(f['_d'] for f in filings if str(f.get('form') or '').upper() in ANNUAL_FORMS)

    def late_annual(day, what):
        if (today - day).days > ANNUAL_LOOKBACK_DAYS:
            return
        after = [d for d in annual_filed if d >= day]
        if after and edgar_ok and (today - after[0]).days > ANNUAL_CLEAR_DAYS:
            return                                  # filed, and 30 days have passed
        add('late_filing', day, what + (f", filed {after[0]}" if after else ', not filed yet'), 'annual')
    for f in filings:
        form, d = str(f.get('form') or '').upper(), f['_d']
        age = (today - d).days
        if form in ('NT 10-K', 'NT 20-F', 'NT 10-K/A', 'NT 20-F/A'):
            late_annual(d, form)
        elif form in ('NT 10-Q', 'NT 10-Q/A') and age <= QUARTERLY_DAYS:
            add('late_filing', d, form, 'quarterly')
        if form in SHELF_FORMS and age <= SHELF_DAYS:
            add('shelf', d, form)
        for fl in f.get('flags') or ():
            if fl == 'share_capital' and age <= SHARE_DAYS:
                add(fl, d, f"{form} share capital / reverse split")
            elif fl == 'atm' and age <= ATM_DAYS:
                add(fl, d, f"{form} at the market")
            elif fl in EXTRA_DAYS and age <= EXTRA_DAYS[fl]:
                add(fl, d, f"{form} text: {fl.replace('_', ' ')}")
        for item in f.get('items') or ():
            fl = ITEM_FLAGS.get(str(item).strip())
            if fl and age <= EXTRA_DAYS[fl]:
                add(fl, d, f"{form} item {item}")
    regained = max((_day(h.get('date')) for h in headlines or () if COMPLIANCE_RX.search(str(h.get('title') or ''))
                    and relevant(h, ticker, words) and _day(h.get('date')) and _day(h.get('date')) <= today),
                   default=None)
    for h in headlines or ():
        d = _day(h.get('date'))
        if d is None or d > today or not relevant(h, ticker, words):
            continue
        age = (today - d).days
        title = ' '.join(str(h.get('title') or '').split())
        hits = headline_flags(title)
        cat = CATEGORIES.get(str(h.get('category') or '').lower())
        if cat and cat not in hits:
            hits.append(cat)                        # a labelled item (extra.category) counts directly
        for flag, kind in hits:
            if flag == 'shelf' and age <= SHELF_DAYS:
                add(flag, d, title)
            elif flag == 'late_filing':
                if kind == 'quarterly':
                    if age <= QUARTERLY_DAYS:
                        add(flag, d, title, 'quarterly')
                else:
                    late_annual(d, title)
            elif flag == 'share_capital' and age <= SHARE_DAYS:
                add(flag, d, title)
            elif flag == 'atm' and age <= ATM_DAYS:
                add(flag, d, title)
            elif flag in EXTRA_DAYS and age <= EXTRA_DAYS[flag]:
                add(flag, d, title)
    if 'delisting' in found and regained and regained >= found['delisting']['date']:
        found.pop('delisting')                      # regained compliance since the notice
    return [found[k] for k in FLAGS if k in found]


def reasons(flags: list) -> list:
    return [f"hard: {f['flag']} {f['date']} {f['what']}" for f in flags]


def apply(row: dict, flags: list, unknown: bool = False, points: float = FLAG_POINTS) -> dict:
    """The row with the flags in its toxicity score (+points each, at most 100) and Toxicity_Reasons."""
    try:
        tox = int(float(row.get('Toxicity') or 0))
    except (TypeError, ValueError):
        tox = 0
    why = [w for w in str(row.get('Toxicity_Reasons') or '').split('; ') if w and not w.startswith('hard')]
    why += reasons(flags) + (['hard flags unknown (no source answered)'] if unknown else [])
    base = tox - points * sum(1 for w in str(row.get('Toxicity_Reasons') or '').split('; ') if w.startswith('hard: '))
    return {**row, 'Toxicity': int(min(100, max(0, base) + points * len(flags))), 'Toxicity_Reasons': '; '.join(why),
            'Toxicity_Hard_Flags': [f['flag'] for f in flags]}


def risky_when_unknown(row: dict) -> str:
    """Why an unknown result is a no-buy (sub-$1, non-US), '' to fail open."""
    def num(v):
        try:
            return float(str(v).replace(',', ''))
        except (TypeError, ValueError):
            return None
    price = next((p for p in (num(row.get(k)) for k in ('Buy_Start', 'Price', 'Close', 'Reference_Price'))
                  if p and p > 0), None)
    if price is not None and price < 1:
        return f"price {price:g} under $1"
    country = str(row.get('Country') or '').strip()
    if country and country.lower() not in ('nan', 'none', 'null', '-') and \
            country.upper() not in ('USA', 'US', 'UNITED STATES'):
        return f"non-US ({country})"
    return ''


# ---- the local news database ----

def local_headlines(news_root, ticker: str) -> list:
    """The news database's items for the ticker (db/news/by_symbol/<SYM>.json) as headlines."""
    try:
        name = re.sub(r'[^A-Z0-9.\-^]', '_', ticker.upper())
        doc = json.loads((news_tree(news_root, 'by_symbol') / f"{name}.json").read_text(encoding='utf-8'))
        cats = {}
        for case in sorted((Path(news_root) / 'learn_cases').glob(f"*_{name}.json")):
            try:                            # labelled cases (news/learn_cases): their items' categories
                for x in json.loads(case.read_text(encoding='utf-8')).get('items_added') or []:
                    if isinstance(x, dict) and x.get('id') and x.get('category'):
                        cats[x['id']] = str(x['category'])
            except Exception:               # noqa: BLE001
                continue
        out = []
        for i in doc.get('items') or []:
            if not isinstance(i, dict):
                continue
            extra = dict(i.get('extra')) if isinstance(i.get('extra'), dict) else {}
            if not extra.get('category') and i.get('id') in cats:
                extra['category'] = cats[i['id']]
            manual = bool(extra.get('manual')) or 'manual' in (i.get('apis') or []) or i.get('api') == 'manual'
            out.append({'date': str(i.get('time') or '')[:10], 'time': str(i.get('time') or ''),
                        'title': i.get('title') or '',
                        'symbols_n': i['symbols_n'] if isinstance(i.get('symbols_n'), int) else len(i.get('symbols') or []),
                        'source': 'manual' if manual else 'news_db', 'manual': manual,
                        'category': str(extra.get('category') or '')})
        return out
    except Exception:                       # noqa: BLE001 - no file: no items
        return []


# ---- the fresh pull ----

class SecClient:
    """data.sec.gov submissions and the filings' texts, at most ~8 requests a second, with the osa_news SEC
    User-Agent ($OSA_DATA/news/sec/api_settings.json or OSA_SEC_USER_AGENT)."""
    MIN_GAP = 0.125

    def __init__(self, user_agent: str = '', timeout: float = 4.0):
        self._ua = user_agent
        self.timeout = timeout
        self._lock = threading.Lock()
        self._last = 0.0
        self._ciks = None

    def user_agent(self) -> str:
        if not self._ua:
            try:
                from osa_news import apis
                self._ua = apis.get('sec_filings').user_agent()
            except Exception:               # noqa: BLE001 - none: EDGAR is skipped
                self._ua = ''
        return self._ua

    def get(self, url: str, limit: int | None = None) -> bytes:
        ua = self.user_agent()
        if not ua or '@' not in ua:
            raise OSError('no SEC user agent')
        with self._lock:
            wait = self._last + self.MIN_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        hdrs = {'User-Agent': ua}
        if limit is None:
            hdrs['Accept-Encoding'] = 'gzip'
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = resp.read() if limit is None else resp.read(limit)
            gz = resp.headers.get('Content-Encoding') == 'gzip'
        return gzip.decompress(body) if gz and limit is None else body

    def cik(self, ticker: str, news_root) -> int | None:
        if self._ciks is None:
            try:
                data = json.loads((news_tree(news_root, 'sec') / 'company_tickers.json').read_text(encoding='utf-8'))
                self._ciks = {str(r['ticker']).upper(): int(r['cik_str'])
                              for r in (data.values() if isinstance(data, dict) else data)}
            except Exception:               # noqa: BLE001
                self._ciks = {}
        t = ticker.upper()
        return self._ciks.get(t) or self._ciks.get(t.replace('.', '-'))


def _plain(body: bytes) -> str:
    t = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', body.decode('utf-8', 'replace'), flags=re.S | re.I)
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', t)).split())


def edgar_pull(sec: SecClient, ticker: str, news_root, today: datetime.date, docs: dict, deadline: float) -> dict:
    """{'ok', 'names', 'filings': [{'date', 'form', 'acc', 'flags'}]}: the company's recent filings, with the flags
    of its 6-K / 8-K / 424B texts in the windows (`docs` {acc: flags}, read once each, updated here)."""
    cik = sec.cik(ticker, news_root)
    if not cik:
        return {'ok': True, 'names': [], 'filings': [], 'note': 'not an SEC registrant'}
    data = json.loads(sec.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").decode('utf-8'))
    recent = ((data or {}).get('filings') or {}).get('recent') or {}
    forms = recent.get('form') or []
    names = [data.get('name') or ''] + [f.get('name') or '' for f in data.get('formerNames') or []]
    geo = edgar_geo(data)
    out, reads = [], 0
    for i, form in enumerate(forms):
        form = str(form).upper()
        d = _day((recent.get('filingDate') or [''] * len(forms))[i])
        if d is None or (today - d).days > ANNUAL_LOOKBACK_DAYS:
            continue
        acc = (recent.get('accessionNumber') or [''] * len(forms))[i]
        rec = {'date': d.isoformat(), 'form': form, 'acc': acc}
        items = [x.strip() for x in str((recent.get('items') or [''] * len(forms))[i] or '').split(',') if x.strip()]
        if items:
            rec['items'] = items
        window = ATM_DAYS if form.startswith('424B') else SHARE_DAYS
        if (form in TEXT_FORMS or form.startswith('424B5') or form.startswith('424B3')) and \
                (today - d).days <= window and acc:
            key = f"{DOC_VERSION}:{acc}"
            if key not in docs and reads < MAX_DOCS and time.monotonic() < deadline:
                doc = (recent.get('primaryDocument') or [''] * len(forms))[i]
                try:
                    body = sec.get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}",
                                   limit=DOC_BYTES)
                    docs[key] = text_flags(form, _plain(body))
                except Exception as error:  # noqa: BLE001 - this text is read next pull
                    log.info("%s: %s %s unread (%s)", ticker, form, acc, type(error).__name__)
                reads += 1
            rec['flags'] = docs.get(key, [])
        out.append(rec)
    return {'ok': True, 'names': [n for n in names if n], 'filings': out, 'geo': geo}


def edgar_geo(data: dict) -> dict:
    """The company's EDGAR business / mailing address country and state of incorporation, as list row fields
    (EDGAR_Business_Country, EDGAR_Mail_Country, EDGAR_Inc_State): a code's description when EDGAR gives one
    ('CHINA', 'HONG KONG', 'E9' Cayman Islands), else the code."""
    out = {}
    try:
        addr = (data or {}).get('addresses') or {}
        for kind, key in (('business', 'EDGAR_Business_Country'), ('mailing', 'EDGAR_Mail_Country')):
            a = addr.get(kind) or {}
            v = a.get('stateOrCountryDescription') or a.get('stateOrCountry')
            if a.get('isForeignLocation') in (0, False):
                v = 'US'                    # a US state code ('MO' Missouri) is never a country
            if v:
                out[key] = str(v)
        inc = (data or {}).get('stateOfIncorporationDescription') or (data or {}).get('stateOfIncorporation')
        if inc:
            out['EDGAR_Inc_State'] = str(inc)
    except Exception:                       # noqa: BLE001
        pass
    return out


def headline_pull(name: str, ticker: str, now_utc: datetime.datetime) -> dict:
    from osa_news import apis
    api = apis.get(name)
    why = api.available()
    if why:
        return {'ok': False, 'note': why, 'headlines': []}
    api.settings['timeout_sec'] = 4
    res = api.fetch([ticker], now_utc - datetime.timedelta(days=ATM_DAYS))
    if res.errors and not res.items:
        return {'ok': False, 'note': res.errors[-1][1][:120], 'headlines': []}
    return {'ok': True, 'headlines': [{'date': str(i.get('time') or '')[:10], 'time': str(i.get('time') or ''),
                                       'title': i.get('title') or '',
                                       'symbols_n': len(i.get('symbols') or []), 'source': name}
                                      for i in res.items]}


FUND_SOURCE = 'yahoo_info'
SPLIT_SOURCE = 'alpaca_splits'
DAILY_SOURCE = 'daily'
DATA_SOURCES = (FUND_SOURCE, SPLIT_SOURCE, DAILY_SOURCE)     # facts, not news: never make 'unknown' known


YAHOO_INFO_LIMIT = 30


def yahoo_fundamentals(ticker: str, today=None, reader=None) -> dict:
    """The quote summary as list row fields (EPS (TTM), the last split, the 52 week high, market cap, float, country,
    volume, the 3 month average volume): osa_prod's tox_sources.h yahoo_info, `yahoo_info TICKER` through the market
    reader (get_market_data/alpaca_reader.py: Finviz Elite + Alpaca's corporate actions) first and yfinance the
    backup (free data feeds: the other way round); the required keys the first answer lacks come once from the backup
    (get_market_data/market_reader.py). reader: a fake run_reader (tests)."""
    from . import marketdata  # noqa: F401 - python/ on sys.path
    from get_market_data import market_reader as MR
    if not MR.is_ticker(ticker):
        return yahoo_fundamentals_yf(ticker, today)
    return MR.run(['yahoo_info', ticker], YAHOO_INFO_LIMIT,
                  yfinance=lambda args, limit: yahoo_fundamentals_yf(ticker, today), reader=reader)


def yahoo_fundamentals_yf(ticker: str, today=None) -> dict:
    """Yahoo's quote summary (yfinance .info): EPS (TTM), the last split, the 52 week high, market cap, float,
    country, volume and the 3 month average volume, as list row fields (yahoo_child.py yahoo_fundamentals)."""
    import yfinance as yf
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    info = yf.Ticker(ticker).info or {}
    out = {}
    for k, key in (('marketCap', 'Market_Cap'), ('floatShares', 'Float_Shares'), ('sharesOutstanding', 'Shares_Outstanding'),
                   ('fiftyTwoWeekHigh', 'High_52W'), ('trailingEps', 'EPS_TTM'), ('country', 'Country'),
                   ('regularMarketVolume', 'Volume'), ('averageDailyVolume3Month', 'Avg_Volume_3M'),
                   ('priceToBook', 'Price_To_Book'), ('lastSplitFactor', 'Last_Split_Factor'),
                   ('regularMarketPrice', 'Price_Now')):
        if info.get(k) not in (None, ''):
            out[key] = info[k]
    if info.get('lastSplitDate'):
        try:
            out['Last_Split_Date'] = datetime.datetime.fromtimestamp(int(info['lastSplitDate']),
                                                                     datetime.timezone.utc).date().isoformat()
        except (TypeError, ValueError, OSError):
            pass
    return {'ok': bool(out), 'fund': out, **({} if out else {'note': 'no Yahoo quote summary'})}


_FACTS: dict = {}


def finviz_facts(news_root, ticker: str) -> dict:
    """The Finviz universe tables' facts (osa_news facts.py, no request) as list row fields."""
    try:
        from osa_news.facts import Facts
        data = str(Path(news_root).parent)
        if data not in _FACTS:
            _FACTS[data] = Facts(data)
        f = _FACTS[data].get(ticker) or {}
    except Exception:                       # noqa: BLE001
        return {}
    out = {}
    for k, key in (('market_cap', 'Market_Cap'), ('float_shares', 'Float_Shares'), ('country', 'Country'),
                   ('high52_pct', 'High52_Pct'), ('volume', 'Volume'), ('avg_volume', 'Avg_Volume_3M'),
                   ('shares_outstanding', 'Shares_Outstanding')):
        if f.get(k) not in (None, ''):
            out[key] = f[k]
    return out


def enrich(row: dict, finviz: dict, yahoo: dict) -> dict:
    """The row with the fundamentals it lacks: its own fields first, then Finviz's, then Yahoo's (EPS and the split
    history come from Yahoo only)."""
    out = dict(row or {})

    def missing(k):
        v = out.get(k)
        return v is None or v == '' or (isinstance(v, float) and v != v) or str(v).lower() in ('nan', 'none')
    for src in (finviz or {}, yahoo or {}):
        for k, v in src.items():
            if missing(k):
                out[k] = v
    if not missing('High_52W') and not missing('High52_Pct'):
        out.pop('High52_Pct', None)         # Yahoo's price beats Finviz's distance from the snapshot price
    return out


def _f(v):
    try:
        x = float(str(v).replace(',', ''))
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def features(row: dict) -> dict:
    """Float, today's volume as % of the float, and the 3 month average volume x the float: volatility features,
    never toxicity (design rule 11/02: "3662% ... means it will move")."""
    fl = _f(row.get('Float_Shares')) or _f(row.get('Shares_Float'))
    vol = _f(row.get('Session_Volume')) or _f(row.get('Volume'))
    adv = _f(row.get('Avg_Volume_3M'))
    return {'float': fl, 'volume': vol,
            'turnover_pct': round(100 * vol / fl, 1) if fl and vol else None,
            'adv3m_float_x': round(adv / fl, 2) if fl and adv else None}


def session_only_reasons(row: dict, flags=(), distressed: bool = False, daily_bearish: bool = False,
                         china: str = '') -> list:
    """Why a stock is held for one session only ([] when it is not): EPS (TTM) negative and larger than the price
    (design rule 11/02 WETO -7.43 vs 0.86: "a terrible stock to hold"), a hard flag, the distressed composite, (for a
    long) the MTF check's daily_bearish, or a China small cap (china_small_cap when it is not a hard no-long)."""
    out = []
    if china:
        out.append('china small cap')
    eps = _f(row.get('EPS_TTM'))
    price = _price(row)
    if eps is not None and eps < 0 and price and abs(eps) > price:
        out.append(f"EPS {eps:g} larger than the price {price:g}")
    if flags:
        out.append('hard flags: ' + ', '.join(f['flag'] if isinstance(f, dict) else str(f) for f in flags))
    if distressed:
        out.append('distressed')
    if daily_bearish:
        out.append('daily bearish')
    return out


def session_only_reason(row: dict, flags=()) -> str:
    return '; '.join(session_only_reasons(row, flags))


def _price(row: dict):
    return next((p for p in (_f(row.get(k)) for k in ('Price', 'Close', 'Buy_Start', 'Reference_Price')) if p and p > 0),
                None)


# ---- reverse splits (Alpaca corporate actions), the daily trend (htf_context's split-adjusted daily bars) ----

def alpaca_splits(ticker: str, today) -> dict:
    """The last reverse split in ANNUAL_LOOKBACK_DAYS from Alpaca's corporate actions API (the market data keys)."""
    import urllib.request as ur
    from osa_news import bars as B
    keys = B._keys(None)
    start = (today - datetime.timedelta(days=ANNUAL_LOOKBACK_DAYS)).isoformat()
    doc = B._get('https://data.alpaca.markets/v1/corporate-actions',
                 {'symbols': ticker, 'types': 'reverse_split', 'start': start, 'end': today.isoformat()},
                 keys, 4, ur.urlopen)
    rs = sorted(((doc or {}).get('corporate_actions') or {}).get('reverse_splits') or [],
                key=lambda r: str(r.get('ex_date') or ''))
    if not rs:
        return {'ok': True, 'fund': {}, 'splits': []}
    last = rs[-1]
    return {'ok': True, 'splits': [{'date': r.get('ex_date'), 'factor': f"{r.get('new_rate')}:{r.get('old_rate')}"}
                                   for r in rs],
            'fund': {'Last_Split_Date': str(last.get('ex_date') or '')[:10],
                     'Last_Split_Factor': f"{last.get('new_rate')}:{last.get('old_rate')}"}}


def merge_split(fund: dict, split_result: dict | None) -> dict:
    """Yahoo's fundamentals with Alpaca's last reverse split merged in. Alpaca replaces Yahoo's last split only
    when it returned one and it is at least as recent as Yahoo's (an empty Alpaca answer keeps Yahoo's split:
    CNSY's 2026-04-02 1:25 was lost that way 11/03)."""
    fund = dict(fund or {})
    split_result = split_result or {}
    a = (split_result.get('fund') or {}) if split_result.get('ok') else {}
    a_date = str(a.get('Last_Split_Date') or '').strip()[:10]
    if not a_date:
        return fund
    y_date = str(fund.get('Last_Split_Date') or '').strip()[:10]
    if y_date.lower() in ('nan', 'none'):
        y_date = ''
    if not y_date or a_date >= y_date:                  # ISO dates compare as strings
        fund['Last_Split_Date'] = a_date
        fund['Last_Split_Factor'] = a.get('Last_Split_Factor')
    return fund


def daily_history(ticker: str, today, data_dir) -> dict:
    """The split-adjusted daily bars before today (htf_context.fetch, cached per day), compact."""
    from . import htf_context
    pair = htf_context.fetch([ticker], today.isoformat(), data_dir).get(ticker)
    d = pair[0] if pair else None
    if d is None or d.empty:
        return {'ok': False, 'note': 'no daily bars', 'daily': []}
    d = d[d.index.date < today].tail(260)
    return {'ok': True, 'daily': [[str(i.date()), round(float(r.High), 6), round(float(r.Low), 6),
                                   round(float(r.Close), 6)] for i, r in d.iterrows()]}


def daily_fully_bearish(daily: list, price) -> dict:
    """Fully bearish on the daily: the price under the daily EMA20, SMA50 and SMA200 (each when there are enough
    bars; at least the EMA20 and SMA50) with the daily Parabolic SAR over the price. {} when unknown."""
    try:
        import pandas as pd
        if not daily or not price or len(daily) < 50:
            return {}
        df = pd.DataFrame(daily, columns=['d', 'High', 'Low', 'Close'])
        c = df['Close']
        ema20 = float(c.ewm(span=20, adjust=False).mean().iloc[-1])
        sma50 = float(c.tail(50).mean())
        sma200 = float(c.tail(200).mean()) if len(c) >= 200 else None
        from .htf_context import _psar
        sar, _ = _psar(df)
        if sar is None:
            return {}
        sar = float(sar)
        bear = price < ema20 and price < sma50 and (sma200 is None or price < sma200) and sar > price
        return {'bearish': bool(bear), 'ema20': round(ema20, 4), 'sma50': round(sma50, 4),
                'sma200': None if sma200 is None else round(sma200, 4), 'sar': round(sar, 4)}
    except Exception:                       # noqa: BLE001
        return {}


# ---- distressed (design rule 11/02: "the daily chart clearly shows they are heading for bankruptcy") ----

DISTRESSED_MIN = 3


def distressed(row: dict, flags: list, bearish: bool | None, today=None) -> dict:
    """{fired, components}: 3+ of (1) price under 5 % of the 52 week high or a reverse split in 12 months, (2) an EPS
    loss larger than the price, (3) a late annual report, (4) market cap under $5M, (5) a share capital increase / ATM,
    (6) fully bearish on the daily."""
    from . import toxicity as tox_mod
    comps = []
    price = _price(row)
    hi = tox_mod._high52(row, price) if price else None
    split, _ = tox_mod.reverse_split(row, today)
    if (hi and price and price < 0.05 * hi) or (split and split != '?'):
        comps.append('collapse_or_reverse_split')
    eps = _f(row.get('EPS_TTM'))
    if eps is not None and eps < 0 and price and abs(eps) > price:
        comps.append('eps_loss_over_price')
    names = {f['flag'] if isinstance(f, dict) else f for f in flags or ()}
    if any(isinstance(f, dict) and f['flag'] == 'late_filing' and f.get('kind') != 'quarterly' for f in flags or ()):
        comps.append('late_annual_report')
    cap = _f(row.get('Market_Cap'))
    if cap is not None and 0 < (cap * 1e6 if cap < 1e5 else cap) < 5e6:
        comps.append('market_cap_under_5m')
    if names & {'share_capital', 'atm'}:
        comps.append('share_increase_or_atm')
    if bearish:
        comps.append('daily_fully_bearish')
    return {'fired': len(comps) >= DISTRESSED_MIN, 'components': comps}


def shorts_watch(data_root, ticker: str, day, components: list, price, kind: str = 'distressed', **extra) -> None:
    """Appends a ticker to the shorts core's watch list ($OSA_DATA/shorts/watch.jsonl), once a day and kind:
    'distressed', or 'bankruptcy_filing_day' (a first_spike_short candidate plus the post-spike lock) with
    halt_risk (a halt today) and borrow (HTB / shortable when known)."""
    try:
        path = Path(data_root) / 'shorts' / 'watch.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        key = f'"day": "{day}", "symbol": "{ticker}", "kind": "{kind}"'
        if path.exists() and key in path.read_text(encoding='utf-8'):
            return
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps({'day': str(day), 'symbol': ticker, 'kind': kind, 'components': components,
                                 'price': price, **extra, 'source': 'tox_flags',
                                 'time': time.strftime('%Y-%m-%dT%H:%M:%S')}, default=str) + '\n')
    except OSError as error:
        log.info("shorts watch: %s", error)


def halt_today(news_root, ticker: str, day) -> bool:
    """A trading halt of the ticker today in the news database (nasdaq_halts items, kind 'halt')."""
    try:
        name = re.sub(r'[^A-Z0-9.\-^]', '_', ticker.upper())
        doc = json.loads((news_tree(news_root, 'by_symbol') / f"{name}.json").read_text(encoding='utf-8'))
        return any(isinstance(i, dict) and i.get('kind') == 'halt' and str(i.get('time') or '')[:10] == str(day)
                   for i in doc.get('items') or [])
    except Exception:                       # noqa: BLE001
        return False


# ---- the post-spike lock (design rule 11/02: "after that no long or short") ----

SPIKE_PCT = 25.0
SPIKE_VOLUME_X = 5.0


def first_spike(bars, prev_close=None, adv=None):
    """The time of the session's first spike in 1 minute bars (Open / High / Low / Close / Volume, an ET index):
    a bar whose high is SPIKE_PCT % over the session's first open or the prior close, on SPIKE_VOLUME_X x the average
    volume of the bars before it (the 3 month average a minute when there are under 5). None when none."""
    try:
        if bars is None or len(bars) == 0:
            return None
        o = float(bars['Open'].iloc[0])
        refs = [r for r in (o, _f(prev_close)) if r and r > 0]
        if not refs:
            return None
        per_min = (float(adv) / 390) if adv else None
        vols = bars['Volume'].astype(float).tolist()
        highs = bars['High'].astype(float).tolist()
        for i, (hi, v) in enumerate(zip(highs, vols)):
            if not any(hi >= r * (1 + SPIKE_PCT / 100) for r in refs):
                continue
            prior = [x for x in vols[max(0, i - 30):i] if x > 0]
            base = sum(prior) / len(prior) if len(prior) >= 5 else per_min
            if base and v >= SPIKE_VOLUME_X * base:
                return bars.index[i]
        return None
    except Exception:                       # noqa: BLE001
        return None


class Checker:
    """The per-ticker pull with its cache and thread pool; one a process (shared by every trader in it)."""

    def __init__(self, news_root, sources=None, sec: SecClient | None = None, wait: float = WAIT_SEC,
                 cache_sec: float = CACHE_SEC, clock=time.time):
        self.root = Path(news_root)
        self.cache_dir = news_tree(self.root, 'tox_flags')     # db/news/tox_flags, news/tox_flags before the migration
        self.wait, self.cache_sec, self.clock = wait, cache_sec, clock
        self.sec = sec or SecClient()
        self._docs = None
        self._lock = threading.Lock()
        self._pending: dict = {}
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='tox')
        # {name: fn(ticker, today) -> {'ok', ...}}
        self.sources = sources if sources is not None else self.default_sources()

    def default_sources(self) -> dict:
        def edgar(ticker, today):
            docs = self.docs()
            out = edgar_pull(self.sec, ticker, self.root, today, docs, time.monotonic() + 10)
            self.save_docs()
            return out
        out = {'edgar': edgar, FUND_SOURCE: yahoo_fundamentals, SPLIT_SOURCE: alpaca_splits,
               DAILY_SOURCE: lambda t, today: daily_history(t, today, self.root.parent)}
        for name in HEADLINE_APIS:
            out[name] = (lambda t, today, n=name: headline_pull(n, t, datetime.datetime.now(datetime.timezone.utc)))
        return out

    # docs: {accession: flags}, kept for good
    def docs(self) -> dict:
        with self._lock:
            if self._docs is None:
                try:
                    self._docs = json.loads((self.cache_dir / 'docs.json').read_text(encoding='utf-8'))
                except Exception:           # noqa: BLE001
                    self._docs = {}
            return self._docs

    def save_docs(self) -> None:
        with self._lock:
            self._write(self.cache_dir / 'docs.json', self._docs or {})

    def _write(self, path: Path, doc) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(doc), encoding='utf-8')
            os.replace(tmp, path)
        except OSError as error:
            log.info("tox flags cache %s: %s", path, error)

    def _cache_file(self, ticker: str) -> Path:
        return self.cache_dir / f"{re.sub(r'[^A-Z0-9.^-]', '_', ticker.upper())}.json"

    def _cached(self, ticker: str) -> dict:
        try:
            return json.loads(self._cache_file(ticker).read_text(encoding='utf-8'))
        except Exception:                   # noqa: BLE001
            return {}

    def _store(self, ticker: str, name: str, result: dict) -> None:
        with self._lock:
            doc = self._cached(ticker)
            doc[name] = {**result, 'time': self.clock()}
            self._write(self._cache_file(ticker), doc)

    def _run(self, ticker: str, name: str, today: datetime.date) -> dict:
        try:
            result = self.sources[name](ticker, today)
        except Exception as error:          # noqa: BLE001 - fail open: 'na' for this source
            result = {'ok': False, 'note': f"{type(error).__name__}: {str(error)[:100]}"}
        self._store(ticker, name, result)
        return result

    def check(self, ticker: str, today: datetime.date) -> dict:
        """{'flags', 'unknown', 'answered': [sources], 'failed': {source: why}, 'names'} for the ticker on `today`:
        the cached results under cache_sec, the rest pulled (waiting at most `wait` seconds)."""
        try:
            return self._check(ticker.upper(), today)
        except Exception as error:          # noqa: BLE001 - never stops a trade decision by itself
            log.warning("%s: hard flags failed (%s)", ticker, error)
            return {'flags': [], 'unknown': True, 'answered': [], 'failed': {'all': str(error)[:100]}, 'names': []}

    def _check(self, ticker: str, today: datetime.date) -> dict:
        cached = self._cached(ticker)
        now = self.clock()
        results, futures = {}, {}
        for name in self.sources:
            c = cached.get(name)
            if c and now - float(c.get('time') or 0) < self.cache_sec:
                results[name] = c
                continue
            with self._lock:
                fut = self._pending.get((ticker, name))
                if fut is None or fut.done():
                    fut = self._pool.submit(self._run, ticker, name, today)
                    self._pending[(ticker, name)] = fut
            futures[name] = fut
        if futures:
            concurrent.futures.wait(list(futures.values()), timeout=self.wait)
        for name, fut in futures.items():
            if fut.done():
                try:
                    results[name] = fut.result()
                except Exception as error:  # noqa: BLE001
                    results[name] = {'ok': False, 'note': str(error)[:100]}
            elif cached.get(name, {}).get('ok'):
                results[name] = cached[name]        # an older answer beats none
        fund = dict((results.get(FUND_SOURCE) or {}).get('fund') or {})
        fund = merge_split(fund, results.get(SPLIT_SOURCE))
        daily = (results.get(DAILY_SOURCE) or {}).get('daily') or []
        answered = [n for n, r in results.items() if r.get('ok') and n not in DATA_SOURCES]
        failed = {n: (results.get(n) or {}).get('note') or 'no answer in time'
                  for n in self.sources if n not in answered and n not in DATA_SOURCES}
        headlines = local_headlines(self.root, ticker)
        for n in answered:
            headlines += results[n].get('headlines') or []
        ed = results.get('edgar') or {}
        flags = evaluate(ticker, today, headlines, ed.get('filings') or [], edgar_ok=bool(ed.get('ok')),
                         names=ed.get('names') or [])
        words = company_words(ed.get('names') or [])
        return {'flags': flags, 'unknown': not answered, 'answered': answered, 'failed': failed,
                'names': ed.get('names') or [], 'fund': fund, 'daily': daily, 'geo': dict(ed.get('geo') or {}),
                'headlines': [x for x in headlines if relevant(x, ticker, words)]}


_CHECKERS: dict = {}


def checker(news_root) -> Checker:
    """The process's checker for a news root."""
    key = str(news_root)
    if key not in _CHECKERS:
        _CHECKERS[key] = Checker(news_root)
    return _CHECKERS[key]


def _data_root() -> Path:
    """$OSA_DATA of the main data root (a dev core shares production's news database)."""
    return Path(os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA') or os.environ.get('OSAdata')
                or Path.home() / 'osa_data').expanduser()


def _utc(v) -> datetime.datetime | None:
    """An item time ('2026-10-15T12:00:00Z', ISO with an offset) or a naive US Eastern datetime, as UTC."""
    try:
        if isinstance(v, datetime.datetime):
            d = v
        else:
            d = datetime.datetime.fromisoformat(str(v).strip().replace('Z', '+00:00'))
        if d.tzinfo is None:
            from zoneinfo import ZoneInfo
            d = d.replace(tzinfo=ZoneInfo('America/New_York'))
        return d.astimezone(datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def pre_buy_toxicity(ticker: str, row: dict, now, news_root=None, chk: 'Checker | None' = None,
                     threshold: float | None = None, night: bool = False, points: dict | None = None,
                     daily_bearish: bool | None = None, bars=None, long: bool = True,
                     borrow_fn=None, china_no_long: bool = False) -> tuple[str, dict]:
    """The shared pre-buy check, step 1: (reason - non-empty means no buy, info). `now` is the trader's clock (naive
    US Eastern, or aware). info: headlines [{time, source, title}] (the ticker's own, newest first), fresh_headline_24h,
    flags [names], flag_details [{flag, date, what}], unknown, sources_ok, sources_failed {source: why},
    toxicity, toxicity_reasons, row (the row with the fundamentals and the flags in its score), float, turnover_pct,
    adv3m_float_x (volatility features, never toxicity), session_only + session_only_reason (EPS (TTM) < 0 and larger
    than the price, or a hard flag: never held past the session), fundamentals. threshold: a score at or over it is a
    no-buy too. night: a session_only stock is not bought (no carry). points: the weights (toxicity.points_from).
    HARD (a non-empty reason by themselves): hard_flags [names] - late annual / quarterly report, share capital
    increase or reverse split, ATM, shelf. SOFT: tox_components {name: points} and tox_score (their sum, 0-100;
    'unknown' is one of them for a sub-$1 / non-US stock no source answered for) - a no-buy only through `threshold`
    (the veto mode, toxicity_no_buy). session_only (session_only_reasons) is an exit rule (flat by the session end),
    and overnight a no-buy. distressed {fired, components}: 3+ of 6 (distressed()); fired = session_only, the shorts
    watch list. daily_bearish: the MTF check's (else computed from the split-adjusted daily bars). bars: today's 1
    minute bars (else the shared bar cache): a distressed or hard-flagged ticker past its first spike of the session
    is locked for the day, long and short (hard flag 'distressed_post_spike_lock'). china_small_cap (toxicity.py:
    China / Hong Kong / Macau by Finviz / Yahoo Country or the EDGAR address, market cap under $300M) is
    info['china_small_cap'] and +tox_points_china_small_cap (40) on the score; china_no_long: a hard no-long (hard
    flag 'china_small_cap'); otherwise session_only (flat by the session end, never a night buy) at size_factor 0.5.
    Positive EPS / fundamentals never lower any of it. Never raises: fails open."""
    info = {'headlines': [], 'fresh_headline_24h': False, 'flags': [], 'flag_details': [], 'unknown': True,
            'sources_ok': [], 'sources_failed': {}, 'float': None, 'turnover_pct': None, 'adv3m_float_x': None,
            'session_only': False, 'session_only_reason': '', 'session_only_reasons': [], 'fundamentals': {},
            'hard_flags': [], 'distressed': {'fired': False, 'components': []}, 'daily': {}, 'spike_at': None,
            'borrow': None, 'china_small_cap': '', 'size_factor': 1.0,
            'tox_components': {}, 'tox_score': 0,
            'toxicity': (row or {}).get('Toxicity'),
            'toxicity_reasons': (row or {}).get('Toxicity_Reasons') or '', 'row': dict(row or {})}
    try:
        ticker = str(ticker).upper()
        root = Path(news_root) if news_root is not None else _data_root() / 'news'
        now_utc = _utc(now) or datetime.datetime.now(datetime.timezone.utc)
        today = (now.date() if isinstance(now, datetime.datetime) else now_utc.date())
        res = (chk or checker(root)).check(ticker, today)
        fin = finviz_facts(root, ticker)
        full = enrich(row or {}, fin, res.get('fund') or {})
        full = enrich(full, res.get('geo') or {}, {})          # the EDGAR addresses (China small caps)
        from . import toxicity as tox_mod
        pts = {**tox_mod.DEFAULT_POINTS, **(points or {})}
        text = ' '.join(str(full.get(k) or '') for k in ('Latest_News',))
        comps = tox_mod.components(full, text, today, pts)
        risky = risky_when_unknown(full) if res['unknown'] else ''
        if risky and pts['unknown']:
            comps.append(('unknown', pts['unknown'], f"no news / EDGAR answer in {WAIT_SEC:g} s ({risky})"))
        soft = {}
        for name, p, _ in comps:
            soft[name] = soft.get(name, 0) + p
        score = int(max(0, min(100, sum(soft.values()))))
        full = {**full, 'Toxicity': score, 'Toxicity_Reasons': '; '.join(w for _, _, w in comps)}
        out = apply(full, res['flags'], unknown=res['unknown'], points=pts['hard_flag'])
        price = _price(out)
        dctx = daily_fully_bearish(res.get('daily') or [], price)
        bear = daily_bearish_in = daily_bearish if daily_bearish is not None else dctx.get('bearish')
        dis = distressed(out, res['flags'], bear, today)
        hard = [f['flag'] for f in res['flags']]
        spike = None
        if dis['fired'] or hard:
            if bars is None:
                try:
                    from . import bar_cache
                    bars = bar_cache.frame(root.parent, ticker, now, max_age_s=1e9)
                except Exception:           # noqa: BLE001
                    bars = None
            prev = (res.get('daily') or [[None, None, None, None]])[-1][3] if res.get('daily') else None
            spike = first_spike(bars, out.get('Prev_Close') or prev, out.get('Avg_Volume_3M'))
            if spike is not None:
                st = _utc(spike.to_pydatetime() if hasattr(spike, 'to_pydatetime') else spike)
                if st is not None and st <= now_utc:
                    hard.append('distressed_post_spike_lock')
                else:
                    spike = None
        borrow = None
        if dis['fired'] or any(f['flag'] == 'bankruptcy' for f in res['flags']):
            try:
                borrow = (borrow_fn(ticker) or None) if borrow_fn else None
            except Exception:               # noqa: BLE001
                borrow = None
        if dis['fired']:
            shorts_watch(root.parent, ticker, today, dis['components'], price, borrow=borrow)
        if any(f['flag'] == 'bankruptcy' and f['date'] == today for f in res['flags']):
            shorts_watch(root.parent, ticker, today, ['bankruptcy'], price, kind='bankruptcy_filing_day',
                         halt_risk=halt_today(root, ticker, today), borrow=borrow,
                         design='first_spike_short + post-spike lock')
        china = tox_mod.china_small_cap(out)
        if china and china_no_long:
            hard.append('china_small_cap')
        sos = session_only_reasons(out, res['flags'], dis['fired'], bool(daily_bearish_in) and long,
                                   china=china if not china_no_long else '')
        so = '; '.join(sos)
        out['Session_Only'] = so
        heads = []
        for x in res.get('headlines') or []:
            t = _utc(x.get('time') or x.get('date'))
            if t is not None and t <= now_utc + datetime.timedelta(minutes=5):
                heads.append((t, {'time': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'source': x.get('source') or '',
                                  'title': ' '.join(str(x.get('title') or '').split())}))
        heads.sort(key=lambda p: p[0], reverse=True)
        seen, uniq = set(), []
        for t, x in heads:
            key = x['title'].lower()
            if key not in seen:
                seen.add(key)
                uniq.append((t, x))
        info.update(headlines=[x for _, x in uniq],
                    fresh_headline_24h=any(now_utc - t <= datetime.timedelta(hours=24) for t, _ in uniq),
                    flags=[f['flag'] for f in res['flags']],
                    flag_details=[{**f, 'date': str(f['date'])} for f in res['flags']],
                    unknown=bool(res['unknown']), sources_ok=list(res.get('answered') or []),
                    sources_failed=dict(res.get('failed') or {}), toxicity=out.get('Toxicity'),
                    toxicity_reasons=out.get('Toxicity_Reasons') or '', row=out, session_only=bool(so),
                    session_only_reason=so, fundamentals={**fin, **(res.get('fund') or {})},
                    hard_flags=hard, tox_components=soft, tox_score=score, session_only_reasons=sos,
                    distressed=dis, daily={**dctx, **({'bearish_from_mtf': daily_bearish} if daily_bearish is not None
                                                      else {})},
                    spike_at=None if spike is None else str(spike), borrow=borrow, china_small_cap=china,
                    size_factor=0.5 if china and not china_no_long else 1.0, **features(out))
        if 'distressed_post_spike_lock' in hard:
            return f"distressed_post_spike_lock (spike at {spike}: no long or short for the rest of the day)", info
        if china and china_no_long:
            return f"china_small_cap: {china} (no long; toxicity {out['Toxicity']})", info
        if res['flags']:
            return f"toxicity {out['Toxicity']} hard flags: " + '; '.join(
                f"{f['flag']} {f['date']} {f['what']}" for f in res['flags']), info
        if threshold is not None and float(out.get('Toxicity') or 0) >= float(threshold):
            return f"toxicity {out['Toxicity']} at or over {float(threshold):g} ({out.get('Toxicity_Reasons')})", info
        if night and so:
            return f"session only ({so}): never bought overnight", info
        return '', info
    except Exception as error:              # noqa: BLE001 - fail open
        log.warning("%s: pre-buy toxicity failed (%s)", ticker, error)
        return '', info


def gate(row: dict, ticker: str, now, news_root, chk: Checker | None = None, threshold: float | None = None,
         night: bool = False, points: dict | None = None, **kw) -> tuple[dict, str]:
    """(the row with the fundamentals and flags in its toxicity, why it is not bought or ''): pre_buy_toxicity for a
    trader."""
    why, info = pre_buy_toxicity(ticker, row, now, news_root, chk, threshold=threshold, night=night, points=points,
                                 **kw)
    return info['row'], why
