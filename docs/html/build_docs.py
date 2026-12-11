#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Build the OSA local HTML documentation set.

The pages are written as content fragments in docs/html/src/<page>.html. This script wraps each one
in the shared page frame (header, left menu, table of contents, footer), turns the diagram blocks
into inline SVG and writes docs/html/<page>.html. Standard library only (Python 3.6+), no network.

    python3 docs/html/build_docs.py          # rebuild every page
    python3 docs/html/build_docs.py --check  # exit 1 if a built page is out of date (for tests / CI)

Open docs/html/index.html in a browser. The pages work from disk (file://) with no web server.

Diagram blocks in a source page:

  <pre class="flow" title="Caption">          a top-down flowchart; one line per row of boxes
  [s] Start or end                             [s] rounded start / end
  Process step | Parallel step                 " | " puts boxes side by side
  [d] A decision?                              [d] decision, [o] output file, [x] external data source
  Step with a note :: the note                 " :: " adds a side note to the right of the row
  </pre>

  <div data-diagram="cron-timeline"></div>     the production crontab as a 24 hour timeline
  <div data-diagram="sip-day"></div>           the SIP process manager's day (cadence windows, anchors)

  <div data-options="osa_sip"></div>           every command line option of a model (osa_sip, osa_tam,
                                               osa_fam), from src/options.json

src/options.json is a snapshot of the models' argparse options, so the build needs no model packages.
After changing a model's command line, refresh it (this one step imports the models, so it needs their
requirements installed) and rebuild:

    python3 docs/html/build_docs.py --refresh-options
"""

import argparse
import html
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / 'src'
REPO = HERE.parents[1]

# (file stem, menu title, menu section). The order is the menu order and the previous / next order.
PAGES = [
    ('index', 'Overview', 'Start'),
    ('quick_start', 'Quick start', 'Start'),
    ('quick_commands', 'Quick commands', 'Start'),
    ('environment', 'Environment variables', 'Operations'),
    ('automation', 'Automation', 'Operations'),
    ('running_models', 'How to run the models', 'Operations'),
    ('logging', 'Logging', 'Operations'),
    ('data_sets', 'Production data sets', 'Operations'),
    ('archiving', 'Data archiving', 'Operations'),
    ('process_check', 'SIP process checker', 'Operations'),
    ('troubleshooting', 'Troubleshooting', 'Operations'),
    ('bash', 'BASH scripts', 'Code'),
    ('cpp', 'C++ build and programs', 'Code'),
    ('python', 'Python programs', 'Code'),
    ('sip', 'SIP model', 'Models'),
    ('sip_trader', 'SIP trader', 'Models'),
    ('tam', 'TAM model', 'Models'),
    ('fam', 'FAM model', 'Models'),
]

SITE = 'https://ocacore.com/stocks'


# ------------------------------------------------------------------ flowcharts

CHAR_W = 6.9          # average glyph width at 13px, for wrapping
LINE_H = 16
PAD = 10


def _wrap(text, width_px):
    """Split text into lines that fit width_px."""
    limit = max(8, int((width_px - 2 * PAD) / CHAR_W))
    words = []      # (text, joins the previous word without a space)
    for word in text.split():
        # A path or name longer than the box breaks after "/" or "_", else is cut
        glue = False
        while len(word) > limit:
            cut = max(word.rfind('/', 0, limit), word.rfind('_', 0, limit))
            cut = cut + 1 if cut > 0 else limit
            words.append((word[:cut], glue))
            word, glue = word[cut:], True
        words.append((word, glue))
    lines, cur = [], ''
    for word, glue in words:
        sep = '' if glue else ' '
        if cur and len(cur) + len(sep) + len(word) > limit:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur}{sep}{word}".strip()
    if cur:
        lines.append(cur)
    return lines or ['']


def _text(x, y_top, lines, cls='fl-t'):
    out = []
    for i, line in enumerate(lines):
        out.append(f'<text class="{cls}" x="{x:.1f}" y="{y_top + LINE_H * (i + 1) - 4:.1f}" '
                   f'text-anchor="middle">{html.escape(line)}</text>')
    return ''.join(out)


def flow_svg(body, title=''):
    """A top-down flowchart from the rows of a <pre class="flow"> block."""
    rows = []
    for raw in body.strip('\n').splitlines():
        line = html.unescape(raw).strip()
        if not line:
            continue
        note = ''
        if ' :: ' in line:
            line, note = line.split(' :: ', 1)
        boxes = []
        for part in line.split(' | '):
            part = part.strip()
            kind = 'box'
            m = re.match(r'^\[([sdox])\]\s*(.*)$', part)
            if m:
                kind = {'s': 'start', 'd': 'dec', 'o': 'out', 'x': 'src'}[m.group(1)]
                part = m.group(2)
            boxes.append((kind, part))
        rows.append((boxes, note.strip()))

    has_notes = any(note for _, note in rows)
    width = 820
    main_w = 560 if has_notes else 780
    left = 20
    gap_y = 30
    y = 14
    placed = []      # per row: list of (cx, top, bottom), note
    parts = []
    for boxes, note in rows:
        n = len(boxes)
        gap_x = 14
        bw = (main_w - gap_x * (n - 1)) / n
        wrapped = [_wrap(t, bw) for _, t in boxes]
        note_lines = _wrap(note, width - main_w - left - 30) if note else []
        h = max(max(len(w) for w in wrapped), 1) * LINE_H + 2 * PAD - 4
        h = max(h, len(note_lines) * LINE_H + 8)
        cells = []
        for i, ((kind, _), lines) in enumerate(zip(boxes, wrapped)):
            x = left + i * (bw + gap_x)
            cx = x + bw / 2
            if kind == 'start':
                parts.append(f'<rect class="fl-start" x="{x:.1f}" y="{y}" width="{bw:.1f}" height="{h}" '
                             f'rx="{h / 2:.1f}"/>')
            elif kind == 'dec':
                s = 12
                pts = (f"{x + s:.1f},{y} {x + bw - s:.1f},{y} {x + bw:.1f},{y + h / 2:.1f} "
                       f"{x + bw - s:.1f},{y + h} {x + s:.1f},{y + h} {x:.1f},{y + h / 2:.1f}")
                parts.append(f'<polygon class="fl-dec" points="{pts}"/>')
            elif kind == 'out':
                fold = 10
                d = (f"M{x:.1f},{y} H{x + bw - fold:.1f} L{x + bw:.1f},{y + fold} V{y + h} H{x:.1f} Z")
                parts.append(f'<path class="fl-out" d="{d}"/>')
            elif kind == 'src':
                parts.append(f'<rect class="fl-src" x="{x:.1f}" y="{y}" width="{bw:.1f}" height="{h}" rx="4"/>')
            else:
                parts.append(f'<rect class="fl-box" x="{x:.1f}" y="{y}" width="{bw:.1f}" height="{h}" rx="6"/>')
            text_top = y + (h - len(lines) * LINE_H) / 2
            parts.append(_text(cx, text_top, lines))
            cells.append((cx, y, y + h))
        if note_lines:
            nx = left + main_w + 22
            parts.append(f'<line class="fl-dash" x1="{left + main_w + 2}" y1="{y + h / 2:.1f}" '
                         f'x2="{nx - 4}" y2="{y + h / 2:.1f}"/>')
            for i, nl in enumerate(note_lines):
                ty = y + (h - len(note_lines) * LINE_H) / 2 + LINE_H * (i + 1) - 4
                parts.append(f'<text class="fl-n" x="{nx}" y="{ty:.1f}">{html.escape(nl)}</text>')
        placed.append(cells)
        y += h + gap_y

    lines = []
    for upper, lower in zip(placed, placed[1:]):
        y1 = max(b for _, _, b in upper)
        y2 = min(t for _, t, _ in lower)
        if len(upper) == len(lower):
            for (ux, _, ub), (lx, lt, _) in zip(upper, lower):
                lines.append(f'<path class="fl-line" d="M{ux:.1f},{ub} V{(ub + lt) / 2:.1f} H{lx:.1f} V{lt - 2}" '
                             f'marker-end="url(#fl-arrow)"/>')
        else:
            bus = (y1 + y2) / 2
            xs = [c[0] for c in upper] + [c[0] for c in lower]
            for ux, _, ub in upper:
                lines.append(f'<path class="fl-line" d="M{ux:.1f},{ub} V{bus:.1f}"/>')
            lines.append(f'<path class="fl-line" d="M{min(xs):.1f},{bus:.1f} H{max(xs):.1f}"/>')
            for lx, lt, _ in lower:
                lines.append(f'<path class="fl-line" d="M{lx:.1f},{bus:.1f} V{lt - 2}" marker-end="url(#fl-arrow)"/>')

    height = y - gap_y + 14
    label = html.escape(title or 'Flowchart')
    svg = (f'<svg class="flow" viewBox="0 0 {width} {height}" role="img" aria-label="{label}" '
           f'xmlns="http://www.w3.org/2000/svg">'
           '<defs><marker id="fl-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
           'orient="auto-start-reverse"><path class="fl-head" d="M0,0 L10,5 L0,10 z"/></marker></defs>'
           + ''.join(lines) + ''.join(parts) + '</svg>')
    cap = f'<figcaption>{html.escape(title)}</figcaption>' if title else ''
    return f'<figure class="diagram">{svg}{cap}</figure>'


# ------------------------------------------------------------------ timelines

def _hm(text):
    h, m = text.split(':')
    return int(h) * 60 + int(m)


def _timeline(lanes, title, start=0, end=24 * 60, label_w=190, legend=''):
    """Lanes of (name, css class, [(from, to) spans], [points], note) on a clock axis."""
    width = 820
    plot_w = width - label_w - 20
    lane_h = 26
    top = 30
    height = top + lane_h * len(lanes) + 34

    def x_of(minute):
        return label_w + plot_w * (minute - start) / (end - start)

    out = []
    for hour in range(start // 60, end // 60 + 1):
        x = x_of(hour * 60)
        out.append(f'<line class="tl-grid" x1="{x:.1f}" y1="{top - 6}" x2="{x:.1f}" '
                   f'y2="{top + lane_h * len(lanes)}"/>')
        if hour % 2 == 0 or end - start <= 12 * 60:
            out.append(f'<text class="tl-axis" x="{x:.1f}" y="{top - 10}" text-anchor="middle">{hour:02d}</text>')
    for i, (name, cls, spans, points, note) in enumerate(lanes):
        y = top + i * lane_h
        if i % 2 == 0:
            out.append(f'<rect class="tl-band" x="0" y="{y}" width="{width}" height="{lane_h}"/>')
        out.append(f'<text class="tl-label" x="{label_w - 8}" y="{y + 17}" text-anchor="end">{html.escape(name)}</text>')
        for a, b in spans:
            x1, x2 = x_of(_hm(a)), x_of(_hm(b))
            out.append(f'<rect class="tl-span {cls}" x="{x1:.1f}" y="{y + 6}" width="{max(x2 - x1, 2):.1f}" '
                       f'height="{lane_h - 12}" rx="3"><title>{html.escape(name)} {a}-{b}</title></rect>')
        for p in points:
            x = x_of(_hm(p))
            out.append(f'<circle class="tl-pt {cls}" cx="{x:.1f}" cy="{y + lane_h / 2:.1f}" r="5">'
                       f'<title>{html.escape(name)} {p}</title></circle>')
        if note:
            out.append(f'<title>{html.escape(note)}</title>')
    if legend:
        out.append(f'<text class="tl-axis" x="{label_w}" y="{height - 10}">{html.escape(legend)}</text>')
    svg = (f'<svg class="timeline" viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}" '
           f'xmlns="http://www.w3.org/2000/svg">' + ''.join(out) + '</svg>')
    return f'<figure class="diagram">{svg}<figcaption>{html.escape(title)}</figcaption></figure>'


def cron_timeline():
    """automate/osa_models_prod2.crontab (weekdays, US Eastern) as one lane per job."""
    lanes = [
        ('TAM swing trades (full)', 'c-tam', [], ['03:00', '20:30'], ''),
        ('TAM plans followed (hourly)', 'c-tam', [], ['10:35', '11:35', '12:35', '13:35', '14:35', '15:35', '16:10'], ''),
        ('SIP validate + confidence', 'c-sip', [], ['05:32'], ''),
        ('SIP runs (process manager)', 'c-sip', [('04:00', '20:00')], ['09:30', '16:00', '20:00'], ''),
        ('SIP quote poller (5 min)', 'c-poll', [('04:00', '20:55')], [], ''),
        ('SIP trader cycle (5 min)', 'c-trade', [('09:00', '15:50')], [], ''),
        ('SIP trader flatten', 'c-trade', [], ['15:55'], ''),
        ('FAM long holds (full)', 'c-fam', [], ['21:30'], ''),
        ('FAM plans followed (hourly)', 'c-fam', [], ['10:50', '11:50', '12:50', '13:50', '14:50', '15:50', '16:20'], ''),
        ('Archive / log purge (daily)', 'c-arch', [], ['20:30'], ''),
        ('Log rotate 01:10, purge 01:40', 'c-arch', [], ['01:10', '01:40'], ''),
        ('SIP process check (hourly)', 'c-ens', [('04:07', '23:07')], ['02:07'], ''),
        ('Manager ensure (every min)', 'c-ens', [('00:00', '23:59')], [], ''),
    ]
    return _timeline(lanes, 'Production crontab (automate/osa_models_prod2.crontab), Monday to Friday, '
                     'US Eastern. Dots are single runs; bars are repeating jobs.',
                     legend='Hours, US Eastern. Archive, log rotate / purge and process check also run on weekends.')


def sip_day():
    """The SIP process manager's default cadence windows and anchors (osa_sip_manager.config.example.json)."""
    lanes = [
        ('every 30 min', 'c-sip', [('04:00', '07:00'), ('16:30', '20:00')], [], ''),
        ('every 15 min', 'c-sip2', [('07:00', '09:30'), ('10:30', '15:00')], [], ''),
        ('every 5 min (back to back)', 'c-sip3', [('09:30', '10:30'), ('15:00', '16:30')], [], ''),
        ('anchor runs (start exactly)', 'c-anchor', [], ['09:30', '16:00', '20:00'], ''),
        ('pre-anchor runs (finish by)', 'c-pre', [], ['09:29', '15:59'], ''),
        ('session phase: pre-market', 'c-pm', [('04:00', '09:30')], [], ''),
        ('session phase: intraday', 'c-rh', [('09:30', '16:00')], [], ''),
        ('session phase: after hours', 'c-ah', [('16:00', '20:00')], [], ''),
    ]
    return _timeline(lanes, 'A SIP day under the process manager: cadence windows, anchor runs at 9:30:00, '
                     '16:00:00 and 20:00:00, and pre-anchor runs that finish at 9:29:30 and 15:59:30.',
                     start=4 * 60, end=21 * 60, label_w=200,
                     legend='Hours, US Eastern. A cadence run only starts if it can finish before the next '
                            'pre-anchor run.')


DIAGRAMS = {'cron-timeline': cron_timeline, 'sip-day': sip_day}


# ------------------------------------------------------------------ option tables

OPTIONS_FILE = SRC / 'options.json'
MODELS = ('osa_sip', 'osa_tam', 'osa_fam')
# More command lines: options key -> (package folder under python/, module with build_parser(), its arguments)
EXTRA_PARSERS = {
    'osa_tam_swing': ('osa_tam', 'osa_tam.swing_cli', None),
    'osa_fam_longhold': ('osa_fam', 'osa_fam.longhold_cli', None),
    'osa_fam_swing_trade': ('osa_fam', 'osa_fam.swing_trade_cli', None),
}


def _hold_parser(module):
    """The swing trade and long hold command lines are the plan engine's parser with the model's settings."""
    import importlib
    mod = importlib.import_module(module)
    if hasattr(mod, 'build_parser'):
        return mod.build_parser()
    from osa_hold.cli import build_parser
    model = mod.FamSettings if hasattr(mod, 'FamSettings') else mod.TamSettings
    return build_parser(module, mod.ABOUT, model(), '')


def refresh_options():
    """Write src/options.json from each model's cli.build_parser() (needs the model requirements)."""
    import importlib
    import json
    out = {}
    sys.path.insert(0, str(REPO / 'python' / 'osa_hold'))
    for model in MODELS + tuple(EXTRA_PARSERS):
        folder, module, _ = EXTRA_PARSERS.get(model, (model, f'{model}.cli', None))
        sys.path.insert(0, str(REPO / 'python' / folder))
        try:
            parser = (importlib.import_module(module).build_parser() if model in MODELS
                      else _hold_parser(module))
        finally:
            sys.path.pop(0)
        groups = []
        for group in parser._action_groups:
            rows = []
            for action in group._group_actions:
                if action.dest == 'help':
                    continue
                flags = ', '.join(action.option_strings) or action.dest
                if action.option_strings and action.nargs != 0:
                    flags += ' ' + (action.metavar or action.dest.upper())
                text = (action.help or '') % {'default': action.default} if action.help else ''
                rows.append({'flags': flags, 'help': text,
                             'choices': ', '.join(map(str, action.choices)) if action.choices else ''})
            if rows:
                groups.append({'title': group.title, 'rows': rows})
        out[model] = groups
    OPTIONS_FILE.write_text(json.dumps(out, indent=1) + '\n', encoding='utf-8')
    print(f'wrote {OPTIONS_FILE}')


def options_html(model, hide=''):
    """The option tables of one model; hide lists flags (space separated) left off the page."""
    import json
    data = json.loads(OPTIONS_FILE.read_text(encoding='utf-8'))[model]
    hidden = set(hide.split())
    parts = []
    for group in data:
        title = group['title']
        title = {'positional arguments': 'Arguments', 'options': 'General', 'optional arguments': 'General'}.get(title, title.capitalize())
        rows = ''.join(f"<tr><td><code>{html.escape(r['flags'])}</code></td><td>{html.escape(r['help'])}"
                       + (f" <span class=\"badge\">{html.escape(r['choices'])}</span>" if r['choices'] else '')
                       + '</td></tr>' for r in group['rows']
                       if r['flags'].split()[0].rstrip(',') not in hidden)
        parts.append(f'<h4>{html.escape(title)}</h4><table class="opts"><thead><tr><th>Option</th>'
                     f'<th>Meaning (default)</th></tr></thead><tbody>{rows}</tbody></table>')
    return ''.join(parts)


# ------------------------------------------------------------------ page frame

def slugify(text):
    return re.sub(r'[^a-z0-9]+', '-', re.sub(r'<[^>]+>', '', text).lower()).strip('-')


def add_heading_ids(body):
    """Give every h2 / h3 an id (from its text) and return the body and the h2 list for the contents."""
    seen = set()
    toc = []

    def repl(m):
        level, attrs, inner = m.group(1), m.group(2), m.group(3)
        idm = re.search(r'\sid="([^"]+)"', attrs)
        hid = idm.group(1) if idm else slugify(inner)
        base, n = hid, 2
        while hid in seen:
            hid = f"{base}-{n}"
            n += 1
        seen.add(hid)
        if level == '2':
            toc.append((hid, re.sub(r'<[^>]+>', '', inner)))
        if not idm:
            attrs = f' id="{hid}"{attrs}'
        return f'<h{level}{attrs}>{inner}<a class="anchor" href="#{hid}" aria-label="Link to this section">#</a></h{level}>'

    body = re.sub(r'<h([23])([^>]*)>(.*?)</h\1>', repl, body, flags=re.S)
    return body, toc


def render_diagrams(body):
    body = re.sub(r'<pre class="flow"(?:\s+title="([^"]*)")?>(.*?)</pre>',
                  lambda m: flow_svg(m.group(2), html.unescape(m.group(1) or '')), body, flags=re.S)
    body = re.sub(r'<div data-diagram="([a-z\-]+)"></div>', lambda m: DIAGRAMS[m.group(1)](), body)
    body = re.sub(r'<div data-options="([a-z_]+)"(?: data-hide="([^"]*)")?></div>',
                  lambda m: options_html(m.group(1), m.group(2) or ''), body)
    return body


def nav_html(current):
    out = ['<nav class="side" aria-label="Documentation"><div class="side-inner">',
           '<input class="nav-filter" type="search" placeholder="Filter pages" aria-label="Filter pages">']
    section = None
    for stem, title, sec in PAGES:
        if sec != section:
            if section is not None:
                out.append('</ul>')
            out.append(f'<p class="nav-sec">{html.escape(sec)}</p><ul>')
            section = sec
        cls = ' class="here" aria-current="page"' if stem == current else ''
        out.append(f'<li><a href="{stem}.html"{cls}>{html.escape(title)}</a></li>')
    out.append('</ul>')
    out.append(f'<p class="nav-sec">Elsewhere</p><ul><li><a href="{SITE}/">OSA web site</a></li>'
               '<li><a href="../../cpp/3plibs/datareel/docs/index.html">DataReel C++ library docs</a></li></ul>')
    out.append('</div></nav>')
    return ''.join(out)


def page_html(stem, title, body, toc, version):
    idx = [p[0] for p in PAGES].index(stem)
    prev_p = PAGES[idx - 1] if idx > 0 else None
    next_p = PAGES[idx + 1] if idx + 1 < len(PAGES) else None
    toc_html = ''
    if len(toc) >= 3:
        toc_html = ('<details class="toc" open><summary>On this page</summary><ol>' +
                    ''.join(f'<li><a href="#{i}">{html.escape(t)}</a></li>' for i, t in toc) + '</ol></details>')
    pn = '<nav class="pn" aria-label="Previous and next page">'
    pn += f'<a class="prev" href="{prev_p[0]}.html">&larr; {html.escape(prev_p[1])}</a>' if prev_p else '<span></span>'
    pn += f'<a class="next" href="{next_p[0]}.html">{html.escape(next_p[1])} &rarr;</a>' if next_p else '<span></span>'
    pn += '</nav>'
    full_title = 'OSA Documentation' if stem == 'index' else f'{title} - OSA Documentation'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(full_title)}</title>
<link rel="icon" href="assets/favicon.ico" sizes="any">
<link rel="icon" href="assets/osa_icon.svg" type="image/svg+xml">
<link rel="stylesheet" href="assets/osa_docs.css">
</head>
<body>
<!-- Built by docs/html/build_docs.py from docs/html/src/{stem}.html. Edit the source, then rebuild. -->
<header class="top">
<button class="menu-btn" type="button" aria-label="Show the menu" aria-expanded="false">&#9776;</button>
<a class="brand" href="index.html"><img class="logo" src="assets/osa_icon.svg" width="30" height="30" alt="OSA"> Open Stock Analysis <span class="sub">documentation</span></a>
<span class="ver">version {html.escape(version)}</span>
</header>
<div class="layout">
{nav_html(stem)}
<main id="main">
<article>
<h1>{html.escape(title)}</h1>
{toc_html}
{body.strip()}
</article>
{pn}
<footer class="foot">OSA (Open Stock Analysis) by DataReel Software Development. Output of the models is a rules based
estimate from public and subscription market data. It is not financial advice.</footer>
</main>
</div>
<script src="assets/osa_docs.js"></script>
</body>
</html>
"""


def build(check=False):
    version = (REPO / 'version.txt').read_text(encoding='utf-8').strip() if (REPO / 'version.txt').exists() else ''
    stale = []
    for stem, title, _ in PAGES:
        src = SRC / f'{stem}.html'
        body = src.read_text(encoding='utf-8')
        body = render_diagrams(body)
        body, toc = add_heading_ids(body)
        text = page_html(stem, title, body, toc, version)
        out = HERE / f'{stem}.html'
        if check:
            if not out.exists() or out.read_text(encoding='utf-8') != text:
                stale.append(out.name)
            continue
        out.write_text(text, encoding='utf-8')
    if check:
        if stale:
            print('out of date (run docs/html/build_docs.py): ' + ', '.join(stale))
            return 1
        print(f'{len(PAGES)} pages up to date')
        return 0
    print(f'wrote {len(PAGES)} pages to {HERE}')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Build the OSA local HTML documentation set.')
    parser.add_argument('--check', action='store_true', help='only report pages that are out of date')
    parser.add_argument('--refresh-options', action='store_true',
                        help='rewrite src/options.json from the models (needs their requirements), then build')
    args = parser.parse_args()
    if args.refresh_options:
        refresh_options()
    sys.exit(build(args.check))
