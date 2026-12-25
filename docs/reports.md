# Reports

How well a core is doing is judged by not losing every day: a losing day or two is expected, a losing week after
week is not. This page covers the daily report, the scorecards, the go-live gate, auto pause, the production
review, the regime guard and the trade report.

Production engine: [Reports](engine/reports.md)

Code: `python/osa/report/`. Tests: `python/tests/test_report.py`, `python/tests/test_trade_report.py`.

## The commands

```sh
osa report daily [--day YYYY-MM-DD] [--json] [--out DIR | --apply]
osa report gate CORE
osa report trades [--send] [--force] [--why] [--now T]
osa report trader [--mode paper|dry_run] [--core NAME] [--out ROOT] [--now T]
```

- `report daily` reads the data folder and, for the baseline, the stock project's ledgers (`OSA_PUBLIC_OSA_DATA`),
  both read only. It prints the report (`--json`: schema `osa_report/1`).
- `--out DIR` is a dry run of the day end into DIR only: the report files, each core's gate file and the production
  alerts.
- `--apply` does what the manager does at the day end, by hand.
- `report gate CORE` prints the core's gate file (read only; exit 1 when the gate fails).
- `report trader` writes every file of the SIP trader page: the page (`<name>.inc.html`, the same text `osa export
  site` writes), its public copy (`<name>_public.inc.html`), the standalone page (`<name>.html`), the CSV twins
  (`<name>_trades.csv`, `<name>_days.csv`: the whole table under `var/internal/screeners/sip/trader/`, the public scrub
  under `screeners/sip/trader/`) and the headline numbers (`<name>.json`). `<name>` is `sip_trader` for mode paper,
  else `sip_trader_<mode>`. Everything goes under the output root; a file whose text has not changed is not rewritten.

The manager runs the day end itself, once every running day core has finished, or at 20:30: it writes
`reports/report_<day>.json` and `.txt` and each core's `var/gate.json`, and raises the production core's alerts. A
restart runs it again: the files are rewritten, and each alert key is raised only once.

## A core's day

Read from `cores/<core>/<day>/`:

| Value | Source |
|---|---|
| realized | `summary.json` `realized`; a day still in progress: the journal rebuilt by the session's own recovery |
| AI cost | `summary.json` `ai_cost_usd`, else the `ai` records of `inputs.jsonl`. Only AI cores have any |
| net | realized minus the AI cost |

A day is **green** when its net is above zero, **red** when below and **flat** otherwise. It is **traded** when it
closed a round trip or had a cost.

## The scorecard

| Field | Meaning |
|---|---|
| day | the report day's net and color ("in progress" before its summary is written) |
| win days | green days over traded days, so far |
| rolling 10 | the same over the last 10 trading days |
| longest red streak | the most red days in a row, and the streak now |
| avg green vs avg red | the average green day and the average red day |
| worst | the worst day, and how much of the core's `max_daily_loss` it used |
| net | the run's net after costs |

"All cores" sums every day core by day. The hold cores are listed as not scored by day.

## The baseline

For the same days the report reads the stock project's ledgers, read only, and rebuilds its round trips by FIFO per
symbol (`python/osa/cores/old_osa_ledger.py`). Each core's line carries the stock project's result for the core it
trades (`osa_core`), and the report ends with the stock project's production line.

## Weeks

Weeks are Monday to Friday, keyed by the Monday. A week is complete once its last trading day is before the report
day, or is the report day and that day is finished. A red week is a complete week with a negative net.

## Alerts

From a core's scorecard on the report day. Each key names its day or week, so raising it again does nothing.

| Key | When | Level |
|---|---|---|
| `red_day:<core>:<day>` | the day finished red | info |
| `red_days_3:<core>:<day>` | the third or more red day in a row | warn |
| `red_week:<core>:<monday>` | the report day completes a red week | warn |
| `review_core:<core>:<monday>` | the second or more red week in a row: the core fails the go-live gate | error |

Only the production core's alerts go to the alert path. A dev core's are report lines only.

## The go-live gate

`cores/<core>/var/gate.json` (schema `gate/1`), one per core: `fail` with two or more complete red weeks in a row,
`no_data` with no traded day yet, `pass` otherwise. In the engine the promotion to paper or live reads it; in the twin
nothing is promoted, and `osa report gate` shows it.

## Auto pause

`auto_pause_after_red_weeks` in `core.json`: after that many complete red weeks in a row, the production core opens
no new entries; open positions are managed to their exits. 0 turns it off. Not set, the rule is 2 red weeks, enforced
in paper and live and only a flag in virtual, so in the twin it is a flag unless the core sets a number.

An enforced pause is kept in `cores/<core>/var/auto_pause.json` and holds until it is cleared:

```sh
osa core clear-pause NAME
```

The clear is written to the audit trail.

## The production review

`python/osa/report/prod_review.py`, read only: every refused entry of the day by reason, and the journal against the
broker. For the virtual broker the books rebuilt from `journal.jsonl` are compared with the journal's end-of-day
snapshot.

## The regime guard

Every core declares its market in `regime`. The production core is held to it: when the day's regime does not match,
it opens no new entries (`prod_regime_guard`); positions it holds are managed to their exits. A dev core trades in
every regime, and its guard is a shadow record unless `regime_filter` is `enforce`. An unknown regime never holds
entries back.

## The trade report

`osa report trades` is the trade and P/L report, built from the cores' journals: every fill, labeled with the core's
run mode, and each closed round trip's realized result.

- The schedule (US Eastern): on a trading day hourly 04:00 to 08:00, every 15 minutes 08:30 to 10:30, then hourly
  from 11:00 to the close. A slot is sent once, by the first run in the 10 minutes after it. Outside that, a report
  goes only when there is a fill no report has carried yet.
- Without `--send` the report is printed and nothing is sent. `--force` makes a report due now; `--why` only says
  what is due and why.
- The cursor, `var/trade_report/state.json`, keeps the last slot sent and every fill already carried. It is written
  only after a sender succeeds.
- In the twin the sender is the file outbox: each message is one line of `var/notify_outbox.jsonl`. Nothing leaves
  the machine.

Exit codes: 0 sent or nothing due, 1 every sender failed, 2 no sender configured, 3 another run is active.

## The site export

The site export is on [Outputs](osa_outputs.md). The trader page files are ported (`osa report trader`, above).
