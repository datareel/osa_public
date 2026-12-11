# OSA forecast cone (osa_sip_cone)

**osa_public, 11/23/2026:** the cone is Python here (python/osa_sip/osa_sip/forecast/cone.py and chart.py, started with
`osa_forecast.sh cone` or `python3 -m osa_sip.forecast.cone`); the forecast store stays C++ (cpp/osa_forecast_db).
`osa_sip_cone` and the C++ SIP run that starts it after each run are osa_prod's. osa_public's Python SIP run
(`pipeline.run`) does the same hand-off after its outputs (`python/osa_sip/osa_sip/forecast/handoff.py`, the port of
osa_prod's `cpp/osa_sip_run/sip_run_cone.h`): behind the same switch (`$OSA_DATA/var/osa_sip_run_cpp/cone.on`, or
`OSA_SIP_CONE=on`; `OSA_SIP_CONE=off` wins), the same two input files (`proc/osa_forecast/inputs/<stamp>/bars_5m.csv`
and `windows.json`, built from the run's recorded bar answers as the C++ run reads them from its inputs folder), then
the Python cone detached under `timeout 20` with the waiter's line in `logs/osa_sip_cone.log` (its output in
`logs/osa_sip_cone.out`). A shadow run on a snapshot and the Python side of a C++ publish (`cli.production_cpp`) start
none. Parity: `python3 -m osa_sip.run_parity --stages select,lists,cone` (osa_prod's `osa_sip_run` with the cone on
and its `osa_sip_cone` against the Python hand-off and cone on the same recorded snapshot; `tests/test_cone_handoff.py`).
In the tables below, "osa_sip_run" / "osa_sip_cone" are the Python run / `forecast/cone.py` in osa_public. The rest of
this page describes osa_prod.

A calibrated price cone for every SIP pick: where the price is likely to be in 5, 15, 30 and 60 minutes (a 10-90%
band, a 25-75% band and the median), plus the plan odds: the chance of touching Sell 1 before the stop, the
expected worst dip before Sell 1, and the chance of a new session high, all within the next 60 minutes and never
past the session's end (9:30 / 16:00 / 20:00). Plan: https://claude.ai/artifact/HyzLmpA32rBL2FkFdE6jW4

Python fits the model; C++ only evaluates it and draws it. **A cone never blocks or changes a list.** The trader reads it
only through the bounded entry check below (`cone_mode`, off by default): it may skip an entry or make it smaller,
nothing else.

## Pieces

| Piece | What it does |
|---|---|
| `cpp/bin/osa_sip_cone` | Started by `osa_sip_run` at the very end of a run, after the lists are published (detached, no wait). Reads the run's lists and bars, evaluates the model, writes the JSON, the JSONL, the charts and the database. 20 s time limit, exit code only logged |
| `cpp/bin/osa_forecast_db` | The forecast object database (below): `--once`, `--rebuild`, `--stats`, `--query`, `--show DAY`, `--check DAY`, `--export DAY`, `--import DAY --from FILE`, `--roundtrip DAY` |
| `cpp/osachart/chart_basemap.*` | The shared chart layout (session shading, time axis, gridlines, legend frame, disclaimer) rendered once per run into a cairo surface and copied for each pick. The SIP day trade charts can move to it |
| `automate/osa_forecast.sh` | `fit`, `backtest`, `score`, `bars`, `eval`, `show` (python/osa_sip/osa_sip/forecast) |

## Files

| Path (under `$OSA_DATA`) | Writer | Content |
|---|---|---|
| `var/internal/screeners/sip/reports/sip_daytrade_top10[_pre/_regular/_post].csv` | osa_sip_run | Read only: the picks (the session list's rows first, then the day list) |
| `proc/osa_forecast/inputs/<stamp>/bars_5m.csv` | osa_sip_run | Read only: `symbol,time_et,open,high,low,close,volume,final`, every pick + SPY, today 4:00 to the last closed bar |
| `var/osa_forecast/forecast_model.json` | `osa_forecast.sh fit` | The model (format 1). Missing, another format, or fit more than 7 days ago = the baseline cone |
| `var/osa_forecast/calibration.json` | fit (first time), then the scorer | Band factors c50 / c80 per session and horizon |
| `var/internal/screeners/sip/reports/forecast/sip_forecast_<stamp>.json`, `sip_forecast_latest.json` | osa_sip_cone | Every pick's cone (internal: never on the public pages; `sip_forecast_latest.json` goes to the admin page, below) |
| `var/internal/screeners/sip/reports/forecast/charts/sip_forecast_<TICKER>_<phase>.png` | osa_sip_cone | The cone charts |
| `proc/osa_forecast/<day>/forecasts.jsonl` | osa_sip_cone | The input the database is built and rebuilt from, one line per pick (`type` forecast, `id` = stamp\|ticker\|phase) |
| `proc/osa_forecast/<day>/scores.jsonl` | scorer | One line per scored horizon, one per plan odds (`type` score) |
| `proc/osa_forecast/forecast_scores.json` | scorer | The Calibration Score per session: today, 5 days, 10 days |
| `$OSAvar/osa_forecast/oodb/YYYY/MM/DD/` | osa_sip_cone, osa_forecast_db | One day's POD: `objects.gxd` (the typed objects), `by_event`, `by_ticker`, `by_class` .btx, `commit.bin`, `forecast.jnl` |
| `$OSAvar/osa_forecast/oodb/` | osa_forecast_db | `forecast.lock` (one writer), `sources.json` (how far each JSONL was read, the day exports written) |
| `$OSAdb/forecast/export/YYYY/MM/DD.txt` | osa_forecast_db --once | A closed day's text export (`DD.v2.txt` ... when it changes), after a round-trip check: the protected copy, imported back day by day |

## The admin page upload (INTERNAL ONLY; automate/osa_sip_cone_upload.sh)

The website's admin page "Forecast cones" (`/stocks/osa_admin_page/forecast_cone.php`, behind the OSA admin login,
websites repo) shows the latest run's cones. `osa_sip_screener.sh` starts `osa_sip_cone_upload.sh --wait-newer <run
start>` in the background after a production run's upload when the cone is on (`cone.on` / `OSA_SIP_CONE=on`): it waits
at most 45 s for this run's `sip_forecast_latest.json` (the cone runs detached after the publish), then rsyncs only
`sip_forecast_latest.json` and `charts/sip_forecast_*.png` (not the per-run JSON) to the same relative path under the
server's data folder, `$OSA_UPLOAD_DEST/var/internal/screeners/sip/reports/forecast/`: outside the web root and never
under `screeners/` (the public pages' data). The admin page sends the charts through its `file.php` (admin login only).
Log: `$OSAlogs/osa_sip_cone_upload.log`. Off: `OSA_SIP_CONE_UPLOAD=off` or `touch $OSAvar/osa_sip_run_cpp/cone_upload.off`;
by hand: `automate/osa_sip_cone_upload.sh [--dry-run]`. A dev core uploads under its `cores/<name>/` only (osa_upload);
`OSA_UPLOAD=0` skips it. The charts are labeled internal only: never copy them to a public page or upload.

## The model (python/osa_sip/osa_sip/forecast/spec.py; cpp/osa_sip_cone/cone_model.h does the same)

- **Origin:** the pick's last final bar that ended at or before the run time. Never a bar still open.
- **Scale:** per 5 minute bar, the root of the average of the realized volatility (last 12 returns) squared and the
  ATR spread over a day squared (either alone when the other is missing), times the session's half-hour
  time-of-day factor. A horizon of h minutes scales by the square root of h / 5.
- **Features (14):** last 1 / 3 / 6 bar returns, distance from VWAP, move from today's open, log RVOL, gap / ATR
  (PM_Change pre-market, AH_Change after hours, else Change), the session or day score, distance to Buy_Start,
  Sell_Target_1 and Stop_Exit, SPY's 3 bar move, minutes into the session, Regression_Adj. Standardized with the
  fit's mean and sd, clipped to 5, missing = 0.
- **Heads:** per session, horizon and quantile a linear quantile regression of the scaled return (pinball loss,
  ridge 25, slopes shrunk by n / (n + 1000)); logistic heads for Sell 1 first and a new high; a median head for the
  worst dip. A head is kept only when the walk-forward backtest shows it beats the baseline out of sample
  (`selection` in the model file); without one, the cone there is the baseline (normal quantiles, no lean).
- **Calibration:** the 25-75% and 10-90% bands are widened or narrowed around the median by c50 / c80. The fit
  sets them from a 2 day holdout; after that the scorer moves them a step after every scored horizon (adaptive
  conformal inference, step 0.02) toward 50% / 80% coverage, limited to 0.5-2.5.

## The trader hook (broker/cone_gate.py, design rule 11/09)

Before each regular-book entry (Trader._enter, after every other check, right before ordering) the trader reads
`sip_forecast_latest.json` beside the list it trades and decides, for that pick:

| Decision | When | Effect (cone_mode on) |
|---|---|---|
| `skip` | `cone_skip_rule` both (default): the plan odds are weak AND the band is weak | the entry is refused (`refused` line, reason `cone (both): ...`) |
| `reduce` | not a skip, P(Sell 1 first) < `cone_reduce_p_t1` and `cone_reduce_factor` < 1, or under `cone_reduce_low_p_t1` with `cone_reduce_low_factor` < 1 (two tiers, the smaller factor wins; off by default) | each buy's quantity x the factor (rounded down) |
| `tighten` | not a skip, `cone_t1_band` q75/q80/q90 (off by default): that band top at `cone_t1_horizon_min` is under T1 | the recorded Sell_Target_1 (entry_levels, the exits' T1) moves down to the band top, never under entry + `cone_t1_min_r` x risk, never up; the stop and the buys untouched |
| `none` | the cone does not object | nothing |
| `no_cone` | no file; another day or session; a baseline cone (no fitted model) or baseline pick; the stamp more than `cone_max_age_min` (15) old or after now; the file older than the list (the cone of the last run); the pick not in it; no long plan (stop < entry < T1) | nothing |

- **Odds weak:** P(Sell 1 before the stop) < min(`cone_skip_p_t1` 0.20, break-even), break-even = (entry - stop) /
  (T1 - stop). Used only when the cone's own T1 and stop are the row's within `cone_level_tolerance_pct` (2%): the
  odds were fit for those levels. 0.20 is half the regular session's base rate (40% of plans hit Sell 1 first in the
  11/07 backtest; pre 34%, post 31%), from a head with Brier skill +19% / +17% / +13%.
- **Band weak:** at `cone_horizon_min` (30; the longest uncut horizon at or under it) the top of the 10-90% band
  (q90) is under T1 and q90 - entry is smaller than the stop distance. The band is calibrated (calibration.json c80:
  regular 30 min 1.086, backtest 10-90% coverage 79.7%), so T1 above q90 means about a 10% chance to be at T1 at the
  horizon (at most about 20% to touch it). 30 minutes because regular/60 is not a kept head.
- **Bounds:** it never adds size, never moves a stop or a buy limit, never raises a target, never makes an entry
  (the quantities and the lowered T1 are checked again after the change). q80 is read between the calibrated q75
  and q90 (normal quantiles). With exit_trail on (+0.5R activation re-places the targets as the cap) a lower T1 only
  matters while it sits under the activation; the 11/09 replay (10/26-11/09) found it cut runners, so it stays off.
- **Shadow sign:** `cone_band_above_t1_r` > 0 (0 = off): a `cone` line with action `shadow_band_above_t1` when the
  q90 at `cone_t1_horizon_min` sits that many R over T1 (money the plan may leave on the table). No action. `cone_mode` off = nothing is read; shadow = the same decision logged, no effect.
  Forced (quota) entries and the other books' own entry paths are not checked.
- **Ledger:** one `cone` line per ticker, cone run (stamp) and decision: `{event cone, ticker, decision, mode,
  reason, stamp, entry, stop, t1, breakeven, p_t1_first, levels_match, origin_price, origin_time, horizon_min, q50,
  q90, size_factor, action}` (action skip | reduce | tighten | reduce+tighten | none | no_cone |
  shadow_band_above_t1; + `new_t1` and `t1_band*` on tighten, `q90_over_t1_r` on the shadow sign, `effect: none
  (shadow)` in shadow).
- **Settings** (trade_settings_*.json): `cone_mode` off|shadow|on, `cone_skip_rule` both|odds|band|either,
  `cone_skip_p_t1` 0.20, `cone_horizon_min` 30, `cone_reduce_p_t1` 0, `cone_reduce_factor` 1.0,
  `cone_reduce_low_p_t1` 0, `cone_reduce_low_factor` 1.0, `cone_t1_band` off|q75|q80|q90, `cone_t1_horizon_min` 30,
  `cone_t1_min_r` 0.25, `cone_band_above_t1_r` 0, `cone_max_age_min` 15, `cone_level_tolerance_pct` 2. Tests: tests/test_cone_gate.py.

## The Calibration Score (0-100, per session, today / 5 days / 10 days)

| Part | Points | Full when | None when |
|---|---|---|---|
| Coverage | 40 | each band within 5 points of 50% / 80% (20 each) | 20 points off |
| Skill | 40 | the 10-90% interval score 20% better than the baseline cone | no better |
| Direction | 20 | the Brier score of "Sell 1 before the stop" 10% better than its base rate | no better |

Without scored plan odds, the first 80 points are scaled to 100.

## Running it

```bash
# history for the first fit: a day's 5 minute bars for every ticker on that day's archived lists + SPY
for d in 2026-10-19 2026-10-20 ...; do automate/osa_forecast.sh bars --day $d; done
automate/osa_forecast.sh backtest --out /tmp/forecast_backtest     # coverage and skill against the baseline
automate/osa_forecast.sh fit --dry-run                              # what would be written
automate/osa_forecast.sh fit                                        # forecast_model.json (+ calibration.json)
touch ~/osa_data/var/osa_sip_run_cpp/cone.on                        # the SIP run starts the cone (or OSA_SIP_CONE=on)
automate/osa_forecast.sh score                                      # cron: every 5 minutes (commented in the crontab)
cpp/bin/osa_forecast_db --query --ticker XYZ --day 2026-11-10       # the database (JSON lines from the objects)
cpp/bin/osa_forecast_db --show 2026-11-10 --ticker XYZ              # the narratives, in tree order
cpp/bin/osa_sip_cone --stamp 20261110_100500 --phase regular --data ~/osa_data --print   # one run, nothing written
```

## The forecast object database

personal (11/06): "database must be object oriented". `cpp/osa_sip_cone/forecast_objects.h`, `forecast_store.h` and
`forecast_db.h` follow the news and learning object databases (`cpp/osa_news_db/FORMAT.md`): every object is a typed
DataReel `gxPersistent` (`newsdb::Object`) written into the day's POD by its own `Write()`, under a `gxObjectHeader`
and its tree links, with a plain-words `narrative` member built from its own fields (`forecast_narrative.h`).
Readers load the objects; nothing in the data file is JSON. One POD per ET day; the day is the record, the ticker
only a finding aid.

| Class id | Class | Parent | Holds |
|---|---|---|---|
| 60 | ForecastDay | none (the root) | the date, first / last times, the day's tally: cones, baseline cones, horizons scored, inside the 50% / 80% bands (and the baseline's 80%), interval score vs the baseline, plans scored, Sell 1 before the stop, new highs |
| 61 | ForecastSession | ForecastDay | pre, regular, post: the same tally for the session |
| 62 | Forecast | its session | one cone: id, stamp, ticker, origin time and price, sigma, model version, baseline, P(up 60), P(Sell 1 before stop), P(new high), worst dip, window, the plan's levels (buy start, T1-T3, stop) |
| 63 | ForecastHorizon | its Forecast | 5 / 15 / 30 / 60 min: cut, sigma, q10-q90, the baseline band, P(up) |
| 64 | Score | its Forecast | a horizon (price, z, rank, in50, in80, baseline in80, pinball, interval score vs the baseline) or the plan (dip, new high, Sell 1 before the stop, with the odds that were given) |

Class ids are never reused (news 1-29, patterns 30-39, learning 40-59, forecast 60-69). A number the cone had no value
for is NaN. Example narratives: `Forecast: T00 regular 10:30: from 13.15, 80% band 11.84-13.68 at 60 min, P(Sell 1
before stop) 0.02, P(new high in 60 min) 0.05, worst dip 4.8%. Model forecast-2026-10-23.` and `Score: T00 regular
11:30: the plan's 60 minute window ended, it dipped 7.8% (worst dip forecast 4.8%), no new high (odds were 0.05), Sell
1 not hit before the stop (odds were 0.02).`

- **Writing:** `osa_forecast_db --once` (after each scorer pass) and `osa_sip_cone` (`open(false)`: never waits for the
  lock) read what is new in the JSONL. Every line is looked up by its event id first, so reading again adds nothing.
  A batch is one journal transaction; the day's and sessions' tallies and narratives are rewritten in place at its end.
  The batch / seqlock / head-reconcile rules are the news database's.
- **A day that is not sound** (a missing root or session, a failed `--check` after a reconcile) is made again from the
  JSONL. `--rebuild` makes every day again.
- **Exports:** `--once` writes the text export of each closed day (before today, ET) whose object count changed, after
  a round trip (export, import into scratch, export again, byte-identical, the copy passes `--check`). Exports go only
  under `$OSAdb/forecast/export`, never a folder the website uploads. `--import DAY --from FILE` checks the sha256 and
  the day, and refuses a folder that already holds a database.

Build: `cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_cone osa_forecast_db`
(cairo for the charts: `dnf install cairo-devel`; without it osa_sip_cone is built without charts).
Tests: `cd python/osa_sip && python3 -m unittest tests.test_forecast` (C++ against Python parity, no look-ahead,
cut at the bell, stale model = baseline, head selection, calibration, the database and the scorer).

## Not yet

- The Databento order book features (research only; no live feed).
- Feeding the misses to the regression models (report rows first; the plan's gates).
- Public pages: only after the gates and the vendor review (personal, 11/04).
