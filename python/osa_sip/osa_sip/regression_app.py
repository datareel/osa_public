# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Regression Models (Tk): the monitor of the two regression models, the SIP model and the SIP trader - the DEV
port of PROD's C++ window cpp/osa_regression (wxWidgets), the same data and numbers. It re-reads every 5 seconds:

  var/osa_regression/<model>/corrections.json    the fit in force (regression/store.py)
  var/osa_regression/<model>/history/*.json      every earlier fit
  db/regression/<model>/human.json               the owner's override (regression/human.py; else the old
                                                 var/osa_regression/<model>/human.json)
  screeners/sip/validation/learning.jsonl        the SIP model's picks and outcomes
  trading/<api>/<mode>/YYYY-MM-DD.jsonl          the trader's corrections lines (today)

and shows the cards (each model's fit age and host, your overrides, what the trader applied last), the SIP model
(score correction, buy and target distance per session over time; predicted score against the result; the
sessions, findings and features) and the SIP trader (size factor, score floor raise and buy limit offset per
session over time for the mode; every mode's sessions and the findings). The Regressions panel on the right sets
the overrides (apply, off per session, strength, freeze), each confirmed, in the same human.json files that
regression/human.py reads; every change is recorded in db/monitor/human_actions.jsonl.

  automate/osa_regression_gui.sh [--data=DIR] [--core=NAME] [--mode=paper|live|virtual] [--api=webull]
                                 [--osa-home=DIR] [--dump] [--smoke]
"""
from __future__ import annotations

import datetime
import json
import math
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import trades_app as T
from .regression import store

WM_CLASS = 'osa_regression_tk'
TITLE = 'OSA Regression Models'
VERSION = '0.10'
DESCRIPTION = 'OSA monitor: regression models'
HEADER_HEIGHT = 124
PHASES = ('pre', 'regular', 'post')
PHASE_NAMES = ('Pre-market', 'Day', 'After hours')
SERIES = ('#7b5ed6', '#2a78d6', '#e08a1e')
MODELS = (('sip', 'SIP model (scores and levels)'), ('sip_trader', 'SIP trader (buy price, size, score floor)'))


# ----------------------------------------------------------- #
# Data (osa_regression.cpp RegState)
# ----------------------------------------------------------- #

def read_json_file(path) -> object:
    """JSON from a file; NaN (Python writes it) read as null (C++ ReadJsonFile)."""
    try:
        t = Path(path).read_text(encoding='utf-8')
    except OSError:
        return None
    try:
        return T.parse_json(t.replace('NaN', 'null'))
    except ValueError:
        return None


def read_plain_json(path) -> object:
    try:
        return T.parse_json(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


_ISO = re.compile(r'(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)')


def epoch_of(iso: str) -> float:
    """Seconds since 1970 of an ISO time with or without its UTC offset (without: local time)."""
    if not isinstance(iso, str) or len(iso) < 19:
        return 0.0
    m = _ISO.match(iso)
    if not m:
        return 0.0
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    z = next((i for i in range(19, len(iso)) if iso[i] in '+-'), -1)
    if z < 0:
        try:
            return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))
        except (OverflowError, ValueError):
            return 0.0
    om = re.match(r'(\d+)(?::(\d+))?', iso[z + 1:])
    oh, omin = (int(om.group(1)), int(om.group(2) or 0)) if om else (0, 0)
    off = (oh * 3600 + omin * 60) * (-1 if iso[z] == '-' else 1)
    try:
        return datetime.datetime(y, mo, d, h, mi, s, tzinfo=datetime.timezone.utc).timestamp() - off
    except ValueError:
        return 0.0


@dataclass
class ModelData:
    name: str
    current: object = None
    human: object = None
    history: list = field(default_factory=list)     # [(epoch, doc)], oldest first, the current fit last
    trader_source: str = ''


@dataclass
class LearnRow:
    score: float
    net: float
    session: str
    day: str
    win: bool


class RegState:
    def __init__(self, root: str, api: str = 'webull', mode: str = 'paper'):
        self.root, self.api, self.mode = root, api, mode
        self.sip = ModelData('sip')
        self.trader = ModelData('sip_trader')
        self.learning: list[LearnRow] = []
        self.loaded = 0.0
        self.today = T.today

    def dir(self, model: str) -> str:
        return str(store.model_dir(model, self.root))

    def load_model(self, m: ModelData) -> None:
        m.current = read_json_file(f"{self.dir(m.name)}/corrections.json")
        m.human = read_json_file(store.override_file(m.name, 'human.json', self.root))
        m.history = []
        try:
            files = sorted(str(p) for p in Path(self.dir(m.name), 'history').iterdir() if p.suffix == '.json')
        except OSError:
            files = []
        for f in files:
            d = read_json_file(f)
            if not isinstance(d, dict):
                continue
            t = epoch_of(T.jstr(d, 'generated'))
            if t > 0:
                m.history.append((t, d))
        if isinstance(m.current, dict):
            t = epoch_of(T.jstr(m.current, 'generated'))
            if t > 0 and (not m.history or m.history[-1][0] < t):
                m.history.append((t, m.current))

    def load(self) -> 'RegState':
        self.load_model(self.sip)
        self.load_model(self.trader)
        self.learning = []
        try:
            with open(f"{self.root}/screeners/sip/validation/learning.jsonl", encoding='utf-8') as f:
                lines = f.read().splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                r = T.parse_json(line.replace('NaN', 'null'))
            except ValueError:
                continue
            if not isinstance(r, dict) or r.get('entered') is not True or not T._is_num(r.get('net_pct')):
                continue
            s = T.jstr(r['features'], 'Sessions') if isinstance(r.get('features'), dict) else ''
            session = 'pre' if s.startswith('Pre-market') else ('post' if 'After' in s and 'Market' not in s else 'regular')
            self.learning.append(LearnRow(T.jnum(r, 'predicted_score'), float(r['net_pct']), session,
                                          T.jstr(r, 'session_day'), T.jstr(r, 'outcome') == 'Win'))
        self.trader.trader_source = ''
        try:
            with open(T.trader_event_file(self.root, self.api, self.mode, self.today()), encoding='utf-8') as f:
                for line in f:
                    if '"corrections"' not in line:
                        continue
                    try:
                        r = T.parse_json(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and T.jstr(r, 'event') == 'corrections':
                        self.trader.trader_source = (T.clock_text(T.clock_seconds(T.jstr(r, 'time')), False) + '  '
                                                     + T.jstr(r, 'source'))
        except OSError:
            pass
        self.loaded = time.time()
        return self

    def trader_fit(self, doc) -> object:
        """The trader fit of the shown broker and mode."""
        if not isinstance(doc, dict) or not isinstance(doc.get('apis'), dict) or not isinstance(doc['apis'].get(self.api), dict):
            return None
        return doc['apis'][self.api].get(self.mode)

    def sip_series(self, key: str, mult: float = 1.0) -> list:
        out = []
        for i, p in enumerate(PHASES):
            pts = [(t, T.jnum(d['phases'][p], key) * mult) for t, d in self.sip.history
                   if isinstance(d.get('phases'), dict) and p in d['phases']]
            out.append((PHASE_NAMES[i], SERIES[i], pts))
        return out

    def trader_series(self, key: str) -> list:
        out = []
        for i, p in enumerate(PHASES):
            pts = []
            for t, d in self.trader.history:
                fit = self.trader_fit(d)
                if isinstance(fit, dict) and isinstance(fit.get('phases'), dict) and p in fit['phases']:
                    pts.append((t, T.jnum(fit['phases'][p], key, 1.0 if key[0] == 's' else 0.0)))
            out.append((PHASE_NAMES[i], SERIES[i], pts))
        return out


def override_text(h) -> str:
    if not isinstance(h, dict):
        return 'none: applied as fitted'
    if h.get('apply', True) is False:
        return 'OFF (by you)'
    parts = []
    if h.get('freeze') is True:
        parts.append('frozen on ' + T.jstr(h, 'frozen_generated')[:16])
    s = T.jnum(h, 'strength', 1.0)
    if s < 1:
        parts.append('strength %.0f%%' % (s * 100))
    off = [p for p in h.get('phases_off') or [] if isinstance(p, str)] if isinstance(h.get('phases_off'), list) else []
    if off:
        parts.append('off in ' + ', '.join(off))
    return ', '.join(parts) if parts else 'none: applied as fitted'


def header_cards(st: RegState, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    cards = []
    for m in (st.sip, st.trader):
        title = 'SIP model regression' if m.name == 'sip' else 'SIP trader regression'
        if not isinstance(m.current, dict):
            cards.append(dict(label=title, value='no fit yet', colour='muted', lines=[]))
            continue
        age = (now - epoch_of(T.jstr(m.current, 'generated'))) / 60
        colour = 'down' if age > 36 * 60 else ('warn' if age > 30 else 'up')
        value = 'fit %.0f min ago' % age if age < 90 else 'fit %.1f h ago' % (age / 60)
        lines = ['at ' + T.jstr(m.current, 'generated')[:16] + ' on ' + T.jstr(m.current, 'host'),
                 f"{len(m.history)} fits kept"]
        if age > 36 * 60:
            lines.append('older than 36 h: not applied')
        cards.append(dict(label=title, value=value, colour=colour, lines=lines))
    so, to = override_text(st.sip.human), override_text(st.trader.human)
    anyo = not so.startswith('none') or not to.startswith('none')
    cards.append(dict(label='Your overrides', value='in force' if anyo else 'none', colour='warn' if anyo else 'up',
                      lines=['SIP: ' + so, 'SIP trader: ' + to]))
    src = st.trader.trader_source
    cards.append(dict(label=f"Trader applied ({st.mode}, today)", value=src[:5] if src else 'no cycle yet', colour='text',
                      lines=[src[7:] if len(src) > 7 else '']))
    return cards


def P(j, k: str, f: str, mult: float = 1.0) -> str:
    if not isinstance(j, dict) or not T._is_num(j.get(k)):
        return '-'
    return f % (j[k] * mult)


SIP_SESSION_COLS = [('Session', 12), ('Picks', -6), ('Entered', -8), ('Won', -6), ('Promised', -9), ('Avg net', -8),
                    ('T1 hit', -7), ('Stopped', -8), ('No entry', -9), ('Score', -7), ('Buy', -6), ('Targets', -8),
                    ('Stop', -6)]
SIP_FEATURE_COLS = [('Feature (day picks)', 22), ('Points per sd', -14), ('Coefficient', -12), ('Mean', -10), ('Sd', -10)]
FINDING_COLS = [('Severity', 9), ('Area', 18), ('Finding', 110)]
TRADER_SESSION_COLS = [('Mode', 8), ('Session', 12), ('Fit', 8), ('Attempts', -9), ('Trades', -7), ('Won', -6),
                       ('Avg net', -8), ('Filled', -7), ('Missed winners', -15), ('Buy offset', -11), ('Size', -7),
                       ('Floor', -7)]
TRADER_FINDING_COLS = [('Severity', 9), ('Area', 24), ('Finding', 104)]


def findings_rows(doc) -> tuple[list, list]:
    rows, colours = [], []
    if isinstance(doc, dict) and isinstance(doc.get('findings'), list):
        for f in doc['findings']:
            sev = T.jstr(f, 'severity')
            rows.append([sev, T.jstr(f, 'area'), T.jstr(f, 'text')])
            colours.append('down' if sev == 'high' else ('warn' if sev == 'medium' else 'text2'))
    return rows, colours


def tables(st: RegState) -> dict:
    """Every table's rows and colour keys (Fill)."""
    out = {}
    sd = st.sip.current
    phases = sd.get('phases') if isinstance(sd, dict) and isinstance(sd.get('phases'), dict) else {}
    rows = []
    for i, p in enumerate(PHASES):
        if p not in phases:
            continue
        f = phases[p]
        rows.append([PHASE_NAMES[i], P(f, 'n_picks', '%.0f'), P(f, 'n_entered', '%.0f'), P(f, 'win_rate', '%.0f%%', 100),
                     P(f, 'promised_win_rate', '%.0f%%', 100), P(f, 'avg_net_pct', '%+.2f%%', 100),
                     P(f, 't1_rate', '%.0f%%', 100), P(f, 'stop_rate', '%.0f%%', 100), P(f, 'no_entry_rate', '%.0f%%', 100),
                     P(f, 'score_offset', '%+.1f'), P(f, 'dip_factor', 'x%.2f'), P(f, 'target_factor', 'x%.2f'),
                     P(f, 'stop_factor', 'x%.2f')])
    out['sip_sessions'] = (rows, [])
    rows, colours = [], []
    reg = phases.get('regular')
    if isinstance(reg, dict) and isinstance(reg.get('features'), dict):
        ff = reg['features']
        for _k, name in sorted((-abs(T.jnum(v, 'points_per_sd')), k) for k, v in ff.items()):
            f = ff[name]
            pts = T.jnum(f, 'points_per_sd')
            rows.append([name, '%+.2f' % pts, P(f, 'coef', '%+.4f'), P(f, 'mean', '%.3f'), P(f, 'sd', '%.3f')])
            colours.append('up' if pts > 0 else 'down')
    out['sip_features'] = (rows, colours)
    out['sip_findings'] = findings_rows(sd)
    rows, colours = [], []
    td = st.trader.current
    if isinstance(td, dict) and isinstance(td.get('apis'), dict) and isinstance(td['apis'].get(st.api), dict):
        a = td['apis'][st.api]
        for mode in sorted(a):                       # nlohmann objects iterate in key order
            m = a[mode]
            if not isinstance(m, dict) or not isinstance(m.get('phases'), dict):
                continue
            for i, p in enumerate(PHASES):
                if p not in m['phases']:
                    continue
                f = m['phases'][p]
                rows.append([mode, PHASE_NAMES[i], 'active' if m.get('active') is True else 'too few',
                             P(f, 'attempts', '%.0f'), P(f, 'trades', '%.0f'), P(f, 'win_rate', '%.0f%%', 100),
                             P(f, 'avg_net_pct', '%+.2f%%', 100), P(f, 'fill_rate', '%.0f%%', 100),
                             P(f, 'missed_winner_rate', '%.0f%%', 100), P(f, 'entry_offset_pct', '%+.2f%%'),
                             P(f, 'size_factor', 'x%.3f'), P(f, 'floor_raise', '%+.1f')])
                colours.append('text' if mode == st.mode else 'muted')
    out['trader_sessions'] = (rows, colours)
    out['trader_findings'] = findings_rows(td)
    return out


# ----------------------------------------------------------- #
# The overrides (regression_control.cpp): human.json as regression/human.py reads it
# ----------------------------------------------------------- #

def human_file(root: str, model: str) -> Path:
    return store.override_file(model, 'human.json', root)


def fit_text(root: str, model: str, mode: str, api: str) -> str:
    d = read_plain_json(store.corrections_file(model, root))
    if not isinstance(d, dict):
        return 'no fit yet'
    gen = T.jstr(d, 'generated')
    out = 'fit ' + (gen[5:16] if len(gen) >= 16 else gen) + ' (' + T.jstr(d, 'host') + ')'
    if model == 'sip':
        ph = d.get('phases') if isinstance(d.get('phases'), dict) else {}
        for p in PHASES:
            if p not in ph:
                continue
            f = ph[p]
            out += '\n%s: score %+.1f, buy x%.2f, targets x%.2f, stop x%.2f' % (
                p, T.jnum(f, 'score_offset', 0.0), T.jnum(f, 'dip_factor', 1.0), T.jnum(f, 'target_factor', 1.0),
                T.jnum(f, 'stop_factor', 1.0))
        return out
    mode = 'live' if mode == 'live_preview' else mode
    apis = d.get('apis') if isinstance(d.get('apis'), dict) else {}
    fit = apis.get(api, {}).get(mode) if isinstance(apis.get(api), dict) else None
    if not isinstance(fit, dict):
        return out + '\n' + mode + ': no fit'
    if fit.get('active') is not True:
        out += '\n' + mode + ": not enough trades yet (paper's careful parts apply)"
    ph = fit.get('phases') if isinstance(fit.get('phases'), dict) else {}
    for p in PHASES:
        if p not in ph:
            continue
        f = ph[p]
        out += '\n%s: buy %+.2f%%, size x%.3f, floor %+.1f (%d trades)' % (
            p, T.jnum(f, 'entry_offset_pct', 0.0), T.jnum(f, 'size_factor', 1.0), T.jnum(f, 'floor_raise', 0.0),
            int(T.jnum(f, 'trades', 0)))
    return out


def override_state(d) -> dict:
    """What the panel shows of a human.json: apply, freeze, strength (0-100), sessions off, the state line."""
    d = d if isinstance(d, dict) else {}
    apply = d.get('apply', True) is not False
    freeze = d.get('freeze') is True
    strength = T.jnum(d, 'strength', 1.0)
    off = [x for x in d.get('phases_off') or [] if isinstance(x, str)] if isinstance(d.get('phases_off'), list) else []
    sv = int(strength * 100 + 0.5)
    if not apply:
        state = 'OFF (by you)'
    else:
        parts = []
        if freeze:
            parts.append('frozen on ' + (T.jstr(d, 'frozen_generated') if 'frozen_generated' in d else '?')[:16])
        if strength < 1:
            parts.append('strength %d%%' % sv)
        if off:
            parts.append('off in ' + ', '.join(off))
        state = ', '.join(parts) or 'applied as fitted'
    return {'apply': apply, 'freeze': freeze, 'strength': sv, 'off': off, 'state': state}


def change_apply(on: bool):
    return (('apply the corrections again' if on else 'stop applying the corrections (the model keeps fitting)'),
            lambda d: d.__setitem__('apply', on))


def change_phase(phase: str, off: bool):
    def f(d):
        lst = [x for x in d.get('phases_off') or [] if isinstance(x, str) and x != phase]
        if off:
            lst.append(phase)
        d['phases_off'] = lst
    return ('no corrections in the ' if off else 'corrections again in the ') + phase + ' session', f


def change_strength(v: int):
    return f"every correction at {v}% of its fitted size", lambda d: d.__setitem__('strength', v / 100.0)


def change_freeze(root: str, model: str, on: bool):
    def f(d):
        d['freeze'] = on
        if on:
            frozen = store.override_file(model, 'frozen.json', root)
            frozen.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(store.corrections_file(model, root), frozen)
            except OSError:
                pass
            fz = read_plain_json(frozen)
            d['frozen_generated'] = fz.get('generated', '') if isinstance(fz, dict) else ''
    return ('keep applying the current fit (newer fits are not used until unfrozen)' if on
            else 'apply the newest fit again'), f


def save_override(root: str, model: str, what: str, change, reason: str = '', mode: str = 'paper') -> str:
    """Applies a change to the model's human.json (temp + rename) and records it; '' or the error."""
    path = human_file(root, model)
    d = read_plain_json(path)
    if not isinstance(d, dict):
        d = {}
    change(d)
    if reason:
        d['reason'] = reason
    d['updated'] = T.now_iso()
    d['by'] = 'osa_monitor'
    error = ''
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(path) + '.tmp')
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, path)
    except OSError as e:
        error = str(e)
    T.append_human_action(root, {'time': T.now_iso(), 'action': 'regression_override', 'model': model, 'detail': what,
                                 'override': d, 'reason': reason, 'rc': 1 if error else 0, 'mode': mode,
                                 'user': os.environ.get('USER', '')})
    return error


def code_reads_overrides(osa_home: str) -> bool:
    """osa_public reads human.json in python (regression/human.py)."""
    return os.path.exists(f"{osa_home}/python/osa_sip/osa_sip/regression/human.py")


# ----------------------------------------------------------- #
# The --dump text
# ----------------------------------------------------------- #

def _table_text(title: str, cols: list, rows: list) -> list[str]:
    out = [f"{title} ({len(rows)})"]
    if not rows:
        return out + ['  none']
    widths = [max(len(c[0]), *(len(str(r[i])) for r in rows)) for i, c in enumerate(cols)]

    def line(vals):
        return '  ' + '  '.join(str(v).rjust(w) if c[1] < 0 else str(v).ljust(w)
                                for v, w, c in zip(vals, widths, cols)).rstrip()
    return out + [line([c[0] for c in cols])] + [line(r) for r in rows]


def dump_text(st: RegState, osa_home: str = '', now: float | None = None) -> str:
    lines = [f"{TITLE}  root {st.root}  broker {st.api}  mode {st.mode}", '']
    for c in header_cards(st, now):
        lines.append(f"[{c['label']}] {c['value']}")
        lines += ['  ' + x for x in c['lines'] if x]
    lines.append('')
    lines.append('Regression control (overrides)')
    for model, title in MODELS:
        s = override_state(read_plain_json(human_file(st.root, model)))
        lines.append(f"  {title}: {s['state']}  (apply {'on' if s['apply'] else 'off'}, strength {s['strength']}%, "
                     f"off in {', '.join(s['off']) or 'none'}, freeze {'on' if s['freeze'] else 'off'})")
        lines.append(f"    file {human_file(st.root, model)}")
        lines += ['    ' + x for x in fit_text(st.root, model, st.mode, st.api).split('\n')]
    lines.append('')
    t = tables(st)
    lines += _table_text('SIP model sessions', SIP_SESSION_COLS, t['sip_sessions'][0]) + ['']
    lines += _table_text('SIP model findings', FINDING_COLS, t['sip_findings'][0]) + ['']
    lines += _table_text('SIP model features', SIP_FEATURE_COLS, t['sip_features'][0]) + ['']
    lines += _table_text(f"SIP trader sessions ({st.api})", TRADER_SESSION_COLS, t['trader_sessions'][0]) + ['']
    lines += _table_text('SIP trader findings', TRADER_FINDING_COLS, t['trader_findings'][0]) + ['']
    lines.append('Charts (points per session: last value)')
    for title, series in (('SIP score corrections', st.sip_series('score_offset')),
                          ('SIP buy distance factor', st.sip_series('dip_factor')),
                          ('SIP target distance factor', st.sip_series('target_factor')),
                          (f"SIP trader size factor ({st.mode})", st.trader_series('size_factor')),
                          ('SIP trader score floor raise', st.trader_series('floor_raise')),
                          ('SIP trader buy limit offset', st.trader_series('entry_offset_pct'))):
        lines.append(f"  {title}: " + ', '.join(f"{n} {len(p)} ({p[-1][1]:+.4g})" if p else f"{n} 0"
                                                 for n, _c, p in series))
    lines.append(f"  SIP picks scatter: {len(st.learning)} entered SIP picks")
    return '\n'.join(lines) + '\n'


# ----------------------------------------------------------- #
# Tk view
# ----------------------------------------------------------- #

def draw_header(pt, width: int, st: RegState) -> None:
    p = pt.pal
    pt.c.create_rectangle(0, 0, width, HEADER_HEIGHT, fill=p['bg'], outline='')
    pad, n, y, h = 10, 4, 8, HEADER_HEIGHT - 16
    w = max(200, (width - pad * (n + 1)) // n)
    x = pad
    for c in header_cards(st):
        pt.card(x, y, w, h, c['label'], c['value'], p[c['colour']], c['lines'], p['border'])
        x += w + pad


def draw_time_chart(pt, r: tuple, title: str, series: list, base: float, f: str) -> None:
    p = pt.pal
    rx, ry, rw, rh = r
    pt.round_rect(rx, ry, rw, rh, 8, fill=p['surface'], outline=p['border'])
    small, head = pt.font(8), pt.font(9, True)
    pt.text(title, rx + 12, ry + 8, p['text2'], head)
    lx = rx + rw - 12
    for name, colour, _pts in reversed(series):
        lx -= pt.width(name, small)
        pt.text(name, lx, ry + 9, colour, small)
        lx -= 12
        pt.c.create_line(lx, ry + 16, lx + 9, ry + 16, fill=colour, width=2)
        lx -= 10
    left, right, top, bottom = rx + 56, rx + rw - 14, ry + 32, ry + rh - 24
    t0, t1, lo, hi = 1e300, -1e300, base, base
    for _n, _c, pts in series:
        for t, v in pts:
            t0, t1, lo, hi = min(t0, t), max(t1, t), min(lo, v), max(hi, v)
    if t0 > t1 or right - left < 40:
        pt.text('no fits yet', left, top + 10, p['muted'], pt.font(9))
        return
    if t1 - t0 < 3600:
        t1 = t0 + 3600
    if hi - lo < 1e-6:
        hi, lo = hi + 0.5, lo - 0.5
    padv = (hi - lo) * 0.1
    lo, hi = lo - padv, hi + padv
    step = T.nice_step(hi - lo, 4)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step

    def X(t):
        return left + int((t - t0) / (t1 - t0) * (right - left))

    def Y(v):
        return bottom - int((v - lo) / (hi - lo) * (bottom - top))
    v = lo
    while v <= hi + step / 2:
        pt.c.create_line(left, Y(v), right, Y(v), fill=p['grid'])
        label = f % v
        pt.text(label, left - 6 - pt.width(label, small), Y(v) - 7, p['muted'], small)
        v += step
    pt.c.create_line(left, Y(base), right, Y(base), fill=p['text2'], dash=(4, 3))
    one_day = t1 - t0 < 86400 * 1.5
    for i in range(5):
        t = t0 + (t1 - t0) * i / 4
        label = time.strftime('%H:%M' if one_day else '%m-%d %H:%M', time.localtime(t))
        w = pt.width(label, small)
        x = max(left, min(X(t) - w // 2, right - w))
        pt.text(label, x, bottom + 5, p['muted'], small)
    for _n, colour, pts in series:
        if not pts:
            continue
        coords = []
        for i, (t, v) in enumerate(pts):         # steps: a correction holds until the next fit
            if i:
                coords += [X(t), Y(pts[i - 1][1])]
            coords += [X(t), Y(v)]
        if len(coords) >= 4:
            pt.c.create_line(*coords, fill=colour, width=2)
        x, y = coords[-2], coords[-1]
        pt.c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=colour, outline=colour)


def draw_scatter(pt, r: tuple, rows: list) -> None:
    p = pt.pal
    rx, ry, rw, rh = r
    pt.round_rect(rx, ry, rw, rh, 8, fill=p['surface'], outline=p['border'])
    small, head = pt.font(8), pt.font(9, True)
    pt.text('SIP picks: predicted score (across) vs result (entered picks)', rx + 12, ry + 8, p['text2'], head)
    lx = rx + rw - 12
    for i in (2, 1, 0):
        lx -= pt.width(PHASE_NAMES[i], small)
        pt.text(PHASE_NAMES[i], lx, ry + 9, SERIES[i], small)
        lx -= 12
        pt.c.create_oval(lx, ry + 12, lx + 8, ry + 20, fill=SERIES[i], outline='')
        lx -= 10
    left, right, top, bottom = rx + 56, rx + rw - 14, ry + 32, ry + rh - 28
    if not rows or right - left < 40:
        pt.text('no learning rows yet', left, top + 10, p['muted'], pt.font(9))
        return
    s0, s1, lo, hi = 1e9, -1e9, 0.0, 0.0
    for x in rows:
        s0, s1, lo, hi = min(s0, x.score), max(s1, x.score), min(lo, x.net), max(hi, x.net)
    s0 = math.floor(s0 / 10) * 10
    s1 = max(math.ceil(s1 / 10) * 10, s0 + 10)
    lo, hi = max(lo, -0.3), min(hi, 0.5)
    step = T.nice_step(hi - lo, 4)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step

    def X(s):
        return left + int((s - s0) / (s1 - s0) * (right - left))

    def Y(v):
        v = min(max(v, lo), hi)
        return bottom - int((v - lo) / (hi - lo) * (bottom - top))
    v = lo
    while v <= hi + step / 2:
        pt.c.create_line(left, Y(v), right, Y(v), fill=p['text2'] if abs(v) < step / 1000 else p['grid'])
        label = '%+.0f%%' % (v * 100)
        pt.text(label, left - 6 - pt.width(label, small), Y(v) - 7, p['muted'], small)
        v += step
    s = s0
    while s <= s1 + 0.5:
        label = '%.0f' % s
        pt.text(label, X(s) - pt.width(label, small) // 2, bottom + 5, p['muted'], small)
        s += 10
    for x in rows:
        c = SERIES[0 if x.session == 'pre' else (2 if x.session == 'post' else 1)]
        cx, cy = X(x.score), Y(x.net)
        pt.c.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=T.blend(c, p['surface'], 150), outline=c)
    mean = []
    s = s0
    while s < s1:
        vals = [x.net for x in rows if s <= x.score < s + 10]
        if vals:
            mean.append((X(s + 5), Y(sum(vals) / len(vals))))
        s += 10
    if len(mean) > 1:
        pt.c.create_line(*[c for m in mean for c in m], fill=p['text'], width=2)
    for x, y in mean:
        pt.c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=p['text'], outline=p['text'])


class RegressionControlPanel:
    """The Regressions panel (regression_control.cpp): apply, off per session, strength, freeze, each confirmed."""

    def __init__(self, parent, root: str, home: str, mode, api: str = 'webull', pal: dict | None = None):
        import tkinter as tk
        from tkinter import ttk
        self.tk = tk
        self.root, self.home, self.mode, self.api = root, home, mode, api
        self.pal = pal or T.LIGHT
        self.ok = False
        self.frame = f = ttk.Frame(parent, padding=6)
        ttk.Label(f, text='Regression control (human correction)',
                  font=('TkDefaultFont', 11, 'bold')).pack(anchor='w', pady=(0, 6))
        ttk.Label(f, text='Reason (recorded with the change)', foreground=self.pal['muted']).pack(anchor='w')
        self.reason = tk.StringVar(value='')
        ttk.Entry(f, textvariable=self.reason).pack(fill='x', pady=(0, 6))
        self.models = {}
        for name, title in MODELS:
            m = {'title': title}
            ttk.Label(f, text=title, font=('TkDefaultFont', 10, 'bold')).pack(anchor='w', pady=(8, 0))
            m['fit'] = ttk.Label(f, text='', foreground=self.pal['text2'], wraplength=340, font=('TkDefaultFont', 9))
            m['fit'].pack(anchor='w', fill='x', pady=(4, 0))
            m['state'] = ttk.Label(f, text='', wraplength=340)
            m['state'].pack(anchor='w', fill='x', pady=(4, 0))
            m['apply'] = tk.BooleanVar(value=True)
            m['apply_cb'] = ttk.Checkbutton(f, text='Apply the corrections', variable=m['apply'],
                                            command=lambda n=name: self.on_apply(n))
            m['apply_cb'].pack(anchor='w', pady=(6, 0))
            row = ttk.Frame(f)
            row.pack(anchor='w', pady=(4, 0))
            ttk.Label(row, text='Off in:').pack(side='left', padx=(0, 6))
            m['off'] = {}
            for p in PHASES:
                v = tk.BooleanVar(value=False)
                cb = ttk.Checkbutton(row, text=p, variable=v, command=lambda n=name, p=p: self.on_off(n, p))
                cb.pack(side='left', padx=(0, 6))
                m['off'][p] = (v, cb)
            row = ttk.Frame(f)
            row.pack(fill='x', pady=(4, 0))
            m['strength_label'] = ttk.Label(row, text='Strength 100%', width=13)
            m['strength_label'].pack(side='left')
            m['strength'] = tk.IntVar(value=100)
            m['scale'] = ttk.Scale(row, from_=0, to=100, orient='horizontal',
                                   command=lambda v, n=name: self.on_slide(n, v))
            m['quiet'] = True
            m['scale'].set(100)
            m['quiet'] = False
            m['scale'].pack(side='left', fill='x', expand=True)
            m['scale'].bind('<ButtonRelease-1>', lambda _e, n=name: self.on_strength(n))
            m['dragging'] = False
            m['freeze'] = tk.BooleanVar(value=False)
            m['freeze_cb'] = ttk.Checkbutton(f, text='Freeze on the current fit', variable=m['freeze'],
                                             command=lambda n=name: self.on_freeze(n))
            m['freeze_cb'].pack(anchor='w', pady=(4, 4))
            self.models[name] = m
        self.note = ttk.Label(f, text='', foreground=self.pal['warn'])
        self.note.pack(anchor='w', pady=4)
        ttk.Label(f, text='Overrides only make corrections smaller or older, never larger. SIP reads them at its next '
                          'run, the trader at its next cycle.', foreground=self.pal['muted'], wraplength=340).pack(anchor='w')
        self.update_state()

    def set_root(self, root: str) -> None:
        self.root = root
        self.update_state()

    def set_api(self, api: str) -> None:
        self.api = api
        self.update_state()

    def update_state(self) -> None:
        self.ok = code_reads_overrides(self.home)
        for name, m in self.models.items():
            s = override_state(read_plain_json(human_file(self.root, name)))
            m['apply'].set(s['apply'])
            m['freeze'].set(s['freeze'])
            for p, (v, _cb) in m['off'].items():
                v.set(p in s['off'])
            if not m['dragging'] and int(round(float(m['scale'].get()))) != s['strength']:
                m['quiet'] = True                   # a set from the file is no drag
                m['scale'].set(s['strength'])
                m['quiet'] = False
                m['strength_label'].configure(text=f"Strength {s['strength']}%")
            for w in [m['apply_cb'], m['freeze_cb'], m['scale']] + [cb for _v, cb in m['off'].values()]:
                w.state(['!disabled'] if self.ok else ['disabled'])
            m['fit'].configure(text=fit_text(self.root, name, self.mode(), self.api))
            m['state'].configure(text=s['state'], foreground=self.pal['up'] if s['state'] == 'applied as fitted'
                                 else self.pal['warn'])
        self.note.configure(text='' if self.ok else 'Not read by the installed code yet:\nneeds regression/human.py.')

    def confirm(self, name: str, what: str) -> bool:
        from tkinter import messagebox
        text = (f"{self.models[name]['title']}: {what}\n\nApplies to every account mode (the corrections are shared)."
                f"\nFile: {human_file(self.root, name)}")
        return messagebox.askyesno('Confirm regression override', text, default='no', icon='question', parent=self.frame)

    def save(self, name: str, what: str, change) -> None:
        if not self.ok or not self.confirm(name, what):
            self.update_state()
            return
        error = save_override(self.root, name, what, change, self.reason.get(), self.mode())
        if error:
            from tkinter import messagebox
            messagebox.showerror('OSA regression control', 'Could not save: ' + error, parent=self.frame)
        self.update_state()

    def on_apply(self, name: str) -> None:
        what, change = change_apply(self.models[name]['apply'].get())
        self.save(name, what, change)

    def on_off(self, name: str, phase: str) -> None:
        what, change = change_phase(phase, self.models[name]['off'][phase][0].get())
        self.save(name, what, change)

    def on_slide(self, name: str, v) -> None:
        m = self.models.get(name)
        if m is None or m.get('quiet', True):
            return
        m['dragging'] = True
        m['strength_label'].configure(text=f"Strength {int(round(float(v)))}%")

    def on_strength(self, name: str) -> None:
        m = self.models[name]
        m['dragging'] = False
        if not self.ok:
            return
        what, change = change_strength(int(round(float(m['scale'].get()))))
        self.save(name, what, change)

    def on_freeze(self, name: str) -> None:
        on = self.models[name]['freeze'].get()
        if on and not store.corrections_file(name, self.root).exists():
            from tkinter import messagebox
            messagebox.showinfo('OSA regression control', 'There is no fit to freeze yet.', parent=self.frame)
            self.update_state()
            return
        what, change = change_freeze(self.root, name, on)
        self.save(name, what, change)


class App:
    def __init__(self, opt: dict, master=None):
        import tkinter as tk
        from tkinter import ttk
        import tkinter.font as tkfont
        from .window_icon import set_window_icon
        self.tk, self.ttk = tk, ttk
        self.opt = dict(opt)
        self.win = master or tk.Tk(className=WM_CLASS)
        set_window_icon(self.win)
        from .legal_notices import add_legal_menu
        add_legal_menu(self.win)   # Help > About / Legal Notices
        self.pal = T.palette()
        self.win.title(TITLE)
        self.win.geometry('1600x980')
        self.win.configure(background=self.pal['bg'])
        style = ttk.Style(self.win)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('Treeview', rowheight=max(22, tkfont.nametofont('TkDefaultFont').metrics('linespace') + 6))
        self.cw = tkfont.nametofont('TkDefaultFont').measure('0')
        self.cores = T.load_cores(self.opt['main_root'])
        self.st = RegState(self.opt['root'], self.opt['api'], self.opt['mode']).load()
        self._build()
        self.fill()
        self._timer = self.win.after(5000, self.on_timer)

    def _canvas(self, parent, height, draw):
        cv = self.tk.Canvas(parent, height=height, highlightthickness=0, background=self.pal['bg'])
        cv.pack(fill='x')
        self.canvases.append((cv, draw))
        cv.bind('<Configure>', lambda _e, cv=cv, draw=draw: self.paint_one(cv, draw))
        return cv

    def _build(self):
        tk, ttk = self.tk, self.ttk
        self.canvases = []
        self.status = ttk.Label(self.win, text='', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self._canvas(self.win, HEADER_HEIGHT, lambda pt, w, h: draw_header(pt, w, self.st))
        bar = ttk.Frame(self.win, padding=(10, 4))
        bar.pack(fill='x')
        ttk.Label(bar, text='Core').pack(side='left')
        labels = [c.label() for c in self.cores]
        self.core_var = tk.StringVar(value=next((c.label() for c in self.cores if c.name == self.opt.get('core')), labels[0]))
        cb = ttk.Combobox(bar, textvariable=self.core_var, values=labels, state='readonly', width=22)
        cb.pack(side='left', padx=(4, 12))
        cb.bind('<<ComboboxSelected>>', lambda _e: self.on_core())
        ttk.Label(bar, text='Broker').pack(side='left')
        b = T.find_broker(self.opt['api'])
        self.broker_var = tk.StringVar(value=(b[1] + ('' if b[2] else ' (framework)')) if b else 'WeBull')
        cb = ttk.Combobox(bar, textvariable=self.broker_var, state='readonly', width=14,
                          values=[b[1] + ('' if b[2] else ' (framework)') for b in T.BROKERS])
        cb.pack(side='left', padx=(4, 12))
        cb.bind('<<ComboboxSelected>>', lambda _e: self.on_broker())
        body = ttk.Frame(self.win)
        body.pack(fill='both', expand=True)
        side = ttk.Frame(body)                   # the panel scrolls, like the C++ wxScrolledWindow
        side.pack(side='right', fill='y', padx=(0, 6), pady=6)
        scroller = tk.Canvas(side, width=380, highlightthickness=0)
        ys = ttk.Scrollbar(side, orient='vertical', command=scroller.yview)
        scroller.configure(yscrollcommand=ys.set)
        ys.pack(side='right', fill='y')
        scroller.pack(side='left', fill='y', expand=True)
        inner = ttk.Frame(scroller)
        scroller.create_window(0, 0, window=inner, anchor='nw', width=380)
        inner.bind('<Configure>', lambda _e: scroller.configure(scrollregion=scroller.bbox('all')))
        for seq, delta in (('<Button-4>', -1), ('<Button-5>', 1)):
            scroller.bind_all(seq, lambda e, d=delta: scroller.yview_scroll(d, 'units')
                              if str(e.widget).startswith(str(side)) else None, add='+')
        self.control = RegressionControlPanel(inner, self.opt['root'], self.opt['osa_home'], lambda: self.opt['mode'],
                                              self.opt['api'], self.pal)
        self.control.frame.pack(fill='both', expand=True)
        book = ttk.Notebook(body)
        book.pack(side='left', fill='both', expand=True, padx=6, pady=6)
        self.trees = {}
        sip = ttk.Frame(book)
        book.add(sip, text='SIP model')

        def half(pt, w, h, left, right):
            hw = (w - 30) // 2
            left(pt, (10, 6, hw, h - 12))
            right(pt, (20 + hw, 6, hw, h - 12))
        self._canvas(sip, 260, lambda pt, w, h: half(
            pt, w, h, lambda pt, r: draw_time_chart(pt, r, 'Score corrections by session (points)',
                                                    self.st.sip_series('score_offset'), 0, '%+.1f'),
            lambda pt, r: draw_scatter(pt, r, self.st.learning)))
        self._canvas(sip, 220, lambda pt, w, h: half(
            pt, w, h, lambda pt, r: draw_time_chart(pt, r, 'Buy distance factor by session (1 = as planned)',
                                                    self.st.sip_series('dip_factor'), 1, 'x%.2f'),
            lambda pt, r: draw_time_chart(pt, r, 'Target distance factor by session',
                                          self.st.sip_series('target_factor'), 1, 'x%.2f')))
        tabs = ttk.Notebook(sip)
        tabs.pack(fill='both', expand=True, padx=6, pady=6)
        for key, name, cols in (('sip_sessions', 'Sessions', SIP_SESSION_COLS), ('sip_findings', 'Findings', FINDING_COLS),
                                ('sip_features', 'Features', SIP_FEATURE_COLS)):
            frame, tree = T.make_table(tabs, [(n, w * self.cw) for n, w in cols], self.pal)
            tabs.add(frame, text=name)
            self.trees[key] = tree
        trader = ttk.Frame(book)
        book.add(trader, text='SIP trader')
        self._canvas(trader, 260, lambda pt, w, h: half(
            pt, w, h, lambda pt, r: draw_time_chart(pt, r, f"Size factor by session ({self.opt['mode']})",
                                                    self.st.trader_series('size_factor'), 1, 'x%.2f'),
            lambda pt, r: draw_time_chart(pt, r, 'Score floor raise by session', self.st.trader_series('floor_raise'),
                                          0, '%+.1f')))
        self._canvas(trader, 220, lambda pt, w, h: draw_time_chart(
            pt, (10, 6, w - 20, h - 12), 'Buy limit offset by session (% toward the market)',
            self.st.trader_series('entry_offset_pct'), 0, '%+.2f'))
        tabs = ttk.Notebook(trader)
        tabs.pack(fill='both', expand=True, padx=6, pady=6)
        for key, name, cols in (('trader_sessions', 'Sessions', TRADER_SESSION_COLS),
                                ('trader_findings', 'Findings', TRADER_FINDING_COLS)):
            frame, tree = T.make_table(tabs, [(n, w * self.cw) for n, w in cols], self.pal)
            tabs.add(frame, text=name)
            self.trees[key] = tree

    def paint_one(self, cv, draw):
        cv.delete('all')
        w, h = max(cv.winfo_width(), 200), max(cv.winfo_height(), int(cv.cget('height')))
        cv.create_rectangle(0, 0, w, h, fill=self.pal['bg'], outline='')
        draw(T.Painter(cv, self.pal), w, h)

    def paint(self):
        for cv, draw in self.canvases:
            self.paint_one(cv, draw)

    def fill(self):
        for key, (rows, colours) in tables(self.st).items():
            T.set_rows(self.trees[key], rows, colours)
        self.paint()
        self.status.configure(text=f"{self.opt['root']}/var/osa_regression   read "
                                   f"{time.strftime('%H:%M:%S', time.localtime(self.st.loaded))} (every 5 s, read only)   "
                                   f"{len(self.st.learning)} entered SIP picks")

    def reload(self):
        self.st = RegState(self.opt['root'], self.opt['api'], self.opt['mode']).load()
        self.fill()

    def on_core(self):
        c = next(c for c in self.cores if c.label() == self.core_var.get())
        self.opt['core'], self.opt['root'] = c.name, c.root
        self.opt['mode'] = 'paper' if c.production else c.run_mode
        self.control.set_root(c.root)
        self.reload()

    def on_broker(self):
        title = self.broker_var.get().replace(' (framework)', '')
        self.opt['api'] = next((b[0] for b in T.BROKERS if b[1] == title), 'webull')
        self.control.set_api(self.opt['api'])
        self.reload()

    def on_timer(self):
        try:
            self.reload()
            self.control.update_state()
        finally:
            self._timer = self.win.after(5000, self.on_timer)

    def close(self):
        try:
            self.win.after_cancel(self._timer)
        except Exception:
            pass
        self.win.destroy()


def resolve_options(data=None, core='', mode=None, api='webull', osa_home=None) -> dict:
    main_root = data or T.default_data_root()
    c = T.find_core(main_root, core or '')
    return {'main_root': main_root, 'core': c.name, 'root': c.root, 'production': c.production,
            'mode': mode or ('paper' if c.production else c.run_mode), 'api': api or 'webull',
            'osa_home': osa_home or T.default_osa_home()}


def run(opt: dict) -> int:
    app = App(opt)
    app.win.protocol('WM_DELETE_WINDOW', app.close)
    app.win.mainloop()
    return 0


def smoke(opt: dict) -> int:
    app = App(opt)
    app.win.update()
    app.paint()
    app.win.update()
    app.close()
    return 0
