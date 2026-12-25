# Architecture

osa_public is the stock engine as a set of small Python packages, each with one job. It mirrors the engine module
for module. The rule is **one place for each thing**: typed state, every setting checked on load, one file writer,
one alert path, one audit path, and a test before a change.

This page is the map. Each part's own page in [docs/](docs/index.md) has the details.

The tree holds both code bases: `python/` the Python one (this page), `osa_prod/` the C++ engine it mirrors
(`osa_prod/cpp/` the sources and tests, `osa_prod/automate/` the scripts, `osa_prod/COPY_REVISION` the production
commit the copy came from), as the OCA and OOA public trees keep `oca_prod/` and `ooa_prod/`. One set of `etc/`,
`cores/`, `docs/` and `tests/fixtures/` at the root is read by both.

## The packages

Source is under `python/osa/`. Each package has one responsibility; nothing else does its job.

| Package | Its one job | Doc |
|---|---|---|
| `core/` | value types (prices in 1/10000 dollar, UTC seconds), `json_io` (the one reader and atomic writer, with the write guard), the output root, the pandas-compatible CSV writer | [Outputs](docs/osa_outputs.md) |
| `calendar/` | the one US Eastern market calendar (sessions, holidays, early closes) and the one macro events calendar | [Core settings](docs/core_settings.md) |
| `settings/` | a core's typed `core.json` and its loader: every key a field with a kind and a range | [Core settings](docs/core_settings.md) |
| `broker/` | orders, fills and the `VirtualBroker` (fills on 1-minute bars) | [Brokers](docs/brokers.md) |
| `store/` | the market source (the stock project's files or a fixture), the options lean reader, the record store | [Inputs](docs/osa_inputs.md), [Memory store](docs/memory_store.md) |
| `trading/` | a core's session (books, cash, the risk gate, the journal, recovery), the shared executor, the strategy interface, the per-ticker cap | [Cores](docs/cores.md), [Ticker cap](docs/ticker_cap.md) |
| `cores/` | the models (sip_rules, simple_rules, ai_trader, the edge_rules stub), the core host, the day runner, trade memory, the AI memory, the regime, manual orders | [Cores](docs/cores.md), [AI cores](docs/ai_cores.md) |
| `hold/` | the TAM / FAM / hold_ai cores: the plan book reader, the hold book, the hold models, the daily steps | [Hold plans](docs/hold_plans.md) |
| `data/` | the data services: the provider chain, news, the news calendar, market data, the SIP plan, the TAM / FAM plan runs, the lists, the TAM report | [Data providers](docs/data_providers.md) |
| `charts/` | the chart settings and the retention rule; the SIP charts and timelines drawn as SVG (standard library only) | [SIP charts](docs/sip_charts.md) |
| `manager/` | the manager's cycle, the job scheduler, health checks, the one alert path and its phone pushes (`alert_push`, to the file outbox), the file outbox, the ledger export | [Manager and jobs](docs/manager_jobs.md), [Health](docs/health.md) |
| `report/` | scorecards, the go-live gate, auto pause, the regime and readiness guards, the production review, the daily and trade reports | [Reports](docs/reports.md) |
| `ready/` | `osa ready`, the daily readiness check | [Readiness](docs/readiness.md) |
| `admin/` | the operator's commands over the cores: `osa status`, `osa order`, `osa core create / preset / preset-save`, `osa journal export` | [Core administration](docs/engine/core_admin.md) |
| `archive/` | the replay archive: the SIP run-input sets kept by the engine's retention rules (a dry run unless `--run`) | [Replay archive](docs/replay_archive.md) |
| `audit/` | the one audit path and its hash-chained day files, the anchoring | [Audit trail](docs/audit.md) |
| `export/` | the site export (code names only, never a replay day) | [Outputs](docs/osa_outputs.md) |
| `live/` | the HALT kill switch | [Live path](docs/live_path.md) |
| `gui/` | the window models: data in, rows out, no toolkit | [Window models](docs/gui.md) |
| `cli/` | the programs `osa` and `osa_services` | [Getting started](docs/getting_started.md) |

## Which package uses which

The lower packages never import the higher ones:

```text
core
calendar ........ core
settings ........ core, calendar
broker, store ... core, calendar
trading ......... broker, store, settings
cores ........... trading (and below)
hold ............ cores (and below)
live, export .... core, calendar, trading / settings
report .......... cores, trading, manager.alerts
manager ......... cores, hold, report, live, audit
data ............ core, calendar, store, charts, manager.alerts
ready ........... manager, report, data, export
gui ............. everything, read only
cli ............. everything
```

## Data flow

```text
  the stock project's files (read only)        the twin's data services (saved answers only)
  bars, plan CSVs, plan books                   news, market, SIP plan, TAM / FAM plans, lists
               |                                             |
               v                                             v
        MarketSource / the hold plan reader            the output root (staging)
               |
               v
  osa manager: the core host re-reads core.json, then each core's minute or step
               |
               v
  Session: the risk gate -> VirtualBroker (fills on bars) -> journal.jsonl
               |
               v
  reports, gate files, the audit trail, the site export
```

## The rules every package keeps

- **One file writer.** Every write goes through `python/osa/core/json_io.py`, which refuses any path outside
  `OSA_PUBLIC_DATA` or the temporary folder. Writes are atomic (temp file, fsync, rename) or JSON lines appended
  under a lock.
- **Integer prices.** Prices are whole numbers of 1/10000 dollar inside the trading code, so a replay gives the same
  answer on every machine. Contract files keep the provider's numbers as given.
- **Inputs first.** Each minute's inputs (bars, plan rows, AI replies) and each hold step's inputs are written before
  they are applied, so a restart rebuilds the day with the same code and gets the same answer.
- **A config change never needs a restart.** The core host re-reads each `core.json` every cycle by content hash. A
  refused file keeps the last good config.
- **A missing input is never a refusal reason by itself.** An absent options lean, a stale news view under the
  `allow` policy, or a switch with no bars yet lets the entry through; the decision says so.
- **One alert path, one audit path.** Every alert is one line of `var/alerts.jsonl`; every auditable event goes
  through `audit.emit()`. Neither ever stops trading.
- **Byte-equal contract files.** A file another program reads is written byte for byte as the engine writes it,
  checked by a parity test on synthetic fixtures.
- **No trading, no AI call, and no network or keys by default.** Every provider reads saved answers; the guard tests
  keep network modules and market-data hosts out of the source, except in the opt-in own data feed
  (`python/osa/data/feeds/`, [Running your own data feed](docs/own_data_feed.md)).

## Programs

| Program | What it is |
|---|---|
| `osa` | the command line: manager, status, check, cores, replay, ready, report, core, order, journal, jobs, feeds, alerts, broker, memory, ai memory, audit, export, regime, daily, calendar, repo-dir (`osa help` lists them) |
| `osa_services` | the data services, one run per call: news, market, sip, hold, lists, archive, providers, repo-dir (`osa_services help` lists them) |
| `PYTHONPATH=python python3 -m osa.data.market.store` | the market store reader other programs use |
| `tools/docs/build_docs.py` | builds the HTML manual from `docs/*.md` |
