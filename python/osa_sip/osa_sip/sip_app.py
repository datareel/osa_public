# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA stocks in play (Tk): the SIP page (ocacore.com/stocks/sip/) as a desktop window, the DEV port of osa_prod's
C++ cpp/osa_sip/osa_sip.cpp (version 0.11). Read only, from the same files the website shows (screeners/sip/reports):

  Pre-market / Day / After-hours / Overnight top 10   sip_daytrade_top10_<phase>.csv
      with each session's chart charts/sip_daytrade_summary_<phase>.png
  Blended                                             sip_daytrade_top10.csv and charts/sip_daytrade_summary.png
  Pre-market / Intraday / After-hours gainers         sip_movers_<phase>.csv

The tabs follow the clock as the page does: the live session first (overnight 8 PM - 4 AM ET on Sunday to Thursday
nights; outside the sessions the after-hours list), then the others in time order, Blended, then the gainers. Each
session tab says whether its list is the active session's or the last one, from the run stamp the website reads. The
files are checked every 5 seconds and re-read when they change. Double-click (or Enter on) a ticker, or Buy long /
Sell short, to open DEV's manual order window (automate/osa_manual_trade_gui.sh gui --ticker T --side S): it only
starts filled in, its own checks and confirmation are unchanged, and this window never places an order.

  automate/osa_sip_gui.sh [--data=DIR] [--dump] [--dump-cone] [--smoke] [--version]   (or python/osa_sip/osa_sip_app.py)

The chart pane shows the session's chart, the selected pick's candles, or (2026-11-24) the selected pick's forecast
cone: osa_sip_cone's chart of the pick (forecast/charts/sip_forecast_<TICKER>_<phase>.png, the newest cone run of the
tab's session) and, in the pick's detail, the cone in words from that run's sip_forecast_<stamp>.json (internal, not
advice).

`--dump` prints the same text as the C++ `osa_sip --dump` for the same files, `--dump-cone` the same as its
`--dump-cone`.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

VERSION = '0.11'
DESCRIPTION = 'OSA monitor: stocks in play (the SIP page)'
WM_CLASS = 'osa_sip_tk'
CONE_WM_CLASS = 'osa_sip_cone_tk'   # started with --chart=cone (the launcher's Forecast Cone): its own task bar entry
TITLE = 'OSA stocks in play'
REPO = Path(__file__).resolve().parents[3]           # the osa_public checkout


# ----------------------------------------------------------------------------------------------------------------
# C library behaviour the C++ relies on
# ----------------------------------------------------------------------------------------------------------------
_FLOAT = re.compile(r'\s*([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan))', re.IGNORECASE)


def atof(s) -> float:
    """C atof: the longest number at the start of s, 0 when there is none"""
    m = _FLOAT.match(s or '')
    if not m:
        return 0.0
    try:
        return float(m.group(1))
    except ValueError:
        return 0.0


def atol(s) -> int:
    m = re.match(r'\s*([+-]?\d+)', s or '')
    return int(m.group(1)) if m else 0


def c_wday(lt: time.struct_time) -> int:
    """struct tm's tm_wday (0 = Sunday) from Python's (0 = Monday)"""
    return (lt.tm_wday + 1) % 7


def file_mtime(path) -> int:
    try:
        return int(os.stat(path).st_mtime)
    except OSError:
        return 0


def pick(new: str, old: str) -> str:
    """osadb::Pick: new when it exists, else old when that exists, else new"""
    if os.path.exists(new):
        return new
    if os.path.exists(old):
        return old
    return new


def default_data_root() -> str:
    """DefaultDataRoot(): $OSA_DATA, else ~/osa_data"""
    env = os.environ.get('OSA_DATA')
    if env:
        return env
    return os.path.join(os.environ.get('HOME') or '.', 'osa_data')


def read_csv_file(path) -> list:
    """score_widgets.h ReadCsvFile: rows of name -> text (quoted fields with commas and "" inside); a row with fewer
    than 2 fields is skipped, a short row lacks the missing names"""
    try:
        with open(path, 'rb') as f:
            t = f.read().decode('utf-8', 'surrogateescape')
    except OSError:
        return []
    table = [[]]
    field = []
    quoted = False
    i, n = 0, len(t)
    while i < n:
        c = t[i]
        if quoted:
            if c == '"' and i + 1 < n and t[i + 1] == '"':
                field.append('"')
                i += 1
            elif c == '"':
                quoted = False
            else:
                field.append(c)
        elif c == '"':
            quoted = True
        elif c == ',':
            table[-1].append(''.join(field))
            field = []
        elif c == '\n' or c == '\r':
            if c == '\r' and i + 1 < n and t[i + 1] == '\n':
                i += 1
            table[-1].append(''.join(field))
            field = []
            table.append([])
        else:
            field.append(c)
        i += 1
    if field or table[-1]:
        table[-1].append(''.join(field))
    head = table[0]
    rows = []
    for r in table[1:]:
        if len(r) < 2:
            continue
        row = {}
        for k in range(min(len(head), len(r))):
            row[head[k]] = r[k]
        rows.append(row)
    return rows


def csv_str(r: dict, key: str) -> str:
    return r.get(key, '')


def out_text(s: str) -> str:
    """Text for stdout as the C++ prints it (bytes that are not UTF-8 go through unchanged)"""
    return s


# ----------------------------------------------------------------------------------------------------------------
# tech_check.h: the technical gate's record on the SIP lists, the trader's last technical refusal
# ----------------------------------------------------------------------------------------------------------------
def news_configured(root: str) -> bool:
    """A news database, or the news keys in the encrypted secrets store (12/10/2026: no plaintext key file)."""
    home, store = os.environ.get('HOME'), os.environ.get('DRSECRETS_DIR')
    store = store or (home + '/.drsecrets' if home else '')
    return bool(file_mtime(pick(root + '/db/news/store', root + '/news/store')) or
                file_mtime(root + '/news/hot/hot_list.json') or
                (store and file_mtime(store + '/drtrade_secrets.ehd')))


NEWS_NOT_CONFIGURED = ("News not configured - see docs/automation/osa_news_manager.md (the desktop apps need your own "
                       "news keys); the technical checks below work without it.")


def today() -> str:
    return time.strftime('%Y-%m-%d', time.localtime())


def tech_evening(t: float) -> str:
    d = time.localtime(t)
    if d.tm_hour < 4:
        d = time.localtime(t - 24 * 3600)
    return time.strftime('%Y-%m-%d', d)


def trader_event_file(root: str, api: str, mode: str, day: str, side: str) -> str:
    if side == 'night':
        return f"{root}/trading/{api}/{mode}/night/{day}.jsonl"
    return f"{root}/trading/{api}/{mode}/{day}{'_short' if side == 'short' else ''}.jsonl"


def _jval(j: dict, key: str, default=''):
    v = j.get(key, default)
    return v if isinstance(v, str) else default


def last_tech_refusal(root: str, ticker: str, mode: str = 'paper') -> str:
    found = ''
    for side in ('long', 'night'):
        day = tech_evening(time.time()) if side == 'night' else today()
        try:
            f = open(trader_event_file(root, 'webull', mode, day, side), encoding='utf-8', errors='replace')
        except OSError:
            continue
        with f:
            for line in f:
                if '"refused"' not in line or ticker not in line:
                    continue
                try:
                    j = json.loads(line, parse_constant=_no_constant)
                except ValueError:
                    continue
                if not isinstance(j, dict) or _jval(j, 'event') != 'refused' or _jval(j, 'ticker') != ticker:
                    continue
                why = _jval(j, 'reason')
                if why.startswith('technical') or why.startswith('insufficient technical'):
                    found = _jval(j, 'time') + '  ' + why
    return found


def _no_constant(name):
    raise ValueError(name)            # nlohmann::json refuses NaN / Infinity


def tech_lists(root: str) -> list:
    inside = pick(root + '/var/internal', root + '/proc/internal') + '/screeners/sip/reports/'
    night = pick(root + '/var/osa_sip/night', root + '/proc/osa_sip/night')
    return [('Overnight top 10', night + '/sip_daytrade_top10_night_full.csv'),
            ('Pre-market top 10', inside + 'sip_daytrade_top10_pre.csv'),
            ('Day top 10', inside + 'sip_daytrade_top10_regular.csv'),
            ('After-hours top 10', inside + 'sip_daytrade_top10_post.csv'),
            ('Blended', inside + 'sip_daytrade_top10.csv')]


def tech_rows(root: str, ticker: str) -> list:
    out = []
    for label, path in tech_lists(root):
        for r in read_csv_file(path):
            if csv_str(r, 'Ticker') == ticker and csv_str(r, 'Tech_Checks'):
                out.append((label, r))
    return out


TECH_NAMES = {'vwap': 'VWAP', 'hold': 'holding gains', 'rvol': 'RVOL', 'higher_lows': 'higher lows',
              'extension': 'extension vs ADR', 'rsi': 'RSI', 'trend': 'daily trend'}


def tech_text(r: dict) -> str:
    checks = csv_str(r, 'Tech_Checks')
    if not checks:
        return 'no technical check recorded (a list written before the gate)\n'
    passed = csv_str(r, 'Tech_Pass') == 'True'
    out = (f"LISTED - technical check passed ({csv_str(r, 'Tech_Passed')})\n" if passed
           else f"REFUSED - {csv_str(r, 'Tech_Refusal')}\n")
    out += 'Checks: '
    parts = checks.split(';')
    if checks.endswith(';'):
        parts = parts[:-1]                 # std::getline gives no empty last part
    for part in parts:
        if '=' not in part:
            continue
        k, v = part.split('=', 1)
        out += TECH_NAMES.get(k, k) + (' pass' if v == 'pass' else ' FAIL' if v == 'fail' else ' no data') + '   '
    out += '\nWhy: ' + csv_str(r, 'Tech_Reasons') + '\n'
    news, tech = csv_str(r, 'News_Points'), csv_str(r, 'Tech_Points')
    if news or tech:
        out += f"Score points: news {news}, technical {tech}\n"
    return out


# ----------------------------------------------------------------------------------------------------------------
# The page's sessions and tabs (sip/index.php)
# ----------------------------------------------------------------------------------------------------------------
class Session:
    def __init__(self, key, name, list_label, gainers_label, start, end):
        self.key, self.name, self.list_label, self.gainers_label = key, name, list_label, gainers_label
        self.start, self.end = start, end


SESSIONS = [
    Session('pre', 'pre-market', 'Pre-market top 10', 'Pre-market gainers', 240, 570),
    Session('regular', 'intraday', 'Day top 10', 'Intraday gainers', 570, 960),
    Session('post', 'after-hours', 'After-hours top 10', 'After-hours gainers', 960, 1200),
    Session('night', 'overnight', 'Overnight top 10', '', 1200, 240),
]


def in_night(d: time.struct_time) -> bool:
    m, wd = d.tm_hour * 60 + d.tm_min, c_wday(d)
    return (m >= 1200 and (wd == 0 or 1 <= wd <= 4)) or (m < 240 and 1 <= wd <= 5)


def evening_of(t: float) -> str:
    d = time.localtime(t)
    if d.tm_hour * 60 + d.tm_min < 240:
        d = time.localtime(t - 24 * 3600)
    return time.strftime('%Y-%m-%d', d)


def session_order(now: float) -> list:
    """osa_sip_session_order(): the live session first, then the others in time order"""
    d = time.localtime(now)
    m, first = d.tm_hour * 60 + d.tm_min, 2
    if in_night(d):
        first = 3
    elif 1 <= c_wday(d) <= 5:
        for i in range(3):
            if SESSIONS[i].start <= m < SESSIONS[i].end:
                first = i
    return [(first + k) % 4 for k in range(4)]


_RUN = re.compile(r'osa-sip-run phase=\w+ epoch=(\d+)')


def run_time(fragment: str) -> int:
    """The run stamp the screener writes first in a fragment, else the file's time; 0 when it is missing"""
    try:
        with open(fragment, 'rb') as f:
            line = f.readline().decode('utf-8', 'replace').rstrip('\n')
    except OSError:
        return 0
    m = _RUN.search(line)
    if m:
        return int(m.group(1))
    return file_mtime(fragment)


def stamp_text(t: float) -> str:
    s = time.strftime('%a %b %e, %Y %l:%M %p ET', time.localtime(t))
    while '  ' in s:
        s = s.replace('  ', ' ', 1)
    return s


def session_status(s: Session, run: int, now: float) -> tuple:
    """osa_sip_session_status(): ('Active <name> session, as of ...' or 'Last <name> session, from ...', active)"""
    if not run:
        return '', False

    def inside(t):
        d = time.localtime(t)
        if s.key == 'night':
            return in_night(d)
        m = d.tm_hour * 60 + d.tm_min
        return 1 <= c_wday(d) <= 5 and s.start <= m < s.end

    same = (evening_of(run) == evening_of(now) if s.key == 'night'
            else evening_of(run + 4 * 3600) == evening_of(now + 4 * 3600))
    active = inside(now) and inside(run) and same
    return (('Active ' if active else 'Last ') + s.name + ' session, ' + ('as of ' if active else 'from ') +
            stamp_text(run)), active


# ----------------------------------------------------------------------------------------------------------------
# The tables (kind: i int, s text, m money, p pct, P pct of a probability, b big number, n number,
# T the technical gate, Q the score's news / technical points, N the news)
# ----------------------------------------------------------------------------------------------------------------
LIST_COLS = [
    ('Ticker', 8, 'Ticker', 's'), ('#', 4, 'DT_Rank', 'i'), ('Score', -6, 'Day_Trade_Score', 'n'),
    ('Tech', 10, '', 'T'), ('News / tech pts', -14, '', 'Q'),
    ('Price', -9, 'Reference_Price', 'm'), ('Move', -8, 'Session_Move', 'p'), ('Buy', -9, 'Buy_Start', 'm'),
    ('Add', -9, 'Add_Price', 'm'), ('Stop', -9, 'Stop_Exit', 'm'), ('Target 1', -9, 'Sell_Target_1', 'm'),
    ('Target 2', -9, 'Sell_Target_2', 'm'), ('Target 3', -9, 'Sell_Target_3', 'm'), ('Peak', -9, 'Sell_Target_4', 'm'),
    ('R:R', -6, 'Reward_Risk', 'n'), ('Company', 30, 'Company', 's')]
NIGHT_COLS = [
    ('Ticker', 8, 'Ticker', 's'), ('#', 4, 'DT_Rank', 'i'), ('Score', -6, 'Night_Score', 'i'),
    ('Tech', 10, '', 'T'), ('News / tech pts', -14, '', 'Q'),
    ('Run prob', -8, 'Run_Prob', 'P'), ('News', 50, '', 'N'), ('Price', -9, 'Reference_Price', 'm'),
    ('Move', -8, 'Session_Move', 'p'), ('Buy', -9, 'Buy_Start', 'm'), ('Stop', -9, 'Stop_Exit', 'm'),
    ('Target 1', -9, 'Sell_Target_1', 'm'), ('Target 2', -9, 'Sell_Target_2', 'm')]
MOVERS_COLS = [
    ('Ticker', 8, 'Ticker', 's'), ('#', 4, 'Rank', 'i'), ('Change', -8, 'Change', 'p'), ('Price', -9, 'Price', 'm'),
    ('Rel. volume', -10, 'Rel_Volume', 'n'), ('Gap', -8, 'Gap', 'p'), ('Avg volume', -11, 'Avg_Volume', 'b'),
    ('Market cap', -11, 'Market_Cap', 'b'), ('Company', 34, 'Company', 's')]
POST_COLS = [
    ('Ticker', 8, 'Ticker', 's'), ('#', 4, 'Rank', 'i'), ('After-hours change', -17, 'Change', 'p'),
    ('After-hours price', -16, 'Price', 'm'), ('After-hours volume', -17, 'AH_Volume', 'b'),
    ('Day change', -10, 'Day_Change', 'p'), ('Avg volume', -11, 'Avg_Volume', 'b'),
    ('Market cap', -11, 'Market_Cap', 'b'), ('Company', 30, 'Company', 's')]


def cell(r: dict, col) -> str:
    _title, _width, key, kind = col
    raw = csv_str(r, key) if key else ''
    if kind == 'N':
        rating, title, rule = csv_str(r, 'News_Hot_Rating'), csv_str(r, 'News_Hot_Title'), csv_str(r, 'News_Hot_Rule')
        if not title and rule and not rule.startswith('no rule'):
            title = '(' + rule + ')'
        return csv_str(r, 'Sources') if not rating else rating + ': ' + title
    if kind == 'T':
        passed, n = csv_str(r, 'Tech_Pass'), csv_str(r, 'Tech_Passed')
        if not passed:
            return 'n/a'
        return ('pass ' if passed == 'True' else 'refused ') + n
    if kind == 'Q':
        news, tech = csv_str(r, 'News_Points'), csv_str(r, 'Tech_Points')
        if not news and not tech:
            return ''
        return '%.0f / %.0f' % (atof(news), atof(tech))
    if kind == 's':
        return raw
    if not raw or raw in ('nan', 'NaN'):
        return ''
    v = atof(raw)
    if kind == 'i':
        return '%.0f' % v
    if kind == 'm':
        return ('%.2f' if abs(v) >= 1 else '%.4f') % v
    if kind == 'p':
        return '%+.1f%%' % (100 * v)
    if kind == 'P':
        return '%.0f%%' % (100 * v)
    if kind == 'b':
        u, x = '', v
        if abs(x) >= 1e12:
            x, u = x / 1e12, 'T'
        elif abs(x) >= 1e9:
            x, u = x / 1e9, 'B'
        elif abs(x) >= 1e6:
            x, u = x / 1e6, 'M'
        elif abs(x) >= 1e3:
            x, u = x / 1e3, 'K'
        return ('%.2f%s' if u else '%.0f%s') % (x, u)
    return '%.1f' % v


class View:
    """One tab: what the page shows in it"""

    def __init__(self, root: str):
        self.root = root
        self.key = self.label = self.csv = self.chart = self.fragment = ''
        self.session: Session | None = None
        self.cols = LIST_COLS
        self.rows: list = []
        self.csv_mtime = self.chart_mtime = self.run = 0

    def reports(self) -> str:
        return self.root + '/screeners/sip/reports'

    def internal(self) -> str:
        return pick(self.root + '/var/internal', self.root + '/proc/internal')

    def csv_path(self) -> str:
        """The list's full copy (news columns included), else the public file under reports/"""
        if self.session and self.session.key == 'night':
            full = (pick(self.root + '/var/osa_sip/night', self.root + '/proc/osa_sip/night') +
                    '/sip_daytrade_top10_night_full.csv')
        else:
            full = self.internal() + '/screeners/sip/reports/' + self.csv
        return full if file_mtime(full) else self.reports() + '/' + self.csv

    def chart_path(self) -> str:
        return self.reports() + '/charts/' + self.chart if self.chart else ''

    def click_map_path(self) -> str:
        return (self.internal() + '/screeners/sip/reports/charts/' + self.chart[:-4] + '.json') if self.chart else ''

    def load(self) -> bool:
        """Re-reads the list when anything changed; True when it did"""
        path = self.csv_path()
        m = file_mtime(path)
        c = file_mtime(self.chart_path()) if self.chart else 0
        r = m if not self.fragment else run_time(self.reports() + '/' + self.fragment)
        if m == self.csv_mtime and c == self.chart_mtime and r == self.run:
            return False
        self.rows = read_csv_file(path)
        self.csv_mtime, self.chart_mtime, self.run = m, c, r
        return True

    def exists(self) -> bool:
        return file_mtime(self.reports() + '/' + (self.fragment or self.csv)) != 0

    def table_rows(self) -> list:
        return [[cell(r, c) for c in self.cols] for r in self.rows]


def page_views(root: str, now: float) -> list:
    """The page's tabs in its order (the session lists that exist, Blended, the gainers that exist)"""
    out = []
    order = session_order(now)
    for i in order:
        s = SESSIONS[i]
        v = View(root)
        v.key, v.label, v.session = 'dt-' + s.key, s.list_label, s
        v.csv = 'sip_daytrade_top10_' + s.key + '.csv'
        v.fragment = 'sip_daytrade_' + s.key + '.inc.html'
        v.chart = 'sip_daytrade_summary_' + s.key + '.png'
        v.cols = NIGHT_COLS if s.key == 'night' else LIST_COLS
        if v.exists():
            out.append(v)
    b = View(root)
    b.key, b.label = 'daytrade', 'Day trade top 10' if not out else 'Blended'
    b.csv, b.fragment, b.chart, b.cols = 'sip_daytrade_top10.csv', 'sip_report.inc.html', 'sip_daytrade_summary.png', LIST_COLS
    out.append(b)
    for i in order:
        s = SESSIONS[i]
        if not s.gainers_label:
            continue
        v = View(root)
        v.key, v.label = s.key, s.gainers_label
        v.csv, v.fragment = 'sip_movers_' + s.key + '.csv', 'sip_movers_' + s.key + '.inc.html'
        v.cols = POST_COLS if s.key == 'post' else MOVERS_COLS
        if v.exists():
            out.append(v)
    return out


def pick_detail(root: str, r: dict) -> str:
    """The selected pick: the technical gate's checks, the score's points, the trader's last refusal and the news"""
    t = csv_str(r, 'Ticker')
    out = t + '   ' + tech_text(r)
    refused = last_tech_refusal(root, t)
    out += 'Trader: ' + ('no technical refusal today' if not refused else 'refused ' + refused) + '\n'
    if not news_configured(root):
        out += NEWS_NOT_CONFIGURED + '\n'
    else:
        rating, title = csv_str(r, 'News_Hot_Rating'), csv_str(r, 'News_Hot_Title')
        if not title:
            title = csv_str(r, 'Latest_News')
        rule = csv_str(r, 'News_Hot_Rule')
        out += 'News: ' + ('none on the list' if not rating and not title else
                           rating + ('' if not rule else ' (' + rule + ')') + ('' if not title else '  ' + title)) + '\n'
    return out


def dump(root: str, now: float | None = None) -> str:
    """--dump: the tabs in the page's order with their rows (no window), as the C++ osa_sip --dump"""
    now = time.time() if now is None else now
    out = []
    for v in page_views(root, now):
        v.load()
        st = session_status(v.session, v.run, now)[0] if v.session else ''
        out.append('== %s (%d)%s%s\n' % (v.label, len(v.rows), '  ' if st else '', st))
        out.append('\t'.join(c[0] for c in v.cols) + '\n')
        for r in v.table_rows():
            out.append('\t'.join(r) + '\n')
    return ''.join(out)


# ----------------------------------------------------------------------------------------------------------------
# The forecast cone (osa_sip_cone's files, read only): the run's forecasts forecast/sip_forecast_<stamp>.json and each
# pick's chart forecast/charts/sip_forecast_<TICKER>_<phase>.png (the newest run of that phase with the pick draws
# it). Internal only: never on the website. The C++ osa_sip's ConeText / --dump-cone, the same text.
# ----------------------------------------------------------------------------------------------------------------
CONE_RUNS = 160                                   # about two days of cone runs
_CONE_NAME = re.compile(r'sip_forecast_\d{8}_\d{6}\.json')
_cone_cache: dict = {}


def forecast_dir(root: str) -> str:
    return pick(root + '/var/internal', root + '/proc/internal') + '/screeners/sip/reports/forecast'


def cone_phase_name(phase: str) -> str:
    return {'pre': 'pre-market', 'regular': 'day', 'post': 'after-hours'}.get(phase, '?')


def cone_run_files(root: str, limit: int = CONE_RUNS) -> list:
    """The cone's run files, newest first, at most limit"""
    try:
        names = [n for n in os.listdir(forecast_dir(root)) if _CONE_NAME.fullmatch(n)]
    except OSError:
        return []
    return sorted(names, reverse=True)[:limit]


def cone_run(root: str, name: str) -> dict:
    """One run file, parsed once (kept while its time is the same)"""
    path = forecast_dir(root) + '/' + name
    m = file_mtime(path)
    hit = _cone_cache.get(path)
    if hit and hit[0] == m:
        return hit[1]
    try:
        with open(path, encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    _cone_cache[path] = (m, doc)
    return doc


def cone_find(root: str, ticker: str, phase: str):
    """The newest forecast of a ticker (in a run of phase when given): (run, pick) or None"""
    if not ticker:
        return None
    for name in cone_run_files(root):
        doc = cone_run(root, name)
        if phase and doc.get('phase') != phase:
            continue
        picks = doc.get('picks')
        if not isinstance(picks, list):
            continue
        for p in picks:
            if isinstance(p, dict) and p.get('ticker') == ticker:
                return doc, p
    return None


def cone_price(v: float) -> str:
    return ('%.2f' if v >= 1 else '%.4f') % v


def cone_pct(v: float) -> str:
    return '%.0f%%' % (100 * v)


def _cone_num(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def cone_text(run: dict, f: dict) -> str:
    """The plain-words cone of one pick (the chart's label, in words): three lines"""
    stamp, phase = str(run.get('stamp', '')), str(run.get('phase', ''))
    when = (stamp[0:4] + '-' + stamp[4:6] + '-' + stamp[6:8] + ' ' + stamp[9:11] + ':' + stamp[11:13]
            if len(stamp) == 15 else stamp)
    origin = str(f.get('origin_time', ''))
    p0 = _cone_num(f, 'origin_price') or 0.0
    base = f.get('baseline', True)
    out = ('Forecast cone: ' + cone_phase_name(phase) + ' run ' + when + ', from ' +
           (origin[11:16] if len(origin) >= 16 else origin) + ' at ' + cone_price(p0) +
           ('  (baseline: no fitted model for this pick)' if base is not False
            else '  (model fit ' + str(run.get('model_fit_date', '?')) + ')') + '\n')
    last, last_h = None, 0
    hz = f.get('horizons')
    if isinstance(hz, dict):
        for h in (5, 15, 30, 60):
            ho = hz.get(str(h))
            if isinstance(ho, dict) and ho.get('cut', True) is False and _cone_num(ho, 'q10') is not None:
                last, last_h = ho, h
    if last is not None:
        q = {k: _cone_num(last, k) or 0.0 for k in ('q10', 'q25', 'q50', 'q75', 'q90', 'p_up')}
        out += ('  %d min ahead: 80%% between %s and %s, 50%% between %s and %s, median %s, chance up %s\n' %
                (last_h, cone_price(q['q10']), cone_price(q['q90']), cone_price(q['q25']), cone_price(q['q75']),
                 cone_price(q['q50']), cone_pct(q['p_up'])))
    else:
        out += '  no horizon fits before the session end\n'
    odds = ''
    v = _cone_num(f, 'p_t1_first')
    if v is not None:
        odds += '  T1 before the stop ' + cone_pct(v)
    v = _cone_num(f, 'p_new_high')
    if v is not None:
        odds += '  new session high ' + cone_pct(v)
    v = _cone_num(f, 'worst_dip_pct')
    if v is not None:
        odds += '  worst dip %.1f%%' % v
    v = _cone_num(f, 'window_min')
    if v is not None and v > 0:
        odds += '  over the next %d min' % int(v)
    out += '  no odds (too close to the session end)\n' if not odds else '  ' + odds[2:] + '\n'
    return out


def cone_phase_of(session) -> str:
    """The cone of a tab's pick: its session's runs, any session's for Blended; overnight has no cone"""
    return ('-' if session.key == 'night' else session.key) if session else ''


def cone_detail(root: str, ticker: str, phase: str) -> tuple:
    """(the cone in words, its chart's path or '')"""
    if phase == '-':
        return 'Forecast cone: none overnight (the cone runs in the pre-market, day and after-hours sessions)\n', ''
    hit = cone_find(root, ticker, phase)
    if not hit:
        return ('Forecast cone: none for %s in the last %d cone runs%s\n' %
                (ticker, CONE_RUNS, ' of the ' + cone_phase_name(phase) + ' session' if phase else '')), ''
    run, pk = hit
    return cone_text(run, pk), forecast_dir(root) + '/charts/sip_forecast_' + ticker + '_' + str(run.get('phase', '')) + '.png'


def dump_cone(root: str) -> str:
    """--dump-cone: each session's newest cone run with its picks, as the C++ osa_sip --dump-cone"""
    files = cone_run_files(root)
    out = []
    for phase in ('pre', 'regular', 'post'):
        doc = next((d for d in (cone_run(root, n) for n in files) if d.get('phase') == phase), None)
        if not doc or not isinstance(doc.get('picks'), list):
            out.append('== Forecast cone, %s: no run\n' % cone_phase_name(phase))
            continue
        out.append('== Forecast cone, %s (%d)  run %s\n' % (cone_phase_name(phase), len(doc['picks']), doc.get('stamp', '')))
        for p in doc['picks']:
            if isinstance(p, dict):
                out.append(str(p.get('ticker', '')) + '\n' + cone_text(doc, p))
    return ''.join(out)


# ----------------------------------------------------------------------------------------------------------------
# Prices (chart_model.h) and the order window
# ----------------------------------------------------------------------------------------------------------------
def tick(price: float) -> float:
    return 0.0001 if price < 1.0 else 0.01


def snap_price(price: float) -> float:
    if not price > 0:
        return 0.0
    t = tick(price)
    s = math.floor(price / t + 0.5) * t
    s = math.floor(s / t + 0.5) * t
    return max(s, t)


def price_text(price: float) -> str:
    return ('%.4f' if price < 1.0 else '%.2f') % price


def manual_trade_argv(ticker: str, side: str, root: str) -> list:
    """DEV's manual order window (the Tk one): automate/osa_manual_trade_gui.sh gui --ticker T --side S. It only
    starts filled in with the ticker and side; osa_sip never places an order. side '' opens it without a side
    (the Tk window's Sell tab is chosen there)."""
    exe = os.environ.get('OSA_SIP_MANUAL_TRADE') or str(REPO / 'automate' / 'osa_manual_trade_gui.sh')
    argv = [exe, 'gui', '--ticker', ticker]
    if side in ('long', 'short'):
        argv += ['--side', side]
    if os.path.realpath(root) != os.path.realpath(default_data_root()):
        argv += ['--data-dir', root]
    return argv


def first_json(out: str):
    for line in out.splitlines():
        if line.startswith('{'):
            try:
                return json.loads(line, parse_constant=_no_constant)
            except ValueError:
                pass
    return None


def parse_chart_data(j) -> dict:
    """chart_model.cpp ParseChartData: the candles of `osa_trader.sh manual-bars`"""
    d = {'ticker': '', 'interval': '5m', 'error': '', 'prior_close': 0.0, 'last': 0.0, 'candles': []}
    if not isinstance(j, dict):
        d['error'] = 'no answer from manual-bars'
        return d
    d['ticker'] = j.get('ticker') or ''
    d['interval'] = j.get('interval') or '5m'
    d['error'] = j.get('error') if isinstance(j.get('error'), str) else ''
    if isinstance(j.get('prior_close'), (int, float)):
        d['prior_close'] = float(j['prior_close'])
    for b in j.get('bars') or []:
        if not isinstance(b, list) or len(b) < 6 or not all(isinstance(x, (int, float)) for x in b[:7]):
            continue
        c = {'epoch': int(b[0]), 'open': float(b[1]), 'high': float(b[2]), 'low': float(b[3]), 'close': float(b[4]),
             'volume': float(b[5]), 'secs': int(b[6]) if len(b) >= 7 else 0}
        if c['high'] < c['low'] or c['close'] <= 0:
            continue
        d['candles'].append(c)
    d['candles'].sort(key=lambda c: c['epoch'])
    if d['candles']:
        d['last'] = d['candles'][-1]['close']
    elif isinstance(j.get('last'), (int, float)):
        d['last'] = float(j['last'])
    return d


def vwap(candles: list) -> list:
    out, pv, v = [], 0.0, 0.0
    for c in candles:
        pv += (c['high'] + c['low'] + c['close']) / 3.0 * c['volume']
        v += c['volume']
        out.append(pv / v if v > 0 else 0.0)
    return out


def plan_readout(r: dict | None, price: float) -> str:
    """The crosshair readout: % from the plan start, the position against the stop, T1, the pick's windows"""
    if not r or not price > 0:
        return ''
    p = snap_price(price)
    start, stop, t1 = atof(csv_str(r, 'Buy_Start')), atof(csv_str(r, 'Stop_Exit')), atof(csv_str(r, 'Sell_Target_1'))
    s = price_text(p)
    if start > 0:
        s += '  %+.1f%% from plan start %s' % ((p / start - 1) * 100, price_text(start))
    if stop > 0:
        s += ('  |  %.1f%% over the stop %s' % ((p / stop - 1) * 100, price_text(stop)) if p > stop
              else '  |  UNDER the stop %s (%.1f%%)' % (price_text(stop), (p / stop - 1) * 100))
    if t1 > 0:
        s += '  |  T1 %s %+.1f%%' % (price_text(t1), (t1 / p - 1) * 100)
    w, pk = csv_str(r, 'Entry_Window'), csv_str(r, 'Peak_Window')
    if w:
        s += '  |  entry ' + w
    if pk:
        s += ', peak ' + pk
    return s


def load_click_map(json_path: str, png_path: str, size) -> list:
    """The chart's click map (charts.click_map, beside the chart's internal twin), used only when it was written
    with this PNG (same size, not older than it)"""
    rows = []
    if not size or not json_path or file_mtime(json_path) + 5 < file_mtime(png_path):
        return rows
    try:
        with open(json_path, encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return rows
    if not isinstance(doc, dict) or doc.get('width', 0) != size[0] or doc.get('height', 0) != size[1]:
        return rows
    for r in doc.get('rows') or []:
        if not isinstance(r, dict):
            continue
        c = {'ticker': r.get('ticker') or '', 'y0': float(r.get('y0', 0) or 0), 'y1': float(r.get('y1', 0) or 0),
             'scale': False, 'levels': []}
        sc = r.get('scale')
        if isinstance(sc, dict):
            c.update(scale=True, x0=float(sc.get('x0', 0)), p0=float(sc.get('p0', 0)), x1=float(sc.get('x1', 0)),
                     p1=float(sc.get('p1', 0)))
            if c['x1'] - c['x0'] < 1:
                c['scale'] = False
        for lv in r.get('levels') or []:
            if isinstance(lv, dict):
                c['levels'].append((lv.get('name', ''), float(lv.get('price', 0) or 0), float(lv.get('x', 0) or 0)))
        if c['ticker'] and c['y1'] > c['y0']:
            rows.append(c)
    return rows


def click_hit(rows: list, ix: float, iy: float):
    """(ticker, price, what) at a PNG pixel: on an overnight ladder the price under the mouse, elsewhere the
    nearest level within 30 pixels; None for nothing"""
    for c in rows:
        if iy < c['y0'] or iy > c['y1']:
            continue
        if c['scale'] and c['x0'] - 15 <= ix <= c['x1'] + 15:
            p = c['p0'] + (min(max(ix, c['x0']), c['x1']) - c['x0']) / (c['x1'] - c['x0']) * (c['p1'] - c['p0'])
            t = 0.01 if p >= 1 else 0.0001
            price, what = round(p / t) * t, 'price'
            for name, lp, lx in c['levels']:
                if abs(ix - lx) <= 3:
                    price, what = lp, name
            return (c['ticker'], price, what) if price > 0 else None
        best, hit = 31, None
        for name, lp, lx in c['levels']:
            dd = abs(ix - lx)
            if dd < best and lp > 0:
                best, hit = dd, (c['ticker'], lp, name)
        return hit
    return None


# ----------------------------------------------------------------------------------------------------------------
# The window
# ----------------------------------------------------------------------------------------------------------------
def _settings_file() -> Path:
    return Path(os.environ.get('OSA_SIP_TK_SETTINGS') or '~/.config/osa/osa_sip_tk.json').expanduser()


def _load_settings() -> dict:
    try:
        return json.loads(_settings_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _save_settings(d: dict):
    try:
        p = _settings_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d), encoding='utf-8')
    except OSError:
        pass


CHART_KINDS = ('Session chart', 'Pick chart (candles)', 'Forecast cone')   # the chart pane's views
NOTE = ("Pre-market, Day, After-hours and Overnight top 10 are each session's own list, ranked and levelled from how "
        "stocks trade in that session; the live session comes first. Blended is the full report with the next "
        "session's curated list. Gainers lists show the stocks up the most this session by percent change (a screen, "
        "not a buy list). Double-click a ticker to open the manual order window.")


def make_app(root_dir: str, chart: str = '', chart_only: bool = False, trader: bool = True):
    import tkinter as tk
    from tkinter import ttk
    import tkinter.font as tkfont
    from .window_icon import set_window_icon

    try:
        from PIL import Image, ImageTk
    except ImportError:                       # no Pillow: the session charts are not shown, the tables are
        Image = ImageTk = None

    UP, DOWN, MUTED, ACCENT = '#0b7a0b', '#c0392b', '#8a8880', '#2a78d6'

    class SessionChart(tk.Frame):
        """A PNG scaled to the pane's width (up to 1.5x), scrolling when taller than the pane; its click map
        gives the price under the mouse"""

        def __init__(self, parent, app):
            super().__init__(parent)
            self.app = app
            self.canvas = tk.Canvas(self, highlightthickness=0, background='#f6f5f1')
            bar = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
            self.canvas.configure(yscrollcommand=bar.set)
            self.canvas.pack(side='left', fill='both', expand=True)
            bar.pack(side='right', fill='y')
            self.img = None
            self.photo = None
            self.k = 0.0
            self.x0 = self.y0 = 0
            self.rows: list = []
            self.path = ''
            self.message = ''                 # shown when there is no image (the Forecast cone view)
            self._pending = None
            self.canvas.bind('<Configure>', lambda _e: self.redraw())
            self.canvas.bind('<Motion>', self.motion)
            self.canvas.bind('<Leave>', lambda _e: app.status2(''))
            self.canvas.bind('<ButtonRelease-1>', self.left)
            self.canvas.bind('<Double-Button-1>', self.enlarge)
            self.canvas.bind('<ButtonRelease-3>', self.right)
            self.canvas.bind('<Button-4>', lambda _e: self.canvas.yview_scroll(-2, 'units'))
            self.canvas.bind('<Button-5>', lambda _e: self.canvas.yview_scroll(2, 'units'))

        def set_image(self, path: str, click_map: str):
            self.img, self.rows, self.path = None, [], path
            if path and file_mtime(path) and Image is not None:
                try:
                    self.img = Image.open(path)
                    self.img.load()
                except (OSError, ValueError):
                    self.img = None
            if self.img is not None:
                self.rows = load_click_map(click_map, path, self.img.size)
            self.redraw()

        def has_image(self) -> bool:
            return self.img is not None

        def redraw(self):
            c = self.canvas
            c.delete('all')
            w, h = c.winfo_width(), c.winfo_height()
            if self.img is None or w < 10:
                self.k = 0
                if self.path and Image is None:
                    c.create_text(10, 10, anchor='nw', text='(the chart needs Pillow: python3 -m pip install pillow)')
                elif self.message:
                    c.create_text(16, 16, anchor='nw', text=self.message, fill=MUTED)
                return
            iw, ih = self.img.size
            self.k = min(1.5, w / iw)
            sw, sh = max(1, int(iw * self.k)), max(1, int(ih * self.k))
            self.x0, self.y0 = max(0, (w - sw) // 2), max(0, (h - sh) // 2)
            self.photo = ImageTk.PhotoImage(self.img.resize((sw, sh), Image.LANCZOS), master=c)
            c.create_image(self.x0, self.y0, image=self.photo, anchor='nw')
            c.configure(scrollregion=(0, 0, w, max(h, sh)))

        def to_image(self, e):
            if self.img is None or self.k <= 0:
                return None
            ux, uy = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
            ix, iy = (ux - self.x0) / self.k, (uy - self.y0) / self.k
            iw, ih = self.img.size
            return (ix, iy) if 0 <= ix < iw and 0 <= iy < ih else None

        def hit(self, e):
            p = self.to_image(e)
            return click_hit(self.rows, *p) if p and self.rows else None

        def motion(self, e):
            h = self.hit(e)
            self.canvas.configure(cursor='crosshair' if h else '')
            self.app.status2(f"{h[0]} {price_text(h[1])} ({h[2]}): click = Buy long, "
                             "right-click = more (sell held, sell short)" if h else '')

        def left(self, e):
            h = self.hit(e)
            if not h:
                return
            if self._pending:
                self.after_cancel(self._pending)
            self._pending = self.after(450, lambda: (setattr(self, '_pending', None),
                                                     self.app.pick_from_chart(h[0], h[1], 'long')))

        def right(self, e):
            h = self.hit(e)
            if h:
                self.app.trade_menu(h[0], h[1], e)

        def enlarge(self, _e):
            if self._pending:
                self.after_cancel(self._pending)
                self._pending = None
            if self.img is None:
                return
            top = tk.Toplevel(self)
            top.title('OSA stocks in play - chart')
            iw, ih = self.img.size
            top.geometry('%dx%d' % (min(iw + 30, 1600), min(ih + 50, 1000)))
            cv = tk.Canvas(top, highlightthickness=0)
            ys = ttk.Scrollbar(top, orient='vertical', command=cv.yview)
            xs = ttk.Scrollbar(top, orient='horizontal', command=cv.xview)
            cv.configure(yscrollcommand=ys.set, xscrollcommand=xs.set, scrollregion=(0, 0, iw + 8, ih + 8))
            ys.pack(side='right', fill='y')
            xs.pack(side='bottom', fill='x')
            cv.pack(fill='both', expand=True)
            top._photo = ImageTk.PhotoImage(self.img, master=cv)
            cv.create_image(4, 4, image=top._photo, anchor='nw')

    class PickChart(tk.Canvas):
        """The selected pick's candles (DEV's osa_trader.sh manual-bars, read only) with its plan (entry, add,
        targets, stop), VWAP and the prior close, a crosshair with the plan readout; a click opens the order window
        (Shift = Sell short)"""

        def __init__(self, parent, app):
            super().__init__(parent, highlightthickness=0, background='#fcfcfb')
            self.app = app
            self.data = None
            self.message = 'Select a pick to see its candles'
            self.lines: list = []
            self.scale = None
            self.bind('<Configure>', lambda _e: self.redraw())
            self.bind('<Motion>', self.motion)
            self.bind('<Leave>', lambda _e: self.delete('cross'))
            self.bind('<ButtonRelease-1>', self.click)
            self.bind('<ButtonRelease-3>', self.right)

        def set_data(self, d, message=''):
            self.data, self.message = d, message
            self.redraw()

        def redraw(self):
            self.delete('all')
            w, h = self.winfo_width(), self.winfo_height()
            d = self.data
            if w < 50 or h < 50:
                return
            if not d or not d.get('candles'):
                msg = self.message or (d or {}).get('error') or 'no candles'
                self.create_text(w // 2, h // 2, text=msg, fill=MUTED)
                self.scale = None
                return
            cs = d['candles']
            vw = vwap(cs)
            prices = [c['high'] for c in cs] + [c['low'] for c in cs]
            prices += [p for p, *_ in self.lines if p > 0]
            if d.get('prior_close'):
                prices.append(d['prior_close'])
            lo, hi = min(prices), max(prices)
            if hi <= lo:
                hi = lo + max(lo * 0.01, 0.01)
            pad = (hi - lo) * 0.05
            lo, hi = lo - pad, hi + pad
            left, right, top, bottom = 8, w - 70, 24, h - 22
            self.scale = (lo, hi, top, bottom)
            y = lambda p: bottom - (p - lo) / (hi - lo) * (bottom - top)
            n = len(cs)
            step = (right - left) / max(n, 1)
            bw = max(1.0, step * 0.6)
            for k in range(5):
                p = lo + (hi - lo) * k / 4
                self.create_line(left, y(p), right, y(p), fill='#e6e4dd')
                self.create_text(right + 4, y(p), anchor='w', text=price_text(p), fill=MUTED, font=('TkDefaultFont', 8))
            for i, c in enumerate(cs):
                x = left + step * (i + 0.5)
                col = UP if c['close'] >= c['open'] else DOWN
                self.create_line(x, y(c['high']), x, y(c['low']), fill=col)
                y0, y1 = y(max(c['open'], c['close'])), y(min(c['open'], c['close']))
                self.create_rectangle(x - bw / 2, y0, x + bw / 2, max(y1, y0 + 1), fill=col, outline=col)
            pts = []
            for i, v in enumerate(vw):
                if v > 0:
                    pts += [left + step * (i + 0.5), y(v)]
            if len(pts) >= 4:
                self.create_line(*pts, fill='#9a5bd6', width=1)
            if d.get('prior_close'):
                self.create_line(left, y(d['prior_close']), right, y(d['prior_close']), fill=MUTED, dash=(2, 4))
            for p, label, col, dashed in self.lines:
                if p > 0:
                    self.create_line(left, y(p), right, y(p), fill=col, dash=(4, 3) if dashed else None)
                    self.create_text(right + 4, y(p), anchor='w', text=f"{label} {price_text(p)}", fill=col,
                                     font=('TkDefaultFont', 8, 'bold'))
            last = d.get('last') or cs[-1]['close']
            self.create_text(left, 4, anchor='nw', fill='#52514e',
                             text=f"{d.get('ticker', '')} {d.get('interval', '')}  last {price_text(last)}  "
                                  "(click = Buy long, Shift-click = Sell short, right-click = more)")

        def price_at(self, ey):
            if not self.scale:
                return 0.0
            lo, hi, top, bottom = self.scale
            return lo + (bottom - ey) / (bottom - top) * (hi - lo)

        def motion(self, e):
            self.delete('cross')
            p = self.price_at(e.y)
            if p <= 0:
                return
            self.create_line(0, e.y, self.winfo_width(), e.y, fill=MUTED, dash=(1, 2), tags='cross')
            self.create_text(8, self.winfo_height() - 4, anchor='sw', text=self.app.plan_readout(p) or price_text(p),
                             fill='#0b0b0b', tags='cross')

        def click(self, e):
            p = self.price_at(e.y)
            if p > 0:
                self.app.pick_chart_order(p, 'SHORT' if e.state & 1 else '')

        def right(self, e):
            p = self.price_at(e.y)
            if p > 0:
                self.app.trade_menu(self.app.selected_ticker(), snap_price(p), e)

    class Page:
        pass

    class App(tk.Tk):
        def __init__(self):
            super().__init__(className=CONE_WM_CLASS if chart == 'cone' else WM_CLASS)
            set_window_icon(self)
            from .legal_notices import add_legal_menu
            add_legal_menu(self)   # Help > About / Legal Notices
            self.title(TITLE)
            self.root_dir = root_dir
            self.trader = trader
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            if sw - 20 <= 1400 or sh - 20 <= 980:
                self.geometry(f"{sw}x{sh}+0+0")
            else:
                self.geometry(f"1400x980+{(sw - 1400) // 2}+{(sh - 980) // 2}")
            style = ttk.Style(self)
            if 'clam' in style.theme_names():
                style.theme_use('clam')
            style.configure('Treeview', rowheight=22)
            style.configure('Treeview.Heading', font=('TkDefaultFont', 9, 'bold'))
            self.font = tkfont.nametofont('TkDefaultFont')
            settings = _load_settings()
            self.chart_only = chart_only or bool(settings.get('chart_only', False))
            self.pick_chart = (chart == 'pick') if chart else bool(settings.get('pick_chart', False))
            self.cone_chart = not self.pick_chart and ((chart == 'cone') if chart else bool(settings.get('cone_chart', False)))
            self.note = ttk.Label(self, text=NOTE, foreground=MUTED, wraplength=1350, justify='left')
            self.note.pack(fill='x', padx=8, pady=(8, 4))
            self.bind('<Configure>', lambda e: self.note.configure(wraplength=max(300, self.winfo_width() - 24))
                      if e.widget is self else None)
            self.book = ttk.Notebook(self)
            self.book.pack(fill='both', expand=True, padx=6, pady=(0, 2))
            sb = ttk.Frame(self)
            sb.pack(fill='x', side='bottom')
            self.st1 = ttk.Label(sb, text='', anchor='w')
            self.st2 = ttk.Label(sb, text='', anchor='w')
            self.st1.pack(side='left', fill='x', expand=True, padx=4)
            self.st2.pack(side='left', fill='x', expand=True, padx=4)
            self.views: list = []
            self.pages: list = []
            self.acct = None
            self._bars_busy = False
            self.rebuild()
            self.book.bind('<<NotebookTabChanged>>', lambda _e: self.after_idle(lambda: self.poll_pick_bars(True)))
            self.after(5000, self._tick)
            if self.trader:
                self.after(1500, self.refresh_account)
                self.after(5000, self._bars_tick)

        # ---- status ----
        def status1(self, text):
            self.st1.configure(text=text)

        def status2(self, text):
            self.st2.configure(text=text)

        # ---- the tabs ----
        def rebuild(self):
            now = time.time()
            views = page_views(self.root_dir, now)
            keys = '|'.join(v.key for v in views)
            old = '|'.join(v.key for v in self.views)
            if keys == old and self.pages:
                return
            shown = ''
            try:
                cur = self.book.index('current')
                if 0 <= cur < len(self.views):
                    shown = self.views[cur].key
            except tk.TclError:
                pass
            for t in self.book.tabs():
                self.book.forget(t)
            for p in self.pages:
                p.panel.destroy()
            self.pages, self.views = [], views
            for i, v in enumerate(views):
                self.pages.append(self._page(v, i))
                v.csv_mtime = v.chart_mtime = v.run = -1
            for i, v in enumerate(self.views):
                if v.key == shown:
                    self.book.select(i)
            self.apply_chart_view()
            self.poll(True)

        def _page(self, v: View, at: int):
            p = Page()
            p.panel = ttk.Frame(self.book)
            head = ttk.Frame(p.panel)
            head.pack(fill='x', padx=6, pady=6)
            p.status = tk.Label(head, text='', anchor='w', foreground=MUTED)
            p.status.pack(side='left', fill='x', expand=True)
            p.kind = tk.StringVar(value=self.chart_kind())
            kind = ttk.Combobox(head, textvariable=p.kind, state='readonly', width=20, values=CHART_KINDS)
            kind.pack(side='left', padx=8)
            kind.bind('<<ComboboxSelected>>', lambda _e, pp=p: self.set_chart_kind(pp.kind.get()))
            p.cone_png, p.cone_mtime = '', 0
            p.only = tk.BooleanVar(value=self.chart_only)
            ttk.Checkbutton(head, text='Chart only', variable=p.only,
                            command=lambda pp=p: self.set_chart_only(pp.only.get())).pack(side='left', padx=8)
            p.split = ttk.PanedWindow(p.panel, orient='vertical')
            p.split.pack(fill='both', expand=True, padx=6, pady=(0, 6))
            p.upper = ttk.Frame(p.split)
            p.chart = SessionChart(p.upper, self)
            p.pick = PickChart(p.upper, self)
            p.lower = ttk.Frame(p.split)
            bar = ttk.Frame(p.lower)
            bar.pack(fill='x', pady=(4, 0))
            p.short_ok = not (v.session and v.session.key == 'night')
            p.buy = tk.Button(bar, text='Buy long', command=lambda: self.open_manual(self.selected(), 'long'))
            p.sell_short = tk.Button(bar, text='Sell short', command=lambda: self.open_manual(self.selected(), 'short'))
            p.buy.pack(side='left')
            p.sell_short.pack(side='left', padx=6)
            ttk.Label(bar, text='Paper account: opens the manual order window filled in; it checks the ticket and '
                                'asks you to confirm before sending', foreground=MUTED).pack(side='left', padx=12)
            self.enable_trade(p.buy, False, UP)
            self.enable_trade(p.sell_short, False, DOWN)
            holder = ttk.Frame(p.lower)
            holder.pack(fill='both', expand=True, pady=(4, 0))
            cols = [f"c{i}" for i in range(len(v.cols))]
            p.table = ttk.Treeview(holder, columns=cols, show='headings', selectmode='browse')
            ys = ttk.Scrollbar(holder, orient='vertical', command=p.table.yview)
            xs = ttk.Scrollbar(holder, orient='horizontal', command=p.table.xview)
            p.table.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
            p.table.grid(row=0, column=0, sticky='nsew')
            ys.grid(row=0, column=1, sticky='ns')
            xs.grid(row=1, column=0, sticky='ew')
            holder.rowconfigure(0, weight=1)
            holder.columnconfigure(0, weight=1)
            for cid, (title, width, _k, _kind) in zip(cols, v.cols):
                p.table.heading(cid, text=title)
                p.table.column(cid, anchor='e' if width < 0 else 'w', stretch=False, width=abs(width) * 8 + 18)
            p.table.tag_configure('odd', background='#f4f6f9')
            p.detail = tk.Text(p.lower, height=6, wrap='word', borderwidth=1, relief='solid', padx=6, pady=4,
                               font=('TkDefaultFont', 9))
            p.detail.pack(fill='x', pady=(4, 0))
            self._set_detail(p, "Select a pick to see its technical check, its news and technical points, and the "
                                "trader's last refusal." if v.session else '')
            p.table.bind('<<TreeviewSelect>>', lambda _e: self.show_detail(self.selected()))
            p.table.bind('<Double-Button-1>', lambda _e: self.open_manual(self.selected(), 'long'))
            p.table.bind('<Return>', lambda _e: self.open_manual(self.selected(), 'long'))
            p.split.add(p.upper, weight=3)
            p.split.add(p.lower, weight=2)
            p.lower_shown = True
            p.placed = False
            p.split.bind('<Configure>', lambda e, pp=p, vv=v: self._first_size(pp, vv, e))
            self.book.add(p.panel, text=v.label)
            return p

        def _first_size(self, p, v, e):
            if not p.placed and e.height >= 300:
                p.placed = True
                self.after_idle(lambda: self.place_sash(p, v))

        def place_sash(self, p, v):
            """The sash: the table gets room for its rows (at least 3) and the detail, the chart the rest"""
            if not p.lower_shown:
                return
            h = p.split.winfo_height()
            if h < 300:
                return
            row = 22
            need = (max(len(v.rows), 3) + 2) * row + 6 * 18 + 60
            pos = max(h * 60 // 100, h - need) if (p.chart.has_image() or self.pick_chart) else 120
            try:
                p.split.sashpos(0, pos)
            except tk.TclError:
                pass

        @staticmethod
        def _set_detail(p, text):
            p.detail.configure(state='normal')
            p.detail.delete('1.0', 'end')
            p.detail.insert('end', text)
            p.detail.configure(state='disabled')

        def current(self) -> int:
            try:
                i = self.book.index('current')
            except tk.TclError:
                return -1
            return i if 0 <= i < len(self.pages) else -1

        def current_page(self):
            i = self.current()
            return self.pages[i] if i >= 0 else None

        def selected(self) -> int:
            p = self.current_page()
            if not p:
                return -1
            sel = p.table.selection()
            return p.table.index(sel[0]) if sel else -1

        def selected_row(self):
            i, r = self.current(), self.selected()
            if i < 0 or r < 0 or r >= len(self.views[i].rows):
                return None
            return self.views[i].rows[r]

        def selected_ticker(self) -> str:
            r = self.selected_row()
            return csv_str(r, 'Ticker') if r else ''

        def _tick(self):
            try:
                self.poll()
            finally:
                self.after(5000, self._tick)

        def poll(self, force=False):
            self.rebuild()                 # the clock may have moved the live session, or a list appeared
            now = time.time()
            for v, p in zip(self.views, self.pages):
                if v.load() or force:
                    sel = p.table.selection()
                    keep = p.table.index(sel[0]) if sel else -1
                    p.table.delete(*p.table.get_children())
                    rows = v.table_rows()
                    for k, r in enumerate(rows):
                        p.table.insert('', 'end', iid=str(k), values=r, tags=('odd',) if k % 2 else ())
                    self.size_columns(p.table, v, rows)
                    if 0 <= keep < len(rows):
                        p.table.selection_set(str(keep))
                    if self.cone_chart:
                        self.show_cone(p, v, True)
                    else:
                        p.chart.message = ''
                        p.chart.set_image(v.chart_path(), v.click_map_path())
                    self.place_sash(p, v)
                elif self.cone_chart and p is self.current_page():
                    self.show_cone(p, v)                 # a new cone run
                st = ''
                if v.session:
                    st, active = session_status(v.session, v.run, now)
                    p.status.configure(foreground=UP if active else MUTED)
                    if v.session.key == 'night':
                        st += ('   ' if st else '') + ('Overnight (8:00 PM to 4:00 AM ET, Sunday to Thursday nights): '
                                                       'only stocks with an overnight session, limit orders only.')
                elif v.run:
                    st = 'Updated ' + stamp_text(v.run)
                    p.status.configure(foreground=MUTED)
                p.status.configure(text=st)
            last = max([v.run for v in self.views] + [0])
            self.status1(f"{self.root_dir}/screeners/sip/reports   checked {stamp_text(now)} (every 5 s, read only)")
            self.status2('last update ' + stamp_text(last) if last > 0 else 'no SIP lists yet')

        def size_columns(self, table, v, rows):
            for c, col in enumerate(v.cols):
                w = self.font.measure(col[0])
                for r in rows:
                    w = max(w, self.font.measure(r[c]))
                table.column(f"c{c}", width=min(w + 18, 520))

        # ---- the chart pane ----
        def chart_kind(self) -> str:
            return CHART_KINDS[1 if self.pick_chart else 2 if self.cone_chart else 0]

        def set_chart_kind(self, label: str):
            self.pick_chart, self.cone_chart = label == CHART_KINDS[1], label == CHART_KINDS[2]
            s = _load_settings()
            s['pick_chart'], s['cone_chart'] = self.pick_chart, self.cone_chart
            _save_settings(s)
            self.apply_chart_view()
            self.poll_pick_bars(True)

        def show_cone(self, p, v, force=False):
            """Forecast cone: the selected pick's cone chart (osa_sip_cone's PNG of the newest run with it) in the
            chart pane; read again when the pick or the file changes, no click map"""
            sel = p.table.selection()
            r = p.table.index(sel[0]) if sel else -1
            t = csv_str(v.rows[r], 'Ticker') if 0 <= r < len(v.rows) else ''
            png, msg = '', ''
            if not t:
                msg = 'Select a pick to see its forecast cone'
            elif not v.session and v.key != 'daytrade':
                msg = 'No forecast cone for the gainers lists (a screen, not picks)'
            else:
                text, png = cone_detail(self.root_dir, t, cone_phase_of(v.session))
                if not png or not file_mtime(png):
                    msg = text.split('\n', 1)[0] + (' (no chart drawn for it)' if png else '')
                    png = ''
            m = file_mtime(png) if png else 0
            if not force and png and png == p.cone_png and m == p.cone_mtime:
                return
            p.cone_png, p.cone_mtime = png or '-', m
            p.chart.message = msg
            p.chart.set_image(png, '')

        def set_chart_only(self, on: bool):
            self.chart_only = on
            s = _load_settings()
            s['chart_only'] = on
            _save_settings(s)
            self.apply_chart_view()

        def apply_chart_view(self):
            for p, v in zip(self.pages, self.views):
                p.kind.set(self.chart_kind())
                p.only.set(self.chart_only)
                p.chart.pack_forget()
                p.pick.pack_forget()
                (p.pick if self.pick_chart else p.chart).pack(fill='both', expand=True)
                if self.cone_chart:
                    self.show_cone(p, v, True)
                elif p.cone_png:
                    p.cone_png = ''
                    p.chart.message = ''
                    p.chart.set_image(v.chart_path(), v.click_map_path())
                if self.chart_only and p.lower_shown:
                    p.split.forget(p.lower)
                    p.lower_shown = False
                elif not self.chart_only and not p.lower_shown:
                    p.split.add(p.lower, weight=2)
                    p.lower_shown = True
                    self.place_sash(p, v)

        def poll_pick_bars(self, now=False):
            p = self.current_page()
            if not self.pick_chart or not p:
                return
            t = self.selected_ticker()
            if not t:
                p.pick.set_data(None, 'Select a pick to see its candles')
                return
            self.pick_lines(p)
            if not self.trader or self._bars_busy:
                if not self.trader:
                    p.pick.set_data(p.pick.data, 'the pick chart reads osa_trader.sh manual-bars (off here)')
                return
            if now and (not p.pick.data or p.pick.data.get('ticker') != t):
                p.pick.set_data({'ticker': t, 'candles': []}, f"loading {t} candles ...")
            self._bars_busy = True
            argv = [str(REPO / 'automate' / 'osa_trader.sh'), 'manual-bars', '--mode', 'paper', '--ticker', t,
                    '--interval', '5m', '--log-level', 'ERROR']

            def work():
                rc, out = run_quiet(argv, 60)
                self.after(0, lambda: self._bars_done(t, rc, out))
            threading.Thread(target=work, daemon=True).start()

        def _bars_done(self, t, rc, out):
            self._bars_busy = False
            p = self.current_page()
            if not p or t != self.selected_ticker():
                return
            d = parse_chart_data(first_json(out))
            if not d['ticker']:
                d['ticker'], d['error'] = t, f"no candles (exit {rc})"
            old = p.pick.data
            if not (not d['candles'] and old and old.get('candles') and old.get('ticker') == t):
                p.pick.set_data(d, '')

        def _bars_tick(self):
            try:
                self.poll_pick_bars()
            finally:
                self.after(5000, self._bars_tick)

        def pick_lines(self, p):
            r = self.selected_row()
            lines = []
            if r:
                num = lambda k: atof(csv_str(r, k))
                pick_c, target, stop = '#3b7dd8', '#1f9d63', '#d94a2b'
                lines.append((num('Buy_Start'), 'plan start', pick_c, False))
                if num('Add_Price') > 0 and num('Add_Price') != num('Buy_Start'):
                    lines.append((num('Add_Price'), 'add', pick_c, True))
                for k, label in (('Sell_Target_1', 'T1'), ('Sell_Target_2', 'T2'), ('Sell_Target_3', 'T3')):
                    lines.append((num(k), label, target, True))
                lines.append((num('Stop_Exit'), 'stop', stop, True))
            p.pick.lines = lines
            p.pick.redraw()

        def plan_readout(self, price):
            return plan_readout(self.selected_row(), price)

        def pick_chart_order(self, price, want):
            if not self.selected_ticker():
                return
            side = 'short' if want == 'SHORT' else 'long'
            p = self.current_page()
            if side == 'short' and p and not p.short_ok:
                self.status2('No short selling in the overnight session')
                return
            self.open_manual(self.selected(), side, price)

        # ---- the detail and the order window ----
        def show_detail(self, idx):
            i = self.current()
            if i < 0:
                return
            p, v = self.pages[i], self.views[i]
            row = 0 <= idx < len(v.rows)
            self.enable_trade(p.buy, row, UP)
            self.enable_trade(p.sell_short, row and p.short_ok, DOWN)
            if not row:
                return
            if not v.session and v.key != 'daytrade':     # gainers lists: a screen, no gate
                return
            t = csv_str(v.rows[idx], 'Ticker')
            self._set_detail(p, pick_detail(self.root_dir, v.rows[idx]) +
                             cone_detail(self.root_dir, t, cone_phase_of(v.session))[0])
            if self.cone_chart:
                self.show_cone(p, v, True)
            self.poll_pick_bars(True)

        @staticmethod
        def enable_trade(b, on, colour):
            b.configure(state='normal' if on else 'disabled', foreground=colour if on else MUTED)

        def select_row(self, idx):
            if not self.pages or idx < 0 or idx >= len(self.views[0].rows):
                return
            self.book.select(0)
            self.pages[0].table.selection_set(str(idx))
            self.pages[0].table.focus(str(idx))
            self.show_detail(idx)

        def pick_from_chart(self, ticker, price, side):
            i = self.current()
            if i < 0:
                return
            for k, r in enumerate(self.views[i].rows):
                if csv_str(r, 'Ticker') == ticker:
                    self.pages[i].table.selection_set(str(k))
                    self.show_detail(k)
                    self.open_manual(k, side, price)
                    return
            self.status2(ticker + ' is not in this list any more')

        def manual_command(self, idx, side):
            """The order window's command for a row ('' and the reason when there is none)"""
            i = self.current()
            if i < 0 or idx < 0 or idx >= len(self.views[i].rows):
                return None, 'Select a pick first'
            if side == 'short' and not self.pages[i].short_ok:
                return None, 'No short selling in the overnight session'
            ticker = csv_str(self.views[i].rows[idx], 'Ticker')
            if not ticker:
                return None, ''
            return manual_trade_argv(ticker, side, self.root_dir), ''

        def open_manual(self, idx, side, price=-1.0):
            argv, why = self.manual_command(idx, side)
            if not argv:
                if why:
                    self.status2(why)
                return
            ticker = argv[3]
            if os.environ.get('OSA_SIP_TEST_TRADE'):
                print('order window: ' + ' '.join(argv), flush=True)
                return
            try:
                pid = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True).pid
            except OSError:
                self.status2('ERROR - cannot start ' + argv[0])
                return
            what = {'long': 'Buy long ', 'short': 'Sell short '}.get(side, 'Sell held ')
            at = f" (picked {price_text(snap_price(price))}: enter it in the window)" if price > 0 else ''
            self.status2(f"{what}{ticker}: order window pid {pid}{at}")

        def trade_menu(self, t, price, e):
            """The right-click menu of both charts: Buy long, Sell held shares (when the account holds free
            shares), Sell short (gated by the short gate)"""
            if not t:
                return
            p = self.current_page()
            px = price_text(snap_price(price))
            m = tk.Menu(self, tearoff=0)
            m.add_command(label=f"{t} at {px} (opens the manual order window)", state='disabled')
            m.add_separator()
            m.add_command(label=f"Buy long at ${px}", command=lambda: self.pick_from_chart(t, price, 'long'))
            free = self.free_shares(t)
            if free > 0:
                m.add_command(label=f"Sell held shares at ${px} ({free} free)",
                              command=lambda: self.pick_from_chart(t, price, 'sell'))
            a = self.acct
            gate = isinstance(a, dict) and isinstance(a.get('short'), dict) and a['short'].get('allowed') is True
            why = ('account not read' if not isinstance(a, dict) else
                   (a['short'].get('why') or '') if isinstance(a.get('short'), dict) else 'the trader has no short gate')
            if p and not p.short_ok:
                gate, why = False, 'no short selling overnight'
            m.add_command(label=f"Sell short at ${px}" + ('' if gate else f"  (not available: {why})"),
                          state='normal' if gate else 'disabled', command=lambda: self.pick_from_chart(t, price, 'short'))
            try:
                m.tk_popup(e.x_root, e.y_root)
            finally:
                m.grab_release()

        def refresh_account(self):
            argv = [str(REPO / 'automate' / 'osa_trader.sh'), 'manual-status', '--mode', 'paper', '--log-level', 'ERROR']

            def work():
                _rc, out = run_quiet(argv, 90)
                j = first_json(out)
                if isinstance(j, dict):
                    self.acct = j
            threading.Thread(target=work, daemon=True).start()
            self.after(60000, self.refresh_account)

        def free_shares(self, t):
            a = self.acct
            if not isinstance(a, dict):
                return 0

            def n(k):
                d = a.get(k)
                x = d.get(t) if isinstance(d, dict) else 0
                return int(x) if isinstance(x, (int, float)) else 0
            return max(0, n('positions') - n('auto_held') - n('tickets_selling'))

    return App()


def run_quiet(argv, timeout) -> tuple:
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return -1, ''


def run(root: str, select: int = 0, chart: str = '', chart_only: bool = False) -> int:
    app = make_app(root, chart, chart_only)
    if select > 0:
        app.after_idle(lambda: app.select_row(select - 1))
    app.mainloop()
    return 0


def smoke(root: str, select: int = 0) -> int:
    """Opens the window, draws it once and closes (the start test); runs nothing of the trader"""
    app = make_app(root, trader=False)
    app.update()
    if select > 0:
        app.select_row(select - 1)
        app.update()
    tabs = len(app.pages)
    app.destroy()
    print(f"osa_sip smoke: {tabs} tabs drawn")
    return 0


def test_trade(root: str, spec: str) -> int:
    """--test-trade=ROW:long|short: the first tab's row, the order window's command printed, nothing started"""
    row = atol(spec) - 1
    side = spec.split(':', 1)[1] if ':' in spec else 'long'
    side = side.split(':', 1)[0]
    os.environ['OSA_SIP_TEST_TRADE'] = '1'
    app = make_app(root, trader=False)
    app.update()
    app.select_row(row)
    if side == 'short' and app.pages:
        print('sell short enabled: ' + ('yes' if str(app.pages[0].sell_short.cget('state')) == 'normal' else 'no'))
    app.open_manual(row, side)
    app.destroy()
    return 0
