# Technical entry checks

The day rules cores (`sip_rules`) can hold a long row's new buy until the stock's charts agree. Each minute, before a
new buy, the core runs the checks it has on for every stock on its list. When a check fails, the row waits and is
tried again the next minute. A buy order that is already working is kept. Every check is off as shipped, and a core
with them off trades exactly as before.

Python twin: not in the twin yet (the engine only).

Code: `cpp/src/cores/tech_checks.{h,cpp}` (the maths, the readings, the named checks, the choices),
`cpp/src/settings/tech_names.{h,cpp}` (the check names and the history file's path),
`cpp/src/data/market/market_tech.{h,cpp}` (the history file). Tests: `cpp/tests/test_tech_checks.cpp`.

## The charts

Five timeframes, each built from the stock's history before the day followed by the day's own 1-minute bars so far:

| Timeframe | Bars | At most |
|---|---|---|
| `1m` | the 1-minute bars of the day before (04:00-20:00 ET) and of today | 260 |
| `5m`, `15m` | clock buckets from 04:00 ET, extended hours included, continuous across days | 300 |
| `4h` | the hours 04-08, 08-12, 12-16 and 16-20 ET (the history from hourly bars) | 300 |
| `1d` | the regular sessions' daily bars; from 09:30 ET today's forming bar | 300 |

The forming bar counts, with the last 1-minute close as its close. Before 09:30 the daily chart has only finished
days, and the last price is compared with them. The price is the last trade, else the last close. All bars are on the
day's split-adjusted scale.

## The history file

The job `market_tech_bars` (`osa_services market tech-bars --live`, off as shipped) fetches the history once per stock
and day, when a stock first shows up on a list of the day (a SIP list of any core, or the hourly volume picks). The
bars come from the market data provider's bars API (split adjusted), through the shared rate limiter of the hourly
jobs, about 5 requests per 50 stocks. It writes

    $OSA_PROD_DATA/market/tech_bars/<YYYY-MM-DD>/<SYM>.json   (schema tech_bars/1)

holding the 1-minute bars of the day before, the 5-minute bars of the 10 days before, the 15-minute bars of 25 days,
the hourly bars of 120 days and about 300 daily bars. Five days are kept. Nothing is asked again during the day: the
day's bars are the trader's own 1-minute bars.

The manager reads a stock's file the first time a core with the checks on has the stock; when the file is not there
yet, it looks again every 10 minutes. The bars it gave go into the day's `inputs.jsonl` (`"tech"`), so a restart or a
replay sees the same history. A core with the checks off reads nothing and records nothing.

A stock with no history file is not refused for that: whatever cannot be known without the file passes. With the
file, a value that is not known yet (too few bars) waits.

## The seven readings

For each timeframe, seven readings, each up or not:

| Reading | Up when | Bars needed |
|---|---|---|
| `sma50` | price > SMA 50 | 50 |
| `sma200` | price > SMA 200 | 200 |
| `ema9` | price > EMA 9 | 18 |
| `ema20` | price > EMA 20 | 40 |
| `macd` | MACD (12, 26, 9) line > its signal | 34 |
| `rsi50` | RSI 14 (Wilder) > 50 | 15 |
| `sar` | Parabolic SAR (0.02 step, 0.2 max) under the price | 10 |

A reading with too few bars is not known and is left out. A timeframe is **up** when 4 or more readings are known and
more than half of the known ones are up. The EMAs, MACD and RSI are the hold plans' own.

## Choices

`tech_entry_choice`:

| Value | A buy needs |
|---|---|
| 0, 1 | nothing (off) |
| 2 | the daily and 4-hour charts up |
| 3 | the 5- and 15-minute charts up |
| 4 | all five charts up |
| 5 | the momentum entry: the price over the session's VWAP, over the EMA 9 of the finished 5-minute bars and over the day's earlier high, and the last finished 5-minute bar's volume at least `tech_vol_mult` (2) times the mean of the 12 before it |

`tech_entry_news` true: the row also needs strong good news, a hot news rating of `explode` or `up_lot`, read from the
list's internal twin (only by a core with this setting on). The SIP run marks a row with the strongest hot news item
whose newest time (published, or seen again) is at most `news_hot_max_age_min` (240) minutes old when the list is
made; the check also needs that time to be at most `tech_entry_news_max_age_hours` (4; 0: no limit) old at the minute
of the check. A rating with no time passes on the rating alone.

## Named checks

`tech_checks` is a list of names. Every one must pass, and one that is not known waits. `<tf>` is one of
`1m 5m 15m 4h 1d`.

| Name | Passes when |
|---|---|
| `<reading>:<tf>` | that one reading is up (`sma50:1d`, `sar:5m`, ...) |
| `up:<tf>` | the timeframe is up |
| `ma_above:<sma\|ema>:<tf>:<len>` | the price is over the average |
| `ma_cross:<sma\|ema>:<tf>:<short>:<long>` | the short average is over the long one |
| `rsi_range:<tf>` | `tech_rsi_min` <= RSI 14 <= `tech_rsi_max` |
| `macd_breakout:<tf>` | the MACD line crossed over its signal within the last `tech_breakout_bars` (3) bars, the forming one counted, and is still over it |
| `macd_breakout_ema:<tf>` | the same, and EMA 9 > EMA 20 on that chart (the 9 / 20 EMA filter against false MACD breakouts) |
| `stochrsi_k_over_d:<tf>` | Stochastic RSI %K >= %D (no overbought limit) |
| `vwap_n_above:<tf>:<n>` | the price >= the VWAP of the last n bars |
| `any:<check>\|<check>...` | one of the checks passes; not known when none passes and one is not known |
| `chart_1m_setup` | on the 1-minute chart: MACD over its signal, EMA 9 > EMA 20, the SAR under the price, the price >= the VWAP of the last `tech_vwap_bars` (14) bars, and %K >= %D |

The rolling VWAP uses the typical price (high + low + close) / 3, weighted by volume. The Stochastic RSI is RSI
`tech_stochrsi_rsi` (14), stochastic over `tech_stochrsi_stoch` (14) values, %K the mean of `tech_stochrsi_k` (3), %D
the mean of `tech_stochrsi_d` (3) %K values. ADX is not a condition. A new check is one entry in `tech_names.cpp` (its
name) and one in `tech_checks.cpp` `check()`, with a test.

## The buy price

`entry_price_mode`: `plan` (the plan's dip price, as before) or `last` (the last price plus `entry_last_pad_pct`,
0.1 %). A `last` price that would not be over the stop keeps the plan's price. It is set before `stop_tiers`, so the
stop tier is taken from the buy actually placed.

## Settings

All are core settings ([Configuration](configuration.md)): `tech_entry_choice`, `tech_entry_news`,
`tech_entry_news_max_age_hours` (4), `tech_checks`, `tech_macd_fast` / `_slow` / `_signal` (12, 26, 9),
`tech_breakout_bars` (3), `tech_sar_step` / `_max` (0.02, 0.2), `tech_vwap_bars` (14), `tech_stochrsi_rsi` /
`_stoch` / `_k` / `_d` (14, 14, 3, 3), `tech_rsi_min` / `_max` (0, 100), `tech_vol_mult` (2), `entry_price_mode`
(plan), `entry_last_pad_pct` (0.1).
