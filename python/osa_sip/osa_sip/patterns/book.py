# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Entry, stop and target per the day trading books personal bought (internal only: never shown on the public site or
in the paid downloads; the rules are in our own words, the references point at the book pages).

  Aziz-HTDTL   How to Day Trade for a Living (figures companion)       p.<pdf page> F<figure>
  Aziz-ATDT    Advanced Techniques in Day Trading (figures companion)  p.<pdf page> F<figure>
  QSG          Day Trading Quick Start Guide                           p.<pdf page> f<figure>

The full summary, with every reference, is claude_code_docs charting/charting_from_books.md. The books are figure
companions: where a figure marks no stop or target, the level here comes from general practice and rule_source is
'general' for it ('book' only when the figure shows that level). Patterns the books don't cover have book_ref ''.

RULES[pattern] = (book_ref, entry_rule, stop_rule, target_rule, source of entry/stop/target 'bgg' style string)
  entry rules   'break_high' (the pattern bar's high + a tick), 'break_level' (the detected level + a tick),
                'close' (the detection bar's close: already triggered), None (an exit / warning pattern)
  stop rules    'bar_low' (the pattern bar's low - a tick), 'pattern_low' (the lowest low of the pattern bars),
                'pattern_stop' (the detector's invalidation: flag low, C of an ABCD, the pivot beyond a neckline,
                the opening range low ...), 'vwap' (just under VWAP), 'ema20' (just under the EMA 20)
  target rules  'measured' (the detector's measured move: pole, pattern height, AB), 'prior_high' (the highest
                high of the 30 bars before, if above the entry), 'vwap' (VWAP if above the entry), '2r' (entry +
                2 x risk); a level below entry + 1R falls back to 2R
  source        three letters for entry / stop / target: 'b' book figure marks it, 'g' general practice
Exit patterns (direction -1) get exit_trigger = the pattern bar's low - a tick (sell an open long under it).
"""

from __future__ import annotations

import numpy as np

H, A, Q = 'Aziz-HTDTL', 'Aziz-ATDT', 'QSG'

RULES: dict[str, tuple] = {
    # candles
    'hammer': (f'{H} p.25 F6.9, p.37 F7.12, p.66 F8.6; {A} p.73 F5.2-5.3', 'break_high', 'bar_low', 'prior_high', 'bbg'),
    'dragonfly_doji': (f'{H} p.25 F6.9 (hammer doji); {A} p.73 F5.2', 'break_high', 'bar_low', 'prior_high', 'bbg'),
    'doji': (f'{H} p.25 F6.8; {A} p.73 F5.2', 'break_high', 'bar_low', '2r', 'ggg'),
    'long_legged_doji': (f'{H} p.25 F6.8; {A} p.73 F5.2', 'break_high', 'bar_low', '2r', 'ggg'),
    'spinning_top': (f'{H} p.23-24 F6.6-6.7', 'break_high', 'bar_low', '2r', 'ggg'),
    'bull_engulfing': (f'{A} p.76 F5.7, p.82 F5.14', 'break_high', 'pattern_low', 'prior_high', 'bgg'),
    'bull_marubozu': (f'{H} p.19-20 F6.2-6.3', 'break_high', 'bar_low', '2r', 'ggg'),
    'wide_range_bull': (f'{H} p.19-20 F6.2-6.3', 'break_high', 'bar_low', '2r', 'ggg'),
    'shooting_star': (f'{H} p.25-26 F6.8, F6.10, p.37 F7.11; {A} p.73 F5.2-5.3', None, None, None, 'bgg'),
    'gravestone_doji': (f'{H} p.25-26 F6.8, F6.10 (shooting star doji); {A} p.73 F5.2', None, None, None, 'bgg'),
    'bear_engulfing': (f'{A} p.76 F5.8', None, None, None, 'ggg'),
    'bear_marubozu': (f'{H} p.21-22 F6.4-6.5', None, None, None, 'ggg'),
    'wide_range_bear': (f'{H} p.21-22 F6.4-6.5', None, None, None, 'ggg'),
    # chart patterns
    'abcd_bull': (f'{H} p.27-30 F7.1-7.4; {A} p.91-99 F6.10-6.18', 'break_level', 'pattern_stop', 'measured', 'bbg'),
    'abcd_bear': (f'{A} p.100 F6.19 (reverse ABCD)', None, None, None, 'bgg'),
    'double_bottom': (f'{Q} p.21 f36, p.28 f53', 'break_level', 'pattern_stop', 'measured', 'ggg'),
    'double_top': (f'{Q} p.21 f36, p.28 f53', None, None, None, 'bgg'),
    'head_shoulders': (f'{Q} p.21 f37, p.31-32 f58-60, p.34 f64', None, None, None, 'bbb'),
    'inverse_head_shoulders': (f'{Q} p.21 f37, p.32-33 f61-63', 'break_level', 'pattern_stop', 'measured', 'bbb'),
    'ascending_triangle': (f'{Q} p.22 f39, p.38-39 f73-77', 'break_level', 'pattern_stop', 'measured', 'bgg'),
    'descending_triangle': (f'{Q} p.22 f40, p.38-39 f73-77', None, None, None, 'bgg'),
    'symmetric_triangle_up': (f'{Q} p.23 f41, p.38-39 f73-77', 'break_level', 'pattern_stop', 'measured', 'bgg'),
    'symmetric_triangle_down': (f'{Q} p.23 f41, p.38-39 f73-77', None, None, None, 'bgg'),
    'channel_up_break': (f'{Q} p.20 f33; {A} p.42 F4.1', 'break_level', 'pattern_stop', 'measured', 'ggg'),
    'channel_down_break': (f'{Q} p.20 f33; {A} p.42 F4.1', 'break_level', 'pattern_stop', 'measured', 'ggg'),
    'channel_up_breakdown': (f'{Q} p.20 f33; {A} p.42 F4.1', None, None, None, 'ggg'),
    # setups
    'bull_flag': (f'{H} p.31-35 F7.5-7.9; {A} p.100-106 F6.20-6.27; {Q} p.21 f38, p.36-38 f69-72',
                  'break_level', 'pattern_stop', 'measured', 'bbg'),
    'bull_pennant': (f'{H} p.31-35 F7.5-7.9; {A} p.100-106 F6.20-6.27', 'break_level', 'pattern_stop', 'measured', 'bbg'),
    'bear_flag': (f'{Q} p.21 f38, p.34-36 f65-68', None, None, None, 'bbb'),
    'bottom_reversal': (f'{H} p.25 F6.9, p.36-40 F7.10, F7.12-7.15; {A} p.73 F5.3, p.31-32 F3.17-3.18',
                        'break_high', 'pattern_low', 'vwap', 'bbb'),
    'top_reversal': (f'{H} p.26 F6.10, p.37 F7.11, p.41-42 F7.16-7.17; {A} p.73 F5.3, p.31-32 F3.17-3.18',
                     None, None, None, 'bbb'),
    'ema9_pullback': (f'{H} p.43-48 F7.18-7.23', 'close', 'ema20', '2r', 'bgg'),
    'ema20_pullback': (f'{H} p.43-48 F7.18-7.23', 'close', 'pattern_stop', '2r', 'bgg'),
    'ema9_loss': (f'{H} p.43-48 F7.18-7.23', None, None, None, 'bgg'),
    'vwap_reclaim': (f'{H} p.49-50 F7.24-7.25; {A} p.109-110 F6.32-6.33, p.117-126 F6.40-6.49',
                     'close', 'vwap', 'prior_high', 'bgg'),
    'vwap_bounce': (f'{H} p.49-50 F7.24-7.25; {A} p.127-133 F6.50-6.56', 'close', 'vwap', 'prior_high', 'bgg'),
    'vwap_rejection': (f'{A} p.111-116 F6.34-6.39 (VWAP false breakout); {H} p.63-64 F8.1-8.3', None, None, None,
                       'bbb'),
    'support_bounce': (f'{H} p.51-55 F7.26-7.29; {Q} p.13-14 f16-19', 'close', 'pattern_stop', 'prior_high', 'bgg'),
    'resistance_reject': (f'{H} p.51-55 F7.26-7.29; {Q} p.13-14 f16-19', None, None, None, 'bgg'),
    'red_to_green': (f'{H} p.56-57 F7.30-7.31 (book shows the short side only)', 'close', 'pattern_stop', '2r', 'ggg'),
    'green_to_red': (f'{H} p.56-57 F7.30-7.31', None, None, None, 'bgb'),
    'orb_break_up': (f'{H} p.57-62 F7.32-7.38, p.64-68 F8.4-8.8; {A} p.107-108 F6.28-6.31',
                     'break_level', 'pattern_stop', 'measured', 'bgg'),
    'orb_break_down': (f'{H} p.57-62 F7.32-7.38; {A} p.107-108 F6.28-6.31', None, None, None, 'bgg'),
    'hod_break': (f'{H} p.69-70 F9.1-9.2; {A} p.39-41 F3.30-3.32', 'break_level', 'pattern_stop', '2r', 'bgg'),
    'premarket_high_break': (f'{H} p.15 F5.2, p.65 F8.5, p.72 F10.2; {A} p.50-51 F4.9-4.10',
                             'break_level', 'pattern_stop', '2r', 'bgg'),
    'prior_high_break': (f'{A} p.46-49 F4.5-4.8, p.62-70 F4.21-4.29', 'break_level', 'pattern_stop', '2r', 'bgg'),
    'gap_and_go': (f'{A} p.86-90 F6.1-6.9 (low float gapper to the pre-market high)', 'break_level', 'pattern_stop',
                   '2r', 'bgg'),
}

# Patterns with an out-of-sample edge (edge_patterns.json) that no book figure teaches: general practice levels,
# book_ref '' and rule_set 'general'. Used only when asked (levels(general=True), OSA_PATTERN_GENERAL_RULES=on),
# so a book-only consumer (the candles core) never sees them by default.
GENERAL: dict[str, tuple] = {
    'inverted_hammer': ('', 'break_high', 'bar_low', '2r', 'ggg'),
    'bull_harami': ('', 'break_high', 'pattern_low', '2r', 'ggg'),
    'volume_surge_up': ('', 'close', 'bar_low', '2r', 'ggg'),
}


def general_by_env() -> bool:
    import os
    return os.environ.get('OSA_PATTERN_GENERAL_RULES', 'off').strip().lower() in ('on', '1', 'yes', 'true')


def tick(price: float) -> float:
    return 0.01 if price >= 1 else 0.0001


def _r(x):
    return None if x is None or not np.isfinite(x) else round(float(x), 4)


def levels(rec: dict, h: np.ndarray, l: np.ndarray, i: int, general: bool | None = None) -> dict:
    """The book levels of a detection record at bar i of its frame (h, l = the frame's highs and lows).
    general (None = OSA_PATTERN_GENERAL_RULES): also level the GENERAL patterns (rule_set 'general', book_ref '')."""
    rule, rule_set = RULES.get(rec['pattern']), 'book'
    if rule is None and (general_by_env() if general is None else general):
        rule, rule_set = GENERAL.get(rec['pattern']), 'general'
    out = {'rule_set': None, 'book_ref': '', 'entry': None, 'entry_rule': None, 'stop': None, 'stop_rule': None, 'target': None,
           'target_rule': None, 'reward_risk': None, 'rule_source': None, 'exit_trigger': None}
    price = rec.get('price') or float('nan')
    t = tick(price if np.isfinite(price) else 1.0)
    if rec['direction'] < 0:
        out['exit_trigger'] = _r(l[i] - t)
    if rule is None:
        return out
    ref, e_rule, s_rule, g_rule, src = rule
    out['book_ref'], out['rule_set'] = ref, rule_set
    out['rule_source'] = 'book' if src == 'bbb' else ('general' if src == 'ggg' else
                                                     'entry ' + ('book' if src[0] == 'b' else 'general') +
                                                     ', stop ' + ('book' if src[1] == 'b' else 'general') +
                                                     ', target ' + ('book' if src[2] == 'b' else 'general'))
    if e_rule is None:
        return out
    level = rec.get('level')
    nb = max(1, int(rec.get('pattern_bars') or 1))
    if e_rule == 'break_high':
        entry = h[i] + t
    elif e_rule == 'break_level' and level is not None:
        entry = max(level + t, price) if np.isfinite(price) else level + t
    else:
        entry = price
    feats = rec.get('features') or {}
    vwap = None
    if feats.get('vwap_dist') is not None and np.isfinite(price):
        vwap = price / (1 + feats['vwap_dist'] / 100)
    stop = None
    if s_rule == 'bar_low':
        stop = l[i] - t
    elif s_rule == 'pattern_low':
        stop = float(np.min(l[max(0, i - nb + 1):i + 1])) - t
    elif s_rule == 'pattern_stop':
        stop = rec.get('pattern_stop')
    elif s_rule == 'vwap' and vwap is not None:
        stop = min(vwap - t, float(np.min(l[max(0, i - 2):i + 1])) - t)
    elif s_rule == 'ema20':
        stop = rec.get('pattern_stop')
    used_s = s_rule
    if stop is None or not np.isfinite(entry) or stop >= entry:
        stop, used_s = (l[i] - t, 'bar_low') if l[i] - t < entry else (None, None)
    out.update(entry=_r(entry), entry_rule=e_rule, stop=_r(stop), stop_rule=used_s)
    if stop is None:
        return out
    risk = entry - stop
    target = None
    if g_rule == 'measured':
        target = rec.get('pattern_target')
    elif g_rule == 'prior_high':
        prior = float(np.max(h[max(0, i - 30):max(0, i - nb + 1)])) if i - nb + 1 > 0 else None
        target = prior
    elif g_rule == 'vwap':
        target = vwap
    used = g_rule
    if target is None or not np.isfinite(target) or target < entry + risk:
        target, used = entry + 2 * risk, '2r'
    out.update(target=_r(target), target_rule=used, reward_risk=_r((target - entry) / risk) if risk > 0 else None)
    return out
