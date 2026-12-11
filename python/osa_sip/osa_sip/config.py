# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Settings and the ~/osa_data directory layout of OSA SIP."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'
FILE_STAMP_FORMAT = '%Y%m%d_%H%M%S'
CSS_DIR_NAME = 'css'

# Ticker symbols accepted on the command line and in watch lists
TICKER_PATTERN = re.compile(r'^[A-Z0-9][A-Z0-9.\-=^]{0,19}$')

# Finviz screener tables joined by ticker for the candidate list (finvizfinance views)
FINVIZ_TABLES = ('overview', 'technical', 'performance', 'ownership')
# Yahoo predefined screens used when Finviz is unavailable
YAHOO_SCREENS = ('most_actives', 'day_gainers', 'day_losers', 'small_cap_gainers')


# The Finviz download scripts of this repository (python/get_market_data). The free finvizfinance
# scraper, and the Finviz Elite CSV export (subscription), used when an auth token is set.
_MARKET_DATA = Path(__file__).resolve().parents[2] / 'get_market_data'
FINVIZ_SCRIPT = _MARKET_DATA / 'finvizfinance' / 'get_finvizfinance_stock_table.py'
FINVIZ_ELITE_SCRIPT = _MARKET_DATA / 'finvizelite' / 'get_finvizelite_stock_table.py'


def default_data_dir() -> Path:
    """$OSA_DATA (or $OSAdata from bash/env/set_vars.sh) when set, else ~/osa_data."""
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()


def normalize_ticker(text: str) -> str:
    """Upper case and validate a ticker symbol. Raises ValueError for anything else."""
    symbol = text.strip().upper()
    if not TICKER_PATTERN.match(symbol):
        raise ValueError(f"invalid ticker symbol: {text!r}")
    return symbol


@dataclass
class Paths:
    """Every directory OSA SIP reads or writes."""
    root: Path

    @property
    def logs(self) -> Path:
        return self.root / 'logs'

    @property
    def sip(self) -> Path:
        return self.root / 'screeners' / 'sip'

    @property
    def reports(self) -> Path:
        return self.sip / 'reports'

    @property
    def archive(self) -> Path:
        return self.reports / 'archive'

    @property
    def charts(self) -> Path:
        """Day trade intraday charts (served to the website; archived copies under archive/charts)."""
        return self.reports / 'charts'

    @property
    def quotes(self) -> Path:
        """Finviz 5 minute quote ticks (the home-grown intraday OHLC source), one file per day."""
        return self.sip / 'quotes'

    @property
    def watchlists(self) -> Path:
        return self.sip / 'watchlists'

    @property
    def css(self) -> Path:
        return self.sip / CSS_DIR_NAME

    @property
    def validation(self) -> Path:
        """Validation backtests, the learning database and the confidence model."""
        return self.sip / 'validation'

    @property
    def market_data(self) -> Path:
        """Finviz table downloads, shared with automate/download_finvizfinance_table.sh."""
        from osa_sip.var_paths import tree               # var/stock_market_data (proc/ before 2026-11-02n)
        return tree('market_data', self.root)

    @property
    def all_stocks(self) -> Path:
        """OSA TAM reports: a candidate links to its TAM report when there is one."""
        return self.root / 'all_stocks'

    def create(self) -> None:
        for path in (self.logs, self.reports, self.archive, self.charts, self.archive / 'charts',
                     self.quotes, self.watchlists / 'archive', self.css, self.validation / 'archive',
                     self.market_data):
            path.mkdir(parents=True, exist_ok=True)


# Settings that are secrets: never written to a file (snapshots, run settings records, run inputs) or a log
SECRET_SETTINGS = ('finviz_auth',)


def settings_record(settings) -> dict:
    """The settings as a dict for a file, without the secrets (SECRET_SETTINGS)."""
    import dataclasses as _dc
    d = _dc.asdict(settings) if _dc.is_dataclass(settings) else dict(settings or {})
    for k in SECRET_SETTINGS:
        d.pop(k, None)
    return d


@dataclass
class Settings:
    """Screen and scoring settings. The defaults match the command line defaults."""
    # Candidate list
    source: str = 'auto'                 # auto (Finviz -> Nasdaq -> Yahoo), finviz, nasdaq, yahoo, seed, none
    finviz_tables: tuple = FINVIZ_TABLES
    finviz_avg_volume: str = 'Over 2M'   # Finviz "Average Volume" filter
    finviz_max_age: float = 4.0          # hours a downloaded Finviz table is reused
    finviz_script: str = str(FINVIZ_SCRIPT)
    finvizelite_script: str = str(FINVIZ_ELITE_SCRIPT)
    finviz_auth: str = ''                # Finviz Elite auth token: use the Elite CSV export, not scraping
    seed_file: str = ''                  # seed watch-list file for --source seed (default: watchlists/sip_seed.txt)
    finviz_sleep: float = 2.0            # seconds between the script's requests (one per table and exchange)
    finviz_retries: int = 3              # retries of a blocked or failed request
    finviz_retry_wait: float = 60.0      # seconds before the first retry, doubled each time
    finviz_timeout: float = 3600.0       # seconds the whole download may take
    yahoo_screens: tuple = YAHOO_SCREENS
    yahoo_count: int = 100
    include_etfs: bool = False
    min_price: float = 1.0
    news_min_price: float = 0.01        # news hot picks (explode / up_lot news) are listed down to this price
    max_price: float = 0.0               # 0: no upper limit
    min_avg_volume: float = 1_000_000
    candidates: int = 50                 # best pre-screened stocks that get the full analysis
    # Movers screen: a second Finviz Elite pass with a LOWER average-volume floor, so stocks that are
    # only active TODAY (pre-market gappers, news runners) enter the universe even when their 20-day
    # average volume is under the main floor. A relative-volume bar keeps it to today's active names,
    # and movers are exempt from the main min_avg_volume floor in the pre-screen. The $1 price floor
    # (movers_min_price) is a separate knob from min_price so it can be lowered for movers later
    # without changing the main universe.
    movers_screen: bool = True
    movers_avg_volume: str = 'Over 300K'   # Finviz average-volume floor for the movers pass
    movers_min_rel_volume: float = 1.5     # keep movers trading at least this many x their average today
    movers_min_price: float = 1.0          # price floor for movers (framework knob; lower for sub-$1 later)
    movers_top: int = 25                   # gainers shown on each dedicated pre/intraday/post list
    movers_min_change: float = 0.02        # a stock must be up at least this much to make a gainers list
    # Gainers screen: a dedicated Finviz Elite pass that screens the WHOLE market for the session's
    # gainers (up >= movers_min_change), sorted by change, with low price/volume floors - so an
    # extended-hours runner that never entered the main universe (its regular-session volume was too
    # low) still shows on the pre/post gainers lists. Off (--no-gainers) falls back to ranking the
    # main universe by change.
    gainers_screen: bool = True
    # The Finviz Elite exports' countries (universe, movers, gainers): auto = every company on NASDAQ / NYSE / AMEX
    # with the Elite export, US only with the free finvizfinance scrape; usa = geo_usa (as before 11/02); all.
    finviz_countries: str = 'auto'
    gainers_avg_volume: str = 'Over 100K'  # low average-volume floor, to catch smaller gappers/runners
    gainers_min_price: float = 1.0         # price floor for the gainers screen (and the lists' floor for its gainers)
    # The Alpaca SIP gainers scan (alpaca_gainers.py): every US-listed stock from SIP snapshots, foreign / ADR and
    # sub-$1 included, merged with the Finviz gainers. Off by default (the owner turns it on: --alpaca-gainers).
    alpaca_gainers: bool = False
    alpaca_gainers_min_price: float = 0.01
    alpaca_gainers_min_dollar_volume: float = 250000.0   # session $ volume (1 minute bars since the session start)
    alpaca_gainers_max_spread_pct: float = 5.0           # the latest quote's spread, % of the mid (0: no check)
    alpaca_gainers_top: int = 40                         # the best movers given their session volume
    bar_cache: bool = True                               # the Alpaca scan keeps its 1-minute bars in the shared bar cache
    alpaca_losers: bool = True                           # with alpaca_gainers: the session's biggest losers too (files only)
    # After 4 PM Finviz's Change column is still the regular session's move, so the after-hours gainers
    # come from the export's After-Hours Change / Close / Volume columns instead (afterhours_gainers);
    # a stock needs this many shares traded after the close to count (a few odd lots are not a move)
    afterhours_min_volume: float = 10000
    # Analysis
    history: str = '1y'
    min_bars: int = 60
    fresh_bars: int = 5                  # a SAR flip or MACD cross this recent is a fresh signal
    news_days: int = 3
    min_score: float = 50.0              # SIP score needed for LONG WATCH / SHORT WATCH
    list_min_score: float = 30.0         # SIP score needed to be in a top list at all
    top: int = 10
    show_swing_lists: bool = False   # SIP is day-trade-first; True re-adds the top-10 long/short lists
    # Day trade top list
    daytrade_top: int = 10
    daytrade_candidates: int = 25       # best stocks that get 5 minute pre-market / after hours bars
    daytrade_mover_bars: int = 10       # most-active movers that ALSO get bars, so gappers can earn a spot
    daytrade_gainers: int = 40          # biggest session gainers (gainers screen) analyzed and given bars (the gainer
                                        # cut; 20 before 11/06, personal chose 40: AXTQ / ULH / KPTI / ASTN ranked 25-36).
                                        # Rollback without a code change: "--daytrade-gainers", "20" in the SIP manager's
                                        # extra_args (the runs, the C++ run via the run inputs, proc_check and the fast
                                        # gainers pass all follow it). proc_check.DEFAULT_GAINERS and the C++ fallback in
                                        # cpp/osa_sip_run/sip_run_select.h equal this (tests/test_fast_gainers.py)
    daytrade_gainer_slots: int = 5      # spots held on the list for the biggest pre-market / after-hours gainers
    session_gainer_slots: int = -1      # the same on the pre-market / after-hours session lists; -1 = daytrade_gainer_slots
    session_gainer_min_move: float = 0.20   # a session list gainer spot: a gainers screen stock up this much in the session
    daytrade_min_score: float = 30.0
    # The news hot list (python/osa_news hot.py): its up-rated items (explode, up_lot) published in the last
    # news_hot_max_age_min are analyzed every run even when no screen found the stock, and up to
    # daytrade_news_slots of them that have a plan scoring at least news_hot_min_score hold a spot on the day
    # trade list and the session lists; a stock with fresh down_lot / dumped news is kept off them
    # (news_hot_block_down). news_hot False: none of it.
    news_hot: bool = True
    daytrade_news_slots: int = 3
    news_hot_max_age_min: int = 240
    # profile fields (ticker.info) from Finviz Elite instead of Yahoo (profile_source.py): 'yahoo' (default) | 'finviz'
    profile_source: str = 'yahoo'
    # the external data feeds (bars, the universe) through the C++ fetchers (cpp_fetch.py): 'cpp' (default, as PROD's
    # sip_settings_defaults.h since 11/20; the Python fetchers stay the automatic fallback) | 'python'
    fetch_source: str = 'cpp'
    # the movers pass and the gainers screen each with their own Finviz exports (24 requests) instead of one shared (12)
    separate_finviz_exports: bool = False
    # the model's live rules (model_params.py: the core's params file), set by each run; None = the defaults
    model_params: dict | None = None
    # the day trade ETF rule (etf_policy.py): the nightly fast 3x list as this run read it ({'file', 'generated',
    # 'age_hours', 'selected', 'error'}) and the reviewed ETF leverage overrides; set by each run, None = not read
    etf_effective: dict | None = None
    etf_overrides: dict | None = None
    # the premium list (premium_policy.py): the nightly premium_effective.json as this run read it (etf_effective's
    # shape); set by each run, None = not read
    premium_effective: dict | None = None
    # employees as evidence (employees.py, design rule 11/14): the counts this run read from the nightly facts cache and
    # the Yahoo profile disk cache ({'generated', 'symbols': {SYM: [employees, source, as_of]}}); set by each run,
    # None = none read (no Employees columns). tiny_staff = employees < tiny_staff_max_employees (any sector);
    # tiny_lab = tiny_staff and Healthcare biotech / pharma / drug makers (the same threshold). Evidence only.
    employees_effective: dict | None = None
    tiny_staff_max_employees: int = 50
    # crowdfunded origin as evidence (crowdfunding.py, design rule 11/14): the nightly SEC EDGAR cache as this run read it
    # ({'generated', 'cache_updated', 'symbols': {SYM: [crowdfunded, forms, first, last, as_of]}}, the run's names
    # only); set by each run, None = none read (no Crowdfunded_Origin columns). Evidence only.
    crowdfunding_effective: dict | None = None
    # the shared market regime (market_regime.py) as this run read it; None = no regime file
    market_regime: dict | None = None
    # The macro calendar (python/osa_macro, docs/automation/osa_macro.md): pipeline.run records the run's day events
    # (macro_record: {day, events, tag, surprise, pre_event, pre_score_factor}; snapshots and the C++ run inputs keep
    # it, so osa_sip_run tags the same rows). macro_tag: the Macro_Event / Macro_Surprise list columns;
    # macro_list_events: which events ('true' = the calendar's enabled types: CPI, FOMC); macro_pre_score_factor:
    # the pre-market Session_Score x this before a pre-market release still ahead (CPI 08:30; 1 = off, the default)
    macro_tag: bool = True
    macro_list_events: str = 'true'
    macro_pre_score_factor: float = 1.0
    macro_record: dict | None = None
    profile_avg_volume: str = 'Over 50K'     # the Finviz profile table's average volume floor (every country)
    profile_exchanges: str = ''              # its exchanges ('' = the download script's default; ALL = one export of
                                             # every listing, Cboe too). Widened (Any / ALL) unless the file
                                             # var/osa_sip_run_cpp/profile_wide.off (profile_source.wide_on)
    finviz_exchanges: str = ''               # the Elite download script's --exchanges ('' = its default)
    news_hot_min_score: float = 35.0
    news_hot_block_down: bool = True
    # personal 12/07 ("You can rate the news but send it all to all cores"): every stock on the hot list (of the last
    # news_hot_max_age_min), whatever its rating, joins the run's analysis after the up-rated ones, so every core sees
    # its technicals; the rating stays on the row (News_Hot_Rating) for the lists and gates. news_hot_all_max: 0 = all
    news_hot_all: bool = True
    news_hot_all_max: int = 0
    # The technical confirmation gate (techcheck.py): every pick on every list, news picks included, must pass it.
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
    daytrade_lookback: int = 60          # days of run-ups and dips the levels come from
    # Session lists (daytrade.session_list): a pre-market / after-hours run also writes that session's
    # own top list (sip_daytrade_top10_pre / _post), ranked and levelled the way the session trades
    session_lists: bool = True
    session_min_score: float = 30.0      # Session_Score needed to be on a pre-market / after-hours list
    # Short day trade list (shorts.py): 0 writes none (the default: long outputs unchanged); a core that trades
    # both sides sets 5 (5 longs + 5 shorts), an all-short core 10
    short_top: int = 0
    short_min_score: float = 40.0        # Short_Score needed to be on the short list
    intraday: bool = True
    intraday_period: str = '5d'
    intraday_interval: str = '5m'
    # the market store always keeps these index funds' daily and intraday bars (market_feed.Feeder; the learning
    # database's market regime reads SPY vs VWAP, QQQ and SOXX); () = off. OSA_MARKET_INDEX_SYMBOLS=A,B | off wins
    market_index_symbols: tuple = ('SPY', 'QQQ', 'SOXX')
    # Intraday timing and trend-cycle (osa_sip/intraday.py) and the day trade charts
    intraday_timing: bool = True         # learn entry/peak/bounce time windows and the live buy/chase state
    intraday_lookback_days: int = 10     # days of 5 minute bars the time windows are learned from
    chase_mode: str = 'halfway'          # when buying is "chasing": halfway (to Target 1) | target1 | atr
    charts: bool = True                  # write the per-pick intraday charts and the summary timeline
    chart_dpi: int = 110
    # Intraday bars source: yahoo (yfinance only) | auto (yfinance, Finviz-polled hot backup) | finviz
    # (Finviz-polled only, extrapolate and flag missing data). The Finviz ticks come from the separate
    # osa_sip_quote_poller.sh (every 5 minutes); see osa_sip/quotes.py.
    bars_source: str = 'auto'
    quote_band_pad: float = 0.25         # widen the top-10 price band by this fraction for the poll filter
    quote_keep_days: int = 15            # days of quote-tick files kept
    # Validation and confidence
    shares: int = 1000                   # fixed share size the validation backtest trades
    confidence_lookback: int = 60        # days of results the confidence model aggregates
    # Production
    retries: int = 3
    retry_wait: float = 2.0
    request_delay: float = 2.0
    # Fewer requests (datacache.py): daily and 5 minute bars downloaded batch_chunk symbols at a time, the
    # symbols a bulk download misses fetched on their own download_workers at a time (still request_delay
    # apart); ticker info cached for the day and news for 15 min ($OSA_DATA/var/osa_sip/cache,
    # OSA_SIP_CACHE=off turns that off)
    batch_downloads: bool = True
    batch_chunk: int = 40
    download_workers: int = 2
    keep_runs: int = 10
    site_url: str = 'https://ocacore.com/stocks/sip'
    extra: dict = field(default_factory=dict)
