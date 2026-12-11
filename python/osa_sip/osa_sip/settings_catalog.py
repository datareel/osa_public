# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
What every SIP manager and SIP trader setting means, for the settings GUI (settings_gui.py).

One Setting per key of TradeSettings (broker/settings.py) and of the manager's DEFAULT_CONFIG
(manager.py): its group, a label, the unit, the allowed range, what it does and what raising or
lowering it changes. The tests check that every key of both has an entry here, so a new setting
can't be added without explaining it.
"""

from __future__ import annotations

import json

from dataclasses import dataclass


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    kind: str                  # float, int, bool, time, date, choice, symbols, ints, sessions, ratings, plus the manager's
    #                            structured kinds: weekdays, dates, windows, anchors, profiles,
    #                            profile_order, profile_minutes, args
    help: str                  # what it is
    impact: str                # what changing it does
    unit: str = ''
    min: float | None = None
    max: float | None = None
    choices: tuple = ()
    caution: str = ''          # shown in amber: a change here needs extra care
    live: str = ''             # trader: the live_* setting that replaces it in live mode
    virtual_max: float | None = None   # a virtual / replay account's own highest value (None: max)


@dataclass(frozen=True)
class Group:
    name: str
    about: str
    settings: tuple


# ------------------------------------------------------------------------------------------------
# SIP trader: ~/osa_data/trading/trade_settings.json (read at the start of every 5 minute cycle)
# ------------------------------------------------------------------------------------------------
TRADER_GROUPS = (
    Group('Position size and risk',
          "Hard limits every new position is checked against (risk.check_entry). AGBRF can lower the risk "
          "per trade below max_risk_per_trade, never raise it.", (
              Setting('max_position_dollars', 'Position cost limit', 'float', unit='$', min=1,
                      help="Most one position may cost: every planned buy chunk at its limit price.",
                      impact="Higher: more shares per trade, so bigger wins and losses, and fewer positions fit in "
                             "the settled cash. Lower: smaller positions; a cheap stop distance can still be capped "
                             "by this before the risk limit. In extended hours it is multiplied by ext_size_factor.",
                      live='live_position_dollars'),
              Setting('max_risk_per_trade', 'Risk per trade (hard cap)', 'float', unit='$', min=0,
                      help="Dollars lost if the stop hits with every chunk filled. Shares = the smaller of "
                           "risk / (average buy - stop) and position cost / average buy.",
                      impact="The ceiling for AGBRF's risk per trade. Higher lets AGBRF size up when behind the "
                             "goal; lower caps every trade. Too low makes tight stops round to 0 shares (no trade).",
                      live='live_max_risk_per_trade'),
              Setting('max_total_exposure', 'Total exposure limit', 'float', unit='$', min=0,
                      help="Open positions plus working buys, at current prices. Also never above the "
                           "start-of-day settled cash (cash account).",
                      impact="Lower: fewer or smaller positions at the same time. Raising it above your settled "
                             "cash changes nothing: the settled cash still caps it."),
              Setting('max_open_positions', 'Open positions', 'int', min=0, max=50,
                      help="Positions held or with a working entry, at the same time. With dynamic_positions on "
                           "this is replaced by the market-conditions count.",
                      impact="Higher: more trades in parallel and more of the cash in use. Lower: fewer, and the "
                             "remaining slots go to the best ranked picks first.",
                      live='live_max_positions'),
              Setting('max_orders_per_day', 'Orders per day', 'int', min=1, max=500, virtual_max=10000,
                      help="Every place and replace counts, exits too. Checked only for new entries.",
                      impact="Too low can block entries late in the day after stop/target replaces. Exits are "
                             "never blocked by it.", live='live_max_orders_per_day'),
              Setting('order_cap_per_min', 'Order-rate cap a minute', 'int', min=0, max=500,
                      help="Hard cap of broker requests (each order placed, each replace, each cancel) in any 60 s, "
                           "counted across every trader process of the mode. Over it the request is not sent and "
                           "the kill switch trips (order_cap: live by hand, paper clears at the next 4:00). Exits, "
                           "cancels and stop / target replaces may go to twice it. "
                           "0 = off. Live is never looser than live_order_cap_per_min.",
                      impact="Too low trips the kill switch on a busy open (paper peak so far: 15 a minute). Too high "
                             "lets a runaway loop send more orders before it is stopped.",
                      caution="A safety guard: keep it on."),
              Setting('order_cap_per_10min', 'Order-rate cap per 10 min', 'int', min=0, max=5000,
                      help="The same cap over any 10 minutes (paper peak so far: 32). 0 = off.",
                      impact="Same as the cap a minute, over a longer window.", caution="A safety guard: keep it on."),
              Setting('max_broker_positions', 'Broker positions hard cap', 'int', min=0, max=500,
                      help="Before any buy: the broker's positions plus its working buys (tickers). A buy of a new "
                           "ticker at the cap is refused; the broker showing more positions than the cap (a runaway) "
                           "trips the kill switch. Never below the trader's own books (open positions + news slots + "
                           "the news book). 0 = off.",
                      impact="Lower than the account's own holdings blocks every new buy.",
                      caution="A safety guard: keep it on."),
              Setting('max_entry_buys_per_ticker', 'Working entry buys a ticker', 'int', min=0, max=20,
                      help="Working entry buy orders one ticker may have at the same time (one ladder is 3, an add "
                           "1): one open entry a ticker. 0 = off.",
                      impact="Too low refuses the last chunks of a ladder.", caution="A safety guard: keep it on."),
              Setting('max_daily_loss', 'Daily loss kill switch', 'float', unit='$', min=0,
                      help="Realized + unrealized loss today. Reaching it trips the kill switch: no new orders "
                           "until you clear it (osa_trader.sh unkill).",
                      impact="Lower: stops a bad day sooner. Higher: lets a bad day run further. Keep it a few "
                             "times the risk per trade.", live='live_max_daily_loss'),
              Setting('max_api_errors', 'Broker errors in a row', 'int', min=1, max=100,
                      help="Cycles in a row with a Webull infrastructure error (connection, timeout, server "
                           "error, rate limit) that trip the kill switch. Orders the broker refuses never count. "
                           "This trip clears on its own at the next pre-market start (4:00 ET).",
                      impact="Lower: stops sooner on a broker outage, but a short glitch can stop the day."),
              Setting('limit_band_pct', 'Limit band (regular session)', 'float', unit='%', min=0.5, max=50,
                      help="A sell limit more than this % under the last price (a buy more than this % over it) is "
                           "not sent as it is: an exit target is moved, a buy is skipped. A target under the "
                           "average cost is moved up to the cost.",
                      impact="Lower: fewer orders refused as 'too deviated'. Too low can move targets that were fine."),
              Setting('min_stop_pct', 'Minimum stop distance (regular)', 'float', unit='%', min=0, max=20,
                      help="A regular-session entry's stop at least this % under the buy (a wider plan stop is kept); "
                           "the risk limit then sizes it smaller. 0: off.",
                      impact="Higher: fewer shakeout stop-outs, smaller positions."),
              Setting('ext_min_stop_pct', 'Ext minimum stop distance', 'float', unit='%', min=0, max=20,
                      help="A pre-market / after-hours entry's stop goes at least this % under the buy (the plan's "
                           "stop is widened to it). The stop is only watched outside 9:30-16:00. 0: off.",
                      impact="Higher: fewer stop-outs on noise in a thin book, fewer shares for the same risk."),
              Setting('ext_stop_atr_mult', 'Ext stop x ATR', 'float', min=0, max=3,
                      help="The extended-hours stop is also at least this many times the daily ATR % under the buy. "
                           "0: off.",
                      impact="Higher: more room on volatile stocks, smaller positions."),
              Setting('ext_min_reward_risk', 'Ext minimum reward / risk', 'float', min=0, max=5,
                      help="With the widened stop, Target 1 must still pay at least this much of the risk, or the "
                           "extended-hours entry is skipped.",
                      impact="Higher: fewer pre-market / after-hours trades, only the roomy ones."),
              Setting('ext_entry_ttl_min', 'Ext buy time limit', 'int', unit='min', min=0, max=480,
                      help="A pre-market / after-hours buy still working after this many minutes is cancelled "
                           "(the stock is not entered again that day). 0: off (the default since the 11/06 funnel "
                           "audit: the 30 min expiry cost -$1.1k over 11/02-11/06; the setup-broken cancel still "
                           "guards a resting buy). 30: the old rule.",
                      impact="Lower: no stale buys filling hours later on the way down; some later fills missed."),
              Setting('regular_entry_ttl_min', 'Regular-session buy time limit', 'int', unit='min', min=0, max=390,
                      help="A regular-session (9:30-16:00) entry buy still working after this many minutes is "
                           "cancelled (the stock is not entered again that day). Candle and China buys keep their own "
                           "limits; the personal quota's forced buys are never cancelled by it. 0: off. 11/03 review: 15 "
                           "blocked 8 losers and 2 winners of 24 main trips (+$1,560).",
                      impact="Lower: no buy resting for an hour and filling on the way down (CNSY 39 min, EBS 152 "
                             "min); some slow pullback fills are missed."),
              Setting('regular_entry_ttl_away_pct', 'Buy time limit: only when the price ran away', 'float',
                      unit='%', min=0, max=100,
                      help="Above 0: a regular-session buy past regular_entry_ttl_min is cancelled only when the last "
                           "price is more than this % over its limit (last > limit x (1 + %/100)); a buy the price "
                           "is still near keeps resting. No price: cancelled at the time limit as before. 0: off "
                           "(cancelled at the time limit).",
                      impact="Higher: slow pullback fills near the limit are kept; buys the stock ran away from are "
                             "still cancelled. 11/05: the 15 min limit cancelled 15 of main's 17 buys."),
              Setting('regular_entry_ttl_hard_min', 'Buy hard time limit', 'int', unit='min', min=0, max=390,
                      help="A regular-session entry buy still working after this many minutes is always cancelled, "
                           "whatever the price (with regular_entry_ttl_away_pct the buys near their limit rest until "
                           "this). Candle / China buys and the personal quota's forced buys excepted. 0: off.",
                      impact="Lower: no buy resting for an hour (CNSY 39 min, EBS 152 min on 11/03)."),
              Setting('resting_recheck_mode', 'Re-check: cancel on', 'choice', choices=('any', 'hard'),
                      help="any: the re-check cancels on any step 1 / 2 refusal. hard: only on a step 1 hard flag, a "
                           "manual override block, or the grid's align 2 or more under the align when the buy was "
                           "placed (entry_levels); other refusals are logged once (entry_recheck_kept) and the buy "
                           "rests. No align at placement: as any.",
                      impact="hard: a grid flicker from 3 to 2 aligned frames no longer cancels the buy."),
              Setting('resting_entry_recheck', 'Re-check resting buys every cycle', 'bool',
                      help="Every 5 minute cycle the pre-buy steps 1 (toxicity) and 2 (the 4-chart grid / score) run "
                           "again on each working entry buy; a refusal cancels that ticker's working buys "
                           "(entry_rechecked in the ledger, with the step and the reason). Never the fast pass or the "
                           "personal quota's forced buys.",
                      impact="On: a buy placed on a grid that has since turned is cancelled before it fills."),
              Setting('missed_entry', 'Entry state Missed', 'choice', choices=('refuse', 'half'),
                      help="A list row whose entry state is Missed (the price at the plan's likely peak): 'half' buys "
                           "it at half size, sized to its stop (the 11/06 funnel audit: -$1.1k as a refusal over "
                           "11/02-11/06, +$0.5k with a trail); 'refuse': the old rule (no buy).",
                      impact="half: some late chases at half size; refuse: rollback."),
              Setting('halt_guard', 'Halt guard', 'bool',
                      help="No new buy while the ticker is halted (a Nasdaq Trader halt in the news database without "
                           "a resumption) or within halt_guard_resume_min minutes after its resume ('step3 halt: "
                           "...'), and a working entry buy is cancelled when its ticker is halted after it went in "
                           "(entry_halted). Never the personal quota's forced buys. No news data never refuses.",
                      impact="On: no buy filling at a LULD reopen (11/03 DTST -$652, CNSY through 3 halts)."),
              Setting('halt_guard_resume_min', 'Halt guard: minutes after a resume', 'int', unit='min', min=0, max=120,
                      help="With halt_guard: no new buy until this many minutes after the halt's resumption. 0: only "
                           "while halted.",
                      impact="Higher: skips more of the volatile minutes after a reopen."),
              Setting('pre_entry_cancel_at_open', 'Cancel pre-market buys at 9:30', 'bool',
                      help="A pre-market buy still working at the open is cancelled.",
                      impact="On: no pre-market price filling in the regular session."),
              Setting('pre_entry_cancel_before_open_min', 'Cancel pre-market buys this early', 'int', unit='min', min=0,
                      max=30,
                      help="With pre_entry_cancel_at_open: a pre-market buy is cancelled this many minutes before 9:30, "
                           "so the opening print does not fill it first. 0: at 9:30.",
                      impact="Higher: no pre-market buy fills at the open (12/07 MOD filled 09:30:10, -1.35R)."),
              Setting('ext_gap_risk_pct', 'Extended-hours gap risk', 'float', unit='%', min=0, max=25,
                      help="A pre-market / after-hours buy is sized as if its stop were this % of the price further "
                           "away: there is no broker stop outside 9:30-16:00 and the watched stop sells into a thin "
                           "book. 0: off.",
                      impact="Higher: smaller extended-hours positions (13 fills lost $1,724 beyond -1R, 10/26-12/07)."),
              Setting('exit_protect_stop', 'Plain stop when exits fail', 'bool',
                      help="When the broker fails to take the target + stop pair (an error or a refusal), a plain "
                           "stop order at the stop protects the shares until the pair can be placed.",
                      impact="On: never a position without a stop (10/27 CLRO)."),
              Setting('exit_protect_retry_min', 'Exit pair retry after a plain stop', 'float', unit='min', min=1,
                      help="How long the plain stop rests before the target + stop pair is tried again.", impact=""),
              Setting('exit_protect_after', 'Plain stop after failed pairs', 'int', min=1, max=10,
                      help="The plain stop goes in at this many failed target + stop pairs in a session (an error or "
                           "a refusal that is not a stop through the market or a duplicate). Before that the stop is "
                           "watched and the pair is tried again on the next pass.",
                      impact="1: a plain stop at the first failure (10/27 CLRO had no stop all day)."),
              Setting('exit_protect_target', 'Plain target beside the plain stop', 'bool',
                      help="With the plain stop, a plain limit sell at Target 1 placed on its own. The broker may "
                           "refuse it (the shares are held for the stop); a refusal never sells.", impact=""),
              Setting('pre_list_carry_until', 'Carry pre-market runners until', 'choice',
                      choices=('', '09:45', '10:00', '10:30', '11:00', '12:00'),
                      help="Today's pre-market list runners missing from the regular list are still traded until "
                           "this time, by the pre-market high-of-day break. Empty: off.",
                      impact="Catches a runner that breaks out just after 9:30 (11/02 INLF)."),
              Setting('ext_limit_band_pct', 'Limit band (pre / after hours)', 'float', unit='%', min=0.5, max=50,
                      help="The same band in the pre-market and after hours.",
                      impact="Lower: fewer orders refused in a thin book."),
              Setting('reject_resend_max', 'Resends of a refused order', 'int', min=1, max=20,
                      help="An order (ticker, side, type, price) the broker refused this many times is never "
                           "sent again unchanged.",
                      impact="Lower: stops repeating a bad order sooner."),
              Setting('ticker_reject_lockout', 'Refusals before a ticker lockout', 'int', min=1, max=50,
                      help="Refusals of one ticker in a session that lock it out until the next session: no "
                           "entries, no new exit orders (its stop is watched and the day-end flatten sells it).",
                      impact="Lower: gives up on a troubled ticker sooner."),
              Setting('reject_storm_tickers', 'Reject storm: tickers', 'int', min=1, max=50,
                      help="Refusals on this many different tickers within the reject storm window trip the "
                           "kill switch (reject_storm; clears on its own at the next pre-market start).",
                      impact="Lower: stops the day sooner when many orders are refused."),
              Setting('reject_storm_minutes', 'Reject storm: window', 'int', unit='min', min=1, max=390,
                      help="The window of the reject storm count.",
                      impact="Longer: refusals spread over more time still trip the kill switch."),
          )),
    Group('Which picks are traded',
          "Filters applied to each row of the SIP day trade list before sizing (planner.eligible).", (
              Setting('min_day_trade_score', 'Min day trade score', 'float', min=0, max=100,
                      help="Regular session: picks under this Day_Trade_Score are skipped.",
                      impact="Higher: fewer, stronger picks (some days none). Lower: more trades from weaker "
                             "setups. The analyzer lists picks from --daytrade-min-score up."),
              Setting('ext_min_session_score', 'Min session score (pre / after hours)', 'float', min=0, max=100,
                      help="Pre-market and after-hours lists rank by Session_Score, which runs lower than the "
                           "day score; picks under this are skipped.",
                      impact="Higher: fewer extended-hours trades. The lists themselves keep 30 and up, so under "
                             "30 has no effect."),
              Setting('min_price', 'Min price', 'float', unit='$', min=0,
                      help="Lowest share price traded.",
                      impact="Higher: skips penny stocks (wide spreads, halts). Lower: more low priced movers."),
              Setting('max_price', 'Max price', 'float', unit='$', min=0,
                      help="Highest share price traded.",
                      impact="Lower: skips names where one share uses a big part of the position limit."),
              Setting('max_shares', 'Max shares a position', 'int', min=0,
                      help="No position of more shares than this; 0 = no cap. With min_price under $1 a cheap "
                           "stock at the position limit is a very large share count.",
                      impact="Lower: smaller positions in sub-$1 stocks; higher stocks are not affected."),
              Setting('sub1_min_dollar_volume', 'Sub-$1 min session $ volume', 'float', unit='$', min=0,
                      help="A pick under $1 needs this much session dollar volume (volume x price); 0 = off.",
                      impact="Higher: fewer thin penny stocks; lower: more, with wider spreads."),
              Setting('max_limit_drift_pct', 'Max buy limit above last', 'float', unit='%', min=0, max=100,
                      help="Refuse a buy whose limit is more than this % above the last price.",
                      impact="Lower: no chasing a stock that has run past its plan. Higher: allows buying "
                             "further above the market (fills fast, worse prices)."),
              Setting('symbol_denylist', 'Never trade', 'symbols',
                      help="Tickers the trader never buys (upper case). Your own long-term holdings belong "
                           "here when trading live.",
                      impact="Listed tickers are skipped with the reason 'on the deny list'."),
              Setting('etf_unnamed_refuse', 'Refuse a ticker with no name (ETF check)', 'bool',
                      help="The ETF guard reads the fund's name from the row, the Finviz profile table or the nightly "
                           "name cache (Alpaca assets). On: a ticker with no name from any of them is refused, "
                           "'unclassified: no name for the ETF check' (news / surge slots, news plays, candle and "
                           "pick rows carry no name; list rows always do).",
                      impact="Off: an unnamed ticker passes the ETF guard and may be a leveraged fund (11/05 BEZ, "
                             "a 2x fund, was bought that way)."),
          )),
    Group('Regular session times',
          "US Eastern, HH:MM. The trader runs from cron every 5 minutes and checks these itself.", (
              Setting('regular_start', 'First regular cycle', 'time',
                      help="With extended_hours off, cycles before this do nothing.",
                      impact="Only matters with extended hours off; earlier lets the trader read the lists "
                             "before the open."),
              Setting('entry_start', 'Entries from', 'time',
                      help="No new regular-session entries before this.",
                      impact="Later: skips the first minutes' volatility (the 9:30 SIP list is written ~9:35). "
                             "Earlier: trades the open's first moves."),
              Setting('entry_end', 'Entries until', 'time',
                      help="No new regular-session entries after this. Positions keep being managed.",
                      impact="Later: more chances to enter, but less time for a trade to work before the flatten."),
              Setting('manage_end', 'Manage orders until', 'time',
                      help="The cycle keeps adjusting stops and targets until then (extended hours off).",
                      impact="Must be before flatten_at."),
              Setting('flatten_at', 'Flatten at', 'time',
                      help="Everything the trader opened is sold (extended hours off). Cron runs the flatten "
                           "at 15:55.",
                      impact="Keep before 16:00 so the sell fills in the regular session.",
                      caution="The crontab's flatten line runs at :55; a different time here only acts when a "
                              "flatten cycle runs at or after it."),
          )),
    Group('Exits',
          "How a filled position is sold (strategy.exit_mode).", (
              Setting('split_min_reward_risk', 'Split exit from reward:risk', 'float', min=0, max=20,
                      help="A pick with Reward_Risk at or above this sells half at Target 1 and half at Target 2; "
                           "under it everything sells at Target 1.",
                      impact="Higher: more trades take the quick Target 1 exit. Lower: more trades hold half for "
                             "the bigger Target 2."),
          )),
    Group('Extended hours',
          "Pre-market (4:00-9:30) and after-hours (16:00-20:00) trading of those sessions' own SIP lists.", (
              Setting('extended_hours', 'Trade extended hours', 'bool',
                      help="On: trade the pre-market and after-hours lists, keep positions across 9:30 and 16:00 "
                           "and flatten at ext_flatten_at instead of flatten_at.",
                      impact="On adds two sessions with thin books: smaller size (ext_size_factor) and watched "
                             "stops (Webull has no stop orders outside the regular session).",
                      caution="Changes the end of day: positions are held through 16:00 until ext_flatten_at."),
              Setting('pre_entry_start', 'Pre-market entries from', 'time',
                      help="First pre-market buy time.", impact="Later: skips the thinnest early pre-market."),
              Setting('pre_entry_end', 'Pre-market entries until', 'time',
                      help="No new pre-market buys after this.",
                      impact="Keeps buys out of the last minutes before the open."),
              Setting('post_entry_start', 'After-hours entries from', 'time',
                      help="First after-hours buy time.", impact="Keep after 16:00 + the closing print."),
              Setting('post_entry_end', 'After-hours entries until', 'time',
                      help="No new after-hours buys after this.",
                      impact="Leave time to sell before ext_flatten_at in a thinning book."),
              Setting('ext_manage_end', 'Manage orders until (ext)', 'time',
                      help="With extended hours on, orders are managed until then.",
                      impact="Must be before ext_flatten_at."),
              Setting('ext_flatten_at', 'Flatten at (ext)', 'time',
                      help="With extended hours on, everything the trader opened is sold then. Cron runs the "
                           "flatten at 19:50 (the trader manager's flatten_times).",
                      impact="Must be before 20:00, when after-hours trading ends."),
              Setting('ext_size_factor', 'Extended-hours size', 'float', unit='x', min=0.01, max=1,
                      help="Position cost and risk per trade in extended hours, times the regular limits.",
                      impact="Lower: smaller extended-hours trades (thin books, watched stops can slip). "
                             "Live mode always uses 1.0 (live_position_dollars everywhere)."),
              Setting('ext_stop_slippage_pct', 'Watched stop slippage', 'float', unit='%', min=0, max=20,
                      help="A watched stop sells with a limit this % under the last price.",
                      impact="Higher: the stop fills more surely but at a worse price."),
              Setting('ext_flatten_slippage_pct', 'Ext flatten slippage', 'float', unit='%', min=0, max=20,
                      help="The extended-hours flatten sells with a limit this % under the last price.",
                      impact="Higher: more sure to be flat by 20:00, at a worse price."),
              Setting('flatten_fill_wait', 'Flatten fill wait', 'int', unit='s', min=0, max=600,
                      help="Seconds the flatten waits for its sells to fill, recording the fills in the ledger "
                           "(no cycle runs after the 19:50 flatten).",
                      impact="0: the flatten's fills are never recorded and its positions show as Open."),
              Setting('ext_flatten_reprice', 'Flatten sane price + re-price ladder', 'bool',
                      help="The limit flatten prices from a fresh quote or last trade (a bid only inside the band) and "
                           "re-prices its unfilled sells every ladder step, ending with one marketable limit.",
                      impact="Off: one limit at the last price less the slippage, never re-priced (the 11/12 carry)."),
              Setting('flatten_confirm_drop_pct', 'Flatten: confirm drops over', 'float', unit='%', min=10, max=90,
                      help="A real drop deeper than this needs the Alpaca SIP trade or recent bars to agree before "
                           "the flatten sells there; else it holds at the floor and alerts.",
                      impact="Lower: more drops need confirmation (held, sold by hand)."),
              Setting('flatten_confirm_tol_pct', 'Flatten: confirmation tolerance', 'float', unit='%', min=0.5, max=20,
                      help="How near Webull's trade the SIP trade or the bars must be to confirm it.",
                      impact="Higher: looser confirmation."),
              Setting('flatten_confirm_bars', 'Flatten: confirming bars', 'int', min=0, max=20,
                      help="Consecutive recent bars with volume near the drop's price that confirm it (0: the SIP "
                           "trade only).",
                      impact="Higher: stricter confirmation."),
              Setting('ext_flatten_quote_max_age_sec', 'Flatten quote max age', 'int', unit='s', min=10, max=3600,
                      help="A quote or bar older than this is stale: the flatten then logs an ERROR and alerts.",
                      impact="Lower: more stale-price alerts; higher: older prices count as fresh."),
              Setting('ext_flatten_bid_band_pct', 'Flatten bid band', 'float', unit='%', min=1, max=50,
                      help="A bid more than this % under max(last trade, prior close) is junk and never used; no "
                           "flatten limit goes under the band floor.",
                      impact="Higher: deeper bids are trusted (the 11/13 MTRI bid was 59 % under)."),
              Setting('ext_flatten_ladder_sec', 'Flatten ladder step', 'int', unit='s', min=10, max=120,
                      help="Seconds between re-prices of the unfilled flatten sells.",
                      impact="Lower: faster steps to the final limit (more replace calls)."),
              Setting('ext_flatten_ladder_pct', 'Flatten ladder steps', 'ints', unit='%', min=0,
                      help="Each step's limit is this % under the sane bid (else the reference less the slippage).",
                      impact="Deeper steps: surer fills at worse prices."),
              Setting('ext_flatten_final_pct', 'Flatten final limit', 'float', unit='%', min=0, max=20,
                      help="The final marketable limit: the sane bid less max(this %, the final cents).",
                      impact="Higher: surer to be flat by 20:00."),
              Setting('ext_flatten_final_cents', 'Flatten final limit (min $)', 'float', unit='$', min=0, max=1,
                      help="The final limit is at least this many dollars under the sane bid.",
                      impact="Matters for low priced stocks."),
              Setting('ext_flatten_final_lead_sec', 'Flatten final by (after hours)', 'int', unit='s', min=0, max=600,
                      help="The final limit is in by 20:00 less this (90: 19:58:30).",
                      impact="Higher: more time for the final limit to fill."),
              Setting('flatten_final_lead_sec', 'Flatten final by (regular)', 'int', unit='s', min=0, max=600,
                      help="A regular-session limit flatten's final limit is in by 16:00 less this (30: 15:59:30).",
                      impact="Higher: more time for the final limit to fill."),
              Setting('ext_flatten_wait_max', 'Flatten wait (19:50)', 'int', unit='s', min=60, max=640,
                      help="The 19:50 flatten waits to its final limit + 30 s (19:59), at most this, then checks for "
                           "an overnight carry in the same run.",
                      impact="Must stay under the trader manager's timeouts.flatten (660 s)."),
              Setting('carry_alarm', 'Overnight carry alarm', 'bool',
                      help="After the last flatten, anything still held or working is an overnight_carry line, an "
                           "ERROR, an alert and carry_<date>.json.",
                      impact="Off: a carried position is found only by hand (11/12)."),
              Setting('carry_adopt', 'Adopt the carry next morning', 'bool',
                      help="The next trading day's first cycle books the carry into its ledger, cancels the old "
                           "orders and flattens it in the pre-market with the same price ladder.",
                      impact="Off: the trader treats a carried position as the account's own (never sold)."),
              Setting('carry_flatten_wait', 'Carry flatten wait', 'int', unit='s', min=0, max=240,
                      help="Seconds a cycle's carry flatten waits for its sells (at most 200 s into the cycle: its timeout is 280 s).",
                      impact="Higher: more ladder steps inside one cycle."),
              Setting('ext_require_window', 'Buy only in learned window', 'bool',
                      help="Buy a pick only inside its learned pre-market / after-hours low window.",
                      impact="Off: buys any time in the entry window (more fills, worse timing). On: waits for "
                             "the stock's usual low, so fewer trades."),
              Setting('ext_window_slack_min', 'Window slack', 'int', unit='min', min=0, max=240,
                      help="Minutes either side of the learned window that still count.",
                      impact="Higher: more trades, timed less exactly. Only with ext_require_window on."),
              Setting('ext_min_timing_days', 'Days of learned timing', 'int', unit='days', min=0, max=60,
                      help="Days of real extended trading a stock needs before it is bought in that session.",
                      impact="Higher: only names with an established pattern. 0: any name."),
          )),
    Group('AGBRF goal',
          "The adjustable goal based risk factor (broker/agbrf.py): sets the risk per trade from an "
          "earnings goal, and stops new entries once the goal (or today's share) is made.", (
              Setting('goal_enabled', 'Use the goal', 'bool',
                      help="On: AGBRF sets the risk per trade and the stops. Off: every trade risks "
                           "max_risk_per_trade.",
                      impact="Off removes the goal stop and the overtrading guard (goal_trades_per_day)."),
              Setting('goal_period', 'Goal period', 'choice', choices=('daily', 'weekly', 'monthly', 'yearly'),
                      live='live_goal_period',
                      help="The period the goal is for.",
                      impact="Longer: a bad day is spread over more days, smaller daily targets. Changing it "
                             "restarts the period accounting."),
              Setting('goal_amount', 'Goal per period', 'float', unit='$', min=0, live='live_goal_amount',
                      help="Dollars to make per period at goal_base_capital.",
                      impact="Higher: higher risk per trade (up to the caps). Check 'reachable' in the impact "
                             "panel: a goal the capped risk can't reach just runs at the cap every day."),
              Setting('goal_base_capital', 'Base capital', 'float', unit='$', min=1,
                      help="Capital the goal is set for; less capital lowers the goal in proportion.",
                      impact="Also the reference for goal_min_capital_pct."),
              Setting('goal_start', 'Goal accounting starts', 'date',
                      help="YYYY-MM-DD the goal accounting starts; empty = the first ledger.",
                      impact="Later: older days' P/L no longer count toward capital and carryover."),
              Setting('goal_trades_per_day', 'Entries the risk is sized for', 'int', min=1, max=50,
                      help="Today's need is spread over this many entries to size the risk per trade. It no "
                           "longer caps entries: the per-session caps below do.",
                      impact="Higher: smaller risk per trade. Lower: bigger risk per trade (up to the caps)."),
              Setting('goal_trades_pre', 'Pre-market entry cap', 'int', unit='entries', min=0, max=100,
                      help="The overtrading guard for the pre-market (4:00-9:30): new entries allowed in that "
                           "session. An entry counts in the session its buy was placed in.",
                      impact="Reaching it blocks new pre-market entries only; working buys keep working. "
                             "0: no pre-market entries. Only matters with extended hours on."),
              Setting('goal_trades_regular', 'Regular session entry cap', 'int', unit='entries', min=0, max=200,
                      help="The overtrading guard for the regular session (9:30-16:00).",
                      impact="Higher: more trades a day from the regular list (each still needs an open slot, "
                             "orders left in max_orders_per_day and settled cash)."),
              Setting('goal_trades_post', 'After-hours entry cap', 'int', unit='entries', min=0, max=100,
                      help="The overtrading guard for after hours (16:00-20:00).",
                      impact="Thin books after hours: keep it small. 0: no after-hours entries. Only matters "
                             "with extended hours on."),
              Setting('goal_win_rate', 'Assumed win rate', 'float', min=0.01, max=0.99,
                      help="Share of winning trades the sizing assumes (0-1).",
                      impact="With goal_reward_risk sets the edge = win * R:R - loss. Higher: less risk is "
                             "needed per trade. Edge must be over 0."),
              Setting('goal_reward_risk', 'Assumed reward:risk', 'float', min=0.01, max=20,
                      help="Average win / average loss the sizing assumes.",
                      impact="Higher: less risk per trade for the same goal."),
              Setting('goal_min_risk', 'Risk floor', 'float', unit='$', min=0,
                      help="Least risk per trade while trading is allowed.",
                      impact="Higher: near the goal, trades stay bigger."),
              Setting('goal_max_risk_pct', 'Risk cap', 'float', unit='% of capital', min=0, max=100,
                      help="Most risk per trade as a % of current capital (and never over max_risk_per_trade).",
                      impact="Higher: bigger trades when behind. The impact panel shows the losing trades in a "
                             "row to the capital floor."),
              Setting('goal_max_day_multiple', 'Max day target', 'float', unit='x', min=1, max=10,
                      help="Today's target is at most this times the plain daily share.",
                      impact="Lower: a bad start is never chased hard on the last days."),
              Setting('goal_max_carryover_pct', 'Max carryover', 'float', unit='%', min=0, max=100,
                      help="Most of the goal an excess can carry into the next period.",
                      impact="Higher: a big period lowers the next target (and its risk) more."),
              Setting('goal_stop_on_day_target', 'Stop at today\'s target', 'bool',
                      help="Also stop new entries for the day once today's share is made.",
                      impact="Off: keeps trading after today's share until the period goal or the guard."),
              Setting('goal_min_capital_pct', 'Capital floor', 'float', unit='% of base', min=0, max=100,
                      help="No new entries while capital is under this % of the base capital.",
                      impact="Higher: stops sooner in a drawdown."),
          )),
    Group('Positions by market conditions',
          "With dynamic_positions on, the open positions allowed = position_slots_max x market factor (SPY's "
          "trend this session) x score factor (how the lists did lately), never more than settled cash pays for.", (
              Setting('dynamic_positions', 'Positions by conditions', 'bool',
                      help="On: max_open_positions comes from market conditions and capital.",
                      impact="Fewer positions on weak days, more on strong ones. Live mode always has it on."),
              Setting('position_slots_max', 'Most positions', 'int', min=0, max=50,
                      help="The count on the best days (both factors 1.0).",
                      impact="Scales every condition's count.", live='live_max_positions'),
              Setting('market_symbol', 'Market symbol', 'text',
                      help="The symbol whose trend this session sets the market factor.",
                      impact="SPY (S&P 500) by default; QQQ or IWM follow tech or small caps."),
              Setting('market_factor_bullish', 'Market factor: bullish', 'float', min=0, max=1,
                      help="Factor when the market symbol trends up.", impact="Lower: fewer slots on up days."),
              Setting('market_factor_neutral', 'Market factor: neutral', 'float', min=0, max=1,
                      help="Factor when the market is flat or unknown.", impact="Also used when no bars load."),
              Setting('market_factor_bearish', 'Market factor: bearish', 'float', min=0, max=1,
                      help="Factor when the market trends down.", impact="0 stops new entries on down days."),
              Setting('score_good', 'Good session score', 'float', min=0, max=100,
                      help="Session score average at or above this: score factor 1.0.",
                      impact="Higher: full size needs a better recent record."),
              Setting('score_fair', 'Fair session score', 'float', min=0, max=100,
                      help="At or above: score_factor_fair; under: score_factor_poor.",
                      impact="Must be at or under score_good."),
              Setting('score_factor_fair', 'Score factor: fair', 'float', min=0, max=1,
                      help="Factor for a fair recent record.", impact=""),
              Setting('score_factor_poor', 'Score factor: poor', 'float', min=0, max=1,
                      help="Factor for a poor recent record.", impact="0 stops new entries after a poor run."),
              Setting('score_factor_unknown', 'Score factor: unknown', 'float', min=0, max=1,
                      help="Factor with no session scores or confidence level yet.", impact=""),
              Setting('score_days', 'Score days', 'int', unit='days', min=1, max=60,
                      help="Final session scores averaged.",
                      impact="More days: steadier, slower to react."),
          )),
    Group('Live (real money) limits',
          "Live mode replaces the regular limits and the goal with these (TradeSettings.live_settings); every "
          "other setting is shared with paper: the impact panel lists the shared ones you changed. Live trading also needs the broker's live switch on (osa_trader.sh switch BROKER --mode live --on --confirm, docs/safeguards.md).", (
              Setting('live_position_dollars', 'Live position cost', 'float', unit='$', min=1,
                      help="Cost of one live position, in every session (no extended-hours size cut).",
                      impact="Total live exposure is at most this x live_max_positions.",
                      caution="Real money."),
              Setting('live_max_positions', 'Live most positions', 'int', min=0, max=50,
                      help="Ceiling of the live dynamic position count.", impact="", caution="Real money."),
              Setting('live_max_risk_per_trade', 'Live risk per trade', 'float', unit='$', min=0,
                      help="Hard cap of the live risk per trade (AGBRF can go lower).", impact="",
                      caution="Real money."),
              Setting('live_max_daily_loss', 'Live daily loss kill switch', 'float', unit='$', min=0,
                      help="Live loss today that trips the kill switch.", impact="", caution="Real money."),
              Setting('live_max_orders_per_day', 'Live orders per day', 'int', min=1, max=500,
                      help="Live orders (places and replaces) per day.", impact="", caution="Real money."),
              Setting('live_order_cap_per_min', 'Live order-rate cap a minute', 'int', min=0, max=100,
                      help="Live never runs looser than this order-rate cap (order_cap_per_min).", impact="",
                      caution="Real money."),
              Setting('live_order_cap_per_10min', 'Live order-rate cap per 10 min', 'int', min=0, max=500,
                      help="Live never runs looser than this cap over 10 minutes.", impact="", caution="Real money."),
              Setting('live_max_broker_positions', 'Live broker positions hard cap', 'int', min=0, max=500,
                      help="Live never runs looser than this broker positions hard cap; the account's own (owner's) "
                           "positions count too.", impact="", caution="Real money."),
              Setting('live_goal_period', 'Live goal period', 'choice', choices=('daily', 'weekly', 'monthly', 'yearly'),
                      help="The period of the live AGBRF goal; paper keeps goal_period.",
                      impact="Same as goal_period, for real money.", caution="Real money."),
              Setting('live_goal_amount', 'Live goal per period', 'float', unit='$', min=0,
                      help="The live AGBRF goal per period; paper keeps goal_amount. The plan: $500 a week "
                           "($100 a day) from 2026-11-02, $5000 a week ($1000 a day) two weeks later.",
                      impact="Sets the live risk per trade (under live_max_risk_per_trade) and when live stops "
                             "for the period.", caution="Real money."),
              Setting('skip_account_held', 'Skip tickers held in the account', 'bool',
                      help="Never buy a ticker the account holds outside the trader (your own positions). "
                           "Always on in live.", impact="Off (paper / dry run only): the trader may add to them."),
          )),
    Group('Broker API',
          "The broker the SIP trader trades through. Webull is the first API in the stack; more can be added.", (
              Setting('api', 'Broker API', 'choice', choices=('webull',),
                      help="The broker API paper and live orders go through (broker/apis/). Its ledgers and "
                           "tokens are kept in trading/<api>/<mode>.",
                      impact="Changes which broker gets the orders and which ledger folder is read.",
                      caution="Switch only with nothing held or working at the old broker."),
          )),
    Group('Short selling',
          "broker/short_trader.py: the core's short list, traded beside the longs on a margin account only.", (
              Setting('allow_short', 'Allow short selling', 'bool',
                      help="Trade the core's short day trade list. Only on a MARGIN account (a cash account is long "
                           "only); live also keeps the pattern day trader rule under $25,000.",
                      impact="On: short entries, buy-to-cover exits and covers at the flatten.",
                      caution="Shorts can lose more than the position's cost; keep it off on a cash account."),
              Setting('short_max_positions', 'Short positions', 'int', min=0, max=20,
                      help="Most shorts open at once.", impact="More: more short exposure."),
              Setting('short_min_score', 'Short score floor', 'float', min=0, max=100,
                      help="Short_Score a short pick needs to be traded.", impact="Higher: fewer shorts."),
              Setting('short_size_factor', 'Short size', 'float', unit='x', min=0.1, max=1,
                      help="A short's size times this (the long limits are the ceiling).",
                      impact="Lower: smaller shorts."),
          )),
    Group('Technical confirmation gate',
          "techcheck.py: every entry, news and runner buys included, must be confirmed by the stock's own bars and "
          "daily chart (design rule 2026-11-01: \"news puts it on the map but there has to be technical reasons\"). Every "
          "check with data must pass; a check with no data is neutral; too few checks with data is refused.", (
              Setting('tech_gate', 'Technical gate', 'bool',
                      help="On: an entry is refused unless the technical checks confirm it (the SIP lists use the "
                           "same gate). Off: entries as before the gate.",
                      impact="On: no buy on news or a gap alone."),
              Setting('tech_required', 'Checks that count', 'checks',
                      help="vwap (last over the session VWAP), hold (keeps tech_min_hold of the session gain), rvol "
                           "(volume vs the same window on earlier days), higher_lows, extension (move vs average "
                           "daily range), rsi (daily RSI 14), trend (daily trend not bearish).",
                      impact="Fewer checks: more entries pass."),
              Setting('tech_min_data', 'Checks with data at least', 'int', min=0, max=7,
                      help="Refuse as 'insufficient technical data' when fewer checks have data.",
                      impact="Higher: thin-data picks (overnight, new listings) are refused."),
              Setting('tech_min_rvol', 'Relative volume at least', 'float', unit='x', min=0, max=50,
                      help="The session's volume so far against the median of the same window on earlier days.",
                      impact="Higher: only stocks with real volume behind the move."),
              Setting('tech_min_hold', 'Session gain held at least', 'float', min=-1, max=1,
                      help="(last - session start) / (session high - session start): 0.5 = keeps half of the gain.",
                      impact="Higher: no fading stocks."),
              Setting('tech_max_adr', 'Extended at most (x ADR)', 'float', unit='x', min=0, max=50,
                      help="The move from the last regular close over the average daily range.",
                      impact="Lower: no chasing stretched moves."),
              Setting('tech_max_rsi', 'Daily RSI at most', 'float', min=0, max=100,
                      help="The daily RSI 14 ceiling.", impact="Lower: no overheated stocks."),
              Setting('tech_min_bars', 'Session bars at least', 'int', min=1, max=78,
                      help="Closed 5 minute bars of the session before VWAP, holding gains and higher lows count "
                           "(fewer: no data; 6 = the first 30 minutes).",
                      impact="Higher: early-session calls wait for more bars."),
              Setting('tech_min_coverage', 'Traded slots at least', 'float', min=0, max=1,
                      help="Share of the session's 5 minute slots with a trade before VWAP and higher lows count; "
                           "thin pre-market / after-hours trading under it gives them no data.",
                      impact="Lower: thin stocks are judged on fewer bars."),
              Setting('tech_low_slack', 'Higher-lows tolerance', 'float', min=0, max=0.05,
                      help="A part's low may sit this fraction under the one before and still count as higher.",
                      impact="Higher: choppier bases pass."),
          )),
    Group('Similar setups',
          "osa_sip/similar.py (docs/automation/osa_similar.md): the nearest past setups from the learning database's "
          "nightly exports, logged beside each entry decision. A log line only; it never changes a decision.", (
              Setting('similar_setups', 'Similar setups', 'choice', choices=('off', 'log', 'gate'),
                      help="off: nothing reads the learning database. log: a 'similar' ledger line per entry "
                           "decision (n similar, taken and refused win rates, top labels), shown in the cockpit's "
                           "feed, again only when those change. gate: the same, and the nearest setups' win rate "
                           "refuses or halves the entry (similar_skip_win_rate / similar_half_win_rate). The past days "
                           "load in a background thread.",
                      impact="gate: the learning database decides with the news gate and the cone. log: no trading "
                             "change. off: rollback."),
              Setting('similar_days', 'Similar setups: days searched', 'int', unit='days', min=1, max=60,
                      help="Calendar days of nightly exports before today that the search reads.",
                      impact="More: more setups to compare, a longer background load before the first line."),
              Setting('similar_gate_min', 'Similar setups gate: results needed', 'int', min=1, max=50,
                      help="gate: how many of the nearest setups must have a result before their win rate decides.",
                      impact="Higher: the gate decides less often, on more evidence."),
              Setting('similar_skip_win_rate', 'Similar setups gate: skip at or under', 'float', min=0, max=1,
                      help="gate: a win rate of the nearest setups at or under this refuses the entry.",
                      impact="0.30: skip setups that lost 7 times in 10. 0: never skip."),
              Setting('similar_half_win_rate', 'Similar setups gate: half size at or under', 'float', min=0, max=1,
                      help="gate: a win rate at or under this halves the entry (never under half with the cone).",
                      impact="0.45: smaller on coin-flip setups. 0: never halve."),
              Setting('similar_boost_win_rate', 'Similar setups gate: bigger at or over', 'float', min=0, max=1,
                      help="gate: a win rate at or over this takes similar_boost_factor times the size (never past "
                           "max_position_dollars). 0 = never bigger.",
                      impact="0.65: press the setups that won 2 times in 3. 0: rollback."),
              Setting('similar_boost_factor', 'Similar setups gate: bigger by', 'float', min=1, max=3,
                      help="gate: the size multiple for a setup at or over similar_boost_win_rate.",
                      impact="1.5: half again the size on the best setups."),
          )),
    Group('Forecast cone',
          "broker/cone_gate.py (docs/automation/osa_sip_cone.md, \"The trader hook\"): the last check before an "
          "entry is ordered. It may only skip an entry or make it smaller; it never adds size, moves a stop, a target "
          "or a limit. A missing, stale or baseline cone, or a pick not in it, has no effect.", (
              Setting('cone_mode', 'Cone check', 'choice', choices=('off', 'shadow', 'on'),
                      help="off: nothing reads the cone (the kill switch). shadow: a 'cone' ledger line for every "
                           "entry decision, nothing changes. on: the cone may skip or shrink an entry.",
                      impact="shadow: measure first. on: entries the cone rules out are skipped. off: rollback."),
              Setting('cone_skip_rule', 'Cone: skip rule', 'choice', choices=('both', 'odds', 'band', 'either'),
                      help="odds: P(Sell 1 before the stop) under min(cone_skip_p_t1, the plan's break-even). band: the "
                           "top of the calibrated 10-90% band at cone_horizon_min under T1 with less upside than the "
                           "stop distance. both: the two together; either: one of them.",
                      impact="either: skips more entries. both: skips the fewest."),
              Setting('cone_skip_p_t1', 'Cone: skip under P(Sell 1 first)', 'float', min=0, max=1,
                      help="The odds rule's limit (with the plan's break-even, the lower of the two).",
                      impact="Higher: more entries skipped."),
              Setting('cone_horizon_min', 'Cone: band horizon', 'int', unit='min', min=0, max=390,
                      help="The cone horizon whose 10-90% band the band rule reads.",
                      impact="Longer: a wider band, fewer skips."),
              Setting('cone_reduce_p_t1', 'Cone: reduce under P(Sell 1 first)', 'float', min=0, max=1,
                      help="Under these odds the entry's size is multiplied by cone_reduce_factor. 0 = off.",
                      impact="Higher: more entries made smaller."),
              Setting('cone_reduce_factor', 'Cone: reduce factor', 'float', min=0, max=1,
                      help="The size multiplier of a reduced entry. 1 = reduce off.",
                      impact="Lower: smaller reduced entries."),
              Setting('cone_reduce_low_p_t1', 'Cone: low tier under P(Sell 1 first)', 'float', min=0, max=1,
                      help="The second, lower reduce tier: under these odds the size is multiplied by "
                           "cone_reduce_low_factor (the smaller tier factor wins). 0 = off.",
                      impact="Higher: more entries cut to the low-tier size."),
              Setting('cone_reduce_low_factor', 'Cone: low tier factor', 'float', min=0, max=1,
                      help="The size multiplier of the low tier. 1 = off.",
                      impact="Lower: smaller low-odds entries."),
              Setting('cone_t1_band', 'Cone: T1 tighten band', 'choice', choices=('off', 'q75', 'q80', 'q90'),
                      help="When this calibrated band top at cone_t1_horizon_min is under the plan's Sell 1, Sell 1 "
                           "moves down to it (never under entry + cone_t1_min_r x risk, never up, the stop "
                           "untouched). off = the plan's Sell 1.",
                      impact="q75: the most and the deepest moves. off: rollback."),
              Setting('cone_t1_horizon_min', 'Cone: T1 band horizon', 'int', unit='min', min=0, max=390,
                      help="The cone horizon the T1 tighten (and the band-over-T1 shadow sign) reads; the longest "
                           "uncut one at or under it.",
                      impact="Longer: a wider band, fewer and smaller moves."),
              Setting('cone_t1_min_r', 'Cone: T1 floor', 'float', unit='R', min=0, max=10,
                      help="A tightened Sell 1 stays at least this many R (entry - stop) over the entry.",
                      impact="Higher: Sell 1 stays further from the entry."),
              Setting('cone_band_above_t1_r', 'Cone: band over T1 sign', 'float', unit='R', min=0, max=10,
                      help="A shadow 'cone' line when the q90 band sits this many R over Sell 1 (money left on the "
                           "table). A log line only. 0 = off.",
                      impact="Lower: more shadow lines."),
              Setting('cone_max_age_min', 'Cone: max age', 'float', unit='min', min=0, max=240,
                      help="A cone older than this (or older than the current list) has no effect.",
                      impact="Higher: an older cone still counts."),
              Setting('cone_max_origin_age_min', 'Cone: max origin bar age', 'float', unit='min', min=0, max=480,
                      help="A pick whose cone starts from a bar older than this (its bars stopped) has no effect. "
                           "0 = no limit.",
                      impact="Higher: a cone from an older price still counts."),
              Setting('cone_level_tolerance_pct', 'Cone: level tolerance', 'float', unit='%', min=0, max=50,
                      help="How far the entry's levels may sit from the cone's levels and still use the cone.",
                      impact="Higher: the cone counts for more entries."),
          )),
    Group('Macro events',
          "broker/macro_gate.py and python/osa_macro (docs/automation/osa_macro.md): CPI 08:30 and FOMC 14:00 / "
          "14:30 from $OSA_DATA/etc/macro_calendar.json (osa_macro.sh list / check). It may only block, cancel, "
          "shrink or tighten; it never loosens a limit. Live runs shadow at most.", (
              Setting('macro_mode', 'Macro rule', 'choice', choices=('off', 'shadow', 'on'),
                      help="off: nothing reads the calendar (the kill switch). shadow: what it would do goes to "
                           "macro_shadow/<day>.jsonl beside the ledger, nothing changes. on: ledger lines "
                           "macro_pause / macro_cancel / macro_size / macro_stop / macro_surprise.",
                      impact="shadow: measure first. on: no entries around the releases, smaller ones after."),
              Setting('macro_events_on', 'Macro: events', 'choice', choices=('true', 'CPI', 'FOMC', 'CPI,FOMC',
                                                                            'CPI,FOMC,PPI', 'CPI,FOMC,PPI,NFP', 'all'),
                      help="true: the calendar's enabled types (CPI and FOMC + press conference). Or a list of "
                           "types: CPI, FOMC, PPI, NFP, PCE, FOMC_MINUTES; all = every type.",
                      impact="More types: more blackouts (PPI and the jobs report are also 08:30)."),
              Setting('macro_no_entry_before_min', 'Macro: blackout before', 'float', unit='min', min=0, max=240,
                      help="No new entry from this long before a release (the group's first: FOMC 14:00).",
                      impact="Higher: entries stop earlier before the release."),
              Setting('macro_no_entry_after_min', 'Macro: blackout after', 'float', unit='min', min=0, max=240,
                      help="... to this long after it (CPI, PPI, jobs).",
                      impact="Higher: entries resume later, after the first swing."),
              Setting('macro_fomc_no_entry_after_min', 'Macro: FOMC blackout after', 'float', unit='min', min=0,
                      max=240, help="FOMC: the blackout ends this long after the 14:30 press conference.",
                      impact="Higher: no FOMC-afternoon entries until later."),
              Setting('macro_cancel_working_buys', 'Macro: cancel working buys', 'bool',
                      help="Unfilled buys are cancelled inside the blackout (a spike would fill them).",
                      impact="Off: resting buys stay through the release."),
              Setting('macro_size_factor', 'Macro: size after', 'float', min=0.01, max=1,
                      help="Entries after the blackout x this for the rest of the event's session (macro_size_scope).",
                      impact="Lower: smaller positions after a release. 1: no change."),
              Setting('macro_size_scope', 'Macro: size scope', 'choice', choices=('session', 'day'),
                      help="session: the rest of the release's session (CPI: the pre-market); day: the rest of the day.",
                      impact="day: smaller positions all day after a release."),
              Setting('macro_stop_mode', 'Macro: open positions', 'choice', choices=('hold', 'tighten',
                                                                                     'flatten_before'),
                      help="hold: nothing. tighten: from macro_stop_lead_min before the release the stop goes to "
                           "cost (+ pad) when the price is over it, else halfway up to the price. flatten_before: "
                           "sold before the release.",
                      impact="tighten: fewer big losses on a bad print, more early stop-outs."),
              Setting('macro_stop_lead_min', 'Macro: stop lead', 'float', unit='min', min=0, max=240,
                      help="How long before the release macro_stop_mode acts.",
                      impact="Higher: positions are tightened / sold earlier."),
              Setting('macro_step_extend_min', 'Macro: extend on +-2', 'float', unit='min', min=0, max=240,
                      help="A very hot / very cool / very hawkish / very dovish reading extends the blackout this long.",
                      impact="Higher: a longer pause after a big surprise. 0: off."),
              Setting('macro_step_lift', 'Macro: steps that end it early', 'choice',
                      choices=('', 'in_line', 'neutral', 'in_line,neutral'),
                      help="Readings that end the blackout macro_lift_after_min after the release (a quiet print).",
                      impact="Set: entries resume sooner after an in-line print."),
              Setting('macro_lift_after_min', 'Macro: early end after', 'float', unit='min', min=0, max=240,
                      help="With macro_step_lift: minutes after the release the blackout ends.",
                      impact="Lower: entries resume sooner."),
              Setting('macro_step_size', 'Macro: size by reading', 'choice',
                      choices=('', 'very_hot:0.5,very_hawkish:0.5', 'very_hot:0.5,hot:0.75,very_hawkish:0.5,hawkish:0.75'),
                      help="step:factor pairs, the rest of the day after that reading (the smaller factor wins).",
                      impact="Lower factors: smaller positions after a hot / hawkish surprise."),
              Setting('macro_rate_sensitive', 'Macro: rate-sensitive skip', 'choice', choices=('off', 'shadow', 'on'),
                      help="On a hot / hawkish reading, no long entry in a rate-sensitive name (a small cap under "
                           "macro_rate_sensitive_max_cap, or a listed ticker). Needs macro_mode on to act.",
                      impact="on: fewer small-cap longs after a hot print."),
              Setting('macro_rate_sensitive_max_cap', 'Macro: small cap under', 'float', unit='$', min=0,
                      help="Market cap under this counts as rate-sensitive (no cap known: not).",
                      impact="Higher: more names skipped."),
              Setting('macro_rate_sensitive_tickers', 'Macro: rate-sensitive tickers', 'symbols',
                      help="Tickers always counted as rate-sensitive (comma list).",
                      impact="More names skipped on hot / hawkish readings."),
          )),
    Group('Trading plan rules',
          "broker/plan_rules.py: the owner's trading plan as trader options (the owner's Trading_Plan for the personal "
          "core). All off by default: Public trades as before.", (
              Setting('position_pct_of_capital', 'Position size (% of capital)', 'float', unit='%', min=0, max=100,
                      help="A position costs at most this % of the day's capital (settled cash at the day's first "
                           "cycle). 0 = off: max_position_dollars only.",
                      impact="The plan: 2%. Smaller positions on a small account."),
              Setting('position_lot', 'Share lot', 'int', min=0, max=100000,
                      help="Positions of this many shares or more round down to whole lots (the plan: 1000). 0 = off.",
                      impact="Cheap stocks trade in round lots."),
              Setting('add_enabled', 'Average down (add buys)', 'bool',
                      help="On (Public): a pick is bought in up to three chunks (Buy_Start, Add_Price, a flush "
                           "level). Off: one buy at Buy_Start, never an add.",
                      impact="Off: no averaging down on a day trade (the plan's rule)."),
              Setting('no_average_down', 'No averaging down (all models)', 'bool',
                      help="Paper / virtual. One buy at Buy_Start (a scale-in pick is bought in full); a buy into a "
                           "held position only when the last price and the buy are above its average entry "
                           "(pyramiding into strength), never on a toxic / distressed / session-only / China small "
                           "cap ticker; resting buys of a held ticker that is underwater or flagged are cancelled. "
                           "Manual tickets are not affected.",
                      impact="On: no second chunk under the entry (design rule 11/02: \"I ended up holding and averaging "
                             "down for months\")."),
              Setting('entry_gate', 'VWAP / RSI entry gate', 'bool',
                      help="Buy only at, under or just over VWAP (entry_vwap_max_over_pct), with RSI 14 under "
                           "entry_rsi_max and falling, and in an uptrend only after a red candle.",
                      impact="On: fewer entries, none chasing a high."),
              Setting('entry_vwap_max_over_pct', 'Over VWAP at most', 'float', unit='%', min=0, max=20,
                      help="entry_gate: how far over VWAP the last price may be.", impact="Lower: stricter."),
              Setting('entry_rsi_max', 'RSI under', 'float', min=1, max=100,
                      help="entry_gate: RSI 14 (5 minute bars) must be under this and falling.",
                      impact="Lower: stricter."),
              Setting('entry_red_candle', 'Wait for a red candle', 'bool',
                      help="entry_gate: in an uptrend the last closed 5 minute bar must be red (the dip).",
                      impact="On: no buys into a run of green bars."),
              Setting('pressure_exits', 'Buyer pressure exits', 'bool',
                      help="Sell on buyer pressure instead of the plan's targets: nothing under target_min_pct "
                           "but the stop (or back to cost after reaching it), from target_min_pct sell when buyer "
                           "pressure fades, over target_max_pct a trailing stop as well. The read is a proxy from "
                           "the bars (up / down bar volume, volume trend, close in the bar's range, VWAP slope); "
                           "Webull level 2 (a paid subscription) could replace it later.",
                      impact="On: winners can run past 7% while buyers stay."),
              Setting('target_min_pct', 'Minimum gain', 'float', unit='%', min=0, max=50,
                      help="pressure_exits: the least gain a pressure exit sells at.", impact="The plan: 3%."),
              Setting('target_max_pct', 'Old trail start', 'float', unit='%', min=0, max=100,
                      help="Not used since trail_from_pct; kept so older settings files still load.", impact="None."),
              Setting('trail_pct', 'Trailing stop', 'float', unit='%', min=0.1, max=50,
                      help="pressure_exits: the trailing stop's distance under the high since the buy.",
                      impact="Tighter: keeps more of the gain, sells sooner."),
              Setting('pressure_bars', 'Pressure bars', 'int', min=3, max=30,
                      help="pressure_exits: 5 minute bars the buyer pressure read looks at.",
                      impact="More: slower to call a fade."),
              Setting('pressure_fade_votes', 'Pressure: seller reads to exit', 'int', min=1, max=4,
                      help="With pressure exits on: the buyer pressure counts as faded when this many of its four reads "
                           "(up volume, volume trend, close in range, VWAP slope) say sellers.",
                      impact="Lower: exits sooner."),
              Setting('pressure_volume_dry', 'Pressure: volume drying up', 'float', min=0.1, max=1,
                      help="The recent bars' volume under this share of the bars before reads 'sellers'.", impact=""),
              Setting('pressure_close_range', 'Pressure: close in range', 'float', min=0, max=1,
                      help="The last bar closing under this share of its range reads 'sellers'.", impact=""),
              Setting('prebuy_spike_ratio', 'Pre-buy: spike volume x median', 'float', min=1, max=100,
                      help="Distribution spike: a 5m bar's volume this many times the median of the bars before.", impact=""),
              Setting('prebuy_spike_lookback', 'Pre-buy: spike lookback bars', 'int', min=5, max=100,
                      help="The 5m bars the spike's median volume is taken over.", impact=""),
              Setting('prebuy_fade_pct', 'Pre-buy: spike fade %', 'float', unit='%', min=0, max=50,
                      help="The spike faded this % from its high counts as distribution.", impact=""),
              Setting('prebuy_wick_frac', 'Pre-buy: spike upper wick share', 'float', min=0, max=1,
                      help="Or its upper wick is this share of its range.", impact=""),
              Setting('prebuy_turnover_x', 'Pre-buy: turnover x float', 'float', min=1, max=100,
                      help="Turnover over this many times the float raises the 5x turnover flags.", impact=""),
              Setting('runner_strength_gain_x', 'Runner strength: gain x minimum', 'float', min=1, max=20,
                      help="+1 strength at a session gain this many times the runner minimum.", impact=""),
              Setting('runner_strength_gain_x2', 'Runner strength: gain x minimum (2nd)', 'float', min=1, max=40,
                      help="+1 more at this many times.", impact=""),
              Setting('runner_strength_score', 'Runner strength: detector score', 'float', min=0, max=100,
                      help="+1 strength for a news runner detector score this high.", impact=""),
              Setting('runner_strength_max', 'Runner strength: most', 'int', min=0, max=5,
                      help="The ladder strength is at most this.", impact=""),
              Setting('news_slot_floor_shares', 'News slots: volume floor (shares)', 'float', min=0, max=1e7,
                      help="The news slots' volume test divides by the past days' volume, floored at this many shares.",
                      impact=""),
              Setting('pressure_cap_pct', 'Resting target cap', 'float', unit='%', min=1, max=500,
                      help="pressure_exits: the resting target order (the stop's OCO partner) at this gain.",
                      impact="Only a cap: the trader sells on pressure first."),
              Setting('post_news_only', 'After hours: news only', 'bool',
                      help="After-hours buys only for picks with news (earnings or a catalyst).",
                      impact="On: no after-hours buys of picks without news."),
              Setting('pre_blackout_start', 'Pre-market blackout from', 'time',
                      help="No new pre-market buys from this time to pre_blackout_end (the plan: be careful near "
                           "7:00). The same time for both = off.", impact="Skips the 7:00 swings."),
              Setting('pre_blackout_end', 'Pre-market blackout until', 'time',
                      help="The end of the pre-market blackout.", impact="Later: a longer blackout."),
              Setting('max_trades_per_day', 'Tickers per day / session', 'int', min=0, max=100,
                      help="No new ticker once this many were bought (filled, fully or partly) today, or this session "
                           "with max_tickers_scope session; a buy cancelled unfilled does not count. 0 = off.",
                      impact="The plan: avoid overtrading (3 a session)."),
              Setting('max_tickers_scope', 'Count tickers per', 'choice', choices=('day', 'session'),
                      help="max_trades_per_day counts the whole day, or each session (pre-market, regular, after hours) "
                           "on its own.", impact="session: up to 3 x max_trades_per_day tickers a day."),
              Setting('trail_from_pct', 'Trail from', 'float', unit='%', min=0, max=100,
                      help="pressure_exits: the trailing stop starts once the high is this far over the cost.",
                      impact="Runners: 3 (trail from the minimum gain)."),
              Setting('trail_wide_from_pct', 'Wider trail from', 'float', unit='%', min=0, max=500,
                      help="pressure_exits: from this gain the trail is trail_wide_pct under the high. 0 = off.",
                      impact="Gives a big runner more room."),
              Setting('trail_wide_pct', 'Wider trail', 'float', unit='%', min=0.1, max=50,
                      help="pressure_exits: the trail's distance from trail_wide_from_pct.", impact="Runners: 3."),
              Setting('fade_from_pct', 'Pressure fade from', 'float', unit='%', min=0, max=100,
                      help="pressure_exits: the buyer pressure fade sells from this gain (never under target_min_pct).",
                      impact="Runners: 7, so a runner is not cut early."),
              Setting('runner_mode', 'Runner mode', 'bool',
                      help="Trade each session's biggest % gainers with real volume (the movers list and the session "
                           "list) on the first pullback after a spike, instead of the list's planned levels "
                           "(broker/runner.py).", impact="On: the personal core's runner plan."),
              Setting('runner_min_gain_pct', 'Runner gain', 'float', unit='%', min=0, max=1000,
                      help="Runner mode: the session gain a pick needs (from the previous close; after hours from 16:00).",
                      impact="Higher: only the big movers."),
              Setting('runner_min_gain_pre_pct', 'Runner gain, pre-market', 'float', unit='%', min=0, max=1000,
                      help="Runner mode: the pre-market's own minimum session gain. 0 = runner_min_gain_pct.",
                      impact="Higher: only the biggest pre-market runners."),
              Setting('runner_min_gain_regular_pct', 'Runner gain, regular', 'float', unit='%', min=0, max=1000,
                      help="Runner mode: the regular session's own minimum gain. 0 = runner_min_gain_pct.", impact=""),
              Setting('runner_min_gain_post_pct', 'Runner gain, after hours', 'float', unit='%', min=0, max=1000,
                      help="Runner mode: the after-hours session's own minimum gain. 0 = runner_min_gain_pct.", impact=""),
              Setting('resting_breakeven_pct', 'Stop to cost from', 'float', unit='%', min=0, max=100,
                      help="Once the high since the buy is this far over the cost, the stop itself moves to cost "
                           "(+ resting_breakeven_pad_pct): the resting stop order in the regular session, the watched "
                           "stop outside it. 0 = off.", impact="Protects a gain between the trader's passes."),
              Setting('resting_breakeven_pad_pct', 'Breakeven pad', 'float', unit='%', min=0, max=5,
                      help="The breakeven stop this far over the cost (fees, the spread).", impact=""),
              Setting('breakeven_at_r', 'Breakeven stop at R', 'float', min=0, max=10,
                      help="Once the high since the buy is this many risk units (buy - the entry's stop) over the "
                           "cost, the stop goes to the cost + the breakeven pad. 0 = off.",
                      impact="0.5: a +0.5R trade can no longer turn into a full loss (11/02-11/09 replay +81). "
                             "0: rollback."),
              Setting('resting_trail_from_pct', 'Stop trails from', 'float', unit='%', min=0, max=100,
                      help="From this gain the stop itself trails the high (trail_pct; trail_wide_pct from "
                           "trail_wide_from_pct), moved up each pass. 0 = off.",
                      impact="A trailing stop the broker holds in the regular session."),
              Setting('runner_top', 'Runners checked', 'int', min=1, max=50,
                      help="Runner mode: the biggest gainers checked for a pullback each cycle.", impact="More: more chances."),
              Setting('runner_min_bar_volume', 'Runner bar volume', 'float', unit='shares', min=0,
                      help="Runner mode, regular session: shares a 5 minute bar (the last 3 bars' average). The plan: "
                           "10K a 1 minute candle = 50K.", impact="Higher: only heavily traded runners."),
              Setting('runner_min_session_volume', 'Runner session volume', 'float', unit='shares', min=0,
                      help="Runner mode, pre-market / after hours (Yahoo bars have no volume then): the list's session "
                           "volume, else a gainers-screen pick.", impact="Higher: fewer thin runners."),
              Setting('runner_spike_pct', 'Spike', 'float', unit='%', min=0.1, max=100,
                      help="Runner mode: a green 5 minute bar this big in the last 6 bars is the spike.",
                      impact="Higher: only sharp spikes."),
              Setting('runner_no_chase_pct', 'No chase', 'float', unit='%', min=0, max=50,
                      help="Runner mode: buy only this far or more under the session high.", impact="Higher: deeper dips."),
              Setting('runner_rsi_max', 'Runner RSI under', 'float', min=1, max=100,
                      help="Runner mode: RSI 14 under this and falling on the pullback.", impact="Lower: stricter."),
              Setting('runner_buy_pad_pct', 'Runner buy pad', 'float', unit='%', min=0, max=5,
                      help="Runner mode: the buy limit over the last price.", impact="Higher: fills more, pays more."),
              Setting('runner_stop_buffer_pct', 'Runner stop buffer', 'float', unit='%', min=0, max=10,
                      help="Runner mode: the stop under the lower of the pullback low and the 9 EMA.",
                      impact="Wider: fewer stop-outs, more risk."),
              Setting('runner_ladder_shares', 'Runner share ladder', 'ints',
                      help="Runner mode: the shares of a runner buy by its strength (0-2: its gain, the news runner "
                           "detector's score, explode news), e.g. 1000, 5000, 10000. Empty = off: the position "
                           "limits size it. Live never uses it.",
                      impact="Bigger steps: much bigger runner positions (still capped below).",
                      caution="Sizes runners far over max_position_dollars; the caps below and the exposure, cash and "
                              "daily loss limits still apply."),
              Setting('runner_max_capital_pct', 'Runner capital cap', 'float', unit='%', min=0, max=100,
                      help="Runner ladder: a runner buy costs at most this % of the day's working capital (settled "
                           "cash). 0 = no cap.", impact="Lower: smaller runner positions."),
              Setting('runner_max_volume_pct', 'Runner volume cap', 'float', unit='%', min=0, max=100,
                      help="Runner ladder: at most this % of the session's volume so far. 0 = no cap.",
                      impact="Lower: fewer shares in thin runners."),
              Setting('runner_upside_step_pct', 'Runner upside step', 'float', unit='%', min=0, max=10000,
                      help="Runner ladder: an upside of this much to the 52 week high raises the step by one "
                           "(a $1 stock that can go $1-2 more). 0 = off.", impact="Lower: bigger runner buys more often."),
              Setting('runner_detector', 'News runner detector', 'bool',
                      help="Runner mode also tries the runners the news runner detector flags each minute (hot news, "
                           "volume surge, accelerating price, low float, up-halts: $OSA_DATA/news/hot/runners.json).",
                      impact="Off: only the movers and session lists."),
              Setting('runner_entry', 'Runner entry', 'choice', choices=('pullback', 'hod_break'),
                      help="pullback: buy the first pullback after a spike (as before); hod_break: buy when the last "
                           "closed bar breaks the session high (Model runner_hod: fixed target / stop / time stop).",
                      impact="hod_break: earlier entries on running stocks, its own rules below."),
              Setting('runner_target_pct', 'Runner HOD target', 'float', unit='%', min=0,
                      help="hod_break: the take-profit this far over the buy.", impact="Higher: fewer, bigger wins."),
              Setting('runner_stop_pct', 'Runner HOD stop', 'float', unit='%', min=0,
                      help="hod_break: the stop this far under the buy (wide: runners shake out 5-25 % and come back).",
                      impact="Tighter: more stop-outs on the shakeouts (the 11/02 back-test lost money under 5 %)."),
              Setting('runner_time_stop_min', 'Runner HOD time stop', 'float', unit='min', min=0,
                      help="hod_break: a position held this long is sold at the market price; 0 = off.",
                      impact="Shorter: less time to reach the target."),
              Setting('runner_position_dollars', 'Runner HOD position', 'float', unit='$', min=0,
                      help="hod_break: the dollars a position (the wide stop risks runner_stop_pct of it).",
                      impact="Higher: more risk per trade."),
              Setting('runner_size_cap', 'Runner size: cap, not cut', 'choice', choices=('off', 'on'),
                      help="On: every runner entry (HOD break and pullback) costs min(runner_position_dollars, the "
                           "plan's % of capital); the % of capital is a cap, no longer also a cut (11/06: a $1,000 "
                           "runner bought $40). Off (default): the sizing as before.",
                      impact="On: bigger HOD-break runner positions on small cores (more risk per runner)."),
              Setting('runner_max_entries', 'Runner HOD entries a day', 'int', min=0,
                      help="hod_break: at most this many runner entries a day; 0 = no cap.",
                      impact="Higher: more trades (the signal fires 12-17 times a pre-market)."),
              Setting('runner_sessions', 'Runner HOD sessions', 'sessions',
                      help="hod_break: the sessions it buys in (pre, regular, post); empty = all.",
                      impact="More sessions: more trades; the back-test covered the pre-market only."),
              Setting('runner_kill', 'Runner kill switch', 'bool',
                      help="On: no new runner entry at all; held runners are still managed and sold.",
                      impact="On stops the runner strategy at once."),
              Setting('bar_cache_mode', 'Shared 1 minute bar cache', 'choice', choices=('off', 'patterns', 'all'),
                      help="patterns: the pattern checks read true 1 minute bars from the shared cache (the Alpaca scan "
                           "and the traders keep it warm); all: the plan bars too (5 minute, from the cache when it "
                           "holds the previous day). off: as before.", impact="Fewer bar requests; true 1 minute patterns."),
              Setting('candle_mode', 'Candlestick-only trading', 'bool',
                      help="The candle core: entries only from book candlestick patterns triggered on the list and the "
                           "Alpaca gainers, each with the pattern's own stop and target.", impact="On: a different trader."),
              Setting('candle_min_price', 'Candles: lowest price', 'float', min=0, max=1000,
                      help="Candidates under this price are not looked at.", impact=""),
              Setting('candle_max_price', 'Candles: highest price', 'float', min=0, max=100000,
                      help="Candidates over this price are not looked at.", impact=""),
              Setting('candle_shares', 'Candles: shares a trade', 'int', min=1, max=100000,
                      help="Every candle entry buys this many shares, cut so at most max_risk_per_trade is lost at the "
                           "pattern's stop (0 or 1e12 risk: no cut); the cash still caps it.", impact=""),
              Setting('candle_entry_pad_pct', 'Candles: buy over the last price', 'float', unit='%', min=0, max=5,
                      help="The buy is a marketable limit this % over the last price.", impact="Higher: faster fills."),
              Setting('candle_entry_ttl_min', 'Candles: unfilled buy kept', 'float', unit='min', min=0, max=60,
                      help="An unfilled candle buy is cancelled after this many minutes.", impact=""),
              Setting('candle_max_hold_min', 'Candles: time stop', 'float', unit='min', min=0, max=480,
                      help="A candle trade is sold after this many minutes held (0: no time stop).",
                      impact="Lower: in and out quickly."),
              Setting('candle_min_stop_pct', 'Candles: minimum stop', 'float', unit='%', min=0, max=50,
                      help="The pattern's stop at least this % under the buy.", impact="Higher: fewer shakeouts."),
              Setting('candle_fallback_stop_pct', 'Candles: stop without a pattern stop', 'float', unit='%', min=1, max=90,
                      help="The stop when the pattern gives none.", impact=""),
              Setting('candle_rule_source', 'Candles: levels', 'choice', choices=('book_or_general', 'book_entry', 'book_only'),
                      help="book_entry: the entry pattern from the books (a stop / target the book's figure "
                           "lacks from the general rule); book_only: the book's own trigger, stop and target.",
                      impact=""),
              Setting('candle_min_reward_risk', 'Candles: minimum reward / risk', 'float', min=0, max=10,
                      help="A pattern whose book reward / risk is under this is not traded.", impact=""),
              Setting('candle_max_entries', 'Candles: entries a day', 'int', min=0, max=10000,
                      help="Most candle entries a day (0: no cap).", impact=""),
              Setting('candle_kill', 'Candles: kill switch', 'bool',
                      help="On: no new candle entries (held ones are still managed and sold).", impact=""),
              Setting('china_timing_mode', 'China timing core', 'bool',
                      help="The china_timing core (virtual only): quick long scalps on China small caps with 3+ of 4 "
                           "timeframes aligned, sized by the halt risk, out on T1, the 3 % stop, the time stop or the "
                           "first 1 minute reversal; session only.", impact="On: a different trader."),
              Setting('china_timing_position_dollars', 'China timing: dollars a trade', 'float', unit='$', min=0,
                      max=100000, help="The fixed size wanted; the halt-risk cap below may cut it.", impact=""),
              Setting('china_timing_daily_loss_cap', 'China timing: daily loss cap', 'float', unit='$', min=0,
                      max=100000, help="The day's loss that kills the core for the day; also the halt-risk cap: a "
                                       "position is at most this / the gap below.", impact="Lower: smaller trades."),
              Setting('china_timing_gap_pct', 'China timing: halt gap', 'float', unit='%', min=0, max=100,
                      help="The halt gap a position must survive within the daily cap (90 %: $100 cap -> $111).",
                      impact="Higher: smaller trades."),
              Setting('china_timing_max_loss_pct', 'China timing: hard max loss', 'float', unit='%', min=0.1, max=50,
                      help="The mental stop under the cost (watched every pass) and the resting stop.", impact=""),
              Setting('china_timing_disaster_extra_pct', 'China timing: disaster stop extra', 'float', unit='%',
                      min=0, max=50, help="The resting stop this much wider than the hard max loss (0: the same).",
                      impact=""),
              Setting('china_timing_target_pct', 'China timing: T1', 'float', unit='%', min=0.1, max=100,
                      help="All out at this % over the buy.", impact="Higher: fewer, bigger wins."),
              Setting('china_timing_max_hold_min', 'China timing: time stop', 'float', unit='min', min=0, max=480,
                      help="Sold after this many minutes held.", impact="Lower: in and out quickly."),
              Setting('china_timing_min_aligned', 'China timing: aligned timeframes', 'int', min=0, max=4,
                      help="At least this many of the 1m / 5m / 15m / 4h are bullish (no data does not count).",
                      impact="Higher: fewer entries."),
              Setting('china_timing_entry_pad_pct', 'China timing: buy over the last price', 'float', unit='%', min=0,
                      max=5, help="The buy is a marketable limit this % over the last price.", impact=""),
              Setting('china_timing_entry_ttl_min', 'China timing: unfilled buy kept', 'float', unit='min', min=0,
                      max=60, help="An unfilled buy is cancelled after this many minutes.", impact=""),
              Setting('china_timing_min_price', 'China timing: lowest price', 'float', min=0, max=1000,
                      help="Candidates under this price are not looked at.", impact=""),
              Setting('china_timing_max_entries', 'China timing: entries a day', 'int', min=0, max=10000,
                      help="Most China timing entries a day (0: no cap).", impact=""),
              Setting('china_timing_post_spike_lock', 'China timing: post-spike lock', 'bool',
                      help="No long after a no-catalyst / toxic first spike of the ticker today.", impact=""),
              Setting('china_timing_short', 'China timing: first spike shorts', 'bool',
                      help="Virtual first_spike_short on no-catalyst / toxic spikes (needs the margin account).",
                      impact="On: short trades too."),
              Setting('china_timing_short_dollars', 'China timing: short dollars', 'float', unit='$', min=0,
                      max=100000, help="A short's size (0: the long's halt-risk size).", impact=""),
              Setting('china_timing_short_window_min', 'China timing: short window', 'float', unit='min', min=0,
                      max=240, help="The short goes in within this many minutes of the spike.", impact=""),
              Setting('china_timing_short_stop_pct', 'China timing: short stop', 'float', unit='%', min=0, max=100,
                      help="The cover stop this % over the spike high.", impact=""),
              Setting('china_timing_short_target_pct', 'China timing: short target', 'float', unit='%', min=0, max=100,
                      help="The cover target this % under the entry.", impact=""),
              Setting('china_timing_kill', 'China timing: kill switch', 'bool',
                      help="On: no new China timing entries (held ones are still managed and sold).", impact=""),
              Setting('personal_quota', 'personal core: per-session trade quota', 'bool',
                      help="The personal core only (OSA_CORE personal, virtual / dry_run; read from that core's "
                           "trade_settings_paper.json): pre-market up to the pre-market cap, news-based only; the "
                           "regular session the target, forced past the gates when behind the pacing schedule (the "
                           "gates it would have failed are logged); after hours news-only, no quota.",
                      impact="On: the regular session trades the target whatever the gates say.",
                      caution="Forced entries skip the pre-buy check, the list score and the plan rules."),
              Setting('personal_quota_pre_max', 'personal quota: pre-market entries', 'int', min=0, max=100,
                      help="Most pre-market entries; each needs a fresh up-rated news item for the ticker. Never "
                           "forced: fewer is fine.", impact="Lower: fewer pre-market trades."),
              Setting('personal_quota_regular_target', 'personal quota: regular-session entries', 'int', min=0, max=200,
                      help="Regular-session entries (organic ones count); no more once reached.",
                      impact="Higher: more forced trades."),
              Setting('personal_quota_schedule', 'personal quota: pacing schedule', 'json',
                      help='{"HH:MM": cumulative minimum} of regular-session entries; behind it, the best-ranked '
                           'candidate is forced. Default linear: 10:00 2, 10:30 4 ... 15:00 22, 15:30 25.',
                      impact="Earlier minimums: forced trades sooner."),
              Setting('personal_quota_force_until', 'personal quota: last forced entry', 'time',
                      help="No forced entry from this time (the 15:55 flatten sells what is held).", impact=""),
              Setting('personal_quota_max_open', 'personal quota: open positions for a forced entry', 'int', min=1,
                      max=50, help="No forced entry while this many positions are held or working.",
                      impact="Higher: forced entries side by side."),
              Setting('personal_quota_entry_pad_pct', 'personal quota: forced buy over the last price', 'float', unit='%',
                      min=0, max=5, help="A forced buy is a marketable limit this % over the last price.", impact=""),
              Setting('personal_quota_forced_time_stop_min', 'personal quota: forced time stop', 'int', unit='min', min=0,
                      max=390, help="A forced position held this many minutes with no progress (its high since the "
                                    "fill never reached the average cost + 1R, R = the entry's buy - stop) is sold at "
                                    "a marketable limit to free the slot (reason quota_time_stop). 0: off.",
                      impact="Lower: stalled forced trades give their slot back sooner."),
              Setting('runner_mode_merge', 'Runners next to the list', 'bool',
                      help="Runner mode trades the runners AND the list rows (a ticker on both: the runner row), "
                           "instead of the runners only.",
                      impact="On: more entries (the list's picks too)."),
              Setting('runner_trail', 'Runner: breakeven / trail too', 'bool',
                      help="Runner HOD positions also get resting_breakeven_pct / resting_trail_from_pct (the trader "
                           "raises a normal stop order; no broker trailing order).",
                      impact="On: a runner gives back less after a run, but can be stopped out on a dip."),
              Setting('entry_stop_pct', 'Fixed stop from the buy', 'float', unit='%', min=0, max=99,
                      help="> 0: every entry's stop is this far under its buy (instead of the list's / runner's stop).",
                      impact="Wider: fewer shakeout stop-outs, a bigger loss when it is hit."),
              Setting('entry_target_pct', 'Fixed target from the buy', 'float', unit='%', min=0,
                      help="> 0: every entry's targets are this far over its buy.", impact="Higher: fewer, bigger wins."),
              Setting('list_runner_min_gain_pct', 'List runner: min session gain', 'float', unit='%', min=0,
                      help="A list row up this much on the session is traded as a runner (0 = off; paper only).",
                      impact="Lower: more list rows get the runner handling."),
              Setting('list_runner_pre', 'List runner: pre-market entry', 'choice', choices=('hod_break', ''),
                      help="hod_break: a runner-type pre-market row is bought only on a session-high break, with the "
                           "runner HOD rules; empty: its dip level as before.", impact=""),
              Setting('list_runner_pre_vwap', 'List runner: pre-market VWAP hold', 'choice',
                      choices=('off', 'shadow', 'on'),
                      help="Pre-market: a list runner whose session high is not broken may be bought on a pullback "
                           "that holds the session VWAP (with turnover), the runner HOD exits. shadow: nothing is "
                           "bought; each would-be entry is a line in trading/<api>/<mode>/pre_vwap_shadow/<day>.jsonl "
                           "(report: python -m osa_sip.broker.pre_vwap_shadow_report). Paper only. Old files: "
                           "false = off, true = on.",
                      impact="On: more pre-market runner entries (off = the old rule; shadow = records only)."),
              Setting('list_runner_vwap_min_gain_pct', 'VWAP hold: min session gain', 'float', unit='%', min=0,
                      help="The VWAP hold needs a session gain of at least this.", impact="Higher: fewer, stronger runners."),
              Setting('list_runner_vwap_min_dollar_volume', 'VWAP hold: min dollars traded', 'float', unit='$', min=0,
                      help="The session's dollar volume (close x volume) the VWAP hold needs.",
                      impact="Higher: only the liquid runners."),
              Setting('list_runner_vwap_band_pct', 'VWAP hold: pullback band', 'float', unit='%', min=0, max=20,
                      help="A low of the last test bars within this % over the VWAP counts as the pullback.",
                      impact="Wider: more entries, shallower pullbacks."),
              Setting('list_runner_vwap_test_bars', 'VWAP hold: test bars', 'int', min=1, max=12,
                      help="How many of the last 5 minute bars may hold the pullback low.", impact="More: more entries."),
              Setting('list_runner_vwap_no_chase_pct', 'VWAP hold: under the high', 'float', unit='%', min=0, max=90,
                      help="The last price must be at least this % under the session high.", impact="Higher: deeper pullbacks only."),
              Setting('list_runner_vwap_stop_pct', 'VWAP hold: stop under the VWAP', 'float', unit='%', min=0, max=50,
                      help="The stop this % under the lower of the VWAP and the pullback low (at most runner_stop_pct "
                           "under the buy).", impact="Wider: fewer shakeouts, a bigger loss when hit."),
              Setting('list_runner_vwap_news_exempt', 'VWAP hold: no news needed', 'bool',
                      help="A VWAP hold entry does not need fresh explode / up_lot news in a news-only session (fresh "
                           "down news still refuses it).", impact="Off: news-only sessions refuse it without news."),
              Setting('list_runner_stop_mult', 'List runner: stop width (first hour)', 'float', min=1,
                      help="After 9:30 until list_runner_regular_until: the stop this many times as far under the "
                           "buy (the risk limit sizes it smaller).", impact="Wider: fewer shakeout stop-outs."),
              Setting('list_runner_max_stop_pct', 'List runner: widest stop', 'float', unit='%', min=0, max=90,
                      help="The first hour's wider stop is never more than this % under the buy. 0: no cap.",
                      impact="Lower: smaller losses on a failed runner, more shakeouts."),
              Setting('pattern_mode', 'Candlestick patterns', 'choice', choices=('off', 'all', 'edge'),
                      help="Paper only. all: every pattern on the recent bars moves the score; edge: only patterns "
                           "with an out-of-sample edge. Either way a technical check with no data is filled from the "
                           "candles and an entry that passes only on them is sized smaller.",
                      impact="off (the kill switch): the patterns are not read."),
              Setting('pattern_refuse_bearish', 'Refuse on a bearish candle', 'bool',
                      help="With patterns on: no entry while a bearish pattern shows on the recent bars (11/02: the "
                           "three entries that had one all lost).", impact="On: fewer entries into a turning stock."),
              Setting('news_tech_gate', 'News / runners: technical checks', 'bool',
                      help="News plays and runner entries must pass the technical checks (VWAP, hold, higher lows, "
                           "relative volume) even when the list's tech gate is off; checks without data use the candles.",
                      impact="On: no news buy on a broken chart."),
              Setting('news_candle_gate', 'News / runners: exit candle check', 'bool',
                      help="No news / runner entry while an allowlisted exit pattern shows on the last 2 five minute bars.",
                      impact="Replayed 11/02: refused more winners than losers on runner entries."),
              Setting('htf_resistance_block', 'News / runners: higher timeframe resistance', 'bool',
                      help="No news / runner buy while the 4 hour bias is bearish and the price is within "
                           "htf_resistance_pct under the nearest daily / 4 hour resistance (or just over it).",
                      impact="On: no buying into resistance on a falling 4 hour chart."),
              Setting('htf_resistance_pct', 'Higher timeframe: resistance distance', 'float', unit='%', min=0, max=50,
                      help="How close under the resistance a bearish 4 hour chart refuses the buy.", impact=""),
              Setting('mtf_matrix_record', 'Record the indicator checklist', 'bool',
                      help="Record the owner's 9 x 4 checklist (EMA9/20, SMA50/200, VWAP, SAR, MACD, StochRSI, ADX on 1m, "
                           "5m, 15m, 4h; per timeframe score, bull / bear / neutral, alignment) on every entry line, "
                           "for the loss review, the packets and the journal. Display only.",
                      impact="Off: not recorded. Cached per ticker per minute; a fetch failure records 'na'."),
              Setting('mtf_gate', 'Indicator checklist gate (all entries)', 'bool',
                      help="Right before any buy is sent (list, news, runner, candle, night, the cores): refuse it "
                           "when mtf_gate_bear_tfs of the 4 timeframes are bearish, or the 4h and the 5m are both "
                           "bearish (mtf_gate_4h_5m). Missing data never refuses.",
                      impact="On: fewer entries into falling charts; the refusal records the grid."),
              Setting('mtf_gate_bear_tfs', 'Checklist gate: bearish timeframes', 'int', min=0, max=4,
                      help="Refuse when this many of 1m / 5m / 15m / 4h score bearish (3 of 9 checks or fewer). "
                           "0: only the 4h + 5m rule.", impact="Lower: more refusals."),
              Setting('mtf_gate_4h_5m', 'Checklist gate: 4h and 5m bearish', 'bool',
                      help="Also refuse when the 4 hour and the 5 minute charts are both bearish.",
                      impact="On: more refusals."),
              Setting('mtf_gate_min_align', 'Checklist gate: bullish timeframes needed', 'int', min=0, max=4,
                      help="Also refuse unless this many of the 4 timeframes are bullish (a timeframe without data "
                           "counts as bullish). 0: off. Replayed 11/02: 3 had the best net in fit and test.",
                      impact="Higher: fewer entries, only aligned charts."),
              Setting('pre_buy_mode', 'Pre-buy rules: vetoes or score', 'choice', choices=('vetoes', 'score'),
                      help="vetoes: the separate gates (mtf_gate, news_tech_gate, the chase checks, "
                           "htf_resistance_block, no_catalyst_distribution_block, candles) as set. score: one weighted "
                           "score per entry type (pre_buy_profiles) replaces them; step 1's hard flags, the risk "
                           "limits, cash, kill switches and broker rules stay hard.",
                      impact="score: the refusal shows each part, e.g. 'score 40 < 50: align -10'."),
              Setting('pre_buy_profiles', 'Pre-buy score profiles (per entry type)', 'json',
                      help="JSON {entry type: {enabled: [components], weights: {component: points}, threshold: N, "
                           "vetoes: [components], switches: {sub1|turnover5x|tox_high|strong_4h: {off: [...], on: "
                           "[...]}}, exits: {...}}} merged over the replay defaults (broker/pre_buy.py). Types: "
                           "plan_limit, news_play, runner, candle, ma_reversion, night, short. Components: align, "
                           "grid_1m/5m/15m/4h/D, ma_position, extended, fade, distribution, no_catalyst, "
                           "turnover_hi, mover, htf, candles, toxicity, l2. score = 50 + sum(weight x component).",
                      impact="Empty: the defaults (align >= 3 of 4; runners also veto distribution / no catalyst)."),
              Setting('no_catalyst_distribution_block', 'Runners: no catalyst / distribution', 'bool',
                      help="Runner, pullback and news-runner buys are refused when there is no fresh headline (24 h) "
                           "and the price is under $1 or a dilution flag is set; when a 10x volume 5 minute spike "
                           "has faded over 5% with a long upper wick; or when turnover is over 5x the float with no "
                           "fresh headline and a dilution / late-filing flag or a bearish 4-chart grid.",
                      impact="On: no buying a no-news pump being sold (11/02 WETO)."),
              Setting('mover_boost', 'Movers first within ties', 'bool',
                      help="Order list candidates with the same score by today's volume / float (turnover), highest "
                           "first. Never refuses anything.", impact="On: the busiest of equal candidates is tried first."),
              Setting('momentum_fade_block', 'Skip a fading spike', 'bool',
                      help="No buy after a 15%+ move in the hour when the 5m MACD histogram fell 3 bars in a row or "
                           "the MACD crossed under its signal.", impact="On: no buying the top of a run."),
              Setting('extended_requires_pullback', 'Extended: wait for a pullback', 'bool',
                      help="Over 12% above the 5m SMA50, buy only within 1% of the 5m EMA20 or VWAP (the higher).",
                      impact="On: fewer chases, some missed runs."),
              Setting('momentum_fade_move_pct', 'Fading spike: move in the hour', 'float', unit='%', min=1, max=200,
                      help="With 'Skip a fading spike' on: the move inside the last hour (low to the high after it) "
                           "that counts as a spike.", impact="Lower: more buys skipped after smaller runs."),
              Setting('momentum_fade_decline_bars', 'Fading spike: MACD bars falling', 'int', min=1, max=12,
                      help="With 'Skip a fading spike' on: how many 5m MACD histogram bars in a row must fall.",
                      impact="Fewer: skips sooner."),
              Setting('extended_wait_ext_pct', 'Extended: distance over the 5m SMA50', 'float', unit='%', min=1,
                      max=200, help="With 'Extended: wait for a pullback' on: this far over the 5m SMA50 counts as "
                                    "extended.", impact="Lower: waits for pullbacks more often."),
              Setting('extended_wait_near_pct', 'Extended: buy within this of EMA20 / VWAP', 'float', unit='%',
                      min=0, max=20, help="With 'Extended: wait for a pullback' on: an extended stock buys only "
                                          "within this % of the 5m EMA20 or VWAP (the higher).",
                      impact="Lower: tighter pullback needed."),
              Setting('vwap_ext_block_pct', 'Refuse a buy this far over VWAP', 'float', unit='%', min=0, max=100,
                      help="Step 3 on every entry path (list, slot, news, runner, candle, China; not the personal "
                           "quota's forced buys): the last closed 1 minute close more than this % over the session "
                           "VWAP (from 04:00) refuses the buy ('step3 vwap_ext 9.43% > 8%'), or halves it with "
                           "vwap_ext_block_mode half. No bars never refuse. 0: off. 11/03 review: 8 blocked 13 losers "
                           "and 2 winners of 87 trips (+$2,206, most of it on 11/03).",
                      impact="Lower: fewer chases at the top of a burst, more missed runners. 0: off."),
              Setting('vwap_ext_block_mode', 'Over VWAP: refuse or half size', 'choice', choices=('block', 'half'),
                      help="block: the buy over vwap_ext_block_pct is refused. half: it is bought at half size.",
                      impact="half: keeps a smaller part of the runs the refusal would miss."),
              Setting('bot_toolkit', 'Bot toolkit (shadow)', 'choice', choices=('off', 'auto', 'shadow'),
                      help="shadow: logs the bot toolkit's would-be resting buys at the nightly level map's levels "
                           "(prior day / pre-market high, low, close, round numbers, option strikes) minus the typical "
                           "sweep depth, the stop beyond the p75 sweep (never at a round number), the exit at VWAP "
                           "minus 20 cents, their fills and outcomes, and the group-sync signal ('bot_shadow' and "
                           "'bot_group_sync' ledger lines). Never an order. auto (default): shadow for the production "
                           "core's paper trader only, off for dev cores, dry run and live (one ledger logs).",
                      impact="No trading effect; one more bar cache refresh of the map's tickers a pass."),
              Setting('bot_size_usd', 'Bot toolkit shadow size', 'float', unit='$', min=100,
                      help="The would-be dollar size of a bot toolkit shadow trade (the P&L in its exit lines).",
                      impact="Only the shadow P&L numbers."),
              Setting('explosive_runner', 'Explosive runner mode', 'choice', choices=('off', 'shadow', 'on'),
                      help="A list row up explosive_min_gain_pct on the day on explosive_min_rvol x its 20 day "
                           "volume and explosive_min_dollar_volume traded, above VWAP and the 5m EMA9, with higher "
                           "lows and the close near the high of day. on: the gates in explosive_skip (step 2 score / "
                           "grid, step 3 VWAP extension) are skipped, half size, a stop at the highest of the 3 bar "
                           "low / 0.98 x VWAP / -15 %, no Target 1 sale, out on 2 5m closes under the EMA9 or the "
                           "stop or the flatten (ledger runner_mode). shadow: no order changes, runner_shadow and "
                           "runner_shadow_exit ledger lines for the review. Live: shadow at most.",
                      impact="on: catches big runs (11/05 LABT) the score and VWAP gates refused; takes more "
                             "momentum risk at half size. off: rollback, nothing changes.",
                      caution="Paper default on; live is held to shadow in code."),
              Setting('explosive_sessions', 'Explosive runner: sessions', 'sessions',
                      help="The sessions in which a row can qualify. Default regular and post: pre-market added "
                           "only losers besides LABT in the 11/02-11/05 backtest.",
                      impact="Adding pre: earlier entries, more shake-outs on pre-market flushes."),
              Setting('explosive_min_gain_pct', 'Explosive runner: day gain', 'float', unit='%', min=0, max=1000,
                      help="The gain from the previous regular close a row needs.",
                      impact="Lower: more qualify, more fades (the backtest at +30 %: 6 losers of 7)."),
              Setting('explosive_min_rvol', 'Explosive runner: volume x 20 day average', 'float', min=0, max=1000,
                      help="The day's volume from 04:00 against the 20 day average daily volume.",
                      impact="Lower: more qualify on thinner volume."),
              Setting('explosive_min_dollar_volume', 'Explosive runner: dollar volume', 'float', unit='$', min=0,
                      help="The day's traded dollars (typical price x volume) a row needs.",
                      impact="Lower: thinner names qualify."),
              Setting('explosive_min_hod_frac', 'Explosive runner: close vs the high of day', 'float', min=0, max=1,
                      help="The last 5m close must be at least this fraction of the day's high (no fade).",
                      impact="Higher: only names at their highs."),
              Setting('runner_vwap_closes', 'Explosive runner: closes above VWAP', 'int', min=1, max=6,
                      help="The last this many finished 5 minute closes must all be above the VWAP (11/05 11:25: "
                           "SOXL, ALAB and PLTR tagged VWAP once and were rejected).",
                      impact="Higher: fewer false reclaims, later entries."),
              Setting('runner_reclaim_volume_rising', 'Explosive runner: reclaim on rising volume', 'bool',
                      help="A fresh VWAP reclaim (within those closes) needs the reclaim bar's volume over the bar "
                           "before it.", impact="On: no reclaims on fading volume."),
              Setting('explosive_require_news', 'Explosive runner: needs fresh news', 'bool',
                      help="On: the row also needs fresh explode / up_lot news (the news gate's rule). Off: news is "
                           "recorded as a bonus only.",
                      impact="On: fewer entries (the backtest without news: 12 trades -$842; with news: +$1,549)."),
              Setting('explosive_etf_min_gain_pct', 'Explosive runner: 3x ETF day gain', 'float', unit='%', min=0,
                      max=1000, help="A fast 3x ETF's own day gain threshold (0: the stock threshold).",
                      impact="Lower: more ETF sector runs qualify."),
              Setting('explosive_etf_min_rvol', 'Explosive runner: 3x ETF volume x average', 'float', min=0,
                      max=1000, help="A fast 3x ETF's own volume threshold (0: the stock threshold).",
                      impact="Lower: more ETF sector runs qualify."),
              Setting('explosive_skip', 'Explosive runner: gates skipped', 'json',
                      help="The gates a qualified runner skips: step2 (the pre-buy score or the 4-chart grid), "
                           "vwap_ext (the step 3 VWAP extension) and direction (the list's daily direction Bearish: "
                           "yesterday's trend; 11/05 LABT +143 % was refused on it). Nothing else can be skipped.",
                      impact="Fewer: the gates refuse runners again (rollback of one part)."),
              Setting('explosive_size_factor', 'Explosive runner: size', 'float', min=0, max=1,
                      help="x max_position_dollars for a runner buy (the risk limit still caps it).",
                      impact="Higher: more on each runner; 1 = full size."),
              Setting('explosive_entry_pad_pct', 'Explosive runner: buy over the last', 'float', unit='%', min=0,
                      max=5, help="The runner's buy limit this % over the last price.",
                      impact="Higher: fills more often, pays more."),
              Setting('explosive_stop_max_pct', 'Explosive runner: widest stop', 'float', unit='%', min=1, max=50,
                      help="The stop is never more than this under the buy.", impact="Lower: tighter, more shake-outs."),
              Setting('explosive_stop_vwap_frac', 'Explosive runner: stop vs VWAP', 'float', min=0, max=1,
                      help="The stop is at least this x the VWAP.", impact="Higher: tighter stop."),
              Setting('explosive_stop_mode', 'Explosive runner: stop rule', 'choice', choices=('highest', 'lowest'),
                      help="highest: the stop is the highest of the 3 bar low, the VWAP fraction and the widest stop "
                           "(tight). lowest: the lower of the 3 bar low and the VWAP fraction, never past the widest "
                           "stop (more room for a runner's shake-outs).",
                      impact="lowest: fewer shake-outs, a bigger loss when it fails."),
              Setting('explosive_cap_pct', 'Trailed position: resting cap', 'float', unit='%', min=5, max=1000,
                      help="The resting target of a runner or a big gainer's trailed part, this % over the buy (the "
                           "trail sells first).", impact="Lower: sells the strongest runs sooner."),
              Setting('explosive_trail_closes', 'Trail: 5m closes under EMA9', 'int', min=1, max=6,
                      help="A runner, or a big gainer's rest after Target 1, is sold after this many 5 minute closes "
                           "in a row under the EMA9.", impact="Fewer: sells sooner on a dip."),
              Setting('explosive_trail_stop_r', 'Explosive runner: trailing stop (R under the high)', 'float',
                      min=0, max=10,
                      help="An explosive runner's stop also trails the high since the buy by this many risk units "
                           "(the buy - its first stop), never lowered. 0 = off: only the EMA9 rule and the first stop.",
                      impact="1: a fast reversal sells near the high - 1R (11/09 NWGL) instead of at the -15% stop. "
                             "0: rollback."),
              Setting('big_gainer_exit', 'Big gainer exit: 1/3 at Target 1, trail the rest', 'choice',
                      choices=('off', 'on'),
                      help="An entry up big_gainer_min_gain_pct on the day (or a qualified runner in shadow) sells "
                           "big_gainer_t1_frac at Target 1 and trails the rest on 5m closes under the EMA9, keeping "
                           "the list's stop. Other entries keep their exits.",
                      impact="on: keeps part of the big moves; gives back a little when they fade. off: rollback."),
              Setting('exit_trail', 'Exit trail: EMA9 trail instead of the fixed target', 'choice',
                      choices=('off', 'on', 'partial'),
                      help="Once a position's high since the buy is trail_activate_r x its risk over the buy (or at "
                           "once for a runner HOD entry), the fixed target, Target 2 and the runner / candle time "
                           "stop are off: a cap + the stop rest, and it sells on trail_closes 5m closes under the "
                           "EMA9 or at the trailing stop (high - trail_stop_r x the risk). 'partial': "
                           "big_gainer_t1_frac still rests at Target 1. The initial stop, the flatten, the kill "
                           "switch and the daily loss stand. China timing, news book plays and explosive runners keep "
                           "their own exits. Live: always off.",
                      impact="on: holds the winners (funnel audit 11/06); gives back more on the fades. off: rollback."),
              Setting('trail_activate_r', 'Exit trail: activate at R', 'float', min=0, max=10,
                      help="The gain, in multiples of the risk (buy - the entry's stop), at which the exit trail "
                           "takes over (the high since the buy).", impact="Lower: more positions trail, sooner."),
              Setting('trail_closes', 'Exit trail: 5m closes under EMA9', 'int', min=1, max=6,
                      help="The exit trail sells after this many finished 5 minute closes in a row under the EMA9 "
                           "(counted from the activation).", impact="Fewer: sells sooner on a dip."),
              Setting('trail_stop_r', 'Exit trail: trailing stop (R under the high)', 'float', min=0, max=10,
                      help="While the exit trail is on, the stop trails this many risk units under the high since "
                           "the buy (never lowered). 0: no trailing stop, the EMA9 rule only.",
                      impact="Lower: locks more in, sells sooner on a pullback."),
              Setting('big_gainer_min_gain_pct', 'Big gainer exit: day gain', 'float', unit='%', min=0, max=1000,
                      help="The day's gain from which an entry gets the big gainer exit.",
                      impact="Lower: more entries trail."),
              Setting('big_gainer_t1_frac', 'Big gainer exit: part sold at Target 1', 'float', min=0, max=1,
                      help="The fraction of the position sold at Target 1.", impact="Higher: more locked in early."),
              Setting('open_bridge', 'No 09:25-09:35 hole', 'bool',
                      help="Pre-market entries run to 09:30 and from 09:30 to entry_start the trader trades today's "
                           "Pre-market tab rows (carried rows, the regular session's rules).",
                      impact="On: no 10 minute gap at the open. Off: rollback (pre_entry_end .. entry_start idle)."),
              Setting('regular_entry_not_before', 'No regular-session entry before', 'time',
                      help="No new regular-session entry from 09:30 until this time, the open_bridge rows included, "
                           "except the entry types in regular_entry_not_before_exempt. 09:30 = off.",
                      impact="Later: skips the open's first minutes (11/09 replay: 09:45 kept out EDSA, VSA, AEHL). "
                             "09:30: rollback."),
              Setting('regular_entry_not_before_exempt', 'No entry before: exempt entry types', 'json',
                      help="A comma list of entry types (plan_limit, list_runner_hod, list_runner_wide, "
                           "runner_pullback, news_play, news_slot, surge_slot, news_pick, runner_hod, candle, "
                           "china_timing, quota_forced) that regular_entry_not_before does not hold back.",
                      impact="More types: more open entries. Empty: every entry waits."),
              Setting('big_day_gain_pct', 'Big day gain: refuse unless pulled back', 'float', unit='%', min=0,
                      max=10000,
                      help="A buy whose day high (from 04:00) is more than this % over the previous close is refused "
                           "unless the price is big_day_gain_pullback_pct under the day high (or under the VWAP with "
                           "big_day_gain_vwap_ok). 0 = off.",
                      impact="100: no chasing names already up over 100% (11/09 NWGL). 0: rollback."),
              Setting('big_day_gain_pullback_pct', 'Big day gain: pullback needed', 'float', unit='%', min=0, max=100,
                      help="How far under the day high a big day gainer must be to be bought.",
                      impact="Higher: fewer big gainers bought."),
              Setting('big_day_gain_vwap_ok', 'Big day gain: under the VWAP passes', 'bool',
                      help="A big day gainer under the day's VWAP passes even without the pullback.",
                      impact="On: more big gainers bought on a VWAP loss."),
              Setting('entry_types_off', 'Entry types off', 'json',
                      help="A comma list of entry types that take no new entries (the same names as "
                           "regular_entry_not_before_exempt).",
                      impact="news_slot,runner_pullback,surge_slot: the 11/02-11/09 losing types off. Empty: rollback."),
              Setting('max_stop_pct', 'Book rules: widest stop', 'float', unit='%', min=0, max=100,
                      help="A buy whose stop is more than this % under the average buy of its orders is refused "
                           "(the day trading books' tight stops). 0 = off.",
                      impact="6: no wide-stop trades (10/26-11/23: 25 trades with 6-17% stops lost $6,590). 0: rollback."),
              Setting('min_entry_reward_risk', 'Book rules: least reward:risk', 'float', min=0, max=100,
                      help="A buy whose (Target 1 - average buy) / (average buy - stop) is under this is refused, on "
                           "the orders actually placed. 0 = off.",
                      impact="2: the books' 2:1 minimum. 0: rollback."),
              Setting('max_losses_per_day', 'Book rules: losing trades a day', 'int', min=0, max=100,
                      help="No new entry once this many of today's positions closed at a loss. 0 = off.",
                      impact="2: the QuickStart guide's session rule (replay: -2,979 vs -6,924). 0: rollback."),
              Setting('no_reentry_after_stop', 'Book rules: no re-entry after a loss', 'bool',
                      help="No new entry in a ticker whose position closed at a loss today.",
                      impact="On: no revenge trades. Off: rollback."),
              Setting('regime_overlays', 'Regime overlays (settings per market state)', 'json',
                      help="{state: {setting: value}}: laid over this file's settings while the market is in that "
                           "state (bull, pullback, correction, bear: the S&P 500's drawdown and 50 / 200 day "
                           "averages), every load, no restart. {} = off.",
                      impact="Lets one core trade smaller and fewer in a correction or a bear market. {}: rollback."),
              Setting('regime_state', 'Regime overlay in force', 'json',
                      help="Set by the loader, not by hand: the market state whose regime_overlays layer is in force "
                           "('' = none).",
                      impact="Read only: shows which overlay the trader is using."),
              Setting('entry_discipline', 'Entry discipline (toxic after hours, VWAP)', 'choice',
                      choices=('off', 'shadow', 'on'),
                      help="design rule 11/12 (NSPR). R1 ext_toxic, pre-market / after hours: a buy under "
                           "entry_ext_max_price, under entry_ext_min_cap market cap, at toxicity entry_ext_max_toxicity "
                           "or more, or with under entry_ext_prenews_dollars of session $ volume before the latest "
                           "news / spike. R2 VWAP: a buy at / over the VWAP needs a hold-and-break, a flush-and-reclaim "
                           "or an ABCD C first; under it a higher low. shadow: a discipline_shadow ledger line per "
                           "entry, nothing refused. on: those buys refused. Live: shadow at most.",
                      impact="on: fewer after-hours junk buys and first-touch VWAP buys.",
                      caution="on needs the owner's own go; start with shadow."),
              Setting('entry_ext_max_price', 'Entry discipline: extended hours under $', 'float', unit='$', min=0,
                      help="R1: an extended-hours buy under this price would be refused.", impact=""),
              Setting('entry_ext_min_cap', 'Entry discipline: extended hours min cap', 'float', unit='$', min=0,
                      help="R1: an extended-hours buy of a smaller market cap would be refused.", impact=""),
              Setting('entry_ext_max_toxicity', 'Entry discipline: extended hours toxicity', 'float', min=0, max=100,
                      help="R1: an extended-hours buy at this toxicity or more would be refused.", impact=""),
              Setting('entry_ext_prenews_dollars', 'Entry discipline: pre-news $ volume', 'float', unit='$', min=0,
                      help="R1: the session $ volume before the latest news time (else the spike start) an "
                           "extended-hours buy needs. 0 = no volume part.", impact=""),
              Setting('entry_vwap_band_pct', 'Entry discipline: at the VWAP within', 'float', unit='%', min=0, max=5,
                      help="R2: a last price within this % of the session VWAP counts as at the VWAP.", impact=""),
              Setting('entry_vwap_hold_bars', 'Entry discipline: VWAP hold bars', 'int', min=1, max=20,
                      help="R2: 1 minute closes at / over the VWAP before a break counts as a hold-and-break.",
                      impact=""),
              Setting('entry_vwap_min_bars', 'Entry discipline: bars before a VWAP', 'int', min=1, max=60,
                      help="R2: with fewer session bars the VWAP rule never refuses.", impact=""),
              Setting('entry_vwap_max_ext_pct', 'Entry discipline: VWAP chase over', 'float', unit='%', min=0,
                      help="R2: a buy this % or more over the VWAP is a chase (0 = no chase check).", impact=""),
              Setting('entry_vwap_pattern_bars', 'Entry discipline: VWAP pattern within', 'int', unit='bars', min=1,
                      max=120, help="R2: the hold-and-break, reclaim or ABCD C must have completed in this many last "
                                    "1 minute bars to count.", impact="Lower: only fresh setups count."),
              Setting('entry_vwap_chase', 'Entry discipline: VWAP chase rule', 'choice',
                      choices=('off', 'shadow', 'on'),
                      help="The chase check (entry_vwap_max_ext_pct) as its own rule: off no line, shadow a line only, "
                           "on refuses too with entry_discipline on.", impact=""),
              Setting('entry_vwap_no_reclaim', 'Entry discipline: under VWAP, no higher low', 'choice',
                      choices=('off', 'shadow', 'on'),
                      help="A buy under the VWAP without a higher low, as its own rule: off no line, shadow a line "
                           "only, on refuses too with entry_discipline on.", impact=""),
              Setting('max_positions_per_theme', 'Theme cap: positions per theme', 'int', min=0, max=50,
                      help="A buy of a new position is refused while this many positions of its theme are open or "
                           "working. Theme: china_small_cap (China small caps), fund (ETFs), else the sector (the "
                           "list row's, else Finviz's). An unknown theme and an add always pass. 0 = off.",
                      impact="2: at most 2 names of one theme at a time (11/02: several healthcare / China names "
                             "fell together). 0: rollback."),
              Setting('price_tier_max', 'Price tier: over this only premium / 3x ETF', 'float', unit='$', min=0,
                      help="In the price_tier_sessions, a buy over this price is refused unless the ticker is a "
                           "premium-tier name (Premium_Slot / premium_effective.json) or a fast 3x ETF (design rule 11/05: "
                           "\"keep that to 10 dollars or less\", \"Anything over that needs to be a premium stock\"). "
                           "0: off.", impact="Lower: fewer higher-priced junk names; 0 rolls it back."),
              Setting('price_tier_sessions', 'Price tier: sessions', 'choice', choices=('pre', 'all'),
                      help="all (default, design rule 11/05): every session. pre: the pre-market only.",
                      impact="pre: the regular session and after hours trade over $10 names again."),
              Setting('price_tier_exempt', 'Price tier: exempt list spots', 'json',
                      help="A comma list of gainer, news, etf, pick, gainer_screen: a row holding that list spot "
                           "(Gainer_Slot, News_Slot, Etf_Slot, Pick_Slot), or with gainer_screen a row from the gainers "
                           "screen or the news / hot path (every session), is exempt from the price tier (design rule 11/05). "
                           "Without premium_effective.json the premium seed names count as premium.",
                      impact="Fewer names: more over-$10 spots refused."),
              Setting('align_bypass', 'Step 2 without align for list spots', 'choice', choices=('off', 'shadow', 'on'),
                      help="Rows holding an ETF / gainer / news / pick spot, or from the gainers screen or the news "
                           "path, have the step 2 score taken without its align component (entry, place-time check, "
                           "resting re-check) when their last runner_vwap_closes 5m closes are above VWAP. shadow: an "
                           "align_bypass ledger line only. Default off (the 11/02-11/09 replay of on lost $1,545 more). Live: shadow at most.",
                      impact="on: the 11/05 blocks (LABT, AEHL, SOXS, DNUT ...) can trade; more momentum risk.",
                      caution="Paper default shadow."),
              Setting('tier_sizing', 'Tier sizing: 1000 share buys under $10', 'choice', choices=('off', 'on'),
                      help="Paper only. on: a buy at or under price_tier_max is sized in shares (tier_shares, or the "
                           "first runner_ladder_shares step), capped by the position limit, the risk to the stop and "
                           "runner_max_volume_pct of the session volume; over it (premium names) the risk to the stop "
                           "sizes it. off: dollar sizing (max_position_dollars).",
                      impact="on: far fewer shares on sub-$1 names (LABT 0.33: 1,000 instead of ~15,000)."),
              Setting('tier_shares', 'Tier sizing: shares a buy', 'int', min=1,
                      help="The share count of a buy under the price tier with tier_sizing on.", impact=""),
              Setting('low_bounce', 'Session low bounce (premium names)', 'choice', choices=('off', 'shadow', 'on'),
                      help="Premium-tier names down on the day: bought on the first higher low after the session-low "
                           "flush, sold at +low_bounce_target_usd, stopped at -low_bounce_stop_usd or after "
                           "low_bounce_time_stop_min, sized by the risk to the stop. shadow: a low_bounce ledger line "
                           "only. Live: shadow at most.",
                      impact="on: mean-reversion trades on the premium names; the 11/02-11/05 study found no variant "
                             "positive every day (default shadow).",
                      caution="Needs the owner's own go before it is installed."),
              Setting('low_bounce_target', 'Low bounce: target kind', 'choice', choices=('usd', 'vwap'),
                      help="usd: low_bounce_target_usd over the buy. vwap: the RTH VWAP at the entry minus "
                           "low_bounce_vwap_offset_cents (the dollar target when that is not over the buy).",
                      impact="vwap: sells where the bots sell the bounce."),
              Setting('low_bounce_vwap_offset_cents', 'Low bounce: under the VWAP by', 'float', unit='cents', min=0,
                      max=100, help="The VWAP target this many cents under the VWAP.", impact=""),
              Setting('low_bounce_target_usd', 'Low bounce: target $', 'float', unit='$', min=0.5, max=50,
                      help="The bounce target over the buy, in dollars a share.", impact="Higher: fewer, bigger wins."),
              Setting('low_bounce_stop_usd', 'Low bounce: stop $', 'float', unit='$', min=0.25, max=50,
                      help="The stop under the buy, in dollars a share; it also sizes the buy (risk / stop).",
                      impact="Wider: fewer stop-outs, fewer shares."),
              Setting('low_bounce_time_stop_min', 'Low bounce: time stop', 'float', unit='min', min=0, max=390,
                      help="Sold at the market after this many minutes without the target or the stop (0: off).",
                      impact="The study: the 60 minute time stop turned -$392 into +$115."),
              Setting('low_bounce_max_tries', 'Low bounce: tries a name a day', 'int', min=0, max=10,
                      help="The most bounce entries per name per day.", impact=""),
              Setting('low_bounce_no_entry_min', 'Low bounce: no entry before the flatten', 'float', unit='min', min=0,
                      max=390, help="No bounce entry this many minutes before the flatten.", impact=""),
              Setting('low_bounce_entry_pad_pct', 'Low bounce: buy over the last', 'float', unit='%', min=0, max=2,
                      help="The bounce buy limit this % over the last price.", impact=""),
              Setting('etf_news_only_exempt', 'Fast 3x ETFs: not news-only', 'bool',
                      help="The fast 3x ETFs of the nightly effective list are not held to news_only_sessions (an "
                           "ETF has no news of its own); the news gate against bad news still applies.",
                      impact="On: SOXS-type sector runs trade pre-market / after hours. Off: rollback."),
              Setting('book_narrative', 'Order book narrative per trade', 'bool',
                      help="WAITS FOR WEBULL'S CONFIRMATION that it is within the Level 2 non-display terms: leave "
                           "off until then. On (paper only): each entry line and each exit fill gets "
                           "'book_narrative', buckets of the order book at that moment (spread tight / normal / wide "
                           "and its trend, imbalance, depth vs our size, walls within 2 %, large orders, suspected "
                           "spoofs). Never a price, size, level or count. Needs the Webull API setting depth_shadow; "
                           "with it off every bucket is 'unknown'.",
                      impact="On: one more book read at each entry and exit fill and a minute's read of held names "
                             "(rate limits permitting, never waits). Off: no book reads at all."),
              Setting('pattern_score_weight', 'Pattern score weight', 'float', min=0, max=1,
                      help="The score moves by the pattern signal (-1..1) x this x 100, capped at that.", impact=""),
              Setting('pattern_fill_size_factor', 'Size on a candle-only pass', 'float', min=0, max=1,
                      help="An entry that passes the gate only on the candles is sized at this factor.", impact=""),
              Setting('pattern_exit', 'Pattern exit warning (edge)', 'choice', choices=('tighten', 'exit', 'off'),
                      help="edge mode: a use=exit pattern on a held position's last bars - tighten: the stop up to the "
                           "last bar's low; exit: sell now; off: only recorded. Never a short.",
                      impact="tighten / exit: gives back less after a reversal candle, more early exits."),
              Setting('toxicity_mode', 'Toxicity: information or gate', 'choice', choices=('info', 'gate'),
                      help="info (default, design rule 11/05: the toxic rule is for holding more than one day, not for "
                           "trading decisions): the toxicity score and hard flags (ATM / dilution, late filing, "
                           "delisting, distressed, the post-spike lock, China small cap, session only) never refuse "
                           "an entry, cut a size, block an add or change an intraday exit; each would-be refusal is "
                           "a toxicity_shadow ledger line for the 20:00 review. Their one decision: at the session "
                           "end (15:50+ when extended hours carry positions, the 19:50 flatten after hours) a "
                           "flagged position at a loss is sold (toxic_loss_exit), never carried. gate: the old "
                           "behavior of the settings below.",
                      impact="info: more day trades in flagged names (11/05: LABT, AEHL, ELPW, BDMD refused); "
                             "gate: rolls back without a code change."),
              Setting('toxicity_day_only', 'Toxic stocks: day trade only', 'bool',
                      help="Paper only. A stock whose toxicity score (price, market cap, the move, country, "
                           "offering / delisting news) is toxicity_threshold or more is never bought by the night "
                           "trader; day positions are flattened as always.",
                      impact="On: no overnight risk in dilution names."),
              Setting('toxicity_threshold', 'Toxicity threshold', 'float', min=0, max=100,
                      help="The toxicity score (0-100) from which a stock is a day trade only.", impact=""),
              Setting('toxicity_hard_flags', 'Toxic stocks: hard flags (no buy)', 'bool',
                      help="Paper / virtual only. Right before an order, the news database plus a fresh per-ticker "
                           "pull (SEC EDGAR filings and texts, finnhub / alpaca / yahoo headlines; cached 15 min) "
                           "look for a late annual filing (NT 10-K / NT 20-F, until the report is filed + 30 days), "
                           "a late 10-Q (90 days), an authorised share capital increase or reverse split (90 days), "
                           "an ATM program active or paused (180 days) or an S-3 / F-3 shelf (90 days). Each adds 60 "
                           "to the toxicity score and is a no-buy on every path, day trades included. No source "
                           "answering in 2 s: a sub-$1 or non-US stock is not bought, others are.",
                      impact="On: no buys in dilution / late-filer names (11/02 WETO); the first look at a ticker "
                             "can wait up to 2 s."),
              Setting('toxicity_no_buy', 'Toxic stocks: no buy at the threshold', 'bool',
                      help="Paper / virtual, with toxicity_hard_flags. The pre-buy check adds the fundamentals "
                           "(Finviz, Yahoo: market cap under $5M, price under 5% of the 52 week high, negative EPS "
                           "under $1, a reverse split in 12 months) and a score at or over toxicity_threshold is a "
                           "no-buy, day trades included.",
                      impact="On: no buys in collapsed micro caps (WETO scores 100 without its headlines)."),
              Setting('tox_points_cap_5m', 'Toxicity points: cap 5m', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for market cap under $5M. Default 10.", impact=""),
              Setting('tox_points_high52', 'Toxicity points: high52', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for price under 5% of the 52 week high. Default 10.", impact=""),
              Setting('tox_points_neg_eps', 'Toxicity points: neg eps', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for negative EPS (TTM) with the price under $1. Default 10.", impact=""),
              Setting('tox_points_eps_over_price', 'Toxicity points: eps over price', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for EPS (TTM) negative and larger than the price (also session only). Default 30.", impact=""),
              Setting('tox_points_reverse_split', 'Toxicity points: reverse split', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for a reverse split in the last 12 months (Yahoo split history). Default 15.", impact=""),
              Setting('tox_points_split_likely', 'Toxicity points: split likely', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for no split data and the price under 1% of the 52 week high (reverse split likely). Default 10.", impact=""),
              Setting('tox_points_unknown', 'Toxicity points: unknown', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for no news / EDGAR source answered in 2 s for a sub-$1 or non-US stock. Default 60.", impact=""),
              Setting('tox_points_hard_flag', 'Toxicity points: hard flag', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for each hard flag (late annual report, share capital increase, ATM, shelf). Default 60.", impact=""),
              Setting('tox_points_china_small_cap', 'Toxicity points: China small cap', 'float', min=0, max=100,
                      help="Points (of 100) on the toxicity score for a China small cap (China / Hong Kong / Macau by "
                           "the Finviz / Yahoo country or the EDGAR business address, Cayman / BVI holding companies "
                           "included; market cap under $300M). Positive EPS or fundamentals never lower it. Default 40.",
                      impact=""),
              Setting('china_small_cap_no_long', 'China small caps: no long', 'bool',
                      help="Paper / virtual, with toxicity_hard_flags. A China small cap (see the points above) is a "
                           "hard no-long in step 1 of the pre-buy check (hard flag china_small_cap) on every path. "
                           "Off: +40 toxicity, session only (sold by the session end with a marketable limit), half "
                           "size, never a night buy or a carry.",
                      impact="On: no China small caps (11/02: a positive-EPS China small cap bought at 0.97 was 0.09 "
                             "the next morning, -91%)."),
              Setting('list_runner_regular_until', 'List runner: first hour ends', 'time',
                      help="The wider stop applies to entries before this time.", impact=""),
              Setting('confirm_entry', 'Confirmation entry (break of a pullback high)', 'choice', choices=('off', 'on'),
                      help="on: in the regular session a list row whose price ran confirm_min_run_pct+ over its "
                           "Buy_Start is bought on the break of a pullback bar's high (closed over it, over the "
                           "VWAP, on average volume or more): a marketable buy, the stop under the pullback low.",
                      impact="on: buys the picks that run without a dip (11/24: 43 of 52 never-dipped picks reached "
                             "Target 1). off: rollback."),
              Setting('confirm_min_run_pct', 'Confirmation entry: run over Buy_Start', 'float', unit='%', min=0, max=50,
                      help="How far over its Buy_Start the price must be before the confirmation entry takes over.",
                      impact="Lower: takes over sooner from the pullback limit."),
              Setting('confirm_target_r', 'Confirmation entry: least Target 1 in R', 'float', min=0.5, max=10,
                      help="Target 1 is the plan's own when it is at least this many risks away, else this many.",
                      impact="Higher: bigger winners, fewer Target 1 hits."),
              Setting('confirm_until', 'Confirmation entry: last time', 'time',
                      help="No confirmation entry from this time on.", impact="Later: more afternoon entries."),
              Setting('leveraged_mode', 'Leveraged ETFs: sector read and catastrophe size', 'choice', choices=('off', 'on'),
                      help="on: a 2x / 3x sector ETF (SOXL, SOXS, TQQQ, ...) needs leveraged_min_breadth of its holdings "
                           "on its side of their previous close and VWAP, and its stop moves to "
                           "leveraged_catastrophe_pct under the buy (a small size, no stop where the noise reaches).",
                      impact="on: no tight stops on 3x ETFs, only sector-confirmed entries. off: rollback."),
              Setting('leveraged_catastrophe_pct', 'Leveraged ETFs: catastrophe stop', 'float', unit='%', min=2, max=50,
                      help="How far under the buy a leveraged ETF's stop sits; the risk sizing buys the size it allows.",
                      impact="Wider: smaller positions, fewer noise stops."),
              Setting('leveraged_min_breadth', 'Leveraged ETFs: holdings that must agree', 'float', min=0, max=1,
                      help="The share of the ETF's holdings with bars that must trade on its side.",
                      impact="Higher: fewer, more sector-confirmed entries."),
              Setting('leveraged_min_members', 'Leveraged ETFs: holdings read at least', 'int', min=1, max=12,
                      help="Fewer holdings with bars than this: no entry.", impact=""),
              Setting('hod_break_volume', 'High-of-day break needs volume', 'choice', choices=('off', 'on'),
                      help="on: a high-of-day break also needs at least the session's average bar volume (a trap filter).",
                      impact="on: fewer bull traps. off: rollback."),
              Setting('short_trap', 'Short failed breakouts (trap reversals)', 'choice', choices=('off', 'on'),
                      help="on (short side): a short list row whose session high break failed is shorted at once, the "
                           "cover stop over the spike high.",
                      impact="on: trades the bull traps. off: rollback."),
              Setting('short_trap_target_r', 'Trap short: Cover Target 1 in R', 'float', min=0.5, max=10,
                      help="Cover Target 1 this many risks under the entry.", impact=""),
          )),
    Group('Hot picks',
          "The hot picks (osa_sip/picks.py: manual entries and the Finviz feed) a SIP list holds a spot for "
          "(Pick_* columns). Every other entry rule still applies.", (
              Setting('pick_size_factor_max', 'Hot pick size cap', 'float', unit='x', min=0.1, max=3,
                      help="A hot pick's entry is sized by its own size factor (0.1-1 smaller), never above this x the "
                           "position limits. 1: no pick is sized up.",
                      impact="1.5: a pick entered with size factor 2 trades at 1.5x.", caution="Bigger pick positions."),
              Setting('pick_min_score', 'Hot pick score floor', 'float', min=0, max=100,
                      help="A hot pick's score floor instead of min_day_trade_score / ext_min_session_score (its list "
                           "spot already passed the technical gate). 0: any listed pick.",
                      impact="35: a pick needs at least 35 to be traded."),
          )),
    Group('News picks',
          "The news hot list's picks (python/osa_news): explode / up_lot news a SIP list holds a spot for "
          "(News_Hot_Rating) and the news runner detector's runners. Live always trades them at normal size and "
          "counted.", (
              Setting('news_size_factor', 'News size', 'float', unit='x', min=0, max=10,
                      help="explode / up_lot news buys: the position limits (max_position_dollars, max_risk_per_trade) "
                           "times this. Exposure, settled cash and the daily loss still cap it. Live: 1.",
                      impact="2: news picks twice the normal position.", caution="Bigger news positions."),
              Setting('news_outside_trade_counts', 'News outside trade counts', 'bool',
                      help="News buys do not count toward max_trades_per_day (they still count toward the daily loss, "
                           "the kill switch, exposure, open positions, orders and settled cash, and keep their stops). "
                           "Live: off.", impact="On: a news pick never uses up the day's trades."),
              Setting('news_min_score', 'News pick score floor', 'float', min=0, max=100,
                      help="The score a news pick needs, instead of min_day_trade_score / ext_min_session_score "
                           "(the lower of the two).", impact="Lower: more news picks traded."),
              Setting('news_only', 'News picks only', 'bool',
                      help="Trade only news picks (the news_trader core).", impact="On: nothing else is bought."),
              Setting('news_resting_stop', 'News book: resting stop', 'bool',
                      help="In the regular session a news position's stop also rests at the broker (a target + stop "
                           "pair, raised as the stop rises); the trader still watches it.", impact="On: never without a stop."),
              Setting('news_list_limits', 'News book: list size limits', 'bool',
                      help="A news play is no bigger than a list trade (max_position_dollars), and under $1 its risk at "
                           "the widest news stop stays within max_risk_per_trade.", impact="On: smaller news positions."),
              Setting('news_book', 'News book', 'bool',
                      help="News plays (news hot picks, news runners) trade under their own limits, daily loss and "
                           "kill switch below, not the regular ones. Settled cash and the emergency floor are shared. "
                           "Live never has a news book.", impact="Off: news plays count under the regular limits."),
              Setting('news_max_position_dollars', 'News position limit', 'float', unit='$', min=0,
                      help="News book: the most a news play costs (before news_size_factor).", impact=""),
              Setting('news_max_risk_per_trade', 'News risk a trade', 'float', unit='$', min=0,
                      help="News book: the most a news play may lose to its stop (before news_size_factor).",
                      impact=""),
              Setting('news_max_total_exposure', 'News exposure limit', 'float', unit='$', min=0,
                      help="News book: open news positions and working news buys together at most this.", impact=""),
              Setting('news_max_open_positions', 'News open positions', 'int', min=0, max=500,
                      help="News book: news positions open or working at once.", impact=""),
              Setting('news_max_orders_per_day', 'News orders a day', 'int', min=0, max=10000,
                      help="News book: orders a day for news plays (exits and re-placements count).", impact=""),
              Setting('news_max_trades_per_day', 'News tickers a day', 'int', min=0, max=10000,
                      help="News book: news tickers bought a day. 0 = no cap.", impact=""),
              Setting('news_max_daily_loss', 'News daily loss', 'float', unit='$', min=0,
                      help="News book: the news P&L at minus this trips the news kill switch (news entries only).",
                      impact="Wider: the news book keeps trading through a worse day.",
                      caution="Only the account-wide emergency floor is over it."),
              Setting('news_slots', 'News slots', 'int', min=0, max=20,
                      help="Extra positions on top of max_open_positions for a regular pick the full book would "
                           "refuse, when its news is up and its volume is building (news_slot_* rules). Paper and "
                           "virtual only: live has none.",
                      impact="More: more runners caught when the book is full (10/28: six ran while it was full), "
                             "more exposure. 0: off."),
              Setting('news_slot_min_volume_ratio', 'News slot volume', 'float', unit='x', min=1, max=100,
                      help="A news slot needs the last window's volume at least this many times the usual for that "
                           "time of day (the same minutes of the last 20 trading days).",
                      impact="Lower: more slot entries, more false starts. Higher: only the strongest surges."),
              Setting('news_slot_window_min', 'News slot window', 'int', unit='min', min=1, max=60,
                      help="The minutes of volume the news slot rule looks at.",
                      impact="Shorter: earlier, noisier. Longer: later, surer."),
              Setting('news_slot_max_price', 'News slot price under', 'float', unit='$', min=0.01, max=10000,
                      help="News slots only for stocks under this price (the runner study's filter).",
                      impact="Higher: big caps can take the slots."),
              Setting('news_slot_low_float', 'News slot low float', 'float', unit='shares', min=0,
                      help="A stock with a float of at least this needs twice the volume surge for a news slot "
                           "(low floats are preferred).",
                      impact="Lower: fewer stocks count as low float."),
              Setting('news_slot_large_min_dollars', 'News slot: large caps from', 'float', unit='$', min=0,
                      help="A news play priced over the news slot price cap may still take a slot when its usual "
                           "dollar volume in the slot window is at least this. 0: off (the price cap stands).",
                      impact="On: liquid large caps with news (ABT, ARGX, RBLX on 12/07) can be traded."),
              Setting('news_slot_surge_max_price', 'Surge slot price under', 'float', unit='$', min=0.01, max=1000,
                      help="A slot without up news (a pure volume surge: the same volume test) only for a stock under "
                           "this price (personal: \"news or big volume\").",
                      impact="Higher: more surge entries on dearer stocks. The ledger marks them slot surge."),
              Setting('news_slot_surge_max_float', 'Surge slot float under', 'float', unit='shares', min=0,
                      help="A surge slot (no news) only for a stock whose float is known and under this.",
                      impact="Higher: bigger floats can take a surge slot."),
              Setting('news_unlimited_trades', 'News re-entries', 'bool',
                      help="News plays may be bought again after a sell-out (the runner's pullback, the reopen after "
                           "a halt), all day. Paper / virtual only.", impact="On: a news runner can be traded again."),
              Setting('news_max_reentries', 'News round trips a ticker', 'int', min=0, max=1000,
                      help="With news re-entries: round trips a news ticker a day. 0 = no cap.", impact=""),
              Setting('news_stop_atr', 'News stop ATRs', 'float', min=0.1, max=50,
                      help="News stops: this many 5 minute ATRs under the cost (or the pre-news base when higher), "
                           "watched by the trader, set off only by a closed 5 minute bar's close, never in a halt.",
                      impact="Wider: fewer stop-outs on a volatile runner, more risk."),
              Setting('news_stop_min_pct', 'News stop at least', 'float', unit='%', min=0, max=90,
                      help="News stops: at least this far under the cost.", impact=""),
              Setting('news_stop_max_pct', 'News stop at most', 'float', unit='%', min=0.1, max=95,
                      help="News stops: at most this far under the cost.", impact=""),
              Setting('news_stop_plan_floor', 'News stop never under the plan stop', 'bool',
                      help="News stops: the start stop is never under the plan's Stop_Exit (stops only tighten).",
                      impact="On: no news stop 25% under the cost when the plan risked 4% (11/02 WETO, -4R)."),
              Setting('news_trail_from_atr', 'News trail from', 'float', min=0, max=100,
                      help="News stops: the stop trails the high once it is this many ATRs over the cost.",
                      impact="Higher: the stop stays put longer."),
              Setting('news_trail_atr', 'News trail', 'float', min=0.1, max=50,
                      help="News stops: the trail's distance under the high in ATRs (never over the session VWAP); "
                           "it only goes up.", impact="Wider: rides a runner further."),
              Setting('news_target_cap_pct', 'News target cap', 'float', unit='%', min=1, max=10000,
                      help="News positions: the resting limit sell this far over the cost (the stop usually sells "
                           "first).", impact=""),
              Setting('account_floor_pct', 'Emergency floor', 'float', unit='%', min=0, max=100,
                      help="The whole account's day P&L (both books) at minus this % of the day's starting cash trips "
                           "both kill switches and sells everything. 0 = off. Live: off.",
                      impact="10: a day can lose at most about 10% before everything stops.",
                      caution="The last line of defence over both books."),
              Setting('news_min_price', 'News pick lowest price', 'float', unit='$', min=0.0001, max=1000,
                      help="News picks and runners trade down to this price (limit prices to 4 decimals under $1); "
                           "other picks keep min_price. Live keeps $1.00 at least.",
                      impact="0.01: sub-dollar news runners are traded (volume and spread caps still apply)."),
              Setting('news_gate', 'News gate', 'bool',
                      help="Before every entry: no long on fresh down_lot / dumped news, no short on fresh explode / "
                           "up_lot news (the rating after the instant check). Live too: the one news rule live has "
                           "(it only blocks; no news database = it never blocks).",
                      impact="Off: entries ignore the news."),
              Setting('gate_shadow', 'Gates in shadow', 'json',
                      help="Entry refusals that only log (event gate_shadow) instead of refusing, matched by the start "
                           "of the reason, e.g. [\"step2 score\", \"news gate\"] (personal 12/07: a rating is an input, never "
                           "a filter by itself; the 30-day replay showed the stocks these two gates refused did better "
                           "than the buys). The entry still faces every other gate.",
                      impact="Empty: every gate refuses as before."),
              Setting('news_entry_rr_target', 'News play reward target', 'choice', choices=('t2', 't1'),
                      help="The target min_entry_reward_risk measures a news play's reward to: t2 = Target 2, the "
                           "catalyst's measured move (the cone's q90, else one more step); t1 = Target 1 like every "
                           "other entry (SIP review 12/07 rank 14).",
                      impact="t1: news plays need min_entry_reward_risk to a 15 to 60 minute target, which refused "
                             "BWAY, DNLI, CORT and HROW."),
              Setting('news_gate_hours', 'News gate hours', 'float', unit='h', min=0.5, max=72,
                      help="How recent news must be for the news gate and news_only_sessions.",
                      impact="Longer: older news still blocks or allows entries."),
              Setting('news_only_sessions', 'News-only sessions', 'sessions',
                      help="Sessions (pre, regular, post) in which only fresh-news entries are made: longs on explode "
                           "/ up_lot news, shorts on down_lot / dumped news. Empty = none.",
                      impact="E.g. pre, post: the extended hours trade only news."),
          )),
    Group('Overnight news',
          "Webull's overnight session (support_trading_session NIGHT, 20:00-04:00 ET, Sunday to Thursday nights): "
          "news hot items only, on the night's own ledger, under the news book's limits and kill switch "
          "(broker/night.py). Paper only; live never trades overnight.", (
              Setting('news_overnight', 'Overnight news trading', 'bool',
                      help="Trade fresh explode / up_lot news overnight (the trader manager runs `night` passes).",
                      impact="On: news buys from 20:00 to news_night_last_entry, all sold from news_night_flatten.",
                      caution="Overnight books are thin: small size, wide spreads."),
              Setting('news_night_size_factor', 'Night size factor', 'float', min=0.01, max=2,
                      help="A night buy is this x news_max_position_dollars (within the news exposure room and the "
                           "settled cash).", impact="0.5: half a day news position."),
              Setting('night_min_settled_cash', 'Night settled cash', 'float', unit='$', min=0, max=10000000,
                      help="A night buy needs settled cash (not unsettled sale proceeds) of at least this plus the "
                           "order's cost; 0 means not set (no check).",
                      impact="Set: a night pick without enough settled cash is refused and its news stays queued for "
                             "the 4:00 pre-market."),
              Setting('live_night', 'Live overnight trading', 'bool',
                      help="Lets the night trader trade the live account overnight (also needs live trading enabled "
                           "in code).", impact="Off (default): live never trades overnight.",
                      caution="Real money in a thin overnight market: Webull overnight-eligible stocks, settled cash, "
                              "limit orders only."),
              Setting('live_night_size_factor', 'Live night size factor', 'float', min=0.01, max=2,
                      help="A live night buy is this x the live position size.", impact="0.5: half a live position."),
              Setting('live_night_max_positions', 'Live night positions', 'int', min=0, max=10,
                      help="Most live night positions held or being bought at once.", impact=""),
              Setting('live_night_exit', 'Live night exit', 'choice', choices=('flatten_by_0355', 'carry'),
                      help="flatten_by_0355 sells the live night positions from the night flatten time (out by about "
                           "3:55 AM); carry holds them past it and the morning carry sells them from 4:00.", impact=""),
              Setting('news_night_max_positions', 'Night positions', 'int', min=0, max=50,
                      help="Most night positions held or being bought at once.", impact=""),
              Setting('news_night_max_age_min', 'Night news age', 'float', unit='min', min=1, max=600,
                      help="Only news published at most this long ago is traded overnight.", impact=""),
              Setting('news_night_entry_pad_pct', 'Night buy pad', 'float', unit='%', min=0, max=10,
                      help="The night buy limit this far over the overnight quote.", impact="Higher: fills more, pays more."),
              Setting('news_night_entry_ttl_min', 'Night buy lifetime', 'float', unit='min', min=1, max=240,
                      help="An unfilled night buy is cancelled after this long.", impact=""),
              Setting('news_night_stop_pct', 'Night stop', 'float', unit='%', min=0.5, max=50,
                      help="The watched night stop this far under the cost (overnight there are no bars: quotes only).",
                      impact=""),
              Setting('news_night_trail_from_pct', 'Night trail from', 'float', unit='%', min=0.5, max=1000,
                      help="The night stop trails the highest quote once it is this far over the cost.", impact=""),
              Setting('news_night_trail_pct', 'Night trail', 'float', unit='%', min=0.5, max=50,
                      help="The trail's distance under the highest quote (it only goes up).", impact=""),
              Setting('news_night_stop_confirm', 'Night stop passes', 'int', min=1, max=10,
                      help="Passes in a row (a minute or more apart) with the quote at or under the stop before it "
                           "sells: one bad overnight print never sells.", impact=""),
              Setting('night_quote_max_age_min', 'Night price max age', 'float', unit='min', min=1, max=240,
                      help="A night price whose trade is older than this is stale (Webull's snapshot keeps the "
                           "after-hours price all night): the overnight feed prices it, else no stop decision.",
                      impact="Lower: stops and P&L only on recent trades."),
              Setting('night_quote_feed', 'Overnight price feed', 'choice', choices=('boats', 'overnight', ''),
                      help="Alpaca's overnight feed for stale night prices ('' = none).", impact=""),
              Setting('night_take_profit_pct', 'Night take-profit', 'float', unit='%', min=0.1, max=100,
                      help="The resting night sell over the cost when the overnight list has no Target 1 over it.",
                      impact="Lower: quicker overnight profits."),
              Setting('night_take_profit_from_list', 'Take-profit at the list Target 1', 'bool',
                      help="Use tonight's overnight list's Target 1 for the ticker when it is over the cost.",
                      impact=""),
              Setting('news_night_last_entry', 'Last night entry', 'time',
                      help="No new night buys from this time (HH:MM, 00:00-03:59).", impact=""),
              Setting('news_night_flatten', 'Night flatten', 'time',
                      help="From this time (HH:MM, 00:00-03:59) the night's buys are cancelled and everything is sold; "
                           "what is still held at 4:00 is sold in the pre-market, then at the 9:30 market.",
                      impact=""),
              Setting('news_night_max_loss', 'Night loss limit', 'float', unit='$', min=0,
                      help="The night's news P&L at minus this trips the news kill switch and sells the night's "
                           "positions.", impact=""),
              Setting('news_night_reject_trip', 'Night refusal trip', 'int', min=1, max=100,
                      help="Refused night orders in a night that trip the news kill switch (a refused buy also puts "
                           "the ticker on the 14 day ineligible list).", impact=""),
          )),
    Group('Dry run',
          "dry_run mode: no API calls, orders are simulated.", (
              Setting('dry_run_cash', 'Dry run cash', 'float', unit='$', min=0,
                      help="Settled cash the dry run pretends to have.", impact="Only for --mode dry_run."),
          )),
    Group('Virtual',
          "virtual mode: a local simulated account (broker/virtual.py) filled on closed 5 minute bars; a dev "
          "core's default. No broker is called.", (
              Setting('virtual_order_cap_per_min', 'Virtual order-rate cap a minute', 'int', min=0, max=100000,
                      help="The virtual account's order-rate cap, in the trader's clock (a replay's own minutes). "
                           "0 = off.", impact="Keeps a runaway in a replay or a dev core from looping."),
              Setting('virtual_order_cap_per_10min', 'Virtual order-rate cap per 10 min', 'int', min=0, max=1000000,
                      help="The virtual account's cap over 10 minutes. 0 = off.", impact=""),
              Setting('virtual_cash', 'Virtual starting cash', 'float', unit='$', min=0,
                      help="The virtual account's cash when it is first created (trading/<api>/virtual/account.json).",
                      impact="Only for --mode virtual, and only before the account exists."),
              Setting('virtual_slippage_pct', 'Virtual slippage', 'float', unit='%', min=0, max=5,
                      help="Market, stop, watched-stop and flatten fills are this % worse than the bar price.",
                      impact="Only for --mode virtual: higher is more pessimistic."),
              Setting('virtual_fee_per_order', 'Virtual fee per order', 'float', unit='$', min=0, max=50,
                      help="Dollars charged per filled order (Webull charges no commission).",
                      impact="Only for --mode virtual."),
          ) + tuple(Setting('virtual_' + key, label, kind, unit=unit, min=lo, max=hi, help=text,
                            impact="Only for --mode virtual (broker/virtual.py's fill model).")
                    for key, label, kind, unit, lo, hi, text in (
              ('margin', 'Virtual margin account', 'bool', '', None, None,
               "A margin account may sell short; off: a cash account, long only."),
              ('short_margin_pct', 'Short margin', 'float', '%', 100, 500,
               "Share of a short's value held from cash and its proceeds while it is open."),
              ('borrow_fee_pct', 'Borrow fee', 'float', '% a year', 0, 100,
               "Charged for each night a short is held (a short covered the same day pays none)."),
              ('participation_pct', 'Volume participation', 'float', '%', 0.1, 100,
               "An order fills at most this share of a 5 minute bar's volume; the rest stays working."),
              ('max_order_pct_adv', 'Largest order', 'float', '% of ADV', 0, 100,
               "An order over this share of the average daily volume is refused (0: no limit)."),
              ('through_cents', 'Trade through (cents)', 'float', '$', 0, 1,
               "A limit fills when the price trades this far through it (or the % below, the larger)."),
              ('through_pct', 'Trade through (%)', 'float', '%', 0, 5,
               "A limit fills when the price trades this % of the price through it (or the cents above)."),
              ('touch_fill_prob', 'Touch fill chance', 'float', '', 0, 1,
               "Chance a bar that only touches a limit fills it (seeded per order: replays repeat)."),
              ('fast_range_atr', 'Fast market', 'float', 'x ATR', 0.5, 20,
               "A bar whose range is over this times the 5 minute ATR fills no limit entry; stops fill at its extreme."),
              ('ext_liquidity_factor', 'Extended-hours liquidity', 'float', 'x', 0, 1,
               "Pre-market and after hours: participation and touch chance times this."),
              ('ext_slippage_mult', 'Extended-hours slippage', 'float', 'x', 1, 10,
               "Pre-market and after hours: slippage times this."),
              ('spread_pct', 'Spread proxy', 'float', '%', 0, 5,
               "The spread of a normal bar: market, stop and flatten fills pay half of it plus the slippage."),
              ('max_spread_pct', 'Widest spread', 'float', '%', 0.1, 50,
               "When the spread proxy (a thin bar's range) is wider, limits do not fill."),
              ('min_bar_volume', 'Least bar volume', 'float', 'shares', 0, 1e6,
               "A 5 minute bar with fewer shares fills nothing."),
              ('open_close_factor', 'Open and close bars', 'float', 'x', 0, 1,
               "The 9:30 and 15:55 bars: participation and touch chance times this."),
              ('ssr_drop_pct', 'Short sale rule', 'float', '%', 1, 50,
               "Once a stock is down this % from the prior close, a short fills only on an up bar."),
              ('hard_to_borrow', 'Hard to borrow', 'symbols', '', None, None,
               "Symbols the virtual account cannot sell short."),
          ))),
    Group('Profile file',
          "The trading profile file itself (re-read by mtime at every trader run and fast pass; osa_sip/hot_reload.py).", (
              Setting('params_version', 'Profile version', 'int', min=0,
                      help="A number you raise with each edit of the file (0: not versioned). Each trader run "
                           "records the version it loaded (var/hot_reload), so osa_param_check.sh can show which "
                           "version the running cores use.",
                      impact="None on trading: bookkeeping only."),
          )),
)


# ------------------------------------------------------------------------------------------------
# SIP process manager: ~/osa_data/etc/osa_sip_manager/config.json (read at start and on reload; was var/)
# ------------------------------------------------------------------------------------------------
MANAGER_GROUPS = (
    Group('Calendar', "When the manager runs SIP at all.", (
        Setting('days', 'Run days', 'weekdays',
                help="Weekdays SIP runs (Monday-Friday by default).",
                impact="Unchecked days have no runs at all."),
        Setting('holidays', 'Holidays', 'dates',
                help="Dates with no runs (market holidays), YYYY-MM-DD.",
                impact="Early closes (13:00) are the early_closes setting below."),
        Setting('early_closes', 'Early closes (half days)', 'json',
                help="{\"YYYY-MM-DD\": \"13:00\"} merged over the built-in NYSE list (market_calendar.py); "
                     "null turns a listed day off.",
                impact="On those days the close anchor, the after-hours close and the windows keyed to 16:00 / "
                       "20:00 move earlier (13:00 / 17:00), and so do the trader's flattens, sessions and the "
                       "close-keyed cron lines."),
    )),
    Group('Run schedule',
          "Cadence windows say how often a run starts; anchors are runs that must start exactly at a time "
          "(the open and the close). Times are US Eastern.", (
              Setting('windows', 'Cadence windows', 'windows',
                      help="[from, to, every N minutes]. Runs start at from, from+N, ... before to; back to back "
                           "when a run is longer than N (a slot that passes during a run is not queued).",
                      impact="Smaller N: fresher lists and more Finviz/Yahoo load. A run longer than N makes "
                             "slots collapse: see the day plan for the real start times."),
              Setting('anchors', 'Anchor runs', 'anchors',
                      help="Runs that start exactly at 'at'. finish_before: earlier runs end before it and a "
                           "pre-anchor run is timed to finish then. preempt: a run still going is stopped. "
                           "publish_within_min: the anchor uses the richest profile expected to finish within "
                           "N minutes (empty = the richest).",
                      impact="publish_within_min lower: the open/close list comes out sooner from a lighter "
                             "profile."),
          )),
    Group('Run profiles',
          "Each run uses one profile: extra osa_sip_analyzer.py options after run_osa_sip_model.sh's defaults "
          "(--finviz-max-age 0.5 --keep-runs 60).", (
              Setting('profiles', 'Profiles', 'profiles',
                      help="Profile name -> analyzer options. full = the defaults; fast / slim analyze fewer "
                           "stocks and fetch 5 minute bars for fewer names.",
                      impact="Fewer candidates: shorter runs, fewer stocks scored."),
              Setting('profile_order', 'Profile order', 'profile_order',
                      help="Profiles from richest to fastest. Each run uses the first that fits before the next "
                           "deadline.",
                      impact="Every name must be a profile."),
              Setting('default_minutes', 'Assumed run minutes', 'profile_minutes',
                      help="Run time assumed for a profile until the history has estimate_min_samples runs of it.",
                      impact="Only matters for a new profile or an empty history."),
              Setting('extra_args', 'Options for every run', 'args',
                      help="Analyzer options added to every run, e.g. --chase-mode atr.",
                      impact="Applies to all profiles."),
          )),
    Group('Run-time estimates',
          "How long the manager expects a run to take, from its history (used to fit runs before anchors).", (
              Setting('estimate_runs', 'Runs looked at', 'int', min=1, max=200,
                      help="Recent successful runs of a profile the estimate is computed from.",
                      impact="More: steadier, slower to follow a change in run times."),
              Setting('estimate_percentile', 'Percentile', 'int', unit='%', min=1, max=100,
                      help="The percentile of those runs used (80: one slow outlier in 8 is ignored).",
                      impact="Higher: more cautious (earlier pre-anchor runs, lighter profiles)."),
              Setting('estimate_min_samples', 'Runs needed', 'int', min=1, max=100,
                      help="Runs needed before the history replaces default_minutes.", impact=""),
              Setting('estimate_sec_per_gainer', 'Seconds per analyzed gainer', 'float', unit='s', min=0, max=30,
                      help="Seconds a run takes for each analyzed gainer more than its history run had: the history "
                           "runs are scaled to today's gainer cut (1.24 s = the 11/05-11/06 runs' cost of a name).",
                      impact="Higher: a run after a larger gainer cut is timed longer (earlier pre-anchor runs)."),
          )),
    Group('Fast gainers',
          "The 5 minute gainer pickup (osa_sip/fast_gainers.py, automate/osa_sip_fast_gainers.sh): a light pass (the "
          "Alpaca SIP gainers scan only, no Finviz request) inside the cadence windows, never during a SIP run; a "
          "new top gainer the last run did not analyze starts a full run (kind gainer-wake). Production core only.", (
              Setting('fast_gainers_enabled', 'Fast gainer passes', 'bool',
                      help="Run the light gainer pass between the SIP runs.",
                      impact="Off: new gainers wait for the next cadence run (no gainer-wake runs)."),
              Setting('fast_gainers_every_min', 'Pass every', 'int', unit='min', min=1, max=60,
                      help="Minutes between two light passes inside the cadence windows.",
                      impact="Lower: new gainers seen sooner, more Alpaca scans."),
              Setting('fast_gainers_timeout_sec', 'Pass time limit', 'int', unit='s', min=10, max=600,
                      help="A pass still running after this many seconds is stopped.", impact=""),
              Setting('fast_gainers_quiet_min', 'Quiet before a slot', 'int', unit='min', min=0, max=30,
                      help="No gainer-wake run when a cadence slot is due within this many minutes (that run picks "
                           "the gainers up).",
                      impact="Higher: fewer extra runs, a new gainer may wait up to this long."),
              Setting('fast_gainers_max_wakes_per_hour', 'Wake runs an hour', 'int', min=0, max=60,
                      help="At most this many gainer-wake runs in any 60 minutes (a held wake is logged with its "
                           "names and moves in fast_gainers/held.jsonl).",
                      impact="Higher: more runs on a busy morning, more load."),
              Setting('fast_gainers_min_wake_gap_min', 'Gap between wake runs', 'int', unit='min', min=0, max=60,
                      help="At least this many minutes between two gainer-wake run starts.",
                      impact="Lower: wakes closer together, more load."),
              Setting('fast_gainers_args', 'Pass options', 'args',
                      help="Options given to the pass (for example --min-move 0.15 --top 20); the runs' "
                           "--daytrade-gainers cut is passed along.",
                      impact="Changes which gainers can wake a run."),
          )),
    Group('Timing around anchors', "How the open and close runs are protected.", (
        Setting('finish_margin_sec', 'Finish margin', 'int', unit='s', min=0, max=600,
                help="A run must be done this many seconds before a finish_before anchor.",
                impact="Higher: more idle time before 9:30 / 16:00, safer on a slow run."),
        Setting('preempt_lead_sec', 'Preempt lead', 'int', unit='s', min=0, max=600,
                help="A run still going this many seconds before a preempt anchor is stopped.",
                impact="Higher: the anchor run is more sure to start on time."),
        Setting('late_minutes', 'Anchor late limit', 'int', unit='min', min=0, max=120,
                help="An anchor run blocked at its time still starts up to this many minutes late.",
                impact="0: a missed anchor is skipped."),
        Setting('min_gap_sec', 'Gap between runs', 'int', unit='s', min=0, max=3600,
                help="Pause between two runs.", impact="Higher: less load, fewer runs per hour."),
    )),
    Group('Failures and stopping', "What happens when a run goes wrong.", (
        Setting('max_run_minutes', 'Longest run', 'int', unit='min', min=1, max=600,
                help="A run going longer is stopped.", impact="Keep well above the full profile's run time."),
        Setting('stop_grace_sec', 'Stop grace', 'int', unit='s', min=1, max=300,
                help="Stopping a run: SIGINT, SIGTERM after this many seconds, SIGKILL 5 s later.", impact=""),
        Setting('fail_retry_sec', 'Retry after a failure', 'int', unit='s', min=0, max=3600,
                help="Wait after a failed or stopped run before its slot is retried.", impact=""),
        Setting('busy_retry_sec', 'Retry when busy', 'int', unit='s', min=0, max=3600,
                help="Wait after a run found the run lock busy (exit 3).", impact=""),
        Setting('stop_external', 'Stop outside runs at anchors', 'bool',
                help="At a preempt anchor, also stop a SIP run the manager did not start (by hand, old cron line).",
                impact="Off: a hand-started run can delay the open run."),
        Setting('core_yield_before_min', 'Dev core: quiet before an anchor', 'int', unit='min', min=0, max=60,
                help="A dev core's manager starts no run this many minutes before production's 9:30 and 16:00 runs "
                     "(or while production's run is going).", impact="Only for a dev core's manager (--core)."),
        Setting('core_yield_after_min', 'Dev core: quiet after an anchor', 'int', unit='min', min=0, max=60,
                help="... and this many minutes after them.", impact="Only for a dev core's manager (--core)."),
    )),
    Group('Manager health', "The manager's own loop and the cron 'ensure' check.", (
        Setting('tick_sec', 'Decision interval', 'int', unit='s', min=1, max=60,
                help="How often the manager decides.", impact="Anchors start within this of their time."),
        Setting('hang_sec', 'Hang timeout', 'int', unit='s', min=30, max=3600,
                help="A manager whose heartbeat is older than this is hung and gets restarted.",
                impact="Keep well above the longest pause (stopping a run, ~20 s)."),
        Setting('supervisor_grace_sec', 'Supervisor grace', 'int', unit='s', min=10, max=3600,
                help="If the built-in supervisor has not fixed a hang within this many more seconds, the cron "
                     "'ensure' check kills both and starts them again.", impact=""),
        Setting('gate_check_sec', 'Node gate answer kept', 'int', unit='s', min=10, max=600,
                help="How long one answer of the DRCM node gate is used (refreshed while no run is going).",
                impact="Lower: a fail over or fail back is noticed sooner; each ask may ssh on the standby."),
        Setting('gate_timeout_sec', 'Node gate timeout', 'int', unit='s', min=5, max=60,
                help="A node gate that does not answer in this time refuses (no run starts).", impact=""),
    )),
    Group('Overnight list', "The night session's own top 10 (osa_sip_night_list.sh), 8 PM to 4 AM ET, Sunday to "
          "Thursday evenings; only stocks Webull trades overnight.", (
        Setting('night_list_enabled', 'Overnight list', 'bool',
                help="The manager writes the overnight list during the night session (production only).",
                impact="Off: no Overnight tab updates."),
        Setting('night_list_every_min', 'Overnight pass', 'int', unit='min', min=5, max=240,
                help="A pass this often from 8 PM to 4 AM, and after each news wake.", impact=""),
        Setting('night_list_timeout_sec', 'Overnight pass limit', 'int', unit='s', min=30, max=1800,
                help="A pass running longer is stopped.", impact=""),
    )),
    Group('Advanced', "", (
        Setting('gate', 'Node gate command', 'text',
                help="Asked before each run: auto = <repo>/automate/drtrade_node_gate.sh when it exists; "
                     "empty = never asked.",
                impact="A refusal starts no run on this node.",
                caution="Empty lets a manager left running on the standby start runs next to the primary."),
        Setting('run_script', 'Run command', 'text',
                help="The command of one run ({repo} = OSA_PUBLIC_REPO).",
                impact="Only change to test another script.",
                caution="Every SIP run uses this command."),
    )),
)


# ------------------------------------------------------------------------------------------------
# SIP trader API stack: one settings file per broker API, ~/osa_data/trading/<api>/api_settings.json,
# read by paper and live when the trader connects (broker/apis/: API_DEFAULTS and API_LIMITS)
# ------------------------------------------------------------------------------------------------
def json_check(key: str, value) -> str:
    """'' or why a 'json' kind setting's value is not usable (the store and the GUI's json editor)."""
    if key == 'pre_buy_profiles':
        from .broker.pre_buy import validate_profiles
        return validate_profiles(value)
    if key == 'personal_quota_schedule':
        from .broker.personal_quota import schedule_check
        return schedule_check(value)
    try:
        json.dumps(value)
    except (TypeError, ValueError) as error:
        return f"not JSON ({error})"
    return ''


def _on_off(title, built=True):
    return Group('On / off', f"Whether the SIP trader takes new trades through {title}. Every broker that is on trades "
                             "in parallel with the others, each with its own trading profile.", (
        Setting('enabled', f'{title} is on', 'bool',
                help=(f"On: the {title} traders (paper and live, each by its own profile and trader manager) open new "
                      f"trades. Off: no new entries through {title}; what it holds keeps its exits, and the flatten "
                      "and kill still run.") if built else
                     (f"{title} is a framework in the API stack, not built yet: it can't be turned on until its broker "
                      "code is written (broker/apis/framework.py says how)."),
                impact="Off works like a kill switch that only this broker has, cleared here instead of by unkill.",
                caution="" if built else "Not built yet: saving it on is refused."),
    ))


API_GROUPS = {
    'webull': (
        _on_off('WeBull'),
        Group('Rate limits',
              "Webull allows 2 balance, positions, open order and order detail calls in any 2 seconds per app key, "
              "and fewer quote calls in the sandbox than in production. The trader waits its turn for each endpoint.", (
                  Setting('rate_limit_share', 'Share of the limits used', 'float', min=0.25, max=1.0,
                          help="The share of Webull's published per-endpoint limits the trader lets itself use "
                               "(1 = all of it). The same app key is shared by every trader run of the account.",
                          impact="Lower: fewer HTTP 429 (too many requests) answers, but a cycle with many working "
                                 "orders takes longer. Higher than 1 is not allowed: Webull would refuse the calls."),
              )),
        Group('HTTP 429 retries',
              "A read (balance, positions, orders, quotes) that Webull answers with 429 is tried again; an order "
              "(place, replace, cancel) never is.", (
                  Setting('retry_sec', 'First retry after', 'float', unit='s', min=0.5, max=30,
                          help="The wait before the first retry (unless Webull sends Retry-After).",
                          impact="Longer: fewer repeat 429s, slower recovery. The next retries double it, with jitter."),
                  Setting('backoff_max_sec', 'Longest wait', 'float', unit='s', min=1, max=120,
                          help="The cap on the doubling wait between retries.",
                          impact="Longer: rides out a long rate-limit window, but can hold a cycle up."),
                  Setting('retries_flatten', 'Retries: flatten', 'int', min=0, max=8,
                          help="429 retries of a read during the 15:55 / 19:50 flatten.",
                          impact="More: the flatten tries harder to see positions before it sells.",
                          caution="The flatten must finish: keep it at least as high as the cycle's."),
                  Setting('retries_cycle', 'Retries: cycle', 'int', min=0, max=8,
                          help="429 retries of a read in the 5 minute cycle.",
                          impact="More: fewer cycles that end early on a 429; a cycle can take longer."),
                  Setting('retries_manual', 'Retries: manual trades', 'int', min=0, max=8,
                          help="429 retries of a read while working manual tickets.",
                          impact="More: manual tickets wait longer instead of failing."),
                  Setting('retries_fast', 'Retries: fast pass', 'int', min=0, max=8,
                          help="429 retries of a read in the 30 s fast pass.",
                          impact="More: the fast pass holds the lock longer; the next pass is only 30 s away."),
              )),
        Group('Caching',
              "Answers reused within one trader run, so a cycle does not ask for the same thing again.", (
                  Setting('cache_sec', 'Balance and positions', 'float', unit='s', min=0, max=120,
                          help="How long a run reuses the balance and positions (dropped at once after a fill or an "
                               "order change).",
                          impact="Shorter: more calls (and 429s), fresher numbers. 0 asks every time."),
                  Setting('open_orders_cache_sec', 'Open order list', 'float', unit='s', min=0, max=10,
                          help="How long a run reuses the open order list (dropped after any order change).",
                          impact="Longer: fewer calls, but a sync that waits for fills sees them later."),
              )),
        Group('Quotes',
              "Live prices for the 30 s fast pass.", (
                  Setting('use_quotes', 'Use Webull quotes', 'bool',
                          help="Webull quote snapshots (extended hours included) for the fast pass. Live needs the "
                               "OpenAPI stock quotes subscription; without it the trader uses Yahoo bars either way.",
                          impact="Off: the fast pass always uses Yahoo bars (a little older prices, no Webull quote calls)."),
              )),
        Group('Order book (shadow)',
              "Book reads for the trade setting book_narrative (paper only), NON-DISPLAY: the Webull book is kept in "
              "memory only; no price, size or level is written or shown. They never refuse an entry or change an "
              "order.", (
                  Setting('depth_shadow', 'Allow book reads; tape fields', 'bool',
                          help="Allows the order book reads the trade setting book_narrative asks for (kept in memory "
                               "only), and puts the tape fields from Alpaca SIP trades (our data) on the entry line. "
                               "Skipped whenever the rate limits have no room; never waits.",
                          impact="Off: no depth, tick or tape calls; book_narrative buckets are all 'unknown'."),
                  Setting('depth_levels', 'Book levels asked for', 'int', min=1, max=50,
                          help="Levels a side asked for. Without Level 2 Webull refuses more than 1; the trader then "
                               "asks for 1 for 30 minutes and tries again, so the levels appear by themselves once "
                               "TotalView is on.",
                          impact="More: a deeper book for the wall fields (one call either way)."),
              )),
    ),
}
API_TITLES = {'webull': 'WeBull', 'alpaca': 'Alpaca', 'ibkr': 'Interactive Brokers', 'tradier': 'Tradier',
              'schwab': 'Schwab', 'tradestation': 'TradeStation', 'public': 'Public.com',
              'etrade': 'E*TRADE'}   # as personal names them: the tab is "SIP trader WeBull API"
for _name in ('alpaca', 'ibkr', 'tradier', 'public', 'etrade'):     # the frameworks (broker/apis/framework.py)
    API_GROUPS[_name] = (_on_off(API_TITLES[_name], built=False),)


def _oauth_rest_groups(title, note):
    """The OAuth REST brokers (broker/apis/schwab.py, tradestation.py; PROD broker_schwab.h, broker_tradestation.h):
    the same keys as PROD's api_settings.json Options."""
    return (
        _on_off(title),
        Group('Connection', f"{title} over its REST API with OAuth tokens (automate/osa_broker_login.sh). {note}", (
            Setting('timeout_sec', 'Request timeout', 'float', unit='s', min=2, max=60,
                    help=f"How long one {title} HTTP request may take.",
                    impact="Longer: fewer timeouts on a slow day; a stuck call holds the run longer."),
            Setting('retries', 'Read retries', 'int', min=0, max=6,
                    help="Retries of a read after HTTP 429, a 5xx or a network error (orders are never retried).",
                    impact="More: fewer runs that end early on a busy server; a run can take longer."),
            Setting('retry_sec', 'First retry after', 'float', unit='s', min=0.5, max=30,
                    help=f"The wait before the first retry (unless {title} sends Retry-After); each retry doubles it, "
                         "60 s at most.",
                    impact="Longer: fewer repeat 429s, slower recovery."),
            Setting('cache_sec', 'Account reuse', 'float', unit='s', min=0, max=120,
                    help="How long a run reuses the account, balances and positions (dropped after an order change).",
                    impact="Shorter: more calls, fresher numbers. 0 asks every time."),
            Setting('use_quotes', f'{title} quotes', 'bool',
                    help=f"The fast pass's fresh prices from {title}'s quotes.",
                    impact="Off: the fast pass uses bars."),
        )),
    )


API_GROUPS['schwab'] = _oauth_rest_groups('Schwab', "Live only and read-only: Schwab has no paper account, and orders "
                                                    "are refused until the owner's go.")
API_GROUPS['tradestation'] = _oauth_rest_groups('TradeStation', "Paper is TradeStation's simulator (orders allowed); "
                                                                "live is read-only until the owner's go.")


# ------------------------------------------------------------------------------------------------
# The news stack (python/osa_news): the closed-market queue in the news manager's
# ~/osa_data/etc/osa_news_manager/config.json (was var/), the hot list in ~/osa_data/news/hot/settings.json
# (both read by the news manager at start and on reload)
# ------------------------------------------------------------------------------------------------
TECH_CHECKS = ('vwap', 'hold', 'rvol', 'higher_lows', 'extension', 'rsi', 'trend')     # techcheck.CHECKS
NEWS_RATINGS = ('explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped')

NEWS_QUEUE_GROUPS = (
    Group('The closed-market queue',
          "Hot news read while the market is closed (20:00-04:00, weekends, holidays) waits on the hot list. On the "
          "next trading day the news manager checks each item again and makes the ones still hot fresh from the "
          "4:00 open, so SIP's pre-market runs and the traders act on them (osa_news hot.requeue). "
          "cpp/bin/osa_news --queued shows the queue.", (
              Setting('queue_enabled', 'Queue on', 'bool',
                      help="On: closed-market hot items count as fresh news from the next trading day's 4:00 open, "
                           "after a fresh instant check.",
                      impact="Off: weekend and overnight news is only as fresh as its publication time, so by 4:00 it "
                             "is usually too old for SIP's hot picks and the news gate (the night session still sees "
                             "the last hour's news).",
                      caution="Off drops the weekend's news from Monday's pre-market lists."),
              Setting('queue_days', 'Queue look-back', 'int', unit='days', min=1, max=14,
                      help="Hot items read while the market was closed this many days back are requeued at the open.",
                      impact="Longer: a long weekend or a holiday week keeps its news; older stories can come back "
                             "as fresh. Shorter: only the last night's or weekend's news."),
              Setting('queue_open_at', 'Recheck starts', 'time',
                      help="When the queue's checks start on a trading day (US Eastern), before the open, so the hot "
                           "list is written before SIP's 4:00:00 run reads it. The items count as fresh from the "
                           "open (Fast window from), not before.",
                      impact="Earlier: more time for the checks (one quote each); the quotes are a little older. At "
                             "or after the open: SIP's first run can miss the queue (a second pass at the open asks "
                             "SIP for a run)."),
              Setting('fast_from', 'Fast window from (the open)', 'time',
                      help="The start of the news manager's fast window on trading days: polls at each API's poll_sec, "
                           "the queue's items are fresh from this time, the runner detector and the trader wakes run.",
                      impact="Later: the queue opens later and pre-market news is polled slower until then.",
                      caution="SIP's pre-market runs start at 4:00: keep it at 04:00."),
              Setting('fast_to', 'Fast window to', 'time',
                      help="The end of the fast window (US Eastern); after it the overnight polling applies.",
                      impact="Earlier: after-hours news is polled slower and no longer wakes the trader."),
              Setting('queue_ratings', 'Ratings that become fresh', 'ratings',
                      help="An item requeued at the open counts as fresh only if its rating after the fresh check is "
                           "one of these; the rest are dropped (they stay on the list, not fresh).",
                      impact="Fewer: only the strongest news reaches Monday's lists and the gate. Adding up_little / "
                             "down_little: weaker stories become hot picks and gate blocks."),
          )),
)

HOT_GROUPS = (
    Group('What is hot',
          "Which news items go on the hot list (news/hot/hot_list.json): SIP's news hot picks, the news gate, the "
          "traders' news book and TAM / FAM read it. Each item gets an instant check (VWAP, volume, RSI...).", (
              Setting('ratings', 'Hot ratings', 'ratings',
                      help="The news ratings that make an item hot.",
                      impact="Adding up_little / down_little: many more hot items (weaker news), more checks and "
                             "wakes. Fewer: only the strongest news."),
              Setting('min_conf', 'Lowest confidence', 'float', min=0, max=1,
                      help="The rating's confidence an item needs (the rule's calibrated confidence when that is on).",
                      impact="Higher: fewer, surer hot items; misses more. Lower: more items, more false alarms."),
              Setting('calibrated_conf', 'Calibrated confidence', 'bool',
                      help="Use each rule's measured confidence (calibrate.py; rules with 20+ measured items) instead "
                           "of its fixed one for the lowest-confidence check.",
                      impact="Off: every rule keeps its fixed confidence."),
              Setting('max_age_min', 'Newest news only', 'int', unit='min', min=1, max=10080,
                      help="An item must be read within this long of its publication to be hot.",
                      impact="Longer: late-found stories (a slow feed, a backfill) can still be hot. Shorter: only "
                             "fresh news."),
              Setting('keep_hours', 'Kept on the list', 'float', unit='h', min=1, max=168,
                      help="How long hot items stay on the list (queued closed-market items stay up to a week).",
                      impact="Longer: a bigger list for TAM / FAM and the window; the 4 h freshness of SIP's picks "
                             "does not change."),
              Setting('min_price', 'Lowest price', 'float', unit='$', min=0, max=1000,
                      help="Stocks under this price are not hot (the trader's news_min_price decides what it buys).",
                      impact="Higher: no sub-dollar runners on the list."),
              Setting('min_avg_volume', 'Lowest average volume', 'float', unit='shares', min=0,
                      help="Stocks trading less than this a day on average are not hot.",
                      impact="Lower: thin small caps can be hot (big moves, hard fills). Higher: liquid names only."),
          )),
)


# choice settings that were bools: an old file's false / true still checks (and means the choice given here)
BOOL_CHOICES = {'list_runner_pre_vwap': {False: 'off', True: 'on'}}


def choice_value(key: str, value):
    """A choice setting's value, an old bool mapped by BOOL_CHOICES (others unchanged)."""
    if isinstance(value, bool) and key in BOOL_CHOICES:
        return BOOL_CHOICES[key][value]
    return value


def all_settings(groups) -> dict:
    return {s.key: s for g in groups for s in g.settings}


TRADER = all_settings(TRADER_GROUPS)
MANAGER = all_settings(MANAGER_GROUPS)
NEWS_QUEUE = all_settings(NEWS_QUEUE_GROUPS)
HOT = all_settings(HOT_GROUPS)


def to_json() -> dict:
    """Every settings page as data (osa_sip_settings.py catalog): its file, groups and settings, for other settings
    windows (the C++ one) to build their pages from."""
    import dataclasses

    def groups(gs):
        return [{'name': g.name, 'about': g.about, 'settings': [dataclasses.asdict(s) for s in g.settings]}
                for g in gs]
    pages = {
        'trader': {'title': 'SIP trader', 'file': '$OSA_DATA/trading/trade_settings.json (or trade_settings_<mode>.json)',
                   'groups': groups(TRADER_GROUPS)},
        'manager': {'title': 'SIP process manager', 'file': '$OSAetc/osa_sip_manager/config.json',
                    'groups': groups(MANAGER_GROUPS)},
        'news-queue': {'title': 'News queue', 'file': '$OSAetc/osa_news_manager/config.json',
                       'reload': 'automate/osa_news_manager.sh reload', 'groups': groups(NEWS_QUEUE_GROUPS)},
        'news-hot': {'title': 'News hot list', 'file': '$OSA_DATA/news/hot/settings.json',
                     'reload': 'automate/osa_news_manager.sh reload', 'groups': groups(HOT_GROUPS)},
    }
    for api, gs in API_GROUPS.items():
        pages[f'api-{api}'] = {'title': f"{API_TITLES.get(api, api)} API",
                               'file': f'$OSA_DATA/trading/{api}/api_settings.json', 'groups': groups(gs)}
    return {'version': 1, 'kinds': {'ratings': list(NEWS_RATINGS), 'sessions': ['pre', 'regular', 'post'],
                                    'checks': list(TECH_CHECKS)},
            'pages': pages}
