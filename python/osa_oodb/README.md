# osa_oodb: production's object databases from Python

The DEV database code reads production's object databases in Python only, through DataReel 7.5's `datareel`
package. No C++ helper and no export file are needed (the owner, 11/20/2026: "so it stays all python for the DEV
database code"). It only reads: the DEV rule in `python/osa_devdb.py` says DEV reads production's databases read
only.

| File | What |
|---|---|
| `layouts.py` | The byte layouts of the replicated objects, decoded: ONR1 news / news learning objects (`cpp/osa_news_db/news_repl.h`), ORT1 realtime and pattern records (`cpp/osa_ingest/osa_realtime_repl.h`), the ORTD day mark, ODR1 learning / forecast days (`cpp/osa_oodb/osa_dayrepl.h`), OCN1 forecast cones (`cpp/osa_sip_cone/cone_vector.h`). Stdlib only. |
| `export.py` | The OSA text export parser: every database's nightly export, and a news object's own export line. |
| `node.py` | `open_db(NAME)`: one database in the host's gxObjRepl node, read only. `news_day`, `records_day`, `day_marks`, `days`, `day_text`, `cones_day`, `nearest`. |
| `devnode.py` | DEV's own databases (DataReel 7.5 beta 2): `dev-certs`, `dev-sync NAME [--days N \| --day DAY]` (production's objects of those days, same ids and bytes, into DEV's own Python primary in `$OSA_DEV_DATA/db/objrepl/NAME`; production is only read), `dev-status`. DEV then changes its node freely; nothing goes back. |
| `__main__.py` | `python3 -m osa_oodb status / days / day / parity` (run from `python/`). |
| `tests/test_layouts.py` | Offline: each layout built byte for byte from the C++ comments and decoded back, the export parser, the index spec. |

## Install

The package is DataReel 7.5.2 (the same release as the vendored C++ library, cpp/3plibs/datareel), read only
here, for CPython 3.12:

    python3.12 -m pip install --user --no-index datareel-7.5.2-cp312-cp312-linux_x86_64.whl

The wheel is in the DataReel 7.5.2 release (any 7.5.x wheel reads the same files and nodes). Its docs are
DataReel's `python/README.md` and `python/docs/users-manual.md`. Without the package, `open_db` raises `NoDatareel` with this line. There is no
fallback.

## Where it reads

- **The host's one node** is `db/objrepl/hub` of the main data root (osa_repl_hub primary), as its `NAME-CLASS`
  databases. On the standby it is `$OSA_OBJREPL_HUB`, by default `~/osa_objrepl_hub`.
- **Writers' shadow roots:** the older per-writer roots `db/objrepl/NAME` (the 11/19 shadow roots) are read only
  when they are asked for (`open_db(NAME, hub=False)`). They are no longer sent to.
- **Standalone copies:** a database marked `standalone NAME` in `flags/dev_databases` is read from the dev root
  (`osa_devdb`).
- **Index spec:** each folder names its own indexes in its `*.def` files, and the spec given to `datareel.Reader`
  is read from them.

**Production never waits on this process.** Every read is one small call (`find_key` on a day index, then `get`
per id; `ids()` only on the small "days" databases). datareel takes the node journal's shared lock for each call.

**By JSONL, not the node:** the pattern records are kept in the node as day 0 (the store), so DEV reads patterns
from their JSONL master files (`python/osa_sip/osa_sip/patterns/store.py`). The learn job's records are read the
same way (`python/osa_news/osa_news/learn/db.py`).

## Parity with production

    cd python && python3 -m osa_oodb parity [NAME ...] [--day DAY]

| Database | Checked against | Rule |
|---|---|---|
| learning, forecast | the nightly export files | each day object's text must be equal to the day's export (the latest version, or an older one not sent again yet) |
| news_learn | the day's export | must be equal |
| news | the day's export | must be equal; for an open day (within 90 days), see below |
| realtime | the day mark | the last full day: every record's CRC, no sequence gaps, the day mark's count |

**Open news days:** a news day stays open for 90 days. Its items keep learning symbols, its ratings and stories
change, and its summaries recount after the night's export. So for an open day:
- **FAIL:** a missing object, a wrong id or a changed class.
- **Counted only:** objects that grew, changed or are new.

**Result on 11/20/2026:**
- learning 11/09-11/18 equal, forecast 11/10-11/19 equal, news_learn 11/19 equal (64,806 objects).
- realtime 11/19: 134,497 records, all CRCs good, no gaps.
- news 11/19: nothing missing and no wrong ids. 703 objects grew, 28 changed and 5,409 are new since the export.

## DEV's own databases (7.5 beta 2)

    python3 -m osa_oodb dev-certs --apply          once: DEV's certificates in $OSA_DEV_DATA/pki (keys mode 600)
    python3 -m osa_oodb dev-sync realtime --days 1  the last day of production's realtime objects into DEV's node
    python3 -m osa_oodb dev-status

- **What a DEV node is:** a gxObjRepl primary written from Python, with production's classes and index spec, so
  `open_db(NAME, root=devnode.dev_root(NAME))` reads it the same way.
- **Copy setting:** its `copy` is 127.0.0.1:1, which nobody listens on.
- **Experiments:** write it with `datareel.Primary`.
- **Re-sync:** a sync of a day puts production's objects of that day again, so sync only the days you want fresh.

**First run, 11/20:**
- learning: 9 day objects.
- realtime 11/20: 81,325 records and 72 trades. The bytes were the same as production's, with no bad CRCs.

## Not in Python yet: the writers

DataReel 7.5 beta 1 cannot write a node, so these DEV paths still start production's C++ writers:
- the news manager's `osa_ingest` and `osa_news_db`
- `forecast/score.py`'s `osa_forecast_db --once`
- `automate/osa_news_learn.sh` (`osa_learn_ingest`), `osa_pattern_ingest.sh`, `osa_learn_db_review.sh`

No cron line runs osa_public, so these paths run only when someone runs them by hand. They move to Python when
DataReel's write API (7.5 beta 2) is in the package.
