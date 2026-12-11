# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Confidence Model (Tk): the SIP confidence model and today's session scores, live. The DEV (osa_public) port
of production's C++ window cpp/osa_confidence (osa_prod): the same files, numbers and layout, read only. Every
5 seconds it re-reads (only the files that changed):

  screeners/sip/validation/sip_confidence.json       the confidence model (validated picks, confidence score,
      calibration by score band, patterns, plans; rebuilt by osa_sip_validate.sh at 05:32 and 16:35)
  screeners/sip/validation/sip_session_scores.json   the session scores (today's pre-market, day and after-hours
      lists replayed on their bars, live until each session is final; osa_sip_session_scores.sh, hourly)

The model scores the SIP picks themselves against market bars, so it is the same for every broker. "Score sessions
now" runs osa_public's automate/osa_sip_session_scores.sh (what cron runs hourly) for fresh live numbers.

  automate/osa_confidence_gui.sh [--data DIR] [--core NAME] [--side long|short] [--osa-home DIR] [--dump] [--smoke]

This module also holds the pieces the confidence, validation and learning windows share (the C++ osamon
score_widgets.h / view_common: JSON and CSV read with NaN as null, the cards, the striped table, the grouped bar
chart, the SIP model cores and the scorer's command line); validation_app.py and learn_app.py import them.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk

WM_CLASS = 'osa_confidence_tk'
TITLE = 'OSA SIP Confidence Model'
VERSION = '1.0'
DESCRIPTION = 'OSA monitor: SIP confidence model'
REPO = Path(__file__).resolve().parents[3]

PHASES = ('pre', 'regular', 'post')
PHASE_NAMES = ('Pre-market', 'Day', 'After hours')
SERIES = ('#7b5ed6', '#2a78d6', '#e08a1e', '#555555')
HEADER_HEIGHT = 124


# ----------------------------------------------------------- #
# Shared: values (view_common.cpp Fmt / Money / JNum / JStr)
# ----------------------------------------------------------- #

def is_num(v) -> bool:
    """A JSON number (true / false are not numbers, as in nlohmann json)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def jget(j, k):
    """A key of a JSON object, or None (safe on None and non-objects: a core may have no files yet)."""
    return j.get(k) if isinstance(j, dict) else None


def jbool(j, k) -> bool:
    v = jget(j, k)
    return isinstance(v, bool) and v


def jnum(j, k, dflt: float = 0.0) -> float:
    v = jget(j, k)
    return float(v) if is_num(v) else dflt


def jstr(j, k) -> str:
    """A string member as is; another value as its compact JSON text; missing or null: ''."""
    v = jget(j, k)
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False, separators=(',', ':'))


def fmt(spec: str, v: float) -> str:
    return spec % v


def money(v: float, sign: bool = False) -> str:
    """$1,234.56, $1.23M, with + when sign (view_common.cpp Money)."""
    a = abs(v)
    if a >= 1000000:
        return f"{'-' if v < 0 else ('+' if sign else '')}${a / 1000000:.2f}M"
    whole, frac = ('%.2f' % a).split('.')
    grouped = ''
    for i, ch in enumerate(whole):
        grouped += ch
        left = len(whole) - i - 1
        if left > 0 and left % 3 == 0:
            grouped += ','
    return f"{'-' if v < 0 else ('+' if sign and v > 0 else '')}${grouped}.{frac}"


def today() -> str:
    return datetime.date.today().isoformat()


# ----------------------------------------------------------- #
# Shared: files (score_widgets.h ReadJsonFile / ReadCsvFile / FileMtime)
# ----------------------------------------------------------- #

def read_json_file(path):
    """A JSON file; NaN (Python's json writes it) reads as null. None when missing or bad."""
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    try:
        return json.loads(text.replace('NaN', 'null'))
    except ValueError:
        return None


def read_csv_file(path) -> list[dict]:
    """A CSV file as rows of name -> text (quoted fields with commas and "" inside); rows of < 2 fields skipped."""
    try:
        t = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    table, field, quoted, row = [], [], False, []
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
            row.append(''.join(field))
            field = []
        elif c in '\r\n':
            if c == '\r' and i + 1 < n and t[i + 1] == '\n':
                i += 1
            row.append(''.join(field))
            field = []
            table.append(row)
            row = []
        else:
            field.append(c)
        i += 1
    if field or row:
        row.append(''.join(field))
    table.append(row)
    head = table[0]
    out = []
    for r in table[1:]:
        if len(r) < 2:
            continue
        out.append({head[c]: r[c] for c in range(min(len(head), len(r)))})
    return out


def csv_num(r: dict, key: str, dflt: float = 0.0) -> float:
    s = r.get(key, '')
    if not s:
        return dflt
    try:
        return float(s)
    except ValueError:
        import re
        m = re.match(r'\s*[+-]?(\d+\.?\d*([eE][+-]?\d+)?|\.\d+([eE][+-]?\d+)?|inf|nan)', s, re.I)
        return float(m.group(0)) if m else dflt


def csv_str(r: dict, key: str) -> str:
    return r.get(key, '')


def file_mtime(path) -> int:
    """A file's modification time in whole seconds (0 when missing): the windows re-read only what changed."""
    try:
        return int(os.stat(path).st_mtime)
    except OSError:
        return 0


# ----------------------------------------------------------- #
# Shared: the SIP model cores (trader_model.cpp LoadCores / FindCore)
# ----------------------------------------------------------- #

def load_cores(main_root) -> list[dict]:
    """The cores of DEV's registry ($OSA_DEV_DATA/cores/registry.json, cores/registry.py, 12/04/2026; never
    production's <main>/cores): production first, then by name ({name, role, run_mode, root, production}); no
    registry: one core, public, production. Production's root is the main root, a dev core's DEV's."""
    from .cores import registry
    main_root = str(main_root)
    cores_dir = registry.cores_dir(main_root)
    reg = read_json_file(registry.registry_path(main_root))
    production = reg.get('production') if isinstance(reg, dict) and isinstance(reg.get('production'), str) \
        else 'public'
    names = [production]
    if isinstance(reg, dict) and isinstance(reg.get('cores'), dict):
        names += sorted(k for k in reg['cores'] if k != production)
    out = []
    for n in names:
        prod = n == production
        m = read_json_file(os.path.join(cores_dir, n, 'core.json'))
        run_mode = m.get('run_mode') if isinstance(m, dict) and isinstance(m.get('run_mode'), str) else \
            ('paper' if prod else 'virtual')
        if prod and run_mode == 'virtual':
            run_mode = 'paper'
        out.append({'name': n, 'production': prod, 'role': 'production' if prod else 'dev', 'run_mode': run_mode,
                    'root': main_root if prod else os.path.join(cores_dir, n)})
    return out


def core_label(c: dict) -> str:
    return f"{c['name']} ({c['role']}, {c['run_mode']})"


def find_core(main_root, name: str | None) -> dict:
    """The core NAME ('' or None: the production core)."""
    cores = load_cores(main_root)
    return next((c for c in cores if c['name'] == name), cores[0])


def default_osa_home() -> str:
    """The osa_public checkout whose scorer the buttons run: $OSA_PUBLIC_REPO, else this file's checkout."""
    return os.environ.get('OSA_PUBLIC_REPO') or str(REPO)


def scorer_path(osa_home) -> Path:
    return Path(osa_home) / 'automate' / 'osa_sip_session_scores.sh'


def score_argv(osa_home, core: str, production: bool) -> list[str]:
    """The scorer's command line: automate/osa_sip_session_scores.sh, with --core NAME for a dev core's own
    scores (what cron runs hourly at :12)."""
    argv = [str(scorer_path(osa_home))]
    if not production:
        argv += ['--core', core]
    return argv


class CommandRunner:
    """Runs one command at a time in the background; done(rc, out, err) is called on the Tk thread."""

    def __init__(self, widget):
        self.widget, self.proc = widget, None
        self._busy = False

    def busy(self) -> bool:
        return self._busy

    def run(self, argv: list[str], done) -> None:
        self._busy = True
        result = {}

        def work():
            try:
                p = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                result.update(rc=p.returncode, out=p.stdout or '', err=p.stderr or '')
            except OSError as error:
                result.update(rc=127, out='', err=str(error))

        th = threading.Thread(target=work, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                self.widget.after(500, poll)
                return
            self._busy = False
            done(result['rc'], result['out'], result['err'])
        self.widget.after(500, poll)


# ----------------------------------------------------------- #
# Shared: colours, cards, the striped table and the bar chart
# ----------------------------------------------------------- #

class Pal:
    bg, surface, border = '#f6f5f1', '#fcfcfb', '#e2e0d8'
    text, text2, muted = '#0b0b0b', '#52514e', '#8a8880'
    accent, up, down, warn = '#2a78d6', '#0b7a0b', '#c0392b', '#8a5a00'
    grid = '#e6e4dd'
    band = '#dcebfb'          # every other table row light blue (personal, 2026-10-29)


pal = Pal()


def score_colour(j, k: str = 'score') -> str:
    v = jget(j, k)
    if not is_num(v):
        return pal.muted
    return pal.up if v >= 60 else (pal.warn if v >= 40 else pal.down)


def setup_style(root: tk.Misc) -> None:
    style = ttk.Style(root)
    if 'clam' in style.theme_names():
        style.theme_use('clam')
    style.configure('Treeview', rowheight=20)
    style.configure('Treeview.Heading', font=('TkDefaultFont', 9, 'bold'))
    style.configure('Muted.TLabel', foreground=pal.muted)
    style.configure('Up.TLabel', foreground=pal.up)
    style.configure('Down.TLabel', foreground=pal.down)


def fit(f: tkfont.Font, text: str, width: int) -> str:
    """The text cut with ... to fit width pixels."""
    if f.measure(text) <= width:
        return text
    while text and f.measure(text + '...') > width:
        text = text[:-1]
    return text + '...'


def draw_card(cv: tk.Canvas, x, y, w, h, label, value, value_colour, lines, fonts) -> None:
    """A card: label line, big value, up to three small lines (view_common.cpp Card)."""
    small, big, body = fonts
    cv.create_rectangle(x, y, x + w, y + h, fill=pal.surface, outline=pal.border)
    cv.create_text(x + 10, y + 6, anchor='nw', text=label, fill=pal.muted, font=small)
    cv.create_text(x + 10, y + 20, anchor='nw', text=fit(big, value, w - 20), fill=value_colour, font=big)
    ly = y + 46
    for ln in lines:
        cv.create_text(x + 10, ly, anchor='nw', text=fit(body, ln, w - 20), fill=pal.text2, font=body)
        ly += 15


def card_fonts(root) -> tuple:
    return (tkfont.Font(root=root, family='TkDefaultFont', size=8),
            tkfont.Font(root=root, family='TkDefaultFont', size=13, weight='bold'),
            tkfont.Font(root=root, family='TkDefaultFont', size=8))


def draw_cards(cv: tk.Canvas, cards: list[tuple], min_w: int, fonts) -> None:
    """The header: a row of cards (label, value, colour, lines); None leaves a card's place empty."""
    cv.delete('all')
    width = max(cv.winfo_width(), 1)
    pad, n = 10, len(cards)
    w = max(min_w, (width - pad * (n + 1)) // n)
    x, y, h = pad, 8, HEADER_HEIGHT - 16
    for c in cards:
        if c is not None:
            draw_card(cv, x, y, w, h, c[0], c[1], c[2], c[3], fonts)
        x += w + pad


def dump_cards(cards: list[tuple]) -> str:
    out = ['== Cards']
    for c in cards:
        if c is not None:
            out.append(f"{c[0]}: {c[1]}" + ''.join(f"\n    {ln}" for ln in c[3]))
    return '\n'.join(out) + '\n'


def dump_table(name: str, cols: list[tuple], rows: list[list[str]]) -> str:
    """'== NAME (N)', the headings and the rows, tab separated (as the C++ osa_learn --dump)."""
    out = [f"== {name} ({len(rows)})", '\t'.join(c[0] for c in cols)]
    out += ['\t'.join(r) for r in rows]
    return '\n'.join(out) + '\n'


class ScoreTable(ttk.Frame):
    """A report table: widths in characters, negative = right aligned; every other row light blue."""

    def __init__(self, parent, columns: list[tuple], height: int = 10):
        super().__init__(parent)
        self.columns = columns
        ids = [f"c{i}" for i in range(len(columns))]
        self.tree = ttk.Treeview(self, columns=ids, show='headings', height=height, selectmode='browse')
        ys = ttk.Scrollbar(self, orient='vertical', command=self.tree.yview)
        xs = ttk.Scrollbar(self, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        ys.grid(row=0, column=1, sticky='ns')
        xs.grid(row=1, column=0, sticky='ew')
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        cw = tkfont.nametofont('TkDefaultFont').measure('0')
        for cid, (name, w) in zip(ids, columns):
            self.tree.heading(cid, text=name, anchor='e' if w < 0 else 'w')
            self.tree.column(cid, width=abs(w) * cw, anchor='e' if w < 0 else 'w', stretch=False)
        self.tree.tag_configure('odd', background=pal.band)
        self._colour_tags: set = set()
        self.rows: list[list[str]] = []

    def set_rows(self, rows: list[list[str]], colours: list[str] | None = None) -> None:
        colours = colours or []
        top = self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        for r, row in enumerate(rows):
            tags = []
            if r < len(colours) and colours[r]:
                tag = 'fg' + colours[r].lstrip('#')
                if tag not in self._colour_tags:
                    self.tree.tag_configure(tag, foreground=colours[r])
                    self._colour_tags.add(tag)
                tags.append(tag)
            if r % 2:
                tags.append('odd')
            self.tree.insert('', 'end', values=list(row) + [''] * (len(self.columns) - len(row)), tags=tags)
        self.rows = rows
        if rows and top > 0:
            self.tree.yview_moveto(top)


def nice_step(rng: float, ticks: int) -> float:
    raw = rng / max(1, ticks)
    mag = 10 ** math.floor(math.log10(raw if raw > 0 else 1))
    for m in (1.0, 2.0, 2.5, 5.0, 10.0):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def draw_bars(cv: tk.Canvas, rect: tuple, title: str, labels: list[str], series: list[tuple], base: float,
              spec: str) -> None:
    """Bars by category (x labels), one bar per series (name, colour, values) in each; NaN values are left out.
    A dashed line at base; values labelled above the bars when there is room (score_widgets.h DrawBars)."""
    x0r, y0r, wr, hr = rect
    small = tkfont.Font(root=cv, family='TkDefaultFont', size=8)
    head = tkfont.Font(root=cv, family='TkDefaultFont', size=9, weight='bold')
    cv.create_rectangle(x0r, y0r, x0r + wr, y0r + hr, fill=pal.surface, outline=pal.border)
    cv.create_text(x0r + 12, y0r + 8, anchor='nw', text=title, fill=pal.text2, font=head)
    lx = x0r + wr - 12
    for name, colour, _v in reversed(series):        # the legend, right aligned
        lx -= small.measure(name)
        cv.create_text(lx, y0r + 9, anchor='nw', text=name, fill=colour, font=small)
        lx -= 14
        cv.create_rectangle(lx, y0r + 11, lx + 10, y0r + 20, fill=colour, outline='')
        lx -= 10
    left, right, top, bottom = x0r + 56, x0r + wr - 14, y0r + 34, y0r + hr - 24
    vals = [v for s in series for v in s[2] if not math.isnan(v)]
    if not vals or not labels or right - left < 40:
        cv.create_text(left, top + 10, anchor='nw', text='no data yet', fill=pal.muted,
                       font=('TkDefaultFont', 9))
        return
    lo, hi = min([base] + vals), max([base] + vals)
    if hi - lo < 1e-9:
        hi = lo + 1
    step = nice_step(hi - lo, 4)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step

    def Y(v):
        return bottom - int((v - lo) / (hi - lo) * (bottom - top))
    v = lo
    while v <= hi + step / 2:
        cv.create_line(left, Y(v), right, Y(v), fill=pal.grid)
        lbl = spec % v
        cv.create_text(left - 6, Y(v), anchor='e', text=lbl, fill=pal.muted, font=small)
        v += step
    cv.create_line(left, Y(base), right, Y(base), fill=pal.text2, dash=(4, 3))
    n, ns = len(labels), max(1, len(series))
    slot = (right - left) / n
    bw = max(2, int(slot * 0.8 / ns))
    for i in range(n):
        x0 = left + int(slot * i + slot * 0.1)
        for k, (_name, colour, values) in enumerate(series):
            if i >= len(values) or math.isnan(values[i]):
                continue
            val = values[i]
            ya, yb, x = Y(base), Y(val), x0 + k * bw
            cv.create_rectangle(x, min(ya, yb), x + bw - 1, min(ya, yb) + max(1, abs(yb - ya)), fill=colour,
                                outline='')
            if bw >= 26:
                lbl = spec % val
                cv.create_text(x + bw / 2, yb - 2 if val >= base else yb + 2, anchor='s' if val >= base else 'n',
                               text=lbl, fill=pal.text2, font=small)
        lbl = labels[i]
        tw = small.measure(lbl)
        if slot >= tw + 4 or i % max(1, int((tw + 8) / slot) + 1) == 0:
            cv.create_text(left + slot * i + slot / 2, bottom + 5, anchor='n', text=lbl, fill=pal.muted, font=small)


def checked_text(loaded: float) -> str:
    return time.strftime('%H:%M:%S', time.localtime(loaded))


# ----------------------------------------------------------- #
# The confidence model
# ----------------------------------------------------------- #

def pct(j, k, sign: bool = False) -> str:
    v = jget(j, k)
    if not is_num(v):
        return '-'
    return ('%+.1f%%' if sign else '%.0f%%') % (v * 100)


def num(j, k, spec: str) -> str:
    v = jget(j, k)
    return spec % v if is_num(v) else '-'


def money_of(j, k) -> str:
    v = jget(j, k)
    return money(float(v), True) if is_num(v) else '-'


def age_min(mtime: int) -> float:
    return (time.time() - mtime) / 60.0 if mtime else 1e9


class ConfState:
    """The two files, re-read when they change."""

    def __init__(self, root, side: str = 'long'):
        self.root, self.side = str(root), side
        self.conf = self.scores = None
        self.conf_mtime = self.scores_mtime = 0
        self.loaded = 0.0

    def dir(self) -> str:
        return os.path.join(self.root, 'screeners', 'sip', 'validation')

    def load(self) -> bool:
        changed = False
        f = os.path.join(self.dir(), 'sip_confidence_short.json' if self.side == 'short' else 'sip_confidence.json')
        m = file_mtime(f)
        if m != self.conf_mtime:
            self.conf, self.conf_mtime, changed = read_json_file(f), m, True
        f = os.path.join(self.dir(), 'sip_session_scores.json')
        m = file_mtime(f)
        if m != self.scores_mtime:
            self.scores, self.scores_mtime, changed = read_json_file(f), m, True
        self.loaded = time.time()
        return changed

    def days(self) -> list[str]:
        """The scored days, newest first."""
        d = jget(self.scores, 'days')
        return sorted(d, reverse=True) if isinstance(d, dict) else []

    def day(self, day: str):
        return jget(jget(self.scores, 'days'), day)


def header_cards(st: ConfState, now: float | None = None) -> list[tuple]:
    c = st.conf
    conf, overall = jget(c, 'confidence'), jget(c, 'overall')
    cards = []
    if isinstance(conf, dict):
        cards.append(('Confidence model', num(conf, 'score', '%.1f') + '  ' + jstr(conf, 'label'), score_colour(conf),
                      [jstr(conf, 'basis'), 'provisional (small sample)' if jbool(conf, 'provisional') else
                       f"from {jstr(c, 'first_day')} to {jstr(c, 'last_day')}",
                       num(c, 'days', '%.0f') + ' days, ' + num(c, 'records', '%.0f') + ' picks']))
    else:
        cards.append(('Confidence model', 'not built yet', pal.muted, ['osa_sip_validate.sh writes it']))
    cards.append(('Validated picks (all days)', pct(overall, 'win_rate') + ' win rate',
                  pal.up if isinstance(overall, dict) and jnum(overall, 'expectancy') > 0 else pal.down,
                  [f"{num(overall, 'wins', '%.0f')} wins of {num(overall, 'taken', '%.0f')} taken "
                   f"({num(overall, 'picks', '%.0f')} picks)",
                   f"avg win {pct(overall, 'avg_win', True)}, avg loss {pct(overall, 'avg_loss', True)}",
                   f"expectancy {pct(overall, 'expectancy', True)} a trade"]))
    days = st.days()
    day = st.day(days[0]) if days else None
    comb = jget(day, 'combined')
    live = bool(days) and days[0] == today()
    cards.append(('Today combined (live)' if live else 'Last day combined' + ('' if not days else ' ' + days[0]),
                  num(comb, 'score', '%.1f') if is_num(jget(comb, 'score')) else 'no score yet', score_colour(comb),
                  [f"{num(comb, 'taken', '%.0f')} taken of {num(comb, 'picks', '%.0f')}, "
                   f"{num(comb, 'wins', '%.0f')} won",
                   f"avg result {pct(comb, 'avg_result', True)}, net "
                   + (money(jnum(comb, 'net_dollars'), True) if isinstance(comb, dict) else '-'),
                   jstr(comb, 'status')]))
    av = jget(st.scores, 'averages')
    lines = []
    for i in range(3):
        a = jget(av, PHASES[i])
        lines.append(f"{PHASE_NAMES[i]}: {num(a, 'avg_score', '%.1f')} ({num(a, 'days', '%.0f')} d, "
                     f"{num(a, 'taken', '%.0f')} taken)")
    ad = jget(av, 'day')
    cards.append(('Session score averages', num(ad, 'avg_score', '%.1f') + ' combined', score_colour(ad, 'avg_score'),
                  lines))
    sa, ca = age_min(st.scores_mtime), age_min(st.conf_mtime)
    # scores are written hourly at :12 from 5 to 20 on weekdays: older than 75 min in those hours is late
    lt = time.localtime(now or time.time())
    hours = lt.tm_wday <= 4 and 6 <= lt.tm_hour <= 20
    c2 = pal.down if not st.scores_mtime else (pal.warn if hours and sa > 75 else pal.up)
    scored = 'scores ' + jstr(st.scores, 'updated')[11:] if isinstance(st.scores, dict) else 'no scores'
    cards.append(('Updated', scored,
                  c2, ['session scores %.0f min ago' % sa if st.scores_mtime else 'no session scores file',
                       'confidence model %.1f h ago' % (ca / 60) if st.conf_mtime else 'no confidence model file',
                       're-read every 5 s (only on change)']))
    return cards


TODAY_SESSION_COLS = [('Session', 13), ('Status', 9), ('List at', 8), ('Picks', -6), ('Taken', -6), ('Wins', -6),
                      ('Win rate', -9), ('Avg result', -11), ('Net $', -11), ('Score', -7), ('Updated', 17)]
TODAY_TRADE_COLS = [('Session', 12), ('Rank', -5), ('Ticker', 8), ('Outcome', 16), ('Net %', -8), ('Net $', -10),
                    ('Targets', -8), ('Stopped', 8), ('Why', 90)]
DAY_COLS = [('Day', 11), ('Pre-market', -11), ('Day', -9), ('After hours', -12), ('Combined', -10), ('Taken', -7),
            ('Wins', -6), ('Win rate', -9), ('Net $', -11), ('Status', 12)]
CALIB_COLS = [('Score band', 12), ('Picks', -7), ('Taken', -7), ('Wins', -6), ('Win rate', -9), ('Avg win', -9),
              ('Avg loss', -9), ('Expectancy', -11), ('Avg $', -10)]
PATTERN_COLS = [('Pattern', 14), ('Group', 22), ('Picks', -7), ('Taken', -7), ('Wins', -6), ('Win rate', -9),
                ('Avg win', -9), ('Avg loss', -9), ('Expectancy', -11), ('Avg $', -10)]


def outcome_colour(out: str) -> str:
    return pal.up if out.startswith('Win') else (pal.down if out.startswith('Loss') else pal.muted)


def sessions_of(day):
    return jget(day, 'sessions')


def today_rows(st: ConfState):
    """Today's (or the last) day: each session and its replayed trades -> (rows, colours, trade rows, colours)."""
    days = st.days()
    day = st.day(days[0]) if days else None
    rows, colours, trows, tcolours = [], [], [], []
    for i in range(3):
        s = jget(sessions_of(day), PHASES[i])
        if not isinstance(s, dict):
            continue
        status = jstr(s, 'status')
        rows.append([PHASE_NAMES[i], status, jstr(s, 'list_time'), num(s, 'picks', '%.0f'), num(s, 'taken', '%.0f'),
                     num(s, 'wins', '%.0f'), pct(s, 'win_rate'), pct(s, 'avg_result', True), money_of(s, 'net_dollars'),
                     num(s, 'score', '%.1f'), jstr(s, 'updated')])
        colours.append(pal.muted if status == 'waiting' else score_colour(s))
        for t in s.get('trades') or []:
            out = jstr(t, 'Outcome')
            trows.append([PHASE_NAMES[i], num(t, 'Rank', '%.0f'), jstr(t, 'Ticker'), out, pct(t, 'Net_Pct', True),
                          money_of(t, 'Net_Dollars'), num(t, 'Targets_Hit', '%.0f'),
                          'yes' if jbool(t, 'Stopped') else '', jstr(t, 'Why')])
            tcolours.append(outcome_colour(out))
    comb = jget(day, 'combined')
    if isinstance(comb, dict):
        rows.append(['Combined', jstr(comb, 'status'), '', num(comb, 'picks', '%.0f'), num(comb, 'taken', '%.0f'),
                     num(comb, 'wins', '%.0f'), pct(comb, 'win_rate'), pct(comb, 'avg_result', True),
                     money_of(comb, 'net_dollars'), num(comb, 'score', '%.1f'), jstr(day, 'updated')])
        colours.append(score_colour(comb))
    return rows, colours, trows, tcolours


def today_title(st: ConfState) -> str:
    days = st.days()
    return 'Today (live)' if days and days[0] == today() else 'Last day ' + (days[0] if days else '')


def day_rows(st: ConfState):
    """Every day's session scores, newest first."""
    rows, colours = [], []
    for d in st.days():
        dd = st.day(d)
        cb = jget(dd, 'combined')
        r = [d] + [num(jget(sessions_of(dd), PHASES[i]), 'score', '%.1f') for i in range(3)]
        r += [num(cb, 'score', '%.1f'), num(cb, 'taken', '%.0f'), num(cb, 'wins', '%.0f'), pct(cb, 'win_rate'),
              money_of(cb, 'net_dollars'), jstr(cb, 'status')]
        rows.append(r)
        colours.append(score_colour(cb))
    return rows, colours


def _group_row(b, first: str | None, second: str) -> list[str]:
    r = [first] if first else []
    return r + [second, num(b, 'picks', '%.0f'), num(b, 'taken', '%.0f'), num(b, 'wins', '%.0f'), pct(b, 'win_rate'),
                pct(b, 'avg_win', True), pct(b, 'avg_loss', True), pct(b, 'expectancy', True),
                money_of(b, 'avg_dollars')]


def _exp_colour(b) -> str:
    e = jget(b, 'expectancy')
    return pal.muted if not is_num(e) else (pal.up if e > 0 else pal.down)


def calibration_rows(st: ConfState):
    rows, colours = [], []
    for b in jget(st.conf, 'calibration') or []:
        rows.append(_group_row(b, None, jstr(b, 'band')))
        colours.append(_exp_colour(b))
    return rows, colours


def pattern_rows(st: ConfState):
    rows, colours = [], []
    pats = jget(st.conf, 'patterns')
    if isinstance(pats, dict):
        for key in sorted(pats):            # nlohmann json keeps an object's keys sorted
            for b in pats[key] or []:
                rows.append(_group_row(b, key, jstr(b, 'group')))
                colours.append(_exp_colour(b))
    return rows, colours


def plans_text(st: ConfState) -> str:
    plans = ''.join(f"• {p}\n\n" for p in jget(st.conf, 'plans') or [] if isinstance(p, str))
    return 'No plans yet.' if not plans else 'What the model suggests\n\n' + plans


def session_chart(st: ConfState):
    """(labels, series) of the session chart: the last 10 days, oldest first."""
    days = list(reversed(st.days()))[-10:]
    series = [('Pre-market', SERIES[0], []), ('Day', SERIES[1], []), ('After hours', SERIES[2], []),
              ('Combined', SERIES[3], [])]
    labels = []
    for d in days:
        labels.append(d[5:])
        day = st.day(d)
        for i in range(4):
            s = jget(sessions_of(day), PHASES[i]) if i < 3 else jget(day, 'combined')
            v = jget(s, 'score')
            series[i][2].append(float(v) if is_num(v) else math.nan)
    return labels, series


def calibration_chart(st: ConfState):
    labels, series = [], [('Win rate %', SERIES[1], []), ('Expectancy % (x10)', SERIES[2], [])]
    for b in jget(st.conf, 'calibration') or []:
        labels.append(f"score {jstr(b, 'band')} ({num(b, 'taken', '%.0f')})")
        w, e = jget(b, 'win_rate'), jget(b, 'expectancy')
        series[0][2].append(w * 100 if is_num(w) else math.nan)
        series[1][2].append(e * 1000 if is_num(e) else math.nan)
    return labels, series


SESSION_TITLE = 'Session scores by day (0-100: win rate 55 + average result 30 + Target 1 hit 15)'
CALIB_TITLE = 'Calibration: do higher SIP scores win more? (taken trades in brackets)'


def dump(st: ConfState) -> str:
    """--dump: what the window shows, as text (no window)."""
    out = [f"osa_confidence: {st.dir()}, {len(st.days())} scored days, side {st.side}\n", dump_cards(header_cards(st))]
    rows, _c, trows, _t = today_rows(st)
    out.append(dump_table(f"{today_title(st)}: sessions", TODAY_SESSION_COLS, rows))
    out.append(dump_table(f"{today_title(st)}: trades", TODAY_TRADE_COLS, trows))
    labels, series = session_chart(st)
    out.append(dump_table('Session chart', [('Day', 0)] + [(s[0], 0) for s in series],
                          [[lbl] + ['-' if math.isnan(s[2][i]) else '%.1f' % s[2][i] for s in series]
                           for i, lbl in enumerate(labels)]))
    out.append(dump_table('Session scores by day', DAY_COLS, day_rows(st)[0]))
    out.append(dump_table('Calibration', CALIB_COLS, calibration_rows(st)[0]))
    out.append(dump_table('Patterns', PATTERN_COLS, pattern_rows(st)[0]))
    out.append('== Plans\n' + plans_text(st).rstrip('\n') + '\n')
    return ''.join(out)


class App(tk.Tk):
    def __init__(self, main_root, core: str | None = None, side: str = 'long', osa_home: str | None = None):
        super().__init__(className=WM_CLASS)
        from .window_icon import set_window_icon
        set_window_icon(self)
        from .legal_notices import add_legal_menu
        add_legal_menu(self)   # Help > About / Legal Notices
        self.title(TITLE)
        self.geometry('1500x940')
        self.configure(background=pal.bg)
        setup_style(self)
        self.main_root = str(main_root)
        self.osa_home = osa_home or default_osa_home()
        c = find_core(self.main_root, core)
        self.core, self.root_dir, self.production, self.side = c['name'], c['root'], c['production'], side
        self.st = ConfState(self.root_dir, side)
        self.st.load()
        self.runner = CommandRunner(self)
        self.fonts = card_fonts(self)
        self._build()
        self.fill()
        self._timer = self.after(5000, self._tick)

    # ---- layout ----
    def _build(self):
        self.header = tk.Canvas(self, height=HEADER_HEIGHT, background=pal.bg, highlightthickness=0)
        self.header.pack(fill='x')
        self.header.bind('<Configure>', lambda _e: self.draw_header())
        bar = ttk.Frame(self, padding=(10, 4))
        bar.pack(fill='x')
        ttk.Label(bar, text='Core').pack(side='left')
        self.cores = load_cores(self.main_root)
        self.core_box = ttk.Combobox(bar, state='readonly', width=34, values=[core_label(c) for c in self.cores])
        self.core_box.current(next((i for i, c in enumerate(self.cores) if c['name'] == self.core), 0))
        self.core_box.pack(side='left', padx=4)
        self.side_box = ttk.Combobox(bar, state='readonly', width=7, values=['Long', 'Short'])
        self.side_box.current(1 if self.side == 'short' else 0)
        self.side_box.pack(side='left', padx=6)
        self.core_box.bind('<<ComboboxSelected>>', lambda _e: self.reopen())
        self.side_box.bind('<<ComboboxSelected>>', lambda _e: self.reopen())
        self.score_btn = ttk.Button(bar, text='Score sessions now', command=self.score_now)
        self.score_btn.pack(side='left', padx=(16, 0))
        self.note = ttk.Label(bar, style='Muted.TLabel',
                              text='The model scores the SIP picks against market bars: one model for every broker '
                                   '(session scores are for the long side).')
        self.note.pack(side='left', padx=12, fill='x', expand=True)
        self.status = ttk.Label(self, relief='sunken', anchor='w', padding=(6, 2))
        self.status.pack(fill='x', side='bottom')
        self.book = ttk.Notebook(self)
        self.book.pack(fill='both', expand=True, padx=6, pady=6)
        # Today (live)
        p = ttk.Frame(self.book)
        self.today_sessions = ScoreTable(p, TODAY_SESSION_COLS, height=5)
        self.today_sessions.pack(fill='x', padx=4, pady=4)
        self.today_trades = ScoreTable(p, TODAY_TRADE_COLS)
        self.today_trades.pack(fill='both', expand=True, padx=4, pady=4)
        self.book.add(p, text='Today (live)')
        # Session scores by day
        p = ttk.Frame(self.book)
        self.session_cv = tk.Canvas(p, height=280, background=pal.bg, highlightthickness=0)
        self.session_cv.pack(fill='x')
        self.session_cv.bind('<Configure>', lambda _e: self.draw_session_chart())
        self.days_table = ScoreTable(p, DAY_COLS)
        self.days_table.pack(fill='both', expand=True, padx=4, pady=4)
        self.book.add(p, text='Session scores by day')
        # Calibration
        p = ttk.Frame(self.book)
        self.calib_cv = tk.Canvas(p, height=280, background=pal.bg, highlightthickness=0)
        self.calib_cv.pack(fill='x')
        self.calib_cv.bind('<Configure>', lambda _e: self.draw_calibration_chart())
        self.calib = ScoreTable(p, CALIB_COLS)
        self.calib.pack(fill='both', expand=True, padx=4, pady=4)
        self.book.add(p, text='Calibration')
        # Patterns and plans
        panes = ttk.PanedWindow(self.book, orient='vertical')
        self.patterns = ScoreTable(panes, PATTERN_COLS)
        panes.add(self.patterns, weight=4)
        from .settings_gui import text_widget
        frame, self.plans = text_widget(panes, height=8)
        panes.add(frame, weight=1)
        self.book.add(panes, text='Patterns and plans')

    # ---- drawing ----
    def draw_header(self):
        draw_cards(self.header, header_cards(self.st), 180, self.fonts)

    def _chart(self, cv, title, labels_series):
        cv.delete('all')
        w, h = max(cv.winfo_width(), 1), max(cv.winfo_height(), 1)
        labels, series = labels_series
        draw_bars(cv, (6, 6, w - 12, h - 12), title, labels, series, 0, '%.0f')

    def draw_session_chart(self):
        self._chart(self.session_cv, SESSION_TITLE, session_chart(self.st))

    def draw_calibration_chart(self):
        self._chart(self.calib_cv, CALIB_TITLE, calibration_chart(self.st))

    # ---- filling ----
    def fill(self):
        rows, colours, trows, tcolours = today_rows(self.st)
        self.today_sessions.set_rows(rows, colours)
        self.today_trades.set_rows(trows, tcolours)
        self.book.tab(0, text=today_title(self.st))
        self.days_table.set_rows(*day_rows(self.st))
        self.calib.set_rows(*calibration_rows(self.st))
        self.patterns.set_rows(*pattern_rows(self.st))
        from .settings_gui import fill
        fill(self.plans, [(plans_text(self.st), '')])
        self.draw_header()
        self.draw_session_chart()
        self.draw_calibration_chart()
        self.update_status()

    def update_status(self):
        self.status.configure(text=f"{self.st.dir()}   checked {checked_text(self.st.loaded)} (every 5 s, read only)"
                                   + ('   scoring the sessions ...' if self.runner.busy() else ''))

    def reopen(self):
        c = self.cores[self.core_box.current()]
        self.core, self.root_dir, self.production = c['name'], c['root'], c['production']
        self.side = 'short' if self.side_box.current() == 1 else 'long'
        self.st = ConfState(self.root_dir, self.side)
        self.st.load()
        self.fill()

    def _tick(self):
        if self.st.load():
            self.fill()
        else:
            self.update_status()
            self.draw_header()
        self._timer = self.after(5000, self._tick)

    # ---- the button ----
    def score_now(self):
        script = scorer_path(self.osa_home)
        if not script.exists():
            messagebox.showerror('Score sessions now', f"The scorer is not there:\n{script}", parent=self)
            return
        self.score_btn.state(['disabled'])
        self.note.configure(text="Scoring today's sessions (osa_sip_session_scores.sh): about a minute ...")
        self.update_status()
        self.runner.run(score_argv(self.osa_home, self.core, self.production), self._scored)

    def _scored(self, rc: int, out: str, err: str):
        self.score_btn.state(['!disabled'])
        self.note.configure(text='Scored: the numbers below are the fresh ones.' if rc == 0 else
                            f"The scorer ended with exit {rc}: {(err or out)[:300]}",
                            style='Up.TLabel' if rc == 0 else 'Down.TLabel')
        if self.st.load():
            self.fill()
        else:
            self.update_status()


def state_for(main_root, core: str | None = None, side: str = 'long') -> ConfState:
    c = find_core(main_root, core)
    st = ConfState(c['root'], side)
    st.load()
    return st


def run(main_root, core=None, side='long', osa_home=None) -> int:
    App(main_root, core, side, osa_home).mainloop()
    return 0


def smoke(main_root, core=None, side='long', osa_home=None) -> int:
    """Opens the window, draws it once and closes (the headless start test)."""
    app = App(main_root, core, side, osa_home)
    app.update()
    app.destroy()
    return 0
