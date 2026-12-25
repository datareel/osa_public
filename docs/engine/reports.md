# Reports

How the engine judges its cores: daily and weekly scorecards, alerts on red days and weeks, the go-live gate, the
auto pause and regime guard of the production core, and the trade report to the owner.

Python twin: [Reports](../reports.md)

## The commands

    osa report daily [--day D] [--json] [--out DIR | --apply]
    osa report gate CORE
    osa report memory
    osa report trader [--mode paper|dry_run] [--core NAME] [--out ROOT] [--now T]
    osa report trades [--send] [--force] [--why] [--now T]

`report daily` prints the day's report; `--out DIR` writes a dry run of the day end into DIR only; `--apply` does
what the manager does at the day end. The manager runs the day end itself once every day core has finished, or at
20:30: `reports/report_<day>.json` and `.txt`, each core's `var/gate.json`, and the production core's alerts. A
restart runs it again without raising an alert twice.

## A core's day

A day's **net** is its realized result (from `summary.json`, or the journal rebuilt by the Session's recovery while
the day is open) less the AI cost. A day is green above zero, red below, flat otherwise; it is traded when it
closed a round trip or had a cost.

## The scorecard

| Field | Meaning |
|---|---|
| day | the report day's net and colour |
| win days | green days over traded days |
| rolling 10 | the same over the last 10 trading days |
| longest red streak | the most red days in a row, and the streak now |
| avg green vs avg red | the average green and red day |
| worst | the worst day, and how much of `max_daily_loss` it used |
| net | the run's net after costs |

"All cores" sums every day core by day. Each line also carries the older program's result for the same core and
days, rebuilt from its ledgers, read only.

The hold cores are not scored by day: the "Hold cores" section (`hold_cores` in the JSON) gives each one's equity
change over the day, the week and since its start, its open positions and P&L, and its closed plans won and lost,
from the `equity` records of `hold/journal.jsonl` and from `hold/book.json`, before AI cost. The report is written
before the evening's hold steps, so the line names the last step's day when it is older than the report's.

The production core's section lists every refused entry of the day by reason, each symbol and reason once, grouped by
kind: the ticker reads `(ticker)`, a number `N`, and the text after the first ";" (how the row was adjusted) is left
out; the full texts are in the journal.

## Weeks

Monday to Friday, named by the Monday; green, red or flat by the sum of the days. Red weeks in a row count complete
weeks only.

## Alerts

| Key | When | Level |
|---|---|---|
| `red_day:<core>:<day>` | the day finished red | info |
| `red_days_3:<core>:<day>` | the third or later red day in a row | warn |
| `red_week:<core>:<monday>` | a red week completes | warn |
| `review_core:<core>:<monday>` | the second or later red week in a row; the core fails the go-live gate | error |

Only the production core's alerts go to the alert file; a dev core's are lines in the report.

## The go-live gate

`cores/<core>/var/gate.json` (`gate/1`), written for every scored core: `status` is `fail` after two or more
complete red weeks in a row, `no_data` before a traded day, `pass` otherwise, with the reasons, the streaks, the
declared regime, the auto pause state and the scorecard. `osa core promote` refuses a failing core. A fail clears
after a complete week that is not red.

## Auto pause and the regime guard

* `auto_pause_after_red_weeks` (0-52, production core only): with that many red weeks in a row the core opens no new
  entries; `osa core clear-pause NAME` clears a held pause (audited).
* The regime guard: on a day whose regime differs from the production core's declared one, the
  `prod_regime_guard` alert is raised; the core opens no new entries only when `prod_regime_filter` is `enforce`
  (the default `shadow` warns and trades, A285). Dev cores keep trading with a shadow record and are ranked as candidates.

## The trade report

`osa report trades --send` (job `trade_report`, every 5 minutes; the program decides when a report is due)
builds the trade and result report from every core's journals of the last 3 days (the hold cores' `hold/journal.jsonl`
too) and hands it to the owner's push and mail programs ([Health and alerts](health_alerts.md)): new fills, closes
with the realized result, and the open positions with the last price the core used and the result at it (a hold core:
its book's last close; before the day's own journal exists, the positions the last finished day carried out). Then
each core's last 5 days, the total since its start and the account: starting cash, closed trades, open positions,
now. No quote is asked for and no broker is called, so a paper or live account's settled cash is not in it.
A cursor keeps what was sent; a failed send keeps the cursor, so nothing is lost.

## The trader page files

`osa report trader` (job `sip_trader_report`) writes the SIP trader page fragment, its public copy (no held
positions, open orders, shares or prices), a stand-alone page, the trade and day CSV files and a JSON headline,
under the output root's `screeners/sip/trader/`. Replay days are never published.
