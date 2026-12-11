# The OSA development model: Python for development, C++ for production

the owner, 2026-11-18: "all DEV work is done in python because it is easier to program and does not need to be
compiled. Once the DEV code is completed it is converted to CPP program for faster run times and file I/O on
production models."

## The two repos

| Repo | What it holds | Language | Where it runs |
|---|---|---|---|
| osa_public | the development models: every model, core and tool as Python, the reference each production program is checked against | Python | the dev cores, studies, replays and backtests |
| osa_prod (this repo) | the production models: the finished, tested programs the live models run from | C++ | the production core and every production candidate core |

osa_public is the public repo (GitHub). It also keeps offline copies of the C++ models under
`~/git/osa_public/osa_prod`, as the code repo for backups and staging. osa_prod's own remote is `git-server`
(`git@git-server:datareel/osa_prod`, branch `master`). The original osa_public repo, its old replication code and
anything else that is no longer used move to `dr_dead_projects` over time.

## Why Python for development

- It is quicker to write and to change: a rule, a feature or a new model is a few lines and runs at once.
- Nothing has to be compiled, so an idea is tried on real data within minutes.
- pandas, numpy and the plotting libraries make studies, backtests and replays short to write.

## Why C++ for production

- It runs faster. The forecast model fit takes about 1 minute in C++ against about 50 minutes in Python on the same
  11/18 data, and a SIP run publishes in seconds.
- File I/O is faster: the bar stores, the ledgers and the DataReel 7.5 object databases are read and written
  directly.
- It is one compiled program per job, with no interpreter or package versions to drift on a production node.

## From development to production

1. **Develop and test in Python** (osa_public): the change runs on a dev core in shadow on live data, in studies and
   replays, until it is finished.
2. **Port it to C++** (osa_prod): the same logic, file formats and outputs.
3. **Prove the port against the Python** on real recorded data (the parity gate):
   - byte-equal outputs wherever both sides do the same arithmetic (lists, ledgers, account files, scores);
   - within a stated tolerance where a library sums in its own order (the forecast fit against numpy's
     BLAS / LAPACK: within 1e-5 relative, with the same samples and the same heads kept).
   The gates live in `automate/tests/` (each `run_osa_*_tests.sh`), and every commit message records the result.
4. **Install it** in osa_prod: build in the build clone, copy the binary to `X.new`, then `mv` it over the running
   one (never in place). Point the cron line or the manager at osa_prod, with a crontab backup and a one-line
   rollback, and log the times in the day's bug file.
5. **Keep the Python** as the development version and the reference for the next change. Nothing is deleted.

The exceptions are parts that need a vendor toolkit that exists only in Python, such as the Webull SDK, the
anthropic SDK for the Claude_AI core, and Databento research. These stay Python behind a bridge (`python/`), and
everything around them is C++.

## Cores: candidates and promotion

Every core in osa_prod runs on the C++ managers and trader. The production core trades the main data root. Every
other core is a production candidate (`cpp/osa_cores`, `automate/osa_core.sh`) and runs on its own root:

- it trades virtual by default, or paper only with its own broker account; it never trades live;
- in shadow mode it re-scores each production SIP run with its own options (`osa_sip_driver --shadow-of`);
- `osa_core.sh promote NAME --when now|weekend|"YYYY-MM-DD HH:MM"` makes it production. Its trade settings, model
  params and options carry over, and the old production becomes a candidate, so a promote back undoes it.

## Settings, not restarts

the owner, 2026-11-18: "For all model core in all models all everything possible is setting that get apply without a
restart of any kind."

- **Trade settings** are read by every trader command.
- **Model params** are live, read by the SIP run and the core engine.
- **Manager configs** hot-reload: the SIP, trader, regression, news and TAM / FAM managers check them every tick and
  keep the last good copy when a file is bad.
- **A core's core.json** is re-read every tick: its options, data mode and run mode. A run mode change ends the old
  trader manager by itself, and the new mode's manager starts.
- **The core registry** is re-read every tick.
- **Promote** stops only the candidate's own managers. Production's managers keep running.

Only a new program needs a restart of the program it replaces, done one manager at a time outside the no-switch
windows (03:50-04:15, 09:25-09:35, 15:50-16:05, 19:45-20:05).

## Who updates the websites

the owner, 2026-11-18: "an osa_data directory that holds the website update flag so we know who is updating the public
websites and who is updating internal websites". Both repos upload through `osa_upload` (automate/osa_upload.sh),
which reads `~/osa_data/website/` (the main data root) before every upload:

| File | What it holds |
|---|---|
| public.updaters | the repos that may update the public site: osa_prod, osa_public, or none |
| internal.updaters | the repos that may update the internal (admin) site: the scripts for proc/admin and var/internal set `OSA_UPLOAD_SITE=internal` |
| updates.log | one line per upload: time, repo, site, source, server folder, result (or "skipped") |

A repo that is not named in a flag file skips that site's uploads, and the skip is logged. Changing a flag file is
a setting: it applies to the next upload. On 11/18 both flags were set to `osa_prod osa_public`; osa_public is added
when it publishes.

## Who downloads and writes the data

the owner, 2026-11-18: "data flags to know who is updating the what data directory and who is doing the primary data
download". The flags sit beside the website flags in `~/osa_data/flags/` (automate/osa_data_flags.sh reads them):

| File | What it holds |
|---|---|
| primary_download | the ONE repo (osa_prod or osa_public, never both: the downloads are expensive) that runs the primary vendor data download (Finviz screens, Alpaca bars and quotes, news feeds, asset names, ETF / premium lists); osa_prod on 11/18 |
| writers/<folder> | the repos that may write that top-level osa_data folder (screeners, trading, journal, fam, news, patterns, ...) |
| data_updates.log | a line whenever a job's answer changes: time, repo, job, what, result, why |

A job's wrapper checks them when the job starts: the production SIP manager, the news manager, the quote poller,
asset names, the ETF and premium lists (the primary download), the trader managers (trading), the TAM / FAM managers
(screeners, fam) and the journal (journal). A repo that is not named does not start the job, and the skip is
logged. A candidate's shadow runs download nothing (they use production's run). osa_public's wrappers read the
same files under the name osa_public, so its development jobs read production's data and never compete with
production's download.

## Production and development databases

osa_prod is the main data provider and the main database (the owner 11/18): it downloads the data once, builds and owns
the production databases, and replicates them. Dev reads from it.

the owner, 2026-11-18: "We should also consider prod databases and dev databases where dev needs no replication" and
"DEV will never be replicated".

- **Production databases** live in the main osa_data root (db/news, db/news_learn, db/patterns, db/forecast,
  db/journal, db/learning, db/settings, db/realtime). They are the only ones listed in `~/osa_data/flags/replicate`,
  which is what the replication reads when it comes back. It is stopped and frozen since 11/16.
- **Development reads production's databases READ ONLY** (the owner 11/18: "DEV read only on PROD databases unless we want a
  standalone database for testing"): `~/osa_data/flags/dev_databases` says `readonly`, and osa_public opens production's
  databases read only, never writing, shipping or rebuilding them. A `standalone NAME` line there gives dev its own copy
  of that database for a test, in osa_public's own data root. That copy is never replicated and production never reads it.
  The databases are the one exception to "run it once" (the owner 11/18: "DEV might need to add or remove parts for
  development and testing"). Dev may build and rebuild its standalone databases with parts added or removed. It
  always builds them from the data production already downloaded, never from a second download.
- **Candidate cores' databases** (cores/NAME/db) are never replicated either: they rebuild from production's runs.
- `osa_replicate_list` (automate/osa_data_flags.sh) prints the list and refuses any line naming a candidate core,
  a dev root, an absolute path or `..`, even if someone adds one by mistake.
