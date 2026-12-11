# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Trade settings, the trading directory layout and credentials (from the environment only)."""

from __future__ import annotations

import dataclasses
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

MODES = ('off', 'dry_run', 'virtual', 'paper', 'live')   # virtual: the local simulated account (broker/virtual.py)
# Each account's own settings file (when present it replaces the shared trade_settings.json for that mode)
LEGACY_API = 'webull'           # the first broker: its profiles, kill switches and locks stay in trading/
MODE_FILES = {'paper': 'trade_settings_paper.json', 'live': 'trade_settings_live.json'}
# Live trading is a runtime switch per broker in the data folder (broker/live_switch.py: trading/live_switches.json,
# off by default, turned on only with a typed confirm); there is no compile-time LIVE_ENABLED any more (12/10/2026).

# Keys that must never appear in the settings file (secrets go in the environment only)
_SECRET_KEY = re.compile(r'key|secret|token|password', re.IGNORECASE)


def _quota_schedule() -> dict:
    from .personal_quota import linear_schedule
    return linear_schedule()


class TradeConfigError(Exception):
    """A setting, mode or credential problem: the trader refuses to run."""


PRE_VWAP_MODES = ('off', 'shadow', 'on')


def pre_vwap_mode(value) -> str:
    """list_runner_pre_vwap as 'off' | 'shadow' | 'on' (11/10): the old bool settings files still read (false = off,
    true = on); anything else unknown is 'off' (load() refuses it in a settings file)."""
    if isinstance(value, bool) or value is None:
        return 'on' if value else 'off'
    text = str(value).strip().lower()
    return text if text in PRE_VWAP_MODES else 'off'


# trader.ENTRY_TYPES (the entry_levels line's entry_type), for regular_entry_not_before_exempt / entry_types_off
GATE_ENTRY_TYPES = ('plan_limit', 'candle', 'china_timing', 'quota_forced', 'runner_hod', 'list_runner_hod',
                    'runner_pullback', 'list_runner_wide', 'news_play', 'news_slot', 'surge_slot', 'news_pick',
                    'low_bounce', 'confirm_break')


@dataclass
class TradeSettings:
    """Trader limits, sized for $10k of capital and a $1000 weekly AGBRF goal; change them in trade_settings.json."""
    params_version: int = 0                 # the profile file's own version number (raise it with each edit; 0: none)
    max_position_dollars: float = 3300.0    # cost of one full position (all chunks) at the planned prices
    max_risk_per_trade: float = 200.0       # dollars lost if the stop hits with every chunk filled
    max_total_exposure: float = 10000.0     # open positions + working buys, never above start-of-day settled cash
    max_open_positions: int = 3
    max_orders_per_day: int = 150           # every place / replace counts (exits too); an entry takes ~4-5
    # The broker-layer order guard (order_guard.py, the Knight Capital lesson): every place (each order), replace
    # and cancel counts; over the cap the request is refused and the kill switch trips (order_cap). Exits and cancels
    # keep a reserve to twice the cap. Paper peak 10/27-11/10: 15 a minute, 32 in 10 min. 0 = off.
    order_cap_per_min: int = 30
    order_cap_per_10min: int = 90
    max_broker_positions: int = 30          # hard cap: broker positions + working buys (tickers); more held = kill
    max_entry_buys_per_ticker: int = 4      # working entry buys one ticker may have (a ladder is 3, an add 1)
    max_daily_loss: float = 500.0           # realized + unrealized today; trips the kill switch
    min_day_trade_score: float = 55.0
    # A pre-market / after-hours list ranks by Session_Score (half the day score + the session's move +
    # its catalyst; the list itself keeps 30 and up), which runs lower than the day score
    ext_min_session_score: float = 35.0
    min_price: float = 1.0
    max_price: float = 200.0
    # Sub-$1 trading (design rule 11/02, paper: "trade anything from .01 and up" with min_price 0.01; live keeps $1):
    max_shares: int = 0                     # > 0: no position of more shares than this (a $0.02 stock at
                                            # max_position_dollars would be hundreds of thousands of shares)
    sub1_min_dollar_volume: float = 0.0     # > 0: a pick under $1 needs this much session $ volume (Volume x price)
    # Fixed exits from the buy for every entry (design rule 11/02, the news_trader core: "20% stops and 100% gains"): > 0
    # replaces the row's Stop_Exit with the buy x (1 - entry_stop_pct %) and its Sell_Target_1..4 with the buy x
    # (1 + entry_target_pct %). 0 = off: the list's / the runner's own levels, as before.
    entry_stop_pct: float = 0.0
    entry_target_pct: float = 0.0
    max_limit_drift_pct: float = 3.0        # refuse a buy limit more than this % above the last price
    entry_start: str = '09:35'              # US Eastern: no new entries outside entry_start..entry_end
    entry_end: str = '15:30'                # most trades in the regular session; 25 min to exit before flatten_at
    manage_end: str = '15:50'               # the cycle keeps managing orders until then
    flatten_at: str = '15:55'               # exit everything the trader opened
    split_min_reward_risk: float = 1.5      # Reward_Risk needed for the split (Target 1 + Target 2) exit
    # Extended hours: trade the pre-market (4:00-9:30) and after-hours (16:00-20:00) lists too. Off by
    # default; when on, the trader trades the current session's list (sip_daytrade_top10_<phase>.csv),
    # keeps positions across 9:30 and 16:00, and flattens at ext_flatten_at instead of flatten_at.
    extended_hours: bool = False
    regular_start: str = '09:25'            # with extended_hours off, cycles before this do nothing
    pre_entry_start: str = '04:00'          # pre-market entries (US Eastern)
    pre_entry_end: str = '09:15'            # no new pre-market buys in the last minutes before the open
    post_entry_start: str = '16:05'         # after-hours entries: not in the closing print's minutes
    post_entry_end: str = '19:00'           # leave an hour to sell in a thinning book
    # The after-hours flatten starts at 19:50 (design rule 11/13; was 19:55): ten minutes for the re-price ladder before
    # the 20:00 end. The trader manager's flatten_times / fast_end / last_cycle (cpp/osa_managers/trader_manager.cpp,
    # trader_manager.py) carry the same time: a manager config file that sets them overrides both defaults.
    ext_manage_end: str = '19:45'
    ext_flatten_at: str = '19:50'           # the end of day flatten with extended_hours on
    ext_size_factor: float = 0.5            # position cost and risk per trade in extended hours, x the limits
    ext_stop_slippage_pct: float = 1.0      # watched stop: limit sell this % under the last price
    ext_flatten_slippage_pct: float = 2.0   # extended-hours flatten: limit sell this % under the last price
    flatten_fill_wait: int = 240            # seconds the flatten waits for its sells to fill and records them
                                            # (no cycle runs after the 19:50 flatten to see the fills)
    # The limit flatten's price and re-price ladder (broker/flatten_price.py; the 11/12 NTHI / MTRI carry: a 2-4 hour
    # old bar close and no re-price left both overnight, then a junk 7.51 pre-market bid vs an 18.35 close).
    #   reference: the broker's quote (quote_details) when its trade is at most ext_flatten_quote_max_age_sec old, else
    #   bars no older than that, else the stale bar close with an ERROR and an alert (flatten_price_stale)
    #   a bid is used only within ext_flatten_bid_band_pct under max(last trade, prior close); never a bare bid
    #   every ext_flatten_ladder_sec the unfilled flatten sells are re-priced ext_flatten_ladder_pct % under the sane
    #   bid (else the reference less ext_flatten_slippage_pct), then one final marketable limit at the bid less
    #   max(ext_flatten_final_pct %, ext_flatten_final_cents); the final is in by the session end less
    #   ext_flatten_final_lead_sec (19:58:30) / flatten_final_lead_sec (15:59:30). No price is ever under the band
    #   floor: max(last trade, prior close) less ext_flatten_bid_band_pct; a fresh trade under it with the bid or ask
    #   still over it is a junk print (the floor stands), with the ask under it too a real drop (the trade anchors).
    ext_flatten_reprice: bool = True        # off: the one limit at last x (1 - ext_flatten_slippage_pct), as before
    # An extreme real drop (more than flatten_confirm_drop_pct under the anchor) sells only when the Alpaca SIP last
    # trade (within flatten_confirm_tol_pct) or flatten_confirm_bars recent bars with volume confirm it; else held
    # at the floor with an alert (11/13 NTHI: Webull 1.96 / 2.00 in a thin pre-market, the real market ~4.85).
    flatten_confirm_drop_pct: float = 25.0
    flatten_confirm_tol_pct: float = 5.0
    flatten_confirm_bars: int = 3
    ext_flatten_quote_max_age_sec: int = 300
    ext_flatten_bid_band_pct: float = 10.0
    ext_flatten_ladder_sec: int = 30
    ext_flatten_ladder_pct: list = field(default_factory=lambda: [0, 1, 2, 3])
    ext_flatten_final_pct: float = 3.0
    ext_flatten_final_cents: float = 0.05
    ext_flatten_final_lead_sec: int = 90    # after hours: the final limit by 20:00 - 90 s = 19:58:30
    flatten_final_lead_sec: int = 30        # a limit flatten in the regular session: by 16:00 - 30 s = 15:59:30
    ext_flatten_wait_max: int = 600         # the 19:50 flatten waits to the final limit + 30 s (19:59), at most this
                                            # (the manager's timeouts.flatten is 660 s)
    # Overnight carry (broker/carry.py): after the day's last flatten anything still held or working is an
    # overnight_carry ledger line, an ERROR, an alert and trading/<api>/<mode>/carry_<date>.json; the next trading
    # day's first cycle books it into that day's ledger (adopted_carry), cancels the old day's orders and flattens it
    # in the pre-market with the same price ladder.
    carry_alarm: bool = True
    carry_adopt: bool = True                # live: always off (live_settings / live_rules, and a hard guard)
    carry_flatten_wait: int = 120           # seconds a cycle's carry flatten waits (never past 200 s from the cycle's
                                            # start by the wall clock: the cycle timeout is 280 s)
    ext_require_window: bool = True         # buy only inside the stock's learned pre-market / after-hours low window
    ext_window_slack_min: int = 10          # minutes either side of that window that still count
    ext_min_timing_days: int = 3            # days of real extended trading the window must come from
    # Extended hours have no stop orders (the stop is watched) and a thin book: the stop needs room
    ext_min_stop_pct: float = 3.0           # pre-market / after-hours stop at least this % under the buy (0: off)
    min_stop_pct: float = 0.0               # regular-session stop at least this % under the buy (0: off)
    ext_stop_atr_mult: float = 0.3          # ... and at least this x the daily ATR % (0: off)
    ext_min_reward_risk: float = 0.5        # Target 1 reward / risk with that stop under this: no entry
    ext_entry_ttl_min: int = 0              # > 0: a pre-market / after-hours buy still working after this many minutes is
                                            # cancelled (0: off; the funnel audit 11/06: the 30 min expiry cost -$1.1k,
                                            # the setup-broken cancel still guards a resting buy; 30 restores it)
    # 11/03 loss review B: a regular-session (CORE) entry buy still working after regular_entry_ttl_min minutes is
    # cancelled (0: off; candle / China buys keep their own limits; never the personal quota's forced buys), and with
    # resting_entry_recheck every cycle runs the pre-buy steps 1-2 again on each working entry buy and cancels the
    # ticker's buys on a refusal (entry_rechecked, with the step and the reason)
    regular_entry_ttl_min: int = 0
    resting_entry_recheck: bool = False
    # 11/07 tuning (close reviews 11/04-11/05: the 15 min TTL cancelled 15 of main's 17 regular-session buys on
    # 11/05, limits a median 2.7% under the market; the re-check cancelled on any step 1/2 refusal, mostly align 3 -> 2):
    #   regular_entry_ttl_away_pct  > 0: past regular_entry_ttl_min a buy is cancelled only when the last price is more
    #                               than this % over its limit (it has run away); 0: off (cancelled at the TTL)
    #   regular_entry_ttl_hard_min  a regular-session buy is always cancelled after this many minutes (0: off)
    #   resting_recheck_mode        'any': the re-check cancels on any step 1 / 2 refusal; 'hard': only on a step 1
    #                               hard flag, a manual block, or a grid align 2+ under the align at placement
    regular_entry_ttl_away_pct: float = 0.0
    regular_entry_ttl_hard_min: int = 0
    resting_recheck_mode: str = 'any'
    # Entry state Missed (intraday.py: the price is at the plan's likely peak): 'refuse' (the old rule) | 'half' (the
    # funnel audit 11/06: -$1.1k as a refusal, +$0.5k with a trail: the buy goes in at half size, sized to its stop)
    missed_entry: str = 'half'
    # 11/03 loss review D, halt_guard: no new buy while the ticker is halted (a nasdaq_halts item without a
    # resumption) or under halt_guard_resume_min minutes after its resume, and a working entry buy is cancelled when
    # its ticker is halted after it went in (never the personal quota's forced buys)
    halt_guard: bool = False
    halt_guard_resume_min: int = 5
    pre_entry_cancel_at_open: bool = True   # a pre-market buy still working at 9:30 is cancelled (its setup was the
                                            # pre-market's; the regular list prices its own)
    pre_entry_cancel_before_open_min: int = 3   # SIP review 12/07 rank 2: ... this many minutes BEFORE 9:30, so the
                                            # cancel is not raced by the opening print (12/07 MOD: placed 06:08, filled
                                            # 09:30:10, -1.35R); 0: at 9:30 as before
    ext_gap_risk_pct: float = 3.0           # SIP review 12/07 rank 2: a pre-market / after-hours buy is sized as if its
                                            # stop were this % of the price further away (no broker stop outside
                                            # 9:30-16:00, the watched stop sells into a thin book: 13 extended-hours
                                            # fills lost $1,724 beyond -1R); 0: off
    exit_protect_stop: bool = True          # exit pairs the broker fails to take (an error, or a refusal such as
                                            # 10/27 CLRO's OPENAPI_PARAM_ERR) get a plain STOP_LOSS sell at the stop,
                                            # kept exit_protect_retry_min before the target + stop pair is tried again
    exit_protect_retry_min: float = 15.0
    exit_protect_after: int = 1             # the plain stop goes in at the Nth failed target + stop pair of the session
                                            # (before it the stop is watched and the pair tried again next pass)
    exit_protect_target: bool = False       # a plain limit target beside the plain stop (placed on its own; Webull
                                            # may hold the shares for the stop and refuse it: a refusal never sells)
    # A pre-market list's rows in the regular session until pre_list_carry_until ('' = off; design rule 11/02 INLF: refused
    # at 09:20 for no high-of-day break yet, broke at 09:39, but the 9:30 list no longer had it): today's pre list rows
    # missing from the regular list are traded too, the list runners among them by the pre-market HOD break rule
    # (the day's high since 4:00).
    pre_list_carry_until: str = ''
    symbol_denylist: list = field(default_factory=list)
    max_api_errors: int = 5                 # cycles in a row with a broker infrastructure error trip the kill switch
    # Broker refusals of single orders (risk.py): never the error streak; handled per order and ticker
    limit_band_pct: float = 5.0             # regular session: a sell limit this % under (a buy this % over) the last price is recomputed or skipped
    ext_limit_band_pct: float = 10.0        # the same in pre-market / after hours
    reject_resend_max: int = 2              # the same order (ticker, side, type, price) refused this often is never resent
    ticker_reject_lockout: int = 3          # refusals of one ticker in a session: no entries, exits on stop watch + flatten
    reject_storm_tickers: int = 3           # refusals on this many tickers ...
    reject_storm_minutes: int = 30          # ... within this many minutes trip the kill switch (reject_storm)
    dry_run_cash: float = 10000.0           # settled cash the dry run pretends to have
    # Virtual (broker/virtual.py): a local simulated account filled on closed 5 minute bars; a dev core's default
    virtual_cash: float = 10000.0           # the virtual account's starting cash (on its first use)
    virtual_slippage_pct: float = 0.05      # market, stop and urgent-sell fills this % worse than the bar price
    virtual_fee_per_order: float = 0.0      # dollars per filled order (Webull: no commission)
    virtual_margin: bool = True             # a margin account (may short); off: a cash account, long only
    virtual_short_margin_pct: float = 150.0 # % of a short's value held while it is open
    virtual_borrow_fee_pct: float = 3.0     # a year, charged for each night a short is held (none intraday)
    virtual_participation_pct: float = 5.0  # an order fills at most this % of a bar's volume (the rest waits)
    virtual_order_cap_per_min: int = 600    # the virtual account's order guard (the trader's clock: a replay's own minutes)
    virtual_order_cap_per_10min: int = 3000
    virtual_max_order_pct_adv: float = 1.0  # an order over this % of the average daily volume is refused
    virtual_through_cents: float = 0.01     # a limit fills when the price trades this far through it ...
    virtual_through_pct: float = 0.1        # ... or this % of the price, the larger
    virtual_touch_fill_prob: float = 0.3    # chance a bar that only touches a limit fills it
    virtual_fast_range_atr: float = 2.0     # a bar over this x the 5 minute ATR is a fast market: no limit entries
    virtual_ext_liquidity_factor: float = 0.5   # pre-market / after hours: participation and touch chance x this
    virtual_ext_slippage_mult: float = 2.0  # pre-market / after hours: slippage x this
    virtual_spread_pct: float = 0.1         # the spread proxy of a normal bar (marketable orders pay half)
    virtual_max_spread_pct: float = 3.0     # a wider spread proxy (a thin bar's range): limits do not fill
    virtual_min_bar_volume: float = 100.0   # a bar with fewer shares fills nothing
    virtual_open_close_factor: float = 0.5  # the 9:30 and 15:55 bars: participation and touch chance x this
    virtual_ssr_drop_pct: float = 10.0      # down this % from the prior close: a short fills only on an up bar
    virtual_hard_to_borrow: list = field(default_factory=list)   # symbols that can't be shorted
    # AGBRF, the adjustable goal based risk factor (agbrf.py): risk per trade and when to stop, from a goal
    goal_enabled: bool = True
    goal_period: str = 'weekly'             # daily / weekly / monthly / yearly
    goal_amount: float = 1000.0             # dollars to make per period
    goal_base_capital: float = 10000.0      # capital the goal is set for; less capital lowers the goal
    goal_start: str = ''                    # YYYY-MM-DD the goal accounting starts ('' = the first ledger)
    goal_trades_per_day: int = 3            # entries a day the risk is sized for (risk = need / entries left)
    # The over trading guard: new entries allowed in each session (an entry counts in the session its buy
    # was placed in). Each session trades differently, so each has its own cap.
    goal_trades_pre: int = 5                # pre-market (4:00-9:30)
    goal_trades_regular: int = 25           # regular session (9:30-16:00)
    goal_trades_post: int = 3               # after hours (16:00-20:00)
    goal_win_rate: float = 0.5              # assumed share of winning trades
    goal_reward_risk: float = 1.5           # assumed average win / average loss
    goal_min_risk: float = 10.0             # floor of the risk per trade while trading is allowed
    goal_max_risk_pct: float = 2.0          # cap of the risk per trade, % of current capital (and max_risk_per_trade)
    goal_max_day_multiple: float = 2.0      # today's target at most this times the plain daily share
    goal_max_carryover_pct: float = 50.0    # most of the goal an excess can carry into the next period
    goal_stop_on_day_target: bool = True    # also stop for the day once today's share is made
    goal_min_capital_pct: float = 50.0      # no new entries while capital is under this % of the base capital
    # Positions by market conditions and capital (conditions.py): the open positions allowed right now are
    # position_slots_max x the market factor (SPY's trend this session) x the score factor (how the lists did
    # in this session lately), never more than the settled cash pays for at max_position_dollars each
    dynamic_positions: bool = False         # on: max_open_positions comes from conditions.position_slots
    position_slots_max: int = 5
    market_symbol: str = 'SPY'
    market_factor_bullish: float = 1.0
    market_factor_neutral: float = 0.6
    market_factor_bearish: float = 0.3
    score_good: float = 60.0                # session score average at or above: score factor 1.0
    score_fair: float = 40.0                # at or above: score_factor_fair, under it: score_factor_poor
    score_factor_fair: float = 0.6
    score_factor_poor: float = 0.3
    score_factor_unknown: float = 0.6       # no session scores or confidence level yet
    score_days: int = 5                     # final session scores averaged
    # Live (real money) replaces these limits (live_settings); every other setting is shared with paper.
    live_position_dollars: float = 100.0    # cost of one position, in every session (pre, day, after hours)
    live_max_positions: int = 5             # ceiling of the dynamic position count
    live_max_risk_per_trade: float = 25.0
    live_max_daily_loss: float = 25.0       # trips the kill switch
    live_max_orders_per_day: int = 30
    live_order_cap_per_min: int = 15        # live is never looser than these (order_guard.caps): 5 ladders of 3
    live_order_cap_per_10min: int = 40
    live_max_broker_positions: int = 25     # the account also holds the owner's own positions (~17 on 10/29)
    # Live has its own AGBRF goal (paper keeps goal_amount / goal_period): owner's plan, real money from
    # 2026-11-02 at $100 a day ($500 a week), $1000 a day ($5000 a week) after two weeks
    live_goal_period: str = 'weekly'
    live_goal_amount: float = 500.0
    skip_account_held: bool = True          # never buy a ticker the account holds outside the trader (always on live)
    # Short selling (broker/short_trader.py): off by default. Only on a MARGIN account (a cash account is long
    # only), with the pattern day trader rule on live under $25k; trades the core's short list beside the longs
    allow_short: bool = False
    short_max_positions: int = 3
    short_min_score: float = 40.0           # Short_Score a short pick needs
    short_size_factor: float = 1.0          # a short's size x this (never above the long limits)
    # Trading plan rules (broker/plan_rules.py; the owner's Trading_Plan, 2026-10-30, for the personal core): every one
    # off by default, so a core without them (Public) trades exactly as before
    position_pct_of_capital: float = 0.0    # > 0: a position costs at most this % of the day's capital (settled cash)
    position_lot: int = 0                   # > 0: positions of this many shares or more round down to whole lots
    add_enabled: bool = True                # False: one buy at Buy_Start, never an add or flush buy (no averaging down)
    # no_average_down (paper / virtual; design rule 11/02 "I ended up holding and averaging down for months"): one buy at
    # Buy_Start (scale_in -> full); a buy into a held position only above its average entry with the last price above
    # it too, never on a toxic / distressed / session_only / China small cap ticker; resting buys of a held ticker
    # that is underwater or flagged are cancelled
    no_average_down: bool = False
    # The technical confirmation gate (techcheck.py): every entry, news and runner buys included,
    # checked on the stock's live bars at the cycle, must pass it.
    # A check fails on: under the session VWAP, holding under tech_min_hold of the session gain, relative volume
    # under tech_min_rvol, lower lows, a move over tech_max_adr x the average daily range, daily RSI over
    # tech_max_rsi, a bearish daily trend; every check with data (in tech_required) must pass; at least tech_min_data
    # checks must have data, else 'insufficient technical data'.
    tech_gate: bool = True
    tech_min_rvol: float = 1.5
    tech_min_hold: float = 0.5
    tech_max_adr: float = 5.0
    tech_max_rsi: float = 85.0
    tech_low_slack: float = 0.002
    tech_min_bars: int = 6                  # closed session bars before VWAP / hold / lows count (else no data)
    tech_min_coverage: float = 0.5          # share of the session's 5 minute slots with a trade, for VWAP / lows
    tech_min_data: int = 3
    tech_required: list = field(default_factory=lambda: ['vwap', 'hold', 'rvol', 'higher_lows', 'extension', 'rsi', 'trend'])
    entry_gate: bool = False                # buy only at / near VWAP with RSI under entry_rsi_max and falling
    entry_vwap_max_over_pct: float = 1.0    # entry_gate: how far over VWAP the last price may be
    entry_rsi_max: float = 70.0
    entry_red_candle: bool = True           # entry_gate: in an uptrend wait for a red candle (the dip)
    pressure_exits: bool = False            # targets from buyer pressure instead of the plan's Sell_Target levels
    target_min_pct: float = 3.0             # pressure_exits: no exit under this gain but the stop or breakeven
    target_max_pct: float = 7.0             # not used since trail_from_pct (kept: older settings files name it)
    trail_pct: float = 2.0                  # pressure_exits: the trailing stop under the high since the buy
    pressure_bars: int = 6                  # pressure_exits: 5 minute bars the buyer pressure read looks at
    pressure_fade_votes: int = 2            # ... faded when this many of its 4 reads say sellers
    pressure_volume_dry: float = 0.6        # ... recent volume under this share of the earlier bars' reads 'sellers'
    pressure_close_range: float = 0.4       # ... the last close in the bottom part of its range (under this) 'sellers'
    prebuy_spike_ratio: float = 10.0        # pre-buy distribution: a 5m bar's volume this many times the lookback's ...
    prebuy_spike_lookback: int = 20         # ... median, over this many bars ...
    prebuy_fade_pct: float = 5.0            # ... then faded this % from its high ...
    prebuy_wick_frac: float = 0.5           # ... or an upper wick this share of its range: a distribution spike
    prebuy_turnover_x: float = 5.0          # turnover over this many times the float: the 5x turnover flags
    runner_strength_gain_x: float = 2.0     # runner strength: +1 at a session gain this many times the minimum ...
    runner_strength_gain_x2: float = 4.0    # ... +1 more at this many times
    runner_strength_score: float = 5        # ... +1 for a news runner detector score this high
    runner_strength_max: int = 2            # ... at most this
    news_slot_floor_shares: float = 2000.0  # news slots: the volume test's base volume floored at this many shares
    pressure_cap_pct: float = 25.0          # pressure_exits: the resting OCO target (a cap; the trader sells first)
    post_news_only: bool = False            # after hours: only picks with news (earnings / a catalyst)
    pre_blackout_start: str = '07:00'       # no new pre-market entries from start to end (the plan: the 7:00
    pre_blackout_end: str = '07:00'         # swings); start == end: off
    max_trades_per_day: int = 0             # > 0: no new ticker once this many were bought (filled, fully or partly)
    max_tickers_scope: str = 'day'          # max_trades_per_day counts per 'day' or per 'session' (pre / regular / post)
    trail_from_pct: float = 7.0             # pressure_exits: the trailing stop starts at this gain (the high's)
    trail_wide_from_pct: float = 0.0        # pressure_exits: > 0: from this gain the trail widens to trail_wide_pct
    trail_wide_pct: float = 3.0
    fade_from_pct: float = 3.0              # pressure_exits: the buyer pressure fade sells from this gain
    # Runner mode (broker/runner.py): each session's biggest gainers, bought on the first pullback after a spike
    runner_mode: bool = False
    runner_min_gain_pct: float = 10.0       # the session gain a runner needs
    runner_min_gain_pre_pct: float = 0.0    # > 0: the pre-market's own runner_min_gain_pct
    runner_min_gain_regular_pct: float = 0.0
    runner_min_gain_post_pct: float = 0.0
    resting_breakeven_pct: float = 0.0      # > 0: once the high is this far over cost, the stop goes to cost
    resting_breakeven_pad_pct: float = 0.1  # the breakeven stop this far over the cost (fees, the spread)
    breakeven_at_r: float = 0.0             # > 0: once the high since the buy is this many R (buy - the entry's stop)
                                            # over the cost, the stop goes to cost + resting_breakeven_pad_pct (every
                                            # position the list book manages; 0 = off; 11/09 rules replay C6)
    resting_trail_from_pct: float = 0.0     # > 0: from this gain the stop trails the high (trail_pct, trail_wide_pct)
    runner_top: int = 10                    # the best gainers checked for a pullback each cycle
    runner_min_bar_volume: float = 50000.0  # regular session: shares a 5 minute bar (the last 3 bars' average)
    runner_min_session_volume: float = 200000.0   # pre-market / after hours: the list's session volume
    runner_spike_pct: float = 3.0           # a green 5 minute bar of this much in the last 6 bars is the spike
    runner_no_chase_pct: float = 3.0        # buy at least this far under the session high
    runner_rsi_max: float = 80.0            # RSI 14 under this and falling on the pullback
    runner_buy_pad_pct: float = 0.2         # the buy limit over the last price
    runner_stop_buffer_pct: float = 0.5     # the stop under the lower of the pullback low and the 9 EMA
    # Runner share ladder (broker/runner.py ladder_shares): a runner buys runner_ladder_shares[strength] shares
    # (strength 0-2 by its gain, the news runner detector's score and its news), never more than
    # runner_max_capital_pct of the day's working capital (settled cash), the risk to the stop (max_risk_per_trade)
    # or runner_max_volume_pct of the session's volume so far. [] = off (the position limits size it as before).
    runner_ladder_shares: list = field(default_factory=lambda: [1000, 5000, 10000])
    runner_max_capital_pct: float = 50.0
    runner_max_volume_pct: float = 5.0
    runner_upside_step_pct: float = 50.0    # an upside of this much to the 52 week high raises the ladder step (0 off)
    runner_detector: bool = True            # runner mode also tries the news runner detector's runners
    # The runner HOD break (design rule 11/02, the personal core, virtual first; walk-forward 10/22-11/02 on every listed
    # pre-market gainer: +10 % / -10 % / 60 min was positive in and out of sample): runner_entry 'hod_break' buys a
    # runner (runner_min_gain_*) when its last closed bar breaks the session high, instead of the pullback. Those
    # rows carry Model 'runner_hod' (the entry_mode / entry_levels ledger lines too) and trade by their own rules:
    # a fixed target runner_target_pct and stop runner_stop_pct from the buy, sold after runner_time_stop_min held,
    # runner_position_dollars a position, at most runner_max_entries a day, only in runner_sessions, and no list
    # plan rules (blackout, news-only sessions, the learned windows, pressure / breakeven exits). runner_kill: no new
    # runner entry at all (held runners are still managed and sold).
    runner_entry: str = 'pullback'          # 'pullback' (as before) | 'hod_break'
    runner_target_pct: float = 10.0
    runner_stop_pct: float = 10.0
    runner_time_stop_min: float = 60.0
    runner_position_dollars: float = 1000.0
    # runner_size_cap 'on' (11/06): every runner entry (HOD break and pullback) costs min(runner_position_dollars,
    # the plan's % of capital) - the % of capital is a cap, no longer also a cut. 'off' (default): as before.
    runner_size_cap: str = 'off'
    runner_max_entries: int = 3
    runner_sessions: list = field(default_factory=lambda: ['pre'])
    runner_kill: bool = False
    # The candlestick-only core (candle_mode, broker/candles.py): book-pattern triggers on the list and the Alpaca
    # gainers in candle_min_price .. candle_max_price, candle_shares a trade at a marketable limit (pad), cancelled
    # unfilled after candle_entry_ttl_min, the pattern's stop (candle_min_stop_pct at least; candle_fallback_stop_pct
    # without one) and target (2R without one), sold after candle_max_hold_min; candle_rule_source 'book_only': the
    # book's own levels only, 'book_entry': the book's entry (its stop / target, else the general rule). candle_kill: no new candle entries. Paper / virtual only: live keeps it off.
    candle_mode: bool = False
    # The shared 1 minute bar cache (osa_sip/bar_cache.py, filled by the Alpaca scan and the traders): 'off' (as
    # before), 'patterns' (the pattern checks read true 1 minute bars from it; the traders refresh what they hold),
    # 'all' (the plan bars too, resampled to 5 minutes, when the cache holds the previous day). Live keeps it off.
    bar_cache_mode: str = 'off'
    candle_min_price: float = 0.01
    candle_max_price: float = 10.0
    candle_shares: int = 1000
    candle_entry_pad_pct: float = 0.5
    candle_entry_ttl_min: float = 2.0
    candle_max_hold_min: float = 20.0
    candle_min_stop_pct: float = 3.0
    candle_fallback_stop_pct: float = 20.0
    candle_rule_source: str = 'book_or_general'
    candle_min_reward_risk: float = 1.5     # a pattern's book reward / risk under this is not traded
    candle_max_entries: int = 0
    candle_kill: bool = False
    # The China small cap timing core (china_timing_mode, broker/china_timing.py; the preset 'china_timing', virtual
    # only, live keeps it off): China small caps only, 3+ of the 4 grid timeframes bullish and over the VWAP, a
    # fixed-dollar scalp sized by the halt risk (min(china_timing_position_dollars, china_timing_daily_loss_cap /
    # china_timing_gap_pct)), the hard max loss china_timing_max_loss_pct (a watched mental stop + the resting
    # disaster stop china_timing_disaster_extra_pct wider), T1 all out at china_timing_target_pct, a time stop after
    # china_timing_max_hold_min, out on the first 1 minute reversal (pattern or a close under the VWAP), session
    # only, the day's loss at china_timing_daily_loss_cap trips the kill switch. china_timing_short: the virtual
    # first_spike_short (off by default). china_timing_kill: no new China timing entries.
    china_timing_mode: bool = False
    china_timing_position_dollars: float = 1000.0
    china_timing_daily_loss_cap: float = 100.0
    china_timing_gap_pct: float = 90.0
    china_timing_max_loss_pct: float = 3.0
    china_timing_disaster_extra_pct: float = 0.0
    china_timing_target_pct: float = 3.0
    china_timing_max_hold_min: float = 10.0
    china_timing_min_aligned: int = 3
    china_timing_entry_pad_pct: float = 0.3
    china_timing_entry_ttl_min: float = 2.0
    china_timing_min_price: float = 0.01
    china_timing_max_entries: int = 0
    china_timing_post_spike_lock: bool = True
    china_timing_short: bool = False
    china_timing_short_dollars: float = 0.0
    china_timing_short_window_min: float = 15.0
    china_timing_short_stop_pct: float = 3.0
    china_timing_short_target_pct: float = 5.0
    china_timing_kill: bool = False
    # The personal core's per-session trade quota (personal_quota, broker/personal_quota.py; virtual / dry_run and the personal core
    # only, live and paper keep it off): pre-market up to personal_quota_pre_max entries, news-based only; the regular
    # session personal_quota_regular_target entries, forced past the gates when behind personal_quota_schedule ({"HH:MM":
    # cumulative minimum}), at a marketable limit personal_quota_entry_pad_pct over the last price, until
    # personal_quota_force_until, at most personal_quota_max_open positions open or working for a forced one; after hours
    # news-only, no quota. personal_quota_forced_time_stop_min (0 = off): a forced position that made no progress (its
    # high since the fill never reached the average cost + 1R, R = the entry's Buy_Start - Stop_Exit) after that
    # many minutes held is sold to free the slot (plan_exit reason 'quota_time_stop').
    personal_quota: bool = False
    personal_quota_pre_max: int = 10
    personal_quota_regular_target: int = 25
    personal_quota_schedule: dict = field(default_factory=lambda: _quota_schedule())
    personal_quota_force_until: str = '15:45'
    personal_quota_max_open: int = 1
    personal_quota_entry_pad_pct: float = 0.3
    personal_quota_forced_time_stop_min: int = 0
    runner_mode_merge: bool = False         # runner_mode: the runner rows added to the list (deduped, the runner row
                                            # wins) instead of replacing it (the news_trader core: list, news and runners)
    runner_trail: bool = False              # runner HOD positions also get the resting breakeven / trail (a stop
                                            # order raised at the broker: Webull refuses a trailing stop beside a
                                            # take-profit), not only the fixed stop / target / time stop
    # Runner-type list rows (design rule 11/02; walk-forward 10/22-11/02 on every listed row up 10 %+ at listing): a day /
    # session list row whose session gain is list_runner_min_gain_pct or more (0 = off) is handled as a runner -
    # pre-market (list_runner_pre 'hod_break'): bought only on a session-high break with the runner HOD rules
    # (Model runner_hod: runner_target_pct / runner_stop_pct / runner_time_stop_min, runner_position_dollars,
    # runner_max_entries, runner_kill); the first hour after 9:30 (until list_runner_regular_until): its stop moved
    # list_runner_stop_mult x as far under the buy (the risk limit then sizes it smaller). Paper only: live keeps it off.
    list_runner_min_gain_pct: float = 0.0
    list_runner_max_stop_pct: float = 20.0  # the first hour's wider stop never more than this % under the buy (0: no cap)
    # Candlestick patterns (design rule 11/02, osa_sip/patterns, paper only; live keeps it off). pattern_mode 'off' (the
    # default and the kill switch): nothing reads the patterns. 'all': every pattern on the row's recent 5 minute bars
    # counts; 'edge': only the patterns with an out-of-sample edge (verdict EDGE, edge_patterns.json). Then the row's
    # score moves by the summed pattern scores (clipped to -1..1) x pattern_score_weight x 100, the names and the best
    # long pattern's stop are recorded (the trader's own stop is kept), a tech check with no data ('na') is filled
    # from the candles (candle_checks, reasons tagged 'candles:'), and an entry that passes the gate only thanks to
    # such a fill is sized at pattern_fill_size_factor.
    pattern_mode: str = 'off'
    pattern_score_weight: float = 0.1
    pattern_refuse_bearish: bool = False    # pattern_mode all / edge: refuse an entry while a bearish pattern shows
    # Chase checks (design rule 11/02 WETO, plan_rules.momentum_fade / extended_wait) on news plays and runner pullbacks:
    news_tech_gate: bool = False            # news plays and runners pass the technical checks (techcheck) even when
                                            # tech_gate is off for the list; 'na' checks filled from the candles
    news_candle_gate: bool = False          # ... and no allowlisted exit pattern on the last 2 closed 5m bars
    htf_resistance_block: bool = False      # news / runners: no buy on a bearish 4h within htf_resistance_pct under the
    htf_resistance_pct: float = 5.0         # nearest daily / 4h resistance (htf_context.py; a bullish 4h never blocks)
    mtf_matrix_record: bool = False         # the 9 x 4 indicator checklist (mtf_matrix.py) on the entry line (display)
    mtf_gate: bool = False                  # refuse any buy (every path) on a bearish checklist:
    mtf_gate_bear_tfs: int = 3              # ... this many of the 4 timeframes bear (0: off)
    mtf_gate_4h_5m: bool = True             # ... or the 4h and the 5m both bear
    no_catalyst_distribution_block: bool = False   # runner / pullback / news-runner buys: no fresh headline and
                                            # (< $1 or dilution), a faded 10x volume spike, or a 5x-float turnover
                                            # with dilution / a bearish grid (broker/pre_buy.py)
    mover_boost: bool = False               # order the list's ties by turnover_pct_float (no gating)
    mtf_gate_min_align: int = 0             # mtf_gate: also refuse with fewer than this many of the 4 TFs bull (0: off)
    pre_buy_mode: str = 'vetoes'            # 'vetoes' (the separate gates) | 'score' (one weighted score per entry type)
    pre_buy_profiles: dict = field(default_factory=dict)   # {entry type: {enabled, weights, threshold, vetoes,
                                            # switches, exits}} merged over broker/pre_buy.py DEFAULT_PROFILES
    momentum_fade_block: bool = False       # no buy after a 15 %+ hour whose 5m MACD is fading / crossed under
    extended_requires_pullback: bool = False   # over 12 % above the 5m SMA50: buy only near the EMA20 / VWAP
    momentum_fade_move_pct: float = 15.0    # momentum_fade_block: the hour's move that counts as a spike (%)
    momentum_fade_decline_bars: int = 3     # ... and the 5m MACD histogram bars falling in a row
    extended_wait_ext_pct: float = 12.0     # extended_requires_pullback: this far over the 5m SMA50 (%) ...
    extended_wait_near_pct: float = 1.0     # ... buys only within this % of the 5m EMA20 / VWAP
    # The VWAP extension refusal (11/03 loss review A; the fuel-left study's rule A, pre_buy.fuel_shadow
    # vwap_ext_pct): a buy whose last closed 1 minute bar is more than vwap_ext_block_pct % over the session VWAP
    # (from 04:00) is refused at step 3 ('step3 vwap_ext 9.43% > 8%'), or with vwap_ext_block_mode 'half' bought at
    # half size. Every _enter path; never the personal quota's forced buys. Missing bars never refuse. 0 = off.
    vwap_ext_block_pct: float = 0.0
    vwap_ext_block_mode: str = 'block'      # 'block' (refuse) | 'half' (half size)
    # Explosive runner mode (design rule 11/05 LABT +306 %: "we need to get this to make money off the runners";
    # broker/explosive.py). A list row up explosive_min_gain_pct on the day from the previous close, on
    # explosive_min_rvol x its 20 day average daily volume and explosive_min_dollar_volume traded, its last 5 minute
    # close above the VWAP (from 04:00) and the EMA9, higher lows (last 3 bars' low over the 3 before), the close at
    # least explosive_min_hod_frac of the day's high (fresh news only with explosive_require_news; else recorded):
    #   'on': the gates in explosive_skip (step 2 = the score / grid, vwap_ext = the step 3 VWAP extension, direction =
    #         the list's daily direction 'Bearish' refusal: yesterday's trend, 11/05 LABT) are skipped,
    #         one buy explosive_entry_pad_pct over the last price at explosive_size_factor x max_position_dollars (the
    #         risk limit still caps it), stop = max(the last 3 bars' low, explosive_stop_vwap_frac x VWAP, the buy -
    #         explosive_stop_max_pct %), no Target 1 sale (a resting cap explosive_cap_pct over the buy) and out on
    #         explosive_trail_closes 5 minute closes in a row under the EMA9, the stop or the normal flatten. The stop
    #         order, the broken-setup cancel, max positions, the daily loss and the kill switch all stay. Ledger
    #         'runner_mode' (the qualifying reads, the levels, the gates skipped).
    #   'shadow': no order changes; 'runner_shadow' (the would-be entry, stop and exit plan) and 'runner_shadow_exit'
    #         when that exit would have fired (price, why, P&L at the would-be size) for the 20:00 review.
    #   'off': nothing. Paper default 'on'; live runs 'shadow' at most (live_rules / live_settings).
    # explosive_sessions: 'regular' and 'post' by default. Not 'pre': the 11/02-11/05 backtest from 04:00 added only
    # losers besides LABT (ZNB, ELPW, MERC), LABT's 08:30 entry was shaken out by the 09:00 -34 % flush, and before
    # the 09:35 run the list's levels come from yesterday's daily bar (see OSA_1105_FINDINGS.md, LABT section).
    # A fast 3x ETF (etf_policy's effective list) uses explosive_etf_min_gain_pct / explosive_etf_min_rvol (0 = the
    # stock thresholds): +50 % is rare for a 3x fund.
    # The bot toolkit (osa_sip/bots, design rule 11/05 "Think like a BOT"): SHADOW ONLY, never an order. 'shadow': each
    # regular-session pass reads var/osa_sip_run_cpp/level_map.json (bots/levels.py, nightly + 09:20), keeps the
    # map's tickers + SPY in the bar cache and logs 'bot_shadow' lines (the would-be resting buys at the mapped levels
    # minus the typical sweep, their fills, exits and trapped stops, with the event clock and the regime tag) and
    # 'bot_group_sync' lines. 'auto' (the default): 'shadow' for the production core's paper trader only (no
    # OSA_CORE_MAIN_DATA: not a dev core), 'off' for every dev core, dry run and live, so exactly one ledger logs
    # the lines. 'off': never. bot_size_usd: the would-be size of a shadow trade. Replay: python -m osa_sip.bots.replay.
    bot_toolkit: str = 'auto'
    bot_size_usd: float = 2000.0
    # The forecast cone's entry check (broker/cone_gate.py, docs/automation/osa_sip_cone.md "The trader hook"; personal
    # 11/09). cone_mode 'off' (the default and the kill switch): nothing reads the cone. 'shadow': a 'cone' ledger line
    # for every entry decision, nothing changes. 'on': an entry is skipped when the cone says Sell 1 is out of reach
    # (cone_skip_rule both: P(Sell 1 before the stop) under min(cone_skip_p_t1, the plan's break-even) AND the top of the
    # calibrated 10-90% band at cone_horizon_min under T1 with less upside than the stop distance); reduce (off while
    # cone_reduce_factor is 1): P(Sell 1 first) under cone_reduce_p_t1 = size x cone_reduce_factor. It never adds size,
    # moves a stop, a target or a limit, or makes an entry. A missing / stale / baseline cone, or a cone older than
    # cone_max_age_min or the current list, or the pick not in it = no effect.
    # Similar setups from the learning database (osa_sip/similar.py, docs/automation/osa_similar.md; design rule 11/12).
    # 'off' (the default): nothing reads it. 'log': one 'similar' ledger line per entry decision (n similar, win
    # rates of taken / refused setups, top labels), shown in the cockpit's feed, written again only when those change;
    # it never changes a decision. similar_days: the calendar days of nightly exports searched, loaded in a background
    # thread (no line until loaded; the decision only reads memory).
    # 'gate' (11/24, personal: the learning database as a SIP trading decision): the log line, and when similar_gate_min or
    # more of the nearest setups have a result, their win rate decides: similar_skip_win_rate or under refuses the entry,
    # similar_half_win_rate or under halves it (with the cone's cut the size never goes under half of what it was
    # before the cone). Loading (no answer yet) or too few results: no effect.
    similar_setups: str = 'off'
    similar_days: int = 5
    similar_gate_min: int = 5
    similar_skip_win_rate: float = 0.30
    similar_half_win_rate: float = 0.45
    # similar_boost_win_rate > 0 (11/24, personal: strong offense): a win rate at or over it takes similar_boost_factor
    # times the size, never past max_position_dollars for the entry (the risk checks already passed for the base size).
    similar_boost_win_rate: float = 0.65
    similar_boost_factor: float = 1.5
    cone_mode: str = 'off'
    cone_skip_rule: str = 'both'
    cone_skip_p_t1: float = 0.20
    cone_horizon_min: int = 30
    cone_reduce_p_t1: float = 0.0
    cone_reduce_factor: float = 1.0
    # Two-tier reduce (cone_reduce_low_*): P(Sell 1 first) under cone_reduce_low_p_t1 = size x cone_reduce_low_factor
    # (the smaller of the two tiers' factors wins; 0 / 1 = off). T1 tighten (cone_t1_band q75 | q80 | q90, 'off' the
    # default): when that calibrated band top at cone_t1_horizon_min is under the plan's Sell 1, Sell 1 moves down to
    # it, never under entry + cone_t1_min_r x risk, never up, the stop untouched. cone_band_above_t1_r > 0: a shadow
    # 'cone' line (action shadow_band_above_t1) when q90 sits that many R over Sell 1; no action. 0 = off.
    cone_reduce_low_p_t1: float = 0.0
    cone_reduce_low_factor: float = 1.0
    cone_t1_band: str = 'off'
    cone_t1_horizon_min: int = 30
    cone_t1_min_r: float = 0.25
    cone_band_above_t1_r: float = 0.0
    cone_max_age_min: float = 15.0
    # PROD 11/20: a pick whose cone origin bar is older than this many minutes = no cone (0 = no limit)
    cone_max_origin_age_min: float = 60.0
    cone_level_tolerance_pct: float = 2.0
    # The macro event rule (broker/macro_gate.py, python/osa_macro, docs/automation/osa_macro.md; the owner 11/10 "FOMC
    # and CPI needs to be accounted for volatility swings, especially at 8:30 on CPI days"). The calendar
    # $OSA_DATA/etc/macro_calendar.json (osa_macro.sh) gives the day's events in US Eastern time; macro_events_on picks
    # the ones that count ('true' / 'enabled': the calendar's enabled types, CPI and FOMC + press by default; or names
    # 'CPI,FOMC,PPI,NFP'). macro_mode 'off' (the default and the kill switch): nothing reads the calendar.
    # 'shadow': what it would block, cancel, resize or tighten goes to trading/<api>/<mode>/macro_shadow/<day>.jsonl,
    # the ledger and the orders unchanged. 'on': ledger lines macro_pause / macro_cancel / macro_size / macro_stop /
    # macro_surprise. Live runs 'shadow' at most. It may only block, cancel, shrink or tighten; never loosen a limit.
    #   blackout: no new entry from macro_no_entry_before_min before a group's first release to
    #             macro_no_entry_after_min after its last (FOMC: macro_fomc_no_entry_after_min after the 14:30 press
    #             conference); macro_cancel_working_buys cancels unfilled buys inside it
    #   size:     entries after the blackout x macro_size_factor for the rest of the event's session
    #             (macro_size_scope 'session'; 'day' = the rest of the day)
    #   stops:    macro_stop_mode for open positions from macro_stop_lead_min before the release to the blackout's
    #             end: 'hold' (nothing), 'tighten' (the stop to cost + resting_breakeven_pad_pct when the price is
    #             over it, else halfway from the stop to the price; never lowered), 'flatten_before' (sold before
    #             the release)
    #   reading:  the surprise step -2..+2 (+ = hot / hawkish; osa_macro.sh set / react): macro_step_extend_min
    #             more blackout on a +-2 reading; macro_step_lift (step names, e.g. 'in_line,neutral') ends the
    #             blackout macro_lift_after_min after the release instead; macro_step_size ('very_hot:0.5,...') a
    #             size factor by step for the rest of the day (the smaller factor wins); macro_rate_sensitive
    #             off | shadow | on: no long entry in a rate-sensitive name (Market_Cap under
    #             macro_rate_sensitive_max_cap, or in macro_rate_sensitive_tickers) on a hot / hawkish reading
    macro_mode: str = 'off'
    macro_events_on: str = 'true'
    macro_no_entry_before_min: float = 15.0
    macro_no_entry_after_min: float = 15.0
    macro_fomc_no_entry_after_min: float = 30.0
    macro_cancel_working_buys: bool = True
    macro_size_factor: float = 0.5
    macro_size_scope: str = 'session'
    macro_stop_mode: str = 'hold'
    macro_stop_lead_min: float = 5.0
    macro_step_extend_min: float = 15.0
    macro_step_lift: str = ''
    macro_lift_after_min: float = 5.0
    macro_step_size: str = 'very_hot:0.5,very_hawkish:0.5'
    macro_rate_sensitive: str = 'off'
    macro_rate_sensitive_max_cap: float = 2e9
    macro_rate_sensitive_tickers: list = field(default_factory=list)
    explosive_runner: str = 'on'
    explosive_sessions: list = field(default_factory=lambda: ['regular', 'post'])
    explosive_min_gain_pct: float = 50.0
    explosive_min_rvol: float = 5.0
    explosive_min_dollar_volume: float = 5_000_000.0
    explosive_min_hod_frac: float = 0.8
    # 11/05 11:25 (SOXL, ALAB, PLTR tagged VWAP after higher lows and were rejected on a deleveraging day): the last
    # runner_vwap_closes finished 5 minute closes all above the VWAP, and a fresh reclaim (a close back over the VWAP
    # within those bars) on rising volume (the reclaim bar's volume over the bar before) with runner_reclaim_volume_rising
    runner_vwap_closes: int = 2
    runner_reclaim_volume_rising: bool = True
    explosive_require_news: bool = False
    explosive_etf_min_gain_pct: float = 20.0
    explosive_etf_min_rvol: float = 3.0
    explosive_skip: list = field(default_factory=lambda: ['step2', 'vwap_ext', 'direction'])
    explosive_size_factor: float = 0.5
    explosive_entry_pad_pct: float = 0.5
    explosive_stop_max_pct: float = 15.0
    explosive_stop_vwap_frac: float = 0.98
    explosive_stop_mode: str = 'highest'    # 'highest' (the spec: the tightest of the three) | 'lowest' (the lower of
                                            # the 3 bar low and 0.98 x VWAP, floored at -explosive_stop_max_pct %)
    explosive_cap_pct: float = 100.0
    explosive_trail_closes: int = 2
    # explosive_trail_stop_r > 0: an explosive runner's stop also trails the high since the buy by this many risk
    # units (buy - its first stop), never lowered, like exit_trail's trail_stop_r (11/09 NWGL: +2.7R given back to
    # the -15 % stop in 12 minutes; the EMA9 rule needs 2 closed 5m bars). 0 = off (only the EMA9 rule + the stop).
    explosive_trail_stop_r: float = 0.0
    # The big gainer exit (P2): an entry up big_gainer_min_gain_pct % or more on the day (the bars, else the row's
    # Gainer_Change), or a qualified explosive runner in shadow, sells big_gainer_t1_frac of the position at Target 1,
    # keeps the list's stop on the rest (no move to cost) and trails it on explosive_trail_closes 5 minute closes under
    # the EMA9, with a resting cap explosive_cap_pct over the buy. Other entries keep their exits. 'off' | 'on'.
    big_gainer_exit: str = 'on'
    # The exit trail (funnel audit 11/06: the 20 traded winners closed after 10-20 min by fixed targets / time stops
    # for -$741, an EMA9 trail ~ +$10.9k). exit_trail 'on': once a position's high since the buy is trail_activate_r
    # x its risk (buy - the entry's stop) over the buy, or at once for a runner HOD entry (runner-tagged), the fixed
    # target, the split / Target 2 and the runner / candle time stop are off: the exits are re-placed as a cap
    # (explosive_cap_pct) + the stop, and it sells on trail_closes finished 5 minute closes in a row under the EMA9
    # (from the activation) or at the trailing stop (the high since the buy - trail_stop_r x the risk, never under
    # the stop it had; 0: none). 'partial': the same, but big_gainer_t1_frac of the position still rests at Target 1.
    # The initial stop stands until the activation; the flatten, the kill switch and the daily loss always stand.
    # China timing scalps, news book plays and explosive runners keep their own exits. Live: always 'off'.
    exit_trail: str = 'off'                 # 'off' | 'on' | 'partial'
    trail_activate_r: float = 0.5
    trail_closes: int = 2
    trail_stop_r: float = 1.0
    big_gainer_min_gain_pct: float = 20.0
    big_gainer_t1_frac: float = 0.3333
    # The 09:25-09:35 hole (P4, trader part): with open_bridge the pre-market entry window runs to 09:30 (not
    # pre_entry_end) and from 09:30 to entry_start the trader keeps trading today's Pre-market tab rows (picks and
    # gainer spots, carried by the regular session's rules) instead of nothing.
    open_bridge: bool = True
    # The 11/09 rules replay (golive_phase2 rules_1109): three entry gates, all off by default (the behaviour before).
    # regular_entry_not_before 'HH:MM': no new regular-session entry from 09:30 until then (the open_bridge rows
    # too), except the entry types in regular_entry_not_before_exempt (a comma list of entry types, '' = none).
    # 09:30 = off. (11/09: EDSA 09:32 / VSA 09:36 / AEHL 09:37 lost -305 together.)
    regular_entry_not_before: str = '09:30'
    regular_entry_not_before_exempt: str = ''
    # big_day_gain_pct > 0: a buy whose day high (from 04:00) is more than this % over the previous close
    # (split-adjusted daily close first, then the bars) is refused unless the last price is big_day_gain_pullback_pct
    # or more under the day high, or (big_day_gain_vwap_ok) under the day's VWAP. 0 = off. (11/09 NWGL +112%.)
    big_day_gain_pct: float = 0.0
    big_day_gain_pullback_pct: float = 20.0
    big_day_gain_vwap_ok: bool = False
    # entry_types_off: a comma list of entry types (trader.ENTRY_TYPES) that take no new entries ('' = none).
    entry_types_off: str = ''
    # The book rules (11/23, claude_code_docs OSA_BOOK_PROFITABILITY_REVIEW_20261123): four entry gates, all off by
    # default (the behaviour before). They check every buy that reaches the rules gates (the list and the news book).
    # max_stop_pct > 0: refuse a buy whose stop is more than this % under the average buy of its orders (the day trading
    # books' tight structural stops: 25 paper trades with stops 6-17% away lost $6,590 of the $6,924 lost 10/26-11/23).
    max_stop_pct: float = 0.0
    # min_entry_reward_risk > 0: refuse a buy whose (Target 1 - average buy) / (average buy - stop) is under this, on the
    # stop and the buys actually placed (the books' 2:1 minimum).
    min_entry_reward_risk: float = 0.0
    # max_losses_per_day > 0: no new entry once this many of today's positions closed at a loss (the QuickStart guide's
    # max losses per session).
    max_losses_per_day: int = 0
    # no_reentry_after_stop: no new entry in a ticker whose position closed at a loss today (no revenge trades).
    no_reentry_after_stop: bool = False
    # Regime overlays (11/23): {"<state>": {setting: value, ...}} laid over this file's settings while the market is in
    # that state (market_regime.trend_state: bull / pullback / correction / bear), every load, no restart. Keys a
    # state leaves out keep the file's value. {} = off. regime_state is the state the overlay was taken for ('' = none).
    regime_overlays: dict = field(default_factory=dict)
    regime_state: str = ''
    # max_positions_per_theme > 0 (11/11, the 11/02 crash-sync day): a buy of a new position is refused while this
    # many positions of its theme are open or working. Theme (Trader._theme_of): china_small_cap, fund (an ETF), else
    # the Finviz / list row sector; unknown never refused. 0 = off (the behaviour before). Proposed: 2.
    max_positions_per_theme: int = 0
    # Entry discipline (design rule 11/12, NSPR -$207: an after-hours sub-$1 toxic name bought at the VWAP on the first touch
    # down; broker/entry_discipline.py). 'off' (default): nothing. 'shadow': a discipline_shadow ledger line per entry
    # {rule, would, reasons, numbers}, the decision never changes. 'on': the would-refuse reasons refuse the buy.
    # R1 ext_toxic (pre-market / after hours): price under entry_ext_max_price, market cap under entry_ext_min_cap,
    # toxicity >= entry_ext_max_toxicity, or the session $ volume before the latest news / spike under
    # entry_ext_prenews_dollars (0 = no volume part). R2 vwap discipline: a buy at / over the VWAP (within
    # entry_vwap_band_pct) needs entry_vwap_hold_bars at the VWAP then a break, a flush and reclaim, or an ABCD C;
    # over entry_vwap_max_ext_pct is a chase (0 = no chase check); under the VWAP it needs a higher low. The chase and
    # the no-higher-low checks are rules of their own (entry_vwap_chase / entry_vwap_no_reclaim: off | shadow | on);
    # in 'on' only R1 and the VWAP core refuse unless those are 'on' too.
    # Live: shadow at most.
    entry_discipline: str = 'off'           # 'off' | 'shadow' | 'on'
    entry_ext_max_price: float = 1.0
    entry_ext_min_cap: float = 50e6
    entry_ext_max_toxicity: float = 50.0
    entry_ext_prenews_dollars: float = 250000.0
    entry_vwap_band_pct: float = 0.5
    entry_vwap_hold_bars: int = 3
    entry_vwap_min_bars: int = 5
    entry_vwap_max_ext_pct: float = 3.0
    entry_vwap_pattern_bars: int = 15      # R2 core: the hold-break / reclaim / ABCD C completed this recently
    entry_vwap_chase: str = 'shadow'        # 'off' | 'shadow' | 'on': on refuses a chase in entry_discipline 'on'
    entry_vwap_no_reclaim: str = 'shadow'   # 'off' | 'shadow' | 'on': the same for a buy under the VWAP, no higher low
    # The price tier (design rule 11/05: "for the junk on the pre-market keep that to 10 dollars or less"; "Anything over
    # that needs to be a premium stock"): in the sessions of price_tier_sessions ('all' default, design rule 11/05 | 'pre'), a buy over
    # price_tier_max dollars is refused ("price tier: over $10, not premium") unless the ticker is a premium-tier name
    # (the row's Premium_Slot, or var/osa_sip_run_cpp/premium_effective.json) or a fast 3x ETF. 0 = off.
    price_tier_max: float = 10.0
    price_tier_sessions: str = 'all'
    # design rule 11/05 option 1: a row holding one of these list spots (Gainer_Slot, News_Slot, Etf_Slot, Pick_Slot) is
    # exempt from the price tier, like premium names and 3x ETFs. Comma list of gainer, news, etf, pick ('' = none).
    # gainer_screen: a row whose origin is the gainers screen or the news / hot path (Source, Gainer_Change,
    # News_Hot_Rating), in every session - after 9:30 there are no gainer spots (AEHL / OMH / LYEL were cut there).
    price_tier_exempt: str = 'gainer,news,etf,pick,gainer_screen'
    # The align bypass (11/05: the step 2 trend alignment refused or cancelled LABT, AEHL, SOXS, LABD, MGNI, ADMA, XERS,
    # ZNB, DNUT): a row holding an ETF / gainer / news / pick spot or from the gainers screen / news path (the price
    # tier's detection, price_tier_exempt) has the step 2 score taken without its align component - at entry, at the
    # place-time check and in the resting re-check - when its last runner_vwap_closes 5 minute closes are above VWAP
    # (a fresh reclaim on rising volume). The stop, the broken-setup cancel, max positions, the daily loss and the
    # kill switch stay. 'shadow': an align_bypass ledger line only; 'on'; 'off' (default: the 11/07 and 11/09 replays
    # of 'on' lost more than today's rules, and shadow loads bars for every refused spot row). Live: shadow at most.
    align_bypass: str = 'off'
    # Tier sizing (design rule 11/05: "Day traders look under 10 dollars for the 1000 share buys"; paper only, live keeps
    # its limits): 'on' sizes a buy at or under price_tier_max in shares - tier_shares (the first runner_ladder_shares
    # step when that ladder is set) - capped by the position limit, the risk to the stop and runner_max_volume_pct of
    # the session volume; over the tier (premium names) the risk to the stop sizes it as before. 'off': dollar sizing.
    tier_sizing: str = 'off'
    tier_shares: int = 1000
    # Session low bounce (P6, design rule 11/05: "Buy at the session lows and sell at the 4 or 5 dollar bounce";
    # broker/low_bounce.py): premium-tier names down on the day, bought on the first higher low after the session-low
    # flush (regular session), target low_bounce_target_usd, stop low_bounce_stop_usd, a low_bounce_time_stop_min time
    # stop, sized by the risk to that stop (capped by max_position_dollars), at most low_bounce_max_tries a name a day,
    # none in the last low_bounce_no_entry_min minutes before the flatten. Steps 2 / vwap_ext do not apply (mean
    # reversion). 'on' | 'shadow' (a low_bounce ledger line, no order) | 'off'. Live: shadow at most.
    # The 11/02-11/05 1 minute study ("think like a BOT": 14 entry families x 4 stops x 3 targets x 2 time stops on 13
    # premium / 3x names) found no variant positive across the four days; paper therefore defaults to 'shadow' until
    # the owner OKs the numbers. low_bounce_target 'usd' | 'vwap' (the RTH VWAP at the entry minus
    # low_bounce_vwap_offset_cents: the bots "bought the dip and sold at VWAP").
    low_bounce: str = 'shadow'
    low_bounce_target: str = 'usd'
    low_bounce_vwap_offset_cents: float = 5.0
    low_bounce_target_usd: float = 5.0
    low_bounce_stop_usd: float = 3.0
    low_bounce_time_stop_min: float = 60.0
    low_bounce_max_tries: int = 2
    low_bounce_no_entry_min: float = 30.0
    low_bounce_entry_pad_pct: float = 0.05
    # The fast 3x ETFs of etf_policy's effective list (and the allowlist) are not held to news_only_sessions: an ETF has
    # no news of its own, its catalyst is the sector move (design rule 11/05 SOXS +36 % refused at 04:03 for no news). The
    # news gate against bad news still applies.
    etf_news_only_exempt: bool = True
    # The order book narrative (broker/depth.py narrative; paper / virtual, never live): each entry line and each
    # exit fill line gets 'book_narrative', categorical buckets of the Webull book at that moment (spread, imbalance,
    # depth vs our size, walls, large orders, spoofs). Never a price, size, level or count: Webull Level 2 is
    # non-display data. Off until Webull confirms the narrative is within the Level 2 terms.
    book_narrative: bool = False
    pattern_fill_size_factor: float = 0.5
    # 'edge' (edge_patterns.json 'use'): only use=entry patterns move the buy score; a use=exit pattern (bearish,
    # e.g. a pre-market / after-hours reversal candle) on a held position's last 1 minute bars acts by pattern_exit:
    # 'tighten' raises its stop to the last closed bar's low (sold at once when the price is already there), 'exit'
    # sells it, 'off' only records it. Never a short.
    pattern_exit: str = 'off'               # 'off' (record only) | 'tighten' | 'exit' (11/02 replay of 25 paper trips:
                                            # tighten -$363 vs the rules as they are; next-open exit +$484, one trade)
    # Toxicity (osa_sip/toxicity.py, 0-100 from the list fields and the news words): toxicity_day_only (paper) makes a
    # stock at or over toxicity_threshold a day trade only - the night trader never buys it (day positions are
    # flattened at flatten_at / ext_flatten_at as always). Live keeps it off.
    toxicity_day_only: bool = False
    toxicity_threshold: float = 60.0
    # toxicity_mode (design rule 11/05: "The toxic rule is for holding more than one day ... Not for trading decisions";
    # "toxic need to used the decision to sell for a loss at the market close or after hours"):
    #   'info' (default): toxicity (the score, the hard flags: atm / dilution, late filing, delisting, distressed_*,
    #          distressed_post_spike_lock, china_small_cap, session_only, toxicity_no_buy, toxicity_day_only) never
    #          refuses an entry, cuts a size, blocks an add or changes an intraday exit. Each would-be refusal is a
    #          'toxicity_shadow' ledger line (reason 'toxicity flag: ...', flags, step) for the 20:00 review. Its one
    #          decision: at the session-end decision (regular phase from 15:50 when extended_hours carries positions
    #          into after hours; after hours at the 19:55 flatten) a flagged position at a loss is sold
    #          ('toxic_loss_exit'), never carried; a flagged position in profit follows the normal exits.
    #   'gate': the old behavior (each setting below refuses / sizes / sells as documented).
    toxicity_mode: str = 'info'
    # Hard toxicity flags (osa_sip/tox_flags.py, paper / virtual only): a late annual / quarterly filing, a share
    # capital increase or reverse split, an ATM program or a fresh S-3 / F-3 shelf (news database, a fresh per-ticker
    # EDGAR + headline pull right before the order) - each alone +60 on the score and a no-buy on every path, day
    # trades included; no source answering in 2 s: a sub-$1 or non-US stock is not bought. Live keeps it off.
    toxicity_hard_flags: bool = False
    # with toxicity_hard_flags: the score (with the fundamentals the pre-buy check adds: market cap, 52 week high, EPS,
    # a reverse split) at or over toxicity_threshold is a no-buy too, not only a day trade
    toxicity_no_buy: bool = False
    # the weights (points of 100) of the toxicity inputs added 11/02 (toxicity.DEFAULT_POINTS; tox_flags.py): market
    # cap under $5M, price under 5 % of the 52 week high, negative EPS under $1, EPS negative and larger than the price,
    # a reverse split in 12 months (or 'likely' from the 52 week high), no news / EDGAR source answering for a sub-$1 or
    # non-US stock, and each hard flag (late annual report, share capital increase, ATM, shelf)
    tox_points_cap_5m: float = 10.0
    tox_points_high52: float = 10.0
    tox_points_neg_eps: float = 10.0
    tox_points_eps_over_price: float = 30.0
    tox_points_reverse_split: float = 15.0
    tox_points_split_likely: float = 10.0
    tox_points_unknown: float = 60.0
    tox_points_hard_flag: float = 60.0
    # China small caps (toxicity.china_small_cap: China / Hong Kong / Macau by Country or the EDGAR address, Cayman /
    # BVI holding companies included, market cap under $300M; design rule 11/02 "Chinese stocks mostly all toxic garbage"):
    # +tox_points_china_small_cap on the score always (with toxicity_hard_flags); china_small_cap_no_long: a hard
    # no-long in step 1 of the pre-buy check (hard flag 'china_small_cap'); off: session only at half size, never a
    # night buy, sold before the session ends. Paper / virtual only; positive EPS never lowers it.
    tox_points_china_small_cap: float = 40.0
    china_small_cap_no_long: bool = False
    list_runner_pre: str = 'hod_break'      # 'hod_break' | '' (the list's own dip level, as before)
    # The pre-market runner VWAP hold (11/10, JDZG 11/09: listed +121 %, every pre-market cycle refused "no break of
    # the session high"): list_runner_pre_vwap on, a pre-market list runner up list_runner_vwap_min_gain_pct or more
    # whose session high is not broken may still be bought on a pullback that holds the session VWAP (runner.vwap_hold:
    # turnover list_runner_vwap_min_dollar_volume, a low within list_runner_vwap_band_pct of the VWAP in the last
    # list_runner_vwap_test_bars bars, a green close over it, list_runner_vwap_no_chase_pct under the high), with the
    # runner HOD exits and the stop list_runner_vwap_stop_pct under the VWAP / pullback low. list_runner_vwap_news_exempt:
    # such an entry does not need fresh explode / up_lot news in a news_only_sessions session (fresh down news still
    # refuses it). Off = the old rule.
    # 'shadow' (11/10): the same detection, nothing placed and the old refusal kept; each would-be entry is a line
    # in trading/<api>/<mode>/pre_vwap_shadow/<day>.jsonl (broker/pre_vwap_shadow.py; its report replays them).
    # The old bool still reads: false = 'off', true = 'on'. Live: always 'off' (live_settings / live_rules).
    list_runner_pre_vwap: str = 'off'       # 'off' | 'shadow' | 'on'
    list_runner_vwap_min_gain_pct: float = 20.0
    list_runner_vwap_min_dollar_volume: float = 500000.0
    list_runner_vwap_band_pct: float = 1.0
    list_runner_vwap_test_bars: int = 3
    list_runner_vwap_no_chase_pct: float = 5.0
    list_runner_vwap_stop_pct: float = 1.0
    list_runner_vwap_news_exempt: bool = True
    list_runner_stop_mult: float = 1.5
    list_runner_regular_until: str = '10:30'
    # The confirmation entry (11/24, personal: entries at the right points). confirm_entry 'on': in the regular session,
    # from regular_entry_not_before to confirm_until, a plain list row whose price ran confirm_min_run_pct+ over its
    # Buy_Start (the pullback limit will not fill) is bought on the break of a pullback bar's high, closed over it,
    # over the VWAP, on at least average volume (runner.pullback_break): a marketable buy, the stop under the pullback
    # low, Target 1 at least confirm_target_r risk away. 'off' (the default): the list's own levels only.
    confirm_entry: str = 'off'
    confirm_min_run_pct: float = 1.0
    confirm_target_r: float = 2.0
    confirm_until: str = '15:00'
    # Leveraged sector ETFs (broker/leveraged.py, 11/24): leveraged_mode 'on' reads the ETF's holdings before an entry
    # (leveraged_min_breadth of the members with bars on the ETF's side of their previous close and VWAP, at least
    # leveraged_min_members read) and moves its stop to leveraged_catastrophe_pct under the buy (a small size, no stop
    # where the noise reaches). 'off' (the default): traded as any list row.
    # Trap rules (11/24, personal: bull and bear traps). hod_break_volume 'on': a high-of-day break also needs at least the
    # session's average bar volume. short_trap 'on' (the short side): a short list row whose session high break failed
    # (the next bar closed back under it) is shorted at once, the cover stop over the spike high, Cover Target 1
    # short_trap_target_r risks under the entry (runner.failed_breakout / trap_short_levels). 'off': as before.
    hod_break_volume: str = 'off'
    short_trap: str = 'off'
    short_trap_target_r: float = 2.0
    leveraged_mode: str = 'off'
    leveraged_catastrophe_pct: float = 15.0
    leveraged_min_breadth: float = 0.6
    leveraged_min_members: int = 5
    # News (python/osa_news; the SIP list's news hot picks: News_Hot_Rating explode / up_lot, and the runner
    # detector's rows): news_size_factor x the position limits for explode / up_lot buys; news_outside_trade_counts:
    # news buys do not count toward max_trades_per_day (they still count toward the daily loss, the kill switch,
    # the exposure, the open positions, the orders and the settled cash, and keep their stops); news_min_score: a
    # news pick's score floor (instead of min_day_trade_score / ext_min_session_score); news_only: trade nothing
    # else (the news_trader core). Live: factor 1 and counted (live_settings / live_rules).
    news_size_factor: float = 2.0
    # Hot picks (osa_sip/picks.py: manual entries and the Finviz feed; Pick_* columns of the list rows): a pick's entry is
    # sized by its own size factor (0.1-1 smaller; above 1 never more than pick_size_factor_max x the limits, default 1:
    # no pick is sized up until this is raised); pick_min_score: a pick's score floor instead of min_day_trade_score /
    # ext_min_session_score (0: its list spot - the technical gate - is enough)
    pick_size_factor_max: float = 1.0
    pick_min_score: float = 0.0
    news_outside_trade_counts: bool = True
    news_min_score: float = 35.0
    news_only: bool = False
    # The news gate (broker/news_gate.py), before every entry, long and short: no long on fresh down_lot / dumped
    # news, no short on fresh explode / up_lot news (published in the last news_gate_hours). news_only_sessions:
    # the sessions (pre, regular, post) in which only fresh-news entries are made (longs on up news, shorts on
    # down news); [] = none.
    # The news book (broker/news_book.py; paper and virtual, live has none): news plays trade under their own limits,
    # daily loss and kill switch (KILL_NEWS_<mode>), not the regular ones; settled cash and the account-wide
    # emergency floor are shared
    news_book: bool = True
    news_max_position_dollars: float = 10000.0
    news_max_risk_per_trade: float = 1000.0
    news_max_total_exposure: float = 50000.0
    news_max_open_positions: int = 10
    news_max_orders_per_day: int = 200
    news_max_trades_per_day: int = 0        # 0: no cap on news tickers a day
    news_max_daily_loss: float = 2500.0
    # News slots (broker/news_slots.py; paper and virtual, live has none): extra positions on top of
    # max_open_positions for a regular pick the full book would refuse, when its news is up and the volume is
    # building (the last window's volume over the usual for that time of day), under news_slot_max_price; a float
    # of news_slot_low_float or more needs twice the volume
    # The ETF guard's fail closed (etf_policy.trader_exclusion, 11/05 BEZ): a ticker with no name from the row, the
    # Finviz profile table or the nightly name cache (asset_names.py) is refused, 'unclassified: no name for the
    # ETF check' (the hot list's slot / news play / candle / pick rows carry no Company; list rows always do).
    # On in every mode's loaded settings (load_for_mode: paper, virtual, dry_run, live) unless the settings file sets
    # it; a bare TradeSettings() (unit tests, tools) has it off
    etf_unnamed_refuse: bool = False
    news_slots: int = 2
    news_slot_min_volume_ratio: float = 5.0
    news_slot_window_min: int = 5
    news_slot_max_price: float = 20.0
    news_slot_low_float: float = 20e6
    news_slot_large_min_dollars: float = 0.0    # SIP review 12/07 rank 16: a news play over news_slot_max_price may take
                                            # a slot when its usual window dollar volume is at least this (0: off)
    news_slot_surge_max_price: float = 5.0  # a slot without news: a pure volume surge, under this price ...
    news_slot_surge_max_float: float = 20e6 # ... and this float (known)
    news_unlimited_trades: bool = False     # news plays may be bought again after a sell-out (a pullback, a reopen)
    news_max_reentries: int = 5             # round trips a news ticker a day with news_unlimited_trades (0: no cap)
    news_stop_atr: float = 3.0              # news stops (broker/news_stop.py): this many 5 minute ATRs under the cost
    news_stop_min_pct: float = 2.0          # ... at least this far under the cost
    news_stop_max_pct: float = 25.0         # ... at most this far
    news_stop_plan_floor: bool = True       # SIP review 12/07 rank 2 (stops only tighten): the news stop is never under
                                            # the plan's Stop_Exit (11/02 WETO: plan stop 0.9554, news stop 0.7425
                                            # 25% under the cost, -4R)
    news_resting_stop: bool = True          # 9:30-16:00 a news book position's watched stop also rests at the broker
                                            # (a target + STOP_LOSS pair, raised with the stop; 11/02 WETO had none)
    news_list_limits: bool = True           # a news play at most max_position_dollars (the list's), and under $1 at
                                            # most max_risk_per_trade at the widest news stop (news_stop_max_pct)
    news_trail_from_atr: float = 2.0        # the stop trails the high once it is this many ATRs over the cost
    news_trail_atr: float = 3.0             # ... this many ATRs under the high (never over VWAP)
    news_target_cap_pct: float = 100.0      # the resting limit sell over the cost (the stop sells a runner first)
    account_floor_pct: float = 10.0         # the whole day's P&L at -this % of the starting cash trips both books
                                            # and flattens everything; 0 = off (live: off, it has its own limits)
    news_min_price: float = 0.01            # news picks and runners: the lowest price (other picks keep min_price;
                                            # live keeps $1.00 or min_price, whichever is higher)
    news_gate: bool = True                  # live too (design rule 2026-10-31): the one news rule live has, blocking only
    gate_shadow: list = field(default_factory=list)   # personal 12/07: refusal prefixes that only log (gate_shadow)
    news_entry_rr_target: str = 't2'        # SIP review 12/07 rank 14: a news play's reward:risk to Target 2 (t1: Target 1)
    news_gate_hours: float = 6.0
    news_only_sessions: list = field(default_factory=list)
    # Overnight news trading (broker/night.py): Webull's NIGHT session 20:00-04:00 ET, Sunday to Thursday nights,
    # paper only (live: off). News hot items only, on their own night ledger, under the news book's limits and kill
    # switch; quote-watched stops; everything sold from news_night_flatten (03:40).
    news_overnight: bool = False
    news_night_size_factor: float = 0.5     # x news_max_position_dollars a night buy
    news_night_max_positions: int = 3
    news_night_max_age_min: float = 60.0    # news published at most this long ago
    news_night_entry_pad_pct: float = 1.0   # the buy limit over the quote
    news_night_entry_ttl_min: float = 10.0  # an unfilled buy is cancelled after this
    news_night_stop_pct: float = 8.0        # the watched stop under the cost
    news_night_trail_from_pct: float = 10.0 # the stop trails the highest quote once it is this far over the cost
    news_night_trail_pct: float = 8.0       # ... this far under it
    news_night_stop_confirm: int = 2        # passes in a row (a minute apart) at or under the stop before it sells
    # Night prices: a Webull quote whose trade is older than night_quote_max_age_min is stale (Webull's snapshot keeps
    # the after-hours price all night); then Alpaca's overnight feed (night_quote_feed, '' = off) gives the price. A
    # ticker with no fresh price: no entry, no stop decision, no P&L mark; the flatten still sells at the last price.
    night_quote_max_age_min: float = 15.0
    night_quote_feed: str = 'boats'
    # The night take-profit: a resting LIMIT (session NIGHT) at the overnight list's Sell_Target_1 for the ticker
    # (night_take_profit_from_list) when it is over the cost, else night_take_profit_pct over the cost
    night_take_profit_pct: float = 3.0
    night_take_profit_from_list: bool = True
    news_night_last_entry: str = '03:00'
    news_night_flatten: str = '03:40'
    news_night_max_loss: float = 1000.0     # the night's news P&L at -this trips the news kill switch and sells
    news_night_reject_trip: int = 5         # refused night orders in a night that trip the news kill switch
    night_min_settled_cash: float = 0.0     # a night buy needs settled cash of at least this + its cost (personal
                                            # 2026-11-01: the broker wants settled cash for overnight buys);
                                            # 0 = not set (no check)
    # Live overnight trading (design rule 2026-11-01: an OPTION, off): the night trader runs --mode live only when
    # the broker's live switch is on AND live_night is true (live_night_refusal). Webull overnight-eligible stocks,
    # settled cash only, limit orders, the watched stop, the kill switches, max orders and skip_account_held.
    live_night: bool = False
    live_night_size_factor: float = 0.5     # x the live position size a night buy
    live_night_max_positions: int = 1
    live_night_exit: str = 'flatten_by_0355'   # flatten_by_0355: sold from news_night_flatten (03:40), out by
                                               # ~03:55; carry: selling starts at 03:59 in the overnight session and
                                               # continues from 4:00 through the pre-market and the regular session
    # The broker API the SIP trader trades through (broker/apis/): webull is the first and, for now, the only one
    api: str = 'webull'

    def live_settings(self) -> 'TradeSettings':
        """The settings live mode runs with: the live_* limits and goal, $live_position_dollars in every
        session (no extended-hours size cut) and positions by market conditions and capital."""
        return dataclasses.replace(
            self, max_position_dollars=self.live_position_dollars, ext_size_factor=1.0,
            max_open_positions=self.live_max_positions, position_slots_max=self.live_max_positions,
            dynamic_positions=True, max_risk_per_trade=self.live_max_risk_per_trade,
            max_daily_loss=self.live_max_daily_loss, max_orders_per_day=self.live_max_orders_per_day,
            goal_period=self.live_goal_period, goal_amount=self.live_goal_amount,
            max_total_exposure=min(self.max_total_exposure, self.live_position_dollars * self.live_max_positions),
            skip_account_held=True, news_size_factor=1.0, news_outside_trade_counts=False, runner_ladder_shares=[],
            news_min_price=max(1.0, self.min_price), news_book=False, news_unlimited_trades=False,
            account_floor_pct=0.0, news_only_sessions=[], news_only=False, news_slots=0, list_runner_min_gain_pct=0.0,
            list_runner_pre_vwap='off',
            pattern_mode='off', toxicity_day_only=False, toxicity_hard_flags=False, toxicity_no_buy=False,
            candle_mode=False, bar_cache_mode='off', china_timing_mode=False, china_timing_short=False, personal_quota=False,
            explosive_runner='off' if self.explosive_runner == 'off' else 'shadow', big_gainer_exit='off',
            align_bypass='off' if self.align_bypass == 'off' else 'shadow',
            entry_discipline='off' if self.entry_discipline == 'off' else 'shadow',
            tier_sizing='off', exit_trail='off', low_bounce='off' if self.low_bounce == 'off' else 'shadow',
            macro_mode='off' if self.macro_mode == 'off' else 'shadow', macro_rate_sensitive='off',
            open_bridge=False, carry_adopt=False, **self._live_night())   # live: the carry alarm only

    def _live_night(self) -> dict:
        """Live's overnight settings: off unless live_night (and the live switch on, checked by live_night_refusal)."""
        return dict(news_overnight=bool(self.live_night), news_night_size_factor=self.live_night_size_factor,
                    news_night_max_positions=self.live_night_max_positions,
                    news_night_flatten='03:59' if self.live_night_exit == 'carry' else self.news_night_flatten)

    def for_mode(self, mode: str) -> 'TradeSettings':
        return self.live_settings() if mode == 'live' else self

    def live_rules(self) -> 'TradeSettings':
        """Live mode from its own file (trade_settings_live.json): the file's plain limits and goal as they
        are, with live's fixed rules - full size in every session (no extended-hours cut) and positions by
        market conditions and capital, never more exposure than max_open_positions full positions, and never
        a buy of a ticker the account holds outside the trader (the owner's own positions)."""
        return dataclasses.replace(
            self, ext_size_factor=1.0, dynamic_positions=True, position_slots_max=self.max_open_positions,
            max_total_exposure=min(self.max_total_exposure, self.max_position_dollars * self.max_open_positions),
            skip_account_held=True, news_size_factor=1.0, news_outside_trade_counts=False, runner_ladder_shares=[],
            news_min_price=max(1.0, self.min_price), news_book=False, news_unlimited_trades=False,
            account_floor_pct=0.0, news_only_sessions=[], news_only=False, news_slots=0, list_runner_min_gain_pct=0.0,
            list_runner_pre_vwap='off',
            pattern_mode='off', toxicity_day_only=False, toxicity_hard_flags=False, toxicity_no_buy=False,
            candle_mode=False, bar_cache_mode='off', china_timing_mode=False, china_timing_short=False, personal_quota=False,
            explosive_runner='off' if self.explosive_runner == 'off' else 'shadow', big_gainer_exit='off',
            align_bypass='off' if self.align_bypass == 'off' else 'shadow',
            entry_discipline='off' if self.entry_discipline == 'off' else 'shadow',
            tier_sizing='off', exit_trail='off', low_bounce='off' if self.low_bounce == 'off' else 'shadow',
            macro_mode='off' if self.macro_mode == 'off' else 'shadow', macro_rate_sensitive='off',
            open_bridge=False, carry_adopt=False, **self._live_night())   # live: the carry alarm only

    @classmethod
    def load_for_mode(cls, paths: 'TradePaths', mode: str, path: Path | None = None) -> 'TradeSettings':
        """The settings a mode runs with. An explicit path, or no file of the mode's own: the shared
        trade_settings.json as before (live replaces its limits and goal with the live_* settings). With
        the mode's own file (trade_settings_paper.json for paper and dry_run, trade_settings_live.json for
        live) only that file counts, with plain setting names."""
        strict = mode == 'live'         # live refuses an unknown key; the other modes warn and ignore it
        if path is None and paths.mode_settings_file(mode).exists():
            src = paths.mode_settings_file(mode)
            own = cls.load(src, own_file=True, strict=strict, data_dir=paths.data_dir)
            out = own.live_rules() if mode == 'live' else own
        else:
            src = path or paths.settings_file
            out = cls.load(src, strict=strict, data_dir=paths.data_dir).for_mode(mode)
        if 'etf_unnamed_refuse' not in _file_keys(src):     # the ETF guard fails closed by default (11/05 BEZ)
            out = dataclasses.replace(out, etf_unnamed_refuse=True)
        return out

    @classmethod
    def load(cls, path: Path | None, own_file: bool = False, strict: bool = False, data_dir=None) -> 'TradeSettings':
        """Defaults, overridden by the JSON file when it exists. Secret-like keys are refused, and in a mode's
        own file the live_* settings too (it sets the plain ones). An unknown key is a WARNING and ignored
        (11/03: a key from a newer version, or a typo, never stops a cycle), or refused with strict (live)."""
        if path is None or not Path(path).exists():
            return cls()
        try:
            data = json.loads(Path(path).read_text())
        except (OSError, ValueError) as error:
            raise TradeConfigError(f"cannot read {path}: {error}") from error
        if not isinstance(data, dict):
            raise TradeConfigError(f"{path} must hold a JSON object")
        secret = [k for k in data if _SECRET_KEY.search(k)]
        if secret:
            raise TradeConfigError(f"{path} must not hold credentials ({', '.join(secret)}); "
                                   "use the environment variables instead")
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown and strict:
            raise TradeConfigError(f"unknown settings in {path}: {', '.join(unknown)}")
        if unknown:
            import logging
            logging.getLogger('osa_sip.broker').warning("unknown settings in %s ignored: %s", path, ', '.join(unknown))
            data = {k: v for k, v in data.items() if k not in unknown}
        shared_only = sorted(k for k in data if k.startswith('live_') and not k.startswith('live_night'))
        if own_file and shared_only:
            raise TradeConfigError(f"{path} is one account's own file: set the plain settings "
                                   f"(max_position_dollars, goal_amount, ...) instead of {', '.join(shared_only)}")
        data = _regime_overlay(data, known, path, data_dir)
        out = cls(**data)
        from .apis import API_NAMES
        if out.api not in API_NAMES:
            raise TradeConfigError(f"{path}: api {out.api!r} is not a SIP trader broker API ({', '.join(API_NAMES)})")
        out.symbol_denylist = [str(s).strip().upper() for s in out.symbol_denylist]
        out.news_only_sessions = [str(x).strip().lower() for x in out.news_only_sessions
                                  if str(x).strip().lower() in ('pre', 'regular', 'post')]
        out.virtual_hard_to_borrow = [str(s).strip().upper() for s in out.virtual_hard_to_borrow]
        if out.live_night_exit not in ('flatten_by_0355', 'carry'):
            raise TradeConfigError(f"{path}: live_night_exit must be flatten_by_0355 or carry")
        if not isinstance(out.night_min_settled_cash, (int, float)) or isinstance(out.night_min_settled_cash, bool) \
                or out.night_min_settled_cash < 0:
            raise TradeConfigError(f"{path}: night_min_settled_cash must be a number of dollars, 0 or more")
        if out.pre_buy_mode not in ('vetoes', 'score'):
            raise TradeConfigError(f"{path}: pre_buy_mode must be vetoes or score")
        if out.resting_recheck_mode not in ('any', 'hard'):
            raise TradeConfigError(f"{path}: resting_recheck_mode must be any or hard")
        if not isinstance(out.regular_entry_ttl_away_pct, (int, float)) or isinstance(out.regular_entry_ttl_away_pct, bool) \
                or out.regular_entry_ttl_away_pct < 0:
            raise TradeConfigError(f"{path}: regular_entry_ttl_away_pct must be a percent, 0 or more")
        if not isinstance(out.regular_entry_ttl_hard_min, int) or isinstance(out.regular_entry_ttl_hard_min, bool) \
                or out.regular_entry_ttl_hard_min < 0:
            raise TradeConfigError(f"{path}: regular_entry_ttl_hard_min must be whole minutes, 0 or more")
        if out.vwap_ext_block_mode not in ('block', 'half'):
            raise TradeConfigError(f"{path}: vwap_ext_block_mode must be block or half")
        if out.bot_toolkit not in ('off', 'auto', 'shadow'):
            raise TradeConfigError(f"{path}: bot_toolkit must be off, auto or shadow")
        if out.similar_setups not in ('off', 'log', 'gate'):
            raise TradeConfigError(f"{path}: similar_setups must be off, log or gate")
        if not isinstance(out.similar_gate_min, int) or isinstance(out.similar_gate_min, bool) or not 1 <= out.similar_gate_min <= 50:
            raise TradeConfigError(f"{path}: similar_gate_min must be a whole number, 1 to 50")
        for name in ('similar_skip_win_rate', 'similar_half_win_rate', 'similar_boost_win_rate'):
            v = getattr(out, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1:
                raise TradeConfigError(f"{path}: {name} must be a number from 0 to 1")
        if not isinstance(out.similar_boost_factor, (int, float)) or isinstance(out.similar_boost_factor, bool) or \
                not 1 <= out.similar_boost_factor <= 3:
            raise TradeConfigError(f"{path}: similar_boost_factor must be a number from 1 to 3")
        if not isinstance(out.similar_days, int) or isinstance(out.similar_days, bool) or not 1 <= out.similar_days <= 60:
            raise TradeConfigError(f"{path}: similar_days must be whole days, 1 to 60")
        from .cone_gate import validate as _cone_validate
        why = _cone_validate(out, f"{path}: ")
        if why:
            raise TradeConfigError(why)
        if not isinstance(out.list_runner_pre_vwap, bool) and \
                str(out.list_runner_pre_vwap).strip().lower() not in PRE_VWAP_MODES:
            raise TradeConfigError(f"{path}: list_runner_pre_vwap must be off, shadow or on (or false / true)")
        out.list_runner_pre_vwap = pre_vwap_mode(out.list_runner_pre_vwap)
        if out.explosive_runner not in ('off', 'shadow', 'on'):
            raise TradeConfigError(f"{path}: explosive_runner must be off, shadow or on")
        if out.explosive_stop_mode not in ('highest', 'lowest'):
            raise TradeConfigError(f"{path}: explosive_stop_mode must be highest or lowest")
        if out.runner_size_cap not in ('off', 'on'):
            raise TradeConfigError(f"{path}: runner_size_cap must be off or on")
        if out.align_bypass not in ('off', 'shadow', 'on'):
            raise TradeConfigError(f"{path}: align_bypass must be off, shadow or on")
        if out.low_bounce_target not in ('usd', 'vwap'):
            raise TradeConfigError(f"{path}: low_bounce_target must be usd or vwap")
        if out.low_bounce not in ('off', 'shadow', 'on'):
            raise TradeConfigError(f"{path}: low_bounce must be off, shadow or on")
        from .macro_gate import validate as _macro_validate
        why = _macro_validate(out, f"{path}: ")
        if why:
            raise TradeConfigError(why)
        if out.tier_sizing not in ('off', 'on'):
            raise TradeConfigError(f"{path}: tier_sizing must be off or on")
        bad = [x for x in str(out.price_tier_exempt or '').split(',')
               if x.strip() and x.strip().lower() not in ('gainer', 'news', 'etf', 'pick', 'gainer_screen')]
        if bad:
            raise TradeConfigError(f"{path}: price_tier_exempt takes gainer, news, etf, pick, gainer_screen (not {', '.join(bad)})")
        if out.price_tier_sessions not in ('pre', 'all'):
            raise TradeConfigError(f"{path}: price_tier_sessions must be pre or all")
        if out.big_gainer_exit not in ('off', 'on'):
            raise TradeConfigError(f"{path}: big_gainer_exit must be off or on")
        if out.exit_trail not in ('off', 'on', 'partial'):
            raise TradeConfigError(f"{path}: exit_trail must be off, on or partial")
        if not isinstance(out.trail_closes, int) or isinstance(out.trail_closes, bool) or out.trail_closes < 1:
            raise TradeConfigError(f"{path}: trail_closes must be a whole number, 1 or more")
        for name in ('trail_activate_r', 'trail_stop_r', 'explosive_trail_stop_r', 'breakeven_at_r'):
            v = getattr(out, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise TradeConfigError(f"{path}: {name} must be a number, 0 or more")
        if not re.fullmatch(r'\d\d:\d\d', str(out.regular_entry_not_before or '')) or \
                not '09:30' <= out.regular_entry_not_before <= '16:00':
            raise TradeConfigError(f"{path}: regular_entry_not_before must be HH:MM from 09:30 to 16:00")
        for name in ('big_day_gain_pct', 'big_day_gain_pullback_pct'):
            v = getattr(out, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise TradeConfigError(f"{path}: {name} must be a number, 0 or more")
        for name in ('hod_break_volume', 'short_trap'):
            if getattr(out, name) not in ('off', 'on'):
                raise TradeConfigError(f"{path}: {name} must be off or on")
        v = out.short_trap_target_r
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0.5 <= v <= 10:
            raise TradeConfigError(f"{path}: short_trap_target_r must be a number from 0.5 to 10")
        if out.leveraged_mode not in ('off', 'on'):
            raise TradeConfigError(f"{path}: leveraged_mode must be off or on")
        for name, lo, hi in (('leveraged_catastrophe_pct', 2, 50), ('leveraged_min_breadth', 0, 1)):
            v = getattr(out, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                raise TradeConfigError(f"{path}: {name} must be a number from {lo} to {hi}")
        if not isinstance(out.leveraged_min_members, int) or isinstance(out.leveraged_min_members, bool) or \
                not 1 <= out.leveraged_min_members <= 12:
            raise TradeConfigError(f"{path}: leveraged_min_members must be a whole number, 1 to 12")
        if out.confirm_entry not in ('off', 'on'):
            raise TradeConfigError(f"{path}: confirm_entry must be off or on")
        for name, lo, hi in (('confirm_min_run_pct', 0, 50), ('confirm_target_r', 0.5, 10)):
            v = getattr(out, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                raise TradeConfigError(f"{path}: {name} must be a number from {lo} to {hi}")
        if not re.fullmatch(r'\d\d:\d\d', str(out.confirm_until or '')) or not '09:30' <= out.confirm_until <= '16:00':
            raise TradeConfigError(f"{path}: confirm_until must be HH:MM from 09:30 to 16:00")
        for name in ('max_stop_pct', 'min_entry_reward_risk'):
            v = getattr(out, name)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise TradeConfigError(f"{path}: {name} must be a number, 0 or more")
        if not isinstance(out.max_losses_per_day, int) or isinstance(out.max_losses_per_day, bool) or out.max_losses_per_day < 0:
            raise TradeConfigError(f"{path}: max_losses_per_day must be a whole number, 0 or more")
        if not isinstance(out.no_reentry_after_stop, bool):
            raise TradeConfigError(f"{path}: no_reentry_after_stop must be true or false")
        for name in ('regular_entry_not_before_exempt', 'entry_types_off'):
            bad = [x.strip() for x in str(getattr(out, name) or '').split(',') if x.strip() and x.strip() not in GATE_ENTRY_TYPES]
            if bad:
                raise TradeConfigError(f"{path}: {name} takes entry types ({', '.join(GATE_ENTRY_TYPES)}), not {', '.join(bad)}")
        for name in ('entry_discipline', 'entry_vwap_chase', 'entry_vwap_no_reclaim'):
            if isinstance(getattr(out, name), str):
                setattr(out, name, getattr(out, name).strip().lower())
            if getattr(out, name) not in ('off', 'shadow', 'on'):
                raise TradeConfigError(f"{path}: {name} must be off, shadow or on")
        for name, top in (('entry_ext_max_price', None), ('entry_ext_min_cap', None), ('entry_ext_max_toxicity', 100),
                          ('entry_ext_prenews_dollars', None), ('entry_vwap_band_pct', 5),
                          ('entry_vwap_max_ext_pct', None)):
            x = getattr(out, name)
            if not isinstance(x, (int, float)) or isinstance(x, bool) or x < 0 or (top is not None and x > top):
                raise TradeConfigError(f"{path}: {name} must be a number from 0" + (f" to {top}" if top else ''))
        for name, top in (('entry_vwap_hold_bars', 20), ('entry_vwap_min_bars', 60), ('entry_vwap_pattern_bars', 120)):
            x = getattr(out, name)
            if not isinstance(x, int) or isinstance(x, bool) or not 1 <= x <= top:
                raise TradeConfigError(f"{path}: {name} must be a whole number from 1 to {top}")
        v = out.max_positions_per_theme
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise TradeConfigError(f"{path}: max_positions_per_theme must be a whole number, 0 or more")
        if out.missed_entry not in ('refuse', 'half'):
            raise TradeConfigError(f"{path}: missed_entry must be refuse or half")
        out.explosive_sessions = [str(x).strip().lower() for x in out.explosive_sessions
                                  if str(x).strip().lower() in ('pre', 'regular', 'post')]
        out.explosive_skip = [str(x).strip().lower() for x in out.explosive_skip]
        bad = [x for x in out.explosive_skip if x not in ('step2', 'vwap_ext', 'direction')]
        if bad:
            raise TradeConfigError(f"{path}: explosive_skip takes step2, vwap_ext and direction only "
                                   f"(not {', '.join(bad)})")
        from .pre_buy import validate_profiles
        bad = validate_profiles(out.pre_buy_profiles)
        if bad:
            raise TradeConfigError(f"{path}: {bad}")
        from .personal_quota import schedule_check
        bad = schedule_check(out.personal_quota_schedule)
        if bad:
            raise TradeConfigError(f"{path}: personal_quota_schedule {bad}")
        if not re.fullmatch(r'(09:[3-5][0-9]|1[0-5]:[0-5][0-9])', str(out.personal_quota_force_until)):
            raise TradeConfigError(f"{path}: personal_quota_force_until must be HH:MM between 09:30 and 15:59")
        for name in ('news_night_last_entry', 'news_night_flatten'):
            if not re.fullmatch(r'0[0-3]:[0-5][0-9]', str(getattr(out, name))):
                raise TradeConfigError(f"{path}: {name} must be HH:MM between 00:00 and 03:59")
        return out


def _file_keys(path) -> set:
    """The keys a settings file sets (none when missing or unreadable: load() already raised for a bad file)."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError, TypeError):
        return set()
    return set(data) if isinstance(data, dict) else set()


def live_night_refusal(settings, live_level: str = 'off') -> str:
    """Why the night trader may not run in live mode ('' only when the broker's live switch is on AND the live
    settings turn live_night on). live_level: broker/live_switch.level(..., 'live')."""
    if live_level != 'on':
        return f'the live switch is not on ({live_level or "off"})'
    if not getattr(settings, 'live_night', False):
        return 'live overnight trading is off (live_night)'
    return ''


def _regime_overlay(data: dict, known: set, path, data_dir) -> dict:
    """The file's settings with regime_overlays[<the market state now>] laid over them (TradeSettings.regime_overlays).
    Without a data folder, a regime record or an overlay for the state: the file as it is. An overlay key that is not
    a setting (or is regime_overlays / regime_state / a live_* or secret-like name) is a WARNING and ignored."""
    over = data.get('regime_overlays')
    if not over or data_dir is None:
        return data
    from .. import market_regime
    if not isinstance(over, dict) or not all(isinstance(v, dict) for v in over.values()):
        raise TradeConfigError(f"{path}: regime_overlays must be {{state: {{setting: value}}}}")
    bad_states = sorted(set(over) - set(market_regime.TREND_STATES))
    if bad_states:
        raise TradeConfigError(f"{path}: regime_overlays states are {', '.join(market_regime.TREND_STATES)}, "
                               f"not {', '.join(bad_states)}")
    rec = market_regime.read(data_dir)
    if rec is None and os.environ.get('OSA_CORE_MAIN_DATA'):    # a candidate core: the shared regime of the main root
        rec = market_regime.read(os.environ['OSA_CORE_MAIN_DATA'])
    state = os.environ.get('OSA_REGIME_STATE') or market_regime.trend_state(rec)
    layer = over.get(state)
    if not layer:
        return {**data, 'regime_state': ''}
    skip = sorted(k for k in layer if k not in known or k in ('regime_overlays', 'regime_state')
                  or (k.startswith('live_') and not k.startswith('live_night')) or _SECRET_KEY.search(k))
    if skip:
        import logging
        logging.getLogger('osa_sip.broker').warning("%s: regime_overlays.%s keys ignored: %s", path, state, ', '.join(skip))
    return {**data, **{k: v for k, v in layer.items() if k not in skip}, 'regime_state': state}


@dataclass
class TradePaths:
    """$OSA_DATA/trading: the settings file, kill switch, lock, ledgers and token directories. Each broker
    API keeps its ledgers and tokens in its own folder, trading/<api>/<mode> (trading/webull/paper).

    Brokers trade in parallel (personal, 2026-10-30), each with its own trading profiles (trade_settings_<mode>.json),
    kill switches (KILL_<mode>) and run locks in its own folder (`own`): trading/<api>/. WeBull, the first, keeps
    them where they always were, in trading/ itself, so nothing about it moves. trading/KILL stops every mode of
    every broker."""
    data_dir: Path
    api: str = 'webull'

    @property
    def root(self) -> Path:
        return self.data_dir / 'trading'

    @property
    def own(self) -> Path:
        """The broker's own folder for its profiles, kill switches and locks (trading/ for WeBull)."""
        return self.root if self.api == LEGACY_API else self.root / self.api

    @property
    def settings_file(self) -> Path:
        return self.own / 'trade_settings.json'

    def settings_source(self, mode: str, path: Path | None = None) -> Path:
        """The settings file a mode actually reads (see TradeSettings.load_for_mode)."""
        if path is None and self.mode_settings_file(mode).exists():
            return self.mode_settings_file(mode)
        return Path(path or self.settings_file)

    def mode_settings_file(self, mode: str) -> Path:
        """A mode's own settings file: live has one, paper and dry_run share the paper one."""
        return self.own / MODE_FILES['live' if mode == 'live' else 'paper']

    @property
    def kill_file(self) -> Path:
        """The kill switch for every mode (kill --mode off, unkill without --mode)."""
        return self.root / 'KILL'

    def mode_kill_file(self, mode: str) -> Path:
        """One mode's own kill switch: what that mode's errors and losses trip, so a paper error never
        stops live (and the other way round)."""
        return self.own / f'KILL_{mode}'

    def lock_file(self, mode: str) -> Path:
        """One trader run at a time per mode: a paper cycle never makes the live cycle skip."""
        return self.own / f'trader_{mode}.lock'

    def mode_dir(self, mode: str) -> Path:
        return self.root / self.api / mode

    def ledger_file(self, mode: str, day) -> Path:
        return self.mode_dir(mode) / f"{day:%Y-%m-%d}.jsonl"

    def night_dir(self, mode: str) -> Path:
        """Overnight trading's own folder (broker/night.py): its ledgers and the ineligible / eligible lists."""
        return self.mode_dir(mode) / 'night'

    def night_ledger_file(self, mode: str, evening) -> Path:
        return self.night_dir(mode) / f"{evening:%Y-%m-%d}.jsonl"

    def token_dir(self, mode: str) -> Path:
        return self.mode_dir(mode) / 'token'

    # The lists' full copies (storage.internal_twin: var/internal/...), news columns included; the public files
    # under screeners/ carry none. An install from before the twins reads the public file.
    def plan_file(self) -> Path:
        from ..storage import full_path
        return full_path(self.data_dir / 'screeners' / 'sip' / 'reports' / 'sip_daytrade_top10.csv')

    def session_plan_file(self, phase: str) -> Path:
        """One session's own list (pre / regular / post), written by each SIP run in that session."""
        from ..storage import full_path
        return full_path(self.data_dir / 'screeners' / 'sip' / 'reports' / f'sip_daytrade_top10_{phase}.csv')

    def create(self, mode: str) -> None:
        self.mode_dir(mode).mkdir(parents=True, exist_ok=True)


def check_mode(mode: str, env=None, read_only: bool = False, data_dir=None, allow_disabled: bool = False,
               api: str | None = None) -> None:
    """Raise TradeConfigError unless the mode may run. Live trading needs the broker's live switch on
    (broker/live_switch.py, off by default); a read-only live command (check, status) needs it view or on and can
    never place an order (the broker is never made while it is off). The SIP core
    (cores/registry.py) is the last gate: live only for the registry's production core on the main data root
    (data_dir: the root this run trades), the broker's paper account only for production or a dev core whose
    manifest says run_mode paper."""
    env = os.environ if env is None else env
    if mode not in MODES:
        raise TradeConfigError(f"unknown mode {mode!r}")
    # OSA_TRADING_DISABLED stops new trading; a flatten (allow_disabled: closing what is held) still runs, and keeps
    # the live gates below (PROD osa_trader.cpp 11/20)
    if env.get('OSA_TRADING_DISABLED', '').strip() not in ('', '0') and not allow_disabled:
        raise TradeConfigError("OSA_TRADING_DISABLED is set")
    if mode == 'live' and not read_only:
        from . import live_switch
        root = Path(data_dir or env.get('OSA_DATA') or os.environ.get('OSA_DATA') or Path.home() / 'osa_data').expanduser()
        lvl = live_switch.level(root / 'trading', api or LEGACY_API, 'live')
        if lvl != 'on':
            raise TradeConfigError(f"the live switch of {api or LEGACY_API} is {lvl}: no live order "
                                   f"({live_switch.enable_hint(api or LEGACY_API, 'live', 'on')}); use --mode paper")
        from ..cores import registry
        why = registry.live_refusal(env, data_dir)
        if why:
            raise TradeConfigError(f"live refused: {why}")
    if mode == 'paper' and not read_only:
        from ..cores import registry
        why = registry.paper_refusal(env)
        if why:
            raise TradeConfigError(f"paper refused: {why}")


def ensure_private_dir(path: Path) -> Path:
    """Create a directory readable by the owner only (the SDK writes the 2FA token there)."""
    path = Path(path).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


# The Webull API's credentials moved to broker/apis/webull.py with the API stack; these names stay
# importable from here for older callers.
_WEBULL_NAMES = ('HOSTS', 'REGION', 'Credentials', 'credentials_from_env')


def __getattr__(name):
    if name in _WEBULL_NAMES:
        from .apis import webull
        return getattr(webull, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
