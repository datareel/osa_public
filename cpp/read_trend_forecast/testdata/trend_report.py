#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# HTML report for squeeze_forecast.py runs, plus the Bullish_Score used to rank tickers.
#
# write_html_report() writes <prefix>trend_report_<stamp>.html next to the CSV and PNG files:
# a ranking of every ticker, then one card per ticker with the action, price targets,
# trend duration, options / gamma / short squeeze readings, recent catalysts and both charts.
#
# The report is built from the CSV files of the run (build_report_items), so it can be rebuilt
# later from the CSVs alone:   ./trend_report.py output/squeeze_trend_forecast_summary_<stamp>.csv
# cpp/read_trend_forecast (DataReel C++) builds the same HTML from the same CSV files; keep the
# markup and number formats of the two in step.
# It also copies web/trend_table.html and web/trend_data.php into the output folder (if they
# are not there yet) so the folder can be served as a small web site with the sortable table.

import csv
import html
import math
import os
import re
import shutil
import sys

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')

# ---------------------------------------------------------------- bullish score

def bullish_score(row):
    """
    0-100 ranking score, higher = more bullish. Each part is shown in the report:
      - indicator votes:   up to 50  (latest trend score, -7..+7, scaled)
      - confirmed trend:   up to 15  (bullish 15, sideways 7.5, bearish 0)
      - options flow:      up to 15  (bullish 15, neutral / unavailable 7.5, bearish 0)
      - gamma squeeze:     up to 10  (score out of 5, 5 when unavailable)
      - short squeeze:     up to 10  (score out of 6, 5 when unavailable)
    """
    def num(key):
        v = row.get(key)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return None if math.isnan(v) else v

    score = num('Score') or 0
    parts = {
        'Score_Votes': 50 * (score + 7) / 14,
        'Score_Trend': {'Bullish': 15, 'Sideways': 7.5}.get(row.get('Trend'), 0),
        'Score_Options': {'Bullish': 15, 'Bearish': 0}.get(row.get('Options_Bias'), 7.5),
        'Score_Gamma': 10 * num('Gamma_Squeeze_Score') / 5 if num('Gamma_Squeeze_Score') is not None else 5,
        'Score_Short': 10 * num('Short_Squeeze_Score') / 6 if num('Short_Squeeze_Score') is not None else 5,
    }
    parts = {k: round(v, 1) for k, v in parts.items()}
    return {'Bullish_Score': round(sum(parts.values()), 1), **parts}

# ---------------------------------------------------------------- formatting helpers

def esc(value):
    return html.escape('' if value is None else str(value))

def number(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v

def money(value):
    v = number(value)
    return '&ndash;' if v is None else f"{v:,.2f}"

def whole(value):
    v = number(value)
    return '&ndash;' if v is None else f"{v:.0f}"

def one_decimal(value):
    v = number(value)
    return '&ndash;' if v is None else f"{v:.1f}"

def pct_from(value, close):
    v, c = number(value), number(close)
    if v is None or not c:
        return ''
    change = v / c - 1
    cls = 'up' if change > 0 else 'down' if change < 0 else ''
    return f'<span class="{cls}">{change:+.1%}</span>'

ACTION_CLASS = {'BUY': 'buy', 'SELL': 'sell', 'SHORT SELL': 'short', 'HOLD': 'hold'}
TREND_CLASS = {'Bullish': 'buy', 'Bearish': 'sell', 'Sideways': 'hold'}
RISK_CLASS = {'High': 'sell', 'Moderate': 'warn', 'Low': 'hold'}

def badge(text, cls):
    return f'<span class="badge {cls}">{esc(text)}</span>'

# ---------------------------------------------------------------- page

CSS = """
:root {
  color-scheme: light;
  --bg: #f6f5f1; --surface: #fcfcfb; --surface-2: #f0efea; --border: #e2e0d8;
  --text: #0b0b0b; --text-2: #52514e; --muted: #8a8880;
  --accent: #2a78d6; --up: #0b7a0b; --down: #c0392b;
  --buy-bg: #e3f4e3; --buy-fg: #0b6b0b; --sell-bg: #fbe5e3; --sell-fg: #b03228;
  --short-bg: #f6d7d3; --short-fg: #8e1f16; --hold-bg: #ecebe6; --hold-fg: #4a4945;
  --warn-bg: #fdf0d5; --warn-fg: #8a5a00; --bar: #2a78d6; --bar-track: #e6e4dd;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f;
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --accent: #3987e5; --up: #4cc04c; --down: #ef6b5e;
    --buy-bg: #163a16; --buy-fg: #7fdc7f; --sell-bg: #42201c; --sell-fg: #f19a90;
    --short-bg: #52221c; --short-fg: #ffb3a8; --hold-bg: #2b2b29; --hold-fg: #c3c2b7;
    --warn-bg: #3f3115; --warn-fg: #f0c060; --bar: #3987e5; --bar-track: #33322f;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
       font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
a { color: var(--accent); }
header.page { padding: 28px 16px 8px; max-width: 1200px; margin: 0 auto; }
header.page h1 { margin: 0 0 4px; font-size: 26px; }
header.page p { margin: 0; color: var(--text-2); }
main { max-width: 1200px; margin: 0 auto; padding: 8px 16px 40px; }
section.card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
               padding: 20px; margin: 18px 0; }
h2 { margin: 0; font-size: 22px; }
h3 { margin: 18px 0 8px; font-size: 15px; color: var(--text-2); text-transform: uppercase; letter-spacing: .04em; }
.card-head { display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: center; justify-content: space-between; }
.card-head .left { display: flex; flex-wrap: wrap; gap: 10px; align-items: baseline; }
.price { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
.asof { color: var(--muted); font-size: 13px; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.badge.buy { background: var(--buy-bg); color: var(--buy-fg); }
.badge.sell { background: var(--sell-bg); color: var(--sell-fg); }
.badge.short { background: var(--short-bg); color: var(--short-fg); }
.badge.hold { background: var(--hold-bg); color: var(--hold-fg); }
.badge.warn { background: var(--warn-bg); color: var(--warn-fg); }
.badge.big { font-size: 16px; padding: 4px 14px; }
.score { display: flex; align-items: center; gap: 8px; min-width: 180px; }
.score .track { flex: 1; height: 8px; background: var(--bar-track); border-radius: 4px; overflow: hidden; }
.score .fill { height: 100%; background: var(--bar); border-radius: 4px; }
.score b { font-variant-numeric: tabular-nums; min-width: 36px; text-align: right; }
.reason { margin: 12px 0 0; color: var(--text-2); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
.stat { background: var(--surface-2); border-radius: 8px; padding: 10px 12px; }
.stat .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.stat .value { font-size: 17px; font-weight: 600; font-variant-numeric: tabular-nums; }
.stat .sub { color: var(--text-2); font-size: 13px; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { padding: 6px 10px; text-align: left; border-bottom: 1px solid var(--border); }
th { color: var(--text-2); font-weight: 600; font-size: 13px; }
td.num, th.num { text-align: right; white-space: nowrap; }
.up { color: var(--up); } .down { color: var(--down); }
.tbl-wrap { overflow-x: auto; }
ul.catalysts { margin: 0; padding-left: 18px; }
ul.catalysts li { margin: 3px 0; }
ul.catalysts .when { color: var(--muted); font-size: 13px; }
figure { margin: 0; }
figure img { width: 100%; height: auto; border: 1px solid var(--border); border-radius: 8px; background: #fff; }
figcaption { color: var(--muted); font-size: 13px; margin-top: 4px; }
.charts { display: grid; grid-template-columns: 1fr; gap: 16px; margin-top: 8px; }
.toplinks { margin-top: 10px; display: flex; flex-wrap: wrap; gap: 16px; }
footer { max-width: 1200px; margin: 0 auto; padding: 0 16px 40px; color: var(--muted); font-size: 13px; }
@media (max-width: 640px) { section.card { padding: 14px; } .price { font-size: 19px; } }
"""

def score_bar(value):
    v = number(value) or 0
    return (f'<div class="score" title="Bullish score {v:.0f} of 100"><div class="track">'
            f'<div class="fill" style="width:{max(0, min(100, v)):.0f}%"></div></div><b>{v:.0f}</b></div>')

def ranking_table(items):
    rows = []
    for i, item in enumerate(items, start=1):
        r = item['row']
        rows.append(
            f'<tr><td class="num">{i}</td><td><a href="#{esc(r["Ticker"])}"><b>{esc(r["Ticker"])}</b></a></td>'
            f'<td>{score_bar(r.get("Bullish_Score"))}</td>'
            f'<td>{badge(r.get("Squeeze_Final_Action"), ACTION_CLASS.get(r.get("Squeeze_Final_Action"), "hold"))}</td>'
            f'<td>{badge(r.get("Trend"), TREND_CLASS.get(r.get("Trend"), "hold"))}</td>'
            f'<td class="num">{money(r.get("Close"))}</td>'
            f'<td class="num">{money(r.get("Sell_Target_1"))} {pct_from(r.get("Sell_Target_1"), r.get("Close"))}</td>'
            f'<td class="num">{money(r.get("Buy_Target_1"))} {pct_from(r.get("Buy_Target_1"), r.get("Close"))}</td>'
            f'<td>{esc(r.get("Options_Bias"))}</td>'
            f'<td>{esc(r.get("Gamma_Squeeze_Risk"))}</td><td>{esc(r.get("Short_Squeeze_Risk"))}</td></tr>')
    return ('<div class="tbl-wrap"><table><thead><tr><th class="num">#</th><th>Ticker</th><th>Bullish score</th>'
            '<th>Action</th><th>Trend</th><th class="num">Close</th><th class="num">Sell T1</th>'
            '<th class="num">Buy T1</th><th>Options</th><th>Gamma squeeze</th><th>Short squeeze</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')

def targets_table(r):
    close = r.get('Close')
    levels = [('Sell target 1', 'Sell_Target_1'), ('Sell target 2', 'Sell_Target_2'), ('Sell target 3', 'Sell_Target_3'),
              ('Squeeze target 1', 'Squeeze_Target_1'), ('Squeeze target 2', 'Squeeze_Target_2'),
              ('Call wall', 'Call_Wall'), ('Projected price at trend end', 'Projected_Price_At_End'),
              ('Stop', 'Stop'), ('Put wall', 'Put_Wall'),
              ('Buy target 1', 'Buy_Target_1'), ('Buy target 2', 'Buy_Target_2'), ('Buy target 3', 'Buy_Target_3')]
    rows = [(name, number(r.get(key))) for name, key in levels]
    rows = sorted([(n, v) for n, v in rows if v is not None], key=lambda x: -x[1])
    body = ''.join(f'<tr><td>{esc(n)}</td><td class="num">{v:,.2f}</td><td class="num">{pct_from(v, close)}</td></tr>'
                   for n, v in rows)
    return ('<table><thead><tr><th>Level</th><th class="num">Price</th><th class="num">From close</th></tr></thead>'
            f'<tbody>{body}</tbody></table>')

def stat(label, value, sub=''):
    return (f'<div class="stat"><div class="label">{esc(label)}</div><div class="value">{value}</div>'
            + (f'<div class="sub">{sub}</div>' if sub else '') + '</div>')

def ticker_card(item):
    r = item['row']
    action = r.get('Squeeze_Final_Action') or r.get('Action')
    remaining = number(r.get('Expected_Remaining_Bars'))
    duration = (f"~{remaining:.0f} more bars" if remaining is not None else 'not enough history')
    duration_sub = (f"to {esc(r.get('Expected_End'))}, {esc(r.get('Confidence', '')).lower()} confidence"
                    if remaining is not None else f"{whole(r.get('Comparable_Runs'))} comparable past runs")
    pc = number(r.get('Put_Call_Volume_Ratio'))
    short_pct, dtc = number(r.get('Short_Percent_Of_Float')), number(r.get('Days_To_Cover'))
    move = number(r.get('Implied_Move'))

    parts = ''.join(f'<tr><td>{esc(label)}</td><td class="num">{one_decimal(r.get(key))}</td><td class="num">{maxv}</td></tr>'
                    for label, key, maxv in (('Indicator votes', 'Score_Votes', 50), ('Confirmed trend', 'Score_Trend', 15),
                                             ('Options flow', 'Score_Options', 15), ('Gamma squeeze', 'Score_Gamma', 10),
                                             ('Short squeeze', 'Score_Short', 10)))
    catalysts = ''.join(
        f'<li><span class="when">{esc(c["Timestamp"])} &middot; {esc(c["Type"])} &middot; {esc(c["Tags"])}</span><br>'
        + (f'<a href="{esc(c["URL"])}" rel="noopener noreferrer" target="_blank">{esc(c["Detail"])}</a>'
           if str(c.get('URL', '')).startswith(('http://', 'https://')) else esc(c['Detail'])) + '</li>'
        for c in item['catalysts']) or '<li>None found</li>'
    charts = ''.join(f'<figure><a href="{esc(src)}" target="_blank"><img src="{esc(src)}" alt="{esc(alt)}" loading="lazy"></a>'
                     f'<figcaption>{esc(alt)}</figcaption></figure>' for src, alt in item['charts'])

    return f"""
<section class="card" id="{esc(r['Ticker'])}">
  <div class="card-head">
    <div class="left"><h2>{esc(r['Ticker'])}</h2><span class="price">{money(r.get('Close'))}</span>
      <span class="asof">as of {esc(r.get('As_Of'))} &middot; {esc(r.get('Interval'))} bars &middot; {esc(r.get('Source'))}</span></div>
    <div class="left">{badge(action, 'big ' + ACTION_CLASS.get(action, 'hold'))}{score_bar(r.get('Bullish_Score'))}</div>
  </div>
  <p class="reason">{esc(r.get('Reason'))}{('; ' + esc(r.get('Options_Note'))) if r.get('Options_Note') else ''}{('; ' + esc(r.get('Squeeze_Note'))) if r.get('Squeeze_Note') else ''}</p>

  <h3>Trend</h3>
  <div class="stats">
    {stat('Trend', badge(r.get('Trend'), TREND_CLASS.get(r.get('Trend'), 'hold')), f"for {whole(r.get('Trend_Age_Bars'))} bars")}
    {stat('Expected to last', duration, duration_sub)}
    {stat('Indicator score', f"{whole(r.get('Score'))} of 7", f"ADX {number(r.get('ADX_14')) or 0:.1f}, RSI {number(r.get('RSI_14')) or 0:.1f}")}
    {stat('Technical action', esc(r.get('Technical_Action')), f"options: {esc(r.get('Options_Confirmation'))}")}
  </div>

  <div class="grid">
    <div><h3>Price targets</h3>{targets_table(r)}</div>
    <div>
      <h3>Options, gamma and short interest</h3>
      <div class="stats">
        {stat('Options bias', esc(r.get('Options_Bias')), f"put/call volume {pc:.2f}" if pc is not None else '')}
        {stat('Implied move', f"&plusmn;{move:,.2f}" if move is not None else '&ndash;', f"by {esc(r.get('Implied_Move_Expiration'))}" if move is not None else '')}
        {stat('Gamma squeeze', badge(r.get('Gamma_Squeeze_Risk'), RISK_CLASS.get(r.get('Gamma_Squeeze_Risk'), 'hold')), f"score {whole(r.get('Gamma_Squeeze_Score'))} of 5")}
        {stat('Short squeeze', badge(r.get('Short_Squeeze_Risk'), RISK_CLASS.get(r.get('Short_Squeeze_Risk'), 'hold')), f"score {whole(r.get('Short_Squeeze_Score'))} of 6")}
        {stat('Short % of float', f"{short_pct:.1%}" if short_pct is not None else '&ndash;', f"{dtc:.1f} days to cover" if dtc is not None else '')}
        {stat('Next earnings', esc(r.get('Next_Earnings')) or '&ndash;')}
      </div>
      <h3>Bullish score parts</h3>
      <table><thead><tr><th>Part</th><th class="num">Points</th><th class="num">Max</th></tr></thead><tbody>{parts}</tbody></table>
    </div>
  </div>

  <h3>Recent catalysts</h3>
  <ul class="catalysts">{catalysts}</ul>

  <h3>Charts</h3>
  <div class="charts">{charts}</div>
</section>"""

def write_html_report(items, outdir, file_stamp, generated, prefix='', table_url='trend_table.html', copy_web=True):
    """
    items: list of {'row': summary dict, 'catalysts': list of dicts, 'charts': [(file name, caption)]},
    already sorted most bullish first. table_url is the link to the sortable table page.
    Returns the report path.
    """
    table_link = esc(table_url)
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Trend Forecast Report</title>
<style>{CSS}</style>
</head>
<body>
<header class="page">
  <h1>Trend forecast report</h1>
  <p>Generated {esc(generated)} &middot; {len(items)} ticker{'s' if len(items) != 1 else ''}, ranked from most to least bullish</p>
  <div class="toplinks"><a href="{table_link}">Open the sortable table of all runs</a></div>
</header>
<main>
  <section class="card"><h2>Ranking</h2>{ranking_table(items)}</section>
  {''.join(ticker_card(item) for item in items)}
</main>
<footer>
  <p><b>Bullish score</b> (0&ndash;100): indicator votes up to 50, confirmed trend up to 15, options flow up to 15,
  gamma squeeze up to 10, short squeeze up to 10. Trend durations are estimated from this ticker's own past trends.
  Options, catalysts and short interest are snapshots taken when the report was generated; short interest is reported
  twice a month and can be weeks old.</p>
  <p>This report is a rules based estimate from public market data. It is not financial advice.</p>
</footer>
</body>
</html>
"""
    path = os.path.join(outdir, f"{prefix}trend_report_{file_stamp}.html")
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(page)
    print(f"HTML report written: {path}")

    # Ready-to-serve sortable table: copy the page and its PHP data script next to the CSV files
    if copy_web:
        for name in ('trend_table.html', 'trend_data.php'):
            copy_web_file(name, os.path.join(outdir, name), overwrite=False)
    return path

def copy_web_file(name, target, overwrite):
    """Copies one file from web/ unless the target exists (or overwrite is set)."""
    source = os.path.join(WEB_DIR, name)
    if os.path.exists(source) and (overwrite or not os.path.exists(target)):
        shutil.copyfile(source, target)
        print(f"Copied {name} to {target}")

def publish_to_site(site_dir, outdir, items, summary_file, file_stamp, generated, prefix='',
                    update_site_files=False, site_url=''):
    """
    Fills a web site folder (for example the local copy of https://ocacore.com/stocks/):
      site_dir/index.php, trend_table.html, trend_data.php, .htaccess   (copied once, or with update_site_files)
      site_dir/data/   summary CSV, HTML report and chart PNGs of this run, plus data/.htaccess
    The report written into data/ links back to ../trend_table.html.
    """
    data_dir = os.path.join(site_dir, 'data')
    os.makedirs(data_dir, exist_ok=True)
    for name in ('index.php', 'trend_table.html', 'trend_data.php', '.htaccess'):
        copy_web_file(name, os.path.join(site_dir, name), update_site_files)
    copy_web_file('data.htaccess', os.path.join(data_dir, '.htaccess'), update_site_files)

    # Summary, catalyst CSVs and charts: everything needed to rebuild the report from data/
    shutil.copy2(summary_file, data_dir)
    for item in items:
        for name in [chart for chart, _ in item['charts']] + [item['catalyst_file']]:
            source = os.path.join(outdir, name)
            if name and os.path.exists(source):
                shutil.copy2(source, data_dir)
    report = write_html_report(items, data_dir, file_stamp, generated, prefix,
                               table_url='../trend_table.html', copy_web=False)
    print(f"Site updated: {site_dir}")
    if site_url:
        base = site_url.rstrip('/')
        print(f"  Table:  {base}/trend_table.html")
        print(f"  Report: {base}/data/{os.path.basename(report)}")
    return report

# ---------------------------------------------------------------- build from CSV files

SUMMARY_PATTERN = re.compile(r'^(.*)squeeze_trend_forecast_summary_(\d{8}_\d{6})\.csv$')

def read_csv_rows(path):
    with open(path, newline='', encoding='utf-8') as fh:
        return list(csv.DictReader(fh))

def build_report_items(summary_file):
    """
    Report items for one summary CSV, from the files written next to it by the same run:
    the summary rows (most bullish first), each ticker's catalysts CSV (newest 8) and charts.
    Returns (items, prefix, stamp, generated).
    """
    folder, name = os.path.split(os.path.abspath(summary_file))
    match = SUMMARY_PATTERN.match(name)
    if not match:
        raise ValueError(f"not a squeeze_trend_forecast_summary CSV file: {summary_file}")
    prefix, stamp = match.group(1), match.group(2)

    rows = read_csv_rows(summary_file)
    rows.sort(key=lambda r: number(r.get('Bullish_Score')) if number(r.get('Bullish_Score')) is not None
              else -1, reverse=True)   # stable: ties keep the CSV order
    items = []
    for row in rows:
        ticker = row.get('Ticker', '')
        catalyst_file = f"{ticker}_{prefix}catalysts_{stamp}.csv"
        path = os.path.join(folder, catalyst_file)
        catalysts = read_csv_rows(path)[::-1][:8] if os.path.exists(path) else []
        charts = [(f"{ticker}_{prefix}squeeze_forecast_{stamp}.png", f"{ticker} trend forecast with price targets"),
                  (f"{ticker}_{prefix}gamma_{stamp}.png", f"{ticker} options open interest and gamma by strike")]
        charts = [(src, alt) for src, alt in charts if os.path.exists(os.path.join(folder, src))]
        items.append({'row': row, 'catalysts': catalysts, 'charts': charts,
                      'catalyst_file': catalyst_file if os.path.exists(path) else ''})
    generated = rows[0].get('Generated', '') if rows else ''
    return items, prefix, stamp, generated

# --- Execution Example ---
if __name__ == "__main__":
    # Rebuild the HTML report of one or more runs from their CSV files
    if len(sys.argv) < 2:
        print("usage: trend_report.py SUMMARY_CSV [SUMMARY_CSV ...]")
        sys.exit(1)
    for summary in sys.argv[1:]:
        items, prefix, stamp, generated = build_report_items(summary)
        write_html_report(items, os.path.dirname(os.path.abspath(summary)), stamp, generated, prefix, copy_web=False)
