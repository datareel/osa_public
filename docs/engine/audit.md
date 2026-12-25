# Audit

The audit trail is an append-only, tamper-evident record of everything that changes money, risk or control:
orders, fills, stops, manual orders, config changes, promotion, the live switch, the breaker, the kill switch, AI
decisions and AI memory versions.

Python twin: [Audit](../audit.md)

## One interface

Every auditable event is one `AuditEvent` (type, time, core, actor, payload) handed to the one installed
`AuditSink`. Code calls `audit::emit()` or a small helper, never a sink directly. The rules:

* **The audit trail never stops trading.** A sink that cannot write drops the event, raises one
  `audit:write_failed` alert and the caller goes on.
* **No sink, no events.** Tests, replays and read-only commands install none.
* **A restart replays quietly.** The day's replay after a restart emits nothing again.

## The hash-chained day files

* One file per US Eastern day, `$OSA_PROD_DATA/audit/<day>.jsonl`, append only.
* Each record has its keys sorted and `hash` last: the SHA-256 of the record's compact JSON without `hash`. `prev`
  is the previous record's hash; `seq` counts the day's records. The first record of a day chains to the last of
  the day before.
* Each earlier day gets a last `day_seal` record (`records`, `last_hash`); nothing may follow a seal.
* One writer at a time: each record is appended under an exclusive lock of the day file.

## Commands

    osa audit verify [--day D | --all]       OK, or BROKEN <day>.jsonl:<line>: <why> (exit 1)
    osa audit seal                           seal every day before today
    osa audit emit TYPE [JSON]               a hook event from a script
    osa audit anchor [--day D]               anchor the sealed days
    osa audit anchor-verify --day D [--ots]  a day's seal against every stored anchor

`verify` finds an edited byte, a deleted, added or reordered line, a removed or edited seal, a removed day file and
a broken link between days.

## Anchoring

Off by default (`etc/audit_anchor.json`, job `audit_anchor` at 00:20). Each sealed day's seal hash, with its record
count and the previous day's seal hash (no trade data), is anchored outside the machine by up to three methods: a
public timestamp proof, the website's seal file, and a signed commit in a git repository of your own. Without
anchoring the chain shows that files were changed, but someone with write access could rewrite a whole chain from
some point on; anchoring closes that.

## Known limits

An event is written after the trading code's own journal line; a crash between the two loses that one audit
record (the journal keeps it). A line torn by a crash is closed and reported by `verify`.
