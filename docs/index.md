# OSA public documentation

The manual of the public Python twin of OSA, the Open Stock Analysis engine. Each page says what the twin does,
which files it reads and writes, and what it leaves out.

Production engine: [the engine's documentation](engine/index.md)

The twin mirrors the engine module by module. It reads the same files, writes the same files and keeps the same
rules, so the engine's rules can be read, run and tested in plain Python. It is a development copy: it does not
trade, it makes no network call by default and it calls no AI model.

## Where to start

- [Two code bases](overview.md): developers use the Python code; production environments on cloud servers use the
  C++ code. What each one is for, and how they are tested against each other.
- [Getting started](getting_started.md): install, the data folders, the two command line programs and the tests.
- [Developer workflow](developer_workflow.md): making a change, checking it against a built engine, and moving it
  between the two code bases.
- [Operations](operations.md): the manager, a trading day and the daily checks, as the twin runs them.
- [Testing](testing.md): the test suite, the synthetic fixtures and the guard tests.

## The pages

| Group | Pages |
|---|---|
| Cores | [Cores](cores.md), [Core settings](core_settings.md), [Manual switches](manual_switches.md), [AI cores](ai_cores.md), [Ticker cap](ticker_cap.md), [Brokers](brokers.md), [Live path](live_path.md) |
| Manager | [Manager and jobs](manager_jobs.md), [Health](health.md), [Readiness](readiness.md), [Reports](reports.md), [Audit trail](audit.md), [Window models](gui.md) |
| Data | [Data providers](data_providers.md), [Market data](market_data.md), [News service](news_service.md), [SIP plan](sip_plan.md), [SIP pages](sip_pages.md), [SIP charts](sip_charts.md), [SIP confidence](sip_confidence.md), [Hold plans](hold_plans.md), [Lists](lists.md), [Running your own data feed](own_data_feed.md) |
| Files and memory | [Inputs](osa_inputs.md), [Outputs](osa_outputs.md), [Memory](memory.md), [Memory store](memory_store.md), [Memory replication](memory_replication.md), [Replay archive](replay_archive.md), [Takeover](takeover.md), [What only the engine does](engine_only.md) |

## Words used on these pages

- **The engine**: the C++ code base (osa_prod), the program this twin mirrors. Its results are the reference the twin is tested
  against.
- **The stock project**: the older stock program whose files the engine and the twin read.
- **A core**: one trading account with one model and one config file, `cores/<name>/core.json`.
- **SIP**: stocks in play, the day trade plan. **TAM**: the swing trade model. **FAM**: the long hold model.
- **Virtual**: a trade on the twin's own simulated account, filled on recorded bars. The twin has no other kind.
- **Saved answer**: a provider's response saved to a file. Every data provider in the twin reads saved answers.
- **Code name**: the public name a core is shown under on the website. A core's own folder name is never published.

## What the twin is not

- It does not trade. It has no broker and loads no keys.
- It makes no network call by default. A command given `--live` refuses, with one opt-in exception: the twin's own
  data feed (`python/osa/data/feeds/`) fetches with your own keys into its own data folder, only behind four gates
  ([Running your own data feed](own_data_feed.md)).
- It writes only inside its own data folder, `OSA_PUBLIC_DATA`, or the system's temporary folder.
- It calls no AI model. An AI core replays recorded decisions, or a stub answers with no trades.
- It is source code only. No binaries are released, and nothing in it is trademarked.

> **Note:** This is not financial advice. The twin is software for data analysis and education.
