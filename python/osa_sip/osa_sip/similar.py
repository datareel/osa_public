# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Similar setups from the learning object database (design rule 11/12: "The learning database should be where we go to
find similar setups"; docs/automation/osa_similar.md).

Python develops, C++ runs production: this is the dev version. It reads the learning database's nightly text
exports ($OSAdata/db/learning/export/YYYY/MM/DD[.vN].txt, cpp/osa_learn_db FORMAT.md) for the days before the
setup, the loss labels and lessons in $OSAdata/journal/losses/annotations.jsonl and, for market cap, float and
outstanding shares, the SIP run inputs (screeners/sip/reports/archive/history/*.csv). It returns the k nearest past
setups (taken, refused or missed decisions with their setup snapshot) with what happened, and ONE plain-words line:

    "8 similar post setups: win rate 1/7 (14%), avg -9.0%; top labels: dilution_offering x1 (NSPR 11/12), ..."

the owner's rules: typed objects + plain words, organized by day and event, NO learned thresholds. The distance is a
fixed, hand-set scale per feature (FEATURES below; nothing is fitted). The search always returns the nearest setups
with their counts, never "not enough data". Read only: it writes nothing.

Features (query and candidate): session, price band, % vs VWAP, RSI 14, % from the high, % on the day, toxicity,
market cap, float % of outstanding, news rating, news age, SPY vs its VWAP at that minute and SPY's day change (the
market regime). Not available anywhere in the learning DB or the run inputs read here: the sector ETF trend (no
sector ETF bars are stored there), so it is skipped and said so in the output.
"""
from __future__ import annotations

import collections
import csv
import dataclasses
import datetime
import glob
import json
import math
import os
import re
import sys
import threading
from pathlib import Path

_READER_DIR = Path(__file__).resolve().parents[3] / 'cpp' / 'osa_learn_db'
if str(_READER_DIR) not in sys.path:
    sys.path.insert(0, str(_READER_DIR))
from osa_learn_db_reader import LearnDay, LearnObject, parse_members, _unesc  # noqa: E402

from . import employees as _employees  # noqa: E402

SESSIONS = ('overnight', 'pre', 'regular', 'post', 'night')
# news_rating as an order (the SIP's ratings, worst to best); '' = no rated news
NEWS_ORDER = {'dumped': -3, 'down_lot': -2, 'down_little': -1, '': 0, 'none': 0, 'up_little': 1, 'up_lot': 2,
              'explode': 3}
# name: (weight, scale, kind). A term is |query - candidate| / scale, capped at TERM_CAP; 'log' compares
# ln(value) (price, market cap: a band, not a dollar difference); 'cat' is 0 when equal, else 1. Hand set, fixed.
FEATURES = {
    'session':        (2.0, 1.0, 'cat'),           # after hours is its own market (thin, wide)
    'price':          (1.0, math.log(2.0), 'log'),     # one doubling of the price = 1
    'vs_vwap_pct':    (1.0, 5.0, 'lin'),               # 5 points vs VWAP = 1
    'rsi':            (1.0, 15.0, 'lin'),
    'from_high_pct':  (1.0, 10.0, 'lin'),
    'day_change_pct': (1.0, 20.0, 'lin'),
    'toxicity':       (1.0, 25.0, 'lin'),
    'market_cap':     (0.5, math.log(4.0), 'log'),     # 4x the market cap = 1
    'float_pct':      (0.5, 25.0, 'lin'),              # float as % of outstanding shares
    'news_rating':    (1.0, 2.0, 'lin'),               # NEWS_ORDER steps
    'news_age_min':   (0.5, math.log(4.0), 'age'),     # ln(1 + minutes); no news vs news = 1
    'spy_vs_vwap_pct': (0.5, 0.5, 'lin'),
    'spy_day_pct':    (0.5, 1.0, 'lin'),
    # employees as evidence (employees.py, design rule 11/14): the band and the two flags; an unknown count is left out
    'employees_band': (0.5, 1.0, 'cat'),
    'tiny_staff':     (1.0, 1.0, 'cat'),
    'tiny_lab':       (1.0, 1.0, 'cat'),
}
TERM_CAP = 3.0
MISSING_TERM = TERM_CAP     # a feature the query has and the candidate does not: as far as a feature can be
NOT_AVAILABLE = ('sector ETF trend',)
EXPORT_RE = re.compile(r'^(\d\d)(?:\.v(\d+))?\.txt$')
_WANTED = ('TradingDay', 'Decision', 'SetupSnapshot', 'Trade', 'LossReview')


def data_root() -> Path:
    return Path(os.environ.get('OSAdata') or os.environ.get('OSA_DATA') or Path.home() / 'osa_data')


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ---------------------------------------------------------------------------------------------------- the exports

def export_path(exports: Path, day: datetime.date) -> Path | None:
    """The day's export, the last version (DD.vN.txt over DD.txt)"""
    d = Path(exports) / f'{day:%Y}' / f'{day:%m}'
    best, best_v = None, -1
    for p in d.glob(f'{day:%d}*.txt') if d.is_dir() else ():
        m = EXPORT_RE.match(p.name)
        if m and m.group(1) == f'{day:%d}':
            v = int(m.group(2) or 1)
            if v > best_v:
                best, best_v = p, v
    return best


def load_day(path: Path) -> LearnDay:
    """The export's decision side only (TradingDay, Decision, SetupSnapshot, Trade, LossReview): the ListPick lines,
    most of a day, are skipped. The checksum is not checked here (osa_learn_db_reader --check does)."""
    d = LearnDay()
    with open(path, encoding='utf-8') as f:
        head = f.readline()
        if not head.startswith('#osa-learn-export '):
            raise ValueError(f'{path}: not a learning export')
        d.day = dict(kv.split('=', 1) for kv in head.split()[2:]).get('day', '')
        for line in f:
            cls = line[:line.find('\t')]
            if cls not in _WANTED:
                continue
            p = line.rstrip('\n').split('\t', 4)
            if len(p) != 5:
                continue
            parent = p[3][7:]
            o = LearnObject(d, p[0], int(p[1]), parse_members(p[2]), None if parent == '-' else int(parent),
                            _unesc(p[4]))
            d.objects.append(o)
            d.by_lid[o.lid] = o
            d.by_id[o.event_id] = o
            if o.cls == 'TradingDay':
                d.root = o
    return d


# ---------------------------------------------------------------------------------------------------- annotations

def load_annotations(path: Path) -> dict:
    """annotations.jsonl -> {(day, ticker): [record, ...]} (the last record of each id wins)"""
    by_id = {}
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get('id'):
                    by_id[r['id']] = r
    except OSError:
        return {}
    out = collections.defaultdict(list)
    for r in by_id.values():
        parts = str(r['id']).split('|')
        day, ticker = r.get('day') or parts[0], r.get('ticker') or parts[-1]
        out[(day, ticker)].append(r)
    return out


# ---------------------------------------------------------------------------------------------------- run inputs

_INPUT_MEMO: dict = {}


def load_inputs(history: Path, day: datetime.date) -> dict:
    """{ticker: {market_cap, float_shares, outstanding, sector, industry, employees}} from the day's SIP lists and the
    day's last universe file (archive/history). Missing files = {}."""
    key = (str(history), day)
    if key in _INPUT_MEMO:
        return _INPUT_MEMO[key]
    out: dict = {}
    stamp = f'{day:%Y%m%d}'
    files = sorted(glob.glob(str(Path(history) / f'sip_daytrade_top10*_{stamp}_*.csv')) +
                   glob.glob(str(Path(history) / f'sip_candidates_{stamp}_*.csv')))
    uni = sorted(glob.glob(str(Path(history) / f'sip_universe_{stamp}_*.csv')))[-1:]
    for fn in files + uni:
        try:
            with open(fn, newline='', encoding='utf-8', errors='replace') as f:
                for row in csv.DictReader(f):
                    t = row.get('Ticker')
                    if not t:
                        continue
                    rec = out.setdefault(t, {})
                    for name, cols in (('market_cap', ('Market_Cap',)), ('float_shares', ('Float_Shares', 'Float')),
                                       ('outstanding', ('Outstanding',)), ('sector', ('Sector',)),
                                       ('industry', ('Industry',)), ('employees', ('Employees',))):
                        for c in cols:
                            v = row.get(c)
                            if v not in (None, '', 'nan', '-'):
                                rec[name] = v if name in ('sector', 'industry') else _cap_number(v)
        except OSError:
            continue
    _INPUT_MEMO[key] = out
    return out


def _cap_number(v):
    """'35.98M' / '1.2B' / '35980000' -> float"""
    s = str(v).strip().replace(',', '')
    mult = {'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}.get(s[-1:].upper())
    return _num(s[:-1]) * mult if mult and _num(s[:-1]) is not None else _num(s)


# ---------------------------------------------------------------------------------------------------- setups

@dataclasses.dataclass
class Setup:
    day: str
    ticker: str
    time: str                    # HH:MM ET
    minute: int                  # minute of the day
    account: str = ''
    outcome: str = ''            # taken / refused / missed / query
    features: dict = dataclasses.field(default_factory=dict)
    result_pct: float | None = None     # taken: the trade's P&L %; refused / missed: the move afterwards
    pnl: float | None = None
    result_text: str = ''
    labels: list = dataclasses.field(default_factory=list)
    lessons: list = dataclasses.field(default_factory=list)
    narrative: str = ''
    event_id: str = ''
    distance: float = 0.0
    shared: int = 0

    def short(self) -> str:
        return f"{self.ticker} {self.day[5:7]}/{self.day[8:10]}"


def _session_of(event_id: str) -> str:
    p = event_id.split(':')
    return p[2] if len(p) > 2 and p[2] in SESSIONS else ''


def _hhmm(minute: int) -> str:
    return f'{minute // 60:02d}:{minute % 60:02d}'


def _decision_minute(dec, snap) -> int:
    """The decision's own minute (its event id ends HHMMSS), else the snapshot's"""
    tail = dec.event_id.rsplit(':', 1)[-1]
    if len(tail) == 6 and tail.isdigit():
        return int(tail[:2]) * 60 + int(tail[2:4])
    return int(getattr(snap, 'minute_of_day', 0) or 0) if snap is not None else 0


def _features(dec, snap, tday, inputs: dict, facts: dict) -> dict:
    f = {}
    s = _session_of(dec.event_id)
    if s:
        f['session'] = s
    if snap is not None:
        for name, member in (('price', 'price'), ('vs_vwap_pct', 'vwap_dist_pct'), ('rsi', 'rsi14'),
                             ('from_high_pct', 'pct_from_hod'), ('day_change_pct', 'pct_from_prior_close'),
                             ('spy_vs_vwap_pct', 'spy_vs_vwap_pct')):
            v = _num(getattr(snap, member, None))
            if v is not None and snap.known(member) and not (name == 'price' and v <= 0):
                f[name] = v
        if getattr(snap, 'source', '') == 'none':     # no bars: the snapshot's zeros mean nothing
            f = {k: v for k, v in f.items() if k == 'session'}
        nr = getattr(snap, 'news_rating', '')
        f['news_rating'] = nr or ''
        age = _num(getattr(snap, 'news_age_min', -1))
        f['news_age_min'] = age if age is not None and age >= 0 else None     # None = no news item
    tox = _num(getattr(dec, 'toxicity', None))
    if tox is not None and (tox > 0 or getattr(dec, 'toxicity_reasons', '')):
        f['toxicity'] = tox
    elif 'toxicity' in facts:
        f['toxicity'] = _num(facts['toxicity'])
    if tday is not None:
        v = _num(getattr(tday, 'spy_change_pct', None))
        if v is not None and getattr(tday, 'regime', 'unknown') != 'unknown':
            f['spy_day_pct'] = v
    inp = inputs.get(dec.ticker, {})
    mc = _num(facts.get('market_cap')) or inp.get('market_cap')
    if mc:
        f['market_cap'] = mc
    fp = _num(facts.get('float_pct_of_total'))
    if fp is None and inp.get('float_shares') and inp.get('outstanding'):
        fp = 100.0 * inp['float_shares'] / inp['outstanding']
    if fp is not None:
        f['float_pct'] = fp
    f.update(_employees.similar_features(facts.get('employees', inp.get('employees')), inp.get('sector'),
                                         inp.get('industry')))
    return {k: v for k, v in f.items() if v is not None or k == 'news_age_min'}


def _outcome(dec) -> tuple:
    """(result %, P&L $, plain words)"""
    if dec.outcome == 'taken':
        t = dec.ref('trade')
        if isinstance(t, LearnObject):
            pct, pnl = _num(t.pnl_pct), _num(t.pnl)
            return pct, pnl, f"took it: {'+' if (pnl or 0) >= 0 else '-'}${abs(pnl or 0):.0f} ({pct:+.1f}%)"
        return None, None, 'took it: not filled'
    if dec.outcome == 'missed' and getattr(dec, 'list_outcome', ''):
        pct = _num(dec.list_net_pct)
        return pct, None, f"missed; the list's result {dec.list_outcome} ({pct:+.1f}%)"
    pct = _num(getattr(dec, 'after_last_pct', None))
    up = _num(getattr(dec, 'after_max_up_pct', None)) or 0.0
    if pct is None or (pct == 0 and up == 0 and not getattr(dec, 'verdict', '')):
        return None, None, f'{dec.outcome}; afterwards not available'
    return pct, None, f"{dec.outcome}; afterwards {up:+.1f}% at best, ended {pct:+.1f}%"


def _labels(dec, ann: dict) -> tuple:
    labels, lessons = [], []
    for r in ann.get((dec._day.day, dec.ticker), []):
        acct = str(r.get('id', '')).split('|')
        if len(acct) == 3 and acct[1] != dec.account and dec.outcome == 'taken':
            continue                       # another account's trade
        if r.get('learn') is False:
            continue                       # personal: not a lesson (a trader bug, ...)
        labels += [str(x) for x in r.get('labels') or []]
        lessons += [str(x) for x in r.get('lessons') or []]
    t = dec.ref('trade') if dec.outcome == 'taken' else None
    lr = t.ref('loss_review') if isinstance(t, LearnObject) else None
    if lr is None and isinstance(t, LearnObject):
        lr = next((c for c in t.children if c.cls == 'LossReview'), None)
    if isinstance(lr, LearnObject):
        labels += [re.sub(r'\W+', '_', str(c).strip().lower()) for c in getattr(lr, 'likely_cause', []) or []]
        if getattr(lr, 'lesson', ''):
            lessons.append(lr.lesson)
    return list(dict.fromkeys(labels)), list(dict.fromkeys(lessons))


def day_setups(day: LearnDay, ann: dict, inputs: dict) -> list:
    out = []
    for dec in day.of('Decision'):
        if dec.outcome not in ('taken', 'refused', 'missed'):
            continue
        snap = dec.ref('snapshot')
        snap = snap if isinstance(snap, LearnObject) else None
        facts = {}
        for r in ann.get((day.day, dec.ticker), []):
            if r.get('learn') is not False:          # learn false: neither lessons nor facts
                facts.update(r.get('facts') or {})
        m = _decision_minute(dec, snap)
        pct, pnl, words = _outcome(dec)
        labels, lessons = _labels(dec, ann)
        feats = _features(dec, snap, day.root, inputs, facts)
        labels = list(dict.fromkeys(labels + _employees.similar_labels(feats)))      # tiny_staff / tiny_lab
        out.append(Setup(day.day, dec.ticker, _hhmm(m), m, dec.account, dec.outcome,
                         feats, pct, pnl, words, labels, lessons,
                         dec.narrative, dec.event_id))
    return out


# ---------------------------------------------------------------------------------------------------- distance

def _term(name, q, c):
    w, scale, kind = FEATURES[name]
    if kind == 'cat':
        return 0.0 if q == c else 1.0
    if kind == 'age':
        if q is None or c is None:
            return 0.0 if q is None and c is None else 1.0
        return min(TERM_CAP, abs(math.log1p(q) - math.log1p(c)) / scale)
    if name == 'news_rating':
        q, c = NEWS_ORDER.get(q, 0), NEWS_ORDER.get(c, 0)
    if kind == 'log':
        if not q or not c or q <= 0 or c <= 0:
            return MISSING_TERM
        return min(TERM_CAP, abs(math.log(q) - math.log(c)) / scale)
    return min(TERM_CAP, abs(q - c) / scale)


def distance(q: dict, c: dict) -> tuple:
    """(distance, features shared): the weighted root mean square of the terms over the query's features; a feature
    the candidate lacks counts MISSING_TERM. No feature in the query = distance 0 for all (a label search)."""
    num = den = 0.0
    shared = 0
    for name, (w, _scale, _kind) in FEATURES.items():
        if name not in q:
            continue
        if name in c:
            t = _term(name, q[name], c[name])
            shared += 1
        else:
            t = MISSING_TERM
        num += w * t * t
        den += w
    return (math.sqrt(num / den) if den else 0.0), shared


# ---------------------------------------------------------------------------------------------------- the search

@dataclasses.dataclass
class Result:
    query: Setup
    nearest: list
    searched: int
    days: list
    summary: str
    not_available: list
    key: str = ''               # what the line says without prices / ages: n, the two win rates, the top labels


def _days_back(day: datetime.date, n: int) -> list:
    return [day - datetime.timedelta(days=i) for i in range(n, -1, -1)]


class Library:
    """The past setups of a window of days (loaded once per day; past exports never change). cache_dir (the trader
    hook: $OSAvar/osa_similar/setups): each day's setups as a small JSON file, keyed by its export's name, size and
    mtime, so a new process does not parse the export again. The CLI keeps no cache (read only)."""

    def __init__(self, exports=None, annotations=None, history=None, cache_dir=None):
        root = data_root()
        self.exports = Path(exports or root / 'db' / 'learning' / 'export')
        self.annotations = Path(annotations or root / 'journal' / 'losses' / 'annotations.jsonl')
        self.history = Path(history or root / 'screeners' / 'sip' / 'reports' / 'archive' / 'history')
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self._days: dict = {}
        self._lock = threading.Lock()
        self.ann = load_annotations(self.annotations)
        try:
            st = self.annotations.stat()
            self._ann_sig = f'{st.st_size}:{int(st.st_mtime)}'
        except OSError:
            self._ann_sig = '-'

    def loaded(self, d: datetime.date) -> bool:
        return d in self._days

    def _signature(self, p: Path) -> str:
        st = p.stat()
        return f'{p.name}:{st.st_size}:{int(st.st_mtime)}:{self._ann_sig}'

    def cached(self, d: datetime.date) -> bool:
        """The day is in memory or in a current cache file (no export to parse)"""
        if d in self._days:
            return True
        p = export_path(self.exports, d)
        if p is None:
            return True                 # nothing to load
        if self.cache_dir is None:
            return False
        try:
            return json.loads((self.cache_dir / f'{d}.json').read_text()).get('sig') == self._signature(p)
        except (OSError, ValueError):
            return False

    def day(self, d: datetime.date):
        """(day string or None, [Setup])"""
        with self._lock:
            if d in self._days:
                return self._days[d]
        p = export_path(self.exports, d)
        got = (None, [])
        if p is not None:
            got = self._from_cache(d, p) or self._from_export(d, p)
        with self._lock:
            self._days[d] = got
        return got

    def _from_export(self, d, p):
        ld = load_day(p)
        got = (ld.day or d.isoformat(), day_setups(ld, self.ann, load_inputs(self.history, d)))
        if self.cache_dir is not None:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_dir / f'.{d}.json.{os.getpid()}.{threading.get_ident()}.tmp'
                tmp.write_text(json.dumps({'sig': self._signature(p), 'day': got[0],
                                           'setups': [dataclasses.asdict(s) for s in got[1]]}))
                tmp.replace(self.cache_dir / f'{d}.json')
            except OSError:
                pass
        return got

    def _from_cache(self, d, p):
        if self.cache_dir is None:
            return None
        try:
            doc = json.loads((self.cache_dir / f'{d}.json').read_text())
            if doc.get('sig') != self._signature(p):
                return None
            return doc['day'], [Setup(**x) for x in doc['setups']]
        except (OSError, ValueError, KeyError, TypeError):
            return None


def query_from_db(lib: Library, day: datetime.date, ticker: str, minute: int) -> Setup | None:
    """The ticker's decision at or before HH:MM on that day (the last one; a taken decision wins within its minute)"""
    _ld, setups = lib.day(day)
    mine = [s for s in setups if s.ticker == ticker and s.minute <= minute]
    if not mine:
        return None
    last = max(s.minute for s in mine)
    pick = [s for s in mine if s.minute == last]
    return next((s for s in pick if s.outcome == 'taken'), pick[-1])


def search(lib: Library, query: Setup, k: int = 8, days: int = 5, label: str = '', include_same_day: bool = False,
           per_event: bool = True) -> Result:
    """The k nearest setups in the `days` calendar days before the query's day (and, include_same_day, the query day
    before its minute: no look-ahead). The query's own ticker on its own day is the same event: left out. A query with
    a session only compares setups of that session (a fixed rule: after hours is its own market).
    per_event: one setup per (day, ticker), its nearest decision (a refusal repeats every cycle)."""
    qd = datetime.date.fromisoformat(query.day)
    window = _days_back(qd, days)
    if not include_same_day:
        window = window[:-1]
    cands, read_days = [], []
    for d in window:
        got_day, setups = lib.day(d)
        if got_day is None:
            continue
        read_days.append(d.isoformat())
        for s in setups:
            if s.day == query.day and (s.ticker == query.ticker or s.minute >= query.minute):
                continue
            if label and label not in s.labels:
                continue
            if 'session' in query.features and s.features.get('session') != query.features['session']:
                continue
            cands.append(s)
    for s in cands:
        s.distance, s.shared = distance(query.features, s.features)
    cands.sort(key=lambda s: (s.distance, s.day, s.minute))
    if per_event:                       # one per event: its taken decision (the real result), else its nearest
        best = {}
        for s in cands:
            b = best.get((s.day, s.ticker))
            if b is None or (s.outcome == 'taken' and s.result_pct is not None and
                             not (b.outcome == 'taken' and b.result_pct is not None)):
                best[(s.day, s.ticker)] = s
        kept = sorted(best.values(), key=lambda s: (s.distance, s.day, s.minute))
        events = len(kept)
    else:
        kept, events = cands, len(cands)
    if label and not query.features:
        kept.sort(key=lambda s: (s.day, s.minute), reverse=True)
    nearest = kept[:max(0, k)]
    na = list(NOT_AVAILABLE) + [n for n in FEATURES if n not in query.features]
    return Result(query, nearest, events, read_days, summarize(query, nearest, events, label), na,
                  summary_key(nearest))


def _rate(group: list, what: str, unit: str) -> str:
    with_result = [s for s in group if s.result_pct is not None]
    if not with_result:
        return f"{what} {len(group)}: no result recorded"
    wins = sum(1 for s in with_result if s.result_pct > 0)
    avg = sum(s.result_pct for s in with_result) / len(with_result)
    return (f"{what} {len(group)}: win rate {wins}/{len(with_result)} ({100.0 * wins / len(with_result):.0f}%), "
            f"avg {avg:+.1f}% {unit}")


def _top_labels(nearest: list) -> list:
    c = collections.Counter(lb for s in nearest for lb in s.labels)
    return c.most_common(3)


def summarize(query: Setup, nearest: list, searched: int, label: str = '') -> str:
    """ONE line: n similar, then taken trades (their P&L %) and refused / missed setups (the move afterwards) apart,
    each with its win rate and average, then the top labels"""
    sess = query.features.get('session', '')
    what = f"{len(nearest)} similar" + (f" labelled {label}" if label else '')
    taken = [s for s in nearest if s.outcome == 'taken']
    other = [s for s in nearest if s.outcome != 'taken']
    tops = []
    for lb, n in _top_labels(nearest):
        who = [s.short() for s in nearest if lb in s.labels][:2]
        tops.append(f"{lb} x{n} ({', '.join(who)})")
    where = f"{sess}, " if sess else ''
    return (f"{what} ({where}{searched} past setups searched): {_rate(taken, 'taken', 'P&L')}; "
            f"{_rate(other, 'refused/missed', 'afterwards')}; top labels: {'; '.join(tops) if tops else 'none'}")


def win_counts(nearest: list) -> tuple:
    """(wins, with a result) over every nearest setup that has one: taken (its P&L) and refused / missed (the move
    afterwards) together"""
    res = [s for s in nearest if s.result_pct is not None]
    return sum(1 for s in res if s.result_pct > 0), len(res)


def gate(nearest: list, min_n: int, skip_rate: float, half_rate: float, boost_rate: float = 0.0) -> tuple:
    """similar_setups 'gate': ('skip' | 'half' | 'boost' | 'none', the reason). Too few results: 'none'."""
    wins, n = win_counts(nearest)
    if n < min_n:
        return 'none', f"similar setups: {n} with a result (< {min_n})"
    rate = wins / n
    what = f"similar setups: {wins}/{n} won ({100.0 * rate:.0f}%)"
    if rate <= skip_rate:
        return 'skip', f"{what} <= {100.0 * skip_rate:.0f}% (similar_skip_win_rate)"
    if rate <= half_rate:
        return 'half', f"{what} <= {100.0 * half_rate:.0f}% (similar_half_win_rate): size x 0.5"
    if boost_rate > 0 and rate >= boost_rate:
        return 'boost', f"{what} >= {100.0 * boost_rate:.0f}% (similar_boost_win_rate)"
    return 'none', what


def summary_key(nearest: list) -> str:
    """The line's substance without prices or ages: changes only when n, a win count or the top labels change"""
    t = [s for s in nearest if s.outcome == 'taken' and s.result_pct is not None]
    o = [s for s in nearest if s.outcome != 'taken' and s.result_pct is not None]
    return '{}|{}/{}|{}/{}|{}'.format(len(nearest), sum(1 for s in t if s.result_pct > 0), len(t),
                                      sum(1 for s in o if s.result_pct > 0), len(o),
                                      ','.join(lb for lb, _n in _top_labels(nearest)))


def format_result(r: Result) -> str:
    q = r.query
    lines = [f"query: {q.ticker} {q.day} {q.time} ({q.outcome or 'flags'}): " +
             ', '.join(f"{k}={_fmt(v)}" for k, v in q.features.items()),
             f"days read: {', '.join(r.days) or 'none'}; not available: {', '.join(r.not_available)}", '']
    for i, s in enumerate(r.nearest, 1):
        lines.append(f"{i:2d}. d={s.distance:.2f} ({s.shared} shared) {s.ticker} {s.day} {s.time} {s.account} "
                     f"{s.outcome}: {s.result_text}")
        lines.append(f"    {s.narrative}")
        lines.append('    features: ' + ', '.join(f"{k}={_fmt(v)}" for k, v in s.features.items()))
        if s.labels or s.lessons:
            lines.append(f"    labels: {', '.join(s.labels) or '-'}; lessons: {' | '.join(s.lessons) or '-'}")
    lines += ['', r.summary]
    return '\n'.join(lines)


def _fmt(v):
    if isinstance(v, float):
        return f'{v:.4g}' if abs(v) < 1e5 else f'{v:.3g}'
    return repr(v) if v in ('', None) else str(v)


# ---------------------------------------------------------------------------------------------------- the trader hook

def row_features(row: dict, session: str, last: float | None, now: datetime.datetime | None = None) -> dict:
    """A SIP list row (the trader's pick) -> query features. % vs VWAP, SPY vs VWAP and the intraday RSI are not on
    the row: left out."""
    f = {}
    if session:
        f['session'] = session
    price = last or _num(row.get('Intraday_Last')) or _num(row.get('Close'))
    if price and price > 0:
        f['price'] = price
    # RSI_14 on the list is the daily RSI, the snapshot's rsi14 the intraday one: not the same source, left out
    for name, col in (('day_change_pct', 'Change'), ('toxicity', 'Toxicity')):
        v = _num(str(row.get(col, '')).rstrip('%'))
        if v is not None:
            f[name] = v
    hi = _num(row.get('Session_High'))
    if price and hi and hi > 0:
        f['from_high_pct'] = 100.0 * (price - hi) / hi
    mc = _cap_number(row.get('Market_Cap')) if row.get('Market_Cap') not in (None, '') else None
    if mc:
        f['market_cap'] = mc
    f['news_rating'] = str(row.get('News_Rating') or '')
    t = str(row.get('News_Hot_Time') or '')
    age = None
    if now is not None and re.match(r'^\d\d:\d\d', t):
        age = (now.hour * 60 + now.minute) - (int(t[:2]) * 60 + int(t[3:5]))
        age = age if age >= 0 else None
    f['news_age_min'] = age
    f.update(_employees.similar_features(row.get('Employees'), row.get('Sector'), row.get('Industry')))
    return f


BACKGROUND = True           # the hook's day loading runs in a thread (tests set False)
WARM_WAIT = 1.5             # seconds: the one wait per process, only when every day is cached


class TraderHook:
    """similar_setups 'log': one plain-words line per entry decision for the trader's ledger (event 'similar', shown in
    the cockpit's feed). prime(day), early in the trader's cycle, starts a background thread that loads the past days
    (setup cache $OSAvar/osa_similar/setups, else the exports); until it is done result() returns None. When every day
    of the window was already cached (warm), the first result() of the process may wait once, at most WARM_WAIT
    seconds; a cold load is never waited for. Each day's load fills its own event and library, so an old thread at a
    day rollover cannot mark the new day ready. Never raises, never changes a decision."""

    def __init__(self, exports=None, annotations=None, history=None, cache_dir=None, days: int = 5, k: int = 8):
        self.days, self.k = days, k
        self._args = (exports, annotations, history, cache_dir)
        self._day, self._thread = None, None
        self._box = {'ready': threading.Event(), 'lib': None, 'warm': False}
        self._waited = False

    def _load(self, day: datetime.date, box: dict, lib) -> None:
        """Fills `box` (this day's own) only"""
        try:
            lib = lib or Library(*self._args)
            past = _days_back(day, self.days)[:-1]
            for d in past:
                lib.day(d)
            prune_cache(lib.cache_dir, past[0] if past else day)
            box['lib'] = lib
        except Exception:       # noqa: BLE001 - the hook never stops the trader
            box['lib'] = None
        box['ready'].set()

    def prime(self, day: datetime.date) -> None:
        """Start loading the day's window (once per day); the trader calls it at the start of its cycle. Never raises."""
        try:
            if self._day == day:
                return
            box = {'ready': threading.Event(), 'lib': None, 'warm': False}
            lib = Library(*self._args)
            box['warm'] = all(lib.cached(d) for d in _days_back(day, self.days)[:-1])
            self._day, self._box = day, box         # the old day's box serves no one from here on
            if not BACKGROUND:                      # tests: load inline
                self._load(day, box, lib)
                return
            self._thread = threading.Thread(target=self._load, args=(day, box, lib), daemon=True,
                                            name='similar-setups')
            self._thread.start()
        except Exception:       # noqa: BLE001
            return

    start = prime

    def wait(self, timeout: float = 10.0) -> bool:
        return self._box['ready'].wait(timeout)

    def result(self, ticker: str, row: dict, session: str, last, now: datetime.datetime):
        """The Result, or None while loading"""
        try:
            self.prime(now.date())
            box = self._box
            if not box['ready'].is_set() and box['warm'] and not self._waited:
                self._waited = True                 # once per process, a warm cache only
                box['ready'].wait(WARM_WAIT)
            if not box['ready'].is_set() or box['lib'] is None:
                return None
            q = Setup(now.date().isoformat(), ticker, now.strftime('%H:%M'), now.hour * 60 + now.minute,
                      outcome='query', features=row_features(row, session, last, now))
            return search(box['lib'], q, k=self.k, days=self.days, include_same_day=False)
        except Exception:       # noqa: BLE001
            return None

    def line(self, ticker: str, row: dict, session: str, last, now: datetime.datetime) -> str | None:
        r = self.result(ticker, row, session, last, now)
        return r.summary if r else None


def prune_cache(cache_dir, oldest: datetime.date) -> None:
    """Cache files of days before the window (and stray tmp files) go: the cache is temporary"""
    if not cache_dir or not Path(cache_dir).is_dir():
        return
    for p in Path(cache_dir).iterdir():
        try:
            if p.name.startswith('.') and p.name.endswith('.tmp'):
                if (datetime.datetime.now().timestamp() - p.stat().st_mtime) > 3600:
                    p.unlink()
            elif p.suffix == '.json' and datetime.date.fromisoformat(p.stem) < oldest:
                p.unlink()
        except (OSError, ValueError):
            continue


_HOOKS: dict = {}


def hook_for(**kw) -> TraderHook:
    """One hook per data root and window in a process (the trader loop keeps its loaded days)"""
    key = tuple(sorted((k, str(v)) for k, v in kw.items()))
    if key not in _HOOKS:
        _HOOKS[key] = TraderHook(**kw)
    return _HOOKS[key]


FLAG_FEATURES = ('session', 'price', 'vs_vwap_pct', 'rsi', 'from_high_pct', 'day_change_pct', 'toxicity',
                 'market_cap', 'float_pct', 'news_rating', 'news_age_min', 'spy_vs_vwap_pct', 'spy_day_pct')


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description='Similar setups from the learning database (read only).')
    ap.add_argument('--ticker', default='')
    ap.add_argument('--day', help='YYYY-MM-DD (default today)')
    ap.add_argument('--time', default='', help='HH:MM ET: the ticker\'s decision at or before it is the query')
    ap.add_argument('--days', type=int, default=5, help='calendar days before --day to search (default 5)')
    ap.add_argument('-k', type=int, default=8, help='how many nearest setups (default 8)')
    ap.add_argument('--label', default='', help='only setups with this annotation / loss-cause label')
    ap.add_argument('--same-day', action='store_true', help='also the query day before its minute (default: past days only)')
    ap.add_argument('--all-decisions', action='store_true', help='every decision, not one per day + ticker')
    ap.add_argument('--exports', help='default $OSAdata/db/learning/export')
    ap.add_argument('--annotations', help='default $OSAdata/journal/losses/annotations.jsonl')
    ap.add_argument('--history', help='SIP run inputs, default $OSAdata/screeners/sip/reports/archive/history')
    ap.add_argument('--summary', action='store_true', help='the one summary line only')
    for name in FLAG_FEATURES:
        ap.add_argument('--' + name, dest=name, default=None)
    a = ap.parse_args(argv)
    day = datetime.date.fromisoformat(a.day) if a.day else datetime.date.today()
    minute = 24 * 60 - 1
    if a.time:
        if not re.match(r'^\d\d?:\d\d$', a.time):
            ap.error('--time is HH:MM')
        hh, mm = a.time.split(':')
        minute = int(hh) * 60 + int(mm)
    lib = Library(a.exports, a.annotations, a.history)
    q = query_from_db(lib, day, a.ticker, minute) if a.ticker and a.time else None
    q = dataclasses.replace(q, features=dict(q.features)) if q else \
        Setup(day.isoformat(), a.ticker or '-', _hhmm(minute), minute, outcome='flags')
    for name in FLAG_FEATURES:
        v = getattr(a, name)
        if v is None:
            continue
        if name in ('session', 'news_rating'):
            q.features[name] = v
        elif name == 'market_cap':
            q.features[name] = _cap_number(v)
        else:
            q.features[name] = _num(v)
    if not q.features and not a.label:
        ap.error('no setup: give --ticker/--day/--time of a decision in the learning DB, feature flags or --label')
    r = search(lib, q, k=a.k, days=a.days, label=a.label, include_same_day=a.same_day,
               per_event=not a.all_decisions)
    print(r.summary if a.summary else format_result(r))
    return 0


if __name__ == '__main__':
    sys.exit(main())
