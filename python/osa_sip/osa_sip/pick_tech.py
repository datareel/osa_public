# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The technical ratings next to the news, for the Python windows (design rule 2026-11-01: "the technical ratings must also
appear in the GUIs, alongside the news"). No Tk here: the windows (picks_gui.py, manual_gui.py) and the tests use it.

For each pick of the SIP lists (pre-market, day, after hours, overnight and the day trade top 10):
  - each technical check's state (Tech_Checks, techcheck.CHECKS)
  - its technical points against its news points (Tech_Points, News_Points)
  - the gate's verdict: listed / traded (Tech_Pass), or refused and why (Tech_Refusal)
  - the SIP trader's latest technical refusal of the ticker, from its ledgers
  - its headlines and links: the row's own news columns, and the news database's latest items when there is one

The rows come from the lists' full copies (storage.full_path: var/internal/..., the overnight list's
var/osa_sip/night/sip_daytrade_top10_night_full.csv); an install from before the copies reads the public files.
A file from before the gate (no Tech_* columns) shows "no technical check recorded".

Users without news keys or a news database still see the technical side, with NEWS_NOT_CONFIGURED.
"""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path

from . import storage
from .news_paths import news_tree_of_data
from .techcheck import CHECKS

NEWS_NOT_CONFIGURED = ('News not configured - see docs/automation/osa_news_manager.md '
                       '(the desktop apps need your own news keys)')
NEWS_DOCS = ('docs/automation/osa_technical_gate.md ("The whole picture is in the desktop apps")',
             'docs/automation/osa_news_manager.md')
NO_TECH = 'no technical check recorded'
TECH_REFUSAL = ('technical check', 'insufficient technical data')

REPORTS = Path('screeners') / 'sip' / 'reports'
# (list name, public file under $OSA_DATA): the full copy of each is read (full_path)
LISTS = (('pre-market', REPORTS / 'sip_daytrade_top10_pre.csv'),
         ('day', REPORTS / 'sip_daytrade_top10_regular.csv'),
         ('after hours', REPORTS / 'sip_daytrade_top10_post.csv'),
         ('overnight', REPORTS / 'sip_daytrade_top10_night.csv'),
         ('day trade top 10', REPORTS / 'sip_daytrade_top10.csv'))
NIGHT_FULL = Path('var') / 'osa_sip' / 'night' / 'sip_daytrade_top10_night_full.csv'
NIGHT_FULL_OLD = Path('proc') / 'osa_sip' / 'night' / 'sip_daytrade_top10_night_full.csv'  # before 2026-11-02n
CHECK_NAMES = {'vwap': 'above VWAP', 'hold': 'holds the gains', 'rvol': 'relative volume',
               'higher_lows': 'higher lows', 'extension': 'not overextended', 'rsi': 'RSI not overbought',
               'trend': 'daily trend'}
HEADLINE_COLUMNS = ('News_Hot_Title', 'Latest_News', 'Latest_Catalyst', 'News_Title', 'Headline')
LINK_RE = re.compile(r'https?://[^\s;,)]+')


# ---- is news set up on this install ----
def news_keys_file() -> Path:
    """The news keys' home: the encrypted secrets store (12/10/2026: no plaintext key file; only whether it is there)."""
    return Path(os.environ.get('DRSECRETS_DIR') or Path.home() / '.drsecrets') / 'drtrade_secrets.ehd'


def news_store_dir(data_dir) -> Path:
    return news_tree_of_data(data_dir, 'store')        # db/news/store, news/store before the migration


def news_configured(data_dir) -> bool:
    """True when this install has news keys or a news database; only whether the files are there (never read)."""
    return news_keys_file().is_file() or news_store_dir(data_dir).is_dir()


# ---- the picks ----
def list_file(data_dir, name: str, public: Path) -> Path:
    """The file to read for a list: its full copy when there is one, else the public file."""
    data_dir = Path(data_dir)
    if name == 'overnight':
        from .var_paths import sip_night       # var/osa_sip/night, proc/osa_sip/night until the migration copied it
        full = sip_night(data_dir) / NIGHT_FULL.name
        if full.exists():
            return full
    return storage.full_path(data_dir / public)


def read_rows(path: Path) -> list[dict]:
    try:
        with open(path, newline='', encoding='utf-8') as handle:
            return [dict(r) for r in csv.DictReader(handle) if (r.get('Ticker') or '').strip()]
    except (OSError, csv.Error, UnicodeDecodeError):
        return []


def picks(data_dir) -> list[dict]:
    """Every list's rows, each with _List (the list's name) and _File (the file read), in LISTS order."""
    out = []
    for name, public in LISTS:
        path = list_file(data_dir, name, public)
        for r in read_rows(path):
            r['Ticker'] = r['Ticker'].strip().upper()
            r['_List'], r['_File'] = name, str(path)
            out.append(r)
    return out


def rows_for(rows: list[dict], ticker: str) -> list[dict]:
    ticker = (ticker or '').strip().upper()
    return [r for r in rows if r.get('Ticker') == ticker]


# ---- one row's technical side ----
def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _bool(v):
    s = str(v).strip().lower()
    if s in ('true', '1', 'yes', 'pass'):
        return True
    if s in ('false', '0', 'no', 'fail'):
        return False
    return None


def checks(text) -> dict:
    """'vwap=pass;hold=na;...' -> {check: state}, in CHECKS order (a check the text lacks is left out)."""
    found = {}
    for part in str(text or '').split(';'):
        name, _, state = part.strip().partition('=')
        if name in CHECKS and state in ('pass', 'fail', 'na'):
            found[name] = state
    return {c: found[c] for c in CHECKS if c in found}


def tech(row: dict) -> dict:
    """The row's technical side: recorded (False for a file from before the gate), checks, passed, passed_text,
    reasons, refusal, verdict (one line), tech_points, news_points."""
    states = checks(row.get('Tech_Checks'))
    passed = _bool(row.get('Tech_Pass'))
    recorded = bool(states) or passed is not None
    out = {'recorded': recorded, 'checks': states, 'passed': passed,
           'passed_text': str(row.get('Tech_Passed') or '').strip(), 'reasons': str(row.get('Tech_Reasons') or '').strip(),
           'refusal': str(row.get('Tech_Refusal') or '').strip(), 'tech_points': _num(row.get('Tech_Points')),
           'news_points': _num(row.get('News_Points'))}
    if not recorded:
        out['verdict'] = NO_TECH
    elif passed:
        out['verdict'] = 'passed: listed and tradable' + (f" ({out['passed_text']} checks)" if out['passed_text'] else '')
    else:
        out['verdict'] = 'refused: ' + (out['refusal'] or 'technical check failed')
    return out


def points_text(t: dict) -> str:
    def p(v):
        return 'n/a' if v is None else f"{v:g}"
    return f"technical {p(t['tech_points'])} vs news {p(t['news_points'])}"


def checks_text(t: dict) -> str:
    return '  '.join(f"{c} {s}" for c, s in t['checks'].items()) if t['checks'] else NO_TECH


# ---- the trader's refusals ----
def is_technical(reason: str) -> bool:
    return str(reason or '').strip().lower().startswith(TECH_REFUSAL)


def ledger_files(data_dir, days: int = 5) -> list[Path]:
    """The SIP trader's latest day and night ledgers of every broker and mode (trading/<api>/<mode>/[night/]*.jsonl),
    the newest `days` of each folder."""
    root = Path(data_dir) / 'trading'
    out = []
    if not root.is_dir():
        return out
    for api in sorted(p for p in root.iterdir() if p.is_dir()):
        for mode in sorted(p for p in api.iterdir() if p.is_dir()):
            for folder in (mode, mode / 'night'):
                files = sorted(folder.glob('????-??-??.jsonl')) if folder.is_dir() else []
                out += files[-days:]
    return out


def latest_refusal(data_dir, ticker: str, days: int = 5) -> dict | None:
    """The latest technical 'refused' ledger line for the ticker ({time, reason, mode, api, night}), or None."""
    ticker = (ticker or '').strip().upper()
    if not ticker:
        return None
    best = None
    for path in ledger_files(data_dir, days):
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            if '"refused"' not in line or ticker not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('event') != 'refused' or str(r.get('ticker', '')).upper() != ticker or not is_technical(r.get('reason')):
                continue
            night = path.parent.name == 'night'
            mode_dir = path.parent.parent if night else path.parent
            hit = {'time': str(r.get('time', '')), 'reason': str(r.get('reason')), 'mode': mode_dir.name,
                   'api': mode_dir.parent.name, 'night': night}
            if best is None or hit['time'] >= best['time']:
                best = hit
    return best


# ---- headlines and links ----
def row_headlines(row: dict) -> list[tuple[str, str]]:
    """(text, link) of the row's own news columns (link '' when the row has none)."""
    out, seen = [], set()
    url = str(row.get('News_URL') or '').strip()
    for col in HEADLINE_COLUMNS:
        text = str(row.get(col) or '').strip()
        if not text or text.lower() == 'nan' or text in seen:
            continue
        seen.add(text)
        m = LINK_RE.search(text)
        out.append((text, m.group(0) if m else (url if col == 'News_Hot_Title' else '')))
    if url and not any(link == url for _, link in out):
        out.append((url, url))
    return out


def store_headlines(data_dir, ticker: str, limit: int = 5) -> list[dict]:
    """The news database's latest items for the ticker (db/news/by_symbol/<SYM>.json): time, title, url, publisher,
    rating. [] without a database."""
    safe = re.sub(r'[^A-Z0-9.\-^]', '_', (ticker or '').upper())
    path = news_tree_of_data(data_dir, 'by_symbol') / f"{safe}.json"
    try:
        items = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    return [{k: str(i.get(k) or '') for k in ('time', 'title', 'url', 'publisher', 'rating')}
            for i in items[:limit] if isinstance(i, dict) and i.get('title')]


# ---- the whole panel as text parts ([(text, tag)], settings_gui.fill) ----
def describe(row: dict | None, refusal: dict | None, news_ok: bool, store_items=(), ticker: str = '') -> list:
    """The text of the technical and news panel for one pick. Tags: h, b, dim, warn, err, ok, link."""
    parts = []
    ticker = (row or {}).get('Ticker') or ticker
    if not news_ok:
        parts.append((NEWS_NOT_CONFIGURED + '\n', 'warn'))
    if not ticker:
        return parts + [('Pick a row or enter a ticker to see its technical check and news.\n', 'dim')]
    if row is None:
        parts.append((f"{ticker}\n", 'h'))
        parts.append(('not on any SIP list now: ' + NO_TECH + '\n', 'dim'))
    else:
        t = tech(row)
        parts.append((f"{ticker}  ({row.get('_List', '')}"
                      + (f", rank {row.get('DT_Rank')}" if row.get('DT_Rank') else '') + ')\n', 'h'))
        parts.append(('Technical check\n', 'b'))
        if not t['recorded']:
            parts.append(('  ' + NO_TECH + ' (a list from before the technical gate)\n', 'dim'))
        else:
            for c, state in t['checks'].items():
                tag = {'pass': 'ok', 'fail': 'err'}.get(state, 'dim')
                parts.append((f"  {c:<12} {state:<5} {CHECK_NAMES.get(c, '')}\n", tag))
            if t['reasons']:
                parts.append((f"  {t['reasons']}\n", 'dim'))
        parts.append(('Points\n', 'b'))
        parts.append((f"  {points_text(t)}\n", None))
        parts.append(('Gate verdict\n', 'b'))
        parts.append((f"  {t['verdict']}\n", 'ok' if t['passed'] else ('err' if t['recorded'] else 'dim')))
    parts.append(("SIP trader's latest technical refusal\n", 'b'))
    if refusal:
        where = f"{refusal['api']} {refusal['mode']}" + (' overnight' if refusal['night'] else '')
        parts.append((f"  {refusal['time'].replace('T', ' ')[:16]}  {where}: {refusal['reason']}\n", 'err'))
    else:
        parts.append(('  none in the latest ledgers\n', 'dim'))
    parts.append(('Headlines\n', 'b'))
    lines = row_headlines(row) if row else []
    for text, link in lines:
        parts.append((f"  {text}\n", None))
        if link and link != text:
            parts.append(('    ', None))
            parts.append((link, 'link'))
            parts.append(('\n', None))
    for i in store_items or ():
        parts.append((f"  {i['time'][:16].replace('T', ' ')}  {i['title']}"
                      + (f"  [{i['rating']}]" if i['rating'] else '') + (f"  {i['publisher']}" if i['publisher'] else '')
                      + '\n', None))
        if i['url']:
            parts.append(('    ', None))
            parts.append((i['url'], 'link'))
            parts.append(('\n', None))
    if not lines and not store_items:
        parts.append(('  ' + ('no headlines for this pick' if news_ok else 'none: ' + NEWS_DOCS[1] + ' sets up the news')
                      + '\n', 'dim'))
    return parts
