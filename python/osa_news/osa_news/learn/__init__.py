# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The runner-learning job (osa_news.sh learn): every trading day, what ran, what we knew before it ran, what we did,
and what we missed; plus the closed-market (overnight / weekend / holiday) run priors and the news phrase database.

Read-only for production: it reads $OSA_DATA (news store, hot events, facts, calibration, SIP list archives,
trading ledgers) and writes only under its output folder (--data-out, else $OSA_LEARN_OUT, else
$OSA_DATA/learn). Minute bars come from Alpaca market data (feed sip, keys from the news key store, never shown),
cached under <out>/cache/.

  <out>/runners/<day>.jsonl     one record a line, 'type' one of:
        runner       a session runner (pre-market >= +20% from the prior close with >= $1M traded, intraday >= +20%
                     from the 9:30 open, after-hours >= +15% from the 16:00 close): times of first +5 / +10 %,
                     peak, $ volume, building volume, float / short float, price bucket
        dump         the same, down (-20 / -20 / -15 %), used as the phrase database's down label
        news         every primary-subject news item published in a session that day: volume after the news
                     (1/5/15/30 min) vs the same-window 20-day baseline and the 30 min before, $ volume, trade count,
                     price move, runner label (a runner of that day starting within 2 h after it)
        signal       what we could have known before a runner's first +5 % (news, simulated hot, SIP list, volume)
        action       what we did: hot list events (real, and simulated from the store for days before the live hot
                     list), SIP list stamps / ranks, trading ledger events (placed / filled / refused)
        miss         a runner nothing caught before its first +5 %, with a reason code (MISS_REASONS)
        false_alarm  an up-rated hot item (explode / up_lot) of a session that did not run
  <out>/priors/closed_market.jsonl   closed-market items with the next session's pre-market outcome
  <out>/priors/priors.json           smoothed P(run) / P(dump) per catalyst, rating, price, float, source ...
  <out>/trends.json                  rolling 5 / 20 / 60 trading-day rates (learn/trends.py)
  <out>/phrases/                     the news phrase database (learn/phrases.py)

Records are append-only: a rerun of a day adds only records whose 'key' is not in the day file yet.
"""

DEFAULT_SETTINGS = {
    'pre_run_pct': 20.0, 'pre_min_dollars': 1e6, 'regular_run_pct': 20.0, 'post_run_pct': 15.0,
    'label_window_min': 120,        # a news item is a runner item when a runner's first +5 % comes within this long
    'baseline_days': 20,            # same-window volume baseline: the prior trading days' 30 minute bars
    'baseline_floor_usd_min': 2000.0,   # the baseline's floor in dollars a minute (thin pre-market / after-hours)
    'sim_lag_sec': 60,              # simulated hot list: an item is seen this long after it was published
    'horizons': [1, 5, 15, 30],
}
