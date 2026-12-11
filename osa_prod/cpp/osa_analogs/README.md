# osa_analogs: the setup analogs in C++

"The past setups most like this one, and how they ended", from the pattern database's own 1 minute candles.
`cpp/bin/osa_analogs` is the production version of osa_public's `python/osa_sip/osa_analogs.py` and its package
`python/osa_sip/osa_sip/analogs/` (vector.py, corpus.py, search.py, study.py, `analogs_for()`); the Python stays the
development version and the reference (docs/automation/osa_analogs.md in osa_public). It is a study and query tool:
nothing here is called by a trade path, and nothing is in cron.

| | |
|---|---|
| Status | being built (the tool is ported and parity tested; no cron line; the trader's shadow reads it, OSA_ANALOGS_SHADOW=on, off by default) |
| Language | C++ |
| Builds | `osa_analogs` -> cpp/bin/osa_analogs |
| Runs from | by hand, `automate/osa_analogs.sh` |
| Reads | `$OSA_PATTERNS_DIR`, else `$OSA_DATA/patterns`: `candles/<day>/<SYM>_1m.csv.gz`, `candles/<day>.jsonl` (the kind 23 regular-session closes) |
| Writes | `$OSA_ANALOGS_DIR`, else `$OSA_DATA/var/osa_analogs`: `corpus/<day>.npz`, `study_<stamp>/` |
| Development version | osa_public python/osa_sip/osa_analogs.py, python/osa_sip/osa_sip/analogs/ |

    osa_analogs build --from 2026-10-19 [--to 2026-11-09] [--every 5] [--refresh]
    osa_analogs study --fit 2026-10-19 --test 2026-10-29 [--to 2026-11-09] [--k 50] [--pair t5_s3]
                      [--per-day 2000] [--ext-atr 3] [--seed 7] [--min-history 5000]
    osa_analogs query --ticker AMTX --day 2026-11-09 --at 09:45 [--k 50] [--pair t5_s3]
    osa_analogs status
    osa_analogs dump FILE.npz          # every array of a corpus file as text (tests)
    osa_analogs rng-check              # numpy default_rng / choice draws (tests)

The commands, options, messages, exit codes and files are the Python's. `study` also takes `--out DIR` (the
Python always writes `study_<stamp>`). Exit 0 done, 1 nothing to do or no data, 2 bad options.

## Files

| File | What it is for |
|---|---|
| osa_analogs.cpp | the program: build, study, query, status, and the dump / rng-check test commands |
| analogs.h | the setup vector (VERSION 2, 79 numbers), the corpus rows and files, the exact nearest neighbor search, the neighbor summary, and the trader's shadow (history with its default_rng(11) sample, analogs_for, shadow_fields) |
| npz.h | numpy .npy / .npz read and write without Python (np.savez_compressed / np.load files) |
| np_random.h | numpy's default_rng(seed) (SeedSequence -> PCG64) and Generator.choice(replace=False), draw for draw |

## The setup vector (analogs.h, vector.py)

Made at the close of one 1 minute bar from the candles and `frame_context` (cpp/osa_trader/patterns.h, the trader's
pattern context): 30 one-minute returns in ATR units, 30 volumes against the day's median bar (log), the move over
5 / 15 / 30 / 60 / 120 bars, and 14 context numbers (VWAP, high / low of day, RSI, RVol, day change, gap, trend, time
of day, range position and three missing-value flags). Each block is scaled by weight / sqrt(length). Vectors exist
from 4:00 to 20:00 once the day has 10 bars. A change to the vector bumps VERSION in both the Python and here.

## The corpus, search and study

- **Corpus**: every 5th bar of every ticker-day with its long outcome (`outcome.label`: the nine target / stop
  pairs, returns after 5 / 15 / 30 / 60 minutes and at 20:00, MFE, MAE). One `.npz` a day with the arrays version,
  X, labels, rets, phase, minute, ext and ticker; only complete days (after 20:00 ET) are written, through a
  `.tmp.npz` and a rename. numpy reads the C++ files and the C++ reads numpy's.
- **Search**: exact squared Euclidean distances in float32 (qn + nr - 2 q.x, as numpy), the same session phase,
  earlier days only, never the same ticker. One query is a loop over the rows (no BLAS); a full study on a month of
  corpus is minutes on one core.
- **Study**: the walk-forward study (full, context, random variants), with numpy's own random draws for the
  per-day query sample and the random control, and pandas' rank / qcut / groupby means, so its summary.json,
  quintiles.csv, report.md and predictions.csv.gz are the Python's.

## Build and test

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    make -C cpp/build osa_analogs
    automate/tests/run_osa_analogs_tests.sh            # recorded DEV outputs; --dev also runs the Python live

## Notes

- Parity (automate/tests/run_osa_analogs_tests.sh): every output is byte-equal to the Python's except the corpus
  vectors, where numpy's SIMD log / log1p and glibc's can differ in the last bit: on the test data 1 float32 value
  in about 530,000 is one float32 step apart. The study's Spearman numbers use np.corrcoef's BLAS sums in the Python
  and long double sums here; they are rounded to 4 places and equal on the test data, but a value on a rounding
  edge could differ in the 4th place.
- The trader's analog shadow (`OSA_ANALOGS_SHADOW=on`, off by default; cpp/osa_trader/trader_enter.inc
  `analogs_shadow`): analogs.h `shadow_fields` on today's cached 1 minute bars closed by now, from the last 20 corpus
  days, an even sample of at most 300,000 rows with default_rng(11) (`history`), the 60 day window when those 20
  days have no corpus (as the Python's `index or history(...)`). The indexes stay in memory per window until a
  corpus file changes. Shadow only: it never refuses or changes an order. Parity: osa_public
  python/osa_sip/tests/test_trader_analogs_cpp.py (cpp/bin/osa_trader_rules `analogs.*`, `trader.analogs_shadow`).
