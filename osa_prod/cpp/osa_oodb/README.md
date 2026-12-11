# osa_oodb: the shared object-database layer

Every production OSA database uses this folder for what all of them share. Plan and the vector specs: claude_code_docs
`OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md`.

| File | Purpose |
|---|---|
| `osa_objrepl.h` | `osaoodb::ReplRoot`: the DataReel 7.5 gxObjRepl primary root `$OSA_DATA/db/objrepl/NAME/ (never inside db/NAME, which some databases publish as one folder swap)` a database writes beside its own day stores (one gxObjRepl database per object class, the OSA object's own 64-bit id, vectors as floats inside the objects, indexes built by each node from `objrepl.conf`'s `index`). Only folders in `flags/replicate` get a root; a failure is logged and counted, never stops the writer; `pump()` sends only when `objrepl.conf` names a `copy`. `osaoodb::replicate_list()` reads the flag file with the same refusals as `osa_data_flags.sh osa_replicate_list`. |
| `test_osa_objrepl.cpp` | The test program (cpp/bin/test_osa_objrepl): replicate list rules, disabled roots, puts / updates / removes, a B-tree and a vector index from the objects, a copy on 127.0.0.1 that drains, the same digest on both roots, `IndexCheck` on both. |
| `test_osa_objrepl.sh` | Runs it in a scratch folder with certificates from DataReel's `objrepl_certs.sh` (port `$OSA_OBJREPL_TEST_PORT`, default 27311). Never touches `~/osa_data`. |
| `osa_dayrepl.h` | A day-organized database (learning, forecast) on the root as one object a day: the day's gzipped text export; `send_changed()` (primary, a cron `--repl-send`), `copy_run()` (copy: the database's own import into a stage, then the swap readers follow), `check_day()`. |
| `test_osa_dayrepl.py` | The forecast and learning roots end to end, on real closed days copied read only into a scratch folder (2 tests). |
| `README.md` | This file. |

DataReel's own tools are built into cpp/bin from the vendored source: `objrepl` (status, check, digest, ixcheck, copy,
takeover, rejoin) and `vix_rebuild` (a .vix file from the vector members of a data file).

## objrepl.conf (in each root; none = shadow, no copy)

    name osa-news
    copy HOST:2073
    ca /path/ca.pem
    cert /path/primary.pem
    key /path/primary.key
    index by_day:market_story:B:OFFSET:4,market_vec:market_story:V:OFFSET:111

## One node, one stream, one port (the owner 11/19/2026)

Replication is only DataReel 7.5's gxObjRepl: on each host ONE node holds every production database, and only its
objects go over port 2073; each node builds its own indexes from them.

| File | Purpose |
|---|---|
| `osa_spool.h` | The object spools between the databases and the host's node: OUT (each writer, after each commit) and IN (the standby's hub, per database). Whole transactions only, CRC per record, fdatasync per commit. |
| `osa_repl_dbs.h` | The databases in the node ("NAME-CLASS") and the indexes each node builds. |
| `osa_repl_hub.cpp` | cpp/bin/osa_repl_hub: `primary` owns db/objrepl/hub (the node; objrepl.conf names the standby HOST:2073) and puts each OUT spool's transactions in it; `copy` is the standby's node (listen 0.0.0.0:2073), writing each commit's changes (the node's `_log`) to IN spools. |
| `test_osa_repl_hub.py` | Realtime, news, learning + forecast in one node, patterns: writers -> spools -> hubs -> applies, equal. |

The databases' applies on the standby: `--repl-apply-spool IN --into OUT` (osa_ingest, osa_pattern_ingest,
osa_news_db, osa_news_learn_db, osa_learn_db, osa_forecast_db). `automate/osa_objrepl.sh hub|apply|send|fill|check-remote`.
