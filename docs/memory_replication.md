# Memory replication

In the engine the memory databases are copied to a backup node as they change, so a takeover by the backup node
starts with the same memories. The twin has no backup node and does not replicate anything.

Production engine: [Memory and replication](engine/memory_replication.md)

## What the engine does

- The primary node ships each memory database's new records to the backup node, in commit order.
- The backup node applies them to its own copy and checks it.
- On a takeover the backup node's copy becomes the one in use.
- The readiness check has a row for it.

## What the twin does instead

| The engine's part | In the twin |
|---|---|
| the replication sender and receiver | not ported |
| `etc/replication.json` | not read |
| the readiness row `replication` | always SKIP, "replication off" ([Readiness](readiness.md)) |
| the record store's format | a JSON Lines stand-in ([Memory store](memory_store.md)) |

The record store keeps the same contract the replication relies on: records in commit order with a sequence number,
one writer, and a reader that stops at the first sign of damage. A replication port can build on that.

## Backing up the twin's memory

Everything is in `OSA_PUBLIC_DATA`: `memory/` for trade memory and `cores/<core>/memory/` for each AI core. Copy
the data folder while the manager is stopped, or copy the JSON Lines files, which are append only.
