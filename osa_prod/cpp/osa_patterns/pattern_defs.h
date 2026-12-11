/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// pattern_defs.h: the pattern definitions (kind 20 records) with their descriptions, as osa_public's
// python/osa_sip/osa_sip/patterns/catalog.py PATTERNS (recorded from catalog.records(); catalog version 1).
// The detectors' own catalog (name, family, direction, bars) is cpp/osa_trader/patterns_catalog.h; osa_patterns_tool
// catalog refuses to run when the two disagree. automate/tests/run_osa_patterns_tool_tests.sh checks the output.
#ifndef OSA_PATTERNS_PATTERN_DEFS_H
#define OSA_PATTERNS_PATTERN_DEFS_H

namespace osapat {

struct Def { const char *name, *family; int direction, bars; const char *description, *source; };

inline const int CATALOG_VERSION = 1;

inline const Def DEFS[] = {
    {"doji", "candle", 0, 1, "open and close nearly equal (body <= 10% of the range)", "osa"},
    {"long_legged_doji", "candle", 0, 1, "doji with long upper and lower shadows", "osa"},
    {"dragonfly_doji", "candle", 1, 1, "doji at the top of the range after a decline (long lower shadow)", "osa"},
    {"gravestone_doji", "candle", -1, 1, "doji at the bottom of the range after a rise (long upper shadow)", "osa"},
    {"hammer", "candle", 1, 1, "small body at the top, lower shadow >= 2x body, after a decline", "osa"},
    {"hanging_man", "candle", -1, 1, "hammer shape after a rise", "osa"},
    {"inverted_hammer", "candle", 1, 1, "small body at the bottom, upper shadow >= 2x body, after a decline", "osa"},
    {"shooting_star", "candle", -1, 1, "inverted hammer shape after a rise", "osa"},
    {"spinning_top", "candle", 0, 1, "small body in the middle, shadows both longer than the body", "osa"},
    {"bull_marubozu", "candle", 1, 1, "long green body with almost no shadows", "osa"},
    {"bear_marubozu", "candle", -1, 1, "long red body with almost no shadows", "osa"},
    {"bull_belt_hold", "candle", 1, 1, "long green bar opening at its low after a decline", "osa"},
    {"bear_belt_hold", "candle", -1, 1, "long red bar opening at its high after a rise", "osa"},
    {"long_lower_shadow", "candle", 1, 1, "lower shadow >= 2/3 of the range (buyers rejected the low)", "osa"},
    {"long_upper_shadow", "candle", -1, 1, "upper shadow >= 2/3 of the range (sellers rejected the high)", "osa"},
    {"wide_range_bull", "candle", 1, 1, "green bar with a range >= 2x the average range and a close in the top quarter", "osa"},
    {"wide_range_bear", "candle", -1, 1, "red bar with a range >= 2x the average range and a close in the bottom quarter", "osa"},
    {"bull_engulfing", "candle", 1, 2, "green body engulfs the prior red body after a decline", "osa"},
    {"bear_engulfing", "candle", -1, 2, "red body engulfs the prior green body after a rise", "osa"},
    {"bull_harami", "candle", 1, 2, "small green body inside the prior long red body after a decline", "osa"},
    {"bear_harami", "candle", -1, 2, "small red body inside the prior long green body after a rise", "osa"},
    {"bull_harami_cross", "candle", 1, 2, "doji inside the prior long red body after a decline", "osa"},
    {"bear_harami_cross", "candle", -1, 2, "doji inside the prior long green body after a rise", "osa"},
    {"piercing_line", "candle", 1, 2, "green opens below the prior red low and closes above its midpoint", "osa"},
    {"dark_cloud_cover", "candle", -1, 2, "red opens above the prior green high and closes below its midpoint", "osa"},
    {"tweezer_bottom", "candle", 1, 2, "two bars with matching lows after a decline, the second green", "osa"},
    {"tweezer_top", "candle", -1, 2, "two bars with matching highs after a rise, the second red", "osa"},
    {"bull_kicker", "candle", 1, 2, "red bar then a green bar gapping above its open", "osa"},
    {"bear_kicker", "candle", -1, 2, "green bar then a red bar gapping below its open", "osa"},
    {"bull_counterattack", "candle", 1, 2, "long red then long green closing at the red close", "osa"},
    {"bear_counterattack", "candle", -1, 2, "long green then long red closing at the green close", "osa"},
    {"on_neck", "candle", -1, 2, "long red then a small green closing at the red low (continuation down)", "osa"},
    {"inside_bar", "candle", 0, 2, "high and low inside the prior bar (compression)", "osa"},
    {"outside_bar", "candle", 0, 2, "high above and low below the prior bar (expansion)", "osa"},
    {"morning_star", "candle", 1, 3, "long red, small star gapping down, green closing above the red midpoint", "osa"},
    {"evening_star", "candle", -1, 3, "long green, small star gapping up, red closing below the green midpoint", "osa"},
    {"morning_doji_star", "candle", 1, 3, "morning star with a doji in the middle", "osa"},
    {"evening_doji_star", "candle", -1, 3, "evening star with a doji in the middle", "osa"},
    {"bull_abandoned_baby", "candle", 1, 3, "doji gapped below a red bar and a green bar gapping above it", "osa"},
    {"bear_abandoned_baby", "candle", -1, 3, "doji gapped above a green bar and a red bar gapping below it", "osa"},
    {"three_white_soldiers", "candle", 1, 3, "three long green bars, each opening in the prior body, higher closes", "osa"},
    {"three_black_crows", "candle", -1, 3, "three long red bars, each opening in the prior body, lower closes", "osa"},
    {"three_inside_up", "candle", 1, 3, "bullish harami confirmed by a close above the first bar", "osa"},
    {"three_inside_down", "candle", -1, 3, "bearish harami confirmed by a close below the first bar", "osa"},
    {"three_outside_up", "candle", 1, 3, "bullish engulfing confirmed by a higher close", "osa"},
    {"three_outside_down", "candle", -1, 3, "bearish engulfing confirmed by a lower close", "osa"},
    {"upside_tasuki_gap", "candle", 1, 3, "gap up between two green bars, a red bar partly fills it", "osa"},
    {"downside_tasuki_gap", "candle", -1, 3, "gap down between two red bars, a green bar partly fills it", "osa"},
    {"rising_three_methods", "candle", 1, 5, "long green, three small bars inside it, long green to a new close high", "osa"},
    {"falling_three_methods", "candle", -1, 5, "long red, three small bars inside it, long red to a new close low", "osa"},
    {"double_bottom", "chart", 1, 5, "two lows within the tolerance, close breaks above the high between them", "osa"},
    {"double_top", "chart", -1, 5, "two highs within the tolerance, close breaks below the low between them", "osa"},
    {"triple_bottom", "chart", 1, 7, "three lows within the tolerance, close breaks the highs between them", "osa"},
    {"triple_top", "chart", -1, 7, "three highs within the tolerance, close breaks the lows between them", "osa"},
    {"head_shoulders", "chart", -1, 7, "three highs, the middle highest, close breaks the neckline", "osa"},
    {"inverse_head_shoulders", "chart", 1, 7, "three lows, the middle lowest, close breaks the neckline", "osa"},
    {"ascending_triangle", "chart", 1, 6, "flat highs and rising lows, close breaks above the highs", "osa"},
    {"descending_triangle", "chart", -1, 6, "flat lows and falling highs, close breaks below the lows", "osa"},
    {"symmetric_triangle_up", "chart", 1, 6, "falling highs and rising lows, close breaks above", "osa"},
    {"symmetric_triangle_down", "chart", -1, 6, "falling highs and rising lows, close breaks below", "osa"},
    {"rising_wedge", "chart", -1, 6, "rising highs and faster rising lows, close breaks below the lower line", "osa"},
    {"falling_wedge", "chart", 1, 6, "falling lows and faster falling highs, close breaks above the upper line", "osa"},
    {"channel_up_break", "chart", 1, 6, "parallel rising highs and lows, close breaks above the upper line", "osa"},
    {"channel_down_break", "chart", 1, 6, "parallel falling highs and lows, close breaks above the upper line", "osa"},
    {"channel_up_breakdown", "chart", -1, 6, "parallel rising highs and lows, close breaks below the lower line", "osa"},
    {"cup_handle", "chart", 1, 6, "rounded low between two near-equal highs, a shallow handle, close breaks the rim", "osa"},
    {"abcd_bull", "chart", 1, 4, "ABCD continuation: A low, B high, C higher low (38-79% retrace), close breaks B", "osa"},
    {"abcd_bear", "chart", -1, 4, "ABCD continuation down: A high, B low, C lower high, close breaks B", "osa"},
    {"abcd_bull_reversal", "chart", 1, 4, "classic AB=CD down leg completed at D (CD 0.9-1.1x AB or 1.27-1.62x BC), green bar off D", "osa"},
    {"abcd_bear_reversal", "chart", -1, 4, "classic AB=CD up leg completed at D, red bar off D", "osa"},
    {"bull_flag", "setup", 1, 20, "pole up >= 3% (or 3 ATR), flag retraces <= 50% on lighter volume, close breaks the flag high", "osa"},
    {"bear_flag", "setup", -1, 20, "pole down, flag retraces <= 50%, close breaks the flag low", "osa"},
    {"bull_pennant", "setup", 1, 20, "pole up, flag narrowing to a point, close breaks above", "osa"},
    {"micro_pullback", "setup", 1, 6, "1-3 red bars in a strong move up, then a bar breaks the prior high", "osa"},
    {"vwap_reclaim", "setup", 1, 10, "close back above the session VWAP after 5+ bars below", "osa"},
    {"vwap_rejection", "setup", -1, 10, "close back below the session VWAP after 5+ bars above", "osa"},
    {"vwap_bounce", "setup", 1, 3, "above VWAP, low touches it, close back up green", "osa"},
    {"red_to_green", "setup", 1, 2, "below the prior close today, close crosses above it", "osa"},
    {"green_to_red", "setup", -1, 2, "above the prior close today, close crosses below it", "osa"},
    {"gap_and_go", "setup", 1, 15, "gap >= 4% at the open, close breaks the pre-market high in the first 30 minutes", "osa"},
    {"gap_fade", "setup", -1, 15, "gap >= 4% at the open, close breaks the opening range low in the first 30 minutes", "osa"},
    {"premarket_high_break", "setup", 1, 2, "first regular-session close above the pre-market high", "osa"},
    {"hod_break", "setup", 1, 2, "close above the high of day after it held 10+ bars", "osa"},
    {"lod_break", "setup", -1, 2, "close below the low of day after it held 10+ bars", "osa"},
    {"orb_break_up", "setup", 1, 2, "first close above the 9:30-9:45 opening range", "osa"},
    {"orb_break_down", "setup", -1, 2, "first close below the 9:30-9:45 opening range", "osa"},
    {"volume_surge_up", "setup", 1, 1, "green bar on >= 5x the average volume, close in the top third", "osa"},
    {"volume_surge_down", "setup", -1, 1, "red bar on >= 5x the average volume, close in the bottom third", "osa"},
    {"bottom_reversal", "setup", 1, 10, "5+ red bars, RSI(14) < 20, an indecision or hammer bar, then the first close above the prior bar high", "osa"},
    {"top_reversal", "setup", -1, 10, "5+ green bars, RSI(14) > 80, an indecision or shooting star bar, then the first close below the prior bar low", "osa"},
    {"ema9_pullback", "setup", 1, 6, "trend up (EMA 9 > EMA 20, rising), low touches the EMA 9, close back above it green", "osa"},
    {"ema20_pullback", "setup", 1, 6, "trend up, low touches the EMA 20 (not 9), close back above it green", "osa"},
    {"ema9_loss", "setup", -1, 3, "trend up, first close under the EMA 9 after 10+ bars above it (trend riders exit)", "osa"},
    {"support_bounce", "setup", 1, 3, "low within 0.5% of the prior day low / pre-market low / a whole or half dollar, close back up green", "osa"},
    {"resistance_reject", "setup", -1, 3, "high within 0.5% of the prior day high / pre-market high / a whole or half dollar, close back down red", "osa"},
    {"prior_high_break", "setup", 1, 2, "first close above the prior day high", "osa"},
    {"fv_long_lower_shadow", "finviz", 1, 1, "Finviz Elite daily candlestick screen ta_candlestick_lls", "finviz"},
    {"fv_long_upper_shadow", "finviz", -1, 1, "Finviz Elite daily candlestick screen ta_candlestick_lus", "finviz"},
    {"fv_hammer", "finviz", 1, 1, "Finviz Elite daily candlestick screen ta_candlestick_h", "finviz"},
    {"fv_inverted_hammer", "finviz", 1, 1, "Finviz Elite daily candlestick screen ta_candlestick_ih", "finviz"},
    {"fv_spinning_top_white", "finviz", 0, 1, "Finviz Elite daily candlestick screen ta_candlestick_stw", "finviz"},
    {"fv_spinning_top_black", "finviz", 0, 1, "Finviz Elite daily candlestick screen ta_candlestick_stb", "finviz"},
    {"fv_doji", "finviz", 0, 1, "Finviz Elite daily candlestick screen ta_candlestick_d", "finviz"},
    {"fv_dragonfly_doji", "finviz", 1, 1, "Finviz Elite daily candlestick screen ta_candlestick_dd", "finviz"},
    {"fv_gravestone_doji", "finviz", -1, 1, "Finviz Elite daily candlestick screen ta_candlestick_gd", "finviz"},
    {"fv_marubozu_white", "finviz", 1, 1, "Finviz Elite daily candlestick screen ta_candlestick_mw", "finviz"},
    {"fv_marubozu_black", "finviz", -1, 1, "Finviz Elite daily candlestick screen ta_candlestick_mb", "finviz"},
    {"fv_horizontal", "finviz", 0, 0, "Finviz Elite daily chart pattern screen ta_pattern_horizontal", "finviz"},
    {"fv_horizontal2", "finviz", 0, 0, "Finviz Elite daily chart pattern screen ta_pattern_horizontal2 (strong)", "finviz"},
    {"fv_tlresistance", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_tlresistance", "finviz"},
    {"fv_tlresistance2", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_tlresistance2 (strong)", "finviz"},
    {"fv_tlsupport", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_tlsupport", "finviz"},
    {"fv_tlsupport2", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_tlsupport2 (strong)", "finviz"},
    {"fv_wedgeup", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgeup", "finviz"},
    {"fv_wedgeup2", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgeup2 (strong)", "finviz"},
    {"fv_wedgedown", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgedown", "finviz"},
    {"fv_wedgedown2", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgedown2 (strong)", "finviz"},
    {"fv_wedgeresistance", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgeresistance", "finviz"},
    {"fv_wedgeresistance2", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgeresistance2 (strong)", "finviz"},
    {"fv_wedgesupport", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgesupport", "finviz"},
    {"fv_wedgesupport2", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedgesupport2 (strong)", "finviz"},
    {"fv_wedge", "finviz", 0, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedge", "finviz"},
    {"fv_wedge2", "finviz", 0, 0, "Finviz Elite daily chart pattern screen ta_pattern_wedge2 (strong)", "finviz"},
    {"fv_channelup", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_channelup", "finviz"},
    {"fv_channelup2", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_channelup2 (strong)", "finviz"},
    {"fv_channeldown", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_channeldown", "finviz"},
    {"fv_channeldown2", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_channeldown2 (strong)", "finviz"},
    {"fv_channel", "finviz", 0, 0, "Finviz Elite daily chart pattern screen ta_pattern_channel", "finviz"},
    {"fv_channel2", "finviz", 0, 0, "Finviz Elite daily chart pattern screen ta_pattern_channel2 (strong)", "finviz"},
    {"fv_doubletop", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_doubletop", "finviz"},
    {"fv_doublebottom", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_doublebottom", "finviz"},
    {"fv_multipletop", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_multipletop", "finviz"},
    {"fv_multiplebottom", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_multiplebottom", "finviz"},
    {"fv_headandshoulders", "finviz", -1, 0, "Finviz Elite daily chart pattern screen ta_pattern_headandshoulders", "finviz"},
    {"fv_headandshouldersinv", "finviz", 1, 0, "Finviz Elite daily chart pattern screen ta_pattern_headandshouldersinv", "finviz"}
};

}  // namespace osapat

#endif
