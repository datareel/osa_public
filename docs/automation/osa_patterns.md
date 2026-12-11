# OSA patterns: the pattern database, its study and the trader interface

personal, 2026-11-02: "start tracking chart candle stick patterns", "Classic ABCD reversals", "There are many patterns",
"Need a candlestick pattern database added", "That is where we will get our patterns from and learning algorithm
input data", "if insufficient technical data is the issue fall back to the candle sticks and we need to be able to
track our own candles as well". Internal only: the pattern definitions are written in our own words; nothing from
the reference books goes to the public sites or the paid downloads (the book summary with page references lives in
the claude_code_docs repo, charting/charting_from_books.md).

## What it is

| Part | Where |
|---|---|
| Catalog: about 140 patterns (50 candlesticks, 20 chart patterns incl. ABCD both ways, 26 day trade setups, 39 Finviz Elite daily screens) | `python/osa_sip/osa_sip/patterns/catalog.py` |
| Candlesticks (one to five bars, vectorized) | `patterns/candles.py` |
| Chart patterns on zigzag pivots (double / triple tops and bottoms, head and shoulders, triangles, wedges, channels, cup and handle, ABCD continuation and AB=CD reversal at D) | `patterns/chart.py` |
| Day trade setups (bull / bear flag and pennant, micro pullback, VWAP reclaim / rejection / bounce, red to green, gap and go / fade, pre-market high and prior day high breaks, HOD / LOD breaks, opening range, volume surge, bottom / top reversal, EMA 9 / 20 pullbacks, EMA 9 loss, support bounce / resistance reject) | `patterns/setups.py` |
| Context at the bar (the learner's features): phase, VWAP distance, EMA trend, RSI, ATR %, relative volume, day change, gap, distance to HOD / LOD | `patterns/context.py` |
| Labels: +3 / 5 / 7% before -3 / 5 / 10% (a bar touching both = stop), MFE / MAE, returns at 5 / 15 / 30 / 60 min, minutes to target, target before the pattern's own stop | `patterns/outcome.py` |
| Our own candles: Alpaca SIP 1 minute bars 20:00 the evening before to 20:00 (overnight included; `OSA_PATTERN_FEED=boats` for the Blue Ocean overnight feed where the plan has it), 5 minute and session candles built from them | `patterns/bars.py` |
| Finviz Elite daily screens (`ta_candlestick_*`, `ta_pattern_*`) as `fv_*` detections | `patterns/finviz.py` |
| Walk-forward study | `patterns/study.py` |
| Trader / planner interface | `patterns/signal.py` |
| CLI and wrapper | `python/osa_sip/osa_patterns.py`, `automate/osa_patterns.sh` |
| DataReel 7 OODB | `cpp/osa_ingest/osa_pattern_ingest.cpp` -> `cpp/bin/osa_pattern_ingest` |
| Tests | `python/osa_sip/tests/test_patterns.py`, `cpp/osa_ingest/test_osa_pattern_ingest.py` |

Nothing here places or changes an order.

## The pattern database

Master copy (append only, each line a unique `key`, written once), `$OSA_DATA/patterns` (`OSA_PATTERNS_DIR` overrides):

    catalog.jsonl                kind 20  pattern definitions (name, family, direction, bars, description)
    detections/<day>.jsonl       kind 21  detections: key, day, ticker, tf (1m | 5m | 1d), time, pattern, pattern_id,
                                          family, direction, source (osa | finviz), price, level, stop, target,
                                          strength 0-1, features {atr_pct, rvol, rsi_14, vwap_dist, trend, day_chg,
                                          gap, from_hod, from_lod, bar_min, phase}, universe (list | gainers | extra)
    outcomes/<day>.jsonl         kind 22  labels of a detection (det_key) + a copy of its features: one learner sample
    candles/<day>.jsonl          kind 23  our session candles (overnight, pre, regular, post, day): OHLCV, trades,
                                          VWAP, range, change, shape
    candles/<day>/<SYM>_1m.csv.gz         our 1 minute candles (the source of every timeframe)
    baseline/<day>.jsonl.gz               labels of every 5th 1 minute bar / every 5 minute bar (not in the OODB)
    edges.json, edge_patterns.json        the study's verdicts and the allowlist the trader reads

The OODB (one writer, `$OSAvar/osa_patterns/`): `patterns.gxd` (64-byte RecordHeader + the raw line), indexes
`by_day`, `by_ticker`, `by_tag` (pattern `p`, timeframe:pattern `f`, family `y`, source `s`, phase `h`), `by_kind`,
`by_id`; `commit.bin`, `patterns.jnl`, `sources.json`. Built like `osa_learn_ingest` (same journal, verify and
rebuild from the JSONL). Its own kinds 20-23 (the realtime DB uses 1-11, the learn DB 10-16).

    osa_pattern_ingest --once | --follow | --rebuild | --stats
    osa_pattern_ingest --query --ticker IOVA --kind detection --from 2026-10-29
    osa_pattern_ingest --query --pattern bull_flag --tf 1m --kind outcome

Build on a live node: `cmake --build cpp/build --target osa_pattern_ingest`. The backup standby sync should exclude
`var/osa_patterns/` (rebuilt there from the JSONL): `55_root_sync_excludes.sh` needs the owner's root.

## The study

    osa_patterns.sh collect --from 2026-10-19 --to 2026-10-30      # tickers = every archived list / gainers file of the day
    osa_patterns.sh study --fit 2026-10-19:2026-10-28 --test 2026-10-29:2026-10-30

Groups are pattern x timeframe x direction x phase (and 'all'). On the fit days each group takes the target/stop
pair with the best expectancy lift over the baseline; it is a candidate when that lift is positive and its win
rate beats the baseline by 3 points with 30+ labels. On the test days the same pair must beat the test baseline in
both win rate and expectancy with 15+ labels: verdict `edge`, else `no_edge` / `too_few` / `not_selected`.
Output: `edges.json`, `edge_patterns.json`, `$OSA_DATA/proc/osa_patterns/study_<stamp>/pattern_study.{csv,html}`.

## The trader interface (`osa_sip.patterns.signal`)

    pattern_checks(ticker, day, at=None, bars=None, tfs=('1m', '5m'), lookback=3, prev_close=None, ...) -> list
        [{name, tf, direction long|short|neutral, score -1..1, stop, target, level, price, time, phase, strength,
          verdict EDGE|NEUTRAL|UNTESTED, edge}]   pure when bars are given, [] on any error, never raises
    candle_checks(bars) -> {vwap, hold, rvol, higher_lows: pass|fail|na, reasons ['candles: ...']}
    pattern_signal(bars, tf, ...) -> {Pattern_Signal, Pattern_Basis, Pattern_Names, Pattern_Edge, Pattern_Enabled}

EDGE scores come from the tested lift; others are the catalog direction at half weight x strength. The go-live
thread wires them into the SIP trader on paper (pattern_mode all | edge | off; design rule 2026-11-02 chose all patterns
for that day's paper trading). Live stays off.

## Cron (proposed, not installed)

    25 20 * * mon,tue,wed,thu,fri ${HOME}/git/open_stock/automate/osa_patterns.sh &> /dev/null    # collect the day + Finviz screens
    40 20 * * mon,tue,wed,thu,fri ${HOME}/git/open_stock/cpp/bin/osa_pattern_ingest --once &> /dev/null

## Book levels (pattern_checks)

`signal.pattern_checks` gives each pattern its entry, stop and target from the day trading books personal bought
(`osa_sip/patterns/book.py`, internal only, never on the public site or in the paid downloads):
`entry` / `entry_rule` (break_high, break_level, close), `stop` / `stop_rule` (bar_low, pattern_low, pattern_stop,
vwap, ema20), `target` / `target_rule` (measured, prior_high, vwap, 2r; a level under entry + 1R falls back to 2R),
`reward_risk`, `book_ref` (book, page, figure; empty when the books don't cover the pattern), `rule_source` (which
levels a figure marks and which come from general practice) and `exit_trigger` (bearish patterns: sell an open long
under the pattern bar's low). The detector's own levels are `pattern_stop` / `pattern_target` (they were `stop` /
`target` before). The references are checked against claude_code_docs charting/charting_from_books.md.

`rule_set` says where the levels come from: `book`, or `general` for the patterns with a tested edge that no book
figure teaches (book.GENERAL: inverted_hammer, bull_harami, volume_surge_up; break of the bar high / bar or
pattern low / 2R, `book_ref` ''). General rows are levelled only with `OSA_PATTERN_GENERAL_RULES=on` (default
off), so a book-only consumer never trades them by accident.
