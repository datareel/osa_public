# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The shared pre-buy checks (design rule 11/02: "that news headline should have been the first point not to go long"), run
in a fixed order for every buy, whatever path built it (Trader._pre_buy: the list, news plays, runners, candles,
the night trader, the cores; and again at Trader._place for every entry BUY):

  step 1  toxicity: the ticker's own headlines + SEC filings and the hard toxicity flags, pre_buy_toxicity(ticker,
          row, now) -> (reason or '', info). A refusal stops everything: no technicals are computed. The default here
          is a no-op (fails open); the tox-flags branch provides the real one (info: headlines, fresh_headline_24h,
          flags [late_filing, share_capital, atm, shelf], ...; optional float / turnover_pct).
  step 2  the 4-chart grid (mtf_matrix.gate, mtf_gate).
  step 3  the path's own rules (the list's plan rules, tech / candle / chase / higher-timeframe checks, and
          no_catalyst_distribution_block below on the runner / pullback / news-runner paths).

Refusal reasons carry the step: 'step1 toxicity: ...', 'step2 mtf: ...'; the 'refused' ledger line has step 1 | 2 | 3
(step 3 keeps the rule's own reason text).

no_catalyst_distribution_block (code default off) refuses when
  (a) no fresh headline of the ticker within 24 h (missing info = none) AND (price < $1 OR a dilution flag:
      share_capital / atm / shelf), or
  (b) a distribution spike: a closed 5m bar of today with volume >= 10x the average of the 20 bars before it, the price
      now more than 5 % under that bar's high, and its upper wick >= 50 % of its range, or
  (c) turnover > 5x the float (today's volume / float) AND no fresh headline AND (a dilution / late-filing flag OR a
      bearish grid: 2+ of the 4 timeframes bear). High turnover alone never refuses (a mover signal: recorded as
      turnover_pct_float on the entry line and in the grid; mover_boost orders the list's ties by it).
"""
from __future__ import annotations

import pandas as pd

DILUTION = ('share_capital', 'atm', 'shelf')
SPIKE_RATIO = 10.0
SPIKE_LOOKBACK = 20
FADE_PCT = 5.0
WICK_FRAC = 0.5
TURNOVER_X = 5.0


def pre_buy_toxicity(ticker: str, row: dict, now) -> tuple[str, dict]:
    """Step 1 hook: (reason or '', info). No-op until the tox-flags check is wired in."""
    return '', {}


def configure(settings) -> None:
    """The spike / distribution and turnover limits from the trade settings (prebuy_*; defaults = today's values),
    read at the trader's start (design rule 11/04: dynamic changes)."""
    global SPIKE_RATIO, SPIKE_LOOKBACK, FADE_PCT, WICK_FRAC, TURNOVER_X
    SPIKE_RATIO = float(getattr(settings, 'prebuy_spike_ratio', 10.0))
    SPIKE_LOOKBACK = int(getattr(settings, 'prebuy_spike_lookback', 20))
    FADE_PCT = float(getattr(settings, 'prebuy_fade_pct', 5.0))
    WICK_FRAC = float(getattr(settings, 'prebuy_wick_frac', 0.5))
    TURNOVER_X = float(getattr(settings, 'prebuy_turnover_x', 5.0))


def spike_fade(b5: pd.DataFrame | None, last: float | None, ratio: float | None = None, lookback: int | None = None,
               fade_pct: float | None = None, wick: float | None = None) -> str:
    """'' or the distribution spike on today's closed 5 minute bars (the highest-volume-ratio bar of the day)."""
    ratio = SPIKE_RATIO if ratio is None else ratio
    lookback = SPIKE_LOOKBACK if lookback is None else lookback
    fade_pct = FADE_PCT if fade_pct is None else fade_pct
    wick = WICK_FRAC if wick is None else wick
    if b5 is None or len(b5) < lookback + 1 or not last:
        return ''
    v = b5['Volume'].astype(float)
    base = v.shift(1).rolling(lookback).mean()
    today = b5.index.normalize() == b5.index[-1].normalize()
    r = (v / base.where(base > 0))[today].dropna()
    if r.empty or r.max() < ratio:
        return ''
    t = r.idxmax()
    bar = b5.loc[t]
    hi, lo = float(bar['High']), float(bar['Low'])
    rng = hi - lo
    upper = hi - max(float(bar['Open']), float(bar['Close']))
    faded = 100 * (1 - float(last) / hi) if hi > 0 else 0.0
    if rng > 0 and upper / rng >= wick and faded > fade_pct:
        return (f"distribution spike {t.strftime('%H:%M')} 5m volume {r.max():.0f}x, faded {faded:.1f}% off its high "
                f"{hi:g}, upper wick {100 * upper / rng:.0f}% of the bar")
    return ''


def no_catalyst_reason(info: dict | None, price: float | None, b5=None, turnover_pct: float | None = None,
                       grid: dict | None = None) -> str:
    """'' or why no_catalyst_distribution_block refuses (see the module notes)."""
    info = info or {}
    fresh = bool(info.get('fresh_headline_24h'))
    flags = set(info.get('flags') or [])
    dil = sorted(flags & set(DILUTION))
    late = 'late_filing' in flags
    if not fresh and price is not None and price < 1:
        return f"no catalyst: no fresh headline (24h) and price {price:g} < $1"
    if not fresh and dil:
        return f"no catalyst: no fresh headline (24h) and dilution flag {', '.join(dil)}"
    why = spike_fade(b5, price)
    if why:
        return f"distribution: {why}"
    bears = (grid or {}).get('bear') or 0
    if turnover_pct is not None and turnover_pct > 100 * TURNOVER_X and not fresh and (dil or late or bears >= 2):
        what = ', '.join(dil + (['late_filing'] if late else [])) or f"grid {bears}/4 bearish"
        return f"no catalyst: turnover {turnover_pct / 100:.1f}x float, no fresh headline (24h), {what}"
    return ''


# ---- pre_buy_mode 'score': one weighted score per entry type (design rule 11/02: "The rules need to be flexible", "Not
# all the rules fit every trade") ----
#
# score = 50 + sum(weight x component), each component in -1 .. +1 (None: no data, counts 0); buy when score >=
# the type's threshold, and never when a component in the type's 'vetoes' is <= -0.5. Step 1's hard flags still
# refuse first; risk limits, cash, kill switches and broker rules stay hard gates outside the score.
#
#   align           (bull timeframes of 1m / 5m / 15m / 4h - 2.5) / 1.5: 3 of 4 bull +0.33, 2 of 4 -0.33
#   grid_1m .. grid_4h, grid_D   the timeframe's checklist score: 2 x (score / counted - 0.5)
#   ma_position     the 15m and 4h EMA20 / SMA50 / SMA200 checks: 2 x (fraction above - 0.5)
#   extended        -1 when over 12 % above the 5m SMA50 and not within 1 % of the 5m EMA20 / VWAP (plan_rules)
#   fade            -1 after a 15 %+ hour with a fading 5m MACD (plan_rules.momentum_fade)
#   distribution    -1 on a faded 10x 5m volume spike with a long upper wick (spike_fade)
#   no_catalyst     -1 with no fresh headline (24 h) and (price < $1 or a dilution flag)
#   turnover_hi     -1 with turnover > 5x float, no fresh headline and (dilution / late filing or 2+ bearish TFs)
#   mover           +min(turnover / 500 %, 1): a stock trading its float (positive only)
#   htf             -1 on a bearish 4h within 5 % under the nearest daily / 4h resistance (htf_context)
#   candles         the row's pattern signal (-1 .. 1); -1 with a bearish pattern showing
#   toxicity        -(toxicity / 100): the soft part of step 1 (market cap, 52-week high ratio, EPS, ...)
#   l2              the order book, later (always None)
COMPONENTS = ('align', 'grid_1m', 'grid_5m', 'grid_15m', 'grid_4h', 'grid_D', 'ma_position', 'extended', 'fade',
              'distribution', 'no_catalyst', 'turnover_hi', 'mover', 'htf', 'candles', 'toxicity', 'l2')
PROFILE_TYPES = ('plan_limit', 'news_play', 'runner', 'candle', 'ma_reversion', 'night', 'short')
SWITCHES = ('sub1', 'turnover5x', 'tox_high', 'strong_4h')
PROFILE_KEYS = ('enabled', 'weights', 'threshold', 'vetoes', 'switches', 'exits')
BASE = 50.0
LABELS = {'align': 'align', 'grid_1m': '1m', 'grid_5m': '5m', 'grid_15m': '15m', 'grid_4h': '4h', 'grid_D': 'daily'}


def profile_type(entry_type: str) -> str:
    """The profile an entry type uses (trader.ENTRY_TYPES; the night trader's night_news; short later)."""
    e = str(entry_type or '')
    if e in ('news_play', 'news_slot', 'surge_slot', 'news_pick'):
        return 'news_play'
    if e.startswith('runner') or e.startswith('list_runner'):
        return 'runner'
    if e in ('candle', 'ma_reversion', 'short'):
        return e
    if e.startswith('night'):
        return 'night'
    return 'plan_limit'


def _grid_val(m: dict, tf: str):
    r = (m or {}).get(tf) or {}
    if not r or r.get('l') in (None, 'na') or not r.get('n'):
        return None
    return round(2 * (r['s'] / r['n'] - 0.5), 3)


def components(m: dict | None, row: dict | None, info: dict | None, price, b5=None, turnover=None,
               htf_ctx: dict | None = None, htf_pct: float = 5.0) -> dict:
    """{component: value -1 .. 1 or None} for one candidate (see the notes above). Pure; never raises."""
    from . import plan_rules
    row, info, m = row or {}, info or {}, m or {}
    out = {c: None for c in COMPONENTS}
    for tf in ('1m', '5m', '15m', '4h', 'D'):
        out[f'grid_{tf}'] = _grid_val(m, tf)
    if m.get('align') is not None and not m.get('na') and any(out[f'grid_{tf}'] is not None for tf in ('1m', '5m', '15m', '4h')):
        out['align'] = round((m['align'] - 2.5) / 1.5, 3)
    picks = [ch for tf in ('15m', '4h') for ch in ((m.get(tf) or {}).get('c') or '')[1:4] if ch != '-']
    if len(picks) >= 2:
        out['ma_position'] = round(2 * (picks.count('1') / len(picks) - 0.5), 3)
    try:
        if b5 is not None and len(b5) >= 30 and price:
            out['extended'] = -1.0 if plan_rules.extended_wait(b5, float(price)) else 0.0
            out['fade'] = -1.0 if plan_rules.momentum_fade(b5) else 0.0
        if b5 is not None and price:
            out['distribution'] = -1.0 if spike_fade(b5, float(price)) else 0.0
    except Exception:                           # noqa: BLE001 - no bars: no data
        pass
    fresh = bool(info.get('fresh_headline_24h'))
    flags = set(info.get('flags') or [])
    dil, late = bool(flags & set(DILUTION)), 'late_filing' in flags
    if price:
        out['no_catalyst'] = -1.0 if not fresh and (float(price) < 1 or dil) else 0.0
    if turnover is not None:
        out['mover'] = round(min(max(float(turnover), 0.0) / (100 * TURNOVER_X), 1.0), 3)
        out['turnover_hi'] = -1.0 if (turnover > 100 * TURNOVER_X and not fresh and
                                      (dil or late or (m.get('bear') or 0) >= 2)) else 0.0
    if htf_ctx:
        from .. import htf_context
        out['htf'] = -1.0 if htf_context.htf_blocks(htf_ctx, htf_pct) else 0.0     # the htf_resistance_pct setting
    if row.get('Pattern_Bearish'):
        out['candles'] = -1.0
    elif row.get('Pattern_Signal') not in (None, ''):
        try:
            out['candles'] = max(-1.0, min(1.0, float(row['Pattern_Signal'])))
        except (TypeError, ValueError):
            pass
    tox = info.get('toxicity', row.get('Toxicity'))
    try:
        if tox not in (None, ''):
            out['toxicity'] = -min(max(float(tox), 0.0), 100.0) / 100
    except (TypeError, ValueError):
        pass
    return out


def active_components(profile: dict, ctx: dict) -> set:
    """The profile's enabled components after its context switches ({switch: {'off': [...], 'on': [...]}}) for the
    switches that hold in ctx (sub1, turnover5x, tox_high, strong_4h)."""
    on = set(profile.get('enabled') or [])
    for name, sw in (profile.get('switches') or {}).items():
        if ctx.get(name):
            on -= set((sw or {}).get('off') or [])
            on |= set((sw or {}).get('on') or [])
    return on & set(COMPONENTS)


def switch_context(m: dict | None, price, turnover, info: dict | None, row: dict | None) -> dict:
    tox = (info or {}).get('toxicity', (row or {}).get('Toxicity'))
    try:
        tox = float(tox)
    except (TypeError, ValueError):
        tox = None
    r4 = (m or {}).get('4h') or {}
    return {'sub1': bool(price) and float(price) < 1, 'turnover5x': turnover is not None and turnover > 100 * TURNOVER_X,
            'tox_high': tox is not None and tox >= 50,
            'strong_4h': bool(r4.get('n')) and r4.get('s', 0) >= 7 and r4.get('n', 0) >= 9}


def score(comps: dict, profile: dict, ctx: dict | None = None) -> tuple[float, str, list]:
    """(score, veto or '', [(label, points)] largest first) for one profile."""
    act = active_components(profile, ctx or {})
    w = profile.get('weights') or {}
    parts = []
    for c in COMPONENTS:
        v = comps.get(c)
        if c in act and v is not None and w.get(c):
            parts.append((LABELS.get(c, c), round(float(w[c]) * v, 1)))
    veto = next((c for c in (profile.get('vetoes') or []) if c in act and comps.get(c) is not None
                 and comps[c] <= -0.5), '')
    total = round(BASE + sum(p for _, p in parts), 1)
    parts.sort(key=lambda p: -abs(p[1]))
    return total, veto, parts


def score_reason(comps: dict, profile: dict, ctx: dict | None = None) -> str:
    """'' or 'score 42 < 55: 4h +18, 15m -6, ...' / 'veto extended: ...'."""
    total, veto, parts = score(comps, profile, ctx)
    th = float(profile.get('threshold', BASE))
    shown = ', '.join(f"{lab} {p:+g}" for lab, p in parts if p) or 'no components'
    if veto:
        return f"veto {veto} (score {total:g}): {shown}"
    if total < th:
        return f"score {total:g} < {th:g}: {shown}"
    return ''


def validate_profiles(value) -> str:
    """'' or why a pre_buy_profiles value is not usable (the settings check and the GUI's json editor)."""
    if not isinstance(value, dict):
        return 'pre_buy_profiles must be a JSON object {entry type: profile}'
    for t, p in value.items():
        if t not in PROFILE_TYPES:
            return f"unknown entry type {t!r} (one of {', '.join(PROFILE_TYPES)})"
        if not isinstance(p, dict):
            return f"{t}: the profile must be an object"
        bad = sorted(set(p) - set(PROFILE_KEYS))
        if bad:
            return f"{t}: unknown keys {', '.join(bad)} (allowed: {', '.join(PROFILE_KEYS)})"
        for k in ('enabled', 'vetoes'):
            if k in p and (not isinstance(p[k], list) or set(p[k]) - set(COMPONENTS)):
                return f"{t}.{k}: a list of components ({', '.join(COMPONENTS)})"
        if 'weights' in p and (not isinstance(p['weights'], dict) or set(p['weights']) - set(COMPONENTS) or
                               not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                       for x in p['weights'].values())):
            return f"{t}.weights: {{component: number}}"
        if 'threshold' in p and (not isinstance(p['threshold'], (int, float)) or isinstance(p['threshold'], bool)):
            return f"{t}.threshold: a number"
        sw = p.get('switches', {})
        if not isinstance(sw, dict) or set(sw) - set(SWITCHES) or not all(
                isinstance(x, dict) and set(x) <= {'off', 'on'} and
                all(isinstance(x.get(k, []), list) and not set(x.get(k, [])) - set(COMPONENTS) for k in ('off', 'on'))
                for x in sw.values()):
            return f"{t}.switches: {{{'|'.join(SWITCHES)}: {{'off': [components], 'on': [components]}}}}"
        if 'exits' in p and not isinstance(p['exits'], dict):
            return f"{t}.exits: an object (reserved for the exit styles)"
    return ''


def profiles(overrides: dict | None) -> dict:
    """DEFAULT_PROFILES with the settings' pre_buy_profiles merged in per type and per key (weights merged)."""
    out = {t: {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in p.items()}
           for t, p in DEFAULT_PROFILES.items()}
    for t, p in (overrides or {}).items():
        base = out.setdefault(t, {})
        for k, v in (p or {}).items():
            base[k] = {**base.get(k, {}), **v} if k == 'weights' and isinstance(v, dict) else v
    return out


# Defaults from the 11/02 replay (/tmp/claude-2589/mtf_replay/REPORT.md; fit 10/26-10/28, test 10/29-11/02): no
# rule reached 90 % precision with n >= 10, the stacked score did not beat the simplest rule, and "align >= 3 of 4"
# alone had the best net in fit AND test on the actual trips and the simulated list / runner entries. So each
# default profile is that one rule (align weight 30, threshold 50: 3+ of 4 bull passes, 2 or fewer refuses) plus, for
# runners, the distribution / no-catalyst vetoes (71 % / 86 % precision fit / test, the WETO 11:09 case). Every
# other component is computed and logged (weight 0) so its contribution can be turned on per type in the settings.
# candle / news_play / night / ma_reversion / short: no evidence either way (candle: align hurt in fit) - nothing on.
# 'exits' is data for the exit-style follow-up: daily_bearish_session_only (a bearish daily: flat before the session
# ends, target capped at the first overhead level / VWAP; enforced by tox-flags' session_only when merged) and
# all_in_all_out (the MA study: a single full-size entry sells all at once). No exit behaviour yet.
_EXITS = {'daily_bearish_session_only': True, 'all_in_all_out': True}   # MA study: one full-size entry, one exit
DEFAULT_PROFILES: dict = {
    'plan_limit': {'enabled': ['align'], 'weights': {'align': 30}, 'threshold': 50, 'vetoes': [], 'switches': {},
                   'exits': dict(_EXITS)},
    'runner': {'enabled': ['align', 'distribution', 'no_catalyst', 'turnover_hi'], 'weights': {'align': 30},
               'threshold': 50, 'vetoes': ['distribution', 'no_catalyst', 'turnover_hi'], 'switches': {},
               'exits': dict(_EXITS)},
    'news_play': {'enabled': [], 'weights': {}, 'threshold': 50, 'vetoes': [], 'switches': {}, 'exits': dict(_EXITS)},
    'candle': {'enabled': [], 'weights': {}, 'threshold': 50, 'vetoes': [], 'switches': {}, 'exits': dict(_EXITS)},
    'ma_reversion': {'enabled': [], 'weights': {}, 'threshold': 50, 'vetoes': [], 'switches': {}, 'exits': {}},
    'night': {'enabled': [], 'weights': {}, 'threshold': 50, 'vetoes': [], 'switches': {}, 'exits': dict(_EXITS)},
    'short': {'enabled': [], 'weights': {}, 'threshold': 50, 'vetoes': [], 'switches': {}, 'exits': {}},
}


def shadow(m: dict | None, price, turnover) -> dict:
    """Shadow-only rules from the MA study (recorded on the entry line, no trading effect):
      pullback_to_ma            the 5m EMA20 / SMA50 under the price: where a pullback-to-MA buy would sit (the
                                nearer one) and how far it is (%)
      turnover_quick_exit       turnover > 5x float: the high-turnover quick exit would apply to this entry"""
    out = {'pullback_to_ma': None, 'turnover_quick_exit': bool(turnover is not None and turnover > 100 * TURNOVER_X)}
    try:
        v = ((m or {}).get('5m') or {}).get('val') or {}
        if price:
            under = [(k, v[k]) for k in ('ema20', 'sma50') if v.get(k) and v[k] < float(price)]
            if under:
                k, lvl = max(under, key=lambda x: x[1])
                out['pullback_to_ma'] = {'ma': f'{k}_5m', 'level': round(lvl, 4),
                                         'dist_pct': round(100 * (1 - lvl / float(price)), 2)}
    except (TypeError, ValueError):
        pass
    return out


# ---- the "fuel left" shadow fields (~/golive_phase2/fuel_left_study_20261102.md; shadow only, never a refusal) ----
FUEL_KEYS = ('vwap_ext_gt8', 'full_size_after_peak', 'vwap_ext_pct', 'burst_age_min', 'min_since_peak',
             'pct_under_peak', 'vwap')
FUEL_VWAP_EXT = 0.08            # rule A: the price more than 8 % over the session VWAP (from 04:00)
FUEL_BURST_X = 5.0              # a burst bar: volume >= 5x the prior 20 bars' mean (at least 10 of them) ...
FUEL_BURST_AVG, FUEL_BURST_MIN = 20, 10
FUEL_BURST_DOLLARS = 25000.0    # ... and >= $25k traded
FUEL_LOOKBACK_MIN = 60          # the burst onset: the first burst bar in the 60 minutes before the decision
FUEL_PEAK_PCT = 0.01            # peaked: the high since the onset >= 1 % over the price


def fuel_shadow(m1, now, full, max_stale_min: float | None = None) -> dict:
    """The study's two shadow rules at decision time `now`, from CLOSED 1 minute bars only (a bar counts once its
    minute has ended: start + 1 min <= now; nothing at or after the decision is read):
      vwap_ext_gt8          P / VWAP - 1 > 8 %: P the last closed bar's close, VWAP sum(typical x volume) / sum(volume)
                            over the closed bars from 04:00 (vwap_ext_pct, in %; vwap the session VWAP itself)
      full_size_after_peak  a single full-size buy (`full`) after the burst has peaked: the burst onset is the first
                            bar in [now - 60 min, now) with volume >= 5x its prior 20-bar mean and >= $25k traded,
                            the peak the highest high from the onset to the last closed bar, peaked when the peak is
                            >= 1 % over P (false when there is no onset); burst_age_min / min_since_peak (minutes from
                            the onset bar / the peak bar to now) and pct_under_peak (P / peak - 1, in %) with it
    Fails open: no bars, fewer than 5, no volume, or the last bar older than max_stale_min (the night) -> every field
    None; `full` None -> full_size_after_peak None. Never raises, never refuses."""
    out = dict.fromkeys(FUEL_KEYS)
    try:
        if m1 is None or len(m1) == 0:
            return out
        t = pd.Timestamp(now)
        if t.tzinfo is not None:
            t = t.tz_convert('America/New_York').tz_localize(None)
        one = pd.Timedelta(minutes=1)
        b = m1.sort_index()
        b = b[(b.index >= t.normalize() + pd.Timedelta(hours=4)) & (b.index + one <= t)]
        if len(b) < 5:
            return out
        if max_stale_min is not None and (t - (b.index[-1] + one)) > pd.Timedelta(minutes=max_stale_min):
            return out
        h, lo, c = b['High'].astype(float), b['Low'].astype(float), b['Close'].astype(float)
        v = b['Volume'].astype(float).fillna(0)
        if v.sum() <= 0:
            return out
        price = float(c.iloc[-1])
        vwap = float(((h + lo + c) / 3 * v).sum() / v.sum())
        if not price > 0 or not vwap > 0:
            return out
        dv = price / vwap - 1
        res = {'vwap_ext_gt8': bool(dv > FUEL_VWAP_EXT), 'vwap_ext_pct': round(100 * dv, 2),
               'vwap': vwap}        # 11/30/2026: the session VWAP itself (the buy price is checked against it)
        avg = v.shift(1).rolling(FUEL_BURST_AVG, min_periods=FUEL_BURST_MIN).mean()
        burst = (v >= FUEL_BURST_X * avg) & (v * c >= FUEL_BURST_DOLLARS)
        onsets = burst[burst & (b.index >= t - pd.Timedelta(minutes=FUEL_LOOKBACK_MIN))]
        peaked = False
        if len(onsets):
            onset = onsets.index[0]
            seg = h[h.index >= onset]
            peak, t_peak = float(seg.max()), seg.idxmax()
            peaked = peak >= price * (1 + FUEL_PEAK_PCT)
            res.update(burst_age_min=round((t - onset).total_seconds() / 60, 1),
                       min_since_peak=round((t - t_peak).total_seconds() / 60, 1),
                       pct_under_peak=round(100 * (price / peak - 1), 2))
        res['full_size_after_peak'] = None if full is None else bool(full and peaked)
        out.update(res)
        return out
    except Exception:                   # noqa: BLE001 - shadow only: fail open
        return dict.fromkeys(FUEL_KEYS)
