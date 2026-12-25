# Audit trail

The twin keeps an append-only, tamper-evident record of everything that changes money, risk or control: orders,
fills, stops, manual orders, config changes, the kill switch, AI decisions and AI memory versions. It is a chain of
hashed records, one file a day, sealed each day.

Production engine: [Audit](engine/audit.md)

Code: `python/osa/audit/` (`events.py`, `chain.py`, `anchor.py`). Tests: `python/tests/test_audit.py`,
`python/tests/test_audit_anchor.py`.

## One path: emit()

Every auditable event is one `AuditEvent` handed to the one installed sink through `emit()`:

| Field | What |
|---|---|
| `type` | an event type (below) |
| `epoch`, `time` | when, in UTC seconds and as US Eastern text |
| `core` | the core, or "" (the kill switch) |
| `actor` | `manager`, `owner-manual`, `ai` or `system` |
| `payload` | a JSON object: what happened |

The rules:

- **The audit trail never stops trading.** `emit()` never raises. A sink that cannot write drops the event, raises
  one alert (`audit:write_failed`) until a write succeeds again, and the caller goes on.
- **No sink, no events.** Tests, replays and read-only commands install none.
- **A restart replays quietly.** When the manager rebuilds a day from its inputs, those events were written the first
  time, so the rebuild runs quiet and emits nothing. The hold cores' rebuild is quiet the same way.
- **Who asked.** An actor scope marks manual orders as `owner-manual`; a rules core's orders carry `manager`, an AI
  core's `ai`.

## Event types

`order_placed`, `fill`, `cancel`, `stop_placed`, `stop_moved`, `stop_failed`, `manual_trade`, `manual_sell`,
`config_applied`, `config_refused`, `halt`, `resume`, `ai_decision`, `ai_memory_saved`, `ai_memory_rollback`,
`readiness_pass`, `readiness_fail`, `feeds_owner_switch`, `feed_change` (`osa feeds enable` / `disable`: the entry before
and after, any chain left without a paid provider), `audit_anchor`, `auto_pause_cleared` and the sink's own
`day_seal`. The engine's `promote`, `demote`, `live_switch`, `breaker_trip`, `breaker_reset` and `takeover_step` are
known types too; nothing in the twin emits them.

```sh
osa audit emit TYPE [JSON]     # a hook event from a script
```

## The hash-chained day files

`$OSA_PUBLIC_DATA/audit/<day>.jsonl`, one per US Eastern day, one record per line:

```json
{"actor":"manager","core":"public","day":"2026-12-14","epoch":0,"payload":{},"prev":"<sha256>","seq":1,"time":"...","type":"fill","v":1,"hash":"<sha256>"}
```

- A record's canonical text is its compact JSON, keys sorted, without `hash`. `hash` is the SHA-256 of that text and
  is written as the line's last field. `prev` is the previous record's hash.
- The first record of a day chains to the last record of the day before (64 zeros for the very first record).
- Before the first record of a day, the last earlier day is sealed: a `day_seal` record (`records`, `last_hash`)
  closes its file.
- Writes go under an exclusive lock of the day file, one write of the line, then fsync.

```sh
osa audit verify [--day D | --all]   # check the chain
osa audit seal                       # seal the days before today
```

A changed, removed or inserted line breaks the chain at that point, and `verify` says where.

### Known limits

The chain shows that a file was changed, but someone with write access could rewrite a whole chain from some point
on. Anchoring closes that gap.

## Anchoring

Off by default. `$OSA_PUBLIC_DATA/etc/audit_anchor.json` (schema `audit_anchor/1`; the repo has
`etc/audit_anchor.example.json`) turns it on. Each sealed day's anchor line is

```text
<day> <seal_sha256> <records> <prev_seal_sha256>
```

kept in `audit/anchor/<day>.seal`. Only that line leaves the trail: no trade data.

| Method | In the twin |
|---|---|
| `site` | writes `website/staging/ocacore/audit/seals.json` (schema `audit_seals/1`) and the seal files beside it, in the data folder; the upload is not part of the twin |
| `opentimestamps` | runs an outside program, so only through a runner the caller passes in (the tests pass a fake one) |
| `git` | the same: a commit to a repo of your own, only through a passed-in runner |

```sh
osa audit anchor [--day D]           # anchor the sealed days
osa audit anchor-verify --day D      # a day's seal against every stored anchor
```

The readiness check shows the anchoring's state; it is never a FAIL ([Readiness](readiness.md)).
