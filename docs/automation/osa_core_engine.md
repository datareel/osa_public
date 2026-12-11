# OSA core engine (DataReel bar store + resident evaluators)

The SIP model's per-ticker scoring, run resident for every core, from a DataReel bar store, with params read live and
a hot update of one core at a time. Design: https://claude.ai/artifact/4bAAKTu6i7xCgFkSQ7jMVu

osa_public is the Python development model (osa_prod docs/DEVELOPMENT_MODEL.md): here the evaluator is Python
(`python/osa_sip/osa_sip/osa_core_eval.py`, started through `automate/osa_core_eval.sh`), with the same command line,
files and rows as osa_prod's C++ `cpp/bin/osa_core_eval`, its production twin. It reads the bar store through the
store's own reader (`cpp/bin/osa_market --export`; the DataReel store has no Python API). The C++ figures in the
table below are osa_prod's; the Python evaluator scores about 35 ms per ticker (300 tickers in ~10 s a pass).
tests/test_core_engine.py `CppParity` checks the two give the same rows on every field when osa_prod is built
(`$OSA_PROD_REPO/cpp/bin`, default `~/git/osa_prod/cpp/bin`; skipped otherwise).

## Why

A SIP run is a one-shot Python batch: it fetches, scores every ticker from its full history, writes and exits.
Nothing in it can be stopped part way, settings bind at start, and every core added costs ~16 ms of CPU per
ticker per pass. The engine keeps the scoring running all the time instead:

| | Python SIP run | Core engine |
|---|---|---|
| Score 300 tickers | 4.9 s CPU (16 ms each) | 0.16 s with JSON parsing; 50 tickers from the store in 18 ms |
| Stop | waits for the run (up to `--wait` 300 s) | SIGTERM ends it between tickers: 0.1 s |
| New params | next run, after a restart for unknown keys | next pass; a bad file is refused, the last good one stays |
| Update one core | `osa_update.sh` stops everything | `osa_core_engine.sh swap CORE BINARY`: only that core's process |

Measured in a 4-core cloud sandbox on synthetic data (tests/test_core_engine.py); repeat on the workstation.

## Pieces

| Process | What | Files |
|---|---|---|
| `feed` (Python, `osa_sip.market_feed`) | daily history once a day, the last 5 days every 60 s (today provisional), profile + news counts every 15 min and at once when a SIP run saved a newer Finviz profile table (the feeder reloads it), for the last SIP run's tickers (+ `market/inputs/extra_symbols.txt`); same provider and caches as the SIP run (Alpaca SIP first, Yahoo backup) | `$OSA_DATA/market/feed/<day>/bars.jsonl`, `$OSA_DATA/market/inputs/inputs.json` |
| `market` (C++, `cpp/bin/osa_market --follow`) | the one writer of the bar store: follows the feed (inotify), upserts each bar (a provisional bar is replaced by the newer version, never replaces a final one), one journal transaction per batch | `$OSAvar/osa_market/daily/{bars.gxd,by_key.btx,bars.jnl,commit.bin}`, `minute/<day>/`, `sources.json` |
| `<core>` (Python, `automate/osa_core_eval.sh --core X --follow` = `python -m osa_sip.osa_core_eval`) | one per core in `cores.txt`; a pass whenever the store commits, the inputs or the params change (or every 60 s); a pass writes every row whole | `$OSAvar/osa_core_engine/<core>/{params.json,rows.jsonl,status.json,heartbeat}` |

DEV (osa_public, 12/04/2026): the engine's own state is DEV's. `<engine>` below is `$OSA_DEV_DATA/var/osa_core_engine`
(`~/osa_public_data`; the script exports it to the evaluators as `OSA_CORE_ENGINE_DIR`, python/osa_devdb.py
`engine_dir`): `cores.txt`, `engine.off`, `run/*.pid`, `sip_engine_mode` and each core's `params.json`, `rows.jsonl`,
`status.json`, `heartbeat`, `engine.lock`; the logs are `$OSA_DEV_DATA/logs/osa_core_engine*.log`. Where this page
says `$OSAvar/osa_core_engine`, osa_public reads `<engine>`. The evaluators only read the main root (the bar store,
the feeder's inputs). The two processes that write the main root start only when the data flags
(automate/osa_data_flags.sh) name this repo: `feed` needs `flags/primary_download` and `flags/writers/market`,
`market` needs `flags/writers/var`; a refused one is skipped with a log line (exit 0). A core with no params of its
own gets a copy of production's (`$OSAvar/osa_core_engine/<core>/params.json`, read only) when it starts;
`<engine>/main/params.json` is where a DEV promotion carries the production core's params (cores/promote.py), and
the SIP runs (model_params.py) read DEV's file, else production's.

The store is the osa_ingest pattern: fixed 88-byte bar objects in a `gxDatabase`, a `gxBtree` keyed (ticker, kind,
time), the DataReel 7.2+ write-ahead journal (a batch is all in or all out), and a seqlock commit block that readers
check before and after a read (no reader locks).

`osa_core_lib.h` is a port of `pipeline.analyze_ticker`'s model part: `indicators.calculate_indicators`,
`signals.measure / score / plan / reasons` and `daytrade.daily_profile`, keeping pandas' `ewm(adjust=False)` NaN
rules, `rolling` min_periods, `quantile` 'linear' and Python's rounding and formatting. The Python code stays the
reference: `tests/test_core_engine.py` checks 95 histories field by field (1e-9 relative, text exact) and a full
SIP run in `use` mode against one that scores everything itself.

## Params (the core's rules, live)

`$OSAvar/osa_core_engine/<core>/params.json`: every score step and threshold (`osa_core_eval.sh --defaults` prints
them all with today's values). The evaluator re-reads it when the file changes (and on SIGHUP). A file that does not
parse or has a bad value is refused and logged, and `status.json` shows `params_error`; the last good params stay
in use. Unknown keys are kept and listed (`params_unknown_keys`), never fatal, so a setting can ship before the code
that reads it. The first SIP run with the bridge on writes the file from its own settings when there is none.

    osa_core_engine.sh params main --show
    osa_core_engine.sh params main --check new.json
    osa_core_engine.sh params main --set new.json      # checked first; previous kept as params.json.prev

## Hot update of one core

    osa_core_engine.sh swap personal /path/to/candidate        # the Python evaluator: a script that runs
                                                               # osa_sip.osa_core_eval (automate/osa_core_eval.sh or a copy)

DEV (12/04/2026): only the Python evaluator is taken, the one that keeps its state in `OSA_CORE_ENGINE_DIR` (DEV's
engine). A compiled evaluator, such as osa_prod's C++ `cpp/bin/osa_core_eval`, ignores `OSA_CORE_ENGINE_DIR` and would
write the main root's var, so it (or a script that starts one) is refused before anything runs: one `ERROR - swap
CORE: ...` line, exit 64, nothing changed.

The candidate runs one pass beside the running evaluator (same bars, inputs and params, its own output folder).
When its rows are the same as the running core's on the same bars it replaces that core's process (stop 0.1 s, start);
when they differ nothing changes unless `--force` (a change of rules is the point). The binary goes to
`<core>/bin/osa_core_eval` (the candidate program), the previous one is kept: `osa_core_engine.sh rollback personal`. No other core, the
feed, the store, the SIP manager or the trader is touched.

## The SIP run bridge (`OSA_SIP_ENGINE`)

| Value | The SIP run |
|---|---|
| `off` (default) | as before |
| `shadow` | scores every ticker itself, then writes `screeners/sip/engine/engine_parity_<stamp>.json`. `basis: same_inputs` (11/10): `checked`, `matched`, `diffs` are the run's rows against `osa_core_eval --batch` on the very bars, profile and news the run scored on (`pipeline.ANALYSIS_INPUTS`), so a diff there is a model difference. The resident engine's rows (bar store bars, the feeder's last news / profile) are classified: `skipped` (another poll of the last bar), `inputs` (news / profile differ), `bars` (model fields differ while the same-inputs row matches: the bar store's history is not the run's, e.g. float32 vendor prices or a bar one history lacks), and `resident` keeps the plain comparison. Without the binary or the inputs the resident comparison is the check (`basis: resident`) |
| `use` | a ticker whose engine row is fresh (pass < `OSA_SIP_ENGINE_MAX_AGE`, 180 s) and was scored on the run's own daily bars (`engine.same_bars`: the same last bar, close and volume, the 20 bars before it and the year's range, so an older poll of the forming bar or a revised past volume never gets in) with the same news and profile the run sees takes the engine's model part (`Engine` column); any other ticker is scored in Python as always. (The C++ production run scores with the engine's library, `osacore::analyze`, on the run's own bars and inputs: it is already the same model on the same inputs.) The parity file is written for the rest |

Switch it with `osa_core_engine.sh bridge off|shadow|use` (the file `$OSAvar/osa_core_engine/sip_engine_mode`, read
by every run: nothing restarts); `OSA_SIP_ENGINE` in a run's environment wins over the file. The core is
`OSA_SIP_ENGINE_CORE`, else `OSA_CORE`, else `main`. Snapshot (shadow-core) runs never use it.

## Commands

    osa_core_engine.sh start|stop|restart [all|feed|market|CORE ...]
    osa_core_engine.sh status [--json]
    osa_core_engine.sh ensure                 # cron, every minute: start what is missing, restart a hung evaluator (heartbeat > 180 s)
    osa_core_engine.sh reload CORE            # SIGHUP: params now
    osa_core_engine.sh on | off               # off: ensure starts nothing
    osa_core_engine.sh on CORE | off CORE     # one core's evaluator (eval.off; core-update uses it)
    osa_core_engine.sh cores                  # the engine's cores
    osa_market --stats | --dump TICKER [--minute DAY] | --export --tickers A,B | --rebuild
    osa_core_eval.sh --core X --once [--output DIR] | --batch FILE | --defaults

Cron (OSA block, after the shadow week):

    * * * * *  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_core_engine.sh || exit 0; ~/git/osa_public/automate/osa_core_engine.sh ensure

## Updates (osa_update.sh)

Every engine process is a resident daemon that is **safe to abort** (not must-finish): an evaluator stops between
tickers on SIGTERM and only ever replaces `rows.jsonl` whole; the market writer finishes its batch and closes the
store (each batch is one journal transaction, all in or all out, even on SIGKILL); the feeder's files are rebuilt
from the provider. So:

| | What happens to the engine |
|---|---|
| `osa_update.sh stop` | cron is paused first (the ensure line too), then after the jobs `osa_core_engine.sh stop <running>` (SIGTERM, SIGKILL after 10 s); what ran is recorded in `$OSAvar/osa_update/engine.stopped` |
| `osa_update.sh start` | after cron is resumed: `osa_core_engine.sh ensure` (honours `engine.off`, `eval.off` and the node gate); `--no-restart`: the un-paused ensure line starts it within a minute. A Python pull reaches the feeder this way |
| `osa_update.sh core-update --core X` | when X is in `cores.txt`: `osa_core_engine.sh off X` (`X/eval.off`: the shared ensure line leaves X alone), X's evaluator stopped with X's managers, then `on X` + `start X`. The feeder, the market writer, the other evaluators and the ensure line keep running |
| `osa_ctl.sh check / jobs / params`, `osa_param_check.sh` | processes, heartbeats, params refused / unknown keys, the bridge mode, the bar store's commit block (writer heartbeat, last bar), the newest parity report (age, mismatches); engine params are all HOT (the next pass) |

Code classification (`hot_reload.CODE_TABLE`): `engine.py`, `market_feed.py`, `osa_core_engine.sh`,
`osa_core_eval.py`, `osa_core_eval.sh`, `cpp/osa_market/*` are **shared** (a full update): one feeder and writer for all cores, one
evaluator build, `engine.py` imported by every SIP run. One core's evaluator is updated without a pull by
`osa_core_engine.sh swap X PROGRAM`. The C++ store writer runs a binary built on the node, so a pull never makes them
stale; a rebuild under a running one does (`/proc/<pid>/exe` deleted): `osa_param_check.sh stale` names it.

Cancel (osa_sip/cancel.py): a SIP run stopped while the bridge is on writes no parity report and no params file;
the cancel checks are the same for a row taken from the engine as for one scored in Python.

## Cut over (the plan's gates)

1. Build and start (`market`, `feed`, `main`), then `osa_core_engine.sh bridge shadow`.
2. 5 sessions of parity files with `matched == checked` (a few `skipped` for the bar of the minute are expected).
   With `basis: same_inputs` that is the model gate. `bars_differ` > 0 is a data gate before `use`: `same_bars`
   checks the last bar, the 20 before it and the year's range, not an older bar, so `use` would take such an engine
   row (ADX / RSI / MACD off in the 7th digit, scored on the store's history instead of the run's).
3. `osa_core_engine.sh bridge use`: the run takes the engine's rows; Python stays the fallback for any ticker the engine
   lacks or scored on other inputs.
4. Dev cores one at a time (cores.txt + their params), each with its own parity week.

## Not in this version

The feeder writes intraday bars (`settings.intraday_interval`, extended hours: the whole `intraday_period` on the
first poll of a day, then today's, final once the bar's interval ended) as `"k":"m"` lines, for the candidates and
the movers files; osa_market stores them per day and replaces a provisional bar. The day trade lists
(`daytrade.build`, `session_list`: intraday bars, gainer and news slots, regression adjustments) are still built
by the Python run from the rows; they are the next stage to port, on the same store.
