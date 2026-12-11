# The OSA development model: Python for development, C++ for production

Design rule, 2026-11-18: "all DEV work is done in python because it is easier to program and does not need to be
compiled. Once the DEV code is completed it is converted to CPP program for faster run times and file I/O on
production models."

This page describes the split from osa_public's side. osa_prod has the matching page, in
[osa_prod/docs/DEVELOPMENT_MODEL.md](../osa_prod/docs/DEVELOPMENT_MODEL.md).

## The repos

| Repo | What it holds | Language |
|---|---|---|
| osa_public (this repo) | The development models: every model, core and tool written in Python. Each production program is checked against this code as its reference. | Python, plus the dev model's C++ helpers in `cpp/` |
| osa_prod | The production models: the finished, tested programs that the live models run. | C++ |
| dr_dead_projects (private) | The original open_stock repo with its full history, the old replication, and anything else that is no longer used. | Both |

The `osa_prod/` folder in this repo is an offline source copy of osa_prod, kept as the code repo for backups and
staging. Nothing runs from it. The live programs run from the osa_prod checkout.

## What is where in osa_public

| Folder | What it holds |
|---|---|
| `python/` | The development models: SIP (`osa_sip`), news (`osa_news`), TAM and FAM (`osa_tam`, `osa_fam`, `osa_hold`), technical analysis and the market data readers. |
| `automate/` | The scripts that run the dev cores, studies, replays and tests. |
| `bash/` | Calculators, queries and environment setup. |
| `cpp/` | The C++ the Python models build and call: the SIP run, readers and monitor GUIs. Build it with `automate/tests/build_cpp_for_tests.sh` before running the test suites. |
| `data/` | Templates for the data folder (`osa_data`) and the HTML page parts. There is no live data here. |
| `docs/` | How the models work and how to run them. |
| `osa_prod/` | The offline copy of the C++ production code. |

## Why Python for development

- It is quicker to write and to change. A new rule, feature or model is a few lines and runs right away.
- Nothing has to be compiled, so an idea can be tried on real data within minutes.
- pandas, numpy and the plotting libraries keep studies, backtests and replays short to write.

## Why C++ for production

- It runs faster. For example, the forecast model fit takes about 1 minute in C++, against about 50 minutes in
  Python on the same data.
- File I/O is faster. The C++ programs read and write the bar stores, ledgers and DataReel object databases
  directly.
- Each job is one compiled program, so no interpreter or package versions can drift on a production node.

## From development to production

1. **Develop and test in Python** (osa_public). The change runs on a dev core in shadow on live data, and in
   studies and replays, until it is finished.
2. **Port it to C++** (osa_prod). The port keeps the same logic, file formats and outputs.
3. **Prove the port against the Python** on real recorded data. This is the parity gate. Outputs must be byte-equal
   wherever both sides do the same arithmetic. Where a library sums in its own order, as numpy does, the outputs
   must match within a stated tolerance.
4. **Install it** in osa_prod and point the cron line or manager at it, with a one-line rollback.
5. **Keep the Python here** as the development version and the reference for the next change. Nothing is deleted.
   Code that is no longer used at all moves to dr_dead_projects.

A few parts need a vendor toolkit that exists only in Python, such as a broker SDK. Those parts stay in Python
behind a bridge, and everything around them is C++.

## Who updates the websites

Design rule, 2026-11-18: "an osa_data directory that holds the website update flag so we know who is updating the public
websites and who is updating internal websites". osa_public and osa_prod both upload through `osa_upload`
(`automate/osa_upload.sh`). Before every upload, it reads the main data root's `website/` folder
(`~/osa_data/website/`):

| File | What it holds |
|---|---|
| public.updaters | The repos that may update the public site: osa_prod, osa_public, open_stock, or none. |
| internal.updaters | The repos that may update the internal (admin) site. The forecast cone upload sets `OSA_UPLOAD_SITE=internal`. |
| updates.log | One line per upload: the time, repo, site, source, server folder and result (or "skipped"). |

osa_public uploads under the name `osa_public`. If osa_public is not named in a flag file, it skips that site's
uploads and logs the skip. A change to a flag file applies from the next upload. osa_public is added to the flags
when it publishes. If there is no flag file, the upload goes ahead and the log line says "no flag".

## Who downloads and writes the data

Design rule, 2026-11-18: "data flags to know who is updating the what data directory and who is doing the primary data
download". The flags sit beside the website flags, in `~/osa_data/flags/`. osa_public reads them with its own copy
of `automate/osa_data_flags.sh`, under the name `osa_public`:

| File | What it holds |
|---|---|
| primary_download | The repo that runs the primary vendor data download: Finviz screens, Alpaca bars and quotes, news feeds, asset names, and the ETF and premium lists. On 11/18 this was osa_prod. |
| writers/<folder> | The repos that may write that top-level osa_data folder, such as screeners, trading, journal, fam or news. |
| data_updates.log | A line whenever a job's answer changes: the time, repo, job, what it asked for, the result and why. |

These osa_public wrappers check the flags when they start:

- **Primary download:** the news manager, the quote poller, asset names, the ETF and premium lists, and the SIP manager.
- **Writers:** the trader manager (`trading`), the journal (`journal`), TAM (`screeners`) and FAM (`screeners fam`).

The SIP and trader managers check only for the production core. A dev core (`--core NAME`) works in its own root,
`$OSA_DEV_DATA/cores/<name>`, and reads production's data.

If osa_public is not named in a flag file, the job does not start, the wrapper exits 0, and the skip is logged. So
osa_public's development jobs read production's data and never compete with production's download. The project owner adds
osa_public to a flag when one of its jobs should write. If there is no flag file, the job runs, and the log says
"no flag".

## Production and development databases

Design rules, 2026-11-18:
- "DEV will never be replicated"
- "DEV read only to on PROD databases unless we want a standalone database for testing"
- "The only exception is the database part since DEV might need to add or remove parts for development and testing"

The rule is in `~/osa_data/flags/dev_databases`, and `python/osa_devdb.py` applies it to osa_public:

| Line | What it means for osa_public |
|---|---|
| `readonly` (the default; no file means the same) | osa_public reads production's databases in `~/osa_data/db/` and never writes, ships or rebuilds them. A write raises `ReadOnlyDatabase`. That includes creating a new database in production's `db/`. |
| `standalone NAME` | osa_public uses its own copy of `db/NAME`, in `$OSA_DEV_DATA/db/NAME` (`~/osa_public_data`). Dev may add or remove parts of that copy for development and testing. The copy is never replicated, and production never reads it. |

Make or remake a standalone copy from production's copy, which is only read, with `python3 python/osa_devdb.py init NAME [--force]`.
`python3 python/osa_devdb.py status` shows each database and where osa_public reads it.

These write paths are checked:
- the news database: day files, the index, the archive, and the tree paths in `osa_news/paths.py`
- the journal's published copy (`db/journal`)
- the settings change history (`db/settings`)

The dev cores' own roots (`$OSA_DEV_DATA/cores/<name>/db`) belong to them, so the rule does not apply there.

## DEV's cores

Rule, 12/04/2026: every DEV AI core writes under DEV's data root, `$OSA_DEV_DATA` (`~/osa_public_data`), never under
the main root, whose `cores/` folder is production's (osa_prod runs its cores there).

| What | Where (DEV) |
|---|---|
| The SIP cores' registry, manifests and promotion requests | `$OSA_DEV_DATA/cores/registry.json`, `cores/<name>/core.json`, `cores/promotions.json` |
| A dev SIP core's root (lists, trading, managers' state, agent files, inputs, logs) | `$OSA_DEV_DATA/cores/<name>/` |
| The production core's agent files and inputs | `$OSA_DEV_DATA/agent/<day>/` |
| What a promotion carries to "main" | `$OSA_DEV_DATA/trading/`, `$OSA_DEV_DATA/var/osa_core_engine/main/` |
| A dev hold core, its params, the hold manager's cores list | `$OSA_DEV_DATA/cores/hold/<model>/<core>/`, `$OSA_DEV_DATA/var/osa_hold/<model>/<core>/`, `$OSA_DEV_DATA/etc/osa_hold_manager/<model>.json` |
| A dev hold core's status file and the AI screener suggestions | `$OSA_DEV_DATA/proc/admin/osa_hold_trader/`, `$OSA_DEV_DATA/var/osa_agent_learning/` |
| The core engine's state and logs (osa_core_engine.sh: pids, cores.txt, each core's params, rows, status) | `$OSA_DEV_DATA/var/osa_core_engine/`, `$OSA_DEV_DATA/logs/osa_core_engine*.log` |
| The SIP spike model (the SIP manager's sip_spike_fit, osa_class_cone.sh sip-fit) | `$OSA_DEV_DATA/var/osa_forecast/spike_model.json` |
| The TAM / FAM class cones (osa_class_cone.sh tam / fam: the hold manager starts it after an ok main full or follow run; hold_cone.py, osa_prod's twin) | `$OSA_DEV_DATA/var/osa_forecast/<class>_model.json`, `$OSA_DEV_DATA/var/internal/screeners/<class>/reports/forecast/`, `$OSA_DEV_DATA/var/osa_options/oi/` |
| The hold managers' state and logs (osa_hold_manager.sh: state, history, control, the runs' output) | `$OSA_DEV_DATA/var/osa_hold_manager/<model>/`, `$OSA_DEV_DATA/logs/osa_hold_manager_<model>.log`, `osa_hold_mgr_<model>_<date>.log` |
| The journal scorer's working copy, bar cache, lock and logs (osa_sip_journal.sh) | `$OSA_DEV_DATA/var/osa_monitor/journal/`, `$OSA_DEV_DATA/var/osa_sip_journal.lock`, `$OSA_DEV_DATA/logs/osa_sip_journal_<date>.log` (published only to DEV's standalone `db/journal`) |

DEV keeps reading production's data where it did before: the main root's bars, screeners, news and lists. DEV's
viewers (cockpit, journal, trades, confidence, validation, regression, trader flow, trade_status) list DEV's cores
from DEV's registry and hold lists; production (`public`, the hold `main`) stays the main root. trade_status with
`--data DIR` reads DIR's own `cores/` and `etc/` as osa_prod's C++ does (its parity fixtures). DEV's hold manager
reads only DEV's hold cores list: none means no DEV hold cores (one line, nothing runs). The core engine's feeder and
store writer, which write the main root, run only when the data flags name osa_public. Every
write above goes through `python/osa_devdb.py` `check_dev_write`, which refuses a path outside `$OSA_DEV_DATA`
(`DevWriteRefused`). Cores DEV made in the main root before 12/04 are copied only by hand:
`automate/osa_dev_core_migrate.sh` lists them, `... sip NAME` / `... hold MODEL NAME` is a dry run, and `--run` copies
(the source is never changed; a copied SIP core starts with `var/managers.off`). Only production's
databases are listed in `flags/replicate`. Dev and candidate databases are never replicated.

## Keeping the copy up to date

osa_public is refreshed from the development tree with a copy script, which runs as a dry run first. The script
swaps private host names and paths for neutral ones and audits the result for keys, account ids and vendor data
before anything is committed.

The repo stays private until everything that must not be public has been removed. That includes vendor data
exports, captured third-party news feeds, and anything else the audit flags.

NOTICE: Any program included in this distribution is only for data analysis. Output data should never be
interpreted as any kind of financial advice.
