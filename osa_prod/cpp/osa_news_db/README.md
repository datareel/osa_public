# osa_news_db

The news database object layer headers the forecast cone database is built on.

| | |
|---|---|
| Status | production code (headers) |
| Language | C++ |
| Development version | osa_public cpp/osa_news_db (the same files) |

## Files

| File | What it is for |
|---|---|
| FORMAT.md | the news object database's classes, files and narrative format |
| news_learn_db.cpp | osa_news_learn_db: news learning as objects (the nightly import of the learn job's output) |
| osa_news_db.cpp | osa_news_db: the news object database writer (--follow, --nightly export) and its tools (--check, --query, ...) |
| news_export.h | the nightly text export of one day's object |
| news_links.h | the cross-database link check (osa_news_db --check). |
| news_lookup.h | the news object database's lookups for other |
| news_narrative.h | the plain-words narrative of each news object, |
| news_objects.h | the news object database's classes (design: |
| news_route.h | the router and the story rules of the news object |
| news_sha256.h | SHA-256 (FIPS 180-4) for the export's checksum line, |
| news_store.h | one day of the news object database |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_driver

Parity is tested in osa_public (the development side) before a change comes here.

## The standard index key (store version 2, 11/20/2026)

The news and news learning days index with the standard OSA key (`cpp/osa_ingest/osa_std_key.h`, FORMAT.md "The
index key"): 40 bytes compared as bytes + the object's address as the 8-byte value, the same `.btx` that DataReel
7.5's Python `datareel.BTree(path, 40)` writes and reads. A day of the old layout (version 1) is refused by every
open, never misread; it is rebuilt from its export (`--import`, into a fresh folder) or its JSONL (`--backfill`).
`news_store.h` still holds the old key as `LegacyIxKey` (old name `IxKey`) only for learn_store.h and forecast_store.h
until they move. Tests: `automate/tests/run_osa_std_key_newsdb_tests.sh` (real closed days, the cross-language
checks with `automate/tests/std_key/news_btx.py`, the old layout refused).

## Story vectors (step 4: vectors inside the objects)

Every MarketStory and WorldEvent root carries one vector, frozen spec v1 (python/osa_news/osa_news/vectors.py, the
development version; `news_vector_spec.h`, its C++ twin; tests/test_news_vectors.py checks the float32 bits are
equal), built when the root is made from its first item and the bars before it (prior move, gap, relative volume,
price from the osa_market bar store; a value it does not have is 0 with a missing flag).

- **In the record (the owner 11/15: "Send vectors inside objects"):** body version 2 of MarketStory / WorldEvent starts
  (right after the body version) with a DataReel 7.4 vector member (`gxVectorIndex::MakeMember`: "GXVM", float32,
  the dimension, the spec's CRC, the floats) and its 3 index tags (session, kind / category, yyyymmdd; u32 each):
  468 / 420 bytes at a fixed record offset (object header + NewsLinks + 2). All zero = no vector. Version 1 roots of
  older days read and write as before. The text export writes it as `vector="<hex>"` ("" = none), so an
  `--import` restores it.
- **The indexes are derived:** `market.vix` (111 floats, spec `news/market/v1/56e51cf2eb2cc324`) and `world.vix`
  (99, `news/world/v1/dac94b141fab0d95`) in each day folder (gxVectorIndex, L2, M 16) get the same member bytes in
  the same commit (`InsertMember`, on the day's journal; `DayStore::rollback()` calls `Reload()`). They can always be
  rebuilt from the records: `--rebuild-vectors DAY` (gxvRebuildFromMembers, the vix_rebuild code: every record in
  address order, the same file on every node; it runs after every `--import`). gxvmember config:
  `member=offset:74 tags=offset:530,offset:534,offset:538,-` (market) /
  `member=offset:74 tags=offset:482,offset:486,offset:490,-` (world).
- **Replication:** the .vix files are never sent: the objects travel by gxObjRepl (DataReel 7.4) and every node
  rebuilds its indexes from the records (`--rebuild-vectors DAY`). Plan: claude_code_docs
  OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md.
- **Commands:** `--similar EVENT_ID [--k 20] [--days 30] [--same-session]` (each day searched for k, merged by
  distance, day, id; never the story itself, on its own day only stories that began before it), `--vector EVENT_ID`
  (the stored vector), `--vectors-digest DAY` (each index's logical digest), and `--check` prints
  `vectors: market N of N stories ...` (WARN when a root has none).
- **Install (when vectors ship):** every program that reads news objects must be the new build at the same time:
  an older reader refuses a body version 2 root ("object body version 2"). So osa_news_db, osa_news (GUI), the
  news lookups' users (osa_cockpit, osa_news_learn_db, osa_learn_db) and the backup node's copies are swapped together, before
  the writer makes its first version 2 root; the install runbook lists them.
- **Not yet:** a "Similar" pane in osa_news; float_shares (no profile in the writer yet: always missing); the
  backfill of the vectors; gxVectorSet (DataReel 7.4 phase D) in place of the per-day merge.
- **Tests:** `python3 cpp/osa_news_db/test_osa_news_vectors.py` (one vector per root in the same commit, the writer's
  vector = the Python spec's bits, a rolled back pass, --similar order and cutoff, the member through export and
  import, --rebuild-vectors = the writer's index).

## Replication root (gxObjRepl, news_repl.h)

When `flags/replicate` lists `db/news` and `db/objrepl/news/objrepl.conf` names the copy, the writer sends every
object a batch appended or rewrote to the gxObjRepl primary root `db/objrepl/news` after the day's own commit (one
replication commit per batch, then `Pump()`). A failure there is logged and counted in `osa_objrepl.status`; it
never stops the writer. Object id = `repl_id(day, event id)`; bytes = a 40-byte head, the story vector (market 111 /
world 99 floats at offset 40, the copy's own vector index), the object's export line with replicated ids as local
ids. Databases: `story_market`, `story_world`, `objects`, and `days` (one mark per day: object count, last seq).

- `--repl-copy --repl-root R --repl-conf F --into OUT`: the copy node. Serves R and rebuilds each day whose mark
  changed in OUT (the export's import, the lines in seq order, then `--rebuild-vectors`; swapped in as readers follow).
- `--repl-apply DAY --repl-root R --into OUT`: one day from a stopped copy root.
- `--repl-check DAY --into OUT`: the nightly check, this day's export against the copy's, byte for byte.
- `--repl-fill FROM [TO]`: the first fill of a root from existing day stores.
- 11/24/2026, crash consistency: a writer killed between its day commits and the replication commit left objects
  durable and never spooled (the osa_ingest 11/23 gap). The local copy of each day's mark (`ROOT/marks/DAY`, via
  `ReplRoot::mark_local`) also keeps the commit generation it was sent from; at the writer's start (`lock()`,
  `repl_catch_up`) a day whose journal holds a batch is replayed first, then a day whose objects, last seq or
  generation differ from its mark is sent again whole; a day with no mark is sent when it is from the last 7 days or
  its journal held a batch. Test hook `OSA_NEWS_KILL_BEFORE_SEND=N` (SIGKILL at the Nth commit, before the send).
- Tests: `test_osa_news_repl.py` (3 OK: no root unless listed, none without a copy, a copy on 127.0.0.1 equal after
  new objects and rewrites, the same vector digests, the same objrepl digest, `--repl-apply` from a stopped root;
  11/24/2026: killed before the send or right after the journal commit, then started again: the copy equal; a clean
  exit sends nothing again; news_learn killed before its first send: the day sent at the next start).
