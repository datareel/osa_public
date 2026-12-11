# OSA news databases as object databases (design)

Status: 2026-11-06, step 1 (the writer beside the current stores) is built: `cpp/osa_news_db` (README and FORMAT.md
there), branch news-oodb. It is not installed, nothing reads it yet, and no JSONL is removed.

The vet's fixes are in:
- Every class is a DataReel persistent object: `gxPersistent` over a POD, journaled. The first version's own binary
  visitor is kept at tag news-oodb-visitor.
- Every open store day file is followed. The same fix went into osa_ingest, whose realtime days missed the late lines
  of 10/28-11/03.
- After a journal replay, commit.bin is reconciled from a journaled DayHead.
- Exports go only to an allow-list.
- `--import` is locked.
- Exports read inside the seqlock.
- `--nightly` handles the exports, publishing to db/news/oodb and retiring closed days. Its cron line is commented
  out.

Learning-DB references are event-id strings (`osa_event_id.h`) until that database lands.

Step 2 (news learning) is built on branch news-learn-oodb: `cpp/bin/osa_news_learn_db`, in shadow beside
osa_learn_ingest; see the osa_news_db README.
- **Classes:** RunnerCase, Signal, Miss, FalseAlarm, ClosedItem, PhraseStat and Priors, as below. Two classes
  complete the learn job's records: ItemOutcome (the news and phrase_item records) and StackEvent (surge, check,
  action). LearnDay is the root.
- **Checks:** parity field for field against the JSONL and the current learning database, the export with import and
  round trip, and `--check`.

On gxStream: in DataReel 7, gxStream is the TLS block transport (`gxstream.h`). It carries stored objects between
nodes, but it can't store them. So the objects persist through gxPersistent / POD (`gpersist.h`, `pod.h`), and
gxStream is the later replication over port 2073. personal is deciding between this and the visitor version.

the owner's standing rule (11/05) applies to every OSA and OCA database, and is written up in the "OSA learning
database design" doc (https://claude.ai/artifact/VHajifUb52BbCqF8f2rtLJ):

1. Typed C++ classes persist through gxStream / gxDatabase, with identity and references between objects. Never JSON
   blobs behind indexes.
2. The database is organized around the trading day, its sessions and runs, and the day's events. Not around tickers.
3. Every object carries a plain-words narrative, built from its own members by templates.
4. The object database is the master copy. A nightly plain-text export per day (one object per line, with a checksum
   line) imports back day by day. A round trip checks it before the day's input files are removed.
5. Indexes are only ways into the objects.

The learning database is converted first. This doc covers the news databases, which follow it one at a time:

| Store today | What it holds | Writer | Readers |
|---|---|---|---|
| News realtime and archive | news items, hot list entries and events, snapshots of the hot list / news status / runners, plus trader ledger lines, scans, pick replays and loss reviews (kinds 10-19, which are not news) | `cpp/bin/osa_ingest` into `$OSAvar/osa_monitor/realtime/<day>`, finished days published to `db/realtime/<day>` | osa_news window, cockpit, the news gate table, `--dump` |
| News learning | the learn job's runners, signals, misses, false alarms, phrase hits / stats, actions, closed-market items, priors | `osa_news.sh learn` (JSONL in `$OSA_DATA/learn`), `cpp/bin/osa_learn_ingest` into `db/news_learn` | osa_learn window, run probability (priors) |
| News store (input) | `db/news/store/<day>/news.jsonl`, `db/news/by_symbol/<SYM>.json` (90 days), `db/news/archive/*.gz` (older days), `news/hot/events.jsonl`, `hot_list.json`, `runners.json` | the news manager (Python) | SIP / TAM / FAM (`reader.news_for`), the trader's news gate, the hot list |

Patterns get their own design after these.

News text stays internal. Headlines, summaries, links and ratings live only in the databases, their exports under
`db/news/`, and the desktop windows. They never go in `screeners/`, `profiles/`, `data/fam` or anything else the
website uploads. The examples in this doc use made-up companies.

## The objects

Every class has typed members, its own `Write` / `Read` / `ObjectLength` through gxPersistent (a POD), a persistent identity (its
gxDatabase address inside its day file), a stable **event id** (below), the node that wrote it, and a narrative
string. One database file set per day (`db/news/oodb/YYYY/MM/DD/`), so each file stays far under the 2 GB limit of a
32-bit offset, and a day is the unit of export, import and repair.

### The day and its sessions

| Class | One per | Key members | References |
|---|---|---|---|
| `NewsDay` | ET calendar day (00:00-24:00, the day the store files use) | date, trading day or not (weekend / holiday), counts by rating and kind, the day's news tone (up vs down ratings), first and last item times | its `NewsSession`s; the learning DB's `TradingDay` of the same date (by event id) |
| `NewsSession` | session of the day | kind: `closed` (00:00-04:00, the overnight and weekend / holiday queue), `pre` (04:00-09:30), `regular`, `post` (16:00-20:00), `evening` (20:00-24:00); its bounds; counts | its `NewsItem`s (by publish time), `HotEntry`s, `Runner`s; the learning DB's `Session` (by event id) |

A closed or evening item belongs to the session it was published in. The trading session it is traded in (the next
pre-market) is a member of the item (`trades_in`: day and session), not its parent. That keeps a day closed at
midnight while a 21:00 item still points at the next morning.

### News

| Class | One per | Key members | References |
|---|---|---|---|
| `NewsItem` | news id (title + ET day, merged across APIs) | title, summary, url, publisher, kind (news, filing, halt, press release), published / fetched times, tags, the APIs that had it, `trades_in` | `SymbolMention`s, its current `Rating`, its earlier `ItemVersion`s, the `HotEntry` when it went hot |
| `SymbolMention` | ticker in an item | ticker (a string, any length, never truncated), `about` (the item is about the stock) or only mentions it, the subject rule that decided it | its `NewsItem` |
| `Rating` | rating of an item (a new one when a recheck changes it) | rating (explode .. dumped), rule, confidence, calibrated confidence, who rated it (the rating rules, the instant check, the 04:00 recheck), when | its `NewsItem`; the `InstantCheck` that changed it, if one did |
| `ItemVersion` | later line of the same id | what changed (new APIs, symbols, rating) and when | the `NewsItem`; the version before |

### The hot list

| Class | One per | Key members | References |
|---|---|---|---|
| `HotEntry` | hot key (item x symbol) put on the hot list | symbol, rating at entry, liquidity, facts at entry (price, average volume, float, short float, market cap, cash runway), queue state (queued for the 04:00 recheck, `fresh_at`, `requeued_for`), run probability, timings (published, seen, rated, checked, ordered) | its `NewsItem`, its `InstantCheck`s, its `HotEvent`s, its `TechCheckSnapshot`s, the learning DB's `Decision`s that took it (by event id) |
| `HotEvent` | event on a hot entry | kind: checked, ordered, requeued, dropped, expired, refreshed; time; the trader or job that caused it; details by kind (ordered: the account and client order id) | its `HotEntry` |
| `InstantCheck` | check run on a hot entry | verdict (confirm, downgrade, upgrade), rating after, points, reasons (a list of strings), the quote used (last, VWAP, volume, time, source), seconds taken, provisional or not | its `HotEntry`; the `Rating` it made |
| `TechCheckSnapshot` | technical check of a hot or listed stock at a moment (`techcheck.py`) | phase (pre, regular, post, night), the 7 checks each with its state and value (VWAP, holding gains, RVOL, higher lows, extension vs ADR, RSI, daily trend), the verdict, refusal text, news points vs technical points, the list it was on | its `HotEntry`; the learning DB's `Decision` and `SetupSnapshot` (by event id) |
| `Runner` | runner detection | symbol, move and volume at detection, start time, halts seen, the detector's score, what happened next (filled in when known) | the `NewsItem`s it was matched to (or none: "a runner without news") |

### What does not become an object

- **`hot_list.json` and its snapshots (kind 4).** The hot list at any moment is the set of `HotEntry` objects whose
  events leave them open at that time. The snapshot records duplicated that. The window and the gate read the
  entries.
- **The news manager's status `state.json` (kind 5).** It is process state (pid, heartbeat, polls) for one node.
  It stays a status file in `proc/` that the process checker reads. It is not news and not history.
- **`runners.json` (kind 6).** It becomes `Runner` objects. The file stays as the detector's hand-off to the trader
  until the trader reads the objects.
- **The news gate table `news_gate.bin`.** It stays a derived, memory-mapped table (fixed slots, one per ticker) that
  the trader reads in microseconds. It is an index: rebuilt from the last days' `Rating` and `HotEntry` objects,
  never the master.
- **Kinds 10-19 in today's realtime database.** Trader ledger lines, scans, pick replays and loss reviews are not news.
  They move to the learning DB (`TradeResult`, `ExitReview`, `LossReview`, `Outcome`) or to their own stores, in that
  design's order. The news OODB holds news only.

### News learning (the second step)

| Class | One per | Key members | References |
|---|---|---|---|
| `RunnerCase` | stock that ran in a session | session, move, dollars traded, what news preceded it and how early | `NewsItem`s (by event id); the learning DB's `Decision` for the stock that day, if any |
| `Signal` | news item that preceded a move | lead time, move after | `NewsItem`, `RunnerCase` |
| `Miss` | runner the news stack did not flag | reason: no news, wrong rating, late, not the subject, gate blocked | `RunnerCase`, any `NewsItem` it should have used |
| `FalseAlarm` | up-rated item with no move | the move that did happen | `NewsItem` |
| `ClosedItem` | overnight / weekend item and the next session's outcome | pre-market high and low, gap, dollars traded, ran / dumped | `NewsItem`; the next day's `NewsSession` |
| `PhraseStat` | phrase per day | hits, runs, false alarms | the `NewsItem`s that had it |
| `Priors` | nightly table | P(run) and P(dump) per catalyst, rating, price, float, short float, market cap, publication slot, prior move | the `ClosedItem`s it was built from (the day's) |

## References, ids and entry points

- **Inside a day:** a reference is the object's gxDatabase address in that day's files.
- **Across days and databases:** a reference is an **event id**, a string that never changes:
  - `news:2026-11-02:item:7e29ee958a48e9c6`
  - `news:2026-11-02:hot:7e29ee958a48e9c6:ACMR`
  - `learn:2026-11-03:pre:run0900:ACMR`

  A reader opens the day the id names and looks the id up there.
- **References point back in time.** A later object refers to an earlier one; nothing reaches forward into a closed
  day. A Tuesday pre-market `Decision` in the learning DB holds the Monday evening item's event id, and Monday's
  export never changes. "Which decisions used this item" is answered through the `Decision`s' references, collected
  by the nightly pass into the event-id index. It is not stored on the closed item.
- **Entry points (the only indexes):**

  | Index | Key | Leads to |
  |---|---|---|
  | day | date | the `NewsDay` |
  | event id | the id's hash (id64) | the object; also how the writer never adds a line twice |
  | symbol finder | ticker | (day, `SymbolMention`) pairs, newest first: a finding aid for "news about ACMR", replacing `by_symbol/<SYM>.json` |
  | hot key | item x symbol | the open `HotEntry` (the hot list) |

  Rating, source and kind are members. "Every explode item today" walks the day's sessions, which is a few hundred
  objects, so there are no by_rating or by_source indexes.

## Narratives

Each class has one template in the C++ writer. The template fills from the object's members, so the words always
match the numbers. A narrative grows when facts arrive (a recheck, an outcome). Windows show it first with the
numbers under it, and the export carries it. Examples, with made-up companies:

- **NewsItem:** "At 06:42 (pre-market) Finviz and Nasdaq reported that Acme Robotics (ACMR) won a $40M Army
  contract. It is about ACMR only. Rated up a lot by the 'big contract' rule (confidence 0.7)."
- **Rating (changed):** "The 04:00 recheck lowered it from explode to up a little: the stock had already gapped 35%
  and traded under VWAP."
- **HotEntry:** "ACMR went on the hot list at 06:43, a minute after the item was published. Price 3.20, 18M shares
  float, 9% short, enough volume. Checked in 0.4 s and confirmed. The day trader bought it at 06:47."
- **InstantCheck:** "Confirmed up a lot: price above VWAP (3.24 vs 3.10), volume 6x normal for the hour, no offering
  in 90 days. +3 points."
- **TechCheckSnapshot:** "At 06:45 ACMR passed the technical check (5 of 5 checks with data): above VWAP, holding
  gains, RVOL 6.1x, room to 5x ADR (1.2x now), daily trend up. Score 61: 18 news points, 43 technical."
- **Runner:** "Zeta Pharma (ZTPH) ran 48% in 20 minutes from 10:05 on 9x volume, halted once. Matched to the FDA
  item published at 10:01."
- **Miss (news learning):** "Quasarion (QSRN) ran 62% pre-market. The news stack had its filing at 07:10 but rated
  it up a little (no rule matched 'definitive agreement'), so it never went hot. Missed: wrong rating."
- **NewsSession:** "Pre-market: 412 items, 9 explode, 31 up a lot, 4 hot entries traded. Tone: up."
- **NewsDay:** "Monday Nov 2: 1,840 items, mostly earnings. 12 went hot, 3 ran, 1 was missed."

## The nightly export and import

- **When:** at 00:30 ET for the day that just ended (the news day ends at midnight). News learning exports after its
  04:30 learn run, for the trading day it learned.
- **Where:** `db/news/export/YYYY/MM/DD.txt.gz` and `db/news_learn/export/YYYY/MM/DD.txt.gz` (gzipped text, the checksum over the text; see the osa_news_db README for the mirror and the rebuild on demand). Under `db/` they are backed
  up and mirrored to the backup by DRCM. They are never under `screeners/`, `profiles/`, `data/` or any folder the website
  uploads; a test fails if an export path is.
- **Format (one object per line, UTF-8, tab separated, `\t \n \\` escaped):**

  ```
  #osa-news-export 1 day=2026-11-02 node=7 classes=NewsDay,NewsSession,NewsItem,... written=2026-11-03T00:30:12-05:00
  NewsDay	1	date=2026-11-02 trading=1 items=1840 explode=9 ...	sessions=[2,3,4,5,6] learn=@learn:2026-11-02:day	Monday Nov 2: 1,840 items ...
  NewsSession	3	kind=pre start=04:00 end=09:30 items=412 ...	day=1 items=[17,18,...] hot=[40,41]	Pre-market: 412 items ...
  NewsItem	17	id=7e29ee958a48e9c6 published=2026-11-02T11:42:00Z title="Acme Robotics wins ..." ...	session=3 mentions=[18] rating=19	At 06:42 (pre-market) ...
  ...
  #checksum sha256=... objects=4120 lines=4122
  ```

  Each line has five fields: class, local id (numbered in the file), members (name=value), references (local ids
  inside the day, `@event-id` across days and databases), and the narrative. The format is described in
  `db/news/export/FORMAT.md`. A reader needs nothing but the file: no bars, no JSONL, no other day.
- **Import:** `osa_news_db --import DAY [--into DIR]` rebuilds the day's objects, assigning new addresses and
  resolving local ids. Cross-day `@` references stay event ids. A lost database is rebuilt day by day from the
  exports.
- **Round trip, every night:** import the new export into a scratch database, export it again, and require the two
  files to be byte-identical. Only then may the day's input files be removed. A failed or missing export is a FAIL in
  the process check (a new row, beside the learning DB's).
- **Kept forever:** no log rotation or purge touches `db/news/export`. A finished day is written once; a later
  correction writes `DD.v2.txt` beside it. A weekly checksummed archive is kept on the workstation and the backup.
- **One check before the first export:** the weekly GitHub data backup must not include `db/news/export` unless that
  repository is private. The exports hold headlines and links, which may never be published.

## What replaces today's retention

| Today | After the cut-over |
|---|---|
| `db/news/store/<day>/news.jsonl`, kept 90 days, then gzipped into `db/news/archive` and kept | the news manager still writes the day's JSONL as the input queue. The writer turns lines into objects; after the night's export passes its round trip, the day's JSONL is removed (with a 30-day overlap during the shadow run) |
| `db/news/archive/*.news.jsonl.gz` | imported once into objects (a backfill), exported, round-trip checked, then removed |
| `db/news/by_symbol/<SYM>.json` (90 days, 400 items) | the symbol finder index |
| `news/hot/events.jsonl`, `hot_list.json`, `runners.json` | `HotEntry` / `HotEvent` / `InstantCheck` / `Runner` objects; the files stay as the Python hand-off until their readers move, then rotate like logs |
| `$OSAvar/osa_monitor/realtime/<day>` (3.1 GB today, including non-news kinds) and `db/realtime/<day>` | the day files `db/news/oodb/YYYY/MM/DD/`, built in `var/` and published to `db/` (`osa_db_paths.h` PublishDir), plus their exports |
| `$OSA_DATA/learn/*.jsonl` and `db/news_learn` | `db/news_learn/oodb/YYYY/MM/DD/` and their exports |

The derived exports are the protected asset. The input files are the expendable side.

## How the ingest-review fixes (7ab0bbd) carry over

| Fix | In the object database |
|---|---|
| The seqlock covers the whole batch (data writes and every B-tree insert, node splits included); readers retry when the generation changes | the same commit block: a batch of objects and their index entries is one odd-generation span, and readers retry. Object readers follow references, which only reach committed objects (an address at or under the committed end) |
| Only lines that end in `\n` are read | unchanged while JSONL is the input queue |
| Resume from the database, never from a saved offset; nothing inserted twice | each object stores its source (file id, line offset). On start the writer resumes from the objects, and the event-id index refuses a second copy. The tests that lose sources.json after a commit carry over |
| Node id in each record (byte 45) | a `node` member on every object and in the export header |
| No truncated tickers in keys | a ticker is a string member. The symbol finder key holds 16 bytes; a longer ticker gets no finder entry, is logged once, and is never truncated |
| Kind numbers reserved, never reused | the class ids registry follows the same rule: news classes 1-29 (NewsDay 1, NewsSession 2, NewsItem 3, SymbolMention 4, Rating 5, ItemVersion 6, HotEntry 7, HotEvent 8, InstantCheck 9, TechCheckSnapshot 10, Runner 11; news learning 20-29); the learning DB, patterns and OCA get their own ranges |
| One archive folder per day | one object database per day, by design |
| `realtime/` and `archive/` are built per node | the working copy stays in node-local `var/`, and the published day files and exports are in `db/`, which the DRCM mirror carries until gxStream replication over port 2073 replaces it |

## Shadow run and cut-over

1. **Writer beside the current stores.** A new `osa_news_db` writer reads the same JSONL as `osa_ingest` and writes
   `db/news/oodb/` in `var/` first. It is started by the news manager next to `osa_ingest`, and nothing reads it
   yet. Backfill from 2026-10-19.
2. **Parity, per day.** A checker compares, for every day:
   - the objects against the JSONL and the current realtime records: every item, version, rating, hot entry, event
     and check, counted and compared member by member
   - `osa_news --dump` read from the objects against the current output, byte-identical, as the existing JSON vs
     database test does
   - the news gate table built from the objects against today's `news_gate.bin`
   - the symbol finder against `by_symbol/`
3. **Nightly export and round trip in shadow,** with the process check rows, for 5 matching sessions (the C++ port's
   rule).
4. **Readers move, one at a time, each with a switch back:**
   - the osa_news window
   - the cockpit's runners
   - the news gate table builder
   - Python's `reader.news_for`: SIP, TAM and FAM read through `osa_news_db --query`, with JSON lines as the
     interchange only
   - the osa_learn window, for the second step
5. **The old paths stop:** `osa_ingest` stops writing the news kinds (1-6) and keeps the non-news kinds until their
   own stores take them. The realtime news days in `var/` are removed. The JSONL inputs are removed per day once that
   day's export passed its round trip and the 30-day overlap is over. Each removal is a dry run first.

Nothing changes a list, an order or the trader's gate during the shadow run. The gate keeps its current table until
step 4.

## Order relative to the learning database

1. **The learning database first** (personal). The news objects refer to its `TradingDay`, `Session` and `Decision`
   event ids, so those ids must be settled before any news object stores them.
2. **News realtime and archive** (this design), once the learning DB is in production and its readers match.
3. **News learning** after that, because its `RunnerCase` / `Signal` / `Miss` / `ClosedItem` objects refer to news
   items.
4. **Patterns** last, with its own design.

None of this starts before the SIP priority date (11/10), and nothing is built during today's monitoring freeze.

## Open questions for the owner

- **Removing the JSONL inputs.** Should the day's JSONL be removed right after a verified export (the learning DB's
  rule), or kept 90 days as today? This design keeps 30 days of overlap during the shadow run, then follows the
  learning DB's rule.
- **The trading-day link.** Should a closed-session item hang off the calendar day it was published (this design,
  with a `trades_in` member) or off the trading day it is traded in?
- **Raw API responses.** Are they kept anywhere? Today only the merged item is stored, and this design exports the
  merged item.
