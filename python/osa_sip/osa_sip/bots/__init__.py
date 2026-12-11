# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The bot toolkit (design rule 11/05 "Think like a BOT"; OSA_1105_FINDINGS.md "Think like a BOT", "bot flush-buy,
VWAP-sell", the trapped-bot principle). SHADOW ONLY: nothing here places, changes or cancels an order.

  levels.py   the nightly level map per premium name and 3x ETF -> var/osa_sip_run_cpp/level_map.json
              (prior-day H/L/C, pre-market H/L, round numbers, the largest call / put open interest strikes, ATR(5m),
              the typical sweep depth per level type)
  live.py     the event clock (the open, 10:00, noon, 14:00, the 15:50 3x rebalance, expiry days), the group-sync
              detector (3+ of the crowded group making a session low / high within a few minutes) and the market
              regime tag (SPY vs VWAP, group breadth, crash day)
  shadow.py   the shadow resting orders: per mapped level a would-be resting buy at the level minus the typical
              overshoot, the stop beyond the p75 sweep depth (never at a round number), the exit at VWAP minus 20
              cents; their fills and outcomes from the 1 minute bars ('bot_shadow' ledger lines)
  replay.py   the same engine over past days' 1 minute bars: fills, win rate, P&L at $2k, worst case, per regime
"""
