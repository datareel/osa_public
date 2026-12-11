<!-- Copied 2026-11-11 from the Claude Doc "OSA news databases: market-news and world-news" (https://claude.ai/artifact/78qcXTb2Xy2KCw4yQtbrDp), rev 10. The build notes are at the end. -->

# OSA news databases: market-news and world-news

Nov 12, 2026 · @personal

## Summary

personal (11/12): the news database should be structured the same way as the market-anomaly database, possibly as two hierarchical databases, **market-news** and **world-news**.

The installed news database (osa\_news\_db, main fa0f014) is a day tree: NewsDay > NewsSession > NewsItem with its mentions, ratings and versions. It is complete against the store and exports nightly, but its root is the day and each headline is its own object. The anomaly database is event-rooted: one root object per real-world event, with everything about that event hanging under it and one vector on the root.

This redesign keeps the installed classes and data, and changes three things:

1. **A story root.** Headlines about the same development (several sources, rewrites, follow-ups) hang under one Story object. The day stays as the entry point and the calendar, as the owner's 11/05 rule asks.
2. **One database, two branches (personal, 11/12).** Under each NewsDay there is a **market** branch for company and ticker news and a **world** branch for macro, policy, geopolitical and disaster news. A story is stored once, in its home branch, and linked from the other inside the same file, with one journal, one commit and one export per day. Retention, export sections and readers can work per branch.
3. **A vector on every story root,** built by a frozen spec like the anomaly vectors, so a new story finds past stories like it and how the market reacted.

News text stays internal to the GUIs and the desktop apps, as now.

## What goes where

|  | market branch | world branch |
| --- | --- | --- |
| About | one company or a few named tickers | the economy, policy, countries, commodities, the whole market |
| Examples | earnings, guidance, FDA, contracts, offerings, splits, analyst actions, filings, halts | Fed and rates, CPI and jobs, tariffs and trade, wars, elections, disasters, oil supply, bank failures |
| Reacts in | the stock, its sector peers | SPY, QQQ, sectors, VIX, rates, oil, gold, the dollar, crypto |
| Feeds | the current news APIs (unchanged) | the same APIs' macro items, plus new calendar and macro sources (question 1) |
| Program | osa\_news\_db, extended (one database for both branches) | same |

**The router.** Each incoming item is classified once, when it is ingested, by fixed rules: it names a ticker and its topic is company-specific, so it goes to market-news; it names no ticker, or its topic is on the macro list (central banks, data releases, tariffs, sanctions, conflicts, disasters), so it goes to world-news. The rule set is versioned and every item records which rule placed it.

**Items that belong to both.** A tariff on chips that names NVDA is a world story with a market-news link. Its home is world-news (the cause), and market-news gets a Link object under NVDA's story pointing to it by event id. Nothing is copied, so a correction is made in one place.

## market-news tree

The installed classes keep their ids (1-29) and their data. One new root class sits between the session and the items.

- **NewsDay > NewsSession** (installed): the calendar and the entry point.
- **MarketStory** (new, class 12): one development for one company, for example "XYZ Phase 3 results". It holds the symbol, the first and last time, the story's best rating and its history, the sources and item counts, the vector, and a short summary of what happened next (move in 5, 30 and 60 minutes and to the close, whether SIP listed it, whether the trader bought it, the result). Its narrative tells the story in plain words.
  - **NewsItem** (installed): each source's headline, with **ItemVersion** and **Rating** under it.
  - **SymbolMention** (installed): the other tickers the story names.
  - **TechCheckSnapshot** (installed): the technical check at each point SIP or the trader looked.
  - **HotEntry / InstantCheck / HotEvent** (installed): what the news stack did with it.
  - **Reaction** (new, class 13): the stock's price and volume path after the first item, per timeframe, as references into the bar store, not copies.
  - **Link** (new, class 14): to a world story, an anomaly event, a learning Decision, or a trade, by event id.
- **Runner** (installed): links to the stories that drove it.

Stories are formed by fixed rules: same symbol, matching key phrases, within a time window (a follow-up the next morning joins the same story). A merge or split is recorded on the story, never by rewriting items.

## world-news tree

The world branch lives in the same day file as the market branch, under the same NewsDay, with the class ids the anomaly thread proposed (90-96) added to the news registry.

- **WorldDay** (90): the calendar and the entry point, with the day's macro calendar (scheduled releases and meetings).
- **WorldEvent** (91): the root. One development, for example "Fed cuts 25 bp" or "tariffs on EU autos announced". It holds the category (policy, data, trade, conflict, disaster, energy, credit, politics), the regions, whether it was scheduled, surprise versus expectation where there is one, the vector, and a summary of the market's reaction.
  - **WorldStory** (92): each source's article, with versions.
  - **Entity** (93): the countries, central banks, companies, commodities and currencies it names.
  - **ImpactRating** (94): how big we rated it and how that changed.
  - **MarketReaction** (95): SPY, QQQ, the sectors, VIX, rates, oil, gold, the dollar and crypto in 5, 30 and 60 minutes, the session and the next day, as references into the bar store.
  - **Link** (96): to market stories it moved, anomaly events, and earlier world events it follows ("second rate cut").

Scheduled events (FOMC, CPI, jobs) are created from the calendar before they happen, so the result and the reaction attach to an object that already exists.

## Vectors and analog matching

Every MarketStory and WorldEvent root carries one vector, using the DataReel 7.4 vector extensions the anomaly database uses, with the same rules:

- **Built at the first item, from data before it.** The vector never uses the reaction, so it exists the moment the story is created and the backfill builds exactly what live would have built.
- **Frozen spec, no trained model in version 1.** The features are fixed and scaled the same way in Python and C++: category and catalyst type, rating, number of sources, minutes since the first item, session and time of day, the stock's prior move, gap, relative volume, float and price band (market-news); category, scheduled or not, surprise size, regions and the pre-event market state (world-news). Wording enters as hashed key phrases from the phrase table, which is deterministic and needs no model.
- **Outcomes never change the vector.** The reaction and the result update the root's summary only, so nothing is re-indexed as outcomes arrive.
- **A new spec version re-embeds history into new files** next to the old ones, runs in shadow, then switches.

A query returns the 20 nearest past stories with their summaries: how the stock or the market moved, whether we listed or traded it, and the result. For example, a new "Phase 3 met primary endpoint" story at 07:10 finds past Phase 3 wins in pre-market with their moves. It is shadow-only for the trader until the owner approves using it, like the learning database's similar setups.

## Links to the other databases

All links use the shared event id format in cpp/osa\_ingest/osa\_event\_id.h and point back in time only, so a closed day never changes.

- **Anomaly database:** its NewsLink objects (class 78) point to a MarketStory or WorldEvent by event id. The news side serves two lookups for it: stories by symbol and time window (from the installed symbol finder plus the item time), returning event ids, ratings and the story summary; and world events by time window and category. Both work on closed days and on today's open day.
- **Learning database:** a Decision links to the MarketStory that put the stock on the list. The story's summary records whether we listed or traded it, read from the Decision.
- **SIP and the trader:** unchanged. They keep reading the hot list and the internal list copies; the story id is added to those rows so the GUIs can open the whole tree.
- **Historical shocks:** the anomaly database's 1900-2026 shock catalog gets matching WorldEvent objects (category, date, what happened), so a new world event can be matched against them. Their articles are not stored, only the event and the measured reaction.

## Migration, exports and build order

- **Nothing installed is thrown away.** The installed osa\_news\_db gets the new classes; their ids come from the free ids in the news registry (12-14 above are placeholders until the build checks it), and 90-96 for the world branch. Existing days are rebuilt with stories from the store files, which the nightly exports and the round trip already prove complete.
- **Exports:** one gzipped export per day under db/news/export, with the checksum over the text and a section per branch. Stories and their links are in it, so --import rebuilds the whole tree.
- **Mirror:** the database folders stay off the backup mirror once personal adds the excludes; only the exports cross.
- **Privacy:** internal only. No headline, story text or source name reaches a public page, as now.

**Build order, all on branches, nothing installed before 20:00 ET Thursday 11/12:**

1. The router and the world branch (classes 90-96) in osa\_news\_db, backfilled from the store from 10/19, with exports, import, round trip and tests.
2. MarketStory, Reaction and Link in the market branch, with story forming, rebuilt from 10/19, and parity: every item lands in exactly one story.
3. The lookups the anomaly database needs.
4. Vectors on story roots once the DataReel 7.4 extensions land, using the same frozen-spec rules as the anomaly vectors.
5. GUI views: open a story and see its items, reaction, links and similar past stories.

## Questions for the owner

Decided 11/12: one database with market and world branches.

1. **World-news sources.** Today's news APIs carry some macro items. Do you want dedicated sources added: an economic calendar (scheduled releases with consensus and actual), Fed and Treasury releases, and a general world-news feed? Each needs its terms checked for internal storage.
2. **How far back for world news?** From 10/19 like the rest, plus the historical shock events from the anomaly catalog, or a deeper backfill if a source offers one.

## Build notes (2026-11-11, branch news-branches; not installed)

- **Class ids:** the registry had 12-19 free in the news range (reserved, unused on every branch on the git server), so the
  placeholders became the real ids: MarketStory 12, Reaction 13, Link 14. The world branch is 90-96: WorldDay 90,
  WorldEvent 91, WorldStory 92, Entity 93, ImpactRating 94, MarketReaction 95, WorldLink 96 (the world branch's Link).
  News learning is 20-29, the learning database 40-52 and the forecast database 60-64, all unchanged.
- **The tree:**
  - NewsDay > NewsSession > MarketStory > NewsItem (with its mentions, ratings and versions), plus Reaction and Link
    under the story.
  - NewsDay > WorldDay > WorldEvent > WorldStory (a NewsItem's members), Entity, ImpactRating, MarketReaction,
    WorldLink.
  - HotEntry, Runner and the technical checks stay under the sessions, as installed.
- **The rules** (`cpp/osa_news_db/news_route.h`, fixed and versioned; every item records its rule):
  - router:1 (world:macro, world:market, market:company, market:mention)
  - story:1 (same symbol; key words within 6 h, or a 30 min burst; a key-words match of two stories merges them,
    recorded on both; no splits in version 1)
  - world:1 (the same, by category, within 12 h)
  - impact:1
  - A story or event follows the day before's (Link / WorldLink "follows").
  - A world item naming companies links both ways with those companies' market stories of the day.
- **Sources:** the macro items already in the store, plus the calendar branch below (design rule 11/11).
- **Calendar branch (11/11):** CalendarDay (15) > CalendarEntry (16) under each NewsDay
  (`news:<day>:calendar[:<kind>:<slug>]`). Its input is `python -m osa_news.calendar fetch`
  (`automate/osa_news.sh calendar`, cron commented, 3 times a day), one JSONL file per scheduled ET day,
  `$OSAdb/news/calendar/<day>/calendar.jsonl`, written up to 30 days ahead. A later line of the same id is its
  newer state: osa_news_db rewrites the entry in place (an unchanged state is skipped).
  - Sources: the FOMC calendar (federalreserve.gov), the BEA and Census release schedules (robots.txt allows these
    pages), the Finnhub earnings calendar (company events, EPS and revenue estimates), the Finnhub economic calendar
    (actual, estimate, prev, impact, time; a 403 = not on the plan, and the official schedules stand alone), FRED /
    ALFRED (release dates for BLS releases and the first-vintage actuals, only with FRED_API_KEY; skipped cleanly
    without it). bls.gov answers 403 to every automated request (even robots.txt), so it is never requested: its
    schedule comes from a file a person saves from a browser into `$OSAdb/news/calendar/inputs/` (`bls.ics` from
    bls.gov/schedule/news_release/bls.ics, or a release page such as `cpi.htm`; source `bls_file`, read from disk),
    and from FRED.
  - Status: scheduled, released (an actual), postponed (no actual 3 h after its time although a source covers it:
    a shutdown or delay), unconfirmed (no source can say), cancelled.
  - Cross-check: when Finnhub and FRED both have the actual, they are compared once (`cross_checked`); a mismatch
    is a revision with both values and both sources, and FRED's first vintage holds the actual.
  - Manual override (11/12): `osa_news.sh calendar set NAME DAY --moved-to DAY [HH:MM] | --postponed | --cancelled |
    --actual N | --clear` (for shutdown dates read on MarketWatch or the news by a person; MarketWatch is never read
    by a program). Requests in `<calendar>/inputs/manual.jsonl`, append-only, folded after every source on each
    update: a manual value always wins, each change is a revision with source `manual`, and a source repeating a
    value it overrides is kept once. A move makes the old day's entry postponed (`moved_to`) and the new day's entry.
  - Consensus: `consensus` / `consensus_source` stay ready for a licensed feed (CONSENSUS_SOURCES); without one,
    the surprise is actual - prior over the typical move.
  - Links (rule calendar:1): an earnings entry <-> the company's market stories of the day (`calendar`), a policy /
    data world event -> the release or meeting it follows from (`result_of`: the matching entry from 30 min before
    to 6 h after its time, by key words). `--check` resolves them. Exports add `#section calendar`.
- **Reactions:** Reaction and MarketReaction hold bar-store references (`osa_market:<SYMBOL>:<tf>:<from_us>:<to_us>`)
  for the 5 / 30 / 60 minute, session and next-day windows. The reaction-fill pass (fill:1, 11/13; README "The
  reaction-fill pass") reads them from the bar store once each window is over: open days in every writer pass,
  `--fill-reactions` for others; a window with no bars is marked 'n' and stays NaN.
- **Vectors:** they wait for DataReel 7.4.
- **Export:** one export per day, with `#section market` and `#section world` lines (the checksum covers them, and
  import skips them). `--import` rebuilds both trees with each class's own finder keys.
- **Parity:** every item routed exactly once, in exactly one story or event, with its rule and in the right branch.
- **Lookups for the anomaly database:** `cpp/osa_news_db/news_lookup.h`, with `stories_by_symbol` and
  `world_events`. On the command line they are `osa_news_db --stories SYMBOL --since T --until T` and
  `--world [--category C] --since T --until T`, printing JSON lines.
