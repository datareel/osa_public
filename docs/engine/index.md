# The production engine (C++)

The C++ code base (in `osa_prod/` of this source tree: the sources in `osa_prod/cpp/`, the scripts in
`osa_prod/automate/`), is the OSA stock trading engine that runs for real: the cores, the manager, the data
services, the broker path, the reports and the website export, all as one set of small C++17 modules.

Python twin: [index](../index.md)

Paths and commands on these pages are relative to `osa_prod/`, and the commands run from inside it: `cpp/` the
sources, `automate/` the scripts, `cpp/build` the build and `cpp/bin` the programs. The shared `etc/`, `cores/`,
`docs/` and `tests/fixtures/` are at the repository root (`../` from `osa_prod/`); the engine finds them through the
repository root it was configured from.

## What it runs

| Part | What it does | Page |
|---|---|---|
| the cores | SIP day trade cores (rules and simple rules, long and short lists), TAM swing and FAM long hold cores, and the AI Trader cores, all behind one core interface | [Cores](cores.md) |
| the manager | one long-running process, `osa manager`: every core minute by minute, the scheduled jobs, the health checks, the day end | [Manager and jobs](manager_jobs.md) |
| the data services | news, market data, the SIP plan, the TAM / FAM plans, the lists, behind one provider chain per data type | [Data providers](data_providers.md) |
| the broker path | the virtual broker for every core, and for a promoted core a broker account behind the live limits, the LiveGuard and the kill switch | [Brokers and the live path](brokers_live_path.md) |
| the checks | the daily readiness check, health flags, one alert file, scorecards and the go-live gate | [Readiness](readiness.md), [Health and alerts](health_alerts.md), [Reports](reports.md) |
| the records | per-core journals, the hash-chained audit trail, the trade memory and each AI core's memory | [Audit](audit.md), [Memory and replication](memory_replication.md) |
| the outputs | the SIP site pages and charts, the `/stocks` site file, the files other programs read | [Site export](site_export.md), [File contracts](file_contracts.md) |
| the screeners | one active screener, the rules screener or an AI agent's, under one request lease | [Screeners](screeners.md) |
| the edge cores | two private virtual day cores, shipped as stubs | [Edge cores](edge_cores.md) |
| the technical entry checks | a day rules core's new buy held until the stock's charts agree (all off as shipped) | [Technical entry checks](tech_checks.md) |
| the manual switches | rules of the day rules cores that are off unless turned on by hand per core, and the dated items | [Manual switches](manual_switches.md) |
| the standby | a second computer kept ready to take the engine over, and the way back | [The standby computer](standby.md) |
| Level 2 | the order book as an entry check (shadow by default) and as AI context | [Level 2](level2.md) |
| the operator commands | `osa status`, new cores, presets, the journal export, orders from the command line, the loss review | [Operator commands](core_admin.md) |
| the learning database | what the program did and what came of it, as tables an AI core may read | [Learning database](learning_db.md) |
| the windows | the cockpit, the SIP window, the news window, the manual trade window and the launcher | [Windows](windows.md) |

## Which code base to use

Developers use the Python code base, osa_public: it is readable, needs only the Python standard library, trades
virtual only and makes no network call by default. Production servers run this C++ code base. The Python code is checked byte
for byte against the C++ programs on synthetic fixtures, so a rule read in one is the rule run by the other.

## The modules

Source is under `cpp/src/`. Each folder is one static library with one job.

| Module | Its job |
|---|---|
| `core/` | value types (prices as whole numbers of 1/10000 dollar, UTC seconds), the one JSON reader and atomic writer, the output root, the pandas-compatible CSV writer |
| `calendar/` | the one US Eastern trading calendar (sessions, NYSE holidays, early closes) and the macro events calendar |
| `settings/` | the typed core config (`core.json`) and its loader |
| `broker/` | orders, fills, the `Broker` interface and the virtual broker |
| `store/` | the market source (the bar and plan files, or a recorded fixture), the options lean reader, the record database of the memories and its replication |
| `trading/` | the Session (books, cash, the risk gate, the journal, crash recovery), the Executor, the Strategy interface, the per-ticker cap |
| `cores/` | the models, the core host (loads and reloads core.json), the day runner, the trade memory, the AI memory, the regime function, manual orders, the edge rules, the market table and Level 2 context |
| `hold/` | the TAM / FAM / AI hold cores: the plan book reader, the multi-day book, the morning and evening steps |
| `live/` | live limits, promotion, the LiveGuard, the kill switch, the broker as order venue |
| `brokerapi/` | broker accounts behind one interface (trading calls only) and the one HTTPS transport |
| `manager/` | the manager cycle, the job scheduler, health checks, the one alert path |
| `admin/` | the operator commands: status, core create and presets, the journal export, command line orders, the loss review |
| `learn/` | the learning database and `osa_learn` |
| `report/` | the scorecards, the production core review, the go-live gate, the regime and readiness guards, the trade report |
| `ready/` | the daily readiness check |
| `audit/` | the one audit path and its hash-chained day files |
| `export/` | the website's `/stocks` file |
| `data/` | the provider chain and the data services: news, market, SIP plan and pages, TAM / FAM plans, lists |
| `charts/` | the SIP charts and timelines (cairo and pango) |
| `gui/` | the windows and their tested models |
| `api/` | the programs `osa`, `osa_services` and `osa_market` (and `osa_learn` in `learn/`) |

The record database under the memories is the DataReel object database, vendored in `cpp/3plibs/datareel`.

## Programs

| Program | What it is |
|---|---|
| `cpp/bin/osa` | the command line and the manager ([CLI reference](cli_reference.md)) |
| `cpp/bin/osa_services` | the data services, one run per call |
| `cpp/bin/osa_market` | the bar reader other programs run by name |
| `cpp/bin/osa_learn` | the learning database ([Learning database](learning_db.md)) |
| `cpp/bin/osa_cockpit`, `osa_sip`, `osa_news`, `osa_manual_trade`, `osa_launcher` | the windows (only with a static wxWidgets build) |
| `automate/osa_build.sh` | build and run the test suite |
| `automate/osa_maint.sh` | log rotation, archive, purge and memory backup, inside the data root only |
| `automate/osa_replay_archive.sh` | the replay archive |
| `automate/osa_takeover.sh` | the hand-over from the older stock program (dry run by default); the operator's script, not in the public tree |
| `automate/osa_ready_policy.py` | the readiness rules script the readiness jobs run |
| `automate/osa_upload.sh` | the website upload (a dry run by default; uploads with `--run` once `upload.env` is set) |

## Data flow

```
  bar, plan and plan-book files            the data services (when they own the feeds)
               |                                         |
               v                                         v
          market source / hold plan source  <-  the output root
               |
               v
  osa manager: the core host re-reads core.json, then each core's minute or step
               |
               v
  Strategy (rules | simple rules | AI Trader | TAM | FAM | AI hold)
               |  entries, exits
               v
  Session risk gate -> Executor -> broker (virtual, or a promoted core's account behind the LiveGuard)
               |
               v
  journal, decisions and inputs per core and day; the audit day files
               |
               v
  trade memory, AI memory -> reports, gate files, alerts -> site export, windows
```

## The rules that keep it simple

* **One place for each thing.** The calendar, JSON and atomic writes, orders and fills, the risk gate, position
  management, the core host, the alert path, the audit path and the provider chain each exist once.
* **Config changes on the next cycle, never a restart.** Every cycle the core host compares each core.json's content
  hash; a valid change applies at once, a bad one keeps the last good config ([Configuration](configuration.md)).
* **One poller per provider.** No fetch runs unless the hand-set feeds owner file names the engine, the job is
  enabled and the command was given `--live` ([Data providers](data_providers.md)).
* **Typed settings.** Unknown keys, wrong kinds, out-of-range values and anything that looks like a credential are
  refused on load, in every config file.
* **Fail-safe inputs, visible failures.** A missing input is reported, never a refusal reason by itself; a failing
  job, a hung service and a core that refuses every entry are flagged and alerted once.
* **Virtual unless the gate is opened by hand.** Paper and live need a limits file, a promotion record and a switch
  that no code writes ([Brokers and the live path](brokers_live_path.md)).
* **Tests are the gate.** The CTest suite must pass before any install ([Testing](testing.md)).

## Pages

* Start: [Install and build](install_build.md), [Deployment](deployment.md), [Configuration](configuration.md),
  [CLI reference](cli_reference.md)
* Trading: [Cores](cores.md), [Technical entry checks](tech_checks.md), [Manual switches](manual_switches.md),
  [Level 2](level2.md), [Virtual fills](virtual_fills.md),
  [Brokers and the live path](brokers_live_path.md)
* Running: [Manager and jobs](manager_jobs.md), [Health and alerts](health_alerts.md), [Readiness](readiness.md),
  [Reports](reports.md), [Audit](audit.md), [Takeover and operations](takeover_operations.md),
  [Retention and the replay archive](retention_replay_archive.md), [The standby computer](standby.md)
* Data: [Data providers](data_providers.md), [Market data](market_data.md), [News](news.md), [Lists](lists.md),
  [SIP plan](sip_plan.md), [SIP pages](sip_pages.md), [SIP charts](sip_charts.md),
  [SIP confidence](sip_confidence.md), [Hold plans](hold_plans.md)
* Files and memory: [File contracts](file_contracts.md), [Site export](site_export.md),
  [Memory and replication](memory_replication.md), [Windows](windows.md)
* Quality: [Testing](testing.md)
