# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP model's live rules (design rule 2026-11-04: "for the SIP run and trader we need to be able to do dynamic
changes"): the score steps and thresholds of signals.py, the same keys, defaults and ranges as osacore::Params
(cpp/osa_core_eval/osa_core_lib.h), read from the core's params file - the one the core engine (osa_core_eval) already
reads live - at the start of every SIP run, so the SIP run (Python and C++) and the engine score by the same rules:

    $OSA_DEV_DATA/var/osa_core_engine/<core>/params.json   (osa_core_engine.sh params CORE --set ...; DEV's engine
                                                           since 12/04/2026, else production's, read only)

fresh_bars, min_score, min_bars and daytrade_lookback stay SIP settings (the manager's profiles). A key the file
leaves out keeps its default (today's value: an empty or missing file changes nothing); a bad value refuses the whole
file (the defaults are used and the reason logged), as the engine does. The values a run used go into its settings
record and its input snapshot (settings.model_params), so a replay or the C++ run scores the same.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger('osa_sip.model_params')

DEFAULTS = {
    'volume_steps': [[4, 25], [3, 21], [2, 16], [1.5, 10], [1.2, 5]],
    'move_steps': [[0.10, 15], [0.06, 12], [0.03, 8], [0.015, 4]],
    'range_steps': [[0.06, 10], [0.04, 7], [0.025, 4], [0.015, 2]],
    'short_steps': [[0.20, 4], [0.10, 2]],
    'catalyst_tagged': 10, 'catalyst_news': 6,
    'sar_fresh': 10, 'sar_aligned': 4,
    'macd_fresh': 10, 'macd_rising': 6, 'macd_aligned': 3,
    'trend_strong_adx': 25, 'trend_adx': 20, 'trend_strong': 8, 'trend_aligned': 5, 'trend_weak': 2,
    'breakout_full': 8, 'breakout_near': 3, 'breakout_near_long': 0.98, 'breakout_near_short': 1.02,
    'squeeze_max': 4, 'small_float': 20e6, 'small_float_points': 2,
    'stop_atr': 1.5, 'direction_votes': 2,
}
RANGES = {k: (0, 100) for k in ('catalyst_tagged', 'catalyst_news', 'sar_fresh', 'sar_aligned', 'macd_fresh',
                                'macd_rising', 'macd_aligned', 'trend_strong_adx', 'trend_adx', 'trend_strong',
                                'trend_aligned', 'trend_weak', 'breakout_full', 'breakout_near', 'squeeze_max',
                                'small_float_points')}
RANGES.update({'breakout_near_long': (0.5, 1), 'breakout_near_short': (1, 1.5), 'small_float': (0, 1e12),
               'stop_atr': (0.1, 10), 'direction_votes': (1, 7)})
STEPS = ('volume_steps', 'move_steps', 'range_steps', 'short_steps')
# The day trade lists' rules (daytrade.py, cpp/osa_sip_run/sip_run_daytrade.h): the params file's "sip" block. Defaults =
# today's values; the same keys and checks in the C++ run (DTParams).
SIP_DEFAULTS = {
    'dt_move_steps': [[0.12, 25], [0.08, 20], [0.05, 14], [0.03, 8], [0, 3]],
    'dt_volume_steps': [[5, 15], [3, 12], [2, 9], [1.5, 5]],
    'dt_catalyst_tagged': 15, 'dt_catalyst_news': 8, 'dt_catalyst_earnings': 10, 'dt_catalyst_max': 15.0,
    'dt_momentum_ext_steps': [[0.05, 15], [0.02, 10], [0.000001, 5]],
    'dt_momentum_close_steps': [[0.8, 8], [0.6, 4]],
    'dt_setup_points': 10, 'dt_setup_scale': 40,
    'dt_small_float': 20e6, 'dt_small_float_points': 5, 'dt_short_float': 0.15, 'dt_short_points': 5,
    'dt_squeeze_max': 10.0,
    'dt_price_bands': [[1, 10, 10.0], [10, 20, 7.0], [20, 50, 3.0]],
    'dt_rsi_overbought': 85, 'dt_rsi_penalty': 8, 'dt_gap_adr_x': 2, 'dt_gap_penalty': 8,
    'dt_ah_fade': -0.03, 'dt_ah_penalty': 15, 'dt_dilution_penalty': 15, 'dt_bearish_penalty': 10,
    'dt_high_risk_penalty': 15, 'dt_high_risk_warnings': 2, 'dt_pre_market_ext': 0.02, 'dt_session_rvol': 1.5,
    # toxicity flags in the day trade score (design rule 11/05): 'info' = notes only (the dilution warning, DT_Tox_Penalty and
    # Collapse_Risk stay, nothing off the score); 'penalty' = the old rule (dt_dilution_penalty off the score)
    'toxicity_scoring': 'info',
    # the 9:30 run keeps the pre-market gainer spots on the Day list until a regular bar is complete (daytrade.hold_gainer_slots)
    'open_gainer_carry': True,
    # score a pre-market / 9:30 row again on today's bar so far (the 5 minute bars) when its daily bars end before today
    'provisional_bar': True,
    # ETF spots (daytrade.hold_etf_slots): up to etf_spots allowed 3x ETFs up at least etf_spot_min_change this session
    'etf_spots': 2, 'etf_spot_min_change': 0.05,
    # the list-side ETF rule (etf_policy.list_exclusion): true keeps every ETF that is not an allowed fast 3x ETF off
    # the lists (the old rule); false (funnel audit 11/06: 7 winners kept off, APPX / UVIX / UVXY / BEG / LRCU) only
    # the denylist, the trader's own ETF rule (etf_policy.trader_exclusion) decides the rest
    'etf_list_rule': False,
    # the premium list (premium_policy.py): liquid large / mid caps with dollar swings; nightly premium_effective.json
    # (premium_seed + the universe's passing stocks, up to premium_max), else the seed list; premium spots
    # (daytrade.hold_premium_slots) on the day and session lists; a stock that is down this session needs
    # premium_vwap_closes finished 5 minute closes above VWAP, higher lows and a reclaim bar on rising volume
    'premium_seed': ['PLTR', 'ALAB', 'NVDA', 'AMD', 'AVGO', 'TSLA', 'META', 'MU', 'SMCI', 'ARM', 'COIN', 'MSTR'],
    'premium_allowlist': [], 'premium_denylist': [], 'premium_max': 20,
    'premium_min_price': 20.0, 'premium_min_atr_usd': 4.0, 'premium_min_dollar_volume': 500000000.0,
    'premium_min_market_cap': 2000000000.0, 'premium_atr_days': 14, 'premium_volume_days': 20,
    'premium_max_age_hours': 84.0, 'premium_add_to_run': True, 'premium_from_universe': True,
    'premium_spots': 3, 'premium_vwap_closes': 2, 'premium_range_points': 5.0, 'premium_range_cap_usd': 5.0,
    # design rule 11/06 (AMD +12.7 %, MU +8.9 % never listed after the 11/05 crash): the Day and Pre-market lists reserve up
    # to premium_spots_reserved premium spots (0 = the old rule) for premium rows that pass the premium long check
    # (daytrade.premium_long) in place of the technical gate: up this session, the VWAP reclaim above, at least
    # premium_min_room_usd dollars from the entry to Target 1; the stop under the last higher low by premium_stop_atr x
    # the 5 minute bars' average range or premium_stop_daily_atr x the daily ATR_14, the wider
    'premium_spots_reserved': 2, 'premium_min_room_usd': 4.0, 'premium_stop_atr': 0.5, 'premium_stop_daily_atr': 0.25,
    # the premium regime (daytrade.premium_regime; design rule 11/06): the long check and the reserved spots only when SPY is
    # over its session VWAP, premium_regime_breadth of the premium names are over theirs and it is no crash day (SPY
    # premium_regime_spy_crash, the premium_crowded group's median premium_regime_group_crash, or premium_regime_sync_share
    # of the group at their session low in the last premium_regime_sync_bars bars) unless the group reclaimed VWAP;
    # 'off' = no gate (the rollback; the reading is still logged)
    'premium_regime': 'on', 'premium_regime_breadth': 0.5, 'premium_regime_spy_crash': -0.015,
    'premium_regime_group_crash': -0.04, 'premium_regime_sync_share': 0.6, 'premium_regime_sync_bars': 6,
    'premium_regime_symbols': ['SPY', 'QQQ', 'SOXX'],
    # the regime's SPY test: 'up_or_vwap' SPY up on the day or over its session VWAP (design rule 11/06), 'vwap' over it only
    'premium_regime_spy': 'up_or_vwap',
    # no reserved premium spots before premium_start (US Eastern HH:MM; 09:45 = 3 regular 5 minute bars; '' = any time):
    # the 11/04 pre-market listings read a calm regime and all stopped once the regular session crashed
    'premium_start': '09:45',
    'premium_crowded': ['NVDA', 'AMD', 'MU', 'AVGO', 'ALAB', 'CRDO', 'ARM', 'MRVL', 'SMCI', 'LITE', 'SNDK', 'INTC',
                        'NBIS', 'CRWV', 'SOXX'],
    # price tiers (daytrade.tier_drop): a stock over price_tier_max (0 = off) is listed only when premium; 3x ETFs exempt
    'price_tier_max': 10.0, 'price_tier_sessions': 'all',
    # the spots exempt from the price tier (design rule 11/05 option 1): a comma list of gainer, news, etf, pick ('' = none)
    'price_tier_exempt': 'gainer,news,etf,pick',
    'entry_full_score': 55, 'entry_full_rr': 1.5,
    'plan_add_atr': 0.1, 'plan_stop_atr': 0.25, 'plan_t1_atr': 0.25, 'plan_t_step_atr': 0.1,
    'session_move_steps': [[0.20, 35], [0.10, 30], [0.05, 22], [0.02, 14], [0.000001, 6]],
    'session_catalyst': 10.0, 'session_day_weight': 0.5, 'session_news_weight': 0.5,
    'sl_dip_share': 0.5, 'sl_dip_fallback': 0.01, 'sl_swing_share': 0.5, 'sl_swing_fallback': 0.04,
    'sl_dip_min': 0.003, 'sl_dip_max': 0.08, 'sl_swing_min': 0.01, 'sl_swing_max': 0.25,
    'sl_stop_swing': 0.6, 'sl_stop_min': 0.015, 'sl_add': 0.4, 'sl_targets': [0.5, 1.0, 1.5, 2.0],
    # the day trade ETF rule (etf_policy.py): only the fast 3x ETFs of the nightly list (+ allowlist - denylist)
    'etf_pool_3x': ['SOXL', 'SOXS', 'TECL', 'TECS', 'TQQQ', 'SQQQ', 'SPXL', 'SPXS', 'UPRO', 'SPXU', 'UDOW', 'SDOW',
                    'TNA', 'TZA', 'URTY', 'SRTY', 'LABU', 'LABD', 'FNGU', 'FNGD', 'BULZ', 'BERZ', 'GDXU', 'GDXD',
                    'YINN', 'YANG', 'OILU', 'OILD', 'NRGU', 'WTID', 'FAS', 'FAZ', 'DPST', 'EDC', 'EDZ', 'TMF', 'TMV',
                    'DRN', 'DRV', 'CURE', 'PILL', 'NAIL', 'RETL', 'KORU', 'WEBL', 'DFEN', 'SHNY', 'HIBS', 'UTSL',
                    'JETD'],
    'etf_allowlist': [], 'etf_denylist': [],
    'etf_lookback': 10, 'etf_norm_lookback': 20, 'etf_max': 6,
    'etf_min_atr_pct': 4.0, 'etf_min_intraday_range_pct': 3.5, 'etf_min_avg_volume': 1000000,
    'etf_min_dollar_volume': 100000000, 'etf_max_age_hours': 36, 'etf_add_to_run': True,
    # hot picks (picks.py): spots the day / pre-market / after-hours lists hold for the run's picks (manual and feeds)
    # that pass the gate, and the list score a pick needs for one (0: any score with a plan)
    'pick_slots': 3, 'pick_min_score': 0.0,
    # the Finviz hot picks feed (finviz_picks.py; off unless switched on): up to finviz_picks_max of the session's
    # Finviz top gainers up at least finviz_picks_min_change, priced at least finviz_picks_min_price, with at least
    # finviz_picks_min_dollar_volume traded (price x the export's volume); the standing check reads the top
    # finviz_check_top gainers and losers
    # (finviz_picks_min_price -1: the run's gainers_min_price, as the gainers screen; production 0.01: LABT at $0.33 on 11/05)
    'finviz_picks_max': 5, 'finviz_picks_min_change': 0.10, 'finviz_picks_min_price': -1.0,
    'finviz_picks_min_dollar_volume': 1000000.0, 'finviz_check_top': 20,
}
SIP_TICKER_LISTS = ('etf_pool_3x', 'etf_allowlist', 'etf_denylist', 'premium_seed', 'premium_allowlist', 'premium_denylist',
                    'premium_regime_symbols', 'premium_crowded')
SIP_WHOLE = ('etf_lookback', 'etf_norm_lookback', 'etf_max', 'premium_max', 'premium_atr_days', 'premium_volume_days')
SIP_COUNTS = {'pick_slots': (0, 20), 'etf_spots': (0, 10), 'premium_spots': (0, 10), 'premium_spots_reserved': (0, 10), 'premium_regime_sync_bars': (1, 24), 'premium_vwap_closes': (1, 12), 'finviz_picks_max': (0, 20), 'finviz_check_top': (1, 100)}   # whole numbers
SIP_BOOLS = ('etf_add_to_run', 'etf_list_rule', 'open_gainer_carry', 'provisional_bar', 'premium_add_to_run', 'premium_from_universe')
SIP_CHOICES = {'toxicity_scoring': ('info', 'penalty'), 'price_tier_sessions': ('all', 'pre'), 'premium_regime': ('on', 'off'),
               'premium_regime_spy': ('up_or_vwap', 'vwap')}
SIP_STEPS = ('dt_move_steps', 'dt_volume_steps', 'dt_momentum_ext_steps', 'dt_momentum_close_steps', 'session_move_steps')
SIP_RANGE = (-1e12, 1e12)
import re as _re
_TICKER = _re.compile(r'^[A-Z][A-Z0-9.\-]{0,9}$')


def load_sip(doc) -> dict:
    """The "sip" block (defaults for the keys it leaves out); raises ValueError on a bad value."""
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise ValueError('"sip" must be an object')
    out = json.loads(json.dumps(SIP_DEFAULTS))
    for k, v in doc.items():
        if k not in SIP_DEFAULTS:
            continue
        d = SIP_DEFAULTS[k]
        if k in SIP_STEPS:
            if not isinstance(v, list) or not v or not all(isinstance(p, list) and len(p) == 2 and all(
                    isinstance(x, (int, float)) and not isinstance(x, bool) for x in p) for p in v):
                raise ValueError(f'sip.{k} must be a list of [threshold, points]')
            if any(v[i][0] > v[i - 1][0] for i in range(1, len(v))):
                raise ValueError(f'sip.{k}: thresholds must go from high to low')
            out[k] = v
        elif k == 'dt_price_bands':
            if not isinstance(v, list) or not all(isinstance(b, list) and len(b) == 3 for b in v):
                raise ValueError('sip.dt_price_bands must be a list of [low, high, points]')
            out[k] = [[b[0], b[1], float(b[2])] for b in v]
        elif k in SIP_TICKER_LISTS:
            if not isinstance(v, list) or not all(isinstance(t, str) and _TICKER.match(t.strip().upper()) for t in v):
                raise ValueError(f'sip.{k} must be a list of ticker strings')
            out[k] = list(dict.fromkeys(t.strip().upper() for t in v))
        elif k == 'price_tier_exempt':
            kinds = [x.strip() for x in v.split(',') if x.strip()] if isinstance(v, str) else None
            if kinds is None or any(x not in ('gainer', 'news', 'etf', 'pick') for x in kinds):
                raise ValueError('sip.price_tier_exempt must be a comma list of gainer, news, etf, pick')
            out[k] = ','.join(dict.fromkeys(kinds))
        elif k == 'premium_start':
            if not isinstance(v, str) or not _re.match(r'^(|([01]\d|2[0-3]):[0-5]\d)$', v.strip()):
                raise ValueError('sip.premium_start must be HH:MM (US Eastern) or empty')
            out[k] = v.strip()
        elif k in SIP_CHOICES:
            if v not in SIP_CHOICES[k]:
                raise ValueError(f"sip.{k} must be one of {', '.join(SIP_CHOICES[k])}")
            out[k] = v
        elif k in SIP_BOOLS:
            if not isinstance(v, bool):
                raise ValueError(f'sip.{k} must be true or false')
            out[k] = v
        elif k in SIP_COUNTS:
            lo, hi = SIP_COUNTS[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v != int(v) or not lo <= v <= hi:
                raise ValueError(f'sip.{k} must be a whole number {lo}-{hi}')
            out[k] = int(v)
        elif k in SIP_WHOLE:
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v != int(v) or not 1 <= v <= 400:
                raise ValueError(f'sip.{k} must be a whole number 1-400')
            out[k] = int(v)
        elif k == 'sl_targets':
            if not isinstance(v, list) or len(v) != 4:
                raise ValueError('sip.sl_targets must be 4 numbers')
            out[k] = v
        else:
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not SIP_RANGE[0] <= v <= SIP_RANGE[1]:
                raise ValueError(f'sip.{k} must be a number')
            out[k] = float(v) if isinstance(d, float) else _whole(v)
    return out


DEFAULTS['sip'] = SIP_DEFAULTS


SETTINGS_KEYS = ('version', 'fresh_bars', 'min_score', 'min_bars', 'daytrade_lookback')     # SIP settings, not here
META_KEYS = ('comment', 'comments', 'core', 'updated', 'updated_by', 'sip')


def _whole(x):
    """Points as the score columns hold them: 30.0 -> 30 (an int column, as the C++ run writes it)."""
    return int(x) if isinstance(x, float) and x.is_integer() else x


def load(doc) -> dict:
    """The rules of a params document (osacore::Params.load): defaults for the keys it leaves out. Raises ValueError
    on a bad value; unknown keys are ignored (logged by the caller)."""
    if not isinstance(doc, dict):
        raise ValueError('the params file is not a JSON object')
    out = {k: (json.loads(json.dumps(v)) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    out['sip'] = load_sip(doc.get('sip'))
    for k in STEPS:
        if k not in doc:
            continue
        v = doc[k]
        if not isinstance(v, list) or not v or not all(isinstance(p, list) and len(p) == 2 and all(
                isinstance(x, (int, float)) and not isinstance(x, bool) for x in p) for p in v):
            raise ValueError(f'{k} must be a list of [threshold, points]')
        if any(v[i][0] > v[i - 1][0] for i in range(1, len(v))):
            raise ValueError(f'{k}: thresholds must go from high to low')
        out[k] = [[a, _whole(b)] for a, b in v]
    for k, (lo, hi) in RANGES.items():
        if k not in doc:
            continue
        v = doc[k]
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise ValueError(f'{k} must be a number')
        if not lo <= v <= hi:
            raise ValueError(f'{k} out of range')
        if k == 'direction_votes' and v != int(v):
            raise ValueError(f'{k} must be a whole number')
        out[k] = int(v) if k == 'direction_votes' else _whole(v)
    return out


def unknown_keys(doc) -> list:
    return [k for k in (doc or {}) if k not in DEFAULTS and k not in SETTINGS_KEYS and k not in META_KEYS]


def params_file(core: str | None = None) -> Path:
    from .engine import engine_dir
    core = (core or os.environ.get('OSA_SIP_ENGINE_CORE') or os.environ.get('OSA_CORE') or 'main').strip() or 'main'
    mine = engine_dir(core) / 'params.json'
    if mine.exists():
        return mine
    # DEV's engine params (12/04/2026: $OSA_DEV_DATA/var/osa_core_engine), else production's of the main root, read
    # only, as before DEV had its own (automate/osa_core_engine.sh seeds DEV's copy from it at a start)
    main = os.environ.get('OSA_CORE_MAIN_DATA')
    var = Path(main) / 'var' if main else Path(os.environ.get('OSAvar') or Path(
        os.environ.get('OSA_DATA') or Path.home() / 'osa_data') / 'var')
    prod = var / 'osa_core_engine' / core / 'params.json'
    return prod if prod.exists() else mine


def read(core: str | None = None, path: Path | None = None) -> dict:
    """The core's rules now: {'version', 'file', 'params': {...}, 'error'} (the defaults when the file is missing or
    bad)."""
    path = path or params_file(core)
    rec = {'file': str(path), 'version': 0, 'params': load({}), 'error': ''}
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        return rec
    except (OSError, ValueError) as error:
        rec['error'] = f"unreadable: {error}"
        log.warning("model params %s %s: the defaults", path, rec['error'])
        return rec
    try:
        rec['params'] = load(doc)
        rec['version'] = doc.get('version', 0) if isinstance(doc, dict) else 0
        bad = unknown_keys(doc)
        if bad:
            log.warning("model params %s: unknown keys %s ignored", path, ', '.join(bad))
    except ValueError as error:
        rec['error'] = str(error)
        log.warning("model params %s refused (%s): the defaults", path, error)
    return rec


def sip_of(settings) -> dict:
    """The day trade lists' rules a run uses (the "sip" block of of(settings))."""
    return of(settings).get('sip') or SIP_DEFAULTS


def of(settings) -> dict:
    """The rules a run scores by: settings.model_params (set by the run from the params file; a replay keeps the
    recorded ones), else the defaults."""
    mp = getattr(settings, 'model_params', None)
    if not mp:
        return DEFAULTS
    cached = getattr(settings, '_model_params_loaded', None)
    if cached is not None and cached[0] is mp:
        return cached[1]
    try:
        p = load(mp)
    except ValueError:
        p = DEFAULTS
    try:
        object.__setattr__(settings, '_model_params_loaded', (mp, p))
    except Exception:               # noqa: BLE001 - a cache only
        pass
    return p
