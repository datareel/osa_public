# The SIP run in C++ (cpp/osa_sip_run)

personal, 2026-11-03: port the whole SIP run to C++, "a better foundation before we start addressing the actual
trading issues". Production stays on the Python SIP run (`pipeline.run`) until the C++ run matches it; the Python
run is the reference for every stage.

## osa_public is Python (11/23/2026)

Every C++ program this page describes is osa_prod's (osa_prod docs/DEVELOPMENT_MODEL.md). osa_public's SIP run is
published by Python only: there is no runner choice (OSA_SIP_RUNNER, `runner.<core>`, the manifest's `runner`), no
fetch, inputs, pool, quotes, asset names, premium, next-day or validate switch. The `*_cpp.py` modules and the parity
tests stay as dev tooling and run osa_prod's build from `$OSA_PROD_REPO/cpp/bin` (default `~/git/osa_prod/cpp/bin`,
`python/osa_sip/osa_sip/prod_bin.py`); without it they skip. The sections below describe osa_prod.

## C++ as production, Python as the shadow (design rule 2026-11-03)

personal: "I would rather run the C++ as production with the Python code as the shadow"; "our dev and testing will be
python based and prod will be C++". `osa_sip/runner.py`, in the analyzer (cli.py):

- **runner cpp** (the production core's default): `pipeline.run` still gathers the inputs (the screens and the data
  calls, Python until they are ported) and computes its own outputs, into a shadow folder
  (`$OSAvar/osa_sip_run_cpp/python/screeners/sip`: `ShadowPaths`; the quote store and validation stay real). Its input
  snapshot moves to production's `archive/inputs` (the dev cores read it there). `cpp/bin/osa_sip_run --data
  $OSA_DATA` then writes the public files from that snapshot: reports, the lists the trader reads, charts, archives,
  the watch list. Every published file is compared with the Python shadow's (`production.jsonl`, one line per run; the
  run log says `runner cpp: published by C++, Python shadow matched N of N files`). The run's settings record
  (`archive/settings/<stamp>.json`) is copied over.
- **Fallback**: osa_sip_run fails or runs past `OSA_SIP_RUN_TIMEOUT` (120 s): the same run publishes the Python outputs
  (`pipeline.run` replayed on the snapshot into the data folder: no data calls, ~12 s) and logs
  `published by Python (FALLBACK)` with the reason.
- **runner python**: as before (a dev core's default; also forced for short lists, the swing lists, snapshots off,
  the core engine bridge in use mode, or no built binary; the log line `runner: python (why)` says which).
- **The switch**, first that is set: `OSA_SIP_RUNNER=python|cpp` in the environment (the emergency switch),
  the file `$OSAvar/osa_sip_run_cpp/runner.<core>` (one word, `cpp` or `python`; remove it for the default; read by
  the next run), the core manifest's `"runner"`, else cpp for the production core and python for a dev core.
- **Promotion** (`osa_core.sh promote NAME`): a core C++ will publish must be matched first: osa_sip_run runs on the
  core's last 5 runs with that core's own settings (`archive/settings/<stamp>.json`, written by every run) and its own
  regression corrections and TAM links, and must write what the core's Python run wrote; otherwise the promotion is
  refused ("port the change to cpp/osa_sip_run first"). `--skip-cpp-check` promotes anyway. A rule proven in a
  Python dev core is ported to C++ before it reaches production.
- The live shadow that reran every Python-published run in C++ (`osa_sip_run_shadow.sh --once`, `parity.jsonl`) is
  retired (2026-11-20): osa_prod has no Python shadow, so DEV has none either. `osa_ctl.sh check` no longer reports it.

## Data fetching in C++ (osa_prod's osa_fetch)

**osa_public, 11/23/2026: Python only.** The switch below is gone from osa_public's run: the bars, the universe and the
gainers always come from the Python fetchers, and the ETF list, the premium list, the market regime and the next-day
scan ask Alpaca through `python/osa_sip/osa_sip/alpaca_bars.py` (the same requests `fetch_parity.py` checked
osa_fetch against). `cpp_fetch.py` and `fetch_parity.py` stay as parity tooling against osa_prod's build
(`$OSA_PROD_REPO/cpp/bin/osa_fetch`). The rest of this section describes osa_prod.

**The switch (design rule 2026-11-04: "Let switch the data feeds at 9AM"; python/osa_sip/osa_sip/cpp_fetch.py).**
`OSA_SIP_FETCH=cpp|python`, else the file `<data>/var/osa_sip_run_cpp/fetch.<core>` (one word, read at each run: no
restart), else the setting `fetch_source` (default python). With cpp, the SIP run's bars (`history_many` with a period:
1y daily, 5d 5 minute with or without extended hours) come from `osa_fetch bars` and its universe (the Finviz Elite
tables, movers pass, pre-screen) from `osa_fetch screens --universe-only`; a symbol osa_fetch does not return, any
error or timeout goes to the Python fetchers for that piece (Alpaca, Yahoo last), logged. The session's gainers (the
Finviz gainers / after-hours pass + the Alpaca SIP scan, which also writes the cockpit's gainers / losers files and the
1-minute bar cache) stay in Python. Frame parity on live data 11/04 00:55: 68 symbols, 1y daily, 5d 5m with and without
extended hours: every frame equal (`assert_frame_equal`, exact); the 1,511-row universe frame equal. The profile
fields switch the same way: `OSA_SIP_PROFILE`, else `<data>/var/osa_sip_run_cpp/profile.<core>` (finviz / yahoo),
else `profile_source`.

design rule 2026-11-03: "All the data should be coming from finviz elite and Alpaca"; "Yahoo is just a fall back". Primary
sources are Alpaca (SIP bars, the SIP gainers scan, news) and Finviz Elite (the universe, gainers and after-hours
views, the quote-store ticks, profile fields, news); each is the other's fallback; Yahoo and the Nasdaq screener stay
as the last fallback in the Python fetchers. Keys from the environment only, loaded from the encrypted secrets
database (automate/osa_keys.sh, docs/automation/osa_keys.md), as headers (the Finviz export takes its token as the
auth parameter), redacted from errors; never in a file, an argv or a log. libcurl, one reused
connection, IPv4 (this node's resolver spends 5 s on each AAAA lookup).

| Source | C++ | Parity (live, `python -m osa_sip.fetch_parity` / the scan test) |
|---|---|---|
| Alpaca SIP bars: 1y daily, 5d 5 minute + extended hours | `osa_fetch bars` (alpaca_bars.h) | 68 symbols: 17,066 daily and 32,539 5 minute bars equal; C++ 1.0 s / 2.0 s, Python 6.6 s / 4.9 s |
| Alpaca SIP gainers scan (+ the cockpit's rows and the losers) | `osa_fetch gainers` (alpaca_gainers.h) | 11,926 symbols scanned after hours: 29 gainers, 40 cockpit rows, 40 losers equal; C++ 1.8 s, Python 10.1 s |
| Finviz Elite: universe, gainers, after-hours views | `osa_fetch screens` (finviz.h, screens.h) | universe and gainers CSV byte for byte (pandas precise_xstrtod) |
| News database: each symbol's news fields (count, tags, last headline, newest time, APIs, rating), the manager's coverage, the hot list | `osa_fetch news` (news_db.h: news_for, get_catalysts news, news_inputs, news_fields, Coverage, read_hot; numpy 1.26's quicksort for equal times) | all 3,807 database symbols, US Eastern and naive: 7,614 of 7,614 equal (one symbol changed between the two reads, then equal), hot list equal; C++ 13.7 s, Python 59.7 s; tests/test_fetch_cpp.py NewsFromDatabase |
| News for a symbol the manager does not cover (direct fetch: Finviz, Alpaca, Benzinga; Yahoo last) | Python (`news_source.fetch`); osa_fetch marks the symbol `"covered": false` | |
| Finviz profile fields (ticker.info) | Python `profile_source.py`, OFF by default (`profile_source` = finviz / `OSA_SIP_PROFILE=finviz`); the C++ run reads them from the run inputs either way | one Finviz Elite export (`profile` table: v=152, c=1,2,3,4,6,25,30,31,68, Over 50K, every country) covered 68 of 68 symbols of the 11/03 23:00 run in 10.7 s; vs Yahoo: market cap median 7 % apart, float 6 %, short float 11 %, short ratio 17 %, earnings time equal for 48 of 51 |

Profile fields from Finviz Elite in place of Yahoo's info (profile_source.py, switched off until the owner chooses):
Company, Sector, Industry, Market cap, Float, Short float %, Short ratio and the earnings date and time (Finviz
gives "11/5/2026 4:30:00 PM", US Eastern) map one to one; sharesShort (absolute) has no Finviz field (the run only
uses it when the short % is missing, which Finviz gives). A ticker not in the profile table gets Yahoo's info. The
scores move a little when it is switched on (Finviz and Yahoo update float and short data on different days).

Planned (design rule 2026-11-03: "Going to be adding Webull level 2 data"; not built). Webull's level 2 terms: non-display
use only within the Webull OpenAPI, no redistribution, display or storage of the Data. So the book is used only in
memory, inside the trader / run process, for calculations (a spread or depth gate, sizing), and only the derived
decision is kept, without book values ("entry skipped: depth gate"). Never: an osa_market record kind or a feed line
type for it, a file, a log line, a snapshot, an archive, a parity dump, the website, a GUI (osa_monitor and the
others) or an upload holding book data. The client waits for the owner's word on how the run uses it.

## Inputs gather in C++ (cpp/osa_sip_inputs; shadow, NOT switched on)

design rule 2026-11-04 21:28: the deferral of the C++ inputs build and the in-process news read is lifted (port plan parts
a + b). `cpp/bin/osa_sip_inputs --request FILE --out DIR` writes the run inputs folder osa_sip_run reads, in one
process, from files on disk (osa_sip/inputs_cpp.py writes the request):

| Input | C++ | Python reference |
|---|---|---|
| screens | universe.csv / gainers.csv + dtypes as osa_fetch screens writes them (copied) | run_inputs._frame_csv |
| select | sip_run_select.h (stable gainers sort) | pipeline.select_symbols |
| news hot list | news_db.h read_hot at the run's time (a replay: the entries the run recorded) | osa_news.hot.read_hot |
| news per symbol | news_db.h news_for + news_fields, in process (part b) | NewsStackProvider.news -> get_catalysts -> engine.news_inputs + run_inputs.news_fields |
| profile fields | the Finviz Elite profile table (the newest fresh one, as profile_source.load_tables) | FinvizProfileProvider |
| profile feeds | the symbols the table could not fill go to the registered Python feeds (below); the yahoo fallback feed = today's yfinance info lookup | FinvizProfileProvider's Yahoo fallback (CachingProvider, per day) |
| earnings, TAM | info earningsTimestamp (or ...Start); all_stocks/<S>/<S>.html | ticker_entry |
| corrections | the history copy in effect at the run's time, the human override, sip_caps | run_inputs.corrections_at |
| bars | feed lines (the Python folder's bars.jsonl / bar_sources / bar_errors, or osa_fetch bars output), written as json.dumps does | run_inputs.write |
| meta.json | json.dumps(indent=1) byte for byte (py_json.h), now_ns / now_wall_ns in US Eastern | run_inputs.write |

News of a symbol the news manager does not cover (fix 2026-11-05, personal: "Fix it now as an emergency"): the Python
run reads the database's items (news_for: at most 400 a symbol, the store's cap) plus its direct fetch
(NewsStackProvider.cached / fetch, with_stored: the fetched items whose id is not stored, appended in their order). The
C++ gather now does the same: for an uncovered symbol (NewsCoverage at the run's time) it reads the run's fetch from the
same cache file ($OSA_DATA/var/osa_sip/cache/news_stack/<S>.pkl, pickle_lite.h), fresh when fetched at or after the
run's time - 15 min (prefetch_news rewrote every stale or missing entry earlier in the same run), and joins it before
the news fields and rating. Before the fix, symbols above 400 items lost the extras (11/05: CHOW 401 / 400, XLAB
402 / 400, EHGO at 07:00 409 up_lot vs 400 down_lot). Summary keys: news_cache_joined, news_cache_extra, news_uncached.

Subjects (fix 2026-11-10, branch sip-news-subjects): the database files an item under every symbol it names, so a
symbol's news held other companies' stories that only mention it (11/09: Latest_News "Fulcrum Therapeutics..." on
SMX, MF, CISS, SECZ, RUBI; DT_Catalyst 15 on 1,164 of 1,239 top-10 rows). Only an item whose `subjects` include the
symbol is news now: Python news_source.mark flags the others `context: True` and get_catalysts skips them (counts,
tags, Latest_News, rating, the SIP and day trade catalyst points); the C++ gather and `osa_fetch news` drop them before
news_fields (news_db.h split_subjects). An item with no `subjects` (stored before subjects) counts as before. inputs.json
adds `news_context_count` (the mention-only items, not scored); the gather summary adds `news_subjects` (about /
context / no_subjects) and the Python run logs one "news subjects:" line.
With OSA_SIP_CACHE=off the Python run fetches without a cache and the C++ gather cannot see it (database only).

A symbol with too few daily bars (min_bars) gets an entry without profile or news (the run fails it before reading
them); Alpaca daily bars are naive (news aged in wall time), Yahoo's (an Alpaca outage) US Eastern.

**The switch** (`inputs_cpp.mode`, read at each run): `OSA_SIP_INPUTS=python|shadow|cpp`, else the file
`$OSAvar/osa_sip_run_cpp/inputs.<core>`, else python (nothing runs: production unchanged).
- `shadow`: in runner.publish_cpp_early, after the Python export, osa_sip_inputs runs (in the background, while
  osa_sip_run publishes from Python's folder) into `$OSAvar/osa_sip_run_cpp/inputs_shadow/<stamp>` (20 kept, never
  published); then every file is diffed: one line per run in `inputs_parity.jsonl` (stamp, seconds each side, per file
  match / first differing line, field or symbol, `tie_order` when only a gainers tie explains the selection) and
  `inputs_parity_latest.txt`. Python's differing files are copied beside the C++ ones (`python/`).
- `cpp`: osa_sip_run publishes from the C++ folder (Python's is still built and diffed); a C++ gather that fails or
  runs past `OSA_SIP_INPUTS_TIMEOUT` (10 s) = Python's folder, logged (`published_from`).
- Never fails or delays the run: the gather is killed at the budget, every error is caught into the record.
- `OSA_SIP_INPUTS_FEEDS=off` runs no profile feed (no profile for a ticker the table lacks).

The diff is a report, not a gate (design rule 11/04). Expected differences in a live shadow: a news item that arrived or was
re-rated between the two reads (the C++ reads the database a second or two later), a hot list change in between, and
`tie_order`.

### Profile feeds (design rule 2026-11-04: "keep yahoo in python for a fall back and allow us to hook in other python feeds to testing and or fall back")

The registry `$OSAvar/osa_sip_run_cpp/feeds.json` (no file: the yahoo fallback alone, `feeds.REGISTRY_DEFAULT`):

    {"feeds": [{"name": "yahoo", "command": "python/osa_sip/osa_sip/feeds/yahoo_profile.py", "role": "fallback",
                "fields": ["floatShares", ...], "timeout": 6, "enabled": true, "for": "missing_rows"}]}

osa_sip_inputs runs each enabled feed as a child process (cpp/osa_sip_inputs/feeds.h; a `.py` command with the run's
python, OSA_PYTHON or sys.executable; its own process group). stdin: `{role, symbols, missing {sym: [fields]}, now,
now_ns, stamp, phase, settings (retries, retry_wait, request_delay, ...), data, cache_write, time_limit}`; stdout:
`{"rows": {sym: {field: value}}}`; stderr: log lines (the first 20 go into the gather's summary). Keys reach a feed only
through the environment the run already has (osa_keys.sh): nothing in its argv, files or the gather's logs.
- **fallback**: fills only the fields still empty, registry order (the first feed to answer a field wins).
  `for`: `missing_rows` (the symbols with no Finviz row: today's Python rule; the default), `missing_fields` (also an
  empty field of a Finviz row), `all`. `needs_profile.json` in the inputs folder lists each symbol the table could not
  fill, what it lacked and which feed filled what.
- **test**: run and compared with what is published (`feeds_test.json`: its rows and the per-field differences;
  `feeds_test_report.txt`: counts and the first 20), never merged.
- A feed past its `timeout` is killed (its whole group), a crash / non-zero exit / bad JSON / missing script is logged
  in the summary and skipped: a feed never fails or blocks the gather (the gather's own budget still applies).
- **yahoo** (`feeds/yahoo_profile.py`): YahooProvider's ticker info under datacache.CachingProvider: the same per-day
  info cache the Python run uses ($OSA_DATA/var/osa_sip/cache), so a ticker the run read today costs no request; in
  `shadow` the cache is read, never written (`cache_write` true only in `cpp` mode). It stops asking at 80 % of its
  time limit. A new feed: a script with `profile(request) -> {sym: {field: value}}` wrapped by `feeds.serve`, plus a
  registry entry.
- The replay uses no feed (the snapshot's recorded Yahoo info instead).

Profile table widened (design rule 11/05: Cboe listings and no volume floor, for the profile table only): the tickers
missing from the table in the 11/04 runs were DUOG and YDKG (under its Over 50K average volume floor) and COHX, EOSU,
COHH (Cboe-listed: the export asked NASDAQ, NYSE, AMEX). The profile export is now ONE request without an exchange,
average volume or country filter (`profile_avg_volume` Any, `profile_exchanges` ALL; client.export_url exchange ALL /
average volume Any; C++ `osa_fetch profile --market-dir DIR`, the same URL: `osa_fetch export-url` prints it with a
placeholder token): 11,756 rows on 11/04 22:25 (was ~6,800 in three requests), all five included. The universe tables'
exports are unchanged. ETFs carry Company, Sector (Financial), Industry (Exchange Traded Fund) and Short Ratio, no
market cap, float or short float; the allowlisted SOXL and SOXS were in every 11/04 table already. Replay of the last
12 runs with the wider rows added (`replay --profile-extra FILE`): 9 runs unchanged, 3 (16:35-16:46) differ only for
COHX / COHH: Sector, Industry and Days_To_Cover filled in sip_candidates.csv and the report (were blank from Yahoo),
scores and the day trade lists unchanged.

Replay (recorded snapshots, read-only, a scratch folder): `python3 -m osa_sip.inputs_cpp replay [--last N | --stamp S]
[--news recorded|db] [--publish] [--keep DIR] [--json]`: the Python export vs the C++ gather from the run's files (its
recorded hot list, the news it recorded or today's database up to the run's time + 2 min, the profile table its fields
come from, its recorded Yahoo info); --publish runs osa_sip_run on both folders and compares every published file.
Tests: tests/test_inputs_cpp.py.

Replay 11/04 night (200 snapshots 11/03 10:59 - 11/04 20:00, `--news recorded --publish`): 198 of 200 every file
byte-equal, the other 2 `tie_order` only (a gainers tie at the 10th spot: EOSU / DKI at +36.33 % on 11/04 14:00);
osa_sip_run on both folders: all 19 published files equal in 200 of 200. Python export median 1.78 s, C++ gather 0.52 s
(max 0.90 s). With today's news database instead (`--news db`, 30 snapshots): news fields differ in 29 - the database
keeps 400 items a symbol, so a busy symbol's older items have rolled out since; a live shadow reads it seconds after
Python.

Not in the C++ gather (still Python, or out of its scope): the requests themselves (the screens and bars are fetched
by osa_fetch; the intraday bar requests follow the run's day trade picks), the Finviz quote-store fallback bars
(run_inputs.finviz_fallback, passed through as feed lines), a direct news fetch for a symbol the news manager does not
cover (C++ reads the database only; the Python fetch writes its items there), the yfinance screen fallback of the
universe (universe.build_universe, a screens step) and tox_flags (the trader's order path, not the run).

## The day trade bar pool in C++ (pool_cpp.py; switch pool.<core>, default python)

design rule 11/06 ("port all remaining python code"): until this switch every production run still analyzed every selected
stock in Python and ran daytrade.build before the C++ publish, only because daytrade.build's bar pool decides which
intraday bars (settings.intraday_period / interval, extended hours) the run asks for and records in its snapshot (the
18 s `python_sec` of a run). With `pool.<core>` = cpp:

1. the run's partial snapshot (screens, daily bars, news, profile fields) is exported as a run inputs folder;
2. `osa_sip_run --stage pool` scores the stocks and runs the pool part of the day trade build: `pool.json` (the
   tickers in daytrade.build's order, the provider requests: none with intraday off or bars_source finviz);
3. the run asks the provider for those bars (osa_fetch bars when fetch.<core> = cpp, the Python fetchers as their
   per-ticker fallback), writes the snapshot and publishes with C++ at once (runner.publish_cpp_early, unchanged);
4. the Python analysis and daytrade.build then run as the check: their `bar_pool` (daytrade.build puts it in
   `extras`) is compared with the C++ pool, one line per run in `$OSAvar/osa_sip_run_cpp/pool_parity.jsonl`. On a
   difference the snapshot is written again with every bar Python read and the run's outputs are published by Python
   from it (runner.publish_cpp_late: `published: python`, `pool_fallback: true`). A C++ pool that fails or runs past
   `OSA_SIP_POOL_TIMEOUT` (20 s) = the Python path for that run (logged).

**The same inputs on both sides** (11/09): the bars the C++ pool read are the ones the Python check reads. pool_cpp
reads each symbol's daily bars once through the recorder and holds them (RecordingProvider.hold); the pool's intraday
requests are held the same way after the fetch. Before this the prefetched daily frame was used up by that first read
(datacache.Prefetched answers each prefetched frame once) and analyze_ticker downloaded the daily bars again 20-30 s
later. Before the open that second download was the same frame; from 09:30 today's daily bar moves between the two
downloads, so the Python pool was built from other bars than the C++ pool: the 09:30, 09:35 and 09:40 runs of 11/09
differed (80/87, 77/76, 75/77) and fell back, while the replay of the same three snapshots (one set of bars) matched.
Test: tests/test_pool_cpp.py RegularSession (today's daily bar moved on each request; one request per symbol, same
pool).

`shadow`: today's path plus the C++ pool computed and compared (nothing published changes). `OSA_SIP_POOL=python|shadow|cpp`
in the environment wins over the file. Rollback: `echo python > $OSAvar/osa_sip_run_cpp/pool.public` (the next run).
Replay: `python3 -m osa_sip.run_parity --stages select,score,pool,lists,csv,html` (the `pool` stage compares the C++
pool with daytrade.build's on the same snapshot, and reports the snapshot's recorded requests beside it). Tests:
tests/test_pool_cpp.py.

## The Python checks off (shadow_checks.py; design rule 11/09 "all python shadows are off")

Each Python re-run / compare beside a C++ part has its own off switch; each is ON by default (the behaviour above).
Off stops only the Python check of a C++ part that succeeded: a C++ error, a timeout or a missing binary still falls
back to Python exactly as before. Touch the file to turn a check off, remove it to turn it back on (the next run);
the environment variable (off|on) wins over the file. `python3 -m osa_sip.shadow_checks status` shows all four;
osa_ctl shows them as INFO rows ("check off (switch ...)": the parity reports stop on purpose).

| check | needs | switch file | env | off = |
|---|---|---|---|---|
| pool | pool.<core> = cpp, shadow_parked | `$OSAvar/osa_sip_run_cpp/pool_check.off` | `OSA_SIP_POOL_CHECK` | once the C++ publish succeeded the run ends: no analyze_ticker, no daytrade.build, no pool_parity.jsonl line. The Finviz check gets the C++ published rows (the internal sip_candidates.csv) and osa_sip_run's failed.json. A C++ pool error / timeout, a failed C++ publish, the shadow not parked, the engine bridge on, or unreadable C++ rows = the Python check as before |
| inputs | inputs.<core> = cpp | `$OSAvar/osa_sip_run_cpp/inputs_diff.off` | `OSA_SIP_INPUTS_DIFF` | no diff, no inputs_parity.jsonl / _latest.txt. The Python export still runs (the C++ gather reads its universe, gainers and bars files) and is still the fallback of a failed C++ gather |
| regime | regime.<core> = cpp | `$OSAvar/osa_sip_run_cpp/regime_check.off` | `OSA_REGIME_CHECK` | the C++ record (for-run and the nightly refresh) without the Python one beside it; a C++ error = the Python record. market_regime/parity.jsonl says `"check": "off"` |
| fit | fit.<model> = cpp | `$OSAvar/osa_regression_cpp/fit_check.off` | `OSA_REGRESSION_FIT_CHECK` | osa_sip_regression.sh: one `osa_regression_fit --live` (no shadow fit, no Python compare); a failed / timed-out C++ fit = the Python fit (FALLBACK). fit_gate.jsonl says `"check": "off"` |

Which mode ran is recorded per run: production.jsonl `checks` (pool `ran: off` or the check's state, inputs `off` /
`on`, regime `cpp only (check off)` / `checked` / `python`), and the run log line `shadow checks: pool ..., inputs
diff ..., regime ...`. Rollback of all four:
`rm -f $OSAvar/osa_sip_run_cpp/{pool_check,inputs_diff,regime_check}.off $OSAvar/osa_regression_cpp/fit_check.off`.

Gate: `python3 -m osa_sip.shadows_off_check --last 60` runs each recorded snapshot twice through cli.production_cpp
(checks on, checks off; no network: the snapshot answers, the C++ gather in replay mode) and compares every file the
two runs wrote (not the checks' own records). The Finviz check lines are compared on every field but the reason
text (on: the Python rows, off: the C++ published rows; with `--inputs python` they are byte for byte the same).
Tests: tests/test_shadow_checks.py.

## The pre-snapshot pass: what is still needed, the lean Python export (retire-python-prepass, 11/10)

With pool, inputs, fetch, regime and etf_list on cpp and the pool / inputs / regime checks off, a production run's
Python pass before the C++ publish (11/10 runs: start to snapshot median 68 s with the checks off) is, in order:

| Step | Time (11/10 logs) | Needed? |
|---|---|---|
| C++ screens (osa_fetch screens: universe + gainers, 12 Finviz requests) | 27-45 s | input (C++ already) |
| news hot list, hot picks, select_symbols | < 1 s | input (the selection) |
| daily bars (osa_fetch bars) | 2-5 s | input |
| prefetch_news: direct fetch of the symbols the news manager does not cover (Finviz, Alpaca, Finnhub, Yahoo) | 1-38 s | input: the C++ gather reads its cache |
| pool_cpp.read_inputs: the profile table (a 6 s download when stale) + each symbol's info and news through the recorder | 1-7 s | input: the snapshot (dev cores, the fallback replay, the pool's export) |
| pool_cpp.compute: Python export of the partial snapshot + `osa_sip_run --stage pool` | 3-10 s | input: which intraday bars to fetch |
| intraday bars (osa_fetch bars) | 3-7 s | input |
| snapshot write | < 1 s | input (dev cores, replays, the fallback) |
| publish: snapshot read back, **Python export** (2.5-4.8 s), C++ gather (1.5-2.3 s), osa_sip_run | 10-15 s | the Python export's `inputs.json` / `corrections.json` are redundant when the C++ gather publishes |

The Python ticker scoring (analyze_ticker, daytrade.build) already stopped with `pool_check.off` (11/09): it runs only
as a fallback. What was still redundant: in the publish the Python export builds every symbol's profile / news fields
(`inputs.json`, the per-symbol ticker_entry loop) and the regression corrections, which the C++ gather builds again
itself; the gather reads only the Python folder's screens and bars.

**The switch** (`inputs_cpp.lean_export`, read at each run): `OSA_SIP_PY_EXPORT=full|lean`, else the file
`$OSAvar/osa_sip_run_cpp/py_export.<core>` (one word), else **full** (today). `lean` takes effect only with
`inputs.<core>` = cpp, `cpp/bin/osa_sip_inputs` built and the inputs diff off (a diff needs Python's whole folder);
otherwise full, with the reason in production.jsonl `py_export` (`full (why)` / `lean` / `lean, completed in N s (the
C++ gather failed)`). With lean the Python folder has every file but `inputs.json` and `corrections.json`
(run_inputs.LEAN_SKIPS). **Fallback unchanged:** a C++ gather that fails, runs past its budget or does not start =
the two files written into the Python folder (run_inputs.complete_export, byte for byte the full export's) before
osa_sip_run publishes from it; a folder that cannot be completed is never published (the Python outputs are, as for
any failed export). The Python pass itself, the snapshot and every C++ failure path stay as they are.

    echo lean > $OSAvar/osa_sip_run_cpp/py_export.public     # on (the next run)
    echo full > $OSAvar/osa_sip_run_cpp/py_export.public     # rollback (or rm the file)

Gate: `python3 -m osa_sip.prepass_check --last 60 [--fallback]` runs each recorded snapshot through
cli.production_cpp with the full and the lean export (checks off as live, no network) and compares every published
file; `--fallback` also forces the C++ gather to fail on both sides (published from the Python folder: full vs the
completed lean folder). Tests: tests/test_prepass_lean.py.

Gate 11/10 (60 recorded snapshots 11/09 14:45 - 11/10 09:15, box under load 6-14, nice 19):
`prepass_check --inputs-only` 60 of 60: the C++ gather wrote the same 14 files from the full and the lean folder, and
the completed lean folder equals the full export (13 files). End to end (`prepass_check`, cli.production_cpp) 10 of
10 snapshots: 91 of 91 published files equal, 2 with `--fallback` equal too. `run_parity --stages
select,score,pool,lists,csv,html` on the same 60: 60 of 60 (16 by tie order only, as before). Saving: the publish's
Python export 5.0 s -> 1.3 s (median, inputs-only; end to end 6.7 s -> 1.6 s; live runs today showed export_sec
2.5-4.8 s at lighter load), so about 1.5-4 s of a 68-75 s start-to-snapshot run: the rest of the pass is network input.

## The quote poller in C++ (cpp/osa_sip_quotes; switch quotes.<core>, default python)

`cpp/bin/osa_sip_quotes` is the twin of `quotes.poll` (osa_sip_quote_poller.py, every 5 minutes 04:00-20:55 from cron):
the day trade top 10 + today's session list picks (sip_daytrade_top10[_pre|_regular|_post].csv, pandas read_csv
semantics: default NA words, numeric columns, a list pandas cannot parse is skipped), the Finviz Elite overview export
narrowed to their price band (`sh_price_<lo>to<hi>`, pad 0.25, Over 2M, geo usa, NASDAQ / NYSE / AMEX, 2 s apart, 3
retries 60 / 120 / 240 s, a login page or a malformed CSV not retried, an empty body = an empty table), the broad export
when the band misses a pick (the band table is kept when the broad one fails), one line per pick appended to
`screeners/sip/quotes/<day>.csv` as pandas to_csv appends it (ISO time with microseconds and the ET offset, repr floats,
Price round 4, NaN volume 0.0), then the store pruned to 15 files. Same log lines (stderr, appended to
`logs/osa_sip_run_quote_<stamp>.log`); FINVIZ_AUTH_TOKEN from the environment only (osa_keys.sh), redacted from errors.

- **The switch** (automate/osa_sip_quote_poller.sh, read at each poll): `OSA_SIP_QUOTES=python|cpp`, else the file
  `$OSA_DATA/var/osa_sip_run_cpp/quotes.<core>`, else python. With cpp the wrapper runs the binary; a missing binary,
  exit 1 (any C++ error before the append), a usage error or a crash runs the Python poller in the same slot
  (`FALLBACK to the Python poller: ...` in the run log). Exit 3 = the append itself failed: not retried. Rollback:
  `echo python > $OSAvar/osa_sip_run_cpp/quotes.public` (the next poll).
- **Parity**: `python3 -m unittest tests.test_quote_poller_cpp` (recorded exports through both, byte for byte: every
  branch of poll, 40 fuzz cases, the real lists + overview table of $OSA_DATA; the wrapper's switch and fallback).
- **Live check** (outside 09:25-16:05 ET on weekdays: Finviz 429s): `python3 -m osa_sip.quotes_cpp check --data
  ~/osa_data --scratch DIR` (keys from osa_keys.sh finviz in the shell): copies the lists into DIR, one live C++ poll
  saving what Finviz answered (DIR/tables), Python's poll replayed on the same answers, the two stores compared; never
  writes under --data. 11/08 19:34: match (2 of 10 picks in the Over 2M export), and a live Python poll a minute later
  wrote the same rows.
## The ETF guard name cache in C++ (cpp/osa_asset_names; switch asset_names.<core>, default python)

`cpp/bin/osa_asset_names refresh --data DIR [--out DIR]` is the twin of `asset_names.refresh` (automate/
osa_sip_asset_names.sh, 20:40 weekdays): Alpaca /v2/assets?status=active&asset_class=us_equity on the trading API
(APCA pair), else the paper API with each core's OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET pair in name order (keys
as headers only, redacted from errors), an answer under 5,000 names never counts, else the gainers scan's asset day
cache merged over the old file, else the file is left (exit 2). `asset_names.json` is written byte for byte as
json.dumps(indent=0, sort_keys=True) + '\n' (ensure_ascii, Python's str.strip on names, `str(x or '')` of numbers and
True). What the twin does not mirror (an answer that is not JSON nlohmann reads, NaN words, a redirect, a symbol or old
key outside ASCII, a list / object name) exits 1 before writing.

- **The switch** (the wrapper, read at each run): `OSA_SIP_ASSET_NAMES=python|cpp`, else the file
  `$OSA_DATA/var/osa_sip_run_cpp/asset_names.<core>`, else python. A missing binary or any non-zero exit runs the
  Python job right after (`asset names: FALLBACK to Python (...)` in the log). Rollback: `echo python >
  $OSAvar/osa_sip_run_cpp/asset_names.public`.
- **Parity**: `python3 -m unittest tests.test_asset_names_cpp` (both sides against one local HTTP server: every source
  path, odd records, Unicode, fuzz, the real 11/06 assets answer; unmirrored answers exit 1; the wrapper fallback).
- **Live check**: `python3 -m osa_sip.asset_names_cpp check --data ~/osa_data --scratch DIR` after sourcing
  automate/osa_market_keys.sh: one live C++ refresh into DIR/cpp (the answer saved in DIR/answers), Python replayed on
  that answer into DIR/python, byte compare; never writes under --data. 11/08 19:42: match, 14,390 names, 772,705
  bytes, identical to the 11/07 Python file and to a live Python fetch.

## The premium list in C++ (cpp/osa_premium_list; switch premium.<core>, default python)

`cpp/bin/osa_premium_list refresh --data DIR [--out DIR] [--bars FILE] [--no-fetch]` is the twin of
`premium_policy.refresh` (automate/osa_sip_premium_list.sh, 20:35 weekdays): candidates_for (seeds, allowlist, the
universe stocks passing the floors on the screen; not the denylist or a 3x pool ETF; caps from the newest Finviz
profile table, read as csv.DictReader does), one `osa_fetch bars` call (the same command line as Python's), metrics
(CPython 3.12's compensated sum for the ATR and dollar volume means), misses / rank / build_file with the same why
texts, `premium_effective.json` byte for byte (json.dumps indent=1, sort_keys). The market hours refusal is the same
(exit 2).

The inputs: `python3 -m osa_sip.premium_cpp inputs --data DIR` prints the resolved premium params (model_params.read
and its checks) and the newest input snapshot's universe rows (a pandas frame in snapshot.pkl.gz) as [Ticker, Price,
ATR, Avg_Volume, Market_Cap] after the same premium_policy.ticker_cell / _f conversions; floats round trip exactly
through JSON. Since 11/20/2026 osa_prod's osa_premium_list no longer runs this as a child: it requires `--inputs FILE`,
which osa_prod's wrapper writes with its `cpp/bin/osa_premium_inputs` (the same JSON from the newest C++ driver run's
inputs/universe.csv); premium_cpp.run_cpp writes the Python inputs to a file and passes it, and the parity tests also
compare osa_premium_inputs with the Python inputs on the same frame.

- **The switch** (the wrapper, read at each run): `OSA_SIP_PREMIUM=python|cpp`, else the file
  `$OSA_DATA/var/osa_sip_run_cpp/premium.<core>`, else python. A missing binary or a non-zero exit other than 2 runs
  the Python job right after (`premium list: FALLBACK to Python (...)`). Rollback: `echo python >
  $OSAvar/osa_sip_run_cpp/premium.public`.
- **Parity**: `python3 -m unittest tests.test_premium_list_cpp` (byte for byte: a written snapshot with odd cells,
  profile table edge cases, bad bar lines, params edits, no snapshot / table, fuzz, the newest real snapshot and
  profile table; the wrapper fallback).
- **Live check**: `python3 -m osa_sip.premium_cpp check --data ~/osa_data --scratch DIR` after sourcing
  automate/osa_market_keys.sh (outside 09:30-16:00 ET): one live C++ refresh (bars saved), the C++ again on the saved
  bars, Python on the saved bars, same time: the replay byte equal, the live file equal but its source text.

## The next-day runner scan in C++ (cpp/osa_sip_nextday; switch nextday.<core>, default python)

`automate/osa_sip_nextday_scan.sh` (cron 16:05 `scan --phase close`, 20:00 `scan --phase after`, 20:10 `review`, watch
only) runs `osa_sip/nextday_scan.py`, which stays the reference and the development version. `cpp/bin/osa_sip_nextday
scan|review` is its twin, the same files byte for byte: `screeners/sip/nextday/nextday_watchlist.csv` / `.json`,
`archive/nextday_<stamp>.csv`, `screeners/sip/validation/nextday/learning.jsonl` (`nextday_pick` / `nextday_outcome`
records) and `summary.json`. `replay` stays Python (not on cron). Bars: Alpaca SIP through osa_fetch's `alpaca_bars.h`,
40 symbols a call (the calls the Python scan makes through `osa_fetch bars`); options: the Alpaca OPRA daily bars over
libcurl (APCA keys from the environment, headers only, never printed). Python rules it keeps: `statistics.mean` exact
(GMP), numpy's pairwise sums, `round()` of a numpy float64 (rint) vs a Python float (correctly rounded),
`DataFrame.to_json`'s 10 decimals, Python's `min` / `max` with NaN, stable sorts.

- **The switch** (nextday_scan.engine, read at each run): `OSA_SIP_NEXTDAY=python|cpp`, else
  `$OSAvar/osa_sip_run_cpp/nextday.<core>` (one word), else python. With cpp, `main()` runs the binary with the same
  arguments; a missing binary, a non-zero exit or a run past `OSA_SIP_NEXTDAY_TIMEOUT` (900 s) = the Python scan /
  review runs in the same job (FALLBACK, logged). One line per use in `$OSAvar/osa_sip_run_cpp/nextday_engine.jsonl`
  (command, why, ok, error, seconds, published). The C++ writes its files only after everything is computed.
  Rollback: `echo python > $OSAvar/osa_sip_run_cpp/nextday.public` (the next run).
- **Recorded inputs**: `scan|review --record DIR` writes what the run fetched (`meta.json`, `bars_1y_1d.jsonl`,
  `bars_5m.jsonl`, `bars_1mo_1d.jsonl`, `opra.json` with each chain in the API's order); `--inputs DIR` reads it back
  instead of fetching. Both engines read and write the same folder.
- **Parity on real data** (scratch folders only): `python3 -m osa_sip.nextday_parity live --data $OSA_DATA --out
  SCRATCH` (copies the inputs, runs Python live, C++ live and C++ on Python's recording, compares every file and the
  two fetches) and `python3 -m osa_sip.nextday_parity recorded CASE...`. Tests: `tests/test_nextday_scan_cpp.py`
  (`OSA_NEXTDAY_RECORDINGS=DIR` adds the recorded cases).
- Build: `cmake --build cpp/build --target osa_sip_nextday` (needs libcurl and libgmp).

## The day trade validation in C++ (cpp/osa_sip_validate; switch validate.<core>, default python)

`automate/osa_sip_validate.sh` (cron 05:32 `--validate` = the last weekday, 16:35 `--validate $(date +%F)`) runs the
analyzer's `--validate`: `pipeline.run_validation` + `run_confidence` (validate.py, short_validate.py,
report_validation.py, confidence.py), which stay the reference and the development version. `cpp/bin/osa_sip_validate`
is their twin, the same files byte for byte: `learning.jsonl`, `sip_validation_<day>.csv` (+ its `var/internal` twin
and the `archive` copy), `sip_validation_<day>_trader.csv`, the short side (`_short.csv`, `learning_short.jsonl`,
`sip_confidence_short.json`), `sip_validation_latest.inc.html` / `_<day>.inc.html` / the `_public` copies /
`sip_validation_latest.html`, the archive prune (60 runs), `sip_confidence.json` / `.inc.html` / `.html` and
`css/osa_sip.css`. The upload and the last-update file stay in the wrapper.

- **The trader replay stays Python** (the trader is Python by design): the binary runs `python3 -m
  osa_sip.validate_cpp replay --data D --day D --mode paper --now ISO --out FILE` as a child process after the learning
  records are written (as the Python run does: the trader reads the validation folder), and builds the trader CSV,
  the Trader_* columns and the trader section of the pages from its JSON. A child that fails = no trader replay, logged
  (Python's `trader replay of ... failed` path). By hand, with PROD's command names and options (11/21):
  `automate/osa_trader.sh replay --mode paper --day D [--replay-from HH:MM] [--now ISO] [--out FILE] [--record DIR]
  [--inputs DIR] [--work-dir DIR] [--settings-file F]` and `automate/osa_trader.sh fills --day D [...]` give the same
  JSON (PROD: `osa_trader replay | fills`); the `validate_cpp replay | fills` entry points take `--data-dir` too.
- **Day bars**: one Alpaca SIP request for every pick (00:00-24:00 ET, 5Min, adjustment all, the provider's 4:00-20:00
  window, the last of a duplicate kept); a symbol Alpaca does not answer, every symbol after an Alpaca error, or all of
  them with `OSA_MARKET_DATA=yahoo` through the Python provider (`python3 -m osa_sip.validate_cpp bars`: Alpaca, then
  Yahoo).
- **The switch** (`validate_cpp.engine`, read at each validation): `OSA_SIP_VALIDATE=python|cpp`, else
  `$OSAvar/osa_sip_run_cpp/validate.<core>`, else python. With cpp, `cli._run_tools` runs the binary with the resolved
  day, shares, clock (the analyzer's `now`, so the stamps agree), replay mode / `--replay-from` and confidence lookback.
  Exit 0 = validated, 10 = nothing validated (the analyzer's exit 1), 130 = stopped (SIGINT / SIGTERM /
  `$OSA_CANCEL_FILE` before anything is written); anything else, a missing binary or a run past
  `OSA_SIP_VALIDATE_TIMEOUT` (3600 s) = the Python validation runs in the same job (FALLBACK, logged). One line per use
  in `$OSAvar/osa_sip_run_cpp/validate_engine.jsonl`. Rollback: `echo python > $OSAvar/osa_sip_run_cpp/validate.public`.
- **Recorded inputs**: the analyzer's `--record DIR` / `--inputs DIR` (and the binary's): `bars_day.jsonl` (the day
  bars, `{s, error}` / `{s, empty}` for a failed / empty answer) and `bars_replay.jsonl` (the trader replay's bars).
- **Parity**: `tests/test_validate_cpp.py` (synthetic folders with and without a trader replay, the switch, every
  fallback, the cancel file; `OSA_VALIDATE_RECORDINGS=DIR` adds the recorded days); real data, scratch folders only:
  `python3 -m osa_sip.validate_cpp live --data $OSA_DATA --out SCRATCH --day YYYY-MM-DD` and `python3 -m
  osa_sip.validate_cpp recorded CASE...`.
- Build: `cmake --build cpp/build --target osa_sip_validate` (libcurl, libgmp, the vendored DataReel).

## Shape

- The screens and all fetching stay in Python (the feeder, `osa_sip.market_feed`, and the screens). They write
  their results as files; the C++ run reads files and the bar store only.
- One run reads one **run inputs folder** (`osa_sip/run_inputs.py`):

  | File | What |
  |---|---|
  | `meta.json` | stamp, now (local US Eastern, ISO), phase, requested tickers, the run's settings |
  | `universe.csv` | the pre-screened universe (pandas `to_csv`: floats round-trip exactly, NaN empty) |
  | `gainers.csv` | the session's gainers screen |
  | `news_hot.json` | the news hot list entries the run read |
  | `picks.json` | the hot picks active at the run's time (picks.py; docs/automation/osa_sip_picks.md): the C++ gather writes the same file from `picks_entries` (the Python gather's) or a `picks_file` (an active.json) |
  | `bars.jsonl` | the bars the run read, as feed lines (`"k":"d"` daily, `"k":"m"` intraday), with `"p"`/`"i"` = the request's period / interval |
  | `bar_errors.json` | requests that failed, per symbol |
  | `bar_sources.json` | every request that answered (an empty answer too) and its source (alpaca_sip, yahoo) |
  | `inputs.json` | per symbol: the profile and news fields the analysis reads (`engine.inputs_entry`), the newest headline time, news APIs and rating, earnings time, the TAM report link |
  | `corrections.json` | the SIP regression corrections in effect at the run's time (the fit of that time from `history/`, the human override applied) and the code's caps |
  | `universe_dtypes.json`, `gainers_dtypes.json` | the screens' pandas dtypes (the movers file rounds float columns only) |

- `cpp/osa_sip_run` builds with the same CMake, vendored DataReel and nlohmann json as `osa_core_eval`, and reuses
  `osa_core_lib.h` for the per-ticker model.

      cmake --build cpp/build --target osa_sip_run
      cpp/bin/osa_sip_run --inputs DIR --out DIR [--stage select|score|lists|csv|html]

  The process runs in US Eastern time (it sets TZ=America/New_York), as the Python run's market clock.
  osa_core_eval, osa_sip_run and osa_market build with `-ffp-contract=off`: on RHEL 10 (x86-64-v3) GCC otherwise
  fuses `a*b + c*d` into an FMA, which rounds the last bit differently from pandas (an EWM, an ADX: visible in the
  report's full precision `data-v` values).
  After changing htmlkit.py / report.py / report_movers.py texts: `python3 cpp/osa_sip_run/make_html_text.py`.

## Parity

Every production run records an input snapshot (`screeners/sip/reports/archive/inputs/<stamp>/`, 7 days). The
parity tool exports each as a run inputs folder, runs the C++ run on it and compares each output with what the
Python run did on the same inputs:

    cd python/osa_sip && python3 -m osa_sip.run_parity [--last N | --stamp STAMP] [--stages select,score,lists,csv]
                                                       [--jobs N] [--keep DIR] [--json]

Exit 0 = every snapshot matches. The references: `pipeline.select_symbols` (select), `pipeline.analyze_ticker` on a
`SnapshotProvider` (score), and a shadow `pipeline.run` on the snapshot in its own data folder with the same
corrections and no charts (lists: the day list and the session list field by field; csv: every CSV file byte for
byte, public file and `var/internal` twin). `pd.Timestamp.now` is held at one moment per snapshot (the news window of
`get_catalysts` is measured from the wall clock). pandas sorts with numpy's quicksort, which orders equal values either
way; the C++ run sorts stably, the shadow reference's gainers pick is made stable too, and a difference that only the
order of equal values explains is reported as `tie_order` (counted as a match). `--jobs 3` compares ~330 snapshots
in about an hour.

## Stages

| Stage | Python | C++ output | Parity |
|---|---|---|---|
| 1 feeder minute bars | `market_feed.Feeder.minutes` | store `minute/<day>/` | tests/test_core_engine.py MinuteFeed |
| 2 select | `pipeline.select_symbols` (tickers, universe best `candidates`, top `daytrade_gainers`, news hot up picks) | `selection.json` | 322 of 322 snapshots (2 tie_order), 2026-11-03 |
| 3 scoring | `analyze_ticker` + `news_columns` + `_finish_row` (osa_core_lib.h for the model) | `rows.jsonl`, `failed.json` | every field, ~150 snapshots before the full run |
| 4 day trade lists | `daytrade.build` (first score, bar pool, extended hours, score, plan, `techcheck` gate, gainer / news slots, `intraday.analyze`), `session_list` (`extended_profile`, session levels and score) | `daytrade.jsonl`, `session.jsonl`, `lists.json` | every field of every pick |
| 5 regression corrections | `regression.apply.sip_row` (in stage 4) | (in the rows) | as stage 4 |
| 6 CSV outputs | `sip_candidates.csv`, `sip_daytrade_top10.csv`, `sip_daytrade_top10_<phase>.csv`, `sip_movers_<phase>.csv`: pandas dtypes, `round(4)`, `public_frame`, `to_csv`, `toxicity.annotate` | `<out>/data/...` | byte for byte |
| 7b archives | the archive CSV copies, `sip_universe_<stamp>.csv`, `css/osa_sip.css`, the watch list rotation (`replace_watchlist`), `prune_runs` of the archives | `<out>/data/...` | byte for byte (rotation and pruning: tests) |
| 7 HTML + watch list | `render_report` (+ stand-alone page and its archive copy), `render_daytrade` (session fragment), `render_movers`, `write_daytrade_watchlist`; fixed texts generated from the Python modules (`cpp/osa_sip_run/make_html_text.py` -> `sip_run_html_text.h`) | `<out>/data/...` | byte for byte |
| 8 charts | `charts.py` (`daytrade_chart`, `summary_timeline`, `session_timeline` + click map), `write_daytrade_charts` | `reports/charts/*.png`, archive copies, `var/internal/.../sip_daytrade_summary_<phase>.json` | structural: the same chart files and archive copies, PNG sizes within 4 px, click map rows / levels within 4 px, every CSV / HTML (naming the charts) byte for byte; 32 of 35 sampled snapshots (design rule 11/03: cairo in C++) |

Known gaps (the parity runs cannot see them; they matter for a live C++ run):
- the Finviz quote store fallback of `quotes.resolve_bars` is a run input (run_inputs.finviz_fallback: the quote-store
  bars of each pick whose intraday request failed or came back empty, extrapolated or not);
- `toxicity.reverse_split` reads Last_Split_Date, which no SIP row carries today ('?' only);
- the short lists (`short_top` > 0) are not ported (no production core uses them);
- charts are drawn with cairo + pango (`sip_run_plot.h`: matplotlib's geometry, DejaVu Sans), not byte-identical to
  matplotlib's PNGs. Known: a pick whose session has one bar so far (the first minutes of pre-market) gets its window
  labels inside the plot, where matplotlib puts them above it (its y limits at label time), so its PNG is shorter.
  `--no-charts` skips them (the byte parity stages use it; `--stages ...,charts` compares with charts on).

Tests: `python3 -m unittest tests.test_sip_run_cpp` (python/osa_sip).

## Parking the routine Python shadow

design rule 2026-11-04: "park the python shadow as it will only be for DEV work once complete". With the file
`$OSAvar/osa_sip_run_cpp/shadow_parked` (or OSA_SIP_SHADOW=parked), a production run whose C++ publish succeeded stops
right after its Python input gather: no shadow outputs, no file parity (production.jsonl records `"shadow": "parked"`),
the run's settings record still written. When the C++ publish fails, the run goes on as before and the Python fallback
publishes (replay of the run's snapshot). Park: `touch $OSAvar/osa_sip_run_cpp/shadow_parked`; rollback: remove it
(the next run reads it). osa_ctl shows the state as an INFO row.
