# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Watch list reports: the OSA TAM summary table for the tickers of one watch list, and an index page
per profile reports folder listing every watch list.

One watch list:
  osa_tam_watchlist_report.py --name "Space Exploration Stocks" \
      --output ~/osa_data/profiles/openstock/reports/space.html ASTS LUNR RKLB

Every watch list of a run, plus index.html in each reports folder (automate/osa_tam_watchlists.sh):
  osa_tam_watchlist_report.py --manifest watchlists.tsv [--run-info "..."]
  (one line per watch list: <report .html path> TAB <name> TAB <tickers separated by spaces>)

Reads all_stocks/summary_reports/all_stocks_summary.csv (written by osa_tam_analyzer.py). Every page
is written twice: <name>.html (stand-alone page, links the external osa_trend.css) and <name>.inc.html
(include fragment for PHP pages with their own header and menus). Ticker links and the stylesheet are
relative paths to the all_stocks folder, so the pages work from disk. Run the analyzer for the tickers
first; tickers without a report yet are listed on the pages.

Exit codes: 0 written, 1 no all-stocks summary yet, 2 some pages failed, 64 usage error.
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys
from pathlib import Path
from urllib.parse import quote

import pandas as pd

from .config import CSS_DIR_NAME, SUMMARY_CSV, SUMMARY_HTML, TIMESTAMP_FORMAT, Paths, default_data_dir, \
    normalize_ticker
from .htmlkit import ACTION_CLASS, TREND_CLASS, CSS_FILE, badge, crumbs, esc, fragment, money, num, \
    standalone_page
from .report_summary import render_table_page
from .storage import atomic_write_text

EXIT_OK, EXIT_NO_SUMMARY, EXIT_PARTIAL, EXIT_USAGE = 0, 1, 2, 64
INDEX_HTML = 'index.html'


def _rel(target: Path, start: Path) -> str:
    return Path(os.path.relpath(target, start)).as_posix()


def fragment_path(output: Path) -> Path:
    name = output.name[:-5] if output.name.endswith('.html') else output.name
    return output.with_name(f"{name}.inc.html")


def render_watchlist(summary: pd.DataFrame, name: str, tickers: list[str], paths: Paths, out_dir: Path,
                     generated: str, index_link: bool = True) -> str:
    """The watch list table as an include fragment; links are relative to out_dir."""
    rows = summary[summary['Ticker'].isin(tickers)].copy()
    rows['Bullish_Score'] = pd.to_numeric(rows['Bullish_Score'], errors='coerce')
    rows = rows.sort_values(['Bullish_Score', 'Ticker'], ascending=[False, True], na_position='last')
    rows['Rank'] = range(1, len(rows) + 1)
    missing = [t for t in tickers if t not in set(rows['Ticker'])]
    extra = ''
    if missing:
        extra = (f'<p class="osa-note">No report yet for {len(missing)} of {len(tickers)} tickers: '
                 f'{esc(", ".join(missing))}. Check the ticker symbols and the analyzer log.</p>\n')
    summary_link = _rel(paths.summary / SUMMARY_HTML, out_dir)
    trail = [('All stocks', summary_link)]
    if index_link:   # back to the index of every watch list of the profile
        trail.append((f'{out_dir.parent.name} watch lists', INDEX_HTML))
    return render_table_page(rows, generated, name, crumbs(*trail, (name, None)),
                             ticker_base=_rel(paths.all_stocks, out_dir) + '/', tickers=tickers,
                             kind='watchlist', extra_html=extra)


def read_summary(paths: Paths) -> pd.DataFrame:
    return pd.read_csv(paths.summary / SUMMARY_CSV, dtype={'Ticker': str}, keep_default_na=False, na_values=[''])


def write_watchlist_report(paths: Paths, name: str, tickers: list[str], output: Path,
                           generated: str | None = None, summary: pd.DataFrame | None = None,
                           index_link: bool | None = None) -> tuple[Path, Path, int]:
    """Writes the page and the fragment. Returns (page, fragment, tickers with a report)."""
    summary = read_summary(paths) if summary is None else summary
    generated = generated or datetime.datetime.now().strftime(TIMESTAMP_FORMAT)
    out_dir = output.parent
    index_link = index_link if index_link is not None else (out_dir / INDEX_HTML).exists()
    fragment_html = render_watchlist(summary, name, tickers, paths, out_dir, generated, index_link)
    css_href = _rel(paths.all_stocks / CSS_DIR_NAME / CSS_FILE, out_dir)
    description = f"OSA TAM trend summary of the {name} watch list ({len(tickers)} tickers)"
    inc = atomic_write_text(fragment_path(output), fragment_html)
    page = atomic_write_text(output, standalone_page(name, fragment_html, css_href, description))
    found = int(summary['Ticker'].isin(tickers).sum())
    return page, inc, found


# Sort order of the Action and Trend columns of the index tables: buy and bullish first
ACTION_ORDER = {'BUY': 0, 'HOLD': 1, 'SELL': 2, 'SHORT SELL': 3}
TREND_ORDER = {'Bullish': 0, 'Neutral': 1, 'Sideways': 1, 'Bearish': 2}

# Columns of the simple table in the index: buy and sell targets and their dates
INDEX_COLUMNS = [('Close', 'Close', 'money'), ('Buy_Target_1', 'Buy 1', 'money'), ('Buy_Target_2', 'Buy 2', 'money'),
                 ('Sell_Target_1', 'Sell 1', 'money'), ('Sell_Target_2', 'Sell 2', 'money'), ('Stop', 'Stop', 'money'),
                 ('Expected_End', 'Trend end', 'date'), ('Projected_Price_At_End', 'Price at end', 'money'),
                 ('Next_Earnings', 'Earnings', 'date'), ('As_Of', 'As of', 'date')]

INDEX_SCRIPT = """(function () {
  var root = document.getElementById('osa-wl-index');
  if (!root) return;
  var tools = root.querySelector('.osa-wl-tools');
  tools.hidden = false;
  tools.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b) return;
    var open = b.getAttribute('data-osa-wl') === 'open';
    root.querySelectorAll('details.osa-wl').forEach(function (d) { d.open = open; });
  });
  // Sort a watch list table by a column heading, click again to reverse. Cells carry their sort value
  // in data-v ('' is blank, always last); ties keep the most bullish first order of the page.
  function key(td, num) {
    var v = td.hasAttribute('data-v') ? td.getAttribute('data-v') : td.textContent.trim();
    if (v === '') return null;
    if (!num) return v;
    var x = Number(v); return isFinite(x) ? x : null;
  }
  root.querySelectorAll('table.osa-wl-table').forEach(function (table) {
    var tbody = table.tBodies[0];
    Array.prototype.forEach.call(tbody.rows, function (tr, i) { tr.setAttribute('data-i', i); });
    table.tHead.addEventListener('click', function (e) {
      var th = e.target.closest('th'); if (!th) return;
      var col = th.cellIndex, num = th.getAttribute('data-sort') === 'num';
      var dir = th.getAttribute('aria-sort') === 'none' ? (num ? -1 : 1)
              : th.getAttribute('aria-sort') === 'ascending' ? -1 : 1;
      table.tHead.querySelectorAll('th').forEach(function (h) { h.setAttribute('aria-sort', 'none'); });
      th.setAttribute('aria-sort', dir < 0 ? 'descending' : 'ascending');
      var rows = Array.prototype.slice.call(tbody.rows);
      rows.sort(function (a, b) {
        var va = key(a.cells[col], num), vb = key(b.cells[col], num);
        var d = 0;
        if (va === null || vb === null) d = va === vb ? 0 : va === null ? 1 : -1;   // blanks last
        else d = (num ? va - vb : va.localeCompare(vb, undefined, {numeric: true, sensitivity: 'base'})) * dir;
        return d || a.getAttribute('data-i') - b.getAttribute('data-i');
      });
      rows.forEach(function (tr) { tbody.appendChild(tr); });
    });
  });
})();"""


def _text(value) -> str:
    """'' for a blank CSV cell (None or NaN)."""
    if value is None or (isinstance(value, float) and pd.isna(value)) or str(value) in ('nan', 'NaT'):
        return ''
    return str(value)


def _date(value) -> str:
    text = _text(value)[:16]
    if not text:
        return '&ndash;'

    return esc(text[:10] if text.endswith('00:00') else text)


def _sort_th(label: str, kind: str) -> str:
    """A sortable heading: num columns sort high to low first, the others A to Z."""
    sort, cls = ('num', ' class="osa-num"') if kind == 'money' else ('text', '')
    return f'<th{cls} data-sort="{sort}" aria-sort="none"><button type="button">{esc(label)}</button></th>'


def _sort_value(value) -> str:
    """The data-v sort value of a number cell: '' when blank."""
    v = num(value)
    return '' if v is None else repr(v)


def _watchlist_section(summary: pd.DataFrame, name: str, tickers: list[str], report_href: str,
                       ticker_base: str) -> str:
    rows = summary[summary['Ticker'].isin(tickers)].copy()
    rows['Bullish_Score'] = pd.to_numeric(rows['Bullish_Score'], errors='coerce')
    rows = rows.sort_values(['Bullish_Score', 'Ticker'], ascending=[False, True], na_position='last')
    missing = [t for t in tickers if t not in set(rows['Ticker'])]
    actions = rows['Final_Action'].value_counts() if 'Final_Action' in rows else {}
    badges = ''.join(badge(f"{actions[a]} {a}", ACTION_CLASS.get(a, '')) for a in ('BUY', 'HOLD', 'SELL', 'SHORT SELL')
                     if a in actions)
    head = ''.join(_sort_th(label, kind) for _, label, kind in INDEX_COLUMNS)
    body = []
    for r in rows.to_dict(orient='records'):
        report = _text(r.get('Report')) or f"{r['Ticker']}/{r['Ticker']}.html"
        action, trend = _text(r.get('Final_Action')), _text(r.get('Trend'))
        cells = [f'<td class="osa-tick"><a href="{esc(ticker_base + quote(report))}">{esc(r["Ticker"])}</a></td>',
                 f'<td data-v="{ACTION_ORDER.get(action, 9) if action else ""}">'
                 f'{badge(action, ACTION_CLASS.get(action, "")) if action else "&ndash;"}</td>',
                 f'<td data-v="{TREND_ORDER.get(trend, 9) if trend else ""}">'
                 f'{badge(trend, TREND_CLASS.get(trend, "")) if trend else "&ndash;"}</td>']
        for key, _, kind in INDEX_COLUMNS:
            if kind == 'money':
                cells.append(f'<td class="osa-num" data-v="{_sort_value(r.get(key))}">{money(r.get(key))}</td>')
            else:
                date = _date(r.get(key))
                cells.append(f'<td data-v="{"" if date == "&ndash;" else date}">{date}</td>')
        body.append('<tr>' + ''.join(cells) + '</tr>')
    note = ''
    if missing:
        note = (f'<p class="osa-note">No report yet for {len(missing)} of {len(tickers)} tickers: '
                f'{esc(", ".join(missing))}.</p>')
    table = ''
    if body:
        table = (f'<table class="osa-wl-table"><thead><tr>{_sort_th("Ticker", "text")}{_sort_th("Action", "text")}'
                 f'{_sort_th("Trend", "text")}{head}</tr></thead>'
                 f'<tbody>{"".join(body)}</tbody></table>')
    return (f'<details class="osa-wl"><summary><span class="osa-wl-name">{esc(name)}</span>'
            f'<span class="osa-wl-count">{len(tickers)} tickers</span><span class="osa-wl-badges">{badges}</span>'
            f'<a class="osa-wl-link" href="{esc(report_href)}">Full report</a></summary>\n'
            f'<div class="osa-wl-body">{table}{note}</div></details>')


def render_index(summary: pd.DataFrame, profile: str, lists: list[tuple[str, list[str], Path]], paths: Paths,
                 out_dir: Path, generated: str, run_info: str = '') -> str:
    """The index of a reports folder: every watch list by name, each a collapsible table."""
    ticker_base = _rel(paths.all_stocks, out_dir) + '/'
    sections = [_watchlist_section(summary, name, tickers, _rel(report, out_dir), ticker_base)
                for name, tickers, report in sorted(lists, key=lambda x: x[0].lower())]
    unique = len({t for _, tickers, _ in lists for t in tickers})
    info = f'<p class="osa-runinfo">{esc(run_info)}</p>' if run_info else ''
    body = f"""{crumbs(('All stocks', _rel(paths.summary / SUMMARY_HTML, out_dir)), (f'{profile} watch lists', None))}
<div id="osa-wl-index">
<h1>{esc(profile)} watch lists</h1>
<p class="osa-sub">{len(lists)} watch lists, {unique} tickers. Open a watch list for its buy and sell targets,
most bullish first;
click a column heading to sort by it. Updated {esc(generated)}.</p>
{info}<div class="osa-wl-tools" hidden><button type="button" data-osa-wl="open">Expand all</button>
<button type="button" data-osa-wl="close">Collapse all</button></div>
{chr(10).join(sections)}
<p class="osa-note">Buy targets are where to buy on a pull back or down trend, sell targets where to take profit on an
up trend. Trend end is the projected end of the current trend and Price at end the projected price then.</p>
</div>
<script>{INDEX_SCRIPT}</script>"""
    return fragment('index', body)


def write_index(paths: Paths, out_dir: Path, lists: list[tuple[str, list[str], Path]], summary: pd.DataFrame,
                generated: str, run_info: str = '') -> Path:
    profile = out_dir.parent.name
    fragment_html = render_index(summary, profile, lists, paths, out_dir, generated, run_info)
    css_href = _rel(paths.all_stocks / CSS_DIR_NAME / CSS_FILE, out_dir)
    atomic_write_text(out_dir / 'index.inc.html', fragment_html)
    return atomic_write_text(out_dir / INDEX_HTML, standalone_page(
        f'{profile} watch lists', fragment_html, css_href, f'OSA TAM watch lists of the {profile} profile'))


def _tickers(words: list[str]) -> list[str]:
    tickers: list[str] = []
    for word in words:
        symbol = normalize_ticker(word)
        if symbol not in tickers:
            tickers.append(symbol)
    return tickers


def read_manifest(path: Path) -> list[tuple[str, list[str], Path]]:
    lists = []
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split('\t')
        if len(parts) != 3 or not parts[0].endswith('.html'):
            raise ValueError(f"{path}:{number}: expected <report .html> TAB <name> TAB <tickers>")
        tickers = _tickers(parts[2].replace(',', ' ').split())
        if tickers:
            lists.append((parts[1].strip() or Path(parts[0]).stem, tickers, Path(parts[0]).expanduser().resolve()))
    return lists


def run_manifest(paths: Paths, lists: list[tuple[str, list[str], Path]], run_info: str = '') -> int:
    """Writes every watch list report and one index per reports folder. Returns an exit code."""
    summary = read_summary(paths)
    generated = datetime.datetime.now().strftime(TIMESTAMP_FORMAT)
    failed = 0
    by_dir: dict[Path, list] = {}
    for name, tickers, output in lists:
        try:
            page, _, found = write_watchlist_report(paths, name, tickers, output, generated, summary, index_link=True)
            print(f"report {page}  ({found} of {len(tickers)} tickers)")
            by_dir.setdefault(output.parent, []).append((name, tickers, output))
        except Exception as error:   # one bad watch list must not stop the others
            failed += 1
            print(f"error: report {output} failed: {error}", file=sys.stderr)
    for out_dir, dir_lists in by_dir.items():
        try:
            print(f"index  {write_index(paths, out_dir, dir_lists, summary, generated, run_info)}  "
                  f"({len(dir_lists)} watch list{'' if len(dir_lists) == 1 else 's'})")
        except Exception as error:
            failed += 1
            print(f"error: index of {out_dir} failed: {error}", file=sys.stderr)
    return EXIT_PARTIAL if failed else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog='osa_tam_watchlist_report.py',
                                description='Write the OSA TAM report page of one watch list.')
    p.add_argument('tickers', nargs='*', help='Ticker symbols of the watch list')
    p.add_argument('-f', '--tickers-file', type=Path, help='File with ticker symbols (# comments allowed)')
    p.add_argument('--name', help='Watch list name (page title)')
    p.add_argument('--output', type=Path, help='Page to write, for example reports/space.html')
    p.add_argument('--manifest', type=Path,
                   help='Write every watch list in this file and an index.html per reports folder '
                        '(lines: <report .html> TAB <name> TAB <tickers>)')
    p.add_argument('--run-info', default='', help='Run statistics shown on the index pages')
    p.add_argument('--data-dir', type=Path, default=None, help='OSA data folder (default: $OSA_DATA or ~/osa_data)')
    args = p.parse_args(argv)
    paths = Paths(Path(args.data_dir or default_data_dir()).expanduser().resolve())

    if args.manifest:
        if args.name or args.output or args.tickers or args.tickers_file:
            print("error: --manifest cannot be combined with --name, --output or tickers", file=sys.stderr)
            return EXIT_USAGE
        try:
            lists = read_manifest(args.manifest)
        except (OSError, ValueError) as error:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_USAGE
        if not (paths.summary / SUMMARY_CSV).exists():
            print(f"error: no summary yet: {paths.summary / SUMMARY_CSV} (run osa_tam_analyzer.py first)",
                  file=sys.stderr)
            return EXIT_NO_SUMMARY
        return run_manifest(paths, lists, args.run_info)

    if not args.name or not args.output:
        print("error: --name and --output are required (or use --manifest)", file=sys.stderr)
        return EXIT_USAGE
    words = list(args.tickers)
    if args.tickers_file:
        for line in args.tickers_file.read_text(encoding='utf-8').splitlines():
            words.extend(line.split('#', 1)[0].replace(',', ' ').split())
    try:
        tickers = _tickers(words)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not tickers:
        print("error: no tickers", file=sys.stderr)
        return EXIT_USAGE
    if not args.output.name.endswith('.html'):
        print("error: --output must end in .html", file=sys.stderr)
        return EXIT_USAGE

    if not (paths.summary / SUMMARY_CSV).exists():
        print(f"error: no summary yet: {paths.summary / SUMMARY_CSV} (run osa_tam_analyzer.py first)",
              file=sys.stderr)
        return EXIT_NO_SUMMARY
    output = args.output.expanduser().resolve()
    page, inc, found = write_watchlist_report(paths, args.name, tickers, output)
    print(f"{page}  ({found} of {len(tickers)} tickers)")
    return EXIT_OK
