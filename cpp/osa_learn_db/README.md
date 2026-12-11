# osa_learn_db: the learning object database

The design is `OSA_OODB_AUDIT_20261105.md` (section 3.5 and kinds 10 / 19). This program builds typed learning
objects, day by day, from what OSA already writes. It collects no new data, and nothing reads it in production yet.

The object layer is the news database's (`cpp/osa_news_db`, branch news-oodb):
- every class derives from `newsdb::Object`, a DataReel `gxPersistent`
- each object is stored under a `gxObjectHeader` + `NewsLinks` (parent, next sibling, first and last child, the
  body's CRC, length and capacity)
- one `members()` list drives the binary body, the text export and its import
- the journal + seqlock commit block, the head reconcile at open, the export allow-list and the export format are the
  same

Only the store class is its own (`learn_store.h`), for its class factory and its three entry points. The event ids are
`cpp/osa_ingest/osa_event_id.h`, shared with the news database: a Decision names the NewsItems that were live at that
moment as `news:<day>:item:<id16>`, and the news database's TechCheckSnapshot finds the run's decision by its
`learn:<day>:<session>:run:<stamp>:decision:<TICKER>` id (a Decision's `alias`).

the owner's rules, as built:
- typed C++ objects, no JSON payloads
- linked by references; the B-trees are only entry points
- organized by day and event: the same ticker on another day is a new, unrelated event
- a plain-words narrative on every object, built from its own members (`learn_narrative.h`)
- no thresholds: every decision, refusal, miss and trade is recorded, and similar-loss search always returns the
  nearest ones with their counts
- a text export of each day, importable day by day, checked by a round trip; exports are written once and never deleted
- a value the source did not give is "not available" (NaN + the object's `missing` list, FORMAT.md body versions),
  never a 0 that reads as a real value (ListPick, SetupSnapshot, LossReview since 11/10)

## Objects (class ids 40-52, never reused; news owns 1-29)

```
TradingDay (40)              date, market regime (SPY / QQQ / SOXX change, SPY vs VWAP, breadth), the day's counts,
│                            P&L, money left on the table, the biggest lesson
├─ AccountDay (42)           one per account (paper, live, virtual, core:<name>): cash, goal, counts, P&L
├─ KeepStop (52)             the 20:00 review's verdict per subject (entry_type / exit_reason / account / tag / rule)
└─ Session (41) x5           overnight, pre, regular, post, night
   ├─ Run (43)               one SIP run: its archived lists
   │  ├─ ListPick (44)       one row of top10, top10_<phase> or candidates
   │  └─ Decision (45)       taken / refused / missed, under the run live at its time
   │     ├─ SetupSnapshot (46)  the setup at the decision (the loss review's tech read, else the minute bars)
   │     ├─ Order (47) ─ Fill (48)
   │     └─ Trade (49)       one round trip, flat to flat
   │        ├─ ExitReview (50)  after-exit highs, money left, kept share, alternative exits replayed, + exit snapshot
   │        └─ LossReview (51)  avoidance replay, one lesson, the nearest earlier losses
   └─ Decision               (before the session's first run)
```

**Tags** (on ListPick, Decision and Trade):
- `crowded:<semis|ai|crypto|premium>` and `leveraged:3x|2x`: from `learn_groups.json`. The 3x list is the SIP's
  `etf_pool_3x`, and a fund's name (3X / UltraPro, 2X / Ultra) also counts.
- `trap:stopped_then_target`: stopped, then the stock reached T1 within the hour.
- `trap:obvious_stop_level`: that stop sat within 0.5% of a whole or half dollar, VWAP or the low before the entry.
- `trap:group_synchronized_low`: stopped within 5 minutes of the stock's low, and at least 2 group peers made their
  low within 2 minutes of it. The peers are the crowded group, or else the day's traded and listed tickers.
- `trap:flush_to_vwap`: bought 3% or more over VWAP, flushed to VWAP, and back over the buy within 30 minutes.
- `regime:spy_above_vwap|spy_below_vwap` (regular session, at that minute), `regime:crash_day` (SPY -2%, QQQ -2.5%
  or a SPY low -3%), `regime:breadth_weak|breadth_strong`.

Tags only label what happened. Nothing is filtered by them.

## Sources (read only)

| Source | Objects |
|---|---|
| `trading/<api>/<mode>/<day>.jsonl` (+ `night/`), `cores/<core>/trading/<api>/<mode>/<day>.jsonl` | AccountDay (start_of_day, cash, goal), Decision taken (entry_mode + entry_levels, entry_rechecked), Order (placed, status, cancel_requested, entry_expired), Fill (each filled_qty increase), Trade (fills walked flat to flat; sells of earlier days' shares skipped) |
| `db/journal/refusals/<day>.json` | Decision refused, collapsed, with the journal's follow-up (max up / down, last, saved / cost). For an account the journal does not cover, the ledger's `refused` lines are collapsed by ticker + reason |
| `db/journal/missed/<day>.json` | Decision missed (a list pick no account entered) |
| `db/journal/scorecard.json` | KeepStop `rule:*` to-date numbers |
| `journal/losses/<day>.jsonl` (the last version of each id) | LossReview, the decision's SetupSnapshot, the Trade when the ledgers lack it |
| `screeners/sip/reports/archive[/history]/sip_daytrade_top10*_<stamp>.csv`, `sip_candidates_<stamp>.csv` | Run, ListPick |
| `$OSAvar/osa_market` (minute bars of the day, daily bars) | SetupSnapshot, ExitReview, the regime, the trap tags |
| `db/news/store/<day>/news.jsonl` (the day and the one before) | the news ids only (no titles copied) |

## Files

`<out>/YYYY/MM/DD/` (default `$OSAvar/osa_learn_db/oodb`) is a DataReel 7 POD, laid out like the news database's:
- `objects.gxd`
- `by_event.btx`, `by_ticker.btx`, `by_class.btx`
- `commit.bin`
- `learn.jnl`

A day is built into `DD.building` and renamed when it is complete. The format is in `FORMAT.md`.

## Commands

```
osa_learn_db --build FROM [TO] [--rebuild]   build days (one batch each); prints the object counts
osa_learn_db --review DAY                    the 20:00 review: rebuild, --check, round trip, export (automate/osa_learn_db_review.sh)
osa_learn_db --export DAY [--to FILE]        <exports>/YYYY/MM/DD.txt; unchanged = the same file, changed = DD.v2.txt ...
osa_learn_db --import DAY --from FILE --into DIR   checksum checked; only under <out>, var/osa_learn_db or db/learning/oodb
osa_learn_db --roundtrip DAY                 export, import into scratch, --check it, export again: byte-identical
osa_learn_db --check DAY                     tree, sequences, keys, in-day references, class index, commit.bin = head
osa_learn_db --stats DAY | --dump DAY [--class NAME] [--ticker T]
options: --data DIR (read) --market DIR (read) --out DIR --exports DIR --groups FILE
```

**Exports:**
- **Where:** only under `--exports` (default `$OSAdata/db/learning/export`), or `OSA_LEARN_DB_TEST_EXPORTS` in the
  tests. A path under `screeners/`, `profiles/` or `data/fam` is refused in any case.
- **Kept:** forever. Exports are the protected asset (design rule 11/05).

**Nightly:** `automate/osa_learn_db_review.sh [DAY] [--dry-run]`. Its cron line is commented in
`osa_models_prod2.crontab` (20:00 weekdays) until the owner's OK.

## Dev side

`osa_learn_db_reader.py` (stdlib) reads an export into Python objects with the references resolved:

```
LearnDay.load(path)    the checksum is checked
.of('Trade')
.ticker('AEHL')
obj.ref('loss_review')
obj.refs('similar')
obj.known('rsi14')     False when the member is on the object's missing list or NaN
```

Its CLI: `python3 osa_learn_db_reader.py FILE --counts | --tree | --class Trade | --ticker T`.

Similar setups (design rule 11/12): `automate/osa_similar.sh` (python/osa_sip/osa_sip/similar.py,
`docs/automation/osa_similar.md`) searches the exports for the nearest past setups with their outcomes and labels.

## Tests

`python3 -m unittest cpp/osa_learn_db/test_osa_learn_db.py` uses synthetic data only. It covers:
- object counts per class
- narratives, tags, news ids, aliases
- refusals, misses, the scorecard
- a review's last version winning
- partial fills
- a torn ledger line
- the round trip and an import giving the same bytes
- a tampered export refused, the allow-list, written-once
- the review hook
- similar losses across days
- missing values: NaN + `missing`, the narratives' "not available", the round trip with NaN, a version 1
  export (testdata/) importing and exporting byte-identical, the similarity skipping unknown terms

**Backfill** (a day built before 11/10): `osa_learn_db --review DAY` rebuilds it from its sources with the flags
(the export becomes `DD.v2.txt`; the old `DD.txt` stays).
