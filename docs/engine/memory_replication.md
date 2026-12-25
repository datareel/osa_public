# Memory and replication

The engine keeps two kinds of memory, so a core can learn from what it did: **trade memory**, shared by the rules
cores, and **AI memory**, private to each AI Trader core. The memory databases can replicate, record by record, to a
backup node; replication ships off.

Python twin: [Memory](../memory.md)

## The two memories

| Memory | Whose | What it holds | Where |
|---|---|---|---|
| trade memory | the rules cores, shared | one record per closed round trip | `$OSA_PROD_DATA/memory/trades.jsonl`, or `memory/trades.oodb/` |
| AI memory | each AI Trader core, private | its own trades, the notes and setups its AI writes in a daily review, every version | `$OSA_PROD_DATA/cores/<core>/memory/`, or `memory/ai_<core>.oodb/` |

Both are read before a decision and written after a trade closes. Neither ever looks ahead (only earlier days are
read), so a replay or a restart gets the same answers.

## Trade memory

A record holds the core, model, setup, entry time bucket, price band, gap bucket, relative-volume bucket, news flag,
market regime, options lean, hold time, R multiple and result. Its id is `core|day|symbol|e<entry time>` (`|short`
for a short, `|<plan id>` for a hold): one trade, one record, however often it is closed (a second close is ignored
and logged). Older records keep the old id (the close time in place of the entry time) and still read. During a
restart's replay a core's new records are held in memory and written only if the replay stands; when the journal it
replaced is pinned they are dropped (its trades were stored when traded).

The `setup` key: a record from the scale-in lists has their `Entry_Style` (Full size, Scale in, Hold off). The
one-entry lists have no such column, so a record from them has the list's entry state in lower case (`entry still
ok`, `chasing`, `missed`); the short list's records have its direction (`short bearish`, `short mixed`). A lookup
keyed on `setup` matches records of the same kind only.

Before an entry the core looks up the records that match it on the `memory.keys` of its core.json:

| Verdict | When | What happens |
|---|---|---|
| `off` | `memory.enabled` is false | nothing |
| `not_enough` | fewer than `min_samples` matches | the entry goes ahead |
| `ok` | enough matches, the history is fine | the entry goes ahead |
| `poor` | win rate under `min_win_rate` or average R under `min_avg_r` | `mode` enforce: skip or half size (`action`); `shadow` (the default): logged only |

Every lookup is written to the day's `decisions.jsonl` and counted in the core's status. The `memory` block's keys:
[Configuration](configuration.md).

## AI memory

Each AI Trader core keeps a private learning store in its own folder. Its notes and setups are written after the close
in a daily review; each version is kept, and each decision's context carries the current one. No core reads another's
memory unless its config names it (read only). The memory stays with the core when it is promoted.

## Storage

Trade memory has two back ends behind the same lookups, chosen by `$OSA_PROD_DATA/memory/store.json`:

| Back end | Where | Notes |
|---|---|---|
| `jsonl` (the default) | `memory/trades.jsonl` | one line per record, appended under a file lock |
| `oodb` | `memory/trades.oodb/` | DataReel's object database: one writer (the manager), a journal that makes each write whole |

Both give the same answers. An AI core's memory moves between files and the database with
`osa memory ai-migrate CORE --to oodb|files` while the manager is stopped. The takeover puts both memories on the
database ([Takeover operations](takeover_operations.md)).

## Commands

    osa memory seed [CORE...]                    fill the store from the older program's ledgers (read only)
    osa memory status                            the back end and the store's counts (JSON)
    osa memory use jsonl|oodb                    choose the back end
    osa memory migrate [--from FILE] [--to DIR]  JSONL to the database (idempotent)
    osa memory export [--out FILE]               the store as JSON lines
    osa memory check [--db DIR]                  the database against its data file
    osa memory repair [--db DIR] [--dry-run] [--stamp S]
                                                  rebuild the database from its records
    osa memory backup --out DIR [--db DIR] | --prune [--dir DIR] [--days N] [--today D] [--purge]
    osa memory ai-migrate CORE --to oodb|files [--stamp S]
    osa report memory                            what enforce would have saved or cost over the stored days

    osa ai memory versions CORE                  the versions, the current one marked
    osa ai memory show CORE                      what a decision reads now
    osa ai memory rollback CORE VERSION          save an older version again as the newest
    osa ai memory seed CORE [--from OSA_DATA] [--dry-run] [--again]

## Backup

The `memory_backup` job (20:50 daily, `osa_maint.sh backup --days 30`) copies each database through
`osa memory backup`, plus the JSONL files and `store.json`, into `backup/memory/<day>/`. Every dated folder up to
30 days old stays, and the last backup of each month stays for good; older ones are listed, and deleted only with
`--purge` ([Retention and the replay archive](retention_replay_archive.md)). The file sync to a backup node must leave out `memory/*.oodb/`: a database copied as files while it
is written can be torn. The dated backups are closed files and copy as usual.

## Replication to the backup node

Only committed records travel, never file pages. It is **off**: the job `memory_repl_send` ships disabled, and
`osa memory repl send` does nothing until `$OSA_PROD_DATA/etc/replication.json` exists with `"enabled": true`.

1. Every minute, `osa memory repl send` on the primary asks the backup copy for its state (role, count, last seq,
   last key), checks that the primary's record at that seq has the same key, and sends the records after it in
   batches.
2. The backup side runs one short `osa memory repl apply --db NAME` per batch, through the configured command (a
   remote shell to the backup node). It checks every line and applies the batch in seq order as one transaction. A
   batch that would leave a gap, or that differs from a record the backup holds, is refused whole.
3. The result goes to `$OSA_PROD_DATA/var/repl/<name>.json` and the job's exit status; a failing send becomes a failure
   streak and one alert ([Health and alerts](health_alerts.md)).

Properties:

* **Near real time:** a committed record goes at the next send, a minute at most.
* **Read-only backup:** the backup copy refuses every local write until it is promoted, and never sends.
* **Resumes on its own:** each send starts from the backup's own last seq, so a dropped link or a restart picks up
  where the copy is. A resend of records the backup holds does nothing.
* **Fenced:** a send refuses when the far copy is a primary, when the backup is ahead, or when it holds another
  history.
* **No hub and no listener:** nothing runs on either node between sends.

### Commands

    osa memory repl status [--db NAME]
    osa memory repl send  [--db NAME] [--config FILE | --to-cmd "CMD" | --to-dir DIR]
    osa memory repl check [--db NAME] [--config FILE | --to-cmd "CMD" | --to-dir DIR] [--max-lag N]
    osa memory repl apply --db NAME              (the backup side) a batch on stdin
    osa memory repl promote [--db NAME] [--apply]

`check` exits 0 (`OK`: the same count, last seq and last key), 1 (`WARN`: the same history, at most `max_lag` behind)
or 2 (`FAIL`: further behind, ahead, another history, two primaries, or a side that cannot be read).

### Promote on takeover

On the backup node, before the manager starts there:

    osa memory repl promote            # dry run: what it would do
    osa memory repl promote --apply

Each backup database is first copied to `$OSA_PROD_DATA/backup/memory/promote-<stamp>/` and checked; only then is its
role set to primary. A failed copy changes nothing. Two primaries never send to each other. The engine's standby
script (`automate/osa_standby.sh`, not in the public tree) brings the standby's databases home on a failback and
moves the active computer's own aside, so the next send is a full one.

### Switching it on, and off again

On the active computer:

1. The file mirror to the standby must leave out `memory/*.oodb`; switching on refuses before that.
2. The standby must run the same version.
3. `osa_standby.sh replication on` shows what it would do, `--run` does it: the standby's older plain copies are
   moved aside there, every database is sent and compared, and only then is the job `memory_repl_send` switched on.
   If a step fails, all of it is put back.
4. `osa memory repl check` compares both at any time.

`replication off --run` stops the sending; the standby keeps its last copies, and a takeover uses them.

### The config

`etc/replication.example.json`, copied to `$OSA_PROD_DATA/etc/replication.json` on the primary node:

| Key | What |
|---|---|
| `enabled` | `false` until the operator turns it on |
| `databases` | the database names under `memory/` (default `["trades"]`); `"*"`, as in the example, is every memory database there is (the trades, each AI core's, the learning database), so a new one is sent without a change here |
| `backup.command` | the command that runs `osa memory repl` on the backup node, for example a batch-mode ssh to a host alias |
| `backup.timeout_sec` | each run is stopped after this (default 120) |
| `batch` | records per batch (default 500) |
| `max_lag` | the WARN / FAIL line of `check` (default 100 records) |

Unknown keys are refused. An AI memory database replicates like any other; a version is one record, so the backup
never holds half a version.

## Tests

`trade_memory`, `record_db`, `memory_repl`, `ai_memory_oodb`, `hold_memory`, `memory_cli` and `memory_repl_cli`.
