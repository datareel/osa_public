# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A core's typed configuration (cores/<name>/core.json) and its loader.

Every key is a typed field with a range or a list of choices, an unknown key is refused, a credential is refused, and
hard live ceilings cap what a file can ask for. A refused file never half-applies: load_core_config returns no config
and every reason, and the caller keeps its last good config. The error texts are the engine's, word for word, so the
twin and the engine refuse a file the same way.

Enumerations are kept as their core.json spellings (run_mode "virtual", model "sip_rules", ...).
"""
import copy
import math
import re
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io

from .tech_names import valid_check_name

RUN_MODES = ("virtual", "paper", "live")
MODELS = ("sip_rules", "ai_trader", "tam_rules", "fam_rules", "simple_rules", "hold_ai", "edge_rules")
BROKERS = ("virtual", "alpaca", "webull", "schwab", "tradestation")   # no-feeds-ok: broker account names


def run_mode_name(m):
    return m


def model_name(m):
    return m


def is_hold_model(m):
    """tam_rules / fam_rules / hold_ai: a hold core, traded once a day by the hold manager, not by the day runner."""
    return m in ("tam_rules", "fam_rules", "hold_ai")


def is_ai_model(m):
    """A model with an ai block (an AI decides): ai_trader (SIP) and hold_ai (hold)."""
    return m in ("ai_trader", "hold_ai")


def is_sip_rules_model(m):
    """sip_rules / simple_rules: the SIP plan rows traded by fixed rules (trade_memory applies)."""
    return m in ("sip_rules", "simple_rules")


def et_stamp(s):
    """"YYYY-MM-DD HH:MM" (US Eastern) as a time; 0: not one."""
    if not isinstance(s, str) or len(s) != 16 or len(s.encode("utf-8")) != 16 or s[10] != " ":
        return 0
    d = cal.parse_date(s[:10])
    if d is None:
        return 0
    hh, i = cal._scan_int(s, 11, 2)
    if hh is None or i >= len(s) or s[i] != ":":
        return 0
    mm, i = cal._scan_int(s, i + 1, 2)
    if mm is None or i != len(s) or hh < 0 or hh > 23 or mm < 0 or mm > 59:   # anything left over: not one
        return 0
    return cal.from_et(d, hh * 60 + mm)


@dataclass
class TradeSettings:
    """The trade rules every model shares (the execution layer reads only these). Times are minutes of the US
    Eastern day."""
    # account and risk
    virtual_cash: float = 25000.0
    max_position_dollars: float = 8250.0
    max_risk_per_trade: float = 250.0
    max_daily_loss: float = 1000.0
    max_total_exposure: float = 25000.0
    max_open_positions: int = 3
    max_trades_per_day: int = 0        # 0: no cap
    max_losses_per_day: int = 0        # 0: no cap
    max_shares: int = 100000
    # what may be bought
    min_price: float = 0.0     # 0: no price floor (a price must still be > 0)
    max_price: float = 0.0     # 0: no price ceiling
    min_day_trade_score: float = 0.0
    min_entry_reward_risk: float = 0.0   # (target 1 - buy) / (buy - stop); 0: off
    min_stop_pct: float = 0.0            # the stop at least this % under the buy (wider kept); 0: off
    max_stop_pct: float = 0.0            # refuse a stop farther than this %; 0: off
    # when
    regular_entry_not_before: int = 575   # 09:35
    entry_end: int = 930                  # 15:30
    flatten_at: int = 955                 # 15:55: every position sold, every order cancelled
    extended_hours: bool = False
    pre_entry_not_before: int = 240       # 04:00
    pre_entry_end: int = 565              # 09:25
    post_entry_end: int = 1170            # 19:30
    post_flatten_at: int = 1195           # 19:55 (extended_hours only: the post-session entries)
    pre_list_carry_until: int = 0         # A480: the pre-market list's runners stay on the list until then (0: off)
    # entries
    entry_ttl_min: int = 15               # a buy still working after this is cancelled ...
    entry_ttl_away_pct: float = 1.5       # ... when the last price is this % over its limit (0: at the time limit)
    entry_ttl_hard_min: int = 30          # ... and at this age in any case (0: off)
    missed_entry: str = "half"            # half | refuse | full
    no_reentry_after_stop: bool = False   # no new entry in a ticker that closed at a loss today
    # exits
    split_min_reward_risk: float = 99.0     # rr >= this: half at target 1, half at target 2; else all at target 1
    exit_trail: bool = False              # the trail takes over at trail_activate_r
    trail_activate_r: float = 2.0
    trail_stop_r: float = 2.0               # 0: no trailing stop (closes rule only)
    trail_closes: int = 6                 # finished 5 minute closes in a row under the EMA9
    breakeven_at_r: float = 0.0             # the stop to the cost once the high is this many R over it; 0: off
    # short sales: the rules above apply to both sides, mirrored for a short
    plan_side: str = "long"               # "long" (the SIP list) or "short" (the short list)
    allow_short: bool = False
    short_max_positions: int = 3
    short_min_score: float = 40.0
    short_size_factor: float = 1.0
    short_margin_pct: float = 150.0
    hard_to_borrow: list = field(default_factory=list)   # tickers never sold short
    # news: no new long on fresh dilution / offering / bankruptcy / delisting news within news_veto_hours
    news_veto: bool = False
    news_veto_hours: int = 24
    news_stale_policy: str = ""           # "" (unset: refused when the veto is on) | block | allow
    # the ported core switches (each off by default)
    price_qty_tiers: list = field(default_factory=list)   # [(PRICE, QTY)]: the most shares at a buy at or over PRICE
    stop_tiers: list = field(default_factory=list)        # stop % tiers by the row's ATR % (under 6 / under 15 / else)
    target_mode: str = ""                 # "" (the plan's targets) | "realistic" (targets from the chart levels)
    confirm_entry: bool = False           # a plan row that ran away from its buy is bought on a confirmation break
    confirm_vwap: bool = True
    confirm_min_run_pct: float = 1.0
    confirm_target_r: float = 2.0
    confirm_until: int = 900              # 15:00
    confirm_buy_pad_pct: float = 0.2
    confirm_stop_buffer_pct: float = 0.5
    big_day_gain_pct: float = 0.0
    big_day_gain_pullback_pct: float = 20.0
    sub1_min_dollar_volume: float = 0.0
    # A489: the old OSA's entry filters of the sip_rules cores' long rows, all off (switches entry_filter_reason)
    trend_bear_frames: int = 0            # no entry while this many of the 5, 15, 30 and 60 minute charts point down
    vwap_max_over_pct: float = 0.0        # no entry more than this % over the session's VWAP
    toxicity_limit: float = 0.0           # no entry in a row whose Toxicity is this or more (0-100)
    etf_deny: list = field(default_factory=list)    # funds never bought
    etf_allow: list = field(default_factory=list)   # not empty: the only funds bought
    min_avg_dollar_volume_20d: float = 0.0   # sip_rules long entries: the 20-session mean of volume x close floor
    # where that 20-day mean comes from: "feed_then_store" (the feed's daily bars, else the hourly bar store's 30
    # minute bars, for the stocks the feed does not carry) | "feed_only" (the feed's alone, as before)
    adv20_source: str = "feed_then_store"
    # the old OSA's order size limit (virtual_max_order_pct_adv, liquidity_reason): an entry of more shares than this % of
    # the stock's 20-day average daily volume is refused. The volume in shares is the 20-day mean of (volume x close)
    # from adv20_source over the entry's buy price; a stock with no 20-day volume is not limited.
    # The day rules cores only (sip_rules and its simple twins); 0: off; the AI cores never have it
    max_order_pct_adv: float = 0.0
    # A493: the old OSA's remaining entry rules of the sip_rules day cores; all off but the halt cancel
    halt_cancel: bool = True              # a halted stock's working buy is cancelled, offered again after
    halt_wait_min: int = 0                # no entry in the first minutes after a halt ended; 0: off
    ext_min_stop_pct: float = 0.0         # outside 09:30-16:00 the stop at least this % under the buy ...
    ext_stop_atr_mult: float = 0.0        # ... and at least this many daily ATRs; 0: off
    ext_min_reward_risk: float = 0.0      # outside 09:30-16:00: target 1 at least this many times the stop distance
    ext_gap_risk_pct: float = 0.0         # outside 09:30-16:00: this % of the price is added to the risk a share
    max_positions_per_theme: int = 0      # positions held + entries working in one theme; 0: off
    dynamic_positions: bool = False       # max_open_positions times the factor of the day's market regime:
    market_factor_neutral: float = 0.6
    market_factor_bearish: float = 0.3
    short_trap: bool = False              # a short row whose break of the session high failed is sold short on it
    short_trap_target_r: float = 2.0
    max_limit_drift_pct: float = 0.0
    # a plan row's stop or target 1 more than this % from its entry is clamped to it (decision levels_clamped); 0: off
    max_level_distance_pct: float = 50.0
    # A285: a short sale limit may be this % under the last price (it waits past it); 0: off
    short_limit_band_pct: float = 15.0
    # A285: an entry that expired with nothing filled may be placed again while the row is on the list
    reenter_after_unfilled: bool = True
    # From this time (US Eastern, "YYYY-MM-DD HH:MM"; "" never), a rules core's working entry orders are cancelled at
    # the day's last entry time (regular_entry_end_minute; an extended-hours core's post-market one too): an entry
    # placed in the window could fill long after it. Dated so the days before it replay as they ran. AI cores never
    # (they make their own rules); manual orders never.
    cancel_entries_at_cutoff_since: str = "2026-12-28 04:00"
    # ... and on a live core too: the owner's call, off by default (virtual and paper cores only)
    cancel_entries_at_cutoff_live: bool = False
    # From this time (US Eastern, "YYYY-MM-DD HH:MM"; "" never), a rules core's short sale is refused when the day's
    # asset list (the broker's shortable flag, kept in inputs.jsonl as "borrow") says the stock cannot be sold short;
    # a list that is missing or was not refreshed today is "unknown" and refuses nothing. Dated so the days
    # before it replay as they ran. AI cores are not refused (the status is written in a decision).
    shortable_check_since: str = "2026-12-25 04:00"
    # true: a stock the asset list marks not shortable may still be sold short (a paid locate assumed). Off by default
    allow_locate_shorts: bool = False
    # the minute (US Eastern) after which a day still without its asset list is warned, once (04:30)
    borrow_list_warn_after: int = 4 * 60 + 30
    # the timeframe technical entry checks of the sip_rules day cores' long rows (cores/tech_checks.py,
    # docs/tech_checks.md): a new entry waits, and is offered again the next minute, until they pass. All off
    tech_entry_choice: int = 0            # 0 / 1 none, 2 daily + 4h up, 3 5m + 15m up, 4 all five up, 5 momentum
    tech_entry_news: bool = False         # ... and strong good news on the row (News_Hot_Rating explode / up_lot)
    tech_entry_news_max_age_hours: float = 4.0   # ... published at most this long ago (0: no limit)
    tech_checks: list = field(default_factory=list)   # named checks, each must pass ("macd_breakout:5m", ...)
    tech_macd_fast: int = 12
    tech_macd_slow: int = 26
    tech_macd_signal: int = 9
    tech_breakout_bars: int = 3           # macd_breakout: the cross within this many bars (the forming one counts)
    tech_sar_step: float = 0.02
    tech_sar_max: float = 0.2
    tech_vwap_bars: int = 14              # chart_1m_setup: the VWAP of this many 1 minute bars
    tech_stochrsi_rsi: int = 14
    tech_stochrsi_stoch: int = 14
    tech_stochrsi_k: int = 3
    tech_stochrsi_d: int = 3
    tech_rsi_min: float = 0.0             # rsi_range
    tech_rsi_max: float = 100.0
    tech_vol_mult: float = 2.0            # choice 5: the last 5 minute volume at least this many times the hour's mean
    # the buy price of a long entry of the sip_rules day cores: "plan" (the plan's dip price) | "last" (the last price
    # plus entry_last_pad_pct %)
    entry_price_mode: str = "plan"
    entry_last_pad_pct: float = 0.1
    # A285: a long row whose Direction is "Mixed" is refused only when this is true
    refuse_mixed_direction: bool = False
    # The manual switches (docs/manual_switches.md): every one is off by default and only on when turned on by hand
    # in a core's core.json. The rules day cores only: an AI core (is_ai_model) never has one, even when it is set,
    # and the owner's manual orders are never touched. None of them is a rule on the stock price.
    entry_types_off: list = field(default_factory=list)   # entry rules (entry_type_names()) taking no new entries
    momentum_fade_block: bool = False     # a long entry waits after a momentum_fade_move_pct move in the hour while
    momentum_fade_move_pct: float = 15.0  # the 5 minute MACD fades (its histogram down momentum_fade_decline_bars
    momentum_fade_decline_bars: int = 3   # finished bars in a row, or it just crossed under its signal)
    max_target_r: float = 0.0             # a target farther than this many R from the entry is pulled in to it; 0: off
    max_loss_r: float = 0.0               # a held position whose open loss at a bar's close reaches this many R (its
                                          # planned risk) is closed at the market (the next bar); 0: off
    # macro events: no new entry from pause_window_min minutes before to after a major event; exits always run
    pause_on_major_event: bool = False
    pause_window_min: int = 15
    # the options lean: on, no long entry when bearish and no short entry when bullish; off: recorded only
    options_lean_filter: bool = False
    # A214 thin stocks (rules day cores only): quote exits on a minute with no bar; the liquidity floor
    quote_exits: bool = True
    quote_max_age_sec: int = 120
    liquidity_floor: bool = True
    liquidity_floor_refuse: bool = False   # A285: false: logged only (shadow_would_refuse), the entry goes on
    liquidity_window_min: int = 30
    liquidity_min_bars: int = 15
    liquidity_min_dollars: float = 10000.0
    # Level 2 (docs/level2.md): read by the C++ engine only; the twin has no book (it trades as without one)
    level2_mode: str = "shadow"
    level2_max_age_sec: int = 120
    level2_min_bid_ask_ratio: float = 2.0


@dataclass
class AiSettings:
    backend: str = "stub"                 # live | api | recorded | stub (any other value loads as stub, with a warning)
    model: str = ""                       # "" = the backend's own default model
    timeout_sec: int = 300
    every_min: int = 7                    # regular session cadence
    every_min_ext: int = 20               # pre / post cadence
    hold_every_min: int = 0               # hold_ai: minutes between its calls of a day (0: its book's own)
    hold_call_times: list = field(default_factory=list)   # hold_ai (A488): the times of its calls after the morning step
    wake_gap_min: int = 2                 # A250b: strong news decides at once, at most this often (0: off)
    max_cost_usd_per_day: float = 50.0
    timeout_cost_usd: float = 0.5         # a timed-out AI call counts this toward max_cost_usd_per_day (A143)
    entry_ttl_min: int = 30
    marketable_pct: float = 0.1           # a "marketable" entry is a limit this % over the last price
    window_start: int = 240               # 04:00
    window_end: int = 1200                # 20:00
    prompt_file: str = "trade_plan.md"
    # one note from the operators appended to the core's trade and review prompts (empty: none), e.g. that a section
    # of the core's notes was written by them and was removed (the owner 12/23: "AI cores make their own rules")
    prompt_note: str = ""
    # virtual only: an AI short needs only its sale price (a stop and a target placed when given) and no sale price
    # band applies to it (the owner 12/23: "AI cores make their own rules"); shipped off (the 12/24 rule): both
    # needed, as before
    own_short_levels: bool = False
    memory: bool = True                   # the core's own memory, read in each decision's context
    review_at: int = 990                  # 16:30: the daily review (16:00 to 19:59)
    review_prompt_file: str = "daily_review.md"
    max_notes_kb: int = 16
    max_setups_kb: int = 16
    memory_trades_in_context: int = 30
    memory_share_from: list = field(default_factory=list)
    price_in_usd_per_mtok: float = 0.0    # the api backend: token prices (its cost counts in max_cost_usd_per_day)
    price_out_usd_per_mtok: float = 0.0


@dataclass
class HoldSettings:
    """A hold core's settings (the "hold" block of a tam_rules / fam_rules / hold_ai core.json)."""
    virtual_cash: float = 25000.0
    plan_dollars: float = 2500.0            # the full size of one plan (all average-down legs together)
    max_open_plans: int = 10              # waiting + open positions
    max_exposure: float = 25000.0           # cost held + working buys
    min_price: float = 0.0                # 0: none
    buy_pad_pct: float = 1.0
    sell_pad_pct: float = 1.0
    start_day: str = ""                   # "YYYY-MM-DD": plans issued before it are not adopted
    open_at: int = 580                    # 09:40: the morning step
    close_delay_min: int = 40             # the evening step runs this long after the close
    extended_hours: bool = False          # A488: the core's day is 04:00 to 20:00 (17:00 on an early close day)
    sell_on_drop: bool = True             # a held position whose plan left the plan book is sold at the next open
    manual_buys: bool = False             # manual buy tickets are taken by this core (virtual only)
    average_down: bool = True             # the plan's average-down legs are bought (until Sell 1 fills, no chase)
    stop_rule: str = ""                   # "" (the book's own) | plan | wider | disaster
    stop_wider_mult: float = 1.0
    disaster_stop_pct: float = 30.0
    book: str = ""                        # tam | fam | "" (the model's own)


MEMORY_KEY_NAMES = ("core", "model", "setup", "entry_bucket", "price_band", "gap_bucket", "rvol_bucket", "news", "regime",
                    "options_lean", "score_band")


def memory_key_names():
    return list(MEMORY_KEY_NAMES)


@dataclass
class MemorySettings:
    """trade_memory: before a rules entry, past closed trades with the same setup are looked up; enforce mode skips or
    halves an entry whose history is poor."""
    enabled: bool = True
    mode: str = "shadow"                  # shadow | enforce
    lookback_days: int = 60
    min_samples: int = 10
    min_win_rate: float = 0.35
    min_avg_r: float = 0.0
    action: str = "skip"                  # skip | half_size
    keys: list = field(default_factory=lambda: ["setup", "entry_bucket", "price_band"])


def broker_name(b):
    return b


def parse_broker_name(s):
    """The broker name, or None."""
    return s if s in BROKERS else None


def broker_has_paper(b):
    """A broker with no paper endpoint (schwab): a core on it runs virtual or live, never paper."""
    return b not in ("schwab", "virtual")


@dataclass
class LiveCoreSettings:
    """The limits a paper / live core may set for itself (they only tighten the build's and the operator's)."""
    max_drawdown_from_peak: float = 0.0
    max_orders_per_minute: int = 0
    max_orders_per_day: int = 0


@dataclass
class SimpleSettings:
    """simple_rules: one small rule set every rules core can share (the "simple" block)."""
    min_reward_risk: float = 1.5
    max_target_r: float = 3.0
    partial_r: float = 1.5
    min_price: float = 0.0                # 0: none
    last_long_entry: int = 840            # 14:00
    max_losses_per_day: int = 2
    breakeven_r: float = 0.5
    flatten_at: int = 955                 # 15:55
    long_regimes: list = field(default_factory=lambda: ["bull"])
    short_regimes: list = field(default_factory=lambda: ["bear"])
    regime_mode: str = "enforce"          # enforce | shadow
    max_cores_per_ticker: int = 0
    short_levels: str = "plan"            # plan | own
    stop_atr_mult: float = 1.0
    stop_over_day_high: bool = True
    stop_high_buffer_atr: float = 0.25
    target_atr_mult: float = 2.0
    short_min_stop_pct: float = 0.0
    short_low_price: float = 0.0
    short_low_price_size: float = 1.0


SIMPLE_OWNED_KEYS = ("min_entry_reward_risk", "min_price", "entry_end", "max_losses_per_day", "breakeven_at_r",
                     "flatten_at", "extended_hours", "split_min_reward_risk", "exit_trail", "max_target_r")


def simple_owned_keys():
    return list(SIMPLE_OWNED_KEYS)


# The entry rules a rules day core's entries come from (EntryPlan.source), the names entry_types_off takes:
# sip_plan (a SIP list row at its levels), confirm_break (confirm_entry), sip_short_plan (a short list row),
# short_trap (short_trap), simple_rules (a simple_rules core's row)
ENTRY_TYPE_NAMES = ("sip_plan", "confirm_break", "sip_short_plan", "short_trap", "simple_rules")


def entry_type_names():
    return list(ENTRY_TYPE_NAMES)


@dataclass
class ExtExitSettings:
    """The extended-hours exit of a paper / live core (a market exit sent as a limit, re-priced on a ladder)."""
    reprice: bool = True
    slippage_pct: float = 2.0
    band_pct: float = 10.0
    ladder_sec: int = 30
    ladder_pct: list = field(default_factory=lambda: [0.0, 1.0, 2.0, 3.0])
    final_pct: float = 3.0
    final_cents: float = 0.05
    final_lead_sec: int = 90


@dataclass
class CoreConfig:
    name: str = ""
    osa_core: str = ""                    # which engine core's SIP plan (or hold plan book) this core trades
    enabled: bool = True
    description: str = ""
    run_mode: str = "virtual"
    model: str = "sip_rules"
    trade: TradeSettings = field(default_factory=TradeSettings)
    ai: AiSettings = field(default_factory=AiSettings)
    hold: HoldSettings = field(default_factory=HoldSettings)
    memory: MemorySettings = field(default_factory=MemorySettings)
    simple: SimpleSettings = field(default_factory=SimpleSettings)
    broker: str = "virtual"
    live: LiveCoreSettings = field(default_factory=LiveCoreSettings)
    ext_exit: ExtExitSettings = field(default_factory=ExtExitSettings)
    regime: str = "any"                   # bull | bear | neutral | any
    regime_filter: str = "shadow"         # shadow | enforce: the guard on a dev core
    prod_regime_filter: str = "shadow"    # A285: the production core's regime guard: shadow (a warning) | enforce
    edge_setup: str = ""                  # edge_rules only: index_trend | runner_short
    auto_pause_after_red_weeks: int = -1  # -1: not set (the default rule)
    production: bool = False              # not a core.json key: set by the manager each cycle
    warnings: list = field(default_factory=list)   # not a core.json key: what the load took but changed


@dataclass
class LiveCeilings:
    """The most any file may ask for in paper or live (the lower value wins; min_price: the higher). 0: not capped."""
    max_position_dollars: float = 2500
    max_risk_per_trade: float = 100
    max_daily_loss: float = 500
    max_open_positions: int = 3
    max_total_exposure: float = 0
    max_shares: int = 0
    min_price: float = 0
    max_price: float = 0


def apply_live_ceilings(t, c=None):
    c = c if c is not None else LiveCeilings()
    for k in ("max_position_dollars", "max_risk_per_trade", "max_daily_loss", "max_open_positions",
              "max_total_exposure", "max_shares"):
        ceiling = getattr(c, k)
        if ceiling > 0 and getattr(t, k) > ceiling:
            setattr(t, k, type(getattr(t, k))(ceiling))
    # a core's max_price 0 is no ceiling: the live ceiling then applies (it never lifts the cap for real money)
    if c.max_price > 0 and (t.max_price <= 0 or t.max_price > c.max_price):
        t.max_price = float(c.max_price)
    if c.min_price > 0 and t.min_price < c.min_price:
        t.min_price = float(c.min_price)


def hold_book_of(c):
    """A hold core's plan book: "tam" or "fam"."""
    if c.model == "fam_rules":
        return "fam"
    if c.model == "tam_rules":
        return "tam"
    return c.hold.book or "tam"


def hold_capped(model, run_mode, production=False):
    """The hold money gate's caps apply always, except to a dev hold_ai core in a virtual account."""
    return production or not (model == "hold_ai" and run_mode == "virtual")


# --- value checks (each returns "" when applied, else why not) -------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _jnum(x):
    """A range bound as the engine's JSON writer prints a double."""
    return json_io.json.dumps(float(x))


def num(attr, lo, hi):
    def set_(v, o):
        if not _is_num(v):
            return "must be a number"
        d = float(v)
        if not math.isfinite(d) or d < lo or d > hi:
            return "must be between %s and %s" % (_jnum(lo), _jnum(hi))
        setattr(o, attr, d)
        return ""
    return attr, set_


def integer(attr, lo, hi):
    def set_(v, o):
        if not _is_int(v):
            return "must be a whole number"
        if v < lo or v > hi:
            return "must be between %d and %d" % (lo, hi)
        setattr(o, attr, int(v))
        return ""
    return attr, set_


def boolean(attr):
    def set_(v, o):
        if not isinstance(v, bool):
            return "must be true or false"
        setattr(o, attr, v)
        return ""
    return attr, set_


def time_of_day(attr):
    def set_(v, o):
        if not isinstance(v, str):
            return 'must be "HH:MM"'
        m = cal.parse_hhmm(v)
        if m < 0:
            return 'must be "HH:MM"'
        setattr(o, attr, m)
        return ""
    return attr, set_


def choice(attr, opts):
    """opts: [(spelling, value)]."""
    def set_(v, o):
        all_ = "|".join(k for k, _ in opts)
        if not isinstance(v, str):
            return "must be one of " + all_
        for k, val in opts:
            if v == k:
                setattr(o, attr, val)
                return ""
        return "must be one of " + all_
    return attr, set_


def custom(attr, fn):
    return attr, fn


def _strtod(s):
    """C strtod on the whole string: a float, or None when anything is left over (or nothing was read)."""
    t = s.lstrip(" \t\n\r\f\v")
    if not t or t != t.rstrip() or "_" in t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _strtoll(s):
    t = s.lstrip(" \t\n\r\f\v")
    body = t[1:] if t[:1] in "+-" else t
    if not body or not body.isdigit() or not body.isascii():
        return None
    return int(t)


def parse_price_qty_tiers(v, o):
    """price_qty_tiers "PRICE:QTY,...": PRICE >= 0, QTY a whole number >= 0; "" = off."""
    bad = 'must be "PRICE:QTY,..." (e.g. "100:10,20:50,5:100,0:500") or ""'
    if not isinstance(v, str) or len(v.encode("utf-8")) > 400:
        return bad
    r = []
    if v:
        for part in v.split(","):
            c = part.find(":")
            if c < 0:
                return bad
            ps, qs = part[:c], part[c + 1:]
            p = _strtod(ps) if ps else None
            q = _strtoll(qs) if qs else None
            if p is None or q is None or not math.isfinite(p) or p < 0 or p > 1000000 or q < 0 or q > 100000000:
                return bad
            r.append((p, q))
    o.price_qty_tiers = r
    return ""


def parse_stop_tiers(v, o):
    """stop_tiers "3,7,10": stop percents over 0 and up to 50; "" = off."""
    bad = 'must be a comma list of stop percents (e.g. "3,7,10"), each over 0 and up to 50, or ""'
    if not isinstance(v, str) or len(v.encode("utf-8")) > 100:
        return bad
    r = []
    if v:
        for part in v.split(","):
            x = _strtod(part) if part else None
            if x is None or not math.isfinite(x) or x <= 0 or x > 50:
                return bad
            r.append(x)
    if len(r) > 10:
        return bad
    o.stop_tiers = r
    return ""


def _plan_side(v, o):
    if not isinstance(v, str) or v not in ("long", "short"):
        return "must be one of long|short"
    o.plan_side = v
    return ""


def _ticker_list(attr):
    def set_(v, o):
        if not isinstance(v, list) or len(v) > 1000:
            return "must be a list of tickers"
        out = []
        for x in v:
            if not isinstance(x, str) or not x or len(x.encode("utf-8")) > 12:
                return "must be a list of tickers"
            out.append("".join(ch.upper() if ch.isascii() else ch for ch in x))
        setattr(o, attr, out)
        return ""
    return set_


_hard_to_borrow = _ticker_list("hard_to_borrow")


def _tech_checks(v, o):
    if not isinstance(v, list):
        return "must be a list of check names"
    out = []
    for x in v:
        if not isinstance(x, str) or not valid_check_name(x):
            return "not a check name: " + json_io.dumps(x) + " (docs/tech_checks.md)"
        out.append(x)
    o.tech_checks = out
    return ""


def _cutoff_since(v, o):
    if not isinstance(v, str):
        return 'must be "YYYY-MM-DD HH:MM" or ""'
    if v and et_stamp(v) <= 0:
        return '"' + v + '" is not YYYY-MM-DD HH:MM'
    o.cancel_entries_at_cutoff_since = v
    return ""


def _shortable_since(v, o):
    if not isinstance(v, str):
        return 'must be "YYYY-MM-DD HH:MM" or ""'
    if v and et_stamp(v) <= 0:
        return '"' + v + '" is not YYYY-MM-DD HH:MM'
    o.shortable_check_since = v
    return ""


def _entry_types_off(v, o):
    names = entry_type_names()
    allnames = "|".join(names)
    if not isinstance(v, list) or len(v) > len(names):
        return "must be a list of entry types (" + allnames + ")"
    out = []
    for x in v:
        if not isinstance(x, str) or x not in names:
            return "not an entry type: " + json_io.dumps(x) + " (" + allnames + ")"
        if x not in out:
            out.append(x)
    o.entry_types_off = out
    return ""


def _level2_mode(v, o):
    if not isinstance(v, str) or v not in ("off", "shadow", "enforce", "require_buyers_strong"):
        return "must be one of off|shadow|enforce|require_buyers_strong"
    o.level2_mode = v
    return ""


def _target_mode(v, o):
    if not isinstance(v, str) or v not in ("", "plan", "realistic"):
        return 'must be one of ""|plan|realistic'
    o.target_mode = "realistic" if v == "realistic" else ""
    return ""


def _confirm_entry(v, o):
    if not isinstance(v, str) or v not in ("off", "on"):
        return "must be one of off|on"
    o.confirm_entry = v == "on"
    return ""


def _add_enabled(v, o):
    # removed: rules cores take one entry per position; the key is refused so an old core file says why
    return "removed: one entry per position (no adding, no scaling in, no averaging down; CHANGELOG D20)"


TRADE_FIELDS = dict([
    num("virtual_cash", 1000, 10000000),
    num("max_position_dollars", 1, 10000000),
    num("max_risk_per_trade", 1, 1000000),
    num("max_daily_loss", 1, 10000000),
    num("max_total_exposure", 1, 100000000),
    integer("max_open_positions", 1, 100),
    integer("max_trades_per_day", 0, 10000),
    integer("max_losses_per_day", 0, 1000),
    integer("max_shares", 1, 100000000),
    num("min_price", 0, 100000),           # 0: no floor
    num("max_price", 0, 10000000),         # 0: no ceiling
    num("min_day_trade_score", 0, 100),
    num("min_entry_reward_risk", 0, 50),
    num("min_stop_pct", 0, 50),
    num("max_stop_pct", 0, 100),
    time_of_day("regular_entry_not_before"),
    time_of_day("entry_end"),
    time_of_day("flatten_at"),
    boolean("extended_hours"),
    time_of_day("pre_entry_not_before"),
    time_of_day("pre_entry_end"),
    time_of_day("post_entry_end"),
    time_of_day("post_flatten_at"),
    time_of_day("pre_list_carry_until"),
    integer("entry_ttl_min", 0, 1440),
    num("entry_ttl_away_pct", 0, 100),
    integer("entry_ttl_hard_min", 0, 1440),
    choice("missed_entry", [("half", "half"), ("refuse", "refuse"), ("full", "full")]),
    custom("add_enabled", _add_enabled),
    boolean("no_reentry_after_stop"),
    num("split_min_reward_risk", 0, 1000),
    boolean("exit_trail"),
    num("trail_activate_r", 0.1, 50),
    num("trail_stop_r", 0, 50),
    integer("trail_closes", 1, 100),
    num("breakeven_at_r", 0, 50),
    custom("plan_side", _plan_side),
    boolean("allow_short"),
    integer("short_max_positions", 1, 100),
    num("short_min_score", 0, 100),
    num("short_size_factor", 0.01, 10),
    num("short_margin_pct", 100, 500),
    custom("hard_to_borrow", _hard_to_borrow),
    custom("etf_deny", _ticker_list("etf_deny")),   # A489
    custom("etf_allow", _ticker_list("etf_allow")),
    integer("trend_bear_frames", 0, 4),
    num("vwap_max_over_pct", 0, 1000),
    num("toxicity_limit", 0, 100),
    integer("tech_entry_choice", 0, 5),   # the technical entry checks (cores/tech_checks.py)
    boolean("tech_entry_news"),
    num("tech_entry_news_max_age_hours", 0, 72),
    custom("tech_checks", _tech_checks),
    integer("tech_macd_fast", 1, 100),
    integer("tech_macd_slow", 2, 200),
    integer("tech_macd_signal", 1, 100),
    integer("tech_breakout_bars", 1, 20),
    num("tech_sar_step", 0.001, 0.5),
    num("tech_sar_max", 0.01, 1),
    integer("tech_vwap_bars", 1, 1000),
    integer("tech_stochrsi_rsi", 2, 100),
    integer("tech_stochrsi_stoch", 2, 100),
    integer("tech_stochrsi_k", 1, 20),
    integer("tech_stochrsi_d", 1, 20),
    num("tech_rsi_min", 0, 100),
    num("tech_rsi_max", 0, 100),
    num("tech_vol_mult", 0, 100),
    choice("entry_price_mode", [("plan", "plan"), ("last", "last")]),
    num("entry_last_pad_pct", 0, 10),
    boolean("halt_cancel"),   # A493
    integer("halt_wait_min", 0, 1440),
    num("ext_min_stop_pct", 0, 50),
    num("ext_stop_atr_mult", 0, 10),
    num("ext_min_reward_risk", 0, 50),
    num("ext_gap_risk_pct", 0, 50),
    integer("max_positions_per_theme", 0, 100),
    boolean("dynamic_positions"),
    num("market_factor_neutral", 0, 1),
    num("market_factor_bearish", 0, 1),
    boolean("short_trap"),
    num("short_trap_target_r", 0.5, 10),
    boolean("news_veto"),
    integer("news_veto_hours", 1, 168),
    choice("news_stale_policy", [("block", "block"), ("allow", "allow")]),
    custom("price_qty_tiers", parse_price_qty_tiers),
    custom("stop_tiers", parse_stop_tiers),
    custom("target_mode", _target_mode),
    custom("confirm_entry", _confirm_entry),
    boolean("confirm_vwap"),
    num("confirm_min_run_pct", 0, 100),
    num("confirm_target_r", 0.5, 20),
    time_of_day("confirm_until"),
    num("confirm_buy_pad_pct", 0, 5),
    num("confirm_stop_buffer_pct", 0, 20),
    num("big_day_gain_pct", 0, 10000),
    num("big_day_gain_pullback_pct", 0, 100),
    num("sub1_min_dollar_volume", 0, 1000000000),
    num("min_avg_dollar_volume_20d", 0, 1e12),
    num("max_order_pct_adv", 0, 100),
    choice("adv20_source", [("feed_then_store", "feed_then_store"), ("feed_only", "feed_only")]),
    num("max_limit_drift_pct", 0, 1000),
    num("max_level_distance_pct", 0, 99),
    num("short_limit_band_pct", 0, 1000),
    boolean("reenter_after_unfilled"),
    boolean("cancel_entries_at_cutoff_live"),
    custom("cancel_entries_at_cutoff_since", _cutoff_since),
    boolean("allow_locate_shorts"),
    time_of_day("borrow_list_warn_after"),
    custom("shortable_check_since", _shortable_since),
    boolean("refuse_mixed_direction"),
    # the manual switches (docs/manual_switches.md): all off by default
    custom("entry_types_off", _entry_types_off),
    boolean("momentum_fade_block"),
    num("momentum_fade_move_pct", 1, 1000),
    integer("momentum_fade_decline_bars", 1, 11),
    num("max_target_r", 0, 100),
    num("max_loss_r", 0, 20),
    boolean("pause_on_major_event"),
    integer("pause_window_min", 1, 120),
    boolean("options_lean_filter"),
    boolean("quote_exits"),   # A214
    integer("quote_max_age_sec", 5, 900),
    boolean("liquidity_floor"),
    boolean("liquidity_floor_refuse"),
    integer("liquidity_window_min", 5, 240),
    integer("liquidity_min_bars", 0, 240),
    num("liquidity_min_dollars", 0, 1000000000),
    custom("level2_mode", _level2_mode),
    integer("level2_max_age_sec", 15, 900),
    num("level2_min_bid_ask_ratio", 1, 100),
])


def valid_name(n):
    """1-40 characters of a-z, 0-9 and _."""
    return isinstance(n, str) and 0 < len(n) <= 40 and all(c.isascii() and (c.islower() or c.isdigit() or c == "_") for c in n)


def _ai_model(v, o):
    if not isinstance(v, str) or not v or len(v.encode("utf-8")) > 80:
        return "must be a model name"
    o.model = v
    return ""


def _prompt_file(attr):
    def set_(v, o):
        if not isinstance(v, str) or not v or "/" in v:
            return "must be a file name in cpp/prompts"
        setattr(o, attr, v)
        return ""
    return attr, set_


def _prompt_note(v, o):
    if not isinstance(v, str) or len(v.encode("utf-8")) > 1000:
        return "must be a text of at most 1000 characters"
    o.prompt_note = v
    return ""


def _memory_share_from(v, o):
    if not isinstance(v, list) or len(v) > 20:
        return "must be a list of up to 20 core names"
    out = []
    for x in v:
        if not isinstance(x, str) or not valid_name(x):
            return "must be a list of core names (a-z, 0-9, _)"
        out.append(x)
    o.memory_share_from = out
    return ""


AI_BACKENDS = ("live", "api", "recorded", "stub")


def _hold_call_times(v, o):
    if not isinstance(v, list) or len(v) > 40:
        return 'must be a list of up to 40 times "HH:MM"'
    out = []
    for x in v:
        m = cal.parse_hhmm(x) if isinstance(x, str) else -1
        if m < 0:
            return 'must be "HH:MM"'
        if out and m <= out[-1]:
            return "must be in the order of the day"
        out.append(m)
    o.hold_call_times = out
    return ""


def _ai_backend(v, o):
    """live | api | recorded | stub. The twin calls no AI model, so "live" (an AI CLI) and "api" (an AI API, the
    engine's vendor transport not shipped) run as a stub too. Any other text (a backend
    named in the engine's own core files) loads as the stub; load_core_config adds a warning that names it."""
    if not isinstance(v, str) or not v:
        return "must be one of " + "|".join(AI_BACKENDS)
    o.backend = v if v in AI_BACKENDS else "stub"
    if v not in AI_BACKENDS:
        o.unknown_backend = v
    return ""


AI_FIELDS = dict([
    custom("backend", _ai_backend),
    custom("model", _ai_model),
    integer("timeout_sec", 10, 3600),
    integer("every_min", 1, 240),
    integer("every_min_ext", 1, 240),
    integer("hold_every_min", 0, 390),
    custom("hold_call_times", _hold_call_times),
    integer("wake_gap_min", 0, 240),
    num("max_cost_usd_per_day", 0, 500),
    num("timeout_cost_usd", 0, 50),
    num("price_in_usd_per_mtok", 0, 1000),
    num("price_out_usd_per_mtok", 0, 1000),
    integer("entry_ttl_min", 1, 1440),
    num("marketable_pct", 0, 5),
    time_of_day("window_start"),
    time_of_day("window_end"),
    _prompt_file("prompt_file"),
    custom("prompt_note", _prompt_note),
    boolean("own_short_levels"),
    boolean("memory"),
    time_of_day("review_at"),
    _prompt_file("review_prompt_file"),
    integer("max_notes_kb", 1, 256),
    integer("max_setups_kb", 1, 256),
    integer("memory_trades_in_context", 0, 500),
    custom("memory_share_from", _memory_share_from),
])


def _start_day(v, o):
    if not isinstance(v, str) or (v and cal.parse_date(v) is None):
        return 'must be "YYYY-MM-DD" or ""'
    o.start_day = v
    return ""


def _stop_rule(v, o):
    if not isinstance(v, str) or v not in ("", "plan", "wider", "disaster"):
        return 'must be "plan", "wider", "disaster" or "" (the book\'s own)'
    o.stop_rule = v
    return ""


def _book(v, o):
    if not isinstance(v, str) or v not in ("tam", "fam", ""):
        return 'must be "tam", "fam" or ""'
    o.book = v
    return ""


HOLD_FIELDS = dict([
    num("virtual_cash", 1000, 10000000),
    num("plan_dollars", 10, 10000000),
    integer("max_open_plans", 1, 200),
    num("max_exposure", 1, 100000000),
    num("min_price", 0, 100000),
    num("buy_pad_pct", 0, 20),
    num("sell_pad_pct", 0, 20),
    custom("start_day", _start_day),
    time_of_day("open_at"),
    integer("close_delay_min", 1, 239),
    boolean("extended_hours"),
    boolean("sell_on_drop"),
    boolean("manual_buys"),
    boolean("average_down"),
    custom("stop_rule", _stop_rule),
    num("stop_wider_mult", 1, 5),
    num("disaster_stop_pct", 5, 60),
    custom("book", _book),
])


def _memory_keys(v, o):
    names = MEMORY_KEY_NAMES
    all_ = "|".join(names)
    if not isinstance(v, list) or not v or len(v) > len(names):
        return "must be a list of 1 or more of " + all_
    k = []
    for x in v:
        if not isinstance(x, str) or x not in names:
            return "must be a list of 1 or more of " + all_
        if x in k:
            return "lists " + x + " twice"
        k.append(x)
    o.keys = k
    return ""


MEMORY_FIELDS = dict([
    boolean("enabled"),
    choice("mode", [("shadow", "shadow"), ("enforce", "enforce")]),
    integer("lookback_days", 1, 3650),
    integer("min_samples", 1, 100000),
    num("min_win_rate", 0, 1),
    num("min_avg_r", -100, 100),
    choice("action", [("skip", "skip"), ("half_size", "half_size")]),
    custom("keys", _memory_keys),
])

LIVE_FIELDS = dict([
    num("max_drawdown_from_peak", 0, 10000000),
    integer("max_orders_per_minute", 0, 1000),
    integer("max_orders_per_day", 0, 100000),
])


def _ladder_pct(v, o):
    bad = "must be a list of 1 to 10 percents from 0 to 20, each at or over the one before"
    if not isinstance(v, list) or not v or len(v) > 10:
        return bad
    r = []
    for e in v:
        if not _is_num(e):
            return bad
        d = float(e)
        if not math.isfinite(d) or d < 0 or d > 20 or (r and d < r[-1]):
            return bad
        r.append(d)
    o.ladder_pct = r
    return ""


EXT_EXIT_FIELDS = dict([
    boolean("reprice"),
    num("slippage_pct", 0, 20),
    num("band_pct", 1, 50),
    integer("ladder_sec", 10, 600),
    custom("ladder_pct", _ladder_pct),
    num("final_pct", 0, 20),
    num("final_cents", 0, 1),
    integer("final_lead_sec", 0, 600),
])


def _regime_list(attr):
    def set_(v, o):
        if not isinstance(v, list):
            return "must be a list of bull, neutral, bear"
        r = []
        for x in v:
            if not isinstance(x, str):
                return "must be a list of bull, neutral, bear"
            if x not in ("bull", "neutral", "bear"):
                return 'unknown regime "' + x + '" (bull, neutral, bear)'
            if x not in r:
                r.append(x)
        setattr(o, attr, r)
        return ""
    return attr, set_


SIMPLE_FIELDS = dict([
    num("min_reward_risk", 0, 20),
    num("max_target_r", 0.5, 20),
    num("partial_r", 0.1, 20),
    num("min_price", 0, 100000),
    time_of_day("last_long_entry"),
    integer("max_losses_per_day", 0, 1000),
    num("breakeven_r", 0, 20),
    time_of_day("flatten_at"),
    _regime_list("long_regimes"),
    _regime_list("short_regimes"),
    choice("regime_mode", [("enforce", "enforce"), ("shadow", "shadow")]),
    integer("max_cores_per_ticker", 0, 100),
    choice("short_levels", [("plan", "plan"), ("own", "own")]),
    num("stop_atr_mult", 0, 10),
    boolean("stop_over_day_high"),
    num("stop_high_buffer_atr", 0, 5),
    num("target_atr_mult", 0.1, 20),
    num("short_min_stop_pct", 0, 100),
    num("short_low_price", 0, 100000),
    num("short_low_price_size", 0.05, 1),
])


def apply_fields(obj, fields, where, out, errors):
    """Apply every key of obj (in sorted key order, as the engine reads JSON) to out; an unknown key or a refused value
    adds its reason to errors."""
    if not isinstance(obj, dict):
        errors.append(where + " must be an object")
        return
    for k in sorted(obj):
        f = fields.get(k)
        if f is None:
            errors.append(where + "." + k + ": unknown setting")
            continue
        why = f(obj[k], out)
        if why:
            errors.append(where + "." + k + ": " + why)


CREDENTIAL_WORDS = ("secret", "token", "password", "passwd", "api_key", "apikey", "private_key", "credential")


def credential_key(k):
    """A key that names a credential: never allowed in a core file (keys live in an encrypted key store)."""
    s = "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in k)
    if any(w in s for w in CREDENTIAL_WORDS):
        return True
    return len(s) > 4 and s.endswith("_key")


def scan_credentials(j, path, errors):
    if not isinstance(j, dict):
        return
    for k in sorted(j):
        p = k if not path else path + "." + k
        if credential_key(k):
            errors.append(p + ": credentials never go in core.json")
        scan_credentials(j[k], p, errors)


TOP_KEYS = ("name", "enabled", "description", "run_mode", "model", "settings", "ai", "osa_core", "hold", "memory",
            "simple", "edge", "broker", "live", "ext_exit", "regime", "regime_filter", "prod_regime_filter",
            "auto_pause_after_red_weeks")


def load_core_config(j):
    """(CoreConfig, []) or (None, every reason) for a core.json object."""
    errors = []
    if not isinstance(j, dict):
        return None, ["core.json must be a JSON object"]
    scan_credentials(j, "", errors)
    c = CoreConfig()
    for k in sorted(j):
        if k not in TOP_KEYS:
            errors.append(k + ": unknown key")
    if not valid_name(j.get("name")):
        errors.append("name: must be 1-40 characters of a-z, 0-9 and _")
    else:
        c.name = j["name"]
    if "enabled" in j and not isinstance(j["enabled"], bool):
        errors.append("enabled: must be true or false")
    else:
        c.enabled = j.get("enabled", True)
    if "osa_core" in j:
        oc = j["osa_core"]
        if not isinstance(oc, str) or (oc and not valid_name(oc)):
            errors.append('osa_core: must be an old_osa core name (a-z, 0-9, _) or ""')
        else:
            c.osa_core = oc
    if "regime" in j:
        r = j["regime"] if isinstance(j["regime"], str) else ""
        if r not in ("bull", "bear", "neutral", "any"):
            errors.append("regime: must be one of bull|bear|neutral|any")
        else:
            c.regime = r
    if "regime_filter" in j:
        r = j["regime_filter"] if isinstance(j["regime_filter"], str) else ""
        if r not in ("shadow", "enforce"):
            errors.append("regime_filter: must be one of shadow|enforce")
        else:
            c.regime_filter = r
    if "prod_regime_filter" in j:
        r = j["prod_regime_filter"] if isinstance(j["prod_regime_filter"], str) else ""
        if r not in ("shadow", "enforce"):
            errors.append("prod_regime_filter: must be one of shadow|enforce")
        else:
            c.prod_regime_filter = r
    if "auto_pause_after_red_weeks" in j:
        why = integer("auto_pause_after_red_weeks", 0, 52)[1](j["auto_pause_after_red_weeks"], c)
        if why:
            errors.append("auto_pause_after_red_weeks: " + why)
    if "description" in j:
        if not isinstance(j["description"], str):
            errors.append("description: must be text")
        else:
            c.description = j["description"]
    rm = j["run_mode"] if isinstance(j.get("run_mode"), str) else "virtual"
    if rm in RUN_MODES:
        c.run_mode = rm
    else:
        errors.append("run_mode: must be virtual, paper or live")
    if "broker" in j:
        b = parse_broker_name(j["broker"]) if isinstance(j["broker"], str) else None
        if b is None:
            errors.append("broker: must be virtual, alpaca, webull, schwab or tradestation")   # no-feeds-ok: broker names
        else:
            c.broker = b
    mt = j["model"] if isinstance(j.get("model"), str) else ""
    if mt in MODELS:
        c.model = mt
    else:
        errors.append("model: must be sip_rules, simple_rules, ai_trader, tam_rules, fam_rules, hold_ai or edge_rules")
    if c.model == "edge_rules":   # the rules are constants in the code: the block only names the setup
        e = j.get("edge")
        if isinstance(e, dict) and len(e) == 1 and isinstance(e.get("setup"), str):
            c.edge_setup = e["setup"]
        if c.edge_setup not in ("index_trend", "runner_short"):
            errors.append('edge: an edge_rules core needs its edge block, {"setup": "index_trend" | "runner_short"} '
                          "and nothing else")
        if c.run_mode != "virtual":
            errors.append("run_mode: an edge_rules core runs virtual only")
    elif "edge" in j:
        errors.append("edge: only an edge_rules core has an edge block")
    hold = is_hold_model(c.model)
    if hold and "settings" in j:
        errors.append("settings: a hold core (tam_rules / fam_rules / hold_ai) has a hold block, not settings")
    elif "settings" in j:
        apply_fields(j["settings"], TRADE_FIELDS, "settings", c.trade, errors)
    if "hold" in j:
        if not hold:
            errors.append("hold: only a tam_rules / fam_rules / hold_ai core has a hold block")
        else:
            apply_fields(j["hold"], HOLD_FIELDS, "hold", c.hold, errors)
    elif hold:
        errors.append("hold: a tam_rules / fam_rules / hold_ai core needs its hold block")
    if "ai" in j:
        if not is_ai_model(c.model):
            errors.append("ai: only an ai_trader or hold_ai core has an ai block")
        else:
            apply_fields(j["ai"], AI_FIELDS, "ai", c.ai, errors)
            unknown = c.ai.__dict__.pop("unknown_backend", None)
            if unknown is not None:
                c.warnings.append('ai.backend: "%s" is not a backend of this twin (live, api, recorded, stub): loaded as '
                                  "the stub, which calls no AI model" % unknown)
            if c.ai.backend == "api":
                # the api backend: a day AI core only; its cost comes from the token prices, so both are required
                if c.model != "ai_trader":
                    errors.append("ai: backend api is for an ai_trader core only")
                if c.ai.price_in_usd_per_mtok <= 0 or c.ai.price_out_usd_per_mtok <= 0:
                    errors.append("ai: backend api needs price_in_usd_per_mtok and price_out_usd_per_mtok over 0 (the "
                                  "daily cost cap counts its cost)")
                if not re.match(r"^[a-z0-9.-]*$", c.ai.model):
                    errors.append("ai: an api model name is a-z, 0-9, . and - only")
    # hold_ai's own prompt unless its ai block names one
    if c.model == "hold_ai" and not (isinstance(j.get("ai"), dict) and "prompt_file" in j["ai"]):
        c.ai.prompt_file = "hold_plan.md"
    if c.model == "simple_rules" and isinstance(j.get("settings"), dict):
        for k in SIMPLE_OWNED_KEYS:
            if k in j["settings"]:
                errors.append("settings." + k + ": a simple_rules core sets this in its simple block")
    if "simple" in j:
        if c.model != "simple_rules":
            errors.append("simple: only a simple_rules core has a simple block")
        else:
            apply_fields(j["simple"], SIMPLE_FIELDS, "simple", c.simple, errors)
    if c.model == "simple_rules":
        # the simple block owns these trade settings
        sm = c.simple
        c.trade.min_entry_reward_risk = 0.0
        c.trade.min_price = sm.min_price
        c.trade.entry_end = sm.last_long_entry
        c.trade.max_losses_per_day = sm.max_losses_per_day
        c.trade.breakeven_at_r = sm.breakeven_r
        c.trade.flatten_at = sm.flatten_at
        c.trade.extended_hours = False
        c.trade.split_min_reward_risk = 0.0
        c.trade.exit_trail = False
        if sm.partial_r >= sm.max_target_r:
            errors.append("simple: partial_r must be under max_target_r")
        if sm.short_levels == "own" and sm.stop_atr_mult <= 0 and not sm.stop_over_day_high:
            errors.append("simple: short_levels own needs stop_atr_mult > 0 or stop_over_day_high")
    if "memory" in j:
        # hold_ai: allowed and inert
        if not is_sip_rules_model(c.model) and not is_hold_model(c.model):
            errors.append("memory: only a sip_rules / simple_rules / tam_rules / fam_rules core has a memory block (trade_memory)")
        else:
            apply_fields(j["memory"], MEMORY_FIELDS, "memory", c.memory, errors)
    elif is_hold_model(c.model):
        c.memory.enabled = False   # a hold core looks up and records only with a memory block (opt in)
    if c.memory.mode == "enforce" and (is_hold_model(c.model) or c.trade.plan_side == "short"):
        errors.append("memory: mode enforce is not available on " + ("a hold core" if is_hold_model(c.model) else "the short side")
                      + " (shadow only)")
    if "live" in j:
        if c.run_mode == "virtual":
            errors.append("live: only a paper / live core has a live block")
        else:
            apply_fields(j["live"], LIVE_FIELDS, "live", c.live, errors)
    if "ext_exit" in j:
        if hold:
            errors.append("ext_exit: a hold core (tam_rules / fam_rules / hold_ai) has no extended-hours exit")
        else:
            apply_fields(j["ext_exit"], EXT_EXIT_FIELDS, "ext_exit", c.ext_exit, errors)
    if c.run_mode != "virtual":
        if hold:
            errors.append("run_mode: a hold core (tam_rules / fam_rules / hold_ai) runs virtual only in this build")
        if c.broker == "virtual":
            errors.append("broker: a paper / live core names its broker account (alpaca, webull, schwab or tradestation)")   # no-feeds-ok
        elif c.run_mode == "paper" and not broker_has_paper(c.broker):
            errors.append("run_mode: " + c.broker + " has no paper account: run virtual or live")
    elif c.broker != "virtual":
        errors.append("broker: a virtual core trades on the virtual broker (a broker account needs run_mode paper or live)")
    # cross-field checks
    t = c.trade
    if t.min_price > 0 and t.max_price > 0 and t.min_price >= t.max_price:
        errors.append("settings: min_price must be under max_price")
    if t.pre_list_carry_until != 0 and (t.pre_list_carry_until <= 570 or t.pre_list_carry_until > 960):
        errors.append("settings: pre_list_carry_until must be 00:00 (off) or after 09:30, at most 16:00")
    if t.regular_entry_not_before < 570 or t.regular_entry_not_before >= t.entry_end:
        errors.append("settings: regular_entry_not_before must be at or after 09:30 and before entry_end")
    if t.entry_end > t.flatten_at:
        errors.append("settings: entry_end must not be after flatten_at")
    if t.flatten_at > 959:
        errors.append("settings: flatten_at must be before 16:00")
    if t.max_stop_pct > 0 and t.min_stop_pct > t.max_stop_pct:
        errors.append("settings: min_stop_pct over max_stop_pct")
    if t.max_risk_per_trade > t.max_position_dollars:
        errors.append("settings: max_risk_per_trade over max_position_dollars")
    # the manual switches: a value so small it would close or cap at the entry itself is a typo, not a rule
    if 0 < t.max_target_r < 0.5:
        errors.append("settings: max_target_r must be 0 (off) or at least 0.5")
    if t.max_target_r > 0 and t.min_entry_reward_risk > t.max_target_r:
        errors.append("settings: max_target_r under min_entry_reward_risk (every entry would be refused)")
    if 0 < t.max_loss_r < 0.5:
        errors.append("settings: max_loss_r must be 0 (off) or at least 0.5")
    if t.liquidity_min_bars > t.liquidity_window_min:
        errors.append("settings: liquidity_min_bars must not be over liquidity_window_min (one bar a minute at most)")
    if t.plan_side == "short" and not t.allow_short:
        errors.append("settings: plan_side short needs allow_short true")
    if t.plan_side == "short" and not is_sip_rules_model(c.model):
        errors.append("settings: plan_side short is for a sip_rules / simple_rules core")
    if t.news_veto and t.news_stale_policy == "":
        errors.append("settings: news_stale_policy (block|allow) is required when news_veto is on")
    if c.model == "ai_trader" and c.ai.window_start >= c.ai.window_end:
        errors.append("ai: window_start must be before window_end")
    if is_ai_model(c.model) and (c.ai.review_at < 960 or c.ai.review_at >= 1200):
        errors.append("ai: review_at must be after the close, from 16:00 to 19:59")
    if is_ai_model(c.model) and c.name in c.ai.memory_share_from:
        errors.append("ai: memory_share_from must not name the core itself")
    if hold:
        h = c.hold
        if h.plan_dollars > h.max_exposure:
            errors.append("hold: plan_dollars over max_exposure")
        if (c.model == "tam_rules" and h.book == "fam") or (c.model == "fam_rules" and h.book == "tam"):
            errors.append('hold: book must be the model\'s own (' + ("tam" if c.model == "tam_rules" else "fam") + ') or ""')
        if h.open_at < 240 or h.open_at > 900:
            errors.append("hold: open_at must be from 04:00 to 15:00 (the morning step)")
    if errors:
        return None, errors
    if c.run_mode != "virtual":
        apply_live_ceilings(c.trade)
    return c, []


def load_core_file(path):
    """(CoreConfig, []) or (None, reasons) for a core.json file."""
    j, why = json_io.read_json(path)
    if j is None:
        return None, [why]
    return load_core_config(j)


def load_hold_settings(j):
    """(HoldSettings, []) or (None, reasons) for a hold block alone."""
    errors = []
    x = HoldSettings()
    apply_fields(j, HOLD_FIELDS, "hold", x, errors)
    if errors:
        return None, errors
    return x, []


def trade_settings_json(t):
    """The trade settings as JSON (for journals and the AI context)."""
    return {"virtual_cash": t.virtual_cash, "max_position_dollars": t.max_position_dollars,
            "max_risk_per_trade": t.max_risk_per_trade, "max_daily_loss": t.max_daily_loss,
            "max_total_exposure": t.max_total_exposure, "max_open_positions": t.max_open_positions,
            "max_trades_per_day": t.max_trades_per_day, "max_losses_per_day": t.max_losses_per_day,
            "min_price": t.min_price, "max_price": t.max_price, "min_entry_reward_risk": t.min_entry_reward_risk,
            "min_stop_pct": t.min_stop_pct, "max_stop_pct": t.max_stop_pct, "entry_end": cal.hhmm(t.entry_end),
            "flatten_at": cal.hhmm(t.flatten_at), "extended_hours": t.extended_hours,
            "pause_on_major_event": t.pause_on_major_event, "pause_window_min": t.pause_window_min,
            "options_lean_filter": t.options_lean_filter}


def ext_exit_settings_json(e):
    return {"reprice": e.reprice, "slippage_pct": e.slippage_pct, "band_pct": e.band_pct, "ladder_sec": e.ladder_sec,
            "ladder_pct": list(e.ladder_pct), "final_pct": e.final_pct, "final_cents": e.final_cents,
            "final_lead_sec": e.final_lead_sec}


def hold_settings_json(h):
    j = {"virtual_cash": h.virtual_cash, "plan_dollars": h.plan_dollars, "max_open_plans": h.max_open_plans,
            "max_exposure": h.max_exposure, "min_price": h.min_price, "buy_pad_pct": h.buy_pad_pct,
            "sell_pad_pct": h.sell_pad_pct, "start_day": h.start_day, "open_at": cal.hhmm(h.open_at),
            "close_delay_min": h.close_delay_min, "sell_on_drop": h.sell_on_drop, "manual_buys": h.manual_buys,
            "book": h.book, "average_down": h.average_down, "stop_rule": h.stop_rule,
            "stop_wider_mult": h.stop_wider_mult, "disaster_stop_pct": h.disaster_stop_pct}
    if h.extended_hours:
        j["extended_hours"] = True
    return j


def simple_settings_json(s):
    return {"min_reward_risk": s.min_reward_risk, "max_target_r": s.max_target_r, "partial_r": s.partial_r,
            "min_price": s.min_price, "last_long_entry": cal.hhmm(s.last_long_entry),
            "max_losses_per_day": s.max_losses_per_day, "breakeven_r": s.breakeven_r,
            "flatten_at": cal.hhmm(s.flatten_at), "long_regimes": list(s.long_regimes),
            "short_regimes": list(s.short_regimes), "regime_mode": s.regime_mode,
            "max_cores_per_ticker": s.max_cores_per_ticker, "short_levels": s.short_levels,
            "stop_atr_mult": s.stop_atr_mult, "stop_over_day_high": s.stop_over_day_high,
            "stop_high_buffer_atr": s.stop_high_buffer_atr, "target_atr_mult": s.target_atr_mult,
            "short_min_stop_pct": s.short_min_stop_pct, "short_low_price": s.short_low_price,
            "short_low_price_size": s.short_low_price_size}


def copy_config(c):
    return copy.deepcopy(c)
