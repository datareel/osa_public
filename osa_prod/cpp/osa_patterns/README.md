# osa_patterns: the pattern database's nightly collect in C++

`cpp/bin/osa_patterns_collect` is the production version of osa_public's `osa_patterns.py collect`
(python/osa_sip/osa_sip/patterns: collect.py, bars.py, outcome.py, store.py and finviz.py). The Python stays the
development version and the reference.

    osa_patterns_collect --from YYYY-MM-DD [--to YYYY-MM-DD] [--tickers A,B] [--only-tickers] [--finviz]
                         [--no-baseline] [--refresh] [--now "YYYY-MM-DD HH:MM"] [--finviz-dir DIR]

The cron wrapper is `automate/osa_patterns.sh`: 20:25 on weekdays, today with `--finviz`. It checks the data flags
first (a primary download, writes `patterns/`).

## What it does for each weekday

1. **The day's tickers.** It reads every archived SIP list (`sip_daytrade_top10*`) and gainers scan (`*gainers*`,
   `*scan*`, and the `sip_candidates_*` gainer rows) stamped with the day, from
   `screeners/sip/reports/archive{/history,}`. The tickers keep the order in which they are found there.
2. **The 1 minute candles.** The cache `patterns/candles/<day>/<SYM>_1m.csv.gz` is read first. Otherwise the
   program downloads Alpaca SIP raw bars from 20:00 the evening before to 20:00 on the day. The backups are
   Alpaca's adjusted bars of the day and then Yahoo through `python/osa_yahoo` (`yahoo_child day`). A finished day
   is cached.
3. **Daily bars.** Alpaca bars go back 400 days (split and dividend adjusted). Yahoo (`yahoo_child hold_history`)
   is the backup for the symbols Alpaca does not answer.
4. **Session candles.** One candle is written per session: overnight, pre, regular, post and day.
5. **Detections.** The detectors run on 1m, 5m and 1d bars. They are `cpp/osa_trader/patterns.h`, the trader's own
   detectors, which also run daily frames for this collect.
6. **Labels.** Each detection whose horizon is over gets a label: +3/5/7% before -3/5/10%, MFE, MAE, returns
   and the minutes to each target.
7. **The baseline.** Every 5th one-minute bar and every 5 minute bar gets a baseline label, both ways.
8. **Finviz (optional).** With `--finviz`, it reads the Finviz Elite daily candlestick and chart-pattern screens
   for the day's tickers.

Keys are written once (`append_unique` under an flock), so a day can be collected again.

## Output

The output goes under `$OSA_PATTERNS_DIR` or `$OSA_DATA/patterns`:

- `{detections,outcomes,candles}/<day>.jsonl` (`json.dumps(sort_keys=True)`)
- `baseline/<day>.jsonl.gz`
- the minute cache CSVs (`%.6g`, as pandas writes them)

## Parity

The gate is `automate/tests/run_osa_patterns_collect_tests.sh [DAY] [WORK] [--fresh]`. With no DAY it runs the
recorded day in automate/tests/patterns_collect (made-up tickers; the daily bars come from its daily.json through
OSA_PATTERN_DAILY_FILE, read by both sides in place of Alpaca / Yahoo), so it needs no keys or network and gives the
same answer every day. With a DAY it runs that day of the live archive, which must be a weekday with cached candles.
Both sides run on a frozen copy of the day's lists. The comparison is byte for byte for detections, outcomes, candles, the baseline and, with
`--fresh`, the downloaded minute CSVs. The Finviz screens are compared on fixture CSVs.

On 11/18 (379 tickers, 192,804 detections, 191,793 outcomes, 134,410 baseline rows), every file was equal. The
fresh download was equal too, including all 379 cache CSVs. The C++ took 20-26 s and the Python took 285-581 s.

## Not here

- **The operator commands** are `cpp/bin/osa_patterns_tool` (`osa_patterns.sh catalog | show | signal`, the C++
  twin of `osa_patterns.py catalog | show | signal`): `catalog` writes the definitions (`catalog.jsonl`, kind 20,
  from `pattern_defs.h`, recorded from the Python catalog and checked against the detectors' `patterns_catalog.h`;
  the collect warns if the file lacks one), `show` lists a day's detections, `signal` prints pattern_signal,
  candle_checks and pattern_checks on the cached 1 minute candles (the Python fetched a day not cached yet; the C++
  reads only the cache). `automate/tests/run_osa_patterns_tool_tests.sh`: 13 cases on a synthetic root equal to
  the Python's (the internal book references blanked).
- **The study** is `cpp/bin/osa_pattern_study` (`osa_patterns.sh study --fit A:B --test C:D`, 20:55). It writes `patterns/edges.json`, `edge_patterns.json` and `var/osa_pattern_studies/study_<stamp>/`. On 11/12-11/13 fit and 11/16-11/18 test, edges.json, edge_patterns.json and the CSV were byte-equal with the Python (the `generated` time aside); the HTML is the same table, not byte-equal. It took 38 s in C++ and 4 m 48 s in Python.
