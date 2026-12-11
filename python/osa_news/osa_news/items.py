# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news item, the same from every API:

  id          hash of the normalized title and the item's US Eastern day (the same headline from several
              APIs is one item)
  symbols     tickers it is about (upper case)
  time        when it was published, UTC, 'YYYY-MM-DDTHH:MM:SSZ'
  title, summary, url
  publisher   who published it (Reuters, Business Wire, SEC EDGAR ...); publishers = every one seen
  api         the API that read it first; apis = every API that returned it
  kind        news | filing | press_release | analyst | halt
  tags        catalyst tags (TAGS: the SIP catalyst tags plus Offering, 13D, Halt)
  rating      one of six (rating.py: explode, up_lot, up_little, down_little, down_lot, dumped), with
              rating_rule (why) and rating_conf (0-1)
  fetched     when it was first read (UTC)
"""

from __future__ import annotations

import datetime
import email.utils
import hashlib
import html
import re

KINDS = ('news', 'filing', 'press_release', 'analyst', 'halt')

# The SIP catalyst tags (osa_sip/catalysts.py CATALYST_TAGS, kept the same: tests/test_items.py checks it) and
# three the news stack adds: offerings, activist / large holder filings, trading halts
TAGS = {
    'Earnings': r'earnings|quarter|q[1-4]\b|revenue|eps|results|profit',
    'Guidance': r'guidance|outlook|forecast|raises|lowers|cuts',
    'Analyst': r'upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating',
    'M&A': r'acqui|merger|buyout|takeover|deal to buy|to be bought',
    'Regulatory': r'fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj',
    'Legal': r'lawsuit|sues|settle|court|verdict',
    'Capital': r'offering|buyback|repurchase|dividend|split|debt|notes due',
    'Product': r'launch|unveil|release|partnership|contract|order',
    'Management': r'\bceo\b|\bcfo\b|resign|appoint|steps down|executive',
    'Short squeeze': r'short squeeze|short sellers?|short interest|squeez',
    'Offering': r'offering|private placement|registered direct|at-the-market|\batm\b|424b|\bs-1\b|\bs-3\b|warrants?',
    '13D': r'13d|13g|activist|stake in|beneficial owner',
    'Halt': r'\bhalt|trading pause|luld|resum(?:e|ption) of trading',
}
SIP_TAGS = list(TAGS)[:10]
ET = None


def _et():
    global ET
    if ET is None:
        try:
            from zoneinfo import ZoneInfo
            ET = ZoneInfo('America/New_York')
        except Exception:                          # noqa: BLE001 - Python 3.7-3.8 (no zoneinfo): the US rules
            ET = _UsEastern()
    return ET


class _UsEastern(datetime.tzinfo):
    """US Eastern time with the US daylight saving rules since 2007 (2nd Sunday of March to 1st Sunday of
    November, 2:00 local), for Pythons without zoneinfo."""

    @staticmethod
    def _sunday(year, month, nth):
        d = datetime.datetime(year, month, 1)
        d += datetime.timedelta(days=(6 - d.weekday()) % 7 + 7 * (nth - 1))
        return d.replace(hour=2)

    def dst(self, dt):
        if dt is None:
            return datetime.timedelta(0)
        naive = dt.replace(tzinfo=None)
        on = self._sunday(naive.year, 3, 2) <= naive < self._sunday(naive.year, 11, 1)
        return datetime.timedelta(hours=1 if on else 0)

    def utcoffset(self, dt):
        return datetime.timedelta(hours=-5) + self.dst(dt)

    def tzname(self, dt):
        return 'EDT' if self.dst(dt) else 'EST'

    def fromutc(self, dt):
        std = dt + datetime.timedelta(hours=-5)
        naive = std.replace(tzinfo=None)
        if self._sunday(naive.year, 3, 2) <= naive < self._sunday(naive.year, 11, 1) - datetime.timedelta(hours=1):
            std += datetime.timedelta(hours=1)
        return std


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def iso(ts: datetime.datetime) -> str:
    return ts.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso(text: str):
    """'YYYY-MM-DDTHH:MM:SSZ' (or any ISO text with a zone) -> aware UTC datetime, None when unreadable."""
    if not text:
        return None
    try:
        ts = datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    return ts.astimezone(datetime.timezone.utc)


def parse_time(value, eastern_if_naive: bool = True):
    """Any time an API gives (epoch seconds, ISO text, RFC 822 text, 'YYYY-MM-DD HH:MM:SS') -> aware UTC
    datetime, or None. Text without a zone is US Eastern (eastern_if_naive) or UTC."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime.datetime):
        ts = value
    elif isinstance(value, (int, float)):
        if value > 1e11:            # milliseconds
            value = value / 1000.0
        return datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
    else:
        text = str(value).strip()
        ts = None
        if re.match(r'^\d{4}-\d{2}-\d{2}', text):
            try:
                ts = datetime.datetime.fromisoformat(text.replace('Z', '+00:00').replace(' ', 'T', 1))
            except ValueError:
                ts = None
        if ts is None:
            try:
                ts = email.utils.parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                ts = None
        if ts is None:
            for fmt in ('%m/%d/%Y %H:%M:%S', '%m/%d/%Y', '%b %d, %Y', '%B %d, %Y'):
                try:
                    ts = datetime.datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if ts is None:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_et() if eastern_if_naive else datetime.timezone.utc)
    return ts.astimezone(datetime.timezone.utc)


def et_day(ts: datetime.datetime) -> str:
    return ts.astimezone(_et()).strftime('%Y-%m-%d')


def normalize_title(title: str) -> str:
    t = html.unescape(title or '').lower()
    t = re.sub(r'\s+-\s+[^-]{2,60}$', '', t) if ' - ' in t else t     # Google News: "Headline - Publisher"
    t = re.sub(r'[^a-z0-9]+', ' ', t)
    return ' '.join(t.split())


def item_id(title: str, ts: datetime.datetime) -> str:
    key = f"{normalize_title(title)}|{et_day(ts)}"
    return hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]


def tag(text: str) -> list:
    return [name for name, pattern in TAGS.items() if re.search(pattern, text or '', re.IGNORECASE)]


def clean_text(text, limit: int = 0) -> str:
    """Plain text: HTML tags and entities removed, white space collapsed, cut at limit characters."""
    t = re.sub(r'<[^>]+>', ' ', str(text or ''))
    t = ' '.join(html.unescape(t).split())
    if limit and len(t) > limit:
        t = t[:limit - 3].rstrip() + '...'
    return t


SYMBOL_RE = re.compile(r'^[A-Z][A-Z0-9.\-]{0,9}$')


def clean_symbols(symbols) -> list:
    out = []
    for s in symbols or []:
        s = str(s or '').strip().upper().replace('/', '.')
        if s and SYMBOL_RE.match(s) and s not in out:
            out.append(s)
    return out


def make_item(api: str, title: str, when, symbols, url: str = '', summary: str = '', publisher: str = '',
              kind: str = 'news', tags=None, fetched=None, extra: dict | None = None):
    """A news item, or None when it has no title, no readable time or no symbol."""
    title = clean_text(title, 400)
    ts = parse_time(when) if not isinstance(when, datetime.datetime) or when.tzinfo is None else \
        when.astimezone(datetime.timezone.utc)
    symbols = clean_symbols(symbols)
    if not title or ts is None or not symbols:
        return None
    if kind not in KINDS:
        kind = 'news'
    summary = clean_text(summary, 600)
    found = tag(f"{title} {summary}") if tags is None else list(tags)
    if kind == 'halt' and 'Halt' not in found:
        found.append('Halt')
    item = {'id': item_id(title, ts), 'symbols': symbols, 'time': iso(ts), 'title': title, 'summary': summary,
            'url': url or '', 'publisher': publisher or '', 'publishers': [publisher] if publisher else [],
            'api': api, 'apis': [api], 'kind': kind, 'tags': found, 'fetched': iso(fetched or utc_now())}
    if extra:
        item['extra'] = extra
    from .rating import apply as rate
    return rate(item)


KIND_RANK = {'halt': 0, 'filing': 1, 'press_release': 2, 'analyst': 3, 'news': 4}


def merge(old: dict, new: dict) -> tuple:
    """(merged item, changed): symbols, publishers, APIs and tags joined, the earliest time kept, a missing
    summary or URL filled, the more specific kind kept."""
    out = dict(old)
    changed = False
    for key in ('symbols', 'publishers', 'apis', 'tags'):
        joined = list(old.get(key) or [])
        for v in new.get(key) or []:
            if v not in joined:
                joined.append(v)
        if joined != list(old.get(key) or []):
            out[key] = joined
            changed = True
    if new.get('time') and new['time'] < (old.get('time') or '9'):
        out['time'] = new['time']
        changed = True
    for key in ('summary', 'url', 'publisher'):
        if not old.get(key) and new.get(key):
            out[key] = new[key]
            changed = True
    if KIND_RANK.get(new.get('kind'), 9) < KIND_RANK.get(old.get('kind'), 9):
        out['kind'] = new['kind']
        changed = True
    return out, changed
