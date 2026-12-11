# osa_news_db: the news object database

The design is `docs/design/osa_news_oodb.md`. This program builds typed news objects from the same inputs as
`osa_ingest` and runs beside it in **shadow**: no reader uses it yet. The cut-over comes after 5 matching sessions,
with each reader switched one at a time. No JSONL is removed until then.

## Objects (class ids 1-29, never reused; 12-16 are the branches below)

```
NewsDay (1)                      one per ET day; counts, tone; @learn:<day>
└─ NewsSession (2) x5            closed 00:00-04:00, pre, regular, post, evening 20:00-24:00; @learn:<day>:<session>
   ├─ NewsItem (3)               title, summary, url, publisher(s), APIs, kind, tags, symbols, subjects,
   │  │                          published / fetched, rating, rule, confidence, trades_in (<day>:<session>)
   │  ├─ SymbolMention (4)       ticker (any length), about (subject) or only mentioned
   │  ├─ Rating (5)              by the rules, the instant check, or the 04:00 recheck
   │  └─ ItemVersion (6)         a later line with a new API or a new rating
   ├─ HotEntry (7)               key, symbol, the item it came from, facts (price, float, short, market cap,
   │  │                          runway, liquidity), queue state, run probability, timings
   │  ├─ HotEvent (8)            checked / ordered / requeued / ...
   │  ├─ InstantCheck (9)        verdict, rating after, points, reasons, the quote
   │  └─ TechCheckSnapshot (10)  the 7 checks, verdict, reasons, news vs technical points,
   │                             @learn:<day>:<phase>:run:<stamp>:decision:<TICKER>
   └─ Runner (11)                symbol, gain, volume, first / last seen, the day's items about it
```

- **Narratives:** every object has one, built by `news_narrative.h` from its own members.
- **Event ids:** the format is in `cpp/osa_ingest/osa_event_id.h`, shared with the learning DB's ids. They're used for
  references across days and databases.
- **Day placement:** an event goes in the day of its own time (osa_ingest's rule: hot = seen, checked = checked,
  ordered = ordered, requeued = fresh_at). A reference to an earlier day is by event id only, so references point
  back in time and a closed day never changes.

## Files

The byte layout is in `FORMAT.md`. Each day `<out>/YYYY/MM/DD/` (default `$OSAvar/osa_news_db/oodb`) is a DataReel 7
**POD**: the persistent objects in a gxDatabase data file plus three gxBtree index files, all under one gxdJournal.

| File | What it holds |
|---|---|
| `objects.gxd` | The DayHead (static area), then the persistent objects. Each object is a `gxObjectHeader` (class id, object id = the day's sequence), its `NewsLinks` (parent, next sibling, first and last child; the body's CRC, length and capacity), then the typed body |
| `by_event.btx` | POD index 0, the entry point by event id (FNV-64 of the id). It is also how nothing is added twice (`Find()`) |
| `by_symbol.btx` | POD index 1, the finder: ticker → mentions / hot entries / runners / checks. A ticker over 16 characters gets no key and is logged |
| `by_hotkey.btx` | POD index 2: hot key → HotEntry |
| `commit.bin` | The seqlock commit block the readers check. It mirrors the DayHead and is moved after each journal commit |
| `news.jnl` | The write-ahead journal: one batch is one transaction, replayed at the next open |

- **Persistence:** every class derives from `gxPersistent` (`gpersist.h`) and stores itself through its own `Write()`
  / `Read()` / `Find()` / `ObjectLength()`. The member list (`members()`) is written once per class and drives the
  persistent body, the text export and the import.
- **Seqlock:** a batch keeps the generation odd from its first write through every object write, link update and
  B-tree insert. Readers retry when it changed, and an export reads every body inside one such view.
- **Commit-block reconcile:** the DayHead is written inside each batch's journal transaction. After a crash and a
  journal replay, the writer's open moves `commit.bin` to it ("commit block moved to the day head"), so no sequence
  number is used twice.
- **Torn lines:** only lines that end in `\n` are read.
- **Resume:** `sources.json` holds the read offsets and is saved after the commit. Reading a file again adds nothing.
  Every object is found by its event id first. Each item also keeps the offset of the last store line applied to it
  (the largest `src_off` among the item, its mentions, versions and ratings), and a line at or before it is skipped.
  So an older line read again is never compared with the item's later state as if it were new: before 11/06 that
  made false ItemVersion and Rating objects on a reread (10/30: +48 and +373).

### Open and closed days

The news store appends an item to the day it was published, up to its `keep_days` (90) back. It also writes a merged
line again when it learns a new symbol. So an older day's `news.jsonl` keeps growing for weeks: on 11/06 the 10/27
file still grew, with lines up to 14+ days late.

- **Open:** the writer follows every store day file of the last 90 days, and late lines land in their own day.
- **Closed:** a day file is closed once its day is older than 90 days. The store then refuses its items and its
  `archive()` removes the folder. The JSONL is never removed by this program, and never while it can still grow.
- **Nightly (`--nightly`, cron 00:35 ET, not enabled yet; the working copies are written in place, so only these
  publishes copy, and they are reflink clones where the file system has them):**
  - Yesterday's export goes to `db/news/export/YYYY/MM/DD.txt.gz`, and yesterday's database is copied to
    `db/news/oodb/YYYY/MM/DD`.
  - A closed day gets its final export (round trip checked) and its published copy, then its working copy in var is
    removed.
  - When `--follow` is running, it does the step on request (`nightly.request` / `nightly.result` in `<out>`).
  - Guards (11/20/2026, as PROD): a day is never exported, published or removed when it is not sound (`--check`),
    when its JSONL has items but its tree holds no NewsItem or WorldStory (a world-only day counts), or when its
    published copy holds more objects than it. The day is left exactly as it is, reported as `refused`, exit 1.
  - `--republish-days N` (default 7): the open days of the last N whose working copy changed since it was published
    (late lines) are published again (`republished` in the report; no export, that is written at the day's close).
  - A day whose `commit.bin` names no root over an `objects.gxd` that holds data is never given a new root: its lines
    are held until the day is rebuilt (`--backfill` into a scratch `--out`, then `--import`).
  - Day source: `db/news/store/<day>/news.jsonl`, then its archive `db/news/archive/<day>*.gz` (in `--backfill`,
    `--parity` and the guard); the old `data/news/store` tree only when there is no `db/news/store` at all.

## Commands

```
osa_news_db --once                       what is new in every open store day file and today's / yesterday's hot inputs
osa_news_db --follow                     the same every 2 s (the shadow writer: the news manager keeps it running at
                                         nice 10, news_db_enabled; heartbeat <out>/writer.json)
osa_news_db --backfill FROM [TO]         past days: store files + osa_ingest's realtime days
osa_news_db --nightly                    yesterday's export + published copy; closed days' final exports, retired
osa_news_db --export DAY [--to FILE]     db/news/export/YYYY/MM/DD.txt.gz (gzipped text; --to FILE writes FILE.gz);
                                         a changed day writes DD.v2.txt.gz beside it; --import reads .gz or plain
osa_news_db --import DAY --from FILE --into DIR   checksum checked; locked; only into var/osa_news_db or db/news/oodb
osa_news_db --check DAY                  the day is sound: tree, sequences, keys, commit.bin = the DayHead
osa_news_db --roundtrip DAY              export, import into a scratch folder, export again: must be identical
osa_news_db --parity DAY                 against the JSONL and osa_ingest's realtime day (JSON, rc 0 = match)
osa_news_db --dump DAY | --stats DAY
osa_news_db --fill-reactions DAY [TO]    read the bar store into the days' Reaction / MarketReaction moves (writer lock)
osa_news_db --reactions DAY              the day's reaction fill as JSON: windows filled / no bars / pending, symbols
                                         with and without bars (read only)
osa_news_db --query --symbol T [--days N] | --event ID | --hot KEY [--day DAY]
options: --data DIR --var DIR --db DIR --out DIR --root REALTIME_DIR
```

- **Export format:** a `#osa-news-export 1 day=... objects=N` header, then one object per line in tree order. Each
  line has five tab-separated fields: class, local id, members (`name=value`; strings quoted, lists `[..]`, references
  as a local id or `@event-id`), `parent=<lid>`, and the narrative. Then `#checksum sha256=<hex> objects=N`.
- **Where exports go (an allow-list):** only under `db/news/export` (in the tests, also `OSA_NEWS_DB_TEST_EXPORTS`).
  Symbolic links are resolved first, and a link that points nowhere is refused. A path under `screeners/`,
  `profiles/` or `data/fam` is refused in any case.

## Tests

`python3 cpp/osa_news_db/test_osa_news_db.py` uses synthetic data only. It covers:
- objects and entry points, sessions and learning ids
- versions and dedupe, long tickers
- export / import / round trip, a tampered export refused, an export written once
- the privacy refusal and the export allow-list (fam, all_stocks, proc/admin, links), the import lock
- a late append to a 5-day-old store file, a closed day file not followed
- a crash right after a journal commit: commit.bin reconciled to the DayHead, `--check` sound
- `--nightly`: exports, published copies, a closed day retired, no JSONL removed (served by a running writer)
- a torn last line, offsets lost after a commit
- kill -9 in the middle of a day, then a resume
- a reader during writes

## News learning (osa_news_learn_db, step 2)

`cpp/bin/osa_news_learn_db` (news_learn_db.cpp) holds the learn job's records as DataReel persistent objects. It runs
in **shadow** beside `osa_learn_ingest`: nothing reads it yet, and the learn JSONL stays the master copy. There is
one database day per learned trading day, in `$OSAvar/osa_news_db/learn/YYYY/MM/DD` (a POD, as above).

```
LearnDay (20)                   the learned day: counts; @news:<day>
├─ RunnerCase (21)              runner / dump: session, direction, move, dollars, first 5% / peak, caught, lead;
│  │                            the news database's Runner (@news:<day>:runner:T:<session>) when it saw it
│  ├─ Signal (22)               a news item before the move: the NewsItem (@news:<publish day>:item:<id>),
│  │                            lead, rating, rule, title
│  └─ Miss (23)                 why the stack missed it: reason, detail, stage
├─ FalseAlarm (24)              an up-rated item with no move: the NewsItem, best move in the hour / to the close
├─ ClosedItem (25)              an overnight item and the next session (gap, pre-market high / low, dollars, ran);
│                               its NewsItem and the next pre-market NewsSession
├─ ItemOutcome (28)             what the stock did after an item (news record) and the item's phrases (phrase_item)
├─ StackEvent (29)              the stack's own observations: surge, check, action
├─ PhraseStat (26)              a phrase's day (n, up, down, sum of moves, the first 20 items that had it)
└─ Priors (27)                  the priors table learned that night (P(run / move / dump) by factor and bucket)
```

- **Typed members (`record()`):** every field that learning reads (priors, trends, phrases), a query filters on, or
  the narrative names is a typed member named like the field. Numbers are NaN when null, and flags are -1 when absent.
  - Every learning class has symbol, session, day, price_bucket, rating, rule, source, float_shares, short_float and
    market_cap.
  - The crowded / bot_trap flags and the regime text are tags for the learn job to write. It doesn't write them yet,
    so they are -1 and "".
  - `absent` / `nulls` list the members a record didn't have or had as null, so it is rebuilt exactly.
  - `derived()` holds the members that are not record fields: direction, and the references.
- **Facts (the schema allow-list):** the other fields are kept only when `FACTS_ALLOWED` (news_learn_db.cpp) names
  them for the record type. Names are exact, `prefix*`, or `#` for digits. Facts are typed: numbers, texts and flags,
  with nested fields as `a.b` and list items as `a[i]`.
  - A field the schema does not name is **refused**: logged once, and listed on the LearnDay (`unknown_fields`) and
    in `--parity` (`refused_fields`).
  - A phrase record merged into an ItemOutcome has its fields as facts under `ph.`, and its phrases as a member.
  - The promoted fields and the remaining facts per type are listed below.
- **A key learned twice:** the later line holds. The earlier one is kept on the object as a superseded revision:
  `rev_times` (its time) and `rev_changes` (`<rev>:<field>=<old value>`). The narrative and the export show it, and a
  reread adds nothing (a line at or before the one held is skipped).
  - `--parity` lists such keys as a known, explained difference against osa_learn_ingest, which keeps the first line.
  - The learn job wrote 98 such keys from 11/02 to 11/05: a hot entry requeued at night and again at the 4:00 open.
    Since e733530 it writes one key per requeue stage.

| Record type | Typed members (besides the common ones) | Facts (allowed) |
|---|---|---|
| runner / dump | label, first5, first5_et, first10_et, peak, peak_et, extreme_pct, peak_pct, dollars, volume, avg_volume, ref, caught, caught_by, caught_by_all, lead_min, hot_lead_min, sip_lead_min, news_count, mention_count, news_rules, news_ratings, ledger_status | caught_at, first10, ledger_first_fill_et, m#_* (m15/m30/m60 accel, cum_ratio, hot, listed, news, news_rating) |
| signal | item, runner_key, title, publisher, published, fetched, minutes_before_first5, conf, conf_cal, sources, hot_why_not | avg_volume, ref |
| miss | reason, detail, stage, runner_key, first5, peak_pct | avg_volume, ref |
| false_alarm | time, title, stage, queued, max_up_60, max_up_close | (none) |
| closed_item | item, published, publisher, pub_slot, pub_weekday, title, conf, conf_cal, pub_hour_et, n_sources, n_stories, prev_close, prior_move_pct, traded_pre, ran, dumped, moved, gap_pct, pre_high_pct, pre_low_pct, pre_dollars, close_pct, day_high_pct, day_low_pct, offering, opinion, quote_page, reverse_split, all_cash | (none) |
| news (ItemOutcome) | item, kind, published, fetched, publisher, title, runner_session, conf, conf_cal, n_sources, runner, runner_day, already_running, dump, lead_to_first5_min, fetch_lag_min, f_ret_5, maxup_30, f_rvol_5 | base_*, baseline_days, f_ret_*, f_rpre_*, f_rvol_*, fetched_note, maxup_*, path_*, pre30_*, price, published_et, ret_*, rpre_*, runner_day_lead_min, rvol_*, trades_*, usd_*, vol_* |
| phrase_item (merged) | phrases | its other fields, under ph. |
| surge / check / action (StackEvent) | item, kind, time, stage, title, list, queued, ran, provisional, has_news, runner, s5_et, s5_up, lag_sec, lead_min, va5, shadow_lag_sec, shadow_va5, max_up_close, rank | surge: first5, ref, s#_et / s#_lead / s#_up; check: options.*; action: ledgers.*, time_et |

- **Event ids:** `newslearn:<day>:<learn key>`; an ItemOutcome is `newslearn:<day>:item:<id16>:<TICKER>`.
- **A key learned twice:** the later line is rewritten in place (osa_learn_ingest keeps the first line).
- **Narratives:** every object has one (news_narrative.h).

Commands:

```
osa_news_learn_db --once                 what is new in the learn folder (every learned day; the priors)
osa_news_learn_db --backfill FROM [TO]
osa_news_learn_db --nightly              --once, then each changed day exported to db/news_learn/export/YYYY/MM/DD.txt.gz
                                         (round trip checked; .vN when it changed) and published to db/news_learn/oodb
                                         (cron 05:30 Tue-Sat after the 04:30 learn run, commented until the install)
osa_news_learn_db --export DAY [--to FILE] | --import DAY --from FILE --into DIR | --roundtrip DAY | --check DAY
osa_news_learn_db --parity DAY           every JSONL record field for field (the key's last line), the phrase counts, and
                                         the current learning database's keys (osa_learn_ingest)
osa_news_learn_db --dump DAY | --stats DAY | --query --symbol T [--days N] | --event ID
options: --data DIR --learn DIR --var DIR --db DIR --out DIR --news DIR (the news database, for references)
```

The export header is `#osa-news-learn-export 1 day=...`, and its allow-list is `db/news_learn/export`.
`test_osa_news_learn_db.py` covers:
- objects, references and narratives
- parity, including a key learned twice
- a phrase record merged after its news record
- the export, import and round trip, and the allow-list
- a rerun that adds nothing
- a torn line
- the nightly step

## The DRCM mirror and rebuilding on the backup

The DRCM mirror (`/etc/drcm/my_cluster_conf/osa_sync_list.sh`) copies `~/osa_data` to the other node every 5
minutes, `db/` included. Measured from the 10/19-11/05 backfills, a full trading day is:

| | Database day | Text export | `.txt.gz` |
|---|---|---|---|
| News (`db/news/oodb`, `db/news/export`) | ~84 MB | ~52 MB | ~1/10 of the text |
| News learning (`db/news_learn/oodb`, `db/news_learn/export`) | ~144 MB | ~70 MB | ~8 MB |

- **The proposal** (`automate/drcm/osa_sync_list.sh.proposed`, the owner's root step): mirror only the gzipped exports and
  leave the database days out.

  ```
  RsyncExclude "/db/news/oodb/"
  RsyncExclude "/db/news_learn/oodb/"
  ```

- **Rebuild on demand:** the other node (the backup, backup-host) rebuilds a day it needs from its export, checksum checked.

  ```
  osa_news_db --import DAY --from $OSAdb/news/export/YYYY/MM/DD.txt.gz --into $OSAdb/news/oodb/YYYY/MM/DD
  osa_news_learn_db --import DAY --from $OSAdb/news_learn/export/YYYY/MM/DD.txt.gz --into $OSAdb/news_learn/oodb/YYYY/MM/DD
  ```

  That takes about 40-75 s for a full day at nice. A failover imports only the days its readers open; the writer
  there builds today and yesterday itself from the store files.
- **Why it's safe:** the exports hold every object and narrative, and they are the protected asset. A day's export is
  written once (`.vN` when a re-learned day changed), so each day crosses the mirror once, at about a tenth of its
  text.

## The two branches (market and world)

The design is `docs/design/osa_news_branches.md`. Each day file holds two branches under the NewsDay:

```
NewsDay
├─ NewsSession x5
│  ├─ MarketStory (12)          one development for one company: symbol, first/last time, items, best rating and its
│  │  │                         history, sources, key words, merges, follows, what happened next (moves, listed,
│  │  │                         traded, result: filled later)
│  │  ├─ NewsItem (3)           each source's headline, routed here (branch, route_rule, story)
│  │  ├─ Reaction (13)          bar-store references after the first item (5m, 30m, 60m, close)
│  │  └─ Link (14)              to a world event, the day before's story, later: anomaly events, decisions, trades
│  ├─ HotEntry, Runner ...      as before
└─ WorldDay (90)                the world branch's day (its macro calendar, when a source exists)
   └─ WorldEvent (91)           one development: category, regions, scheduled, impact, key words, merges, follows
      ├─ WorldStory (92)        each source's article (a NewsItem's members)
      ├─ Entity (93)            countries, central banks, companies (ticker: a finder key), commodities, currencies
      ├─ ImpactRating (94)      low / medium / high and how it changed
      ├─ MarketReaction (95)    SPY, QQQ, IWM, sectors, VIXY, TLT, USO, GLD, UUP, IBIT: bar-store references
      └─ WorldLink (96)         to the market stories it names, an earlier day's event it follows
```

- **The rules:** `news_route.h` holds router:1, story:1, world:1 and impact:1. They are fixed and versioned, and
  every item records the rule that placed it.
- **Lookups:** for other databases (the anomaly database's NewsLinks), `news_lookup.h` provides:

  ```cpp
  std::vector<newsdb::NewsHit> newsdb::stories_by_symbol(const std::vector<std::string> &roots,
                                                          const std::string &symbol, int64_t from_us, int64_t to_us,
                                                          bool world = true);
  std::vector<newsdb::NewsHit> newsdb::world_events(const std::vector<std::string> &roots, int64_t from_us,
                                                     int64_t to_us, const std::string &category = "");
  ```

  - A `NewsHit` carries the event id, the branch, kind, symbol, category, rating (a story's best rating or an event's
    impact), title, summary (its narrative), first / last time, items, the items' event ids, and the day.
  - The roots are searched in order: the working copy, then `db/news/oodb`. Times are UTC microseconds; days are ET.
- **On the command line:** `osa_news_db --stories ACMR --since 2026-11-05 --until '2026-11-05 16:00'` and
  `osa_news_db --world --category policy --since ... --until ...` print JSON lines.

## The calendar branch (classes 15-16)

```
NewsDay (1)
└─ CalendarDay (15)              news:<day>:calendar; entries, macro, central_bank, earnings, released, postponed
   └─ CalendarEntry (16)         news:<day>:calendar:<kind>:<slug>; name, agency, symbol, time (ET, firm), session,
                                 consensus + source, prior, actual + source, surprise + basis, typical move,
                                 revenue estimate / actual, status, sources, revisions (both sources), cross_checked
```

- **Input:** `$OSAdb/news/calendar/<day>/calendar.jsonl` (else `$OSA_DATA/news/calendar`), from
  `automate/osa_news.sh calendar fetch` (python/osa_news/osa_news/calendar). Days from the first open day to today +
  60 are read on every pass, before the store files, so the day's stories and events link to their entries.
- **Rewrites:** an entry's newer line rewrites it in place; the day's counts follow its kind and status. A line with
  the same state (only `updated` moved) is skipped.
- **Links:** `calendar:1:earnings` (an earnings entry <-> its symbol's market stories, both ways) and `calendar:1`
  (a data / policy world event `result_of` the entry it follows: 30 min before to 6 h after the entry's time, by key
  words).
- **Tests:** `test_calendar_*` in test_osa_news_db.py (entries, counts, narratives, rewrites with revisions,
  postponed, links, a day ahead, --check, round trip); python/osa_news/tests/test_calendar.py (the parsers on saved
  pages, Finnhub 403, FRED actuals, revisions, postponed / unconfirmed, the file per day).

## The reaction-fill pass (rule fill:1, 11/13)

Reaction (13, under a market story: 5m, 30m, 60m, close) and MarketReaction (95, under a world event: 5m, 30m, 60m,
session, next_day for each of 12 instruments) are body version 2: `fill` has one character per bar reference ('.' not
read yet, 'y' read, 'n' read and the bar store had no bars: the move stays NaN for good) and `filled_us`. Version 1
objects (written before) read as before and become version 2 when filled.

- **When:** every pass of `--once` / `--follow`, at most every `OSA_NEWS_REACTION_EVERY` seconds (default 300), for
  every day from the trading day before today through today (its next_day window closes today; a Monday: Friday to Monday). A minute window is read two
  minutes after its end; next_day after 20:02 of the next trading day. `--fill-reactions DAY [TO]` does any days.
- **`--check` time (11/13):** a real day (11/12, 147 k objects) takes 2.9 s with the link walk; the walk has a
  120 s budget (`--links-budget`, past it the links line says partial and WARN), `--no-links` skips it.
- **Closed days (b):** before `--nightly` exports yesterday and before it closes a day (its final export, then the
  working copy goes), the pass reads the day once more: windows over are read, and windows read as 'n' are read
  again, so bars added after the day's own passes (a nightly bar fetch) are in the final export. `--backfill` does
  the same for each day it builds. After a day closes it does not change.
- **The bars:** the osa_market bar store (`$OSAvar/osa_market`: `minute/<day>/` and `daily/`), opened read only
  (lock-free readers, retried while its writer commits).
- **The move:** the close of the last bar ending by the window's end over the price at its start (the close of the
  bar the start falls in, else the first bar's open), in percent; Reaction's volume = the window's bars' volume;
  next_day = the next trading day's daily close over the day's close.
- **Coverage:** the bar store has the symbols the SIP runs and the feeder fetch; a story's symbol or a reaction
  instrument without bars that day is 'n'. `--reactions DAY` lists them (`symbols_without_bars_list`).
- **Tests:** `test_reactions_*`, `test_reaction_windows_wait_until_over` (a synthetic bar store from osa_market --once).

## Rebuilding days (`--backfill`)

`--backfill FROM [TO]` builds days from the store files and osa_ingest's realtime days into `--out`. For a rebuild
(new rules, a class added) build into a scratch folder, never into the live working copy (`$OSAvar/osa_news_db/oodb`,
which the running `--follow` writer holds the lock on):

```
S=/scratch/news_rebuild
osa_news_db --backfill 2026-10-19 2026-11-12 --var $S/var --out $S/oodb      # inputs read only
osa_news_db --check DAY --var $S/var --out $S/oodb                           # each day: sound, links
osa_news_db --parity DAY --var $S/var --out $S/oodb
osa_news_db --export DAY --to $OSAdb/news/export/... --out $S/oodb           # then, writer stopped:
osa_news_db --import DAY --from FILE.gz --into $OSAvar/osa_news_db/oodb/YYYY/MM/DD
```

`$S/var/osa_market` can be a symbolic link to `$OSAvar/osa_market` (the bar store is opened read only) so the
rebuild's reactions are filled. A full rebuild of 10/19-11/12 is heavy (about 1.4 M objects): after 20:00, nice 19.

## The link check (`--check DAY`)

`--check` also resolves every reference that leaves the day (`news_links.h`):
- **What counts as a reference:** a Ref with no address in the file (another day, another database, or a same-day
  link kept by id), and a `@<event id>` string member.
- **How it resolves:** in the database the id names, read only:
  - `news:` resolves in the news database (`$OSAvar/osa_news_db/oodb`, then `$OSAdb/news/oodb`)
  - `newslearn:` in news learning (`$OSAvar/osa_news_db/learn`, then `$OSAdb/news_learn/oodb`)
  - `learn:` in the learning database (`$OSAdb/learning/oodb`, then `$OSAvar/osa_learn_db/oodb`)
- **The lookup:** the id is looked up in that day's `by_event` index, and the object found must carry that event id
  (read from its body), so no class registry is needed.
- **Unresolved targets:** they are counted per database and listed (at most 50) as `missing <database> <id> (from
  <owner>.<member>)`. They are a **WARN**, not a failure, because the other databases are written on their own
  schedule.
- **Output:** a `links {json}` line and a `WARN` / `OK links:` line come before the last line, which is still the
  day's own `sound (N objects)` or its fault. The exit code is the day's own: 0 when sound.

## The standard index key (store version 2, 11/21/2026, as PROD)

The news and news learning days index with the standard OSA key (`cpp/osa_ingest/osa_std_key.h`, FORMAT.md "The
index key"): 40 bytes compared as bytes + the object's address as the 8-byte value, the same `.btx` that DataReel
7.5's Python `datareel.BTree(path, 40)` writes and reads. The store sources are synced from PROD (osa_prod master,
store version 2), so a day built here and a day built by PROD's binary from the same export are byte-equal in
`--dump` and `--keys`. A day of the old layout (version 1, the 48-byte key) is refused by every open, never misread;
it is rebuilt from its export (`--import`, into a fresh folder) or its JSONL (`--backfill`).
`automate/osa_news_db_stdkey_rebuild.sh news|learn ROOT OLD_BIN_DIR NEW_BIN_DIR [--apply]` (as PROD; a dry run
by default, the writers stopped) rebuilds a root's version 1 days in place and keeps them in ROOT.v1-old.
PROD's story vectors (news-vectors, `OSA_NEWS_VECTORS`) are not in DEV: DEV's import of a PROD export drops the
`vector` members.
`news_store.h` still holds the old key as `LegacyIxKey` (old name `IxKey`) for reference only. Tests:
`automate/tests/run_osa_std_key_dev_tests.sh`.
