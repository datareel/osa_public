# Takeover

In production, the takeover handed the data feeds, the output files and the scheduled jobs from the older stock
program to the engine in one step, outside market hours, with an undo. It was a one-time step and it is done. The twin
never ports it; this page is kept for reference, and the files the takeover wrote are still read.

Production engine: [Takeover and operations](engine/takeover_operations.md)

## What the engine's takeover did

In outline:

1. **Checks**: the build and tests pass, the readiness and provider checks pass, every owner gate is set, and the time
   is after the close on a trading day (or, with `--owner-window-override "REASON"`, in a premarket window that ends
   by 09:25 US Eastern).
2. **Backups** of everything the run changes.
3. The older program's scheduled work is stopped.
4. The feeds owner and the output root are switched to the engine, report delivery is set up, the memory stores move
   to the record store, the SIP plan files go to one entry per position, the engine's jobs are enabled (the daily
   feed probe included) and the phone alerts are switched on (`alerts_push` in `etc/notify.json`).
5. The engine's manager starts, and its memories are seeded from the older program's records (a disabled AI core and
   `ai_alt` never are). If the first news poll does not come in time, the takeover undoes itself.
6. The website switch, only when approved.

Each step is recorded in the audit trail (`takeover_step`).

## What the twin keeps

The twin reads the files the takeover writes, so a data folder set up the same way behaves the same way:

| File | What it switches | In the twin |
|---|---|---|
| `etc/feeds_owner.json` | who polls the providers: `old_osa` (the default; a historical value naming the older stock program, not the C++ engine) or `osa` (the engine) | read by every provider chain; with `osa` there is still nothing to fetch with ([Data providers](data_providers.md)) |
| `etc/output_root.json` | where the data services write | read; the root must be inside the twin's own data folder ([Outputs](osa_outputs.md)) |
| `etc/sip_plan.json` | `legacy_columns` false: one entry per position in the plan files | read ([SIP plan](sip_plan.md)) |
| `memory/store.json`, `cores/<core>/memory/store.json` | the memory backends | read ([Memory store](memory_store.md)) |
| `etc/notify.json` | report delivery; `alerts_push` (the phone alerts) | read and checked; messages and pushes go to the file outbox ([Health](health.md)) |
| `services/<s>/chain.json` `"feeds_owner": "osa"` | a status written while the engine owned the feeds (a feed test) | read while the stock project owns them again: HELD / WARN "from the feed test at <time>, not current", never a FAIL |

## Not in the twin

- The takeover script, its checks, gates and undo.
- The memory seeds from the older program's records.
- The duplicate hold CSV writers, which wait for the engine's own change. The replay archive is ported
  ([Replay archive](replay_archive.md)).
