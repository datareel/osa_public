# Memory store

Trade memory keeps one record per closed round trip of a rules core, and per closed position of a hold core. This
page covers which cores keep records, what a record holds and the two storage backends. [Memory](memory.md) is the
entry page.

Production engine: [Memory and replication](engine/memory_replication.md)

Code: `python/osa/cores/trade_memory.py`, `python/osa/store/record_store.py`. Tests: `python/tests/test_memory.py`,
`python/tests/test_hold_memory.py`.

## Which cores, and what a record holds

| Core | Mode | Recorded | Looked up |
|---|---|---|---|
| the long day trade rules cores (`sip_rules`, `simple_rules`) | shadow (enforce allowed) | each closed round trip | before each entry, once per ticker and day |
| the short side (`sip_rules` with `plan_side` short) | shadow only | each closed short round trip, `"side": "short"` | before each short entry; short records only |
| the hold cores (`tam_rules`, `fam_rules`) | shadow only | each closed hold position that bought shares | when a plan is adopted |

On the short side and on a hold core the loader refuses `enforce`.

**Two kinds and two sides, never mixed.** A lookup matches only records of its own kind (a hold with holds, a day
trade with day trades) and, for day trades, its own side.

**Fields added later read as unknown.** The record schema only grows: a record written before a field existed reads
it as unknown, or as long for `side`.

A record's lookup fields: `core`, `model`, `setup`, `entry_bucket`, `price_band`, `gap_bucket`, `rvol_bucket`,
`news`, `regime`, `options_lean`. Then the outcome: the hold time, the R multiple and the result. A hold record also
carries its `plan_id`, the day of the first buy and the hold days.

## The stores

| Backend | Where | Notes |
|---|---|---|
| `jsonl` (the default) | `memory/trades.jsonl` | one JSON line per record, appended under a lock |
| `oodb` | `memory/trades.oodb/` | the record store (below) |

`memory/store.json` chooses: `{"backend": "jsonl" | "oodb"}`; no file means `jsonl`. Lookups give the same answers
on both.

## The record store

The engine keeps this store in an object database: a binary data file, two B-tree indexes and a journal. Which
format the twin keeps is not decided yet, so `python/osa/store/record_store.py` is the small interface the memories use,
with a JSON Lines stand-in behind it:

- one folder per database, `records.jsonl` holding `{"seq", "key", "body"}` lines in commit order;
- a put of a stored key does nothing ("exists");
- a reader stops at the first sign of damage (a `seq` that goes backwards or skips, a bad line) and reports it;
- the one writer holds `writer.lock` for its life; a second writer is refused.

A binary reader and writer can replace the stand-in later without touching its users.

## Commands

```sh
osa memory status              # the backend and the store's counts (JSON)
osa memory export [--out FILE] # the store as JSON lines
```

## Not in the twin

- The seed of trade memory from the stock project's ledgers.
- The memory report, the store check and repair, the backend migration and the nightly backup.
