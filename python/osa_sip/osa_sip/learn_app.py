# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA News Learning (Tk): the news learning records, read only. The DEV (osa_public) port of production's C++ window
cpp/osa_learn (osa_prod): the same tables, numbers and --dump text. Shows, for the days asked:

  Runners     each day's runners and dumps: when they moved, how far, and whether the news stack caught them (and
              how early)
  Misses      the runners the stack missed and why (no news, wrong rating, late, not the subject, gate block)
  Catalysts   the news by rating rule: how many ran, the mean move
  Phrases     the key words and phrases that come before ups and downs (phrases/ranked.json: top_up / top_down)
  Sources     the bars sources of the instant checks (Alpaca SIP, Yahoo, the Yahoo shadow): catch rate, false
              alarms, lag; then the news by feed and publisher

Production's window reads the learning OODB (db/news_learn_ingest) and falls back to the learn job's JSONL. DEV
reads the JSONL, the master copy the OODB is built from, with osa_news.learn.db (all Python, the owner 11/20: "it
stays all python for the DEV database code"): the same records, the first of each day and key. Re-read every minute
when the learn files change.

  automate/osa_learn_gui.sh [--data DIR] [--learn DIR] [--days N] [--day YYYY-MM-DD] [--dump] [--smoke]
"""
from __future__ import annotations

import datetime
import math
import os
import re
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .confidence_app import (HEADER_HEIGHT, ScoreTable, card_fonts, checked_text, draw_cards, dump_table, file_mtime,
                             is_num, jget, jnum, jstr, money, pal, read_json_file, setup_style, today)

WM_CLASS = 'osa_learn_tk'
TITLE = 'OSA News Learning'
VERSION = '1.0'
DESCRIPTION = 'OSA monitor: news learning database'
REPO = Path(__file__).resolve().parents[3]


def _learn_db():
    """osa_news.learn.db (python/osa_news), the learn records' reader."""
    news = str(REPO / 'python' / 'osa_news')
    if news not in sys.path:
        sys.path.insert(0, news)
    from osa_news.learn import db
    return db


# ----------------------------------------------------------- #
# Values (as the C++ S / Has / Pct / Num1)
# ----------------------------------------------------------- #

def S(r, k) -> str:
    return jstr(r, k)


def has(r, k) -> bool:
    return isinstance(r, dict) and r.get(k) is not None


def true(r, k) -> bool:
    return has(r, k) and r[k] is True


def pct(r, k) -> str:
    return '%+.1f%%' % jnum(r, k) if has(r, k) else '-'


def num1(r, k) -> str:
    return '%.1f' % jnum(r, k) if has(r, k) else '-'


def days_back(day: str, n: int) -> str:
    try:
        return (datetime.date.fromisoformat(day) - datetime.timedelta(days=n)).isoformat()
    except ValueError:
        return day


def median(v: list[float]) -> float:
    if not v:
        return math.nan
    v = sorted(v)
    h = len(v) // 2
    return v[h] if len(v) % 2 else (v[h - 1] + v[h]) / 2


# ----------------------------------------------------------- #
# std::sort, as libstdc++ does it (introsort + final insertion sort): the C++ window sorts the catalyst and
# publisher tallies by count with it, and equal counts keep its (not stable) order, so the dump is the same
# ----------------------------------------------------------- #

def cxx_sort(a: list, less) -> None:
    n = len(a)
    if n < 2:
        return

    def adjust_heap(first, hole, length, value):
        top, child = hole, hole
        while child < (length - 1) // 2:
            child = 2 * (child + 1)
            if less(a[first + child], a[first + child - 1]):
                child -= 1
            a[first + hole] = a[first + child]
            hole = child
        if length % 2 == 0 and child == (length - 2) // 2:
            child = 2 * (child + 1)
            a[first + hole] = a[first + child - 1]
            hole = child - 1
        parent = (hole - 1) // 2
        while hole > top and less(a[first + parent], value):
            a[first + hole] = a[first + parent]
            hole = parent
            parent = (hole - 1) // 2
        a[first + hole] = value

    def heap_sort(first, last):
        length = last - first
        if length >= 2:
            parent = (length - 2) // 2
            while True:
                adjust_heap(first, parent, length, a[first + parent])
                if parent == 0:
                    break
                parent -= 1
        while last - first > 1:
            last -= 1
            value = a[last]
            a[last] = a[first]
            adjust_heap(first, 0, last - first, value)

    def median_to_first(result, i, j, k):
        if less(a[i], a[j]):
            if less(a[j], a[k]):
                a[result], a[j] = a[j], a[result]
            elif less(a[i], a[k]):
                a[result], a[k] = a[k], a[result]
            else:
                a[result], a[i] = a[i], a[result]
        elif less(a[i], a[k]):
            a[result], a[i] = a[i], a[result]
        elif less(a[j], a[k]):
            a[result], a[k] = a[k], a[result]
        else:
            a[result], a[j] = a[j], a[result]

    def partition(first, last, pivot):
        while True:
            while less(a[first], a[pivot]):
                first += 1
            last -= 1
            while less(a[pivot], a[last]):
                last -= 1
            if not first < last:
                return first
            a[first], a[last] = a[last], a[first]
            first += 1

    def introsort(first, last, depth):
        while last - first > 16:
            if depth == 0:
                heap_sort(first, last)
                return
            depth -= 1
            mid = first + (last - first) // 2
            median_to_first(first, first + 1, mid, last - 1)
            cut = partition(first + 1, last, first)
            introsort(cut, last, depth)
            last = cut

    def linear_insert(last):
        val = a[last]
        nxt = last - 1
        while less(val, a[nxt]):
            a[last] = a[nxt]
            last = nxt
            nxt -= 1
        a[last] = val

    def insertion_sort(first, last):
        for i in range(first + 1, last):
            if less(a[i], a[first]):
                val = a[i]
                a[first + 1:i + 1] = a[first:i]
                a[first] = val
            else:
                linear_insert(i)

    introsort(0, n, (n.bit_length() - 1) * 2)
    if n > 16:
        insertion_sort(0, 16)
        for i in range(16, n):
            linear_insert(i)
    else:
        insertion_sort(0, n)


# ----------------------------------------------------------- #
# The records
# ----------------------------------------------------------- #

_DATE = re.compile(r'\s*([+-]?\d{1,4})-\s*([+-]?\d{1,2})-\s*([+-]?\d{1,2})')
_TIME = re.compile(r'\s*([+-]?\d{1,2})(?::\s*([+-]?\d{1,2})(?::\s*([+-]?\d{1,2}))?)?')


def iso_us(s: str) -> int:
    """'YYYY-MM-DDTHH:MM:SS...' as microseconds, the zone ignored (osa_learn_ingest.cpp iso_us); 0 when no date."""
    m = _DATE.match(s) if len(s) >= 10 else None
    if not m:
        return 0
    hms = [0, 0, 0]
    if len(s) >= 19:
        t = _TIME.match(s, 11)
        if t:
            hms = [int(x) if x else 0 for x in t.groups()]
    try:
        y, mo, d = (int(x) for x in m.groups())
        days = (datetime.date(y, 1, 1).toordinal() - datetime.date(1970, 1, 1).toordinal()
                + (datetime.date(y + (mo - 1) // 12, (mo - 1) % 12 + 1, 1)
                   - datetime.date(y, 1, 1)).days + d - 1)
    except ValueError:
        return 0
    return (days * 86400 + hms[0] * 3600 + hms[1] * 60 + hms[2]) * 1000000


def event_us(r: dict) -> int:
    """A record's event time in the learning database's by_day index: its time, first5, published or checked
    (the first string), else its day."""
    for f in ('time', 'first5', 'published', 'checked'):
        v = r.get(f)
        if isinstance(v, str) and v:
            return iso_us(v)
    day = r.get('day')
    return iso_us(day) if isinstance(day, str) else 0

class LearnState:
    def __init__(self, learn, days: int = 30):
        self.learn, self.n_days = str(learn), max(1, int(days))
        self.days: list[str] = []                 # the days with records, oldest first
        self.by_day: dict[str, list[dict]] = {}
        self.ranked = None                        # phrases/ranked.json
        self.source = ''
        self.newest = ''
        self.stamp = None
        self.loaded = 0.0

    def stamp_now(self):
        """The newest change of the learn files (the runners folder, its files, ranked.json)."""
        runners = os.path.join(self.learn, 'runners')
        m = max(file_mtime(runners), file_mtime(os.path.join(self.learn, 'phrases', 'ranked.json')))
        try:
            m = max([m] + [file_mtime(os.path.join(runners, n)) for n in os.listdir(runners)])
        except OSError:
            pass
        return m

    def newest_day(self) -> str:
        """The newest day of the learn JSONL (the query range ends there)."""
        try:
            names = os.listdir(os.path.join(self.learn, 'runners'))
        except OSError:
            return ''
        return max([n[:10] for n in names if len(n) == 16 and n[10:] == '.jsonl'], default='')

    def load(self, force: bool = False) -> bool:
        """Re-reads when the learn files changed; True when it did."""
        s = self.stamp_now()
        self.loaded = time.time()
        if not force and s == self.stamp:
            return False
        self.stamp = s
        self.newest = self.newest_day()
        to = self.newest or today()
        frm = days_back(to, self.n_days - 1)
        recs = _learn_db().scan(self.learn, **{'from': frm, 'to': to})
        self.source = f"JSONL {self.learn} (DEV: osa_news.learn.db, the master copy)"
        self.by_day = {}
        for r in recs:
            self.by_day.setdefault(S(r, 'day'), []).append(r)
        # in the learning database's by_day order (production's window reads it): the day, the event time, then the
        # order read (its sequence number)
        self.by_day = {d: [r for _t, _i, r in sorted(((event_us(r), i, r) for i, r in enumerate(v)),
                                                     key=lambda x: (x[0], x[1]))]
                       for d, v in sorted(self.by_day.items())}
        self.days = [d for d in self.by_day if d]
        self.ranked = read_json_file(os.path.join(self.learn, 'phrases', 'ranked.json'))
        return True

    def of(self, day: str, types: tuple) -> list[dict]:
        """The records of a day ('' = every day), of the given types."""
        out = []
        for d, recs in self.by_day.items():
            if day and d != day:
                continue
            out += [r for r in recs if S(r, 'type') in types]
        return out


# ----------------------------------------------------------- #
# The tables (also --dump)
# ----------------------------------------------------------- #

def runner_rows(st: LearnState, day: str):
    rows, colours = [], []
    for r in st.of(day, ('runner', 'dump')):
        runner, caught = S(r, 'type') == 'runner', true(r, 'caught')
        by = S(r, 'caught_by')
        rows.append([S(r, 'day'), S(r, 'symbol'), S(r, 'session'), S(r, 'label'), pct(r, 'peak_pct'),
                     pct(r, 'extreme_pct'), S(r, 'first5_et'), S(r, 'first10_et'), S(r, 'peak_et'),
                     ('yes' + (f" ({by})" if by else '') if caught else 'no') if runner else '-',
                     num1(r, 'lead_min'), S(r, 'm15_news_rating'), S(r, 'ledger_status'), money(jnum(r, 'dollars')),
                     S(r, 'price_bucket')])
        colours.append(pal.down if not runner else (pal.up if caught else pal.text))
    return rows, colours


def miss_rows(st: LearnState, day: str):
    rows, colours = [], []
    for r in st.of(day, ('miss', 'false_alarm')):
        miss = S(r, 'type') == 'miss'
        rows.append([S(r, 'day'), S(r, 'symbol'), S(r, 'session'), 'missed runner' if miss else 'false alarm',
                     S(r, 'reason') if miss else S(r, 'rating') + ' / ' + S(r, 'rule'),
                     S(r, 'stage') if miss else S(r, 'source'), pct(r, 'peak_pct' if miss else 'max_up_close'),
                     S(r, 'detail') if miss else S(r, 'title'), S(r, 'price_bucket')])
        colours.append(pal.down if miss else pal.warn)
    return rows, colours


class Tally:
    __slots__ = ('n', 'ran', 'move', 'moves', 'symbols')

    def __init__(self):
        self.n = self.ran = self.moves = 0
        self.move = 0.0
        self.symbols: set = set()


def _by_count(tallies: dict) -> list:
    """The tallies by count, most first (std::sort over the std::map's key order)."""
    v = sorted(tallies.items(), key=lambda kv: kv[0].encode('utf-8'))
    cxx_sort(v, lambda x, y: x[1].n > y[1].n)
    return v


def catalyst_rows(st: LearnState, day: str):
    by: dict[str, Tally] = {}
    for r in st.of(day, ('news',)):
        t = by.setdefault(S(r, 'rating') + '|' + S(r, 'rule'), Tally())
        t.n += 1
        t.ran += jnum(r, 'runner') > 0
        if has(r, 'path_up_60'):
            t.move += jnum(r, 'path_up_60')
            t.moves += 1
        t.symbols.add(S(r, 'symbol'))
    rows, colours = [], []
    for key, t in _by_count(by):
        rating, _bar, rule = key.partition('|')
        rows.append([rating, rule, str(t.n), str(len(t.symbols)), str(t.ran), '%.1f%%' % (100.0 * t.ran / max(1, t.n)),
                     '%+.1f%%' % (t.move / t.moves) if t.moves else '-'])
        colours.append(pal.up if t.ran * 5 >= t.n and t.n >= 5 else pal.text)
    return rows, colours


def phrase_rows(st: LearnState):
    rows, colours = [], []
    for side in ('top_up', 'top_down'):
        lst = jget(st.ranked, side)
        if not isinstance(lst, list):
            continue
        up = side == 'top_up'
        for r in lst:
            rules = []
            if has(r, 'rules') and isinstance(r['rules'], list):
                rules = [x[0] for x in r['rules'] if isinstance(x, list) and x and isinstance(x[0], str)]
            rows.append(['up' if up else 'down', S(r, 'phrase'), '%.0f' % jnum(r, 'n'), '%.0f' % jnum(r, 'symbols'),
                         '%.0f' % jnum(r, 'up' if up else 'down'), '%.3f' % jnum(r, 'p_up' if up else 'p_down'),
                         '%.2f' % jnum(r, 'lift_up' if up else 'lift_down'), pct(r, 'mean_move'),
                         num1(r, 'mean_lead5_min'),
                         '%.0f%%' % (100 * jnum(r, 'rating_agrees')) if has(r, 'rating_agrees') else '-',
                         ', '.join(rules)])
            colours.append(pal.up if up else pal.down)
    return rows, colours


def source_rows(st: LearnState, day: str):
    """The instant checks by bars source: checks, provisional, ran within 2 h, flagged by the 5 minute volume
    (>= 5x), caught, catch rate, false alarms, median lag; then the news by feed / publisher."""
    by: dict[str, dict] = {}

    def add(s, c, va, lag):
        ran = true(c, 'ran')
        flagged = is_num(va) and va >= 5.0
        s['checks'] += 1
        s['ran'] += ran
        s['flagged'] += flagged
        s['caught'] += flagged and ran
        s['provisional'] += true(c, 'provisional')
        if is_num(lag):
            s['lags'].append(float(lag))

    def side(name):
        return by.setdefault(name, {'checks': 0, 'ran': 0, 'flagged': 0, 'caught': 0, 'provisional': 0, 'lags': []})
    for c in st.of(day, ('check',)):
        add(side('primary: ' + S(c, 'source')), c, c.get('va5'), c.get('lag_sec'))
        if has(c, 'shadow_va5') or has(c, 'shadow_lag_sec'):
            add(side('shadow: yahoo'), c, c.get('shadow_va5'), c.get('shadow_lag_sec'))
    rows, colours = [], []
    for name in sorted(by, key=lambda k: k.encode('utf-8')):
        s = by[name]
        lag = median(s['lags'])
        rows.append([name, str(s['checks']), str(s['provisional']), str(s['ran']), str(s['flagged']), str(s['caught']),
                     '%.0f%%' % (100.0 * s['caught'] / s['ran']) if s['ran'] else '-', str(s['flagged'] - s['caught']),
                     '-' if math.isnan(lag) else '%.0f s' % lag])
        colours.append(pal.text)
    pub: dict[str, Tally] = {}
    for r in st.of(day, ('news',)):
        t = pub.setdefault(S(r, 'source') + ' / ' + S(r, 'publisher'), Tally())
        t.n += 1
        t.ran += jnum(r, 'runner') > 0
    for key, t in _by_count(pub):
        rows.append(['news: ' + key, str(t.n), '', str(t.ran), '', '', '%.0f%%' % (100.0 * t.ran / max(1, t.n)),
                     '', ''])
        colours.append(pal.muted)
    return rows, colours


RUNNER_COLS = [('Day', 11), ('Ticker', 8), ('Session', 8), ('Label', 15), ('Peak', -8), ('Extreme', -8), ('+5%', 6),
               ('+10%', 6), ('Peak at', 7), ('Caught', 18), ('Lead min', -8), ('News 15 min', 11), ('Trader', 9),
               ('Dollars', -13), ('Price', 7)]
MISS_COLS = [('Day', 11), ('Ticker', 8), ('Session', 8), ('Kind', 13), ('Reason', 22), ('Stage', 10), ('Move', -8),
             ('Detail', 60), ('Price', 7)]
CATALYST_COLS = [('Rating', 11), ('Rule', 32), ('News', -7), ('Tickers', -8), ('Ran', -6), ('Ran %', -7),
                 ('Mean up 60 min', -14)]
PHRASE_COLS = [('Side', 6), ('Phrase', 36), ('N', -6), ('Tickers', -8), ('Hits', -6), ('P', -7), ('Lift', -6),
               ('Mean move', -10), ('Lead 5% min', -11), ('Rating agrees', -13), ('Rules', 40)]
SOURCE_COLS = [('Source', 40), ('Checks', -8), ('Provisional', -11), ('Ran', -6), ('Flagged 5x', -10), ('Caught', -8),
               ('Catch rate', -10), ('False alarms', -12), ('Median lag', -10)]

TABLES = [('Runners', RUNNER_COLS, lambda st, d: runner_rows(st, d)),
          ('Misses', MISS_COLS, lambda st, d: miss_rows(st, d)),
          ('Catalysts', CATALYST_COLS, lambda st, d: catalyst_rows(st, d)),
          ('Phrases', PHRASE_COLS, lambda st, d: phrase_rows(st)),
          ('Sources', SOURCE_COLS, lambda st, d: source_rows(st, d))]


def dump(st: LearnState, day: str = '') -> str:
    """--dump: the tables as text (no window), as the C++ osa_learn --dump."""
    out = [f"osa_learn: {st.source}, {len(st.days)} days ({st.days[0] if st.days else '-'} .. "
           f"{st.days[-1] if st.days else '-'}), shown: {day or 'every day'}\n"]
    for name, cols, rows_of in TABLES:
        out.append(dump_table(name, cols, rows_of(st, day)[0]))
    return ''.join(out)


def header_cards(st: LearnState, day: str) -> list:
    runners, misses = st.of(day, ('runner',)), st.of(day, ('miss',))
    caught = sum(1 for r in runners if true(r, 'caught'))
    leads = [jnum(r, 'lead_min') for r in runners if has(r, 'lead_min')]
    reasons: dict[str, int] = {}
    for m in misses:
        reasons[S(m, 'reason')] = reasons.get(S(m, 'reason'), 0) + 1
    top = sorted(((-n, k.encode('utf-8'), k) for k, n in reasons.items()))
    lead = median(leads)
    when = f"{len(st.days)} days" if not day else day
    lines = [f"{k} {-n}" for n, _b, k in top[:3]]
    return [
        (f"Runners ({when})", str(len(runners)), pal.text,
         [f"{len(st.of(day, ('dump',)))} dumps", f"{len(st.of(day, ('surge',)))} volume surges",
          f"{len(st.of(day, ('news',)))} news items measured"]),
        ('Caught by the news stack', '%.0f%%' % (100.0 * caught / len(runners)) if runners else '-',
         pal.up if caught * 2 >= len(runners) else pal.down,
         [f"{caught} of {len(runners)} runners",
          'no lead time yet' if math.isnan(lead) else 'median lead %.0f min before the +5%%' % lead]),
        ('Missed', str(len(misses)), pal.up if not misses else pal.down, lines or ['nothing missed']),
        ('False alarms', str(len(st.of(day, ('false_alarm',)))), pal.warn,
         [f"{len(st.of(day, ('check',)))} instant checks",
          'from the learning database' if st.source.startswith('database') else 'from the learn JSONL (master copy)']),
    ]


class App(tk.Tk):
    def __init__(self, learn, days: int = 30, day: str | None = None):
        super().__init__(className=WM_CLASS)
        from .window_icon import set_window_icon
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.title(TITLE)
        self.geometry('1500x940')
        self.configure(background=pal.bg)
        setup_style(self)
        self.st = LearnState(learn, days)
        self.st.load(True)
        self.shown = day or (self.st.days[-1] if self.st.days else '')
        self.fonts = card_fonts(self)
        self._build()
        self.fill()
        self._timer = self.after(60_000, self._tick)

    def _build(self):
        self.header = tk.Canvas(self, height=HEADER_HEIGHT, background=pal.bg, highlightthickness=0)
        self.header.pack(fill='x')
        self.header.bind('<Configure>', lambda _e: self.draw_header())
        bar = ttk.Frame(self, padding=(10, 4))
        bar.pack(fill='x')
        ttk.Label(bar, text='Day').pack(side='left')
        self.day_box = ttk.Combobox(bar, state='readonly', width=16)
        self.day_box.pack(side='left', padx=4)
        self.day_box.bind('<<ComboboxSelected>>', lambda _e: self.pick_day())
        ttk.Label(bar, style='Muted.TLabel',
                  text='Read only. The learn job writes the records after each session; phrases are ranked over every '
                       'day learned.').pack(side='left', padx=12, fill='x', expand=True)
        self.status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self.book = ttk.Notebook(self)
        self.book.pack(fill='both', expand=True, padx=6, pady=6)
        self.tables = []
        for name, cols, _rows in TABLES:
            t = ScoreTable(self.book, cols)
            self.book.add(t, text=name)
            self.tables.append(t)

    def draw_header(self):
        draw_cards(self.header, header_cards(self.st, self.shown), 200, self.fonts)

    def fill(self):
        values = [f"Every day ({len(self.st.days)})"] + list(reversed(self.st.days))
        self.day_box.configure(values=values)
        if self.shown and self.shown not in self.st.days:
            self.shown = ''
        self.day_box.current(values.index(self.shown) if self.shown else 0)
        for i, (name, _cols, rows_of) in enumerate(TABLES):
            rows, colours = rows_of(self.st, self.shown)
            self.tables[i].set_rows(rows, colours)
            self.book.tab(i, text=f"{name} ({len(rows)})")
        self.draw_header()
        self.update_status()

    def pick_day(self):
        i = self.day_box.current()
        self.shown = '' if i <= 0 else self.day_box.get()
        self.fill()

    def update_status(self):
        self.status.configure(text=f"{self.st.source}   checked {checked_text(self.st.loaded)} "
                                   f"(every minute, read only)"
                                   f"   {len(self.st.days)} days")

    def _tick(self):
        if self.st.load():
            self.fill()
        else:
            self.update_status()
        self._timer = self.after(60_000, self._tick)


def learn_dir(data=None, learn=None) -> str:
    """--learn, else $OSA_LEARN_OUT, else <data>/learn (as the C++ window)."""
    if learn:
        return learn
    if os.environ.get('OSA_LEARN_OUT'):
        return os.environ['OSA_LEARN_OUT']
    from .config import default_data_dir
    return os.path.join(str(data or default_data_dir()), 'learn')


def state_for(learn, days: int = 30) -> LearnState:
    st = LearnState(learn, days)
    st.load(True)
    return st


def run(learn, days=30, day=None) -> int:
    App(learn, days, day).mainloop()
    return 0


def smoke(learn, days=30, day=None) -> int:
    """Opens the window, draws it once and closes (the headless start test)."""
    app = App(learn, days, day)
    app.update()
    app.destroy()
    return 0
