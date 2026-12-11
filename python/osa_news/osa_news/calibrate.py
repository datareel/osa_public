# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Rating calibration: how often each rating and each rule (rating.py) was right about the price move that followed.

For every item of the news store in the range, and every symbol the item is ABOUT (subject.py; its stored subjects,
else worked out from the title), the reaction day is the first session whose close came after the item was published
(published before 16:00 ET on a trading day: that day). Against the close before it (the base):

  close   the reaction day's close        high    its high (the best a buyer could sell)
  low     its low                          next    the next session's close

A rating is RIGHT (a hit) when (THRESHOLDS, fractions of the base):

  explode      high +15% or more                    up_lot     high +5% or more and the close up
  up_little    the close up                         down_little  the close down
  down_lot     low -5% or less and the close down   dumped     low -15% or less

Each rule's calibrated confidence is its hit rate, shrunk toward the rule's own confidence (PRIOR_WEIGHT items of
it) so a rule seen a few times keeps close to what it was given; a rule with fewer than min_n items is not
calibrated. Written to $OSA_DATA/news/calibration/calibration.json and report.txt (osa_news.sh calibrate).

Nothing reads it unless the hot list's settings turn on calibrated_conf (hot.py, default off): then a hot item's
confidence (the min_conf filter) is its rule's calibrated one. Daily bars come from Yahoo, cached in
news/calibration/daily.json (a bar is never re-read once its day has closed).
"""

from __future__ import annotations

import datetime
import glob
import json
import logging
import os
import statistics

from . import paths
from .items import _et, parse_iso

log = logging.getLogger('osa_news.calibrate')

THRESHOLDS = {'explode': 0.15, 'up_lot': 0.05, 'down_lot': -0.05, 'dumped': -0.15}
SIGN = {'explode': 1, 'up_lot': 1, 'up_little': 1, 'down_little': -1, 'down_lot': -1, 'dumped': -1}
PRIOR_WEIGHT = 10
MIN_N = 20
ORDER = ('explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped')


def cal_dir(data=None) -> str:
    return os.path.join(paths.news_root(data), 'calibration')


def hit(rating: str, m: dict) -> bool:
    c, h, lo = m['close'], m['high'], m['low']
    if rating == 'explode':
        return h >= THRESHOLDS['explode']
    if rating == 'up_lot':
        return h >= THRESHOLDS['up_lot'] and c > 0
    if rating == 'up_little':
        return c > 0
    if rating == 'down_little':
        return c < 0
    if rating == 'down_lot':
        return lo <= THRESHOLDS['down_lot'] and c < 0
    if rating == 'dumped':
        return lo <= THRESHOLDS['dumped']
    return False


def reaction(bars: list, published: datetime.datetime) -> dict | None:
    """{'day', 'close', 'high', 'low', 'next'} of the item's reaction day, or None. bars: [(YYYY-MM-DD, open, high,
    low, close)] in date order, one a session."""
    t = published.astimezone(_et())
    first = t.date().isoformat() if t.time() < datetime.time(16, 0) else (t.date() + datetime.timedelta(days=1)).isoformat()
    k = next((i for i, b in enumerate(bars) if b[0] >= first), None)
    if k is None or k == 0:
        return None
    base = bars[k - 1][4]
    if not base or base <= 0:
        return None
    d = bars[k]
    out = {'day': d[0], 'close': d[4] / base - 1, 'high': d[2] / base - 1, 'low': d[3] / base - 1,
           'next': bars[k + 1][4] / base - 1 if k + 1 < len(bars) else None}
    return out


def load_items(data=None, start=None, end=None) -> list:
    """The store's items published from start to end (YYYY-MM-DD, inclusive), with their subjects."""
    root = paths.store_root(data)
    out = []
    company = None
    for f in sorted(glob.glob(os.path.join(root, '*', 'news.jsonl'))):
        day = os.path.basename(os.path.dirname(f))
        if (start and day < start) or (end and day > end):
            continue
        with open(f, encoding='utf-8') as handle:
            for line in handle:
                try:
                    i = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(i, dict) or i.get('rating') not in SIGN or not i.get('time'):
                    continue
                subs = i.get('subjects')
                if subs is None:
                    if company is None:
                        from .facts import Facts
                        f_ = Facts(data)
                        company = getattr(f_, 'company', lambda s: '')
                    from .subject import subjects
                    subs = subjects(i, company)
                if subs:
                    out.append({**i, 'subjects': list(subs)})
    return out


def yahoo_daily(symbols: list, start: str, end: str, deadline: float | None = None, timeout: float = 20) -> dict:
    """{symbol: [(date, open, high, low, close)]} from Yahoo, 100 symbols a request (each request at most `timeout`
    seconds); no new request after `deadline` (time.monotonic()), the rest are left for the next run."""
    import time
    import yfinance as yf
    out = {}
    syms = sorted(set(symbols))
    for k in range(0, len(syms), 100):
        if deadline is not None and time.monotonic() >= deadline:
            log.warning("daily bars: time limit reached, %d symbols left for the next run", len(syms) - k)
            break
        chunk = syms[k:k + 100]
        try:
            df = yf.download(chunk, start=start, end=end, interval='1d', group_by='ticker', auto_adjust=False,
                             progress=False, threads=True, timeout=timeout)
        except Exception as error:      # noqa: BLE001 - those symbols just have no bars
            log.warning("daily bars failed for %d symbols: %s", len(chunk), error)
            continue
        for s in chunk:
            try:
                sub = df[s] if len(chunk) > 1 else df
                rows = []
                for ts, r in sub.dropna(subset=['Close']).iterrows():
                    rows.append((ts.strftime('%Y-%m-%d'), float(r['Open']), float(r['High']), float(r['Low']),
                                 float(r['Close'])))
                if rows:
                    out[s] = rows
            except Exception:           # noqa: BLE001
                continue
    return out


def alpaca_daily(symbols: list, start: str, end: str, feed: str = 'sip', alpaca_many=None) -> dict:
    """The same shape as yahoo_daily from Alpaca's daily bars (split adjusted, as Yahoo's unadjusted-for-dividends
    closes)."""
    from .bars import alpaca_bars_many
    if not symbols:
        return {}
    t0 = datetime.datetime.fromisoformat(start).replace(tzinfo=datetime.timezone.utc)
    t1 = datetime.datetime.fromisoformat(end).replace(tzinfo=datetime.timezone.utc)
    got = (alpaca_many or alpaca_bars_many)(sorted(set(symbols)), t0, t1, feed=feed, timeframe='1Day',
                                            adjustment='split')
    out = {}
    for s, rows in got.items():
        bars = []
        for r in rows or []:
            day = datetime.datetime.fromisoformat(r['t'].replace('Z', '+00:00')).astimezone(_et()).strftime('%Y-%m-%d')
            bars.append((day, float(r['o']), float(r['h']), float(r['l']), float(r['c'])))
        if bars:
            out[s] = bars
    return out


def market_daily(symbols: list, start: str, end: str, deadline: float | None = None, timeout: float = 20,
                 yahoo=None, alpaca=None, feeds: str | None = None) -> dict:
    """Daily bars through the paid / free switch (data_feeds.py): paid = Alpaca SIP first, Yahoo for the symbols
    Alpaca had none of; free = Yahoo first, Alpaca IEX for the rest."""
    from .data_feeds import mode
    yahoo = yahoo or yahoo_daily
    alpaca = alpaca or alpaca_daily
    syms = sorted(set(symbols))
    if (feeds or mode()) == 'free':
        first = lambda s: yahoo(s, start, end, deadline=deadline, timeout=timeout)    # noqa: E731
        backup = lambda s: alpaca(s, start, end, feed='iex')                          # noqa: E731
    else:
        first = lambda s: alpaca(s, start, end, feed='sip')                           # noqa: E731
        backup = lambda s: yahoo(s, start, end, deadline=deadline, timeout=timeout)   # noqa: E731
    try:
        out = dict(first(syms) or {})
    except Exception as error:              # noqa: BLE001 - the backup answers
        log.warning("daily bars: first source failed (%s): the backup answers", f"{type(error).__name__}: {error}"[:160])
        out = {}
    missing = [s for s in syms if s not in out]
    if missing:
        try:
            out.update(backup(missing) or {})
        except Exception as error:          # noqa: BLE001 - those symbols just have no bars
            log.warning("daily bars: backup failed for %d symbols: %s", len(missing), type(error).__name__)
    return out


class DailyCache:
    """news/calibration/daily.json: each symbol's daily bars; a symbol is read again only for days after its last
    bar (once the day has closed)."""

    def __init__(self, data=None, fetch=market_daily, today=None, deadline=None):
        self.deadline = deadline
        self.path = os.path.join(cal_dir(data), 'daily.json')
        self.fetch = fetch
        self.today = today or datetime.datetime.now(_et()).date().isoformat()
        try:
            with open(self.path, encoding='utf-8') as handle:
                self.bars = {k: [tuple(b) for b in v] for k, v in json.load(handle).items()}
        except (OSError, ValueError, AttributeError):
            self.bars = {}

    def get(self, symbols: list, start: str) -> dict:
        end = (datetime.date.fromisoformat(self.today) + datetime.timedelta(days=1)).isoformat()
        stale = [s for s in set(symbols) if s not in self.bars or self.bars[s][0][0] > start
                 or self.bars[s][-1][0] < self._last_closed()]
        if stale:
            got = self.fetch(stale, start, end, deadline=self.deadline) if self.deadline is not None \
                else self.fetch(stale, start, end)
            for s, rows in got.items():
                rows = [r for r in rows if r[0] < self.today or self._closed_today()]
                self.bars[s] = sorted({r[0]: r for r in self.bars.get(s, []) + rows}.values())
            self.save()
        return {s: self.bars.get(s, []) for s in symbols}

    def _closed_today(self) -> bool:
        return datetime.datetime.now(_et()).time() >= datetime.time(16, 30)

    def _last_closed(self) -> str:
        d = datetime.date.fromisoformat(self.today)
        if not self._closed_today():
            d -= datetime.timedelta(days=1)
        while d.weekday() >= 5:
            d -= datetime.timedelta(days=1)
        return d.isoformat()

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(self.bars, handle)
        os.replace(tmp, self.path)


def _summary(ms: list) -> dict:
    closes = [m['close'] for m in ms]
    return {'n': len(ms), 'hit': round(sum(m['hit'] for m in ms) / len(ms), 3) if ms else None,
            'direction': round(sum(m['dir'] for m in ms) / len(ms), 3) if ms else None,
            'mean_close': round(statistics.mean(closes), 4) if ms else None,
            'median_close': round(statistics.median(closes), 4) if ms else None,
            'mean_high': round(statistics.mean(m['high'] for m in ms), 4) if ms else None,
            'mean_low': round(statistics.mean(m['low'] for m in ms), 4) if ms else None}


class CalibrateBusy(RuntimeError):
    pass


def calibrate(data=None, days: int = 90, cache=None, min_n: int = MIN_N, today=None, write: bool = True,
              max_minutes: float = 20, max_symbols: int = 3000) -> dict:
    """Measures the store's items of the last `days` days; returns (and writes) the calibration. Bounded: Yahoo is
    asked for at most max_symbols symbols (the most named first) and no new request starts after max_minutes;
    one run at a time (news/calibration/calibrate.lock, a second raises CalibrateBusy)."""
    import fcntl
    os.makedirs(cal_dir(data), exist_ok=True)
    lock = open(os.path.join(cal_dir(data), 'calibrate.lock'), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise CalibrateBusy('another calibrate run is running (news/calibration/calibrate.lock)')
    try:
        return _calibrate(data, days, cache, min_n, today, write, max_minutes, max_symbols)
    finally:
        lock.close()


def _calibrate(data, days, cache, min_n, today, write, max_minutes, max_symbols) -> dict:
    import time
    today = today or datetime.datetime.now(_et()).date().isoformat()
    start = (datetime.date.fromisoformat(today) - datetime.timedelta(days=days)).isoformat()
    items = load_items(data, start, today)
    pairs = [(i, s) for i in items for s in i['subjects']]
    cache = cache or DailyCache(data, today=today,
                                deadline=time.monotonic() + max_minutes * 60 if max_minutes else None)
    bar_start = (datetime.date.fromisoformat(start) - datetime.timedelta(days=7)).isoformat()
    counts = {}
    for _, s in pairs:
        counts[s] = counts.get(s, 0) + 1
    wanted = sorted(counts, key=lambda s: (-counts[s], s))[:max_symbols] if max_symbols else sorted(counts)
    pairs = [(i, s) for i, s in pairs if s in set(wanted)]
    bars = cache.get(sorted(wanted), bar_start) if pairs else {}
    measured, seen = [], set()
    for i, s in pairs:
        pub = parse_iso(i.get('time'))
        if pub is None or (i.get('id'), s) in seen:
            continue
        m = reaction(bars.get(s) or [], pub)
        if m is None:
            continue
        seen.add((i.get('id'), s))
        r = i['rating']
        m.update(symbol=s, rating=r, rule=i.get('rating_rule') or '', conf=float(i.get('rating_conf') or 0),
                 hit=hit(r, m), dir=(m['close'] * SIGN[r]) > 0)
        measured.append(m)
    ratings = {r: _summary([m for m in measured if m['rating'] == r]) for r in ORDER}
    rules = {}
    for rule in sorted({m['rule'] for m in measured}):
        ms = [m for m in measured if m['rule'] == rule]
        out = _summary(ms)
        prior = statistics.mean(m['conf'] for m in ms)
        out.update(rating=ms[0]['rating'], conf=round(prior, 2),
                   conf_cal=round((sum(m['hit'] for m in ms) + prior * PRIOR_WEIGHT) / (len(ms) + PRIOR_WEIGHT), 3)
                   if len(ms) >= min_n else None)
        rules[rule] = out
    doc = {'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
           'from': start, 'to': today, 'items': len(items), 'measured': len(measured), 'min_n': min_n,
           'thresholds': THRESHOLDS, 'ratings': ratings, 'rules': rules}
    if write:
        os.makedirs(cal_dir(data), exist_ok=True)
        path = os.path.join(cal_dir(data), 'calibration.json')
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(doc, handle, indent=1)
        os.replace(tmp, path)
        with open(os.path.join(cal_dir(data), 'report.txt'), 'w', encoding='utf-8') as handle:
            handle.write(report(doc))
    return doc


def _pct(v) -> str:
    return '' if v is None else f"{v * 100:+.1f}%"


def report(doc: dict) -> str:
    lines = [f"News rating calibration {doc['from']} to {doc['to']}: {doc['measured']} item-stock pairs measured "
             f"({doc['items']} items with a subject)", '',
             f"{'rating':<12} {'n':>6} {'right':>7} {'dir ok':>7} {'close':>8} {'median':>8} {'high':>8} {'low':>8}"]
    for r in ORDER:
        s = doc['ratings'].get(r) or {}
        if not s.get('n'):
            lines.append(f"{r:<12} {0:>6}")
            continue
        lines.append(f"{r:<12} {s['n']:>6} {s['hit'] * 100:>6.0f}% {s['direction'] * 100:>6.0f}% {_pct(s['mean_close']):>8} "
                     f"{_pct(s['median_close']):>8} {_pct(s['mean_high']):>8} {_pct(s['mean_low']):>8}")
    lines += ['', f"{'rule':<28} {'rating':<12} {'n':>5} {'right':>6} {'conf':>5} {'calibrated':>10} {'close':>8}"]
    for rule, s in sorted(doc['rules'].items(), key=lambda kv: (ORDER.index(kv[1]['rating']), -kv[1]['n'])):
        cal = '' if s['conf_cal'] is None else f"{s['conf_cal']:.2f}"
        lines.append(f"{rule[:28]:<28} {s['rating']:<12} {s['n']:>5} {s['hit'] * 100:>5.0f}% {s['conf']:>5.2f} "
                     f"{cal:>10} {_pct(s['mean_close']):>8}")
    lines += ['', "right: the rating's own test (explode: high +15%; up_lot: high +5% and close up; up/down_little: the "
                  "close's direction; down_lot: low -5% and close down; dumped: low -15%), on the reaction day against "
                  "the close before it. dir ok: the close moved the rating's way.", '']
    return '\n'.join(lines)


def calibrated_conf(data=None) -> dict:
    """{rule: calibrated confidence} from calibration.json (rules with enough items), {} when none."""
    try:
        with open(os.path.join(cal_dir(data), 'calibration.json'), encoding='utf-8') as handle:
            rules = json.load(handle).get('rules') or {}
        return {k: float(v['conf_cal']) for k, v in rules.items() if isinstance(v, dict) and v.get('conf_cal') is not None}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
