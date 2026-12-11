# osa_news_db file formats

This is the on-disk layout of the news object database (`cpp/osa_news_db`) and of its nightly text export. The design
is in `docs/design/osa_news_oodb.md`, and the commands are in `README.md`. Every integer is little endian.

## Where things are

| Path | What | Kept |
|---|---|---|
| `$OSAvar/osa_news_db/oodb/YYYY/MM/DD/` | the working copy of a day: the writer adds to it while the day's store file can still grow | until the day closes (below), then removed by `--nightly` |
| `$OSAvar/osa_news_db/oodb/sources.json` | how far each input file was read (saved after each commit; only a hint, see Resume) | always |
| `$OSAdb/news/oodb/YYYY/MM/DD/` | the published copy of a day (read only; a copy of the working copy made by `--nightly`, one rename) | forever |
| `$OSAdb/news/export/YYYY/MM/DD.txt.gz` | the day's text export, gzipped; then `DD.v2.txt.gz`, `DD.v3.txt.gz` ... when a later export differs | forever: this is the protected asset |
| `$OSAdb/news_learn/export/YYYY/MM/DD.txt.gz`, `$OSAdb/news_learn/oodb/YYYY/MM/DD/` | the same for news learning | the same |

**When a day closes.** The news store appends an item to the day it was published, up to its `keep_days` (90) back,
and writes a merged line again when it learns a new symbol, so an older day's `news.jsonl` keeps growing.
- **While open:** a store day file is open while its day is within the last 90 days. The writer follows every open
  day file, not just today's and yesterday's.
- **Closed:** after that the store refuses items for the day, and its `archive()` gzips and removes the day folder.
  The JSONL is never removed by this program.
- **The day's last steps:** once its store file has closed, `--nightly` writes the day's final export (after a round
  trip check) and its published copy, then removes the working copy.

**Exports go only to the allow-list.** That is `$OSAdb/news/export` (and, in the tests only, the folder named by
`OSA_NEWS_DB_TEST_EXPORTS`).
- Symbolic links are resolved first, and a link that points nowhere is refused.
- A path under `screeners/`, `profiles/` or `data/fam` is refused in any case.
- `--import` writes only under `$OSAvar/osa_news_db`, the writer's own folder, or `$OSAdb/news/oodb`.

## One day's database (a DataReel 7 POD)

| File | What |
|---|---|
| `objects.gxd` | the POD data file (gxDatabase): the DayHead in its static area, then the persistent objects |
| `by_event.btx` | POD index 0: event id → object |
| `by_symbol.btx` | POD index 1: ticker → the mentions, hot entries, hot events, checks, technical checks and runners keyed under it |
| `by_hotkey.btx` | POD index 2: hot key `<id16>:<TICKER>` → HotEntry |
| `commit.bin` | the seqlock commit block the readers check (4096 bytes, mapped) |
| `news.jnl` | the write-ahead journal (gxdJournal) over the data file and the three index files |

### A persistent object

Every class derives from DataReel's `gxPersistent` and writes itself into the POD data file with its own `Write()`;
`Read(address)`, `Find()` (by event id, index 0) and `ObjectLength()` are its other persistent functions.

```
gxObjectHeader   16 bytes   ClassID (the class id below), ObjectID (the day's sequence, from 1)
NewsLinks        56 bytes   magic 'OSNO' (u32), body version (u16), node (u8), flags (u8: 1 = overflow),
                            CRC-32 of the body (u32), body length (u32), body capacity (u32), pad (u32),
                            parent, next sibling, first child, last child (i64 addresses in this file; 0 = none)
body             capacity   the members, then zero padding up to the capacity
```

- **Capacity:**
  - NewsDay and NewsSession reserve 4096 bytes, HotEntry 4096 and Runner 2048, so they are rewritten in place as
    facts arrive.
  - NewsItem reserves a quarter more than its body plus 512 bytes, since the store adds symbols to it.
  - Every other object is exactly its body.
- **Overflow (11/23/2026):** a NewsItem always carries its last store line's `symbols` and `subjects`. When its body
  outgrows the space it reserved, the body moves to an overflow block and the object keeps its address (so its tree
  links, its index entries, the references to it, from this day and from the news learning days, stay as they are):
  - NewsLinks `flags` has bit 1, and the body in place is a stub: the u16 body version, the event id (a u32 length,
    then its bytes), then the i64 address of the overflow block. The CRC and the length are the stub's.
  - The overflow block is a block of its own in `objects.gxd` (gxDatabase `Alloc`, in the batch's journal
    transaction): a 32-byte head (magic 'OSNV' (u32), body version (u16), pad (u16), CRC-32 of the body (u32),
    body length (u32), body capacity (u32), pad (u32), the object's address (i64)), zeros up to byte 128, then the
    body and zero padding up to its capacity (a quarter more than the body plus 512 bytes).
  - A body that outgrows its overflow block moves to a new one, and the old block is deleted (the data file's free
    list). `Read` follows the stub, so readers, the export and the replication see the whole object.
- **Tree links:** a link is changed by an 8-byte write in place. A rewrite changes only the body, its CRC and its
  length.

**The body** is the class's members in the order its `members()` lists them, after a u16 body version (1; every news class is version 1. A class that adds members later raises its own version, `latest_version()`, and visits the new members behind `Visitor::since(version, name)`: a body of an older version has them not, is read with their defaults and written back unchanged; an export line without them imports as that older version. The NewsLinks `version` byte is the body's version):
- a number (i64 or f64): 8 bytes
- a string: a u32 length, then its bytes
- a list: a u32 count, then each string
- a reference: an i64 address in this file (0 when it is in another day or not known), then the target's event id
  as a string
- a number list: a u32 count, then each f64 (NaN = no value); in the export, `[n,n,...]`

Every body starts with the common members: `event_id`, `time_us`, `node`, `src`, `src_off`. The class's own members
follow, and `narrative` is last.

| Class id | Class | Parent |
|---|---|---|
| 1 | NewsDay | none (the root) |
| 2 | NewsSession (closed, pre, regular, post, evening) | NewsDay |
| 3 | NewsItem | its MarketStory |
| 4 | SymbolMention | NewsItem |
| 5 | Rating | NewsItem |
| 6 | ItemVersion | NewsItem |
| 7 | HotEntry | its session |
| 8 | HotEvent | HotEntry |
| 9 | InstantCheck | HotEntry |
| 10 | TechCheckSnapshot | HotEntry |
| 11 | Runner | its session |
| 12 | MarketStory (the market branch's story root) | its NewsSession (the session of its first item) |
| 13 | Reaction (bar-store references after the story's first item) | MarketStory |
| 14 | Link (to a world event, an earlier story, ...) | MarketStory |
| 15-19 | reserved: news | |
| 90 | WorldDay (the world branch's day) | NewsDay |
| 91 | WorldEvent | WorldDay |
| 92 | WorldStory (a world item: a NewsItem's members) | WorldEvent |
| 93 | Entity | WorldEvent |
| 94 | ImpactRating | WorldEvent |
| 95 | MarketReaction | WorldEvent |
| 96 | WorldLink | WorldEvent |
| 20 | LearnDay (news learning: a learned day) | none (the root) |
| 21 | RunnerCase | LearnDay |
| 22 | Signal | its RunnerCase (else the day) |
| 23 | Miss | its RunnerCase (else the day) |
| 24 | FalseAlarm | LearnDay |
| 25 | ClosedItem | LearnDay |
| 26 | PhraseStat | LearnDay |
| 27 | Priors | LearnDay |
| 28 | ItemOutcome | LearnDay |
| 29 | StackEvent | LearnDay |

Class ids are never reused.

### The index key (store version 2: the standard key, `cpp/osa_ingest/osa_std_key.h`)

Since 11/20/2026 (the OCA change, applied to OSA) every index entry is 48 bytes: a 40-byte key compared as plain
bytes (`memcmp`), then the object's address as the 8-byte value, compared as an unsigned number. It is the entry of
DataReel 7.5's Python `datareel.BTree(path, 40)`, so a day's `.btx` written by C++ and one written by Python are the
same file and sort the same.

| Bytes | Field |
|---|---|
| 0-15 | prefix (see below) |
| 16-23 | the time (`event_us`), big endian with the sign bit flipped (signed order = byte order) |
| 24-31 | seq (the object's sequence), big endian |
| 32 | subject: the object's class id in `by_symbol`, 0 elsewhere |
| 33-39 | zero |
| 40-47 | the value: the object's address in `objects.gxd`, little endian |

| Index | prefix | time |
|---|---|---|
| by_event | the FNV-64 of the event id (8 bytes, big endian), then zeros | 0 |
| by_symbol | the ticker (at most 16 bytes; a longer ticker gets no key, logged, never truncated) | the object's time |
| by_hotkey | the FNV-64 of the hot key | 0 |

A lookup starts at the prefix's lowest key (`osakey::low`) and walks while the 16 prefix bytes match. The order is the
old one (prefix, time, seq) for every key; keys equal in those three now also order by subject, then address.

**Version 1** (before 11/20/2026) held `osadb::KeyData` (prefix, little-endian `event_us`, `seq`, `fau`, `subject`)
compared as numbers. The store's version (the day head's and `commit.bin`'s `version`) tells them apart: every open
(the readers, the writer, `--keys`) refuses a day whose version is not 2 ("old index layout ... rebuild the day") and
never reads it with the new key. A version 1 day is rebuilt: moved aside, then `--import`ed from its export (or a
`--dump` of it by the version 1 binary), or `--backfill`ed from the JSONL. `osa_news_db --keys DAY` prints every
entry in key order; `automate/tests/run_osa_std_key_newsdb_tests.sh` checks it against Python's `range()`.

An FNV collision reads on: the object found must carry the same event id.

### The DayHead (the data file's static area, 512 bytes reserved)

`magic 'OSNH'` (u32), `version` (u32: 2 = the standard index key), `objects` (u64), `last_seq` (u64), `root` (i64, the NewsDay), `sessions[5]`
(i64), `day[12]`.

- **Written in the batch:** every batch writes it inside its journal transaction, so after a crash and a replay it
  says exactly what the files hold.
- **Reconciled at open:** the writer's open moves `commit.bin` to it, logging "commit block moved to the day head".
  That covers a crash between the journal commit and the commit block move, which used to leave `commit.bin` behind
  so its sequence numbers were used again.

### commit.bin (the seqlock)

`magic 'OSNC'` (u32), `version` (u32), `generation` (u64), `objects` (u64), `last_seq` (u64), `gxd_eof` (i64),
`heartbeat_us` (i64), `writer_pid` (i32), `day[12]`, `root` (i64), `sessions[5]` (i64).

- **The writer:** the generation is odd from a batch's first write until its commit (every object write, link write
  and index insert happens inside).
- **A reader:** it waits for an even generation, reads, and reads again if the generation changed. It sees only
  objects with `seq <= last_seq`.
- **Exports:** an export reads every body inside one such view.

### Resume

`sources.json` holds each input file's id and read offset. It is saved after the commit, so a crash can leave it
behind. Reading lines again adds nothing, for two reasons:
- Every object is looked up by its event id before it is written.
- An item skips any store line at or before the last one applied to it: the largest `src_off` of the same `src`
  among the item and its children.

Only lines that end in `\n` are read.

`--check DAY` confirms all of these hold:
- the tree reads through every class
- sequences are unique and at most `last_seq`
- the tree's count equals the committed objects
- every event key finds its own object
- `commit.bin` equals the DayHead

## The text export

The file is `DD.txt.gz`: the gzip of the text below. Its header has no file name and time 0, so the same day always
gives the same bytes. The checksum line is over the text, not the gzip. A build without zlib writes a plain
`DD.txt`. `--import` reads either form, and a plain `DD.txt` from before counts as the first version. The round trip
compares the texts. An export is about a tenth of its text: 11/05's news learning text is 80 MB, its `.txt.gz` 8.8 MB.

```
#osa-news-export 1 day=YYYY-MM-DD objects=N
<class>\t<lid>\t<members>\t parent=<lid>|- \t<narrative>
...
#checksum sha256=<hex of every line above, each with its \n> objects=N
```

- **Sections:** `#section market` before the sessions and `#section world` before the WorldDay (a news day); the
  checksum covers them and import skips them.
- **Order:** one object per line, in tree order (preorder: the day, each session, then its children). `lid` is the
  line's local id, from 1.
- **Members:** `name=value`, separated by spaces, in `members()` order with the common members first:
  - a string is quoted, with `\\ \" \t \n \r` escaped
  - a list is `[..]` of quoted strings
  - a number is bare (doubles with 17 significant digits, so a round trip is exact)
  - a reference is a local id, or `@<event id>` for an object in another day, or `-`
- **Narrative:** tabs, newlines and backslashes are escaped (`\t`, `\n`, `\\`).
- **No clock:** the export holds no wall-clock time, so the same day always gives the same bytes.

**Import** (`--import DAY --from FILE --into DIR`):
- **Checked first:** the checksum and the day are checked first. A changed file is refused, and so is a folder that
  already holds a database.
- **Two passes:** each object is created in order through its class's `Write()`, then references that pointed
  forward are fixed in place.
- **Locked:** it takes the writer's lock when it goes into the writer's folder (refused while `--follow` runs), and
  otherwise a lock beside the target.

`--roundtrip DAY` exports the day, imports it into a scratch folder and exports it again. The two must be
byte-identical. `--nightly` runs this before it writes a closing day's final export.

## The calendar section

An export has `#section market`, `#section world` and `#section calendar` lines, in that order, before each branch's
objects (CalendarDay 15, then its CalendarEntry 16 objects). The checksum covers them, and `--import` skips them.
CalendarEntry's numbers (consensus, prior, actual, surprise, typical move, revenue) are `nan` when unknown; its
revisions are text, `<at> <field>: <old> (<old source>) -> <new> (<new source>)`, at most 24.

## News learning (osa_news_learn_db)

- **Same layout:** a POD per learned day in `$OSAvar/osa_news_db/learn/YYYY/MM/DD`, published to
  `$OSAdb/news_learn/oodb`.
- **Exports:** the header is `#osa-news-learn-export 1 day=...`, and the files go only under
  `$OSAdb/news_learn/export`.
- **Learning classes:** the learning classes (except LearnDay, PhraseStat and Priors) have their members in this
  order:
  1. `keys` (the learn job's record keys)
  2. the derived members
  3. the common typed members (symbol, session, day, price_bucket, rating, rule, source, float_shares, short_float,
     market_cap, crowded, bot_trap, regime)
  4. the class's typed members
  5. `absent`, `nulls`
  6. the facts: `num_names` / `nums`, `text_names` / `texts`, `flag_names` / `flags`
  7. the revisions: `rev_times` / `rev_changes`
- **Flags:** a flag member is an i64 (1 / 0, -1 = not set) in the body and the export.
