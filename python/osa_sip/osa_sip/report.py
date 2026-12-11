# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The stocks in play page: the day trade top 10 (a card per stock with its entry style, buy, cost-
remediation add, stop and sell targets), the top 10 long and top 10 short candidates, and every
analyzed stock.

Written as an include fragment (sip_report.inc.html) for PHP pages with their own header and menus,
and as a stand-alone page (sip_report.html) that links the external osa_sip.css. A ticker links to
its OSA TAM report when the TAM has analyzed it.
"""

from __future__ import annotations

import pandas as pd

from . import daytrade, intraday
from .htmlkit import TABLE_SCRIPT, badge, crumbs, esc, fragment, num, pct, sortable_table
from .storage import PUBLIC_BANNED

TITLE = 'Stocks in play'
DESCRIPTION = 'Day trade top 10: stocks in play with buy, stop and sell targets for the next session'

TOP_COLUMNS = [
    ('Rank', '#', 'int'), ('Ticker', 'Ticker', 'ticker'), ('SIP_Score', 'SIP score', 'score'),
    ('Action', 'Action', 'badge'), ('Close', 'Close', 'money'), ('Change', 'Change', 'spct'), ('Gap', 'Gap', 'spct'),
    ('RVOL', 'Rel. volume', 'dec1'), ('ATR_Pct', 'ATR %', 'pct'), ('RSI_14', 'RSI', 'dec1'),
    ('Entry', 'Entry', 'money'), ('Stop', 'Stop', 'money'), ('Target_1', 'Target 1', 'money'),
    ('Target_2', 'Target 2', 'money'),
]
ALL_COLUMNS = [
    ('Ticker', 'Ticker', 'ticker'), ('SIP_Score', 'SIP score', 'score'), ('Direction', 'Direction', 'badge'),
    ('Action', 'Action', 'badge'), ('Activity_Score', 'Activity', 'int'), ('Setup_Score', 'Setup', 'int'),
    ('Direction_Score', 'Votes', 'int'), ('Close', 'Close', 'money'), ('Change', 'Change', 'spct'),
    ('Gap', 'Gap', 'spct'), ('RVOL', 'Rel. volume', 'dec1'), ('ATR_Pct', 'ATR %', 'pct'), ('RSI_14', 'RSI', 'dec1'),
    ('ADX_14', 'ADX', 'dec1'), ('SAR_Flip_Bars', 'SAR flip (bars)', 'int'),
    ('MACD_Cross_Bars', 'MACD cross (bars)', 'int'), ('Short_Percent_Of_Float', 'Short % float', 'pct'),
    ('Float_Shares', 'Float', 'big'), ('Pre_Score', 'Pre-screen', 'dec1'),
    ('Company', 'Company', 'text'), ('Industry', 'Industry', 'text'),
]


def _records(frame: pd.DataFrame, ticker_base: str) -> list[dict]:
    rows = []
    for r in frame.to_dict(orient='records'):
        tam = r.get('TAM_Report')
        r['href'] = ticker_base + tam if isinstance(tam, str) and tam else ''
        rows.append(r)
    return rows


def top_lists(results: pd.DataFrame, top: int, min_score: float = 0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Best long candidates (LONG WATCH first, then other bullish stocks scoring min_score or more) and the
    best short candidates the same way."""
    def best(direction: str, action: str) -> pd.DataFrame:
        if results.empty:
            return results
        pick = results[(results['Direction'] == direction) & (results['SIP_Score'] >= min_score)].copy()
        pick['_watch'] = (pick['Action'] == action).astype(int)
        pick = pick.sort_values(['_watch', 'SIP_Score', 'Ticker'], ascending=[False, False, True]).head(top)
        pick = pick.drop(columns='_watch').reset_index(drop=True)
        pick.insert(0, 'Rank', range(1, len(pick) + 1))
        return pick
    return best('Bullish', 'LONG WATCH'), best('Bearish', 'SHORT WATCH')


RISK_BADGE = {'High': 'osa-sell', 'Moderate': 'osa-warn', 'Low': 'osa-buy'}


def _money(value) -> str:
    """A card price at its order tick: 4 decimals under $1 (0.0221, not 0.02), 2 from $1 up."""
    v = num(value)
    return '&ndash;' if v is None else f"{v:,.4f}" if abs(v) < 1 else f"{v:,.2f}"


def _gain(value, base) -> str:
    v, b = num(value), num(base)
    return '' if v is None or not b else f' <span class="osa-up">{v / b - 1:+.1%}</span>'


def _daytrade_card(r: dict, ticker_base: str) -> str:
    tam = r.get('TAM_Report')
    name = esc(r['Ticker'])
    title = f'<a href="{esc(ticker_base + tam)}">{name}</a>' if isinstance(tam, str) and tam else name
    ext = []
    for key, label in (('PM_Change', 'pre-market'), ('AH_Change', 'after hours')):
        v = num(r.get(key))
        if v is not None and abs(v) >= 0.001:   # a flat extended session says nothing
            ext.append(f"{label} {pct(v, 1, signed=True)}")
    earnings = r.get('Earnings_Timing')
    facts = [f"Reference {_money(r.get('Reference_Price'))}"] + ext
    if earnings:
        facts.append(f"earnings {esc(earnings)}")
    facts.append(f"volume {num(r.get('RVOL')) or 0:.1f}x")
    buy1 = r.get('Buy_Start')
    targets = ''.join(
        f'<li><b>{"Peak" if i == 4 else f"Target {i}"}</b> {_money(r.get(f"Sell_Target_{i}"))}'
        f'{_gain(r.get(f"Sell_Target_{i}"), buy1)}</li>' for i in range(1, 5))
    warnings = [w for w in r.get('Warnings') or [] if not PUBLIC_BANNED.search(str(w))]     # public card
    warn_html = ('<div class="osa-dt-warn" role="alert"><b>Warning</b><ul>' +
                 ''.join(f'<li>{esc(w)}</li>' for w in warnings) + '</ul></div>') if warnings else ''
    rules = ''.join(f'<li>{esc(x)}</li>' for x in r.get('Exit_Rules') or [])
    sessions = ''.join(badge(s, 'osa-buy') for s in r.get('Sessions') or [])
    if r.get('Gainer_Slot') is True:
        move = num(r.get('PM_Change') if 'Pre-market' in (r.get('Sessions') or [])[:1] else r.get('AH_Change'))
        move = move if move is not None else num(r.get('Gainer_Change'))
        sessions = badge('Top ' + (r['Sessions'][0].lower() if r.get('Sessions') else 'session') + ' gainer'
                         + (f' {move:+.1%}' if move is not None else ''), 'osa-buy') + sessions
    rr = num(r.get('Reward_Risk'))
    # Intraday timing, live buy/chase state, trend cycle and the per-pick chart (osa_sip/intraday.py)
    def _win(label, key):
        v = r.get(key)
        return f'<div><span>{esc(label)}</span><b>{esc(v)}</b></div>' if v else ''
    timing = (_win('Low (buy)', 'Entry_Window') + _win('High (peak)', 'Peak_Window')
              + _win('Bounce (2nd high)', 'Bounce_Window'))
    bs = intraday.buy_sell_windows(r)
    if bs.get('Sell_Window'):
        plan = (f"Buy the dip around <b>{esc(bs['Buy_Window'])}</b>, then sell into the first high after that "
                f"&ndash; around <b>{esc(bs['Sell_Window'])}</b> ({'the bounce' if bs['Sell_Is_Bounce'] else 'the peak'}).")
    elif bs.get('Buy_Window'):
        plan = (f"Buy the dip around <b>{esc(bs['Buy_Window'])}</b>. No high is modelled after the low today "
                "(it tends to fade into the close), so treat any bounce as the exit and don't hold for a peak.")
    else:
        plan = ''
    note = (f'{plan} These times are learned from recent sessions; the live state below says if you are on time.'
            if plan else 'Times learned from recent sessions; the live state below says if you are on time.')
    timing_html = (f'<div class="osa-dt-timing">{timing}</div>'
                   f'<p class="osa-small osa-dt-timing-note">{note}</p>') if timing else ''
    state = r.get('Entry_State') or ''
    state_cls = {'Buy window': 'osa-buy', 'Add zone': 'osa-buy', 'Entry still ok': 'osa-warn',
                 'Chasing': 'osa-sell', 'Missed': 'osa-sell', 'Below stop': 'osa-sell'}.get(state, '')
    state_html = (f'<p class="osa-dt-state">{badge(state, state_cls)} '
                  f'<span class="osa-small">{esc(r.get("Entry_Note") or "")}</span></p>') if state else ''
    style = r.get('Entry_Style') or ''
    style_cls = {'Full size': 'osa-buy', 'Scale in': 'osa-warn', 'Hold off': 'osa-sell'}.get(style, '')
    style_html = (f'<p class="osa-dt-style">{badge("Entry: " + style, style_cls)} '
                  f'<span class="osa-small">{esc(r.get("Entry_Style_Note") or "")}</span></p>') if style else ''
    sel = r.get('Selloff_Type') or ''
    broke = f' <b>Peak broken{(" &ndash; " + esc(sel)) if sel and sel != "n/a" else ""}.</b>' if r.get('Peak_Broken') else ''
    cycle = r.get('Cycle_Note') or ''
    cycle_html = f'<p class="osa-small osa-dt-cycle">{esc(cycle)}{broke}</p>' if cycle else ''
    chart = r.get('Chart')
    chart_html = (f'<figure class="osa-dt-chart"><img class="osa-zoom" src="charts/{esc(chart)}" loading="lazy" '
                  f'alt="{name} intraday chart" title="Click to enlarge"></figure>') if chart else ''
    extrap_html = ('<p class="osa-dt-extrap" role="note">Some OHLC points are estimated from 5-minute intraday '
                   'snapshots (no live bars this run).</p>') if r.get('_extrapolated') else ''
    tech = r.get('Tech_Reasons')
    tech_html = (f'<p class="osa-small osa-dt-tech"><b>Technical check</b> {esc(tech)}'
                 f'{" (" + esc(r.get("Tech_Passed")) + ")" if r.get("Tech_Passed") else ""}</p>') if tech else ''
    return f"""<div class="osa-card osa-dt">
<div class="osa-dt-head"><span class="osa-dt-rank">{r.get('DT_Rank', '')}</span><h3>{title}</h3>
<span class="osa-muted osa-dt-company">{esc(r.get('Company') or '')}</span>
<span class="osa-dt-score" title="Day trade score 0-100">{num(r.get('Day_Trade_Score')) or 0:.0f}</span></div>
<div class="osa-badges">{sessions}{badge(f"Collapse risk {str(r.get('Collapse_Risk', '')).lower()}",
                                       RISK_BADGE.get(r.get('Collapse_Risk'), ''))}</div>
<p class="osa-small">{' &middot; '.join(facts)}</p>
{tech_html}
<div class="osa-dt-plan">
<div class="osa-dt-buy"><span>Start position</span><b>{_money(buy1)}</b>
<span title="A deeper dip to add a chunk into, lowering your cost per share - not averaging down a full position">Add (cost remediation)</span><b>{_money(r.get('Add_Price'))}</b></div>
<div class="osa-dt-stop"><span>Stop / exit</span><b>{_money(r.get('Stop_Exit'))}</b>
<span>Risk from blended cost {pct(r.get('Risk_From_Average_Pct'), 1)}</span></div>
<div class="osa-dt-sell"><span>Sell {esc(daytrade.SELL_SHARE)} at each</span><ol>{targets}</ol></div>
</div>
{style_html}
{timing_html}
{state_html}
{cycle_html}
{extrap_html}
{chart_html}
{warn_html}
<ul class="osa-dt-rules">{rules}</ul>
<p class="osa-small">Up to the peak {pct(r.get('Gain_To_Peak_Pct'), 0)} from the start position{
        f" &middot; reward / risk {rr:.1f}" if rr is not None else ''}{
        f" &middot; {esc(r.get('Reasons'))}" if r.get('Reasons') else ''}</p>
</div>"""


def _swing_lists(longs, shorts, top: int, ticker_base: str) -> str:
    """The optional top-10 long and short swing lists (--show-swing-lists)."""
    return f"""<h2 style="margin-top:22px">Top {top} long (bullish)</h2>
{sortable_table('osa-sip-long', TOP_COLUMNS, _records(longs, ticker_base), 'Rank', descending=False, search=False,
                empty='No bullish stocks in play.', detail=('Reasons', 'Signals'))}
<h2 style="margin-top:22px">Top {top} short (bearish)</h2>
{sortable_table('osa-sip-short', TOP_COLUMNS, _records(shorts, ticker_base), 'Rank', descending=False, search=False,
                empty='No bearish stocks in play.', detail=('Reasons', 'Signals'))}"""


SESSION_HEADINGS = {'pre': ('Pre-market top', '4:00-9:30 AM ET'), 'regular': ('Day top', '9:30 AM-4:00 PM ET'),
                    'post': ('After-hours top', '4:00-8:00 PM ET')}
SESSION_INTRO = {
    'pre': 'pre-market',
    'post': 'after-hours',
}


def render_daytrade(keep: list[dict], session, ticker_base: str, summary_chart: str = 'sip_daytrade_summary.png',
                    phase: str | None = None) -> str:
    """The day trade top list as cards. With `phase` it is that session's own list (daytrade.session_list):
    its heading names the session, and a pre-market / after-hours list gets its own explanation."""
    day, label = session
    heading = f"Day trade top {len(keep) or 10} for {day:%a %b} {day.day} ({label})"
    if phase in SESSION_HEADINGS:
        name, hours = SESSION_HEADINGS[phase]
        heading = f"{name} {len(keep) or 10} for {day:%a %b} {day.day} ({hours})"
    if not keep:
        return f'<h2 style="margin-top:22px">{esc(heading)}</h2><p class="osa-muted">No day trade setups scored high enough.</p>'
    cards = ''.join(_daytrade_card(r, ticker_base) for r in keep)
    summary = (f'<figure class="osa-dt-summary"><img class="osa-zoom" src="charts/{esc(summary_chart)}" '
               'loading="lazy" alt="Day trade top 10 trend and predicted time windows" title="Click to enlarge">'
               '</figure>' if any(r.get('Chart') for r in keep) else '')
    if phase in SESSION_INTRO:
        when = SESSION_INTRO[phase]
        return f"""<h2 style="margin-top:22px">{esc(heading)}</h2>
<p class="osa-sub">The stocks to trade in this {when} session, best first: ranked by half the day trade score plus the
stock's {when} move and any earnings date. Every level and time here comes from each stock's own {when} trading on recent days,
not from the regular session: buy at its usual {when} dip from the latest {when} price, sell a quarter at each target
(0.5, 1, 1.5 and 2 times its usual {when} swing from the low to the high after it), and exit below the stop.
<b>{when.capitalize()} trading is thin</b>: spreads are wide, brokers take limit orders only and a stop order does not
trigger, so watch the stop yourself and sell with a limit order. Size smaller than in the regular session.</p>
{summary}
<div class="osa-dt-grid">{cards}</div>"""
    return f"""<h2 style="margin-top:22px">{esc(heading)}</h2>
<p class="osa-sub">The stocks most likely to be pre-market, market hours or after hours gainers, best first. Each card
shows an <b>entry style</b>: <i>Full size</i> on a high-conviction bounce (take the whole position at the start price,
stop out and re-enter lower if it fails), or <i>Scale in</i> when the bounce is uncertain (buy a small first piece and
add chunks down to the add price to remediate your cost per share &ndash; never averaging down a full position). Sell a
quarter at each target up to the peak. Prices come from each stock's own run-ups and dips on its recent busy days,
measured from the reference price; if it opens far away from that price, shift the levels by the same percentage. Get
out at the stop, no exceptions. The <b>low, peak and bounce windows</b> are the times of day those points usually
form, learned from recent intraday bars &ndash; buy the dip in the low window and sell into the first high after it
(the peak, or the bounce when the stock topped in the morning and faded), and don't chase an extended move.</p>
{summary}
<div class="osa-dt-grid">{cards}</div>"""


def _regime_badge(regime) -> str:
    from .market_regime import badge_text
    text = badge_text(regime) if isinstance(regime, dict) and regime.get('state') else ''
    return badge(text, 'osa-short' if regime.get('state') == 'bear' else '') if text else ''


def render_report(results: pd.DataFrame, generated: str, source_note: str, top: int,
                  ticker_base: str = '../../../', list_min_score: float = 0, daytrades: list | None = None,
                  session=None, show_swing: bool = False, regime: dict | None = None) -> str:
    """The report as an include fragment. regime: the market regime the run recorded (market_regime.py), a badge. ticker_base is the path from the page to the osa_data folder.
    show_swing adds the top-10 long and short swing lists (off by default: SIP is day-trade-first)."""
    longs, shorts = top_lists(results, top, list_min_score)
    n_long = int((results['Action'] == 'LONG WATCH').sum()) if not results.empty else 0
    n_short = int((results['Action'] == 'SHORT WATCH').sum()) if not results.empty else 0
    ranked = results.sort_values(['SIP_Score', 'Ticker'], ascending=[False, True]) if not results.empty else results
    body = f"""{crumbs((TITLE, None))}
<h1>{esc(TITLE)}</h1>
<p class="osa-sub">Stocks traders are watching today: far more volume than usual, big moves or gaps, a wide range,
and fresh Parabolic SAR and MACD signals. The day trade top 10 below is the list to trade. Updated {esc(generated)} &middot; {esc(source_note)}</p>
<div class="osa-stats">{badge(f'{n_long} long watch', 'osa-buy')}{badge(f'{n_short} short watch', 'osa-short')}
{badge(f'{len(results)} analyzed', '')}{_regime_badge(regime)}</div>
{render_daytrade(daytrades or [], session, ticker_base) if session else ''}
{_swing_lists(longs, shorts, top, ticker_base) if show_swing else ''}
<h2 style="margin-top:22px">Every analyzed stock</h2>
{sortable_table('osa-sip-all', ALL_COLUMNS, _records(ranked, ticker_base), 'SIP_Score', detail=('Reasons', 'Signals'))}

<p class="osa-note">SIP score (0-100): activity up to 60 (relative volume 25, the bigger of the change and the gap 15,
ATR as a % of price 10, earnings and events 10) plus the setup in the stock's direction up to 40 (Parabolic SAR 10 and MACD 10, full
points for a flip or cross in the last few days; ADX trend strength 8; a break of the 20 day high or low 8; short
interest or a small float 4). Direction comes from seven votes: SAR, MACD, EMA 9 vs 20, close vs VWAP, RSI vs 50,
+DI vs -DI and today's change. LONG WATCH and SHORT WATCH need a clear direction and a high enough score; the top lists show those first,
then other stocks moving the same way with a lower score. Entry is a
break of today's high (long) or low (short); the stop is the SAR or 1.5 ATR; targets are 1 and 2 times the risk.
Relative volume compares the last day's volume with its 20 day average, so it is lower while the market is open.</p>
{TABLE_SCRIPT}"""
    return fragment('sip', body)
