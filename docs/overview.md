# Two code bases: what each is for

Developers use the Python code; production environments on cloud servers use the C++ code. OSA ships two code bases
that follow the same rules and write the same files: the C++ code base (osa_prod), the production engine, and the
Python code base (osa_public), its readable twin.

## Where the source lives

Both code bases are in this one source tree:

| Folder | What |
|---|---|
| `osa_prod/` | the C++ code base (osa_prod), as the OCA and OOA public trees keep theirs in `oca_prod/` and `ooa_prod/`: `osa_prod/cpp/src` the engine, `osa_prod/cpp/tests` its test suite, `osa_prod/cpp/prompts` the prompts, `osa_prod/cpp/3plibs` the vendored libraries, `osa_prod/automate/` its scripts (build, maintenance, the replay archive, the upload), `osa_prod/COPY_REVISION` the production commit the copy came from. Built from inside `osa_prod/` into `cpp/build`, the programs in `cpp/bin` ([Install and build](engine/install_build.md)) |
| `python/osa/` | the Python code base (osa_public): the twin's package `osa`; its tests are in `python/tests/`, its `pyproject.toml` in `python/`. The programs stay `osa` and `osa_services`, as in C++. Developers work here ([Developer workflow](developer_workflow.md)) |
| `tests/fixtures/` | the synthetic fixtures both code bases are checked against |
| `cores/`, `etc/` | the cores and the configuration files, one set read by both code bases (the engine finds them through the repository root) |
| `docs/` | this manual |

## Which one to use

| You want to | Use |
|---|---|
| run the cores for real: paper or live trading through a broker, the market-data feeds, the website files | the C++ code base (osa_prod), on a server ([Deployment](engine/deployment.md)) |
| read how a rule works, step through a trading day, review a change | the Python code base (osa_public) |
| try a change to a rule before it goes into production | the Python code base first, then the C++ code base ([Developer workflow](developer_workflow.md)) |
| run tests on a laptop with nothing but Python installed | the Python code base |
| fetch fresh data on your own machine, with your own keys, where no engine owns the feeds | the Python code base's own data feed ([Running your own data feed](own_data_feed.md)) |
| check that a change in one code base did not move the other | the parity tests ([Testing](testing.md)) |

The two are not alternatives for the same job. The C++ code base is the program that runs; the Python code base is
the copy you read, test and change first.

## The C++ code base (osa_prod): the production engine

The engine is the program that runs the cores every trading day on a server. It is the one that touches the outside
world:

- **Trading.** Each core runs virtual, paper or live. Paper and live orders go to a broker through its API, behind
  the risk gate, the go-live gate and the HALT kill switch ([Brokers and the live path](engine/brokers_live_path.md)).
- **Market data.** When the engine owns the feeds it polls the data providers: quotes, bars, snapshots, screeners,
  fundamentals and news, through provider chains with fallbacks and alerts ([Data providers](engine/data_providers.md)).
- **The manager and the scheduler.** One manager process runs the cores' minutes, starts the jobs of
  `etc/jobs.json` on the market calendar, restarts services and raises health flags
  ([Manager jobs](engine/manager_jobs.md)).
- **Charts.** The SIP charts and timelines are PNG files drawn with cairo and pango ([SIP charts](engine/sip_charts.md)).
- **The website files.** The site export writes the public status file of every core, by code name only
  ([Site export](engine/site_export.md)).
- **Takeover.** A one-time, owner-run hand-over moves the feeds, the outputs and the trading from the older stock
  program to the engine, with an undo ([Takeover and operations](engine/takeover_operations.md)).
- **The record database and replication.** The cores' memories live in a record database with nightly backups, and
  a standby node can receive a copy ([Memory and replication](engine/memory_replication.md)).

## The Python code base (osa_public): the twin

The twin is the same engine written as plain Python packages, one module for each engine module, using the standard
library only. It is for learning, review, development and testing:

- **Virtual only.** A core that is not virtual is refused. There is no broker connection and no order leaves the
  program.
- **No network by default.** Every data provider reads saved answers from files. The one exception is opt-in: the
  twin's own data feed (`python/osa/data/feeds/`) can fetch market data, news and the calendar with your own keys into its
  own data folder, only when all four of its gates are open ([Running your own data feed](own_data_feed.md)). A
  guard test fails if a network module is imported anywhere else.
- **One data folder.** Every file it writes goes under `OSA_PUBLIC_DATA` (or the temporary folder in tests). The
  folders of the stock project and the options project are read only.
- **Checked against the engine.** Its outputs are compared byte for byte with the engine's on synthetic fixtures,
  so a reader can trust that the Python rule is the engine's rule.

## Module by module

| Module | C++ role (osa_prod) | Python role (osa_public) | Parity |
|---|---|---|---|
| `core` | prices, file reader and atomic writer, output root, CSV writer | the same | unit tests; the CSV writer is pinned by the data parity tests |
| `calendar` | trading days, holidays, early closes, sessions, macro events | the same | unit tests |
| `settings` | the typed `core.json` loader | the same; the AI backend is `live`, `api`, `recorded` or `stub` (`live` and `api` run as a stub: the twin calls no AI model) | unit tests |
| `broker` | broker APIs for paper and live, the virtual broker | the virtual broker only | unit tests; no broker API |
| `store` | market source, options lean, record database | the same readers; a JSON Lines record store | unit tests |
| `trading` | session, risk gate, executor, per-ticker cap | the same | unit tests |
| `cores` | SIP and simple rules, the AI Trader, trade and AI memory | the same; private rule cores ship as stubs | unit tests |
| `hold` | TAM / FAM hold cores and their daily steps | the same | unit tests |
| `data` providers | provider chains polling paid and free sources | the same chains, reading saved answers | unit tests |
| `data` feeds | the live fetch of the market, news and calendar requests (libcurl, the key store) | the twin's own data feed: the same requests live, off by default, behind four gates, your own keys ([Running your own data feed](own_data_feed.md)) | byte-equal live vs replay on fake answers |
| `data` news | news sources, store, ratings, hot lists, feed, calendar | the same on saved answers | byte-equal |
| `data` market | the feed, bar cache, history, quotes, snapshots, screeners | the same on saved answers | byte-equal |
| `data` SIP plan | scores, lists, gather, screens, confidence | the same | byte-equal |
| `data` SIP pages | the run pages and site fragments | the same | byte-equal |
| `data` hold plans | the TAM / FAM plan runs | the same | byte-equal |
| `data` lists | ETF, premium, asset names, night list, picks | the same | byte-equal |
| `data` TAM report | the report CSV files, pages and charts (PNG) | the same, charts as SVG | byte-equal (charts: geometry) |
| `charts` | PNG charts and timelines (cairo, pango) | SVG charts with the same layout | geometry-checked SVG |
| `manager` | the manager, scheduler, health, alerts | the same; a process starts only through an injected spawn | unit tests |
| `report` | scorecards, gates, daily and trade reports | the same, the trader page files included (`osa report trader`) | unit tests |
| `ready` | the daily readiness check, with site and key probes | the same; probes, keys and site fetch are SKIP | unit tests |
| `audit` | hash-chained trail, seals, anchors | the same; anchors are file only | unit tests |
| `export` | the site export | the same; replay days refused | unit tests |
| `archive` | the replay archive (runs, trim, pack, cap) | the same; a dry run unless `--run` | byte-equal dry runs |
| `live` | the live path and HALT | HALT only | unit tests |
| `gui` | the cockpit windows | the window models, no toolkit | unit tests |
| takeover | the hand-over script | not ported | doc-only |
| memory replication | record database replication to a standby | not ported | doc-only |

"Byte-equal" means a parity test runs the twin on a synthetic fixture and compares every output file with what the
engine wrote for the same inputs: same bytes, no file missing, no file extra. "Unit tests" means the rule is checked
case by case, many cases taken from the engine's own tests.

## How the parity tests tie them together

Each data fixture under `tests/fixtures/` holds invented inputs and the engine's outputs for them. A
`make_goldens.sh` script beside the inputs runs a built engine read-only on those inputs, in a temporary folder, and
keeps what it writes as the expected files. The Python test then runs the twin on the same inputs and compares.

So the engine is always the reference. When the two disagree, the Python code is wrong until the engine changes.
See [Developer workflow](developer_workflow.md) for the steps.

## What the Python code base leaves out on purpose

- every broker API and every order that leaves the program;
- every network call by default: providers, the news poll, mail servers, site probes. The opt-in exception is
  the twin's own data feed (market data, news, the calendar; never a broker, a mail server or a site probe);
- the key store (the own data feed reads only the keys you give it);
- background processes (a job starts only when the caller hands in a spawn function);
- the takeover and record-database replication, which only make sense on a production server;
- the private rule cores and prompts, which ship as stubs;
- the PNG drawing libraries (the charts are SVG).

A few engine jobs and commands are left out for the same reasons: the edge cores and the runners list, the learning database, the
loss review, the standby computer, the uploads, the private hold core's jobs, two SIP steps after a live
gather, the Level 2 book reads, the broker call behind the borrow check's asset list, and a few small parts of the
engine. [What only the engine does](engine_only.md) says what each one does, what you miss and what to
use instead.
