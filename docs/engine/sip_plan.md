# SIP plan

The SIP plan producer, `osa_services sip`, turns one run's inputs into the day trade lists every SIP core trades from.
No plan row, no trade. A run has no clock and no network, so the same inputs always give the same files.

Python twin: [SIP plan](../sip_plan.md)

## Commands

    osa_services sip gather [--live] [--run] [--charts] [--no-pool] [--now UTC_SECONDS] [--core NAME]
                         [--settings FILE] [--out DIR] [--recorded DIR]
    osa_services sip run (--inputs DIR | --latest) [--core NAME] [--data DIR] [--work DIR]
                      [--corrections FILE] [--no-archive] [--charts]
    osa_services sip compare --expected FILE --got FILE
    osa_services sip one-entry --in FILE --out FILE
    osa_services sip fast-gainers [--driver DIR] [--out DIR] [--recorded SCAN] [--top N] [--min-move F] [--now UTC_SECONDS]

| Command | What it does |
|---|---|
| `sip gather` | builds one run inputs folder (screens, daily and intraday bars, profiles, news) under the output root; `--run` then runs the plan on it |
| `sip run` | the plan on one inputs folder (`--inputs DIR`, or `--latest`: the newest recorded folder, read only) |
| `sip compare` | two plan CSV files: the same, or the first difference |
| `sip one-entry` | rewrites a list the older program already published in the one-entry form (a website preview); refuses an output under the older program's data root |
| `sip fast-gainers` | one gainers pass between full runs (below) |

## The run inputs folder

A run reads one folder: `meta.json` (the run's time, phase, stamp and the core's settings), `universe.csv` and
`gainers.csv` (the screens, with their `*_dtypes.json`), `bars.jsonl` (daily and 5-minute bars), `inputs.json`
(profile and news facts per symbol), `news_hot.json`, `picks.json`, `bar_sources.json` and `bar_errors.json`.

`sip gather` builds that folder in five steps, under `var/osa_sip_run_cpp/driver/<stamp>/` of the output root (a dev
core: under `cores/<name>/`); the newest 20 folders are kept:

1. **The screens.** The universe joins the screener tables that the `market_screener` job saved (the gather never
   downloads them: one poller per feed), adds the movers screen's new tickers and runs the pre-screen (price band,
   average volume, no ETF, `Pre_Score`). The gainers come through the screener chain, paid source first, with a free
   backup; a fall to the backup is a FAIL with an alert. A partial answer of the paid table exports (at least one
   export answered, the universe not empty) is the answer, not a fallback: the run exits 0 with `screens_partial`
   ("N of M exports failed") and a `WARN screens partial` log line. Only every export failing, or an empty universe,
   falls back. A non-429 failure is sent again `finviz_retries` times after `finviz_retry_wait` doubled
   (`etc/sip_gather.json`), never past the job's deadline; a 429 is left to the shared rate limiter
   ([Data providers](data_providers.md) "Rate limits"). A failing free backup reports its real error. The
   `market_gainers` job's newest scan (at most 10 minutes old) is merged in.
2. **The selection.** The screens, the news hot list, the hot picks (`picks/active.json`) and the run's fresh ETF and
   premium lists.
3. **The daily bars** of the selected symbols, through the quotes chain.
4. **`inputs.json`.** Each symbol's profile fields from the newest profile table and its news from the news store
   (the last 7 days).
5. **The bar pool.** The symbols the lists need intraday bars for; their extended-hours bars are appended to
   `bars.jsonl`.

The settings are `etc/sip_gather.json`; `$OSA_PROD_DATA/etc/sip_gather.json` overrides it, and `--settings FILE`
overrides both ([Configuration](configuration.md)).

## What one run does

| Stage | What it does |
|---|---|
| select | the universe's best candidates, the top gainers, the news hot list, the run's hot picks |
| score | one row per stock from its daily bars and inputs: score, levels, reasons. Flags only, no level changes: `History_Break` (the day of a break of more than 5x between adjacent daily bars) with `ATR_14_After_Break`, and `ATR_Unusable` (an ATR over half the close) |
| lists | the bar pool, the day list and the session list: the day trade score, the plan levels and the plan checks |
| files | the CSV files, written the way pandas writes them (float format, quoting, column order) by one shared writer |
| short list | the short day trade list, for a core whose settings have `short_top` above 0 |

Then the site pages ([SIP pages](sip_pages.md)) and, with `--charts`, the charts ([SIP charts](sip_charts.md)).

## Files

Written under the data root: `--data`, else the output root (the staging root `$OSA_PROD_DATA/staging/osa_data` until
the hand-over, [Takeover operations](takeover_operations.md)), or `.../cores/<core>` for a dev core. The older
program's data root is refused as a target while it owns the outputs.

| File (under `screeners/sip/`) | Read by |
|---|---|
| `reports/sip_daytrade_top10.csv` | every SIP core (the plan rows), the trading tools, the website |
| `reports/sip_daytrade_top10_<pre\|regular\|post>.csv` | the options engine (`_regular`), the trading tools |
| `reports/sip_daytrade_short_top10.csv`, `..._<phase>.csv` | the short cores, the trading tools |
| `reports/sip_movers_<phase>.csv`, `reports/sip_candidates.csv` | the trading tools (the runner screen and the same-run check) |
| `reports/archive/<name>_<stamp>.csv` | the archive; the confidence replay reads it |
| `gainers/` | the run's gainers scan, for the options engine |
| `reports/*.inc.html`, `reports/sip_report.html`, `css/osa_sip.css` | the website ([SIP pages](sip_pages.md)) |
| `all_stocks/osa_sip_last_update.txt` (under the data root) | the website: epoch seconds of the last run, written last |

`var/internal/screeners/sip/reports/` keeps the full twin of each public CSV, internal columns included. The public
files drop the internal columns and scrub news words. Every file is written atomically (temp file, fsync, rename);
all files of one run are written together, and a run never touches another session's files.

The full contract, file by file: [File contracts](file_contracts.md).

## One entry per position

Rules cores take one entry per position: no scaling in, no add, no averaging down. The plan files follow that with
one setting, `etc/sip_plan.json`, read by every program that writes plan files:

    {"schema": "sip_plan/1", "legacy_columns": true}

* `true` (the shipped file and the default): the older program's columns and texts, byte for byte. The parity tests
  need it.
* `false` (set by the takeover): the day list, the session list and the overnight list have no `Add_Price`,
  `Entry_Style` or `Entry_Style_Note` column. The archive copies keep every column in both modes, because the
  confidence replay reads them.

The levels do not change between the two forms. An unknown key, a wrong schema or a wrong kind refuses the file and
stops the run.

## No regression corrections

The engine's own runs apply no regression corrections: there is no size or floor file and no nightly fit. Sizing
comes from the market regime and trade memory. `--corrections FILE` exists only to replay a recorded run of the older
program, so the parity tests can compare files byte for byte.

## Fast gainers

Every 5 minutes `sip fast-gainers` takes one gainers scan. A top gainer (default top 40, up at least 10%) that the
last full run did not analyze, and that has not woken a run this session, writes `wake.json`. Nothing starts a run on
it: `sip_gather` makes a full run every 5 minutes, which picks the name up. The state and the wake file live in `$OSA_PROD_DATA/var/sip/fast_gainers/`. While the older program owns
the feeds ([Data providers](data_providers.md)), a live pass records "no live scan" and makes no request.

## Jobs

| Job | Command | When |
|---|---|---|
| `sip_gather` | `osa_services sip gather --live --run --charts` | every 5 minutes, 04:00-20:05, trading days |
| `sip_plan` | `osa_services sip run --latest --charts` (replays the older program's recorded inputs; replaced by `sip_gather` at the takeover) | every 5 minutes, 04:00-20:05 |
| `sip_fast_gainers` | `osa_services sip fast-gainers` | every 5 minutes, 04:00-20:00 |

All ship disabled in `etc/jobs.json` ([Manager jobs](manager_jobs.md)).

## Each core's own lists (osa_services sip cores)

A SIP core with a non-empty `osa_core` in its core.json trades `<root>/cores/<osa_core>/screeners/sip/reports/
sip_daytrade_top10.csv` (a short-side core: the short list). `osa_services sip cores --latest` (job `sip_core_lists`,
every minute 04:00-20:10, **disabled** as shipped; production runs its own copy of the job list) writes them from the production run:

* It takes the newest complete production run (the output root's `var/osa_sip_run_cpp/driver/<stamp>` with a
  `gather.json` without an error, or the older program's `out/lists.json`; before the takeover, when staging has
  none, the older program's newest run, read only), once per run (`$OSA_PROD_DATA/var/sip/core_lists/state.json`).
* For each `osa_core` of the enabled, non-hold SIP cores it runs the plan on that inputs folder (read only, shared:
  no provider call) with the core's keys from `etc/sip_core_lists.json` laid over the run's settings:

      {"schema": "sip_core_lists/1", "cores": {"short_bias": {"short_top": 10}, "open_momentum": {}}}

  Each key must be a key of `etc/sip_gather.json` with a value of the same kind; the records, `model_params` and
  `extra` are refused (they stay production's). A core not named gets production's settings. A short-side core whose
  settings leave `short_top` at 0 gets 10.
* Each core's root gets the CSV files, their archive and internal twins and the pages; no charts and no gainers file.
  Writes go to `<output root>/cores/<osa_core>/`: staging until the takeover hands the root over, never the older
  program's data before. `--inputs DIR` runs one given folder; `--dry-run` prints the targets and their keys. Exit 1
  when a core's run failed (the others are still written); a run that scored nothing keeps the old lists.

## Selection switches (`sel_*`, per core)

A core's own list settings in `etc/sip_core_lists.json` may also set selection switches (`SelSwitches` in
`sip_daytrade.h`, `selection_defaults` in `sip_core_lists.cpp`). Each default is the list as it was before them, byte
for byte (checked by replaying recorded runs with the old and new program).

| Key | Default | What it changes |
|---|---|---|
| `sel_active_stocks`, `sel_movers`, `sel_gainers`, `sel_news`, `sel_tickers` | true | each list source on or off: the most active stocks, the movers screen, the top gainers, strong news, the run's fixed tickers |
| `sel_picks_owner`, `sel_picks_news`, `sel_picks_premarket`, `sel_picks_gap`, `sel_picks_finviz` | true | the hot picks by kind |
| `sel_active_by`, `sel_growth_pool` | `avg_volume`, 150 | `hourly_growth`: the candidates cut keeps the stocks whose hourly volume grows most |
| `sel_order` | `day_trade_score` | the list's order: also `hourly_growth`, or `screen_rank` (the active AI screener's order) |
| `sel_score_floor`, `sel_points_off`, `sel_price_tier`, `sel_held_places` | true | false: no score floor; warnings' points not taken off; no price tiers; no held spots |
| `sel_hv_source` | `off` | the hourly volume source: `add` or `replace`, from the bars the run already has (no request) |
| `sel_hv_min_rel`, `sel_hv_lookback_days`, `sel_hv_min_change`, `sel_hv_max_change`, `sel_hv_min_price`, `sel_hv_max_price`, `sel_hv_min_dollars`, `sel_hv_max`, `sel_hv_min_growth`, `sel_hv_places` | 3, 20, 0, 0.10, 0, 0, 50000, 10, 0, 0 | its limits (0 price: none) |
| `sel_universe` | `screener` | `hourly_volume`: the universe is the hourly volume picks alone |
| `sel_hv_x_score` | true | with `hourly_volume`: each stock ranks by its hourly volume growth (`x_score`) |

**Hourly volume universe** (`sip_hv_universe.h`). The SIP gather records the newest hourly volume picks with the run's
inputs (`hv_picks.json`, [Market data](market_data.md) "Hourly market volume") and gets their bars. With
`sel_universe` `hourly_volume` the core's universe is the picks, in their order; a gainer stays only as a pick or with
strong news; with `sel_hv_x_score` the scores become 100 g / (g + 1) of the stock's growth g, so the list keeps the
picks' order. Without picks the core lists nothing. The test core `public_hv` (`etc/sip_core_lists.json`) lists the
50 picks only. The tech gate, the plan's checks and the trader's entry rules still apply.

## Tests

CTest `sip_plan` replays recorded run folders and checks every file byte for byte against the older program's own
files of the same run; `sip_plan_wiring` checks that every caller that writes plan files applies `etc/sip_plan.json`. CTest
`sip_core_lists` covers each core's own lists on the synthetic run (the overlay, the targets, once per run, the
inputs untouched, no provider call, no write under the older program's data, the typed file); the real-data parity
with the older program's short-side run is not in the public tree.
