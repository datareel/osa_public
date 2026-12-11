# osa_ingest

The realtime object database (osa_ingest), the pattern database (osa_pattern_ingest) and the runner-learning
database (osa_learn_ingest), with the shared database path, platform, record and key headers. Moved from osa_public
11/19/2026: the gxrepl ship log (gone in DataReel 7.4) and the SQLite backend are dropped; replication goes through
each database's gxObjRepl root (cpp/osa_oodb, plan claude_code_docs OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md).

| | |
|---|---|
| Status | production code (cpp/bin/osa_ingest, osa_learn_ingest, osa_pattern_ingest) |
| Language | C++17 |
| Builds | osa_ingest, osa_pattern_ingest, osa_learn_ingest, osa_day_reader_probe (test tool, not in the default build) |
| Development version | osa_public cpp/osa_ingest |

## Files

| File | What it is for |
|---|---|
| osa_ingest.cpp | osa_ingest: the realtime database's one writer (--once / --follow / --rebuild / --dump ...) and its replication copy (--repl-copy / --repl-check / --repl-fill); 11/24/2026: start() sends each gated day's records committed and never sent (past the root's day mark; a day with no mark whole) |
| pattern_vector_spec.h | patterns/setup/v1: the 43-float setup vector of a detection, carried inside its replicated object (database "detections"; each node's own vector index; `osa_pattern_ingest --repl-similar SEQ`) |
| osa_realtime_repl.h | a realtime or pattern record as a replicated object (id = yyyymmdd << 36 \| seq), the day marks |
| osa_pattern_ingest.cpp | the pattern database (patterns JSONL -> var/osa_patterns, published to db/patterns), with its replication copy |
| osa_learn_ingest.cpp | the runner-learning database (learn JSONL -> var/osa_learn, published to db/news_learn); osa_news_learn_db is its object-database replacement in shadow |
| osa_db_store.h | the realtime day store interface (records + keys) |
| osa_gate_table.h | the news gate table osa_ingest keeps per ticker |
| osa_index_keys.h | the five index keys of a realtime day, made from a stored record (OSA_INDEX_KEYS_VERSION, REALTIME_DAY_VERSION) |
| osa_std_key.h | the STANDARD index key of every OSA day store (40 bytes compared as bytes + the address as the 8-byte value) |
| osa_ingest_std_key.h | the three stores' index key on that layout, filled and read as osadb::KeyData (osadb::stdix::IxKey) |
| osa_db_reader.h | reads a day of the realtime object database (osa_news_db reads it) |
| osa_db_sqlite.h | a stub: the SQLite backend is not built in osa_prod (a day kept in events.sqlite does not open) |
| osa_learn_db.h | the news learning database reader osa_news_learn_db includes |
| osa_db_paths.h | where the OSA databases live and how a finished one is published (PublishDir) |
| osa_event_id.h | the event ids every OSA object database uses |
| osa_platform.h | the operating system pieces (locks, mapped files, file ids, time) |
| osa_record.h | the realtime record schema (RecordHeader, KeyData - the key's fields, CommitBlock, kinds) |
| osa_repl_copy.h | the old gxrepl copy checks (kept while osa_public's copies exist) |
| osa_day_reader_probe.cpp | test tool: a long-lived reader across a day folder swapped by rename |
| gxrepl_swap_test.py | test helper: the swap the readers must follow |
| replay_realtime_day.py | replays a realtime day for tests |
| test_osa_ingest.py | osa_ingest's suite (84 tests: journal and no-journal) |
| test_osa_realtime_repl.py | the realtime replication root and copy (8 tests; 11/24/2026: a writer SIGKILLed between its journal commit and its send, OSA_INGEST_KILL_AFTER_COMMIT, then started again: the copy equal, no gap) |
| test_osa_pattern_ingest.py, test_osa_pattern_repl.py | the pattern database and its replication (3 + 4 tests; 11/24/2026: killed between the journal commit and the send, OSA_PATTERN_INGEST_KILL_AFTER_COMMIT, then opened again: the copy equal) |
| test_osa_learn_ingest.py | the runner-learning database (9 tests) |
| README.md | this file |

The tests read the dev Python references (news gate, pattern job, learn job) from $OSA_DEV_REPO (default
~/git/osa_public).

## The index key (11/20/2026)

Every .btx of the three stores holds the standard key (osa_std_key.h): bytes 0-15 the prefix, 16-23 the event time
big endian with the sign bit flipped, 24-31 the sequence big endian, 32 the subject, 33-39 zero, then the record's
address in the data file as the 8-byte value (little endian, compared as a number after the key bytes). The bytes sort
as plain bytes, so DataReel 7.5's Python reads and writes the same files: `datareel.BTree(path, 40)` (range(),
prefix(), count(), insert(key, address)). The store's version says the layout: the realtime day's commit block
version 2 (REALTIME_DAY_VERSION; days written before say 1), the pattern database 2, the learning database 3.

A store of the old layout (the osadb::KeyData compare) is never read with the new key:
- a realtime day: `osa_ingest --dump/--stats` refuse it (exit 3); a writing osa_ingest (--once/--follow/--recover/
  --rebuild) rebuilds the indexes of a day it opens from its events.gxd first (as `--rebuild-index DIR`); a closed
  day in db/realtime is rebuilt with `osa_ingest --rebuild-index <db>/realtime/<day> --sources <var>/osa_monitor/realtime/sources.json`;
  the replication apply makes an old-layout copy day again from the records (it waits for them from seq 1)
- the pattern and learning databases: `--query` refuses it (exit 3; osa_news_learn_db's parity reads none), the
  writer's next --once/--follow rebuilds it from the JSONL masters

Tests: automate/tests/run_osa_std_key_realtime_tests.sh, run_osa_std_key_patterns_tests.sh,
run_osa_std_key_learn_ingest_tests.sh (real closed days, OLD_BIN = a build of master to compare with) and the cross-language
check automate/tests/std_key/std_key_xlang.py.

## Build and test

    cmake --build cpp/build -j4 --target osa_ingest osa_pattern_ingest osa_learn_ingest osa_day_reader_probe
    python3 cpp/osa_ingest/test_osa_ingest.py     # and the other test_*.py
