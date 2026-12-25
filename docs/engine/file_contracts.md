# File contracts

The engine talks to other programs through files. This page lists what it reads and what it writes for others: the
options engine, the trading tools and the website. **The rule: these files do not change.** Paths, names and bytes
stay the same; a change moves the reader with it in one reviewed change, and a parity test keeps each file equal to
the older program's.

Python twin: [OSA inputs](../osa_inputs.md) and [OSA outputs](../osa_outputs.md)

`<day>` below is a US Eastern `YYYY-MM-DD`. Paths are relative to a data root.

## Where the engine writes

The data services write into the **output root**: the folder named in `$OSA_PROD_DATA/etc/output_root.json`, or the
staging root `$OSA_PROD_DATA/staging/osa_data` when there is no such file (`--out DIR` overrides both). Until that file
names it, a data service refuses to write inside the older program's data root. The takeover backs up the paths in
`etc/output_paths.txt` and points the output root at the shared data folder, so readers keep their paths
([Takeover operations](takeover_operations.md)). The site file is the exception: `osa export site` writes to
`$OSA_PROD_DATA/website/staging/`.

## What the cores read

The cores make no market-data calls (the guard test `no_market_data_feeds`, [Testing](../testing.md)). They read files, read only, from the shared data
root (`$OSA_DATA`):

| Input | Path | Format |
|---|---|---|
| 1-minute bars | `var/osa_sip/cache/bars1m/<day>/<SYM>.json` | `[{"t": "<UTC ISO>", "o", "h", "l", "c", "v"}]` |
| Quote snapshots (a held symbol with no bar in a minute) | `market/snapshots/sip/<epoch>.json`, the newest at or before the minute's end | `{SYM: {"latestQuote": {"bp", "ap", "t"}, ...}}`; each quote used is kept in the core day's `inputs.jsonl` |
| SIP plan rows | `screeners/sip/reports/sip_daytrade_top10.csv` (or a core's own under `cores/<core>/`) | CSV with a header row ([SIP plan](sip_plan.md)) |
| TAM / FAM plan book | `screeners/<tam\|fam>/reports/<m>_plans.json` | `{"active", "closed", "cooldown"}` ([Hold plans](hold_plans.md)) |
| TAM / FAM daily bars | `var/osa_hold/<m>/bars_latest.json` (`"1d"`), else the newest `all_stocks/<SYM>/<SYM>_bars_<stamp>.csv` | JSON; CSV |
| 5-minute market feed (hold stops and entry prices) | `market/feed/<day>/bars.jsonl`, `"k": "m"` lines | JSON lines |
| Options lean: unusual options activity | `$OSA_OOA_DATA/feed/options/activity/<day>/<SYM>.json` (the options engine's data root) | `ooa_options_activity/1` |
| Options lean: short interest | `market/inputs/inputs.json` | `{"updated", "symbols": {SYM: {...}}}` |

The manager reads the options lean files of the watched symbols every cycle when they change and keeps each reading
with its time; a minute is answered from the newest reading written at or before its end (absent when there is none
or it is over 15 minutes old), never from a file written after it. The options engine writes activity files only for
the tickers it polls, so most SIP tickers have none.

The plan CSV is overwritten in place by each run; the manager reads it each cycle and keeps every row with the time it
first saw it. The options engine stays the one options poller: the engine reads its files and makes no request.

## What others read

### Market data ([Market data](market_data.md))

| File | Writer | Readers |
|---|---|---|
| `market/feed/<day>/bars.jsonl` | `osa_services market feed` | the options engine, the trading tools, the hold cores |
| `market/feed/writer.json`, `market/feed/state.json` | `market feed` | the trading tools; the feed itself |
| `var/osa_sip/cache/bars1m/<day>/<SYM>.json`, `.../mtf/`, `.../htf/` | `market feed` | the cores, the trading tools |
| `var/osa_hold/<tam\|fam>/bars_latest.json` | `market history` | the hold cores and plan runs |
| `var/osa_fam/fundamentals/<T>.json` (with the engine's own ratios, `osa_calc`, `OSA_*`, `EPS_Flag`, `FAM_Confidence`) | `market fam-fundamentals` | the FAM plan run and company reports, the trading tools, the options engine |
| `market/splits.json` | `market splits` | the hold books and plan runs |
| `market/hourly/marks/`, `market/hourly/bars/`, `market/hourly/picks/` | `market hour-marks`, `hourly-bars`, `hv-picks` | the SIP gather, the dollar volume floor |
| `screeners/sip/quotes/<day>.csv` | `market quotes` | the website, the trade report |
| `market/inputs/inputs.json` | `market fundamentals` | the options engine, the trading tools |
| `market/snapshots/<feed>/<epoch>.json` | `market snapshots` | the news hot path |
| `cpp/bin/osa_market --export / --dump` (a program) | `osa_market` | the trading tools (run it by name) |

The options engine writes `market/inputs/extra_symbols.txt` (its underlyings), and the feed follows them.

### SIP plan ([SIP plan](sip_plan.md), [SIP pages](sip_pages.md), [SIP charts](sip_charts.md))

| File | Writer | Readers |
|---|---|---|
| `screeners/sip/reports/sip_daytrade_top10.csv` | `sip run` | every SIP core, the trading tools, the website |
| `screeners/sip/reports/sip_daytrade_top10_<pre\|regular\|post>.csv` | `sip run` | the options engine (`_regular`), the trading tools |
| `screeners/sip/reports/sip_daytrade_short_top10*.csv` | `sip run` | the short cores, the trading tools |
| `screeners/sip/reports/sip_movers_<phase>.csv`, `sip_candidates.csv` | `sip run` | the trading tools (files within 300 s of `sip_candidates.csv` count as one run) |
| `screeners/sip/reports/archive/<name>_<stamp>.csv` | `sip run` | the confidence replay, the trading tools |
| `screeners/sip/gainers/` | `sip run` (the production core's run) | the options engine |
| `screeners/sip/reports/*.inc.html`, `charts/*.png` | `sip run` | the website |
| `all_stocks/osa_sip_last_update.txt` | `sip run` | the website |
| `screeners/sip/validation/sip_confidence.*`, `sip_session_scores.*` | `sip validate`, `sip session_scores` | the website |

### TAM / FAM plans ([Hold plans](hold_plans.md))

| File | Writer | Readers |
|---|---|---|
| `screeners/<m>/reports/<m>_plans.json` | `hold ... run\|follow` | the hold trader, the website, the trading tools |
| `screeners/<m>/reports/<m>_top10.csv` | `hold ... run\|follow` | the trading tools (at most 26 hours old) |
| `screeners/<m>/reports/*.inc.html`, `profiles/<user>/reports/<m>/...`, `fam/...` (the FAM company reports, also of every TAM card's company) | `hold ...` | the website |
| `all_stocks/osa_fam_last_update.txt` | `hold fam run` | the website |
| `all_stocks/<T>/<T>_{bars,options,summary,gamma_by_strike,catalysts}_<stamp>.csv`, `all_stocks/summary_reports/all_stocks_summary*.csv` | `market tam-report` | the options engine, the trading tools, the hold runs, the website |
| `all_stocks/<T>/<T>.inc.html`, `<T>.html`, the dated report, `_trend_` / `_gamma_` charts, the `_public` copies, the summary page, `all_stocks/css/osa_trend.css` | `market tam-report` | the website, the TAM / FAM cards' "Technical report" link |
| `all_stocks/osa_tam_last_update.txt` | `market tam-report` (a run that wrote at least half its tickers) | the website |

### Lists ([Lists](lists.md))

| File | Writer | Readers |
|---|---|---|
| `var/osa_sip_run_cpp/etf_effective.json`, `premium_effective.json`, `asset_names.json` | `lists build` | the SIP plan, the trader |
| `screeners/sip/reports/sip_daytrade_top10_night.csv`, `sip_daytrade_night.inc.html` | `lists night build` | the website, the trading tools |
| `picks/requests.jsonl`, `picks/active.json` | `lists picks`; `sip gather --run`, `news hot minute`, `news hot list` | the SIP plan, the cockpit's Picks page |
| `news/hot/wake_dedupe.json` | `news hot list` | itself (once a day per symbol and rule) |

### News ([News](news.md))

| File | Writer | Readers |
|---|---|---|
| `db/news/store/<day>/news.jsonl` | `osa_services news check` (the contract export) | the options engine's news feed |
| `news/bus/events.jsonl`, `news/watch.json`, the halts alert feed | `news check` | the trading tools |
| `news/hot/...` (pre-market triggers, after-hours watch, gap plan, hot list) | `news hot` | the trading tools, the SIP plan, the hold plans |
| `automate/osa_news.sh feed` (a program) | `osa_services news feed` | the options engine, the trading tools |
| `news/status.json` | `news check` | the news veto, the readiness check |
| `db/news/calendar/<day>/calendar.jsonl` | `news calendar` | the macro and news programs |
| `news/facts/facts.json` | `news facts` | the SIP gather, the trader's evidence |

### The website ([Site export](site_export.md), [Reports](reports.md))

| File | Writer | Readers |
|---|---|---|
| `$OSA_PROD_DATA/website/staging/ocacore/osa_cores.json` | `osa export site` | the website (code names only): the production rules core, its TAM and FAM hold cores and, with `show_ai`, the AI Trader's day and hold rows |
| `screeners/sip/trader/sip_trader*.inc.html`, `sip_trader.html`, `sip_trader_*.csv`, `sip_trader.json` | `osa report trader` | the website |
| `etc/ocacore_site.json` (copied to the output root) | `osa export site` | the trading tools' compare view |

Only real recorded days are published: a core day whose records carry an `"origin"` (every replay record does) is
left out, with a note. The export's name check is for the traders' own text, not the stocks traded: a stock row's
ticker and company fields are not checked, and its other text is checked less that ticker's exact company names.

### The upload

`automate/osa_upload.sh` (job `site_upload`, every 5 minutes, disabled) sends the /stocks data files to the web
host in named sets (`cores`, `sip_reports`, `sip_charts`, `sip_validation`, `sip_trader`, `sip_watchlists`,
`tam_reports`, `fam_reports`, `fam`, `fam_osa`, `profiles`, `tam_summary`, `tam_tickers`, `stamps` last), at the
older program's relative paths, and nothing else. Never sent: `archive/` folders, dot files, temp files, page code
(`.php`, `.js`, `.css`, page `.html`, `.svg`), and a run with any review or replay marker is refused whole (exit 4).
`--delete-after` acts only inside a set's folder and on its types. The `sip_validation` set sends `*.inc.html`, `*.json` and
`*.csv` from its top folder, never `*_trader.csv` (the virtual trader's per-day trade files, A503).

- **Derived-only public copies.** Derived stats and the engine's own calculations may be posted, never a vendor's
  values one for one. The SIP lists and pages, the TAM summary, the FAM summary, company reports and candidates, and
  the profile pages are sent from their public copies (`<stem>_derived.*`, `*_public.*`) under the host's names; the
  full files stay local for the trading paths and the other projects. A copy that still names a vendor column is
  left out with a WARNING; a full file without its copy is not sent.
- **The TAM ticker reports** (`tam_tickers`): each ticker's public fragment, sent as `<T>.inc.html`, and the newest
  run's charts it shows; never the full gamma chart.
- **Held until approved.** `OSA_UPLOAD_HOLD` names sets kept off the host until the owner has reviewed them
  locally (default `sip_validation cores_hold_rows tam_tickers fam_osa`; `none` sends them). The AI Trader's hold
  rows go up only when the value names `release_ai_rows`.
- `--dry-run` (the default) lists every file and connects to nothing; `--check-remote` asks the host what would
  change; `--local` makes only the local copy; with `--run` an unchanged set does not connect. The web host, port,
  folder and key are private: read at run time from `$OSA_PROD_DATA/etc/upload.env` (format:
  `automate/osa_upload.example.env`, placeholders only); exit 3 names what is missing.

### Trade ledgers

`trading/<broker>/paper/<day>[_short].jsonl` (the production core) and
`cores/<core>/trading/<broker>/virtual/<day>[_short].jsonl` (the other cores): the trading tools' compare view.

### Engine files others may read

| File | Readers |
|---|---|
| `services/<service>/status.json` (`service_status/1`) | the readiness check, the cockpit |
| `var/manager_status.json`, `var/manager_ai_status.json` (the ai group's manager), `var/alerts.jsonl`, `var/ready/latest.json` | the windows, the readiness check, the site export |
| `cores/<core>/<day>/*.jsonl`, `cores/<core>/var/gate.json`, `reports/report_<day>.json` | the windows, the reports, the site export |
| `audit/<day>.jsonl`, `audit/anchor/<day>.seal` | `osa audit verify` ([Audit](audit.md)) |

## Checking the contract

    osa check --contracts [ROOT]

lists every file the trading tools and the options engine read from OSA that is missing or too old. The takeover's
feed test runs it at every sample.

## Not written by the engine yet

The older program keeps writing these, and their readers keep reading its copy:

| File | Why not yet |
|---|---|
| `var/osa_hold/<model>/<core>/params.json` | the engine reads the existing file, or `$OSA_PROD_DATA/etc/hold/...` |
| the public twins of the SIP fragments | not needed: the site reads the fragments above |
| the forecast cone files | dropped |
