# Lists

The list builders: the SIP day trade ETF list, the premium list, the asset name cache, the overnight list and the hot
picks. Every list file is written byte for byte as the engine writes it, into the staging root. Every input is a
saved file, unless you run the twin's own data feed (`lists build --live`, behind four gates; the asset list is never
fetched live: [Running your own data feed](own_data_feed.md)).

Production engine: [Lists](engine/lists.md)

Code: `python/osa/data/lists/`. Tests: `python/tests/test_lists.py`, `python/tests/test_lists_night.py`, `python/tests/test_lists_picks.py`
(byte-equal to the engine on the `lists_synth` fixture).

## The lists

| List | File (under the staging root) | Read by |
|---|---|---|
| `etf` | `var/osa_sip_run_cpp/etf_effective.json` | the SIP plan producer and trader ("only fast 3x ETFs are day traded") |
| `premium` | `var/osa_sip_run_cpp/premium_effective.json` | the SIP plan producer and trader (the price tier) |
| `asset_names` | `var/osa_sip_run_cpp/asset_names.json` | the trader's ETF guard (an ETF is told from a stock by its name) |

- **etf**: each ETF of the 3x pool gets speed numbers from its daily bars: ATR % and intraday range % over
  `etf_lookback` sessions, its norm over `etf_norm_lookback`, `speed_ratio` = ATR / norm and `speed_score` =
  (ATR + range) / 2 x ratio. One that passes the floors and is a 3x fund by its name (or by the reviewed overrides in
  `etc/lists/etf_leverage_overrides.json`) is ranked by speed. The fastest are selected up to `etf_max`; a bull and
  bear pair is selected together or not at all.
- **premium**: the seed, the allowlist, then the stocks of the newest SIP run universe that pass the premium numbers
  (price, ATR, dollar volume, market cap), never the denylist or a pool ETF; ranked seeds first, then by ATR %, then
  by ticker, up to `premium_max`. **The public copy ships an empty seed**: a seed is a curated list, so each user
  writes their own in `etc/lists.json` (`premium_seed`).
- **asset_names**: `{TICKER: name}` from a broker's assets list, read from a saved answer. An answer with fewer than
  `asset_names_min` names never counts. With no answer, the gainers scan's asset cache is merged over the last file;
  with nothing at all the file is left as it is.

## Files

The ETF and premium lists are written as Python's `json.dumps` with `indent=1`, the names with `indent=0`, keys
sorted, ASCII only, floats as `repr`. The float numbers are computed in the same order with the same sums, so the
result does not depend on the Python version.

| Path under `OSA_PUBLIC_DATA` | What |
|---|---|
| `staging/osa_data/var/osa_sip_run_cpp/<file>` | the list files |
| `lists/inputs/<day>/<list>_bars.jsonl` | the daily bars a run read, so a day can be rebuilt |
| `lists/status/<list>.json` | last try, last success, exit code, failures in a row, the last message |
| `etc/lists.json` | the settings (optional; every key has the engine's value as its default) |

## Commands

```sh
osa_services lists build etf|premium|asset_names [--bars FILE] [--answers DIR] [--now EPOCH] [--staging DIR] [--osa-data DIR]
osa_services lists show LIST [--staging DIR]
osa_services lists status
```

- `--bars FILE`: saved daily bars, as feed lines.
- `--answers DIR`: saved provider answers (`DIR/<label>.<n>.json`, the n-th request of that label).
- A fetch of daily bars is refused in the regular session, as the engine refuses it.

Exit codes: 0 written, 1 failed (nothing written), 2 refused (no inputs, or the regular session), 64 usage.

## Overnight list

```sh
osa_services lists night build [--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force]
                            [--staging DIR] [--osa-data DIR] [--charts]
osa_services lists night show [--staging DIR]
```

Every 30 minutes from 20:00 to 04:00 on the nights before a trading day: the stocks to watch in the overnight
session.

| Path | What |
|---|---|
| `staging/osa_data/screeners/sip/reports/sip_daytrade_top10_night.csv` (and its internal twin) | the top 10 with levels and the technical check |
| `staging/osa_data/screeners/sip/reports/sip_daytrade_night.inc.html` | the website fragment |
| `staging/osa_data/all_stocks/osa_sip_night_list_last_update.txt` | the run's time |
| `lists/night/sip_daytrade_top10_night_full.csv` | the same rows with the news and score columns |
| `lists/status/night.json` | last try, last success, rows |

How a run builds it:

- **Candidates**: the news hot list's up-rated items fresh for the night, plus the first rows of the evening's
  after-hours list and gainers.
- **Overnight only**: the overnight view says which candidates trade overnight and gives tonight's last price.
- **Score**: the news run probability, the rating's points and the move's points, capped at 100.
- **Technical check**: holding the 8 PM close, higher lows, not extended, RSI under `night_max_rsi`, the daily trend
  not bearish. With `night_tech_gate` a refused stock is left out.
- **Rank**: run probability, then rating, then move, then ticker; the first `night_top`.

The reads come through a planner. The twin has no live planner: the recorded planner replays a saved full CSV
(`--recorded`). Outside the night the run does nothing unless `--force`.

The overnight page is the engine's, byte for byte, without the overnight chart. With `--charts` the run also draws
the overnight chart as SVG (`charts/sip_daytrade_summary_night.svg`, its dated copy and its click map), and the page
links it as the engine's page links its PNG, with the `.svg` name ([SIP charts](sip_charts.md)). The engine always
draws it; in the twin it is opt-in.

## Hot picks

A hot pick is a ticker a person (or a feed) asks the SIP plan producer to look at. Each request is one line of
`picks/requests.jsonl` (append only, under a lock); `picks/active.json` is their fold: one pick per ticker, a manual
pick wins over a feed pick, and a manual remove keeps the feeds out of that ticker until its own expiry.

```sh
osa_services lists picks add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]
                                 [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME] [--json]
osa_services lists picks remove [TICKER] [--id ID] [--reason TEXT] [--expires ...] [--user NAME] [--json]
osa_services lists picks list [--all] [--json]
osa_services lists picks expire
```

- `--expires`: `day` (the default: the end of the next post session), `pre`, `regular`, `post`, or a future time.
- The size factor is 0.1 to 3.0; the priority 0 to 9; a short pick is recorded but not traded.

Exit codes: 0 done, 64 a bad request or usage, 1 a file error.

## Settings (etc/lists.json)

Unknown keys, wrong kinds, out-of-range values and anything that looks like a credential are refused. Each key's
kind (whole number or float) is part of the list file's text, so each key has one declared kind.

## Jobs

`lists_etf` (20:30), `lists_premium` (20:35), `lists_asset_names` (20:40) and `lists_night` (every 30 minutes) are in
`etc/jobs.json`, off.
