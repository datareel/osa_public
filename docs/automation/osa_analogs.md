# OSA setup analogs (prototype)

design rule 2026-11-10: setup analogs are the first use of vector search ("Yes to all 3"; "start the python
prototype"). The question: **for the setup on the chart right now, what happened after the past setups that
looked most like it?** The trader's open problem, chasing extended runners, is that question.

This is the Python development version. The production search will be the DataReel 7.4 / 6.4 vector index
(HNSW, journaled, replicated by gxrepl). This prototype uses an exact brute force search, and its answers are the
reference the index's recall gets checked against. Nothing here is called by a trade path, nothing is in cron,
and it needs no keys and fetches no data.

Code: python/osa_sip/osa_sip/analogs/ (vector.py, corpus.py, search.py, study.py, `analogs_for()` in
`__init__.py`), the CLI python/osa_sip/osa_analogs.py, the wrapper automate/osa_analogs.sh, tests
python/osa_sip/tests/test_analogs.py.

## The setup vector (vector.py, VERSION 2, 79 numbers)

Made at the close of one 1 minute bar from our own candles (the pattern database's
`patterns/candles/<day>/<SYM>_1m.csv.gz`) and `patterns.context.frame_context`. No AI model; nothing reads a
later bar (a test changes every later bar and checks the vector is the same).

| block | numbers | what |
|---|---|---|
| shape | 30 | the last 30 one-minute returns in ATR units |
| volume | 30 | the last 30 bars' volume against the median bar of the day so far (log) |
| path | 5 | the move over the last 5 / 15 / 30 / 60 / 120 bars in ATR units (random-walk scaled) |
| context | 14 | VWAP distance, distance to high / low of day (ATRs), RSI, relative volume, day change and gap against the prior close, EMA trend, time of day (sine, cosine), position in the day's range, and flags for a missing prior close, RSI or RVol |

A missing value is 0 in its slot plus 1 in its flag, so it never looks like a real 0 (the 11/09 workstation
measurements found the learning database stores missing values as 0: RSI 31%, SPY vs VWAP 33%).

Each block is scaled by weight / sqrt(length) (SPEC['blocks']), so a long block doesn't swamp a short one.
Vectors exist from 4:00 to 20:00 once the day has 10 bars. Change the vector, bump VERSION, and `build --refresh`.

## The corpus (corpus.py)

Every 5th 1 minute bar (4:00-20:00) of every ticker-day in the candles folder, the same bars the patterns study
uses as its baseline. Each row has the vector and its long-side outcome from `patterns.outcome.label`: the nine
target / stop pairs (+3/5/7% before -3/5/10%, judged to 20:00), the return after 5 / 15 / 30 / 60 minutes and at
20:00, and the most for (MFE) and against (MAE). One file a day: `$OSA_DATA/var/osa_analogs/corpus/<day>.npz`
(OSA_ANALOGS_DIR overrides). Only complete days are written. A row is about 0.1 KB, so 300 tickers a day is about
6 MB a day.

The prior close comes from the previous day's kind 23 regular-session candle.

## The search (search.py)

Exact squared-Euclidean nearest neighbors, in chunks (at most about 128 MB of distances at a time). Rules:
the same session phase only (pre / regular / post), days strictly before the query's day (walk forward, no
same-day neighbors), and never the same ticker. Measured here on 4 cores: one query against 1,000,000 rows takes
about 76 ms, and batches run at about 4 ms a query. That's fine for a shadow and for the study; the HNSW index
would make a single query about 1 ms.

## The study (study.py)

    osa_analogs.sh build --from 2026-10-19 --to 2026-11-09
    osa_analogs.sh study --fit 2026-10-19 --test 2026-10-29 --to 2026-11-09

For every test day, up to 2000 of that day's rows are the queries, searched against all earlier days. The
neighbors' average result (default pair t5_s3: +5% before -3%) is the prediction, and the query's own label is
the truth. Three variants run on the same queries:

- **full**: the whole vector.
- **context**: the context block only. This is what a plain feature model would see, so the gap between context
  and full is what the chart shape adds.
- **random**: k random earlier rows of the same phase. This is the control, and it must show nothing.

Per phase it reports the rank correlation of predicted against realized expectancy, the AUC of the predicted win
rate (wins against losses), the realized expectancy by predicted quintile, the top-minus-bottom spread, and for
extended setups (VWAP distance >= 3 ATRs) how well the predicted fade rate (3% stop before 3% target) separates
the ones that faded. "all" is the query-weighted mean of the phases, not a pool of the queries: pooling would
reward knowing each phase's base rate, which even the random control does.

Output: `$OSA_DATA/var/osa_analogs/study_<stamp>/` report.md, summary.json, quintiles.csv, predictions.csv.gz.

**Reading it:** AUC 0.5 and correlation 0 mean no skill. An edge worth a shadow would be, in the regular session,
full AUC clearly above both random and context (say 0.55+, on more than a thousand decided queries), a positive
top-minus-bottom spread on the test days, and extended setups whose predicted-high-fade half really fades more.

## One bar (analogs_for)

    osa_analogs.sh query --ticker AMTX --day 2026-11-09 --at 09:45

`analogs_for(df, i, day, ticker)` returns Analog_N, Analog_Win / Loss / Fade / EV / Ret15 / MAE, Analog_Phase,
Analog_Dist from the last 60 days of corpus.

## The trader shadow (OSA_ANALOGS_SHADOW=on, off by default)

With OSA_ANALOGS_SHADOW=on in the trader's environment, every entry line's `shadow` block also carries
analog_n, analog_win, analog_fade, analog_ev, analog_mae and analog_dist: how the 50 past setups most like this
entry's last closed bar ended (the last 20 corpus days, an even sample of at most 300,000 rows, about 100 MB,
loaded once a process). Shadow only, like the fuel and depth fields: it never refuses, sizes or changes an
order, and any failure gives None fields. That's the "34 of 50 analogs faded" record to compare with each real
entry's result before analogs are allowed to decide anything.

The C++ trader (osa_prod cpp/osa_analogs/analogs.h shadow_fields, cpp/osa_trader/trader_enter.inc analogs_shadow)
writes the same fields from the same corpus files; python/osa_sip/tests/test_trader_analogs_cpp.py checks them
against this code (scratch corpus, and the node's real bar cache and corpus read only).

## Not done yet

- A forecast cone head: waits for the study's result.
- The C++ version on the DataReel 7.4 / 6.4 vector index; this code stays as the dev version.
- Text vectors for news (local model, approved 11/10): a separate step.
- Daily-bar context (extension against ADR, daily trend) isn't in the vector yet; the candles folder has
  intraday bars only.
