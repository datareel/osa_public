# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Per-ticker HTML report: action, price targets, trend projection, confirmations and charts."""

from __future__ import annotations

import pandas as pd

from .config import SUMMARY_DIR_NAME, SUMMARY_HTML
from .storage import PUBLIC_BANNED
from .htmlkit import (ACTION_CLASS, BIAS_CLASS, RISK_CLASS, TREND_CLASS, badge, crumbs, esc, fragment, meter,
                      money, num, pct, pct_from, whole)

SUMMARY_LINK = f"../{SUMMARY_DIR_NAME}/{SUMMARY_HTML}"
# badge colors by kind (plain gray when no class)
KIND = {'buy': 'osa-buy', 'sell': 'osa-sell', 'short': 'osa-short', 'warn': 'osa-warn', 'hold': ''}


def _targets_table(r: dict) -> str:
    close = r.get('Close')
    rows = []
    trend = r.get('Trend')
    buy_note = {'Bullish': 'buy the dip', 'Bearish': 'buy on the down trend / cover shorts'}.get(trend, 'range low')
    sell_note = {'Bullish': 'sell into the up trend', 'Bearish': 'sell the rally'}.get(trend, 'range high')
    for i in (1, 2, 3):
        v = r.get(f'Sell_Target_{i}')
        if num(v) is not None:
            rows.append((KIND['sell'], f'Sell target {i}', v, sell_note if i == 1 else ''))
    for i in (1, 2, 3):
        v = r.get(f'Buy_Target_{i}')
        if num(v) is not None:
            rows.append((KIND['buy'], f'Buy target {i}', v, buy_note if i == 1 else ''))
    if num(r.get('Stop')) is not None:
        rows.append((KIND['hold'], 'Stop', r['Stop'], 'exit if crossed'))
    for i in (1, 2):
        v = r.get(f'Squeeze_Target_{i}')
        if num(v) is not None:
            rows.append((KIND['warn'], f'Squeeze target {i}', v, 'if a squeeze develops'))
    if num(r.get('Projected_Price_At_End')) is not None:
        rows.append((KIND['hold'], 'Projected at trend end', r['Projected_Price_At_End'], esc(r.get('Expected_End', ''))))
    rows.sort(key=lambda t: -num(t[2]))
    body = ''.join(
        f'<tr><td>{badge(name, cls)}{f"<div class=osa-small>{note}</div>" if note else ""}</td>'
        f'<td class="osa-num">{money(v)}</td><td class="osa-num">{pct_from(v, close)}</td></tr>' for cls, name, v, note in rows)
    return ('<table class="osa-targets"><thead><tr><th>Level</th><th class="osa-num">Price</th><th class="osa-num">vs close</th>'
            f'</tr></thead><tbody>{body}</tbody></table>')


def _projection(r: dict) -> str:
    remaining = num(r.get('Expected_Remaining_Bars'))
    prob = num(r.get('Prob_Continue'))
    adx_change = num(r.get('ADX_Change_5_Bars'))
    strength = '&ndash;' if adx_change is None else ('strengthening' if adx_change > 0 else 'weakening')
    if remaining is None:
        duration = (f"Not enough comparable past {esc(str(r.get('Trend', '')).lower())} runs to project "
                    f"({whole(r.get('Comparable_Runs'))} of {whole(r.get('Past_Runs'))} lasted this long)")
    else:
        duration = f"About {remaining:.0f} more bars, to around {esc(r.get('Expected_End', ''))}"
    return f"""<dl class="osa-kv">
<dt>Trend</dt><dd>{badge(r.get('Trend', ''), TREND_CLASS.get(r.get('Trend'), ''))}</dd>
<dt>Running for</dt><dd>{whole(r.get('Trend_Age_Bars'))} bars</dd>
<dt>Expected to continue</dt><dd>{'&ndash;' if remaining is None else f'{remaining:.0f} more bars'}</dd>
<dt>Expected end</dt><dd>{esc(r.get('Expected_End') or '-')}</dd>
<dt>Chance of lasting {whole(r.get('Horizon_Bars'))}+ more bars</dt><dd>{pct(prob, 0)}</dd>
<dt>Past / comparable runs</dt><dd>{whole(r.get('Past_Runs'))} / {whole(r.get('Comparable_Runs'))}</dd>
<dt>Median run length</dt><dd>{whole(r.get('Median_Run_Bars'))} bars</dd>
<dt>Confidence</dt><dd>{esc(r.get('Confidence', ''))}</dd>
<dt>ADX 14</dt><dd>{money(r.get('ADX_14'))} ({strength})</dd>
</dl><p class="osa-note">{duration}. Projected from this stock's own past trends of the same kind.</p>"""


def _indicators(readings: list[dict], r: dict) -> str:
    cls = {'Bullish': 'osa-buy', 'Bearish': 'osa-sell', 'Trending': 'osa-buy'}
    rows = ''.join(f"<tr><td>{esc(x['Indicator'])}</td><td class='osa-num'>{esc(x['Value'])}</td>"
                   f"<td>{badge(x['Vote'], cls.get(x['Vote'], ''))}</td></tr>" for x in readings)
    score = num(r.get('Score'))
    return (f"<table><thead><tr><th>Indicator</th><th class='osa-num'>Value</th><th>Vote</th></tr></thead>"
            f"<tbody>{rows}</tbody></table><p class='osa-note'>Trend score {'' if score is None else f'{score:+.0f}'} of 7 "
            f"(sum of the indicator votes). ADX below the threshold means sideways.</p>")


def _options(r: dict) -> str:
    if r.get('Options_Bias') in (None, 'Unavailable'):
        return '<p class="osa-muted">No options data available for this ticker.</p>'
    close, move = num(r.get('Close')), num(r.get('Implied_Move'))
    move_text = '&ndash;' if move is None or close is None else \
        f"&plusmn;{move:,.2f} ({close - move:,.2f} to {close + move:,.2f}) by {esc(r.get('Implied_Move_Expiration'))}"
    return f"""<dl class="osa-kv">
<dt>Options bias</dt><dd>{badge(r.get('Options_Bias'), BIAS_CLASS.get(r.get('Options_Bias'), ''))}</dd>
<dt>Confirmation</dt><dd>{esc(r.get('Options_Confirmation', ''))}</dd>
<dt>Put / call volume ratio</dt><dd>{money(r.get('Put_Call_Volume_Ratio'))}</dd>
<dt>Put / call open interest</dt><dd>{money(r.get('Put_Call_OI_Ratio'))}</dd>
<dt>Call volume / open interest</dt><dd>{whole(r.get('Call_Volume'))} / {whole(r.get('Call_Open_Interest'))}</dd>
<dt>Put volume / open interest</dt><dd>{whole(r.get('Put_Volume'))} / {whole(r.get('Put_Open_Interest'))}</dd>
<dt>Unusual call / put volume</dt><dd>{whole(r.get('Unusual_Call_Volume'))} / {whole(r.get('Unusual_Put_Volume'))}</dd>
<dt>ATM implied volatility</dt><dd>{pct(r.get('ATM_Implied_Volatility'), 0)}</dd>
<dt>Implied move</dt><dd>{move_text}</dd>
</dl>{f'<p class="osa-note">{esc(r.get("Options_Note"))}</p>' if r.get('Options_Note') else ''}"""


def _checks(text) -> str:
    items = [c for c in str(text or '').split('; ') if c]
    if not items:
        return '<p class="osa-muted">No checks passed.</p>'
    items = [c for c in items if not PUBLIC_BANNED.search(c)]     # the news check stays in the desktop apps
    return '<ul class="osa-checks">' + ''.join(f'<li>{esc(c)}</li>' for c in items) + '</ul>'


def _gamma(r: dict) -> str:
    if r.get('Gamma_Squeeze_Risk') in (None, 'Unavailable'):
        return '<p class="osa-muted">No option chain available, so gamma squeeze risk cannot be measured.</p>'
    return f"""<dl class="osa-kv">
<dt>Gamma squeeze risk</dt><dd>{badge(r.get('Gamma_Squeeze_Risk'), RISK_CLASS.get(r.get('Gamma_Squeeze_Risk'), ''))}</dd>
<dt>Score</dt><dd>{meter(r.get('Gamma_Squeeze_Score'), 5, 'Gamma squeeze score')}</dd>
<dt>Call wall</dt><dd>{money(r.get('Call_Wall'))} {pct_from(r.get('Call_Wall'), r.get('Close'))}</dd>
<dt>Put wall</dt><dd>{money(r.get('Put_Wall'))} {pct_from(r.get('Put_Wall'), r.get('Close'))}</dd>
<dt>Gamma concentration</dt><dd>{esc(r.get('Gamma_Concentration', ''))} ({pct(r.get('Call_Gamma_Share'), 0)} calls)</dd>
<dt>Net gamma exposure</dt><dd>${whole(r.get('Net_GEX'))} per 1% move</dd>
</dl>{_checks(r.get('Gamma_Checks_Passed'))}"""


def _short(r: dict) -> str:
    if r.get('Short_Squeeze_Risk') in (None, 'Unavailable'):
        return '<p class="osa-muted">No short interest data available for this ticker.</p>'
    change = num(r.get('Short_Interest_Change'))
    change_text = '&ndash;' if change is None else f'<span class="{"osa-up" if change > 0 else "osa-down"}">{change:+.1%}</span>'
    conf = r.get('Short_Confirmation', 'Neutral')
    conf_cls = {'Confirms': 'osa-buy' if r.get('Trend') == 'Bullish' else 'osa-sell', 'Conflicts': 'osa-warn'}.get(conf, '')
    return f"""<dl class="osa-kv">
<dt>Short squeeze risk</dt><dd>{badge(r.get('Short_Squeeze_Risk'), RISK_CLASS.get(r.get('Short_Squeeze_Risk'), ''))}</dd>
<dt>Score</dt><dd>{meter(r.get('Short_Squeeze_Score'), 6, 'Short squeeze score')}</dd>
<dt>Short % of float</dt><dd>{pct(r.get('Short_Percent_Of_Float'))}</dd>
<dt>Days to cover</dt><dd>{money(r.get('Days_To_Cover'))}</dd>
<dt>Change vs prior month</dt><dd>{change_text}</dd>
<dt>Pattern</dt><dd>{esc(r.get('Short_Interest_Pattern', ''))}</dd>
<dt>Trend confirmation</dt><dd>{badge(conf, conf_cls)}</dd>
<dt>Volume vs 20 bar average</dt><dd>{money(r.get('Volume_Ratio_20'))}x</dd>
<dt>Reported</dt><dd>{esc(r.get('Short_Interest_Date') or '-')}</dd>
</dl>{_checks(r.get('Short_Checks_Passed'))}"""


def _catalysts(catalysts: pd.DataFrame, r: dict) -> str:
    if catalysts is None or catalysts.empty:
        return '<p class="osa-muted">No recent catalysts found.</p>'
    items = []
    # public page: news items are left out altogether (they stay in the desktop apps), and no data vendor is named
    catalysts = catalysts[~catalysts['Type'].astype(str).str.lower().str.startswith('news')]
    if catalysts.empty:
        return '<p class="osa-muted">No recent catalysts found.</p>'
    for _, c in catalysts.iloc[::-1].head(25).iterrows():
        when = c['Timestamp']
        stamp = when.strftime('%Y-%m-%d %H:%M') if hasattr(when, 'strftime') else esc(when)
        type_cls = {'Analyst': 'osa-warn', 'Earnings (upcoming)': 'osa-sell'}.get(c['Type'], '')
        detail = esc(c['Detail'])
        url = str(c.get('URL') or '')
        if url.startswith(('https://', 'http://')):
            detail = f'<a href="{esc(url)}" rel="noopener noreferrer" target="_blank">{detail}</a>'
        items.append(f"<li><span class='osa-n'>#{int(c['Number'])}</span><time>{stamp}</time>"
                     f"<div>{badge(c['Type'], type_cls)} {detail}<div class='osa-src'>{esc(c.get('Tags', ''))}"
                     f"</div></div></li>")
    warn = ''
    if r.get('Earnings_In_Window'):
        warn = (f"<p class='osa-note'>Earnings on {esc(r.get('Next_Earnings'))} fall inside the projected trend window, "
                f"so the projection is less reliable across the report.</p>")
    return f"<ul class='osa-catalysts'>{''.join(items)}</ul>{warn}"


def render_ticker_page(r: dict, readings: list[dict], catalysts: pd.DataFrame, files: dict) -> str:
    """
    The ticker report as an include fragment (no <html>, <head> or <body>; styled by osa_trend.css).
    files: {'trend_png', 'gamma_png'}: chart file names in the ticker's folder (None when not written).
    """
    symbol = r['Ticker']
    action = r.get('Final_Action', '')
    notes = '; '.join(n for n in (r.get('Options_Note'), r.get('Squeeze_Note')) if n)
    score = num(r.get('Bullish_Score')) or 0
    hero = f"""<section class="osa-hero">
<div>
<h1>{esc(symbol)}</h1>
<div class="osa-price">{money(r.get('Close'))}<small>close as of {esc(r.get('As_Of'))}</small></div>
<div class="osa-badges">{badge(action, ACTION_CLASS.get(action, ''), True)}
{badge(r.get('Trend', '') + ' trend', TREND_CLASS.get(r.get('Trend'), ''))}
{badge('Options ' + str(r.get('Options_Bias', '')).lower(), BIAS_CLASS.get(r.get('Options_Bias'), ''))}
{badge('Gamma squeeze ' + str(r.get('Gamma_Squeeze_Risk', '')).lower(), RISK_CLASS.get(r.get('Gamma_Squeeze_Risk'), ''))}
{badge('Short squeeze ' + str(r.get('Short_Squeeze_Risk', '')).lower(), RISK_CLASS.get(r.get('Short_Squeeze_Risk'), ''))}</div>
<p class="osa-why"><b>Why:</b> {esc(r.get('Reason', ''))}{'. ' + esc(notes) if notes else ''}.
{('Technical action was ' + esc(r.get('Technical_Action')) + '.') if r.get('Technical_Action') != action else ''}</p>
</div>
<div class="osa-hero-side">
<div class="osa-ring" style="--p:{score:.0f}" title="Bullish score: 0 = most bearish, 100 = most bullish">
<div><b>{score:.0f}</b><span>bullish<br>score</span></div></div>
<span class="osa-muted">Generated {esc(r.get('Generated'))}</span>
</div></section>"""

    charts = ''
    if files.get('trend_png'):
        charts += (f"<figure class='osa-card osa-wide'><h2>Trend, indicators and forecast</h2>"
                   f"<a href='{esc(files['trend_png'])}'><img src='{esc(files['trend_png'])}' loading='lazy' "
                   f"alt='{esc(symbol)} price chart with SAR, VWAP, SMA 50, SMA 200, EMA 9, EMA 20, MACD, RSI, ADX "
                   f"and the forecast'></a><figcaption>SAR green below price and red above, VWAP yellow, SMA 200 "
                   f"black, SMA 50 blue, EMA 9 gray, EMA 20 light purple. Shaded zone on the right is the forecast. "
                   f"Tap the chart for full size.</figcaption></figure>")
    if files.get('gamma_png'):
        charts += (f"<figure class='osa-card osa-wide'><h2>Options positioning</h2><a href='{esc(files['gamma_png'])}'>"
                   f"<img src='{esc(files['gamma_png'])}' loading='lazy' alt='{esc(symbol)} open interest and "
                   f"gamma exposure by strike'></a><figcaption>Call and put open interest and net gamma exposure "
                   f"by strike, with the call wall and put wall.</figcaption></figure>")

    body = f"""{crumbs(('All stocks', SUMMARY_LINK), (symbol, None))}
{hero}
<div class="osa-grid">
<section class="osa-card"><h2>Price targets</h2>{_targets_table(r)}</section>
<section class="osa-card"><h2>How long the trend may last</h2>{_projection(r)}</section>
<section class="osa-card"><h2>Technical indicators</h2>{_indicators(readings, r)}</section>
<section class="osa-card"><h2>Options call / put volume</h2>{_options(r)}</section>
<section class="osa-card"><h2>Gamma squeeze</h2>{_gamma(r)}</section>
<section class="osa-card"><h2>Short interest and short squeeze</h2>{_short(r)}</section>
<section class="osa-card osa-wide"><h2>Recent catalysts</h2>{_catalysts(catalysts, r)}</section>
{charts}
</div>"""
    return fragment('ticker', body)


def ticker_title(r: dict) -> str:
    return f"{r['Ticker']} technical analysis - {r.get('Final_Action', '')}"


def ticker_description(r: dict) -> str:
    return f"{r['Ticker']}: {r.get('Final_Action', '')}, {r.get('Trend')} trend, price targets and squeeze checks"
