# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The dedicated gainers lists: the stocks UP the most this session, biggest gainer first. Unlike the
day trade top 10, which is a curated buy list with full levels and timing, these are a plain screen -
every name that is up, no scoring, no plan - so a trader can see the pre-market and after-hours
runners at a glance, including ones the curated list has not picked up yet.

Ranked by percent change, not by relative volume: relative volume finds the most ACTIVE names, which
are often flat or down, while a gainers list must be sorted by the move itself. During the extended
hours the data provider's change reflects the live session (pre-market 4:00-9:30, after-hours
16:00-20:00), so the pre-market list shows this morning's gap-ups and the after-hours list shows the
post-close runners. Relative volume is still shown as a column (a gain on heavy volume means more).

A list is written per session phase, so the pre-market and after-hours lists both stay on the site:
  pre       before 9:30 AM ET   -> sip_movers_pre.inc.html     "Pre-market gainers"
  regular   9:30 AM - 4:00 PM   -> sip_movers_regular.inc.html "Intraday gainers"
  post      4:00 PM and later    -> sip_movers_post.inc.html    "After-hours gainers"
Each run overwrites only its own phase's file, so the pre-market list from the morning is still there
in the afternoon next to the live intraday one. Each is an include fragment (one .osa container),
styled by osa_sip.css, for a PHP page to include under a tab. The fragment starts with a run stamp
comment (`<!-- osa-sip-run phase=pre epoch=1761222300 -->`, epoch = Unix time of the run) that the
website reads for the tab's "Active / Last session" status line; the file's modification time is not
reliable once the file has been copied to the web server.
"""

from __future__ import annotations

import datetime

import pandas as pd

from .htmlkit import TABLE_SCRIPT, esc, fragment, sortable_table

MARKET_TZ = 'America/New_York'

PHASE_TITLES = {'pre': 'Pre-market gainers', 'regular': 'Intraday gainers', 'post': 'After-hours gainers'}
PHASE_INTRO = {
    'pre': "up the most ahead of the open (pre-market change), biggest gainer first - this morning's "
           "gap-ups and the field the day trade list is chosen from.",
    'regular': "up the most so far today, biggest gainer first.",
    'post': "up the most after the close (after-hours change), biggest gainer first - the post-close "
            "runners in play for tomorrow's pre-market.",
}

# sortable_table columns. Percent change is the ranking metric and the default sort; relative volume
# stays as context (a gain on heavy volume is more meaningful than one on a thin tick).
MOVERS_COLUMNS = [
    ('Rank', '#', 'int'),
    ('Ticker', 'Ticker', 'ticker'),
    ('Change', 'Change', 'spct'),
    ('Price', 'Price', 'money'),
    ('Rel_Volume', 'Rel. volume', 'dec1'),
    ('Gap', 'Gap', 'spct'),
    ('Avg_Volume', 'Avg volume', 'big'),
    ('Market_Cap', 'Market cap', 'big'),
    ('Company', 'Company', 'wrap'),
]
# After hours: the move and price since the close, the shares traded after it, and the day's move for context
POST_COLUMNS = [
    ('Rank', '#', 'int'),
    ('Ticker', 'Ticker', 'ticker'),
    ('Change', 'After-hours change', 'spct'),
    ('Price', 'After-hours price', 'money'),
    ('AH_Volume', 'After-hours volume', 'big'),
    ('Day_Change', 'Day change', 'spct'),
    ('Avg_Volume', 'Avg volume', 'big'),
    ('Market_Cap', 'Market cap', 'big'),
    ('Company', 'Company', 'wrap'),
]


def session_phase(now: datetime.datetime) -> str:
    """The market session a run falls in, US Eastern: 'pre' (<9:30), 'regular' (9:30-16:00), 'post' (>=16:00);
    on an early close day (market_calendar.py) 'regular' ends at the early close (13:00).
    Weekends and after 8 PM still map by clock time - the file simply carries the last run of that phase."""
    local = pd.Timestamp(now)
    local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
    minutes = local.hour * 60 + local.minute
    from . import market_calendar                   # an early close day: 'post' from the 13:00 close
    close = market_calendar.close_minute(local.date())
    return 'pre' if minutes < 9 * 60 + 30 else 'regular' if minutes < close else 'post'


def movers_frame(universe: pd.DataFrame, top: int, min_change: float = 0.0,
                 min_rel_volume: float = 0.0) -> pd.DataFrame:
    """The biggest gainers from the pre-screened universe: percent change at or above `min_change`
    (gainers), biggest first, capped at `top`. An optional `min_rel_volume` floor keeps it to names
    that are also trading (0 = no floor; the universe is already pre-screened for liquidity). Empty
    frame when the universe has no percent-change column."""
    if universe is None or universe.empty or 'Change' not in universe.columns:
        return pd.DataFrame()
    change = pd.to_numeric(universe['Change'], errors='coerce')
    keep = change >= min_change
    if min_rel_volume and 'Rel_Volume' in universe.columns:
        keep = keep & (pd.to_numeric(universe['Rel_Volume'], errors='coerce').fillna(0) >= min_rel_volume)
    movers = universe[keep.fillna(False)].copy()
    if movers.empty:
        return movers
    # stable: equal changes keep the universe's order, as the C++ run sorts them (numpy's quicksort orders ties by
    # CPU: the AVX-512 argsort on this node differs from the scalar one)
    movers = movers.sort_values('Change', ascending=False, kind='stable').head(top).reset_index(drop=True)
    movers.insert(0, 'Rank', range(1, len(movers) + 1))
    return movers


def run_epoch(now: datetime.datetime) -> int:
    """Unix time of a run. A naive time is US Eastern, as in session_phase."""
    local = pd.Timestamp(now)
    local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local
    return int(local.timestamp())


def run_stamp(phase: str, now: datetime.datetime | None) -> str:
    """The machine-readable run stamp comment the website reads (empty when the run time is unknown)."""
    return f'<!-- osa-sip-run phase={phase} epoch={run_epoch(now)} -->\n' if now is not None else ''


def render_movers(movers: pd.DataFrame, phase: str, generated: str,
                  now: datetime.datetime | None = None) -> str:
    """The gainers list as an include fragment (ranked by percent change), or a short 'nothing yet'
    note when nothing is up. `now` (the run time) adds the run stamp comment at the top."""
    stamp = run_stamp(phase, now)
    title = PHASE_TITLES.get(phase, 'Gainers')
    intro = PHASE_INTRO.get(phase, "up the most this session, biggest gainer first.")
    if movers is None or movers.empty:
        body = (f'<h2>{esc(title)}</h2>\n<p class="osa-muted">No gainers on the last run '
                f'({esc(generated)}).</p>')
        return stamp + fragment('movers', body)
    rows = movers.to_dict(orient='records')
    post = phase == 'post' and 'AH_Volume' in movers.columns
    table = sortable_table(f'osa-sip-movers-{phase}', POST_COLUMNS if post else MOVERS_COLUMNS, rows, 'Change',
                           descending=True, search=True, empty='No gainers.')
    about = ('After-hours change and price are measured from the 4:00 PM close, on after-hours trades only; '
             'the day change is shown for context.' if post else
             'Change is the move for this session; relative volume is today\'s volume against the stock\'s '
             '20-day average (a gain on heavy volume means more).')
    body = (f'<h2>{esc(title)}</h2>\n'
            f'<p class="osa-sub">The {len(rows)} stocks {esc(intro)} {esc(about)} This is a screen, not a buy '
            f'list - no levels, no plan. Updated {esc(generated)}.</p>\n{table}\n{TABLE_SCRIPT}')
    return stamp + fragment('movers', body)
