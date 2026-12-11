# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
trade_status: the current SIP, TAM and FAM trading status of every core, on the command line (automate/
osa_trade_status.sh). The Python DEV twin of osa_prod's cpp/osa_ops/osa_trade_status.cpp (osa_prod bd781b4): the
same options, files, output lines and exit codes. Read only: it reads the ledgers, the account files, the managers'
state files and the AI traders' agent folders. No broker call, no lock, nothing written.

  python3 -m osa_sip.trade_status [--brief] [--core NAME] [--model sip|tam|fam] [--day YYYY-MM-DD] [--now T]
                                  [--stale MIN] [--data DIR]

What it prints:
  the overall health: is every manager running, did every SIP core cycle in the last --stale minutes (default 10)
  in its trading hours (04:00-20:00 ET on a trading day), any error records in today's ledgers, any manager run
  that ended with a non-zero exit code today;
  a one-line summary per core (the 8:39 AM style);
  then per core: P/L today (realized + open at the last bar or quote), fills (side, shares, price, time), open
  positions, orders placed / working / filled, the AI trader's run count, cost and its current plan, and the
  refusal reasons (grouped, the most common first) when it did not trade.
SIP cores: PROD (the main data folder, paper; live too when it has a ledger) and every core in
cores/registry.json (cores/<core>/trading/<api>/<run_mode>/<day>.jsonl; the night session's ledger
night/<evening>.jsonl when it has fills). TAM / FAM: the cores in etc/osa_hold_manager/<model>.json
(cores/hold/<model>/<core>/trading/<api>/<mode>/{account.json, hold_<model>/book.json, hold_<model>/<day>.jsonl}).
--brief: the health lines and the one-line summaries only. --core: one core (PROD, main or a core name).
--model: one section. --day: a past day (the health checks are skipped). --now: YYYY-MM-DDTHH:MM (US Eastern, the
wrapper sets TZ) or a Unix time (the tests). --data: the data folder (default $OSA_DATA, $OSAdata, ~/osa_data: dev
reads production's data read-only).
DEV's cores (12/04/2026): without --data the dev cores are DEV's, not production's: the SIP cores of
$OSA_DEV_DATA/cores/registry.json (roots $OSA_DEV_DATA/cores/<core>) and the TAM / FAM cores of DEV's hold lists
$OSA_DEV_DATA/etc/osa_hold_manager/<model>.json (roots $OSA_DEV_DATA/cores/hold/<model>/<core>); PROD (paper / live,
the hold "main" core and the managers' state) stays the main root's. With --data DIR every file is read under DIR
exactly as the C++ does (DIR/cores, DIR/etc/osa_hold_manager): the same output byte for byte on the same folder
(automate/tests/run_osa_trade_status_tests.sh passes --data for that).
Exit: 0 healthy, 1 a problem was found (a stopped manager, a core not cycling, an error), 64 bad options,
2 an unexpected error.

Parity notes (kept on purpose so the outputs match the C++ line for line): JSON objects are walked in file order (the
C++ uses nlohmann::ordered_json), fixed-size printf buffers truncate the same way, and the night session's records
are put in front of the day's in their own (file) order, as the C++ does.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from osa_sip.broker.ledger import Ledger, DayState


# ---- small helpers ----
def envne(k, d=''):
    v = os.environ.get(k)
    return v if v else d


def read_json(p):
    try:
        t = Path(p).read_text(errors='replace')
    except OSError:
        return None
    if not t:
        return None
    try:
        return json.loads(t)
    except ValueError:
        return None


def read_lines(p):
    """A JSON-lines file; a bad line is skipped."""
    out = []
    try:
        text = Path(p).read_text(errors='replace')
    except OSError:
        return out
    for line in text.split('\n'):
        if not line.strip(' \t\r'):
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


_NUM = re.compile(r'\s*[+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan)', re.I)


def stod(s):
    """std::stod: the leading number of a string; ValueError when there is none."""
    m = _NUM.match(s)
    if not m:
        raise ValueError(s)
    return float(m.group(0))


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jnum(j, k, d=0.0):
    if not isinstance(j, dict) or k not in j:
        return d
    v = j[k]
    if is_num(v):
        return float(v)
    if isinstance(v, str):
        try:
            return stod(v)
        except ValueError:
            pass
    return d


def jstr(j, k):
    if not isinstance(j, dict) or k not in j:
        return ''
    v = j[k]
    if isinstance(v, str):
        return v
    if v is None:
        return ''
    return json.dumps(v, separators=(',', ':'))


def jbool(j, k):
    return isinstance(j, dict) and isinstance(j.get(k), bool) and j[k]


def exists(p):
    return os.path.exists(p)


def cbuf(s, n):
    """A snprintf into char[n]: at most n - 1 bytes."""
    b = s.encode()
    return s if len(b) < n else b[:n - 1].decode(errors='ignore')


def commas(v, nd):
    s = '%.*f' % (nd, abs(v))
    frac = ''
    if '.' in s:
        s, frac = s.split('.', 1)
        frac = '.' + frac
    o = ''
    for i, ch in enumerate(s):
        if i and (len(s) - i) % 3 == 0:
            o += ','
        o += ch
    return o + frac


def money(v):
    if abs(v) < 0.005:
        return '$0.00'
    return ('-' if v < 0 else '+') + '$' + commas(v, 2)


def dollars(v):
    return ('-' if v < 0 else '') + '$' + commas(v, 2)


def price(v):
    return ('%.4f' if v < 1 else '%.2f') % v


def qty(v):
    if abs(v - round(v)) < 1e-9:
        return '%.0f' % v
    return '%.4g' % v


def clip(s, n):
    s = s.replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')
    if len(s) <= n:
        return s
    return s[:n - 3] + '...'


def clock_of(iso):
    return iso[11:16] if len(iso) >= 16 else '?'


def plural(n, one='', many='s'):
    return one if n == 1 else many


def put(out, line):
    out.append(line + '\n')


def putall(out, lines):
    out.extend(line + '\n' for line in lines)


# ---- the clock (US Eastern; the wrapper sets TZ) ----
class Et:
    def __init__(self, secs):
        secs = int(secs)
        loc = time.localtime(secs)
        self.epoch = secs
        self.day = time.strftime('%Y-%m-%d', loc)
        self.hm = time.strftime('%H:%M', loc)
        self.iso = time.strftime('%Y-%m-%dT%H:%M:%S', loc)
        self.utc = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(secs))
        self.minute = loc.tm_hour * 60 + loc.tm_min
        self.wday = (loc.tm_wday + 1) % 7           # 0 = Sunday, like struct tm


_NOW = re.compile(r'\s*([+-]?\d+)-\s*([+-]?\d+)-\s*([+-]?\d+)[T ]\s*([+-]?\d+):\s*([+-]?\d+)(?::\s*([+-]?\d+))?')


def parse_now(s):
    """YYYY-MM-DDTHH:MM[:SS] (local time) or a Unix time -> epoch seconds, None when it is neither."""
    if s and s.isdigit():
        return int(s)
    m = _NOW.match(s)
    if not m:
        return None
    y, mo, d, h, mi = (int(m.group(i)) for i in range(1, 6))
    se = int(m.group(6)) if m.group(6) else 0
    try:
        return int(time.mktime((y, mo, d, h, mi, se, 0, 0, -1)))
    except (OverflowError, ValueError):
        return None


def add_days(day, n):
    try:
        return (date.fromisoformat(day[:10]) + timedelta(days=n)).isoformat()
    except ValueError:
        return day


def epoch_of_iso(iso):
    e = parse_now(iso[:19])
    return e if e is not None else 0


def ago(secs):
    secs = max(0, int(secs))
    if secs < 90:
        return '%d s ago' % secs
    if secs < 2 * 3600:
        return '%d min ago' % (secs // 60)
    if secs < 48 * 3600:
        return '%d h ago' % (secs // 3600)
    return '%d days ago' % (secs // 86400)


def session_of(m):
    if m < 4 * 60:
        return 'overnight'
    if m < 9 * 60 + 30:
        return 'pre-market'
    if m < 16 * 60:
        return 'regular session'
    if m < 20 * 60:
        return 'after hours'
    return 'night session'


def pid_alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False


# ---- options ----
class Opts:
    def __init__(self):
        self.data = self.etc = self.var = self.core = self.model = self.day = ''
        self.cores = self.hold_etc = ''     # the dev cores' folder and the hold lists' (DEV's without --data)
        self.hold_var = ''                  # the hold managers' state (DEV's var without --data)
        self.brief = False
        self.today = True
        self.stale_min = 10
        self.now = None
        self.holidays = set()
        self.trading_day = True


# ---- ledgers ----
class Fill:
    def __init__(self, time_='', ticker='', side='', purpose='', qty_=0.0, px=0.0):
        self.time, self.ticker, self.side, self.purpose, self.qty, self.px = time_, ticker, side, purpose, qty_, px


def fills_of(records):
    orders, done, out = {}, {}, []
    for r in records:
        ev = jstr(r, 'event')
        if ev == 'placed' and isinstance(r.get('intent'), dict):
            orders[jstr(r['intent'], 'client_order_id')] = r['intent']
        elif ev == 'status':
            cid = jstr(r, 'client_order_id')
            q = jnum(r, 'filled_qty')
            if not is_num(r.get('filled_price')):
                continue
            prev = done.get(cid, 0.0)
            if q - prev <= 1e-9:
                continue
            done[cid] = q
            f = Fill(jstr(r, 'time'), jstr(r, 'ticker'), qty_=q - prev, px=float(r['filled_price']))
            o = orders.get(cid)
            if o is not None:
                f.side, f.purpose = jstr(o, 'side'), jstr(o, 'purpose')
                if not f.ticker:
                    f.ticker = jstr(o, 'ticker')
            out.append(f)
    return out


def read_records(path):
    """Path.read_text().splitlines(), each stripped line json.loads'ed (a bad one skipped), as Ledger does."""
    recs = []
    try:
        text = Path(path).read_text(errors='replace')
    except OSError:
        return recs
    for line in text.splitlines():
        line = line.strip()
        if line:
            try:
                recs.append(json.loads(line))
            except ValueError:
                continue
    return recs


def records_until(path, o):
    if not exists(path):
        return []
    out = []
    for r in read_records(path):
        t = jstr(r, 'time')
        if not o.today or not t or t[:19] <= o.now.iso:
            out.append(r)
    return out


def fold(records) -> DayState:
    """The trader's own fold (broker/ledger.py) of a list of records, nothing read or written."""
    lg = Ledger.__new__(Ledger)
    lg.records = [r for r in records if isinstance(r, dict) and 'event' in r]
    return lg._fold()


def quotes_for(data, day, upto):
    """The last SIP quote tick per ticker (screeners/sip/quotes/<day>.csv: Time,Ticker,Price,Volume)."""
    q = {}
    try:
        lines = Path(data, 'screeners', 'sip', 'quotes', day + '.csv').read_text(errors='replace').split('\n')
    except OSError:
        return q
    for line in lines[1:]:
        v = line.split(',')
        while v and v[-1] == '':
            v.pop()
        if len(v) < 3 or len(v[0]) < 19 or v[0][:19] > upto:
            continue
        try:
            q[v[1]] = stod(v[2])
        except ValueError:
            pass
    return q


def bar_price(var, day, sym, upto_utc):
    """The last close in a trader's 1-minute bar cache (<var>/osa_sip/cache/bars1m/<day>/<SYM>.json, times in
    UTC), None when there is none."""
    bars = read_json(os.path.join(var, 'osa_sip', 'cache', 'bars1m', day, sym + '.json'))
    if not isinstance(bars, list):
        return None
    px = None
    for b in bars:
        t = jstr(b, 't')
        if len(t) < 19 or t[:19] > upto_utc or not isinstance(b, dict) or not is_num(b.get('c')):
            continue
        px = float(b['c'])
    return px


_WS = re.compile(r'[ \t\n\v\f\r]+')


def reason_key(r):
    """Refusal reasons grouped: the parenthesized parts and the numbers dropped, so "list runner (+14%): no break of
    the session high 6.44" and "... (+150%): ... 3" are one reason."""
    s, depth = '', 0
    for c in r:
        if c == '(':
            depth += 1
            continue
        if c == ')':
            if depth:
                depth -= 1
            continue
        if not depth:
            s += c
    keep = []
    for w in _WS.split(s):
        if not w:
            continue
        rest = w.lstrip('+-$~<>=')
        if not rest or rest[0] in '0123456789':      # a number or a lone operator (keep a trailing colon)
            if w.endswith(':') and keep:
                keep[-1] += ':'
            continue
        keep.append(w)
    o = ' '.join(keep)
    while ' :' in o:
        o = o.replace(' :', ':', 1)
    return o or r


class Reasons:
    def __init__(self):
        self.total = 0
        self.count = {}
        self.example = {}
        self.tickers = set()

    def add(self, ticker, reason):
        if not reason:
            return
        self.total += 1
        k = reason_key(reason)
        self.count[k] = self.count.get(k, 0) + 1
        self.example[k] = (ticker + ': ' if ticker else '') + reason
        if ticker:
            self.tickers.add(ticker)

    def top(self, n):
        return sorted(sorted(self.count.items()), key=lambda kv: -kv[1])[:n]


# ---- the AI trader ----
class Agent:
    def __init__(self):
        self.configured = self.enabled = self.killed = False
        self.model = self.windows = ''
        self.every = 0
        self.cap = 0.0
        self.runs = self.failed = 0
        self.cost = 0.0
        self.last_time = self.last_error = ''
        self.last_rc = 0
        self.plan_time = self.plan_reason = ''
        self.plan_entries = []


def stamp_time(name):
    """trade_plan_20261202_085119 -> 08:51"""
    u = name.rfind('_')
    if u < 0 or len(name) < u + 5:
        return '?'
    return name[u + 1:u + 3] + ':' + name[u + 3:u + 5]


def load_agent(cfg, root, day_dir):
    a = Agent()
    if isinstance(cfg, dict):
        a.configured = True
        a.enabled = jbool(cfg, 'enabled')
        a.model = jstr(cfg, 'model')
        if not a.model and isinstance(cfg.get('command'), list):    # a command backend: its --model
            c = cfg['command']
            for i in range(len(c) - 1):
                if c[i] == '--model' and isinstance(c[i + 1], str):
                    a.model = c[i + 1]
        if not a.model:
            a.model = jstr(cfg, 'backend')
        if isinstance(cfg.get('windows'), list):
            a.windows = ', '.join(x[0] + '-' + x[1] for x in cfg['windows']
                                  if isinstance(x, list) and len(x) == 2 and isinstance(x[0], str) and isinstance(x[1], str))
        a.every = int(jnum(cfg, 'every_min'))
        a.cap = jnum(cfg, 'max_cost_usd_per_day')
    a.killed = exists(os.path.join(root, 'KILL'))
    if not exists(day_dir):
        return a
    a.configured = True
    costs = read_lines(os.path.join(day_dir, 'costs.jsonl'))
    for c in costs:
        a.cost += jnum(c, 'cost_usd')
    runs = read_lines(os.path.join(day_dir, 'runs.log'))
    a.runs = len(runs) if runs else len(costs)
    for r in runs:
        rc = int(jnum(r, 'rc'))
        if rc != 0:
            a.failed += 1
        a.last_time = clock_of(jstr(r, 'time'))
        a.last_rc = rc
        if rc != 0:
            e = jstr(r, 'stderr') or jstr(r, 'stdout')
            a.last_error = clip(e, 160)
    try:
        plans = sorted(n for n in os.listdir(day_dir) if n.startswith('trade_plan_') and n.endswith('.json'))
    except OSError:
        plans = []
    if plans:
        p = read_json(os.path.join(day_dir, plans[-1]))
        a.plan_time = stamp_time(plans[-1][:-5])
        a.plan_reason = jstr(p, 'reason')
        if isinstance(p, dict) and isinstance(p.get('entries'), list):
            for e in p['entries']:
                d = e if isinstance(e, dict) else {}
                t = jstr(e, 'ticker')
                if 'buy' in d:
                    s = t + ' buy ' + price(jnum(e, 'buy'))
                elif 'entry_low' in d:
                    s = t + ' buy ' + price(jnum(e, 'entry_low')) + '-' + price(jnum(e, 'entry_high'))
                elif 'short' in d:
                    s = t + ' short ' + price(jnum(e, 'short'))
                else:
                    s = t
                if 'stop' in d:
                    s += ' stop ' + price(jnum(e, 'stop'))
                if 'target' in d:
                    s += ' target ' + price(jnum(e, 'target'))
                if isinstance(d.get('targets'), list):
                    tg = [price(float(x)) for x in d['targets'] if is_num(x)]
                    if tg:
                        s += ' targets ' + '/'.join(tg)
                a.plan_entries.append(s)
    return a


def print_agent(a, ind, out):
    if not a.configured or (not a.enabled and not a.runs and not a.killed):
        return
    head = ind + 'AI trader: '
    if a.killed:
        head += 'KILLED (agent/KILL), '
    elif not a.enabled:
        head += 'off, '
    if a.model:
        head += a.model + ', '
    if a.windows:
        head += 'window ' + a.windows + (' every %d min' % a.every if a.every else '') + ', '
    head += cbuf('%d run%s today, $%.2f' % (a.runs, plural(a.runs), a.cost), 96)
    if a.cap > 0:
        head += cbuf(' of the $%.2f daily cap' % a.cap, 96)
    if a.last_time:
        head += '; last run ' + a.last_time + (' FAILED (rc %d)' % a.last_rc if a.last_rc else ' ok')
    put(out, head)
    if a.failed:
        put(out, '%s  %d failed run%s today%s' % (ind, a.failed, plural(a.failed),
                                                     '; last error: ' + a.last_error if a.last_error else ''))
    if a.plan_time:
        put(out, ind + '  Plan ' + a.plan_time + ': ' + ('; '.join(a.plan_entries) if a.plan_entries else 'no entries'))
        if a.plan_reason:
            put(out, ind + '    ' + clip(a.plan_reason, 220))


# ---- health ----
class Health:
    def __init__(self):
        self.problems = []


def manager_health(state_path, who, o, h):
    """A manager's state.json: running (its pid alive, its clock moving), paused, gated off.
    Returns (state or None, line)."""
    s = read_json(state_path)
    if not isinstance(s, dict):
        if o.today:
            h.problems.append(who + ': no manager state file')
        return None, 'no manager state (' + state_path + ')'
    pid = int(jnum(s, 'pid'))
    now = jnum(s, 'now')
    alive = pid_alive(pid)
    age = o.now.epoch - int(now) if now > 0 else -1
    line = 'manager ' + ('running (pid %d)' % pid if alive else 'NOT running')
    if age >= 0:
        line += ', state ' + ago(age)
    if jbool(s, 'paused'):
        line += ', PAUSED'
    if jbool(s, 'stopped'):
        line += ', STOPPED'
    gate = s.get('gate')
    if isinstance(gate, dict) and isinstance(gate.get('ok'), bool) and not gate['ok']:
        line += ', gated off (' + jstr(gate, 'reason') + ')'
    if not o.today:
        return s, line
    if not alive:
        h.problems.append(who + ': manager not running')
    elif age > 5 * 60:
        h.problems.append(who + ': manager state not updated for ' + ago(age))
    return s, line


def run_summary(summary):
    """A manager run summary without the data-feed notes ("INFO data_feeds: paid (...) | no new entries; ...")."""
    return '; '.join(p for p in summary.split(' | ') if p and not p.startswith('INFO '))


class RunFails:
    def __init__(self):
        self.n = self.warn = 0
        self.last = ''


def history_fails(path, o, core=''):
    """A manager's history.jsonl: the runs today that ended with a non-zero exit code."""
    f = RunFails()
    midnight = epoch_of_iso(o.day + 'T00:00:00')
    for r in read_lines(path):
        if core and jstr(r, 'core') != core:
            continue
        if jnum(r, 'start') < midnight or jnum(r, 'start') >= midnight + 86400:
            continue
        rc = int(jnum(r, 'rc'))
        if rc == 0:
            continue
        kind, summ = jstr(r, 'kind'), jstr(r, 'summary')
        if rc == 2 and kind == 'full':     # a hold model run with stocks it could not analyze: a warning
            f.warn += 1
            continue
        f.n += 1
        e = summ.find('ERROR')
        f.last = kind + ' rc %d: ' % rc + clip(summ[e:] if e >= 0 else summ, 140)
    return f


def active_hours(o):
    return o.today and o.trading_day and 4 * 60 + 5 <= o.now.minute < 20 * 60


# ---- SIP cores ----
class Held:
    def __init__(self, ticker, shares, avg):
        self.ticker, self.shares, self.avg = ticker, shares, avg
        self.last = 0.0
        self.marked = False
        self.stop = ''


class SipCore:
    def __init__(self):
        self.name = self.label = self.mode = self.api = self.mode_dir = self.var = self.state_path = ''
        self.is_prod = False
        self.records = []
        self.fills = []
        self.held = []
        self.working = []
        self.realized = self.unrealized = 0.0
        self.spendable = -1.0
        self.placed = self.filled_orders = self.cancelled = self.errors = 0
        self.last_error = self.last_cycle = self.manager_line = self.manager_last = ''
        self.refused = Reasons()
        self.agent = Agent()
        self.night_fills = False


def core_label(name):
    if name == 'ai_core_a':
        return 'Claude AI'
    if name == 'ai_core_b':
        return 'Gemini AI'
    if name in ('main', 'public'):
        return 'PROD'
    return name


def working_line(od, sip):
    w = jstr(od, 'side') + ' ' + qty(jnum(od, 'quantity')) + ' ' + jstr(od, 'ticker')
    if jstr(od, 'order_type') == 'STOP_LOSS':
        w += ' stop ' + price(jnum(od, 'stop_price'))
    elif not sip or is_num(od.get('limit_price')):
        w += ' @ ' + price(jnum(od, 'limit_price'))
    if sip:
        fq = jnum(od, 'filled_qty')
        if fq > 0:
            w += ' (' + qty(fq) + ' filled)'
    return w + ' since ' + clock_of(jstr(od, 'placed_at'))


def load_sip(c, o, h):
    c.records = records_until(os.path.join(c.mode_dir, o.day + '.jsonl'), o)
    # the night session (20:00-04:00) is its own ledger, named by the evening it started
    night = records_until(os.path.join(c.mode_dir, 'night', add_days(o.day, -1) + '.jsonl'), o)
    nf = fills_of(night)
    for f in nf:
        c.fills.append(f)
        c.night_fills = True
    if nf:                       # its fills count today too: in front of the day's, in file order, as the C++ does
        c.records[0:0] = night
    st = fold(c.records)
    for f in fills_of(c.records):
        if not any(n.time == f.time and n.ticker == f.ticker for n in nf):
            c.fills.append(f)
    c.fills.sort(key=lambda f: f.time)
    c.placed = st.placed
    for od in st.orders.values():
        s = od.get('status')
        if s == 'FILLED':
            c.filled_orders += 1
        elif s == 'CANCELLED':
            c.cancelled += 1
    for od in st.open_orders():
        c.working.append(working_line(od, True))
    for hd in st.holdings.values():
        c.realized += hd.realized
    q = None
    upto_utc = o.now.utc if o.today else '9999'
    for t, hd in st.held().items():
        x = Held(t, float(hd.shares), hd.avg_cost)
        px = bar_price(c.var, o.day, t, upto_utc)
        if px is None:
            px = bar_price(o.var, o.day, t, upto_utc)
        if px is not None:
            x.last, x.marked = px, True
        else:
            if q is None:
                q = quotes_for(o.data, o.day, o.now.iso if o.today else '9999')
            if t in q:
                x.last, x.marked = q[t], True
            else:
                x.last = x.avg
        if t in st.stops and is_num(st.stops[t]):
            x.stop = price(float(st.stops[t]))
        c.unrealized += x.shares * (x.last - x.avg)
        c.held.append(x)
    for r in c.records:
        ev = jstr(r, 'event')
        if ev in ('refused', 'risk_refusal', 'quota_skip'):
            c.refused.add(jstr(r, 'ticker'), jstr(r, 'reason'))
        elif ev == 'error':
            c.errors += 1
            m = jstr(r, 'message') or jstr(r, 'error') or jstr(r, 'reason')
            c.last_error = clock_of(jstr(r, 'time')) + ' ' + clip(m, 140)
        elif ev == 'cycle_ok':
            c.last_cycle = jstr(r, 'time')
        elif ev == 'cash':
            c.spendable = jnum(r, 'spendable', -1.0)
    # health
    who = 'SIP ' + c.label
    ms, c.manager_line = manager_health(c.state_path, who, o, h)
    # a core with extended hours off cycles before the open without writing its ledger: the manager's own last
    # cycle counts too (state last_start.cycle, or last when it was a cycle)
    if o.today and isinstance(ms, dict):
        mc = 0
        if isinstance(ms.get('last_start'), dict):
            mc = int(jnum(ms['last_start'], 'cycle'))
        if isinstance(ms.get('last'), dict):
            last = ms['last']
            if jstr(last, 'kind') == 'cycle':
                mc = max(mc, int(jnum(last, 'start')))
            c.manager_last = clip(run_summary(jstr(last, 'summary')), 160)
            if int(jnum(last, 'rc')) != 0 or ('result' in last and jstr(last, 'result') != 'ok'):
                h.problems.append('%s: last manager %s ended %s rc %d' % (who, jstr(last, 'kind'), jstr(last, 'result'),
                                                                          int(jnum(last, 'rc'))))
        if 0 < mc <= o.now.epoch and (not c.last_cycle or mc > epoch_of_iso(c.last_cycle)):
            c.last_cycle = Et(mc).iso
    if o.today:
        if c.errors:
            h.problems.append('%s: %d error record%s today (last %s)' % (who, c.errors, plural(c.errors), c.last_error))
        if active_hours(o):
            age = o.now.epoch - epoch_of_iso(c.last_cycle) if c.last_cycle else -1
            if age < 0:
                h.problems.append(who + ': no cycle today')
            elif age > o.stale_min * 60:
                h.problems.append(who + ': last cycle ' + clock_of(c.last_cycle) + ' (' + ago(age) + ')')
        rf = history_fails(os.path.join(os.path.dirname(c.state_path), 'history.jsonl'), o)
        if rf.n:
            h.problems.append('%s: %d manager run%s failed today (last %s)' % (who, rf.n, plural(rf.n), rf.last))


def sip_cores(o):
    out = []
    # PROD: the main data folder, every API's paper (and live, when it has today's ledger)
    tdir = os.path.join(o.data, 'trading')
    try:
        apis = sorted(n for n in os.listdir(tdir) if os.path.isdir(os.path.join(tdir, n)))
    except OSError:
        apis = []
    for mode in ('paper', 'live'):
        for api in apis:
            md = os.path.join(tdir, api, mode)
            if not os.path.isdir(md):
                continue
            if mode == 'live' and not exists(os.path.join(md, o.day + '.jsonl')):
                continue
            c = SipCore()
            c.name, c.is_prod, c.mode, c.api, c.mode_dir, c.var = 'PROD', True, mode, api, md, o.var
            c.label = 'PROD' + (' LIVE' if mode == 'live' else '')
            c.state_path = os.path.join(o.var, 'osa_sip_trader_manager', mode, 'state.json')
            out.append(c)
    reg = read_json(os.path.join(o.cores, 'registry.json'))
    prod = jstr(reg, 'production')
    if isinstance(reg, dict) and isinstance(reg.get('cores'), dict):
        for name in reg['cores']:
            if name == prod or name == 'public':
                continue
            d = os.path.join(o.cores, name)
            cj = read_json(os.path.join(d, 'core.json'))
            c = SipCore()
            c.name, c.label = name, core_label(name)
            c.mode = jstr(cj, 'run_mode') or 'virtual'
            c.api = 'webull'
            bp = cj.get('broker_profiles') if isinstance(cj, dict) else None
            if isinstance(bp, list) and bp and isinstance(bp[0], str):
                c.api = bp[0]
            c.mode_dir = os.path.join(d, 'trading', c.api, c.mode)
            c.var = os.path.join(d, 'var')
            c.state_path = os.path.join(c.var, 'osa_sip_trader_manager', c.mode, 'state.json')
            if isinstance(cj, dict) and 'agent' in cj:
                c.agent = load_agent(cj['agent'], os.path.join(d, 'agent'), os.path.join(d, 'agent', o.day))
            out.append(c)
    return out


def fills_brief(fills):
    v = [('bought ' if f.side == 'BUY' else 'sold ' if f.side == 'SELL' else f.side + ' ') + qty(f.qty) + ' ' + f.ticker
         + ' at $' + price(f.px) + ' (' + clock_of(f.time) + ')' for f in fills]
    if len(v) > 6:
        n = len(v)
        v = v[:5] + ['and %d more' % (n - 5)]
    return ', '.join(v)


def top_reason(r):
    t = r.top(1)
    if not t:
        return ''
    return '"%s" (%d of %d refusals)' % (t[0][0], t[0][1], r.total)


def sip_summary(c):
    s = c.label + ': '
    pnl = c.realized + c.unrealized
    if c.fills:
        tk = sorted({f.ticker for f in c.fills})
        s += money(pnl) + ' on ' + ', '.join(tk) + '. ' + fills_brief(c.fills) + '. '
        s += 'Flat now.' if not c.held else 'Holding ' + ', '.join(qty(x.shares) + ' ' + x.ticker for x in c.held) + '.'
        if c.working:
            s += ' %d order%s working.' % (len(c.working), plural(len(c.working)))
    elif c.placed > 0:
        s += 'placed %d order%s, none filled' % (c.placed, plural(c.placed))
        s += '.' if not c.working else ' (%d still working).' % len(c.working)
    else:
        s += 'no trades.'
        if c.refused.total:
            s += ' Top refusal: ' + top_reason(c.refused) + '.'
        elif c.manager_last:
            s += ' Manager: ' + c.manager_last + '.'
    a = c.agent
    if a.configured and (a.enabled or a.runs):
        s += cbuf(' AI: %d runs, $%.2f' % (a.runs, a.cost), 64)
        if a.killed:
            s += ', KILLED'
        if a.plan_time:
            s += '; plan ' + a.plan_time + ': ' + ('; '.join(a.plan_entries) if a.plan_entries else 'no entries')
        s += '.'
    return s


def fill_line(f):
    return cbuf('    %s  %-4s %6s %-6s @ %-9s %s' % (clock_of(f.time), f.side, qty(f.qty), f.ticker, price(f.px), f.purpose), 160)


def print_sip(c, o, out):
    out.append('\n== ' + c.label + (' (' + c.name + ')' if c.label != c.name else '') + '  [' + c.mode + ', ' + c.api + '] ==\n')
    if not c.last_cycle:
        cyc = 'no cycle today'
    else:
        cyc = 'last cycle ' + clock_of(c.last_cycle) + (' (' + ago(o.now.epoch - epoch_of_iso(c.last_cycle)) + ')' if o.today else '')
    put(out, '  Health: %s; %s; %d error%s today' % (c.manager_line, cyc, c.errors, plural(c.errors)))
    if c.manager_last:
        put(out, '  Manager\'s last run: ' + c.manager_last)
    line = '  P/L today: %s (realized %s, open %s)' % (money(c.realized + c.unrealized), money(c.realized), money(c.unrealized))
    if c.spendable >= 0:
        line += '; spendable cash ' + dollars(c.spendable)
    put(out, line)
    if not c.fills:
        put(out, '  Fills: none')
    else:
        put(out, '  Fills (%d%s):' % (len(c.fills), ", incl. last night's session" if c.night_fills else ''))
        putall(out, [fill_line(f) for f in c.fills])
    if not c.held:
        put(out, '  Open positions: none (flat)')
    else:
        put(out, '  Open positions:')
        for x in c.held:
            put(out, cbuf('    %-6s %6s sh  avg %-9s last %-9s%s open %s%s' % (
                x.ticker, qty(x.shares), price(x.avg), price(x.last), '' if x.marked else '(no quote)',
                money(x.shares * (x.last - x.avg)), '  stop ' + x.stop if x.stop else ''), 200))
    put(out, '  Orders: %d placed today, %d filled, %d cancelled, %d working' % (c.placed, c.filled_orders, c.cancelled,
                                                                                    len(c.working)))
    putall(out, ['    working: ' + w for w in c.working])
    if c.refused.total:
        put(out, '  Refused: %d checks on %d tickers; most common:' % (c.refused.total, len(c.refused.tickers)))
        for k, n in c.refused.top(3 if c.fills else 5):
            put(out, '    %d x %s' % (n, clip(c.refused.example[k] if n == 1 else k, 110)))
    print_agent(c.agent, '  ', out)


# ---- TAM / FAM (the hold models) ----
class HoldCore:
    def __init__(self):
        self.model = self.name = self.label = self.mode = self.dir = self.mode_dir = ''
        self.trader_off = self.missing = False
        self.cash = self.start_cash = self.equity = self.open_pnl = self.realized_closed = 0.0
        self.positions = []
        self.working = []
        self.fills = []
        self.placed = self.shorts = 0
        self.skipped = Reasons()
        self.agent = Agent()
        self.last_run = ''
        self.fails = RunFails()


def hold_cores(model, o, h):
    """(the cores, the manager line) of one hold model."""
    out = []
    cfg = read_json(os.path.join(o.hold_etc, 'osa_hold_manager', model + '.json'))
    mode = jstr(cfg, 'trader_mode') or 'virtual'
    trader_main = jbool(cfg, 'trader_main')
    up = 'TAM' if model == 'tam' else 'FAM'
    mdir = os.path.join(o.hold_var, 'osa_hold_manager', model)
    st, mgr_line = manager_health(os.path.join(mdir, 'state.json'), up, o, h)
    if isinstance(st, dict) and isinstance(st.get('next'), dict):
        mgr_line += ', next ' + jstr(st['next'], 'kind') + ' at ' + jstr(st['next'], 'at')
    hist = os.path.join(mdir, 'history.jsonl')
    history = read_lines(hist)
    if not isinstance(cfg, dict) or not isinstance(cfg.get('cores'), list):
        return out, mgr_line
    for name in cfg['cores']:
        if not isinstance(name, str):
            continue
        c = HoldCore()
        c.model, c.name, c.label, c.mode = model, name, core_label(name), mode
        is_main = name == 'main'
        c.dir = o.data if is_main else os.path.join(o.cores, 'hold', model, name)
        c.mode_dir = os.path.join(c.dir, 'trading', 'webull', mode)
        c.fails = history_fails(hist, o, name)
        for r in history:
            if jstr(r, 'core') == name and jnum(r, 'start') < o.now.epoch + 1:
                end = time.strftime('%m/%d %H:%M', time.localtime(int(jnum(r, 'end'))))
                c.last_run = '%s %s rc %d' % (jstr(r, 'kind'), end, int(jnum(r, 'rc')))
        who = up + ' ' + c.label
        if o.today and c.fails.n:
            h.problems.append('%s: %d run%s failed today (last %s)' % (who, c.fails.n, plural(c.fails.n), c.fails.last))
        if is_main and not trader_main:
            c.trader_off = True
            out.append(c)
            continue
        acct = read_json(os.path.join(c.mode_dir, 'account.json'))
        if not isinstance(acct, dict):
            c.missing = True
            out.append(c)
            continue
        c.cash, c.start_cash = jnum(acct, 'cash'), jnum(acct, 'start_cash')
        unsettled = sum(jnum(u, 'amount') for u in acct['unsettled']) if isinstance(acct.get('unsettled'), list) else 0.0
        last = acct.get('last', {})
        book = read_json(os.path.join(c.mode_dir, 'hold_' + model, 'book.json'))
        bpos = book['positions'] if isinstance(book, dict) and isinstance(book.get('positions'), dict) else {}
        mv = 0.0
        if isinstance(acct.get('positions'), dict):
            for t in acct['positions']:
                p = acct['positions'][t]
                sh, cost = jnum(p, 'shares'), jnum(p, 'cost')
                avg = cost / sh if sh else 0.0
                lp = jnum(last, t, avg)
                mv += sh * lp
                pnl = sh * lp - cost
                c.open_pnl += pnl
                stop = targets = ''
                for k in bpos:
                    bp = bpos[k]
                    if jstr(bp, 'ticker') == t and jstr(bp, 'status') == 'open':
                        if jnum(bp, 'stop') > 0:
                            stop = price(jnum(bp, 'stop'))
                        if 'plan_id' in bp:
                            targets = 'manual' if jstr(bp, 'plan_id').startswith('manual') else ''
                c.positions.append(cbuf('%-6s %6s sh  avg %-9s last %-9s open %s%s%s' % (
                    t, qty(sh), price(avg), price(lp), money(pnl), '  stop ' + stop if stop else '',
                    '  (' + targets + ')' if targets else ''), 220))
        if isinstance(acct.get('shorts'), dict):
            c.shorts = len(acct['shorts'])
        if isinstance(book, dict) and isinstance(book.get('closed'), list):
            c.realized_closed = sum(jnum(x, 'realized') for x in book['closed'])
        c.equity = c.cash + unsettled + mv
        recs = records_until(os.path.join(c.mode_dir, 'hold_' + model, o.day + '.jsonl'), o)
        c.fills = fills_of(recs)
        ds = fold(recs)
        c.placed = ds.placed
        c.working = [working_line(od, False) for od in ds.open_orders()]
        for r in recs:
            if jstr(r, 'event') in ('hold_skip', 'risk_refusal', 'virtual_miss'):
                c.skipped.add(jstr(r, 'ticker'), jstr(r, 'reason'))
        adir = os.path.join(c.dir, 'agent')
        core_cfg = read_json(os.path.join(o.cores, name, 'core.json'))
        acfg = core_cfg.get('agent') if isinstance(core_cfg, dict) else None
        if isinstance(acfg, dict):       # the hold agent runs at the manager's agent_points, not the SIP window
            acfg = {k: v for k, v in acfg.items() if k not in ('windows', 'every_min', 'max_cost_usd_per_day')}
            acfg['enabled'] = exists(adir)
        if exists(adir):
            c.agent = load_agent(acfg, adir, os.path.join(adir, 'hold_' + model, o.day))
        out.append(c)
    return out, mgr_line


def hold_summary(c):
    s = c.label + ': '
    if c.trader_off:
        return s + 'the PROD hold trader is off (trader_main false); model runs only.'
    if c.missing:
        return s + 'no account file.'
    n = len(c.positions)
    s += 'equity %s (%s since the start), %d open position%s (open %s)' % (dollars(c.equity), money(c.equity - c.start_cash),
                                                                           n, plural(n), money(c.open_pnl))
    s += '; today ' + fills_brief(c.fills) if c.fills else '; no fills today'
    if c.placed:
        s += ', %d order%s placed' % (c.placed, plural(c.placed))
    if not c.fills and c.skipped.total:
        s += '; top skip: ' + top_reason(c.skipped)
    a = c.agent
    if a.configured and (a.runs or a.failed):
        s += cbuf('; AI %d run%s, $%.2f' % (a.runs, plural(a.runs), a.cost), 64)
        if a.failed:
            s += ', %d FAILED' % a.failed
    return s + '.'


def print_hold(c, out):
    out.append('\n== ' + c.label + (' (' + c.name + ')' if c.label != c.name else '') + '  [' + c.model + ', ' + c.mode + '] ==\n')
    line = '  Last manager run: ' + (c.last_run or 'none')
    if c.fails.n:
        line += '; %d failed today (last %s)' % (c.fails.n, c.fails.last)
    if c.fails.warn:
        line += '; %d model run%s with skipped stocks (rc 2)' % (c.fails.warn, plural(c.fails.warn))
    put(out, line)
    if c.trader_off:
        put(out, '  Trader: off for PROD (trader_main false in etc/osa_hold_manager/' + c.model + '.json)')
        return
    if c.missing:
        put(out, '  No account file in ' + c.mode_dir)
        return
    put(out, '  Account: equity %s, cash %s, start %s, P/L since the start %s (open %s, closed trades %s)' % (
        dollars(c.equity), dollars(c.cash), dollars(c.start_cash), money(c.equity - c.start_cash), money(c.open_pnl),
        money(c.realized_closed)))
    if not c.positions:
        put(out, '  Open positions: none')
    else:
        put(out, '  Open positions (%d):' % len(c.positions))
        putall(out, ['    ' + p for p in c.positions])
    if c.shorts:
        put(out, '  Shorts: %d' % c.shorts)
    if not c.fills:
        put(out, '  Fills today: none')
    else:
        put(out, '  Fills today:')
        putall(out, [fill_line(f) for f in c.fills])
    put(out, '  Orders: %d placed today, %d working' % (c.placed, len(c.working)))
    putall(out, ['    working: ' + w for w in c.working])
    if c.skipped.total:
        put(out, '  Skipped / refused: %d; most common:' % c.skipped.total)
        for k, n in c.skipped.top(3):
            put(out, '    %d x %s' % (n, clip(c.skipped.example[k] if n == 1 else k, 110)))
    print_agent(c.agent, '  ', out)


USAGE = ('usage: osa_trade_status [--brief] [--core NAME] [--model sip|tam|fam] [--day YYYY-MM-DD] [--now T] '
         '[--stale MIN] [--data DIR]\n'
         '  the current SIP, TAM and FAM trading status of every core (read only)\n')


def usage(rc):
    sys.stderr.write(USAGE)
    return rc


def atoi(s):
    m = re.match(r'\s*[+-]?\d+', s)
    return int(m.group(0)) if m else 0


def run(argv, out):
    """The report text goes to out (a list of chunks, written as is: the C++ stream's exact text); returns the exit code."""
    o = Opts()
    now = int(time.time())
    i = 0
    while i < len(argv):
        a = argv[i]
        needs = a in ('--core', '--model', '--day', '--now', '--stale', '--data')
        if needs and i + 1 >= len(argv):
            return usage(64)
        v = argv[i + 1] if needs else ''
        i += 2 if needs else 1
        if a in ('--brief', '-b'):
            o.brief = True
        elif a == '--core':
            o.core = v
        elif a == '--model':
            o.model = v.lower()
            if o.model not in ('sip', 'tam', 'fam'):
                return usage(64)
        elif a == '--day':
            o.day = v
        elif a == '--now':
            p = parse_now(v)
            if p is None:
                return usage(64)
            now = p
        elif a == '--stale':
            o.stale_min = max(1, atoi(v))
        elif a == '--data':
            o.data = v
        elif a in ('-h', '--help'):
            return usage(0)
        else:
            sys.stderr.write('osa_trade_status: unknown option ' + a + '\n')
            return usage(64)
    given = bool(o.data)
    if not o.data:
        o.data = envne('OSA_DATA', envne('OSAdata', envne('HOME') + '/osa_data'))
    o.etc = envne('OSAetc', o.data + '/etc')
    o.var = envne('OSAvar', o.data + '/var')
    if given:       # the C++'s folders, under --data (the parity fixtures)
        o.cores, o.hold_etc, o.hold_var = os.path.join(o.data, 'cores'), o.etc, o.var
    else:           # DEV's cores, hold lists and hold managers' state (12/04/2026), never production's
        dev = os.path.expanduser(envne('OSA_DEV_DATA', envne('HOME') + '/osa_public_data'))
        o.cores, o.hold_etc, o.hold_var = os.path.join(dev, 'cores'), os.path.join(dev, 'etc'), os.path.join(dev, 'var')
    o.now = Et(now)
    if not o.day or o.day == o.now.day:
        o.day = o.now.day
    else:
        o.today = False
        o.now = Et(epoch_of_iso(o.day + 'T23:59:59'))
    for p in (o.etc + '/osa_sip_manager/config.json', o.var + '/osa_sip_manager/config.json'):
        if not exists(p):
            continue
        d = read_json(p)
        if isinstance(d, dict) and isinstance(d.get('holidays'), list):
            o.holidays.update(x for x in d['holidays'] if isinstance(x, str))
        break
    o.trading_day = o.now.wday not in (0, 6) and o.day not in o.holidays
    want = 'PROD' if o.core in ('main', 'public', 'prod') else o.core

    def match(name, label):
        return not want or name == want or label == want or (want == 'PROD' and name in ('main', 'PROD'))

    h = Health()
    sip = []
    if o.model in ('', 'sip'):
        for c in sip_cores(o):
            if match(c.name, c.label):
                load_sip(c, o, h)
                sip.append(c)
    hold = []
    hold_mgr = {}
    for m in ('tam', 'fam'):
        if o.model and o.model != m:
            continue
        hh = Health()
        cores, hold_mgr[m] = hold_cores(m, o, hh)
        keep = [c for c in cores if match(c.name, c.label)]
        if keep or not want:
            hold.append((m, keep))
            for p in hh.problems:     # a core filter keeps the manager's problems and that core's only
                mine = not want or ': manager' in p or ': no manager' in p
                if any(' ' + c.label + ':' in p for c in keep):
                    mine = True
                if mine:
                    h.problems.append(p)
    if not sip and not hold:
        sys.stderr.write('osa_trade_status: no core named ' + o.core + '\n')
        return 64

    # the header and the overall health
    host = socket.gethostname()[:63].split('.')[0]
    if o.today:
        when = o.now.hm + ' ET (' + (session_of(o.now.minute) if o.trading_day else 'no market today') + ')'
    else:
        when = '(end of day)'
    put(out, 'OSA trading status, ' + o.day + ' ' + when + ' on ' + host)
    cycling = sum(1 for c in sip if c.last_cycle and (not o.today or o.now.epoch - epoch_of_iso(c.last_cycle) <= o.stale_min * 60))
    if not o.today:
        put(out, 'Past day: the health checks are skipped.')
    elif not h.problems:
        if sip:
            n = len(sip)
            if active_hours(o):
                line = 'All %d SIP core%s cycling with no errors' % (n, ' is' if n == 1 else 's are')
            else:
                line = 'SIP: %d core%s (outside 04:00-20:00 trading hours), no errors' % (n, plural(n))
            put(out, line + ('.' if not hold else '; the TAM/FAM managers are running with no failed runs.'))
        else:
            put(out, 'The TAM/FAM managers are running with no failed runs.')
    else:
        put(out, '%d problem%s (%d of %d SIP cores cycled in the last %d min):' % (
            len(h.problems), plural(len(h.problems)), cycling, len(sip), o.stale_min))
        putall(out, ['  ! ' + p for p in h.problems])

    put(out, '')
    if sip:
        put(out, 'SIP (day trading):')
        putall(out, ['* ' + sip_summary(c) for c in sip])
    for m, cores in hold:
        put(out, ('TAM (swing trades)' if m == 'tam' else 'FAM (fundamental holds)') + ': ' + hold_mgr[m])
        putall(out, ['* ' + hold_summary(c) for c in cores])
    rc = 0 if not h.problems else 1
    if o.brief:
        return rc

    if sip:
        out.append('\n---------------- SIP cores ----------------')      # no newline: the next write starts with one
        for c in sip:
            print_sip(c, o, out)
    for m, cores in hold:
        out.append('\n---------------- ' + ('TAM' if m == 'tam' else 'FAM') + ' cores ----------------')
        for c in cores:
            print_hold(c, out)
    out.append('\nOpen P/L marks: the last 1-minute bar close in the trader\'s bar cache, else the last SIP quote, else cost.\n')
    return rc


def main(argv=None):
    out = []
    try:
        rc = run(sys.argv[1:] if argv is None else argv, out)
    except Exception as error:      # the C++ main's catch: a message and exit 2
        sys.stdout.write(''.join(out))
        sys.stderr.write('osa_trade_status: %s\n' % error)
        return 2
    sys.stdout.write(''.join(out))
    sys.stdout.flush()
    return rc


if __name__ == '__main__':
    sys.exit(main())
