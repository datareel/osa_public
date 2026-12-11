# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The pattern catalog: every pattern the OSA detectors know, one entry each. The pattern database stores the
catalog as its definition records (kind 20) so a detection (kind 21) and its outcome (kind 22) always name a
pattern the database can describe, and the learner can read the family / direction / bar count as features.

direction: +1 bullish (a long entry signal), -1 bearish (an exit or short signal), 0 neutral (indecision or a
range; scored both ways in the study). family: candle, chart, setup, finviz. bars: how many bars the pattern
spans at most (chart patterns: pivots).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

CATALOG_VERSION = 1


@dataclass(frozen=True)
class Pattern:
    name: str
    family: str
    direction: int
    bars: int
    description: str
    source: str = 'osa'           # osa = our detector, finviz = Finviz Elite's daily screen

    def record(self) -> dict:
        d = asdict(self)
        d.update(type='pattern', catalog_version=CATALOG_VERSION, key=f'pattern:{self.name}')
        return d


_C = 'candle'
_P = 'chart'
_S = 'setup'

PATTERNS = [
    # ---- candlesticks, one bar
    Pattern('doji', _C, 0, 1, 'open and close nearly equal (body <= 10% of the range)'),
    Pattern('long_legged_doji', _C, 0, 1, 'doji with long upper and lower shadows'),
    Pattern('dragonfly_doji', _C, 1, 1, 'doji at the top of the range after a decline (long lower shadow)'),
    Pattern('gravestone_doji', _C, -1, 1, 'doji at the bottom of the range after a rise (long upper shadow)'),
    Pattern('hammer', _C, 1, 1, 'small body at the top, lower shadow >= 2x body, after a decline'),
    Pattern('hanging_man', _C, -1, 1, 'hammer shape after a rise'),
    Pattern('inverted_hammer', _C, 1, 1, 'small body at the bottom, upper shadow >= 2x body, after a decline'),
    Pattern('shooting_star', _C, -1, 1, 'inverted hammer shape after a rise'),
    Pattern('spinning_top', _C, 0, 1, 'small body in the middle, shadows both longer than the body'),
    Pattern('bull_marubozu', _C, 1, 1, 'long green body with almost no shadows'),
    Pattern('bear_marubozu', _C, -1, 1, 'long red body with almost no shadows'),
    Pattern('bull_belt_hold', _C, 1, 1, 'long green bar opening at its low after a decline'),
    Pattern('bear_belt_hold', _C, -1, 1, 'long red bar opening at its high after a rise'),
    Pattern('long_lower_shadow', _C, 1, 1, 'lower shadow >= 2/3 of the range (buyers rejected the low)'),
    Pattern('long_upper_shadow', _C, -1, 1, 'upper shadow >= 2/3 of the range (sellers rejected the high)'),
    Pattern('wide_range_bull', _C, 1, 1, 'green bar with a range >= 2x the average range and a close in the top quarter'),
    Pattern('wide_range_bear', _C, -1, 1, 'red bar with a range >= 2x the average range and a close in the bottom quarter'),
    # ---- candlesticks, two bars
    Pattern('bull_engulfing', _C, 1, 2, 'green body engulfs the prior red body after a decline'),
    Pattern('bear_engulfing', _C, -1, 2, 'red body engulfs the prior green body after a rise'),
    Pattern('bull_harami', _C, 1, 2, 'small green body inside the prior long red body after a decline'),
    Pattern('bear_harami', _C, -1, 2, 'small red body inside the prior long green body after a rise'),
    Pattern('bull_harami_cross', _C, 1, 2, 'doji inside the prior long red body after a decline'),
    Pattern('bear_harami_cross', _C, -1, 2, 'doji inside the prior long green body after a rise'),
    Pattern('piercing_line', _C, 1, 2, 'green opens below the prior red low and closes above its midpoint'),
    Pattern('dark_cloud_cover', _C, -1, 2, 'red opens above the prior green high and closes below its midpoint'),
    Pattern('tweezer_bottom', _C, 1, 2, 'two bars with matching lows after a decline, the second green'),
    Pattern('tweezer_top', _C, -1, 2, 'two bars with matching highs after a rise, the second red'),
    Pattern('bull_kicker', _C, 1, 2, 'red bar then a green bar gapping above its open'),
    Pattern('bear_kicker', _C, -1, 2, 'green bar then a red bar gapping below its open'),
    Pattern('bull_counterattack', _C, 1, 2, 'long red then long green closing at the red close'),
    Pattern('bear_counterattack', _C, -1, 2, 'long green then long red closing at the green close'),
    Pattern('on_neck', _C, -1, 2, 'long red then a small green closing at the red low (continuation down)'),
    Pattern('inside_bar', _C, 0, 2, 'high and low inside the prior bar (compression)'),
    Pattern('outside_bar', _C, 0, 2, 'high above and low below the prior bar (expansion)'),
    # ---- candlesticks, three or more bars
    Pattern('morning_star', _C, 1, 3, 'long red, small star gapping down, green closing above the red midpoint'),
    Pattern('evening_star', _C, -1, 3, 'long green, small star gapping up, red closing below the green midpoint'),
    Pattern('morning_doji_star', _C, 1, 3, 'morning star with a doji in the middle'),
    Pattern('evening_doji_star', _C, -1, 3, 'evening star with a doji in the middle'),
    Pattern('bull_abandoned_baby', _C, 1, 3, 'doji gapped below a red bar and a green bar gapping above it'),
    Pattern('bear_abandoned_baby', _C, -1, 3, 'doji gapped above a green bar and a red bar gapping below it'),
    Pattern('three_white_soldiers', _C, 1, 3, 'three long green bars, each opening in the prior body, higher closes'),
    Pattern('three_black_crows', _C, -1, 3, 'three long red bars, each opening in the prior body, lower closes'),
    Pattern('three_inside_up', _C, 1, 3, 'bullish harami confirmed by a close above the first bar'),
    Pattern('three_inside_down', _C, -1, 3, 'bearish harami confirmed by a close below the first bar'),
    Pattern('three_outside_up', _C, 1, 3, 'bullish engulfing confirmed by a higher close'),
    Pattern('three_outside_down', _C, -1, 3, 'bearish engulfing confirmed by a lower close'),
    Pattern('upside_tasuki_gap', _C, 1, 3, 'gap up between two green bars, a red bar partly fills it'),
    Pattern('downside_tasuki_gap', _C, -1, 3, 'gap down between two red bars, a green bar partly fills it'),
    Pattern('rising_three_methods', _C, 1, 5, 'long green, three small bars inside it, long green to a new close high'),
    Pattern('falling_three_methods', _C, -1, 5, 'long red, three small bars inside it, long red to a new close low'),
    # ---- chart patterns (zigzag pivots; fires at the confirming break)
    Pattern('double_bottom', _P, 1, 5, 'two lows within the tolerance, close breaks above the high between them'),
    Pattern('double_top', _P, -1, 5, 'two highs within the tolerance, close breaks below the low between them'),
    Pattern('triple_bottom', _P, 1, 7, 'three lows within the tolerance, close breaks the highs between them'),
    Pattern('triple_top', _P, -1, 7, 'three highs within the tolerance, close breaks the lows between them'),
    Pattern('head_shoulders', _P, -1, 7, 'three highs, the middle highest, close breaks the neckline'),
    Pattern('inverse_head_shoulders', _P, 1, 7, 'three lows, the middle lowest, close breaks the neckline'),
    Pattern('ascending_triangle', _P, 1, 6, 'flat highs and rising lows, close breaks above the highs'),
    Pattern('descending_triangle', _P, -1, 6, 'flat lows and falling highs, close breaks below the lows'),
    Pattern('symmetric_triangle_up', _P, 1, 6, 'falling highs and rising lows, close breaks above'),
    Pattern('symmetric_triangle_down', _P, -1, 6, 'falling highs and rising lows, close breaks below'),
    Pattern('rising_wedge', _P, -1, 6, 'rising highs and faster rising lows, close breaks below the lower line'),
    Pattern('falling_wedge', _P, 1, 6, 'falling lows and faster falling highs, close breaks above the upper line'),
    Pattern('channel_up_break', _P, 1, 6, 'parallel rising highs and lows, close breaks above the upper line'),
    Pattern('channel_down_break', _P, 1, 6, 'parallel falling highs and lows, close breaks above the upper line'),
    Pattern('channel_up_breakdown', _P, -1, 6, 'parallel rising highs and lows, close breaks below the lower line'),
    Pattern('cup_handle', _P, 1, 6, 'rounded low between two near-equal highs, a shallow handle, close breaks the rim'),
    Pattern('abcd_bull', _P, 1, 4, 'ABCD continuation: A low, B high, C higher low (38-79% retrace), close breaks B'),
    Pattern('abcd_bear', _P, -1, 4, 'ABCD continuation down: A high, B low, C lower high, close breaks B'),
    Pattern('abcd_bull_reversal', _P, 1, 4, 'classic AB=CD down leg completed at D (CD 0.9-1.1x AB or 1.27-1.62x BC), green bar off D'),
    Pattern('abcd_bear_reversal', _P, -1, 4, 'classic AB=CD up leg completed at D, red bar off D'),
    # ---- intraday setups
    Pattern('bull_flag', _S, 1, 20, 'pole up >= 3% (or 3 ATR), flag retraces <= 50% on lighter volume, close breaks the flag high'),
    Pattern('bear_flag', _S, -1, 20, 'pole down, flag retraces <= 50%, close breaks the flag low'),
    Pattern('bull_pennant', _S, 1, 20, 'pole up, flag narrowing to a point, close breaks above'),
    Pattern('micro_pullback', _S, 1, 6, '1-3 red bars in a strong move up, then a bar breaks the prior high'),
    Pattern('vwap_reclaim', _S, 1, 10, 'close back above the session VWAP after 5+ bars below'),
    Pattern('vwap_rejection', _S, -1, 10, 'close back below the session VWAP after 5+ bars above'),
    Pattern('vwap_bounce', _S, 1, 3, 'above VWAP, low touches it, close back up green'),
    Pattern('red_to_green', _S, 1, 2, 'below the prior close today, close crosses above it'),
    Pattern('green_to_red', _S, -1, 2, 'above the prior close today, close crosses below it'),
    Pattern('gap_and_go', _S, 1, 15, 'gap >= 4% at the open, close breaks the pre-market high in the first 30 minutes'),
    Pattern('gap_fade', _S, -1, 15, 'gap >= 4% at the open, close breaks the opening range low in the first 30 minutes'),
    Pattern('premarket_high_break', _S, 1, 2, 'first regular-session close above the pre-market high'),
    Pattern('hod_break', _S, 1, 2, 'close above the high of day after it held 10+ bars'),
    Pattern('lod_break', _S, -1, 2, 'close below the low of day after it held 10+ bars'),
    Pattern('orb_break_up', _S, 1, 2, 'first close above the 9:30-9:45 opening range'),
    Pattern('orb_break_down', _S, -1, 2, 'first close below the 9:30-9:45 opening range'),
    Pattern('volume_surge_up', _S, 1, 1, 'green bar on >= 5x the average volume, close in the top third'),
    Pattern('volume_surge_down', _S, -1, 1, 'red bar on >= 5x the average volume, close in the bottom third'),
    Pattern('bottom_reversal', _S, 1, 10, '5+ red bars, RSI(14) < 20, an indecision or hammer bar, then the first close above the prior bar high'),
    Pattern('top_reversal', _S, -1, 10, '5+ green bars, RSI(14) > 80, an indecision or shooting star bar, then the first close below the prior bar low'),
    Pattern('ema9_pullback', _S, 1, 6, 'trend up (EMA 9 > EMA 20, rising), low touches the EMA 9, close back above it green'),
    Pattern('ema20_pullback', _S, 1, 6, 'trend up, low touches the EMA 20 (not 9), close back above it green'),
    Pattern('ema9_loss', _S, -1, 3, 'trend up, first close under the EMA 9 after 10+ bars above it (trend riders exit)'),
    Pattern('support_bounce', _S, 1, 3, 'low within 0.5% of the prior day low / pre-market low / a whole or half dollar, close back up green'),
    Pattern('resistance_reject', _S, -1, 3, 'high within 0.5% of the prior day high / pre-market high / a whole or half dollar, close back down red'),
    Pattern('prior_high_break', _S, 1, 2, 'first close above the prior day high'),
]

# Finviz Elite's daily screens (ta_candlestick_*, ta_pattern_*): imported as detections on daily bars.
FINVIZ_CANDLES = {
    'lls': ('long_lower_shadow', 1), 'lus': ('long_upper_shadow', -1), 'h': ('hammer', 1),
    'ih': ('inverted_hammer', 1), 'stw': ('spinning_top_white', 0), 'stb': ('spinning_top_black', 0),
    'd': ('doji', 0), 'dd': ('dragonfly_doji', 1), 'gd': ('gravestone_doji', -1),
    'mw': ('marubozu_white', 1), 'mb': ('marubozu_black', -1),
}
FINVIZ_PATTERNS = {
    'horizontal': 0, 'horizontal2': 0, 'tlresistance': -1, 'tlresistance2': -1, 'tlsupport': 1, 'tlsupport2': 1,
    'wedgeup': -1, 'wedgeup2': -1, 'wedgedown': 1, 'wedgedown2': 1, 'wedgeresistance': 1, 'wedgeresistance2': 1,
    'wedgesupport': -1, 'wedgesupport2': -1, 'wedge': 0, 'wedge2': 0, 'channelup': 1, 'channelup2': 1,
    'channeldown': -1, 'channeldown2': -1, 'channel': 0, 'channel2': 0, 'doubletop': -1, 'doublebottom': 1,
    'multipletop': -1, 'multiplebottom': 1, 'headandshoulders': -1, 'headandshouldersinv': 1,
}
for _code, (_name, _dir) in FINVIZ_CANDLES.items():
    PATTERNS.append(Pattern(f'fv_{_name}', 'finviz', _dir, 1, f'Finviz Elite daily candlestick screen ta_candlestick_{_code}',
                            source='finviz'))
for _code, _dir in FINVIZ_PATTERNS.items():
    PATTERNS.append(Pattern(f'fv_{_code}', 'finviz', _dir, 0, f'Finviz Elite daily chart pattern screen ta_pattern_{_code}'
                            + (' (strong)' if _code.endswith('2') else ''), source='finviz'))

BY_NAME = {p.name: p for p in PATTERNS}
assert len(BY_NAME) == len(PATTERNS), 'duplicate pattern names'


def get(name: str) -> Pattern:
    return BY_NAME[name]


def direction(name: str) -> int:
    p = BY_NAME.get(name)
    return p.direction if p else 0


def records() -> list[dict]:
    return [p.record() for p in PATTERNS]
