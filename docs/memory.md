# Memory

The twin keeps two kinds of memory, so a core can learn from what it did: **trade memory** for the rules cores and
the **AI memory** of each AI core. Both are files in the twin's data folder.

Production engine: [Memory and replication](engine/memory_replication.md)

## Trade memory (rules cores)

Every closed round trip of a core with memory on appends one record to `$OSA_PUBLIC_DATA/memory/trades.jsonl`:
the core, the model, the setup (the plan's `Entry_Style`), the entry time bucket, the price band, the gap bucket, the
relative volume bucket, the news flag, the market regime, the options lean at the entry, the hold time, the R
multiple and the result.

- A record has an id (core, day, symbol, closed time). Adding it twice does nothing, so a manager that rebuilds a day
  after a restart does not duplicate it.
- Before a rules entry the core looks up the records that match the entry on the configured keys (`memory.keys`),
  from the lookback window of **earlier** trading days only. A trade closed today, or later, is never seen, so a
  replay or a rebuild gets the same answer whatever order the cores ran in.
- The verdict: fewer than `min_samples` matches is "not_enough" (the entry goes ahead); a win rate under
  `min_win_rate` or an average R under `min_avg_r` is "poor". In `enforce` mode a poor verdict skips the entry or
  halves its size (`action`); in `shadow` mode it is only logged.

The `memory` block of `core.json` is on [Core settings](core_settings.md). The hold cores keep the same records for
their closed plans, in shadow mode.

## AI memory (each AI core)

Each AI core keeps its own learning store: its own trade records, the notes it writes and an optional setups
document, every version kept. It changes only through the daily review. See [AI cores](ai_cores.md) for the files
and the commands.

## Storage

Each store has two backends with the same calls and the same answers:

| Store | Choice | Backends |
|---|---|---|
| trade memory | `memory/store.json`: `{"backend": "jsonl" \| "oodb"}`; no file means `jsonl` | `memory/trades.jsonl`, or the record store in `memory/trades.oodb` |
| AI memory | `cores/<core>/memory/store.json`: `{"backend": "files" \| "oodb"}` | the files layout, or one record store per core, `memory/ai_<core>.oodb` |

The record store (`oodb`) is a JSON Lines stand-in in the twin; see [Memory store](memory_store.md).

```sh
osa memory status          # the backend and the store's counts (JSON)
osa memory export [--out FILE]   # trade memory as JSON lines
```

## Backup and replication

Everything is in the data folder: a copy of the folder is a backup. The engine's nightly memory backup and its
replication to a backup node are not in the twin ([Memory replication](memory_replication.md)).
