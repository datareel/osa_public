# SIP plan

The SIP plan is what every SIP core may trade: no plan row, no trade. One run turns a recorded run inputs folder into
the day trade lists, the session lists, the short list, the candidates and the session movers, byte for byte as the
engine writes them.

Production engine: [SIP plan](engine/sip_plan.md)

Code: `python/osa/data/sip/`. Tests: `python/tests/test_sip_plan.py`, `python/tests/test_sip_confidence.py`, `python/tests/test_sip_charts.py`,
`python/tests/test_sip_charts_svg.py`.

## What one run does

```sh
osa_services sip run --inputs DIR [--core NAME] [--data DIR] [--work DIR] [--corrections FILE] [--no-archive]
                  [--charts]
osa_services sip run --latest [--core NAME] ...
osa_services sip compare --expected FILE --got FILE
osa_services sip one-entry --in FILE --out FILE
```

A run reads one run inputs folder: `meta.json` (the run's time, phase, stamp and the core's settings), `universe.csv`
and `gainers.csv` (the screens, with their column types), `bars.jsonl` (daily and 5-minute bars), `inputs.json`
(profile and news facts per symbol), `news_hot.json`, `picks.json`, `bar_sources.json` and `bar_errors.json`.
`--latest` takes the newest folder the stock project's driver recorded, read only, from `OSA_PUBLIC_OSA_DATA`.
`--charts` also draws each pick's charts and the summary timelines as SVG ([SIP charts](sip_charts.md)).

The run has no clock and no network: its time is the one the folder recorded, so the same folder always gives the
same files. The stages:

| Stage | Module | What it does |
|---|---|---|
| select | `select.py` | the universe's best candidates, the top gainers, the news hot list, the run's hot picks |
| score | `analyze.py`, `score.py` | one row per stock from its daily bars and inputs: score, levels, reasons. Flags only, no level changes: `History_Break` (the day of a break of more than 5x between adjacent daily bars) with `ATR_14_After_Break`, and `ATR_Unusable` (an ATR over half the close) |
| lists | `daytrade.py`, `intraday.py`, `tech.py`, `etf.py`, `regress.py`, `lists.py` | the bar pool, the day list and the session list: the day trade score, the plan levels and checks, the technical gate, the gainer, news, pick, ETF and premium spots, the intraday timing |
| files | `outputs.py` | the CSV files, written as pandas writes them by the one CSV writer (`python/osa/core/pandas_csv.py`) |
| short list | `shorts.py` | the short day trade list, for a core whose settings have `short_top` over 0 |

The analysis keeps pandas' rules where they decide a number: `ewm` with its NaN rules, rolling windows with
`min_periods`, the linear quantile, Python's `round()` and its number formats. Every rule constant is a parameter;
the defaults are the engine's.

## Files

Written under the output root: `--data`, else `$OSA_PUBLIC_DATA/staging/osa_data` (a dev core:
`.../cores/<core>`). The stock project's folder is refused as a target.

| File | Read by |
|---|---|
| `screeners/sip/reports/sip_daytrade_top10.csv` | every SIP core (the plan rows) and the trading tools |
| `screeners/sip/reports/sip_daytrade_top10_<pre\|regular\|post>.csv` | the options project, the trading tools |
| `screeners/sip/reports/sip_daytrade_short_top10.csv` and its session files | the short cores |
| `screeners/sip/reports/sip_movers_<phase>.csv` | the trading tools |
| `screeners/sip/reports/sip_candidates.csv` | the trading tools (its "this node runs OSA" and same-run checks) |
| `var/internal/screeners/sip/reports/...` | the full twin of each public CSV, internal columns kept |
| `screeners/sip/reports/archive/<name>_<stamp>.csv` | the archive the validation replays |
| `screeners/sip/gainers/alpaca_gainers.json` and its dated history copy | the options project |
| `all_stocks/osa_sip_last_update.txt` | the website (the time of the last published run, written last) |

The public files drop the internal columns and scrub news words. Every file is written atomically, and all files of
one run within seconds of each other. A run never touches the files of another session.

## Fast gainers

```sh
osa_services sip fast-gainers [--driver DIR] [--out DIR] [--recorded SCAN] [--top N] [--min-move F] [--now UTC]
```

Between full runs, one pass of a gainers scan: a top gainer the last full run did not analyze and that has not woken
a run this session writes `wake.json`. In the twin the scan is a recorded one (`--recorded`); there is no live scan.

## One entry: legacy_columns

Rules cores take one entry per position. The plan files follow that with one setting, `etc/sip_plan.json`:

```json
{"schema": "sip_plan/1", "legacy_columns": true}
```

- `true` (the default): the engine's columns and texts, byte for byte. The parity tests need it.
- `false`: the day and session lists have no `Add_Price`, `Entry_Style` or `Entry_Style_Note` column, the entry
  state "Add zone" reads "Buy window", and the exit rules no longer mention an add or a blended cost. The archive
  copies keep every column in both modes.

`osa_services sip one-entry` rewrites a published list in the one-entry form without running anything again.

## Corrections

The twin's own runs apply no regression corrections: the result says `"corrections": "none"`. `--corrections FILE`
exists only to replay a recorded engine run, so its files can be compared byte for byte. The file is checked on load;
a field of the wrong kind refuses the whole file, and the replay then uses none and says why.

## The run inputs: sip gather

`osa_services sip gather [--run]` assembles a run inputs folder, `<output root>/var/osa_sip_run_cpp/driver/<stamp>/`:

1. **The screens**: the universe from the saved screener tables (never downloaded by the gather), the movers'
   new tickers and the pre-screen; the gainers from the screener chain's saved answers, merged with the gainers scan.
   A partial answer of the paid exports (at least one answered, the universe not empty) is a WARN
   (`screens_partial`, "N of M exports failed"), not a fallback; only every export failing falls back.
2. **The selection**, as `sip run` selects.
3. **The daily bars** of the selected symbols through the quotes chain.
4. **inputs.json**: each symbol's profile fields from the newest profile table and its news fields from the news
   store.
5. **The bar pool**: the intraday bars the lists read.

Then `--run` runs the plan on the folder. In the twin every answer is a saved one: only `--recorded` replays run,
`--now` is required, and `--live` is refused. `--charts` (with `--run`) draws the run's charts as SVG
([SIP charts](sip_charts.md)). While the archive exists (`OSA_PUBLIC_ARCHIVE`), a run
folder is pruned only after `osa_services archive runs` has marked it `.archived`
([Replay archive](replay_archive.md)); unset, the run folder keeps its newest 20 runs.

## Each core's own lists: sip cores

`osa_services sip cores --latest` (job `sip_core_lists`, off) gives every enabled SIP core with an `osa_core` its own
lists from the newest complete production run: one plan run per `osa_core` on that run's inputs folder (read only,
no provider call), with the core's keys from `etc/sip_core_lists.json` laid over the run's settings (each a key of
`etc/sip_gather.json` of the same kind; the records and `model_params` stay production's; a short-side core with no
`short_top` gets 10), into `<output root>/cores/<osa_core>/screeners/sip/reports/`. Once per run; `--inputs DIR` runs
one folder, `--dry-run` writes nothing ([Production engine](engine/sip_plan.md)).

## Not in the twin

| Part | Why |
|---|---|
| the employees and crowdfunding columns | evidence only; the public files never had them |
| the regression fit and its daemons | dropped in the engine too |

## Parity

`python/tests/test_sip_plan.py` runs synthetic run inputs folders (invented tickers, bars and headlines) and compares every
file with what the engine wrote for the same folders: the day, session, short, movers and candidates lists, the
internal twins and the archive copies, byte for byte. It also checks that a run is repeatable, the feeds owner guard,
the corrections file and the session phase.

## Jobs

`sip_plan` (`osa_services sip run --latest`, every 5 minutes, 04:00 to 20:05) and `sip_fast_gainers` are in
`etc/jobs.json`, off.
