# osa_ingest

The one writer of the OSA realtime object database on a node (phase 2 of the OSA monitor plan; news is the first
record kind). DataReel 7 `gxDatabase` + `gxBtree` only (no RDBMS, no POD auto-linking, no DataReel locks).

It follows the news manager's append-only files with inotify:

| Source | Record kind |
|---|---|
| `$OSA_DATA/db/news/store/<day>/news.jsonl` (every day file of the last 90 days that grows: see Late lines) | 1 news item (a later line of the same id = its newer version) |
| `$OSA_DATA/news/hot/events.jsonl` `hot` lines | 2 hot entry |
| `$OSA_DATA/news/hot/events.jsonl` other lines (checked, ordered, requeued) | 3 hot event |

and writes `$OSAvar/osa_monitor/realtime/<day>/`:

- `events.gxd`: each record is the 64-byte `RecordHeader` (`osa_record.h`: kind, event / seen time in µs, day
  sequence, source offset, rating -3..+3, flags hot / halt / filing / has subjects / queued, symbol count, id64,
  CRC-32) followed by the raw source line
- `by_time.btx`, `by_ticker.btx` (with the subject flag), `by_rating.btx`, `by_source.btx` (API names, `hot:<event>`
  for the hot events), `by_id.btx`: the standard 40-byte index key (`osa_std_key.h`, see The index key below): a 16-byte
  prefix, the event time, the sequence and the subject; the record address is the 8-byte value
- `commit.bin`: the commit block (`CommitBlock`, a seqlock). The generation is odd from the first write of a batch until
  the batch is flushed and published, so a reader that sees the same even generation before and after its read
  never saw a changing index or an uncommitted record
- `../sources.json`: each source's inode and the byte offset read so far (osa_ingest picks up there after a restart)

**Journal** (DataReel 7.3, the default; `--no-journal` / news manager `ingest_journal: false` for the old way): each
batch is one `gxdJournal` transaction (`<day>/news.jnl`, write-through: the batch is synced in the journal, then
written to the files without a file sync, so other processes read it once the commit returns; lazy 8 MB checkpoints,
Close() truncates the journal). At start each day's journal is recovered first (committed batches replayed, an
unfinished one dropped), then the files are checked as below and are the truth: when they are sound but commit.bin is
odd or behind (a crash between the commit and its update), commit.bin is reset from them instead of remaking the day.
40 kill -9s mid-burst: 0 rebuilds (26 commit block resets, 7 journal replays) against 38 rebuilds without the journal;
every time 18,930 lines -> 18,930 records.

**Crash safety without the journal** (`--no-journal`; DataReel 7.0 never synced and had no journal): a batch is `fdatasync`ed (events.gxd and the five
indexes, about 6 ms) before its commit makes the generation even, and the commit block is `msync`ed. At every start
(`--once`, `--follow`, `--recover`) each day of the gate's look-back is checked against its commit block: records
1..last_seq all there in order, magic and CRC whole, nothing past the commit, and every index holding exactly the
keys those records make. A day that fails is made again from its day files (as is a missing older day), and each
followed file is read on from where its last record in the database ends: the database, not sources.json, says
how far a file was read, so a crash can neither skip nor double a line. No DataReel cache is used (the B-tree and
database caches only work through their explicit cache objects, which osa_ingest never makes). Tested: 25 `kill -9`
of `--follow` in the middle of bursts (`test_kill_9_while_following`), and a separate run of 40 where 39 restarts
found the day torn and remade it: every time the database held each line of the day file exactly once and the
gate table agreed with the day file. `--no-sync` skips the fdatasync (tests and benchmarks only).

**Archive**: day folders older than the 4-day look-back move to `$OSAvar/osa_monitor/archive/YYYY/MM/DD` (at start,
and every 10 minutes after 20:30 ET); `--dump`, `--stats` and the news window find an archived day there.
proc_check (osa_sip_process_check.sh) has rows for the writer process, today's commit heartbeat (FAIL after 60 s), how
far it is behind the day file (WARN over 20 lines), the gate table's heartbeat and unarchived old day folders.

**Storage backends** (`osa_db_store.h`, the `DayStore` interface: open, append, commit, verify, for_each, query,
stats): `--backend datareel` (the default; `events.gxd` + the five `.btx` indexes, as above) or `--backend sqlite`
(`events.sqlite`, `osa_db_sqlite.h`: one `records` table with the header fields and the raw line as a BLOB, indexes
(event_us, seq), (rating, event_us, seq), (id64, seq), and the `tickers` / `sources` key tables; WAL, one transaction
a batch, `synchronous=FULL` by default, `--sqlite-sync normal`). SQLite is vendored (`cpp/3plibs/sqlite`, 3.54.1,
see VENDORED.txt) like DataReel. Both keep `commit.bin` and fill the same `news_gate.bin`, and the readers
(`--dump`, `osa_db_reader.h` for the news window) detect a day's backend from its files. **Switching**: start the
writer with the other backend (news manager config `ingest_backend`, then restart it); each followed day kept by the
other backend is remade from the JSONL day files at start (`kept by the X backend`), older days stay readable as they
are. Measured on the 10/30-10/31 copy (5,645 lines):

| backend | ingest | ticker query (1,128 hits) | full day read | day on disk | commit sync |
|---|---|---|---|---|---|
| datareel (fdatasync) | 0.46-0.53 s | 9.5-9.7 ms | 13.3 ms | 3.8 MB | 5.3 ms |
| sqlite FULL | 0.22-0.23 s | 5.0 ms | 7.0-7.2 ms | 2.1 MB | 3.1 ms |
| sqlite NORMAL | 0.19-0.20 s | 5.0 ms | 7.3-7.6 ms | 2.1 MB | 1.5 ms |

(queries through `osa_ingest --dump`, process start included; a new line is readable 20-25 ms after it is written with
either backend, most of it the 20 ms settle.)

**Platforms** (`osa_platform.h`): the backends, the interface and the readers are portable C++17; the operating system
pieces (the commit / gate table mappings, fdatasync, the writer lock, the folder watch, the durable rename of
sources.json, Eastern time) have a Linux and a Windows implementation (mmap / CreateFileMapping, fdatasync /
FlushFileBuffers, flock / LockFileEx, inotify / FindFirstChangeNotification, rename + folder fsync / MoveFileEx
WRITE_THROUGH, TZ America/New_York / EST5EDT). Windows build (Visual Studio 2026, the VS CMake):
`cmake -S cpp -B build -G "Visual Studio 18 2026" -A x64 -DDATAREEL_SSL=SCHANNEL` then
`cmake --build build --config Release --target osa_ingest`.

The JSONL files stay the raw record: `--rebuild DAY` makes a day again from them, `--recover` (run by `--follow`
on its own) remakes today and yesterday when a writer died inside a batch.

```
osa_ingest --follow                      # the service: the news manager keeps it running (config "ingest")
osa_ingest --once                        # catch up and exit
osa_ingest --dump 2026-10-31 --ticker XRX            # JSONL out, through the indexes
osa_ingest --dump 2026-10-31 --rating down_lot --since 09:30 --limit 20
osa_ingest --dump 2026-10-31 --source hot:checked
osa_ingest --stats 2026-10-31
osa_ingest --rebuild 2026-10-31 | --recover
```

`--dump` waits while the writer holds a batch (the day's generation is odd; `--stats` answers at once, its counts
as of that moment): `--busy-wait SECONDS`,
default 10, 0 = one try, 0 to 86400 (anything else is refused with exit 64). After the wait it exits 2 ("the writer
kept the database busy"). A day that a dead writer left inside a batch therefore costs a hand-run `--dump` the full
10 s before exit 2: run `--recover` (or pass `--busy-wait 0`). The writer modes and `--rebuild-index` never wait;
`--rebuild-index` answers exit 3 at once on a batch, since gxrepl runs it under its apply lock.

Measured (RHEL 10, 2026-10-31 data): 5,458 lines ingested in 0.4 s; a new line readable through `--dump` about 25 ms
after it is written (most of it the 20 ms settle and a process start); 25 whole reads during a 2,000 line burst.

Build only this target on a live node: `cmake --build cpp/build --target osa_ingest` (a full build rewrites the
committed GUI binaries). Builds on RHEL 10 (GCC 14) and Rocky 9 (GCC 11.5, the `osa-build-r9` container); the
tests (`python3 cpp/osa_ingest/test_osa_ingest.py`) pass on both.

## The gxrepl ship log (`--ship-log SET_ROOT`, 11/10/2026)

With `--ship-log $OSAvar/osa_monitor/realtime` (the realtime root; the news manager passes it from its
`ingest_ship_log`, off by default), each day's journal commits also go to the gxrepl ship log stream
`<realtime>/.gxrepl/log/<day>_news.jnl`, so gxrepl sends them to the backup node at once. When a day is archived (after 20:30),
osa_ingest purges that day's stream, but only once every copy has applied all of it (`acked/<copy>`); a stream the backup
has not ACKed, or whose log cannot be read, is kept ("ship-log stream ... kept: ...") and the next day's open removes
it later. Off: no `.gxrepl/` is written. Test: `test_ship_log_stream_goes_with_its_archived_day`.
See docs/automation/gxrepl_install.md section 9.

## Schema rules (review 2026-11-02)

- **Kinds (realtime database):**
  - 1-9 news (1-6 in use)
  - 10 trader ledger
  - 11 trader manager events (reserved)
  - 12 the Alpaca SIP gainers scan (snapshot:gainers, the cockpit's Gainers now tab; written since 2026-11-02)
  - 13 SIP manager runs
  - 14 regression corrections
  - 15 session scores (the pick replay)
  - 16 core compare
  - 17 SIP list rows
  - 18 the Alpaca SIP losers scan (by_source losers:<session>, one file a session)
  - 19 the loss review (journal/losses/<day>.jsonl: a losing round trip a line, the last line of an id current;
    by_ticker the ticker, by_source loss:<account>; internal, the news headlines included)
  - 20-39 open_crypto
  - 40+ free

  A number is never reused. The pick replay was kind 11 until this install (2026-11-02): in older days a kind-11 record keyed
  `snapshot:replay` is a pick replay (readers find it by that key, never by the number). The learn and pattern
  databases number their own kinds in their own files.
- **Keys per kind:**
  - by_time: every record.
  - by_ticker: news and hot items' symbols, and a ledger line's ticker(s). The key holds 12 bytes: a longer ticker
    gets no key and is logged once, never truncated. A query for it finds nothing.
  - by_rating: only records with a news rating (news items, hot entries and events).
  - by_source: one namespace per kind:
    - news: the api names
    - hot events: `hot:<event>`
    - snapshots: `snapshot:<name>`
    - ledger lines: the account (`paper`, `live`, `paper-night`, `core:<name>`) and `ev:<event>`

    These are what the cockpit and `--source` queries use.
  - by_id: news / hot ids, the order's client id.
- **Seqlock:** a batch turns the commit block's generation odd before its first `events.gxd` write and keeps it odd
  through every B-tree insert, node splits included, until the commit makes it even. Index readers skip an odd
  generation and read again when it changed during their walk. `osa_db_reader.h` Poll reads only `events.gxd` (append
  only) up to the committed end and sequence, with each record's CRC.
- **Lines:** only lines that end in `\n` are read; a torn last line waits for its newline (the trader's
  `Ledger.append` finishes a torn line before writing).
- **Resume:** on start, the database, not `sources.json`, says where each file was read to. A crash between a commit
  and the offsets save re-reads from the records' ends and inserts nothing twice. The learn and pattern databases
  save offsets after the commit and look each key up in `by_id` first.
- **Node:** `RecordHeader.node`, byte 45, is the writing node: `$OSA_NODE_ID` (1-255), else a hash of the host name;
  0 = not recorded (older records, or the SQLite backend).
- **Per-node data:** `realtime/` and `archive/` are made on each node from the synced JSONL (`--rebuild DAY`), so
  `$OSAvar/osa_monitor/realtime/` and `archive/` (and `$OSAvar/osa_patterns/`) must not be synced between nodes;
  `osa_monitor/journal/` (the cockpit scorer's output and its bar cache) may be. The archive stays one folder per day
  (`archive/YYYY/MM/DD`), so no file nears the 2 GB limit of a 32-bit offset.

## Snapshots (KIND_HOT_STATE, KIND_NEWS_STATUS, KIND_RUNNERS)

Besides the append-only lines, osa_ingest writes the whole of three state files into today's day database, as
compact JSON, each time its content changes (checked on each wake and every 5 s scan; once a run it reads what
today already has, so a restart writes nothing twice; a file over 4 MB is skipped with a message):
`news/hot/hot_list.json` (kind 4), `$OSAvar/osa_news_manager/state.json` (5) and `news/hot/runners.json` (6), each
indexed by_time and by_source (`snapshot:hot_list`, `snapshot:news_status`, `snapshot:runners`;
`osa_ingest --dump DAY --source snapshot:hot_list`). `--rebuild` of today writes today's again (an older day's
can't be: only the current files exist). Readers that don't know a kind skip it; the news gate table reads only
news items and hot events, so it is unchanged.

## Trader ledgers and the session list replay (KIND_TRADE_EVENT, KIND_PICK_REPLAY)

osa_ingest also follows today's and yesterday's trader ledgers - `trading/<api>/<mode>/<day>.jsonl`, the night
ledger `trading/<api>/paper/night/<evening>.jsonl` and each dev core's `cores/<name>/trading/<api>/<mode>/<day>.jsonl`
- and writes each line as a kind 10 record in its file's day: by_source keys the account (`paper`, `live`,
`paper-night`, `core:<name>`, another broker `<api>:<mode>`) and `ev:<event>` (`ev:refused`, `ev:placed`, ...),
by_ticker keys its ticker, the intent's ticker and a flattened line's sold tickers, id64 the order's client id.
`screeners/sip/validation/sip_session_scores.json` (each session list replayed) is a kind 11 snapshot
(`snapshot:replay`). `--rebuild DAY` reads the day's ledgers again. The cockpit window (cpp/osa_cockpit) and its
journal scorer use them:

    osa_ingest --dump 2026-11-02 --source paper            # the paper account's day
    osa_ingest --dump 2026-11-02 --source ev:refused       # every refusal of every account
    osa_ingest --dump 2026-11-02 --ticker INO              # news, hot events and trade events of a ticker

## The learning database: osa_learn_ingest

`cpp/bin/osa_learn_ingest` keeps the runner-learning job's records (`osa_news.sh learn`, python/osa_news/osa_news/
learn) in their own DataReel 7.3.1 object database, separate from the news day databases, for fast queries by
phrase, ticker, catalyst, miss reason, session and day (the monitors' post-analysis, the run-probability score):

    <learn>/runners/<day>.jsonl, <learn>/phrases/items/<day>.jsonl, <learn>/archive/YYYY/MM/*.jsonl.gz
                                 the master copy (append only; <learn> = $OSA_LEARN_OUT, else $OSA_DATA/learn)
    $OSAvar/osa_learn/learn.gxd  the records (the 64-byte RecordHeader + the raw JSONL line; kinds 10 runner,
                                 11 signal, 12 miss, 13 false alarm, 14 phrase hit, 16 action)
    by_day, by_ticker, by_tag, by_session, by_id .btx   by_tag: catalysts, miss reasons, phrases and the record
                                 type, each as a letter + the FNV-1a 64 hash of the lower-case text
    commit.bin, learn.jnl, learn.lock, sources.json     the commit block, the write-through journal, one writer,
                                 how far each file was read

Each key (the learn job's `key`) is a record once: it is looked up in by_id before it is added, so reading a file
again (a restart, a crash between the commit and sources.json) adds nothing. The start recovers the journal and
checks every record and index count; a database that isn't sound is made again from the JSONL.

    osa_learn_ingest --once | --follow       read what is new (follow: every 2 s)
    osa_learn_ingest --rebuild               from scratch, every live and archived file
    osa_learn_ingest --stats
    osa_learn_ingest --query [--ticker T] [--type T] [--session S] [--catalyst C] [--reason R] [--phrase P]
                     [--from DAY] [--to DAY] [--limit N]      JSON lines

Python: `osa_news.learn.db.query(...)` (the program, else a scan of the JSONL with the same result).
Checked 2026-11-01 on the runner study's output (64 days, 17,892 lines, 13,518 keys): a rebuild 1.5 s, a ticker
query 3 ms, every query equal to the JSONL scan; `test_osa_learn_ingest.py`: parity, rebuild = incremental with an
archived day, no key twice, 8 kill -9 rounds mid-burst. Built on RHEL 10 and Rocky 9 (needs zlib; skipped without).

## The pattern database: osa_pattern_ingest

`cpp/bin/osa_pattern_ingest` keeps the pattern job's records (`osa_patterns.sh collect`, python/osa_sip/osa_sip/patterns)
in their own DataReel 7 object database, `$OSAvar/osa_patterns/` (kinds 20 pattern, 21 detection, 22 outcome, 23 session
candle; indexes by_day, by_ticker, by_tag, by_kind, by_id). The same design as osa_learn_ingest: JSONL master copy under
`$OSA_DATA/patterns`, each key once, journal, verify and rebuild. See docs/automation/osa_patterns.md. Tests:
`python3 cpp/osa_ingest/test_osa_pattern_ingest.py`.

## Late lines in older day files

The news store appends an item to the day it was **published**, up to its `keep_days` (90) back, and writes a merged
line again when it learns a new symbol. So an older day's `news.jsonl` keeps growing for weeks: on 11/06, 37 files
grew in 5 minutes. Before 2026-11-06 osa_ingest followed only today's and yesterday's files, and the late lines were
missing from the realtime days (10/28-11/03).

- **What is followed:** every store day file of the last 90 days. A day file is **closed** once its day is older than
  that: the store refuses such items, and its `archive()` gzips and removes the folder. Until then, the JSONL must
  not be deleted, even after an export.
- **Days still in realtime/:** the last 4 (the gate's look-back) are read at once. Since 11/13/2026, a late line of a
  day other than today goes to the news gate at once but is added to its day's database in a **batch**, every
  `--late-batch-sec N` (`OSA_INGEST_LATE_BATCH_SEC`, default 900 s; 0 = each line at once, as before).
  - The batch also runs before the 10-minute archive check, the late pass, midnight and a stop, and at once when
    20000 lines are waiting.
  - Why: each commit of an older day made the gxrepl copy on the backup rebuild that whole day's indexes (1-2 GB). That
    was about 30 times an hour, holding the realtime set's apply lock ("busy").
  - A kill loses nothing: the start reads each file on from its day's own records, so waiting lines are read again.
  - A reader of an older day's database (a dump, a GUI) sees a late item up to N s later. Today's lines and the gate
    are not delayed.
- **An archived day during the day:** its file growing is only noted. It is not reopened, archived or published, so
  there is no copy and no "not archived" warning from the process checker.
- **The late pass:** once a night, at the first check after 20:30 ET (recorded in `var/osa_monitor/late_pass.json`,
  so a restart doesn't repeat it), it does this for each archived day whose file grew:
  1. The day comes back to `realtime/<day>` with one rename.
  2. Its late lines are added, read on from where the day's own records end. `sources.json` only says whether the
     file grew, so a stale one adds nothing twice.
  3. The day is archived and published to `db/realtime` again, once.
  `late_pass.json` holds the night's days, line count and bytes published. `--once` runs a late pass every time.
- **The late window (`--late-days N`, `OSA_INGEST_LATE_DAYS`, default 14):** the late pass adds late lines only to
  archived days up to N days old.
  - **Older days:** their late lines are counted and logged (`late_pass.json`: `skipped_days`, `skipped_lines`), and
    the day is not published again. Every republished day goes over the DRCM mirror whole (about 0.83 GB for a market
    day), so without a limit a few late lines would resend about 50 GB a night once 90 days are held.
  - **Nothing is lost:** the lines stay in the store JSONL and in the news object database, which follows every open
    day.
  - **A wider window catches up:** a skipped line is never marked as read in the day's records, so the next late pass
    with a larger N adds it.
  - **Size:** measured 11/06 16:35-17:05, the late bytes split as 52 KB into days 4-14 days old and 70 KB into older
    ones. With N = 14, a steady night republishes about 8 market days, roughly 7 GB over the mirror; with N = 7, about
    3, roughly 2.6 GB.
- **Publishing cost:** publishing clones files (FICLONE: XFS with reflink=1, btrfs) where the file system can. It
  falls back to a byte copy.
- **A day osa_ingest never held:** it is not started from late lines. `--rebuild DAY` makes the whole day.
- **The news gate:** late lines of older days don't enter it, because they are past the gate's look-back.

## The index key (11/21/2026, synced from PROD)

Every .btx of the three stores (osa_ingest, osa_pattern_ingest, osa_learn_ingest) holds the standard key
(`osa_std_key.h`, `osa_ingest_std_key.h`, the same sources as PROD's osa_prod): bytes 0-15 the prefix, 16-23 the event
time big endian with the sign bit flipped, 24-31 the sequence big endian, 32 the subject, 33-39 zero, then the
record's address in the data file as the 8-byte value (little endian, compared as a number after the key bytes). The
bytes sort as plain bytes, so DataReel 7.5's Python reads and writes the same files: `datareel.BTree(path, 40)`. The
store's version says the layout, as PROD: the realtime day's commit block version 2 (REALTIME_DAY_VERSION; days
written before say 1), the pattern database 2, the learning database 3.

A store of the old layout (the 48-byte osadb::KeyData compare) is never read with the new key:
- a realtime day: `osa_ingest --dump/--stats` refuse it (exit 3); a writing osa_ingest (--once/--follow/--recover/
  --rebuild) rebuilds the indexes of a day it opens from its events.gxd first (as `--rebuild-index DIR`)
- the pattern and learning databases: `--query` refuses it (exit 3), the writer's next --once/--follow rebuilds it
  from the JSONL masters

Tests: automate/tests/run_osa_std_key_dev_tests.sh (DEV's stores on the standard key, and DEV's and PROD's binaries
byte-equal from the same input).
