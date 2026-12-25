# Operator commands

One place each for a look at all cores, a new core, a saved set of settings and a day's journal. Code:
`cpp/src/admin/`. No network, no broker. Test: `core_admin`.

Python twin: engine only in this release.

## Status

    osa status [--core NAME] [--brief]

The manager (running, hung, stopped), HALT, today's readiness and release, the data services with a problem, then
one row per core: on or off, run mode, positions, closed trades, realized and open P&L, equity. Under it the open
positions (`--brief` leaves them out). Each `PROBLEM:` line is something to act on. Exit 0 no problem, 1 a problem,
2 no such core. It reads the same files as the windows (the GUI windows) and writes nothing.

## A new core

    osa core create NAME --from CORE [--description TEXT]

Copies the settings of a core of the data root, or of the repo's `cores/`, into `cores/NAME/core.json`. The new
core is disabled and virtual, whatever the other one was, so it trades nothing until `enabled` is set to true
([Configuration](configuration.md); the running manager picks the file up). A name is 2 to 40 small letters,
digits and `_`, starting with a letter. A name in use is refused.

## Presets

    osa core preset-save PRESET --from CORE [--description TEXT]
    osa core preset NAME --preset PRESET             what would change
    osa core preset NAME --preset PRESET --apply     write it

A preset is `$OSA_PROD_DATA/etc/core_presets/PRESET.json`: the settings blocks of a core, for cores of the same
model. It is the operator's own file: never in the repo, never on the website. Applying one changes those blocks only.
The result is checked by the manager's own loader before it is written, and the old file is kept in the core's
`var/`. The production core is refused: change it through its own review ([Cores](cores.md)).

## The journal export

    osa journal export --day YYYY-MM-DD [--core NAME] [--packets] [--out DIR]

A Word file with a summary of the cores, then for each core that traded: round trips, fills, and the entries the
risk rules refused with their count. With `--packets`: one JSON file per trade with its fills, orders and
decisions, for a review of single trades. Default folder: `$OSA_PROD_DATA/journal_exports`. Exit 2 when nothing
traded that day.

## Orders from the command line

    osa order sell CORE SYMBOL [--shares N] [--limit P]
    osa order buy|short CORE SYMBOL (--shares N | --dollars N) --stop P [--limit P] [--target P]
    osa order cancel CORE SYMBOL
    osa order flatten CORE [SYMBOL]
    osa order flatten-all --confirm SELL [--halt]
    osa order levels CORE SYMBOL [--stop P] [--target P]
    osa order pause|resume CORE [all|pre|regular|post]
    osa order block|unblock CORE SYMBOL
    osa order size CORE [SYMBOL] --percent N
    osa order list [CORE]

The same request files as the manual trade window (the GUI), with the same checks: virtual
cores only, and the manager runs each through the core's own risk gate. `--wait SEC` waits for the manager's answers
(exit 1 when one is refused or does not come). `flatten-all` asks every core to sell everything it holds and to cancel
its working entries; `--halt` puts the kill switch on first, so nothing new is bought until `osa broker resume
--confirm RESUME`. A day core acts at its next minute of 04:00-20:00 ET, a hold core sells at the next open.

A day core reads orders from 04:00 to 20:00 ET on a trading day; at another time the order is refused when it is entered
(A450). A hold core takes them at any time and acts at the next open.

A buy or sell is written with notes on what is unusual (`cpp/src/gui/manual_check.h`): HALT on, the manager stopped,
the stock halted by the exchange, no price today or one 10 minutes old, a limit over 20% from the last price or one that
fills at once, the regular session closed, more shares than held, more than the core's cash. Notes only: the order is
written all the same. The price is the newest of the price feed, the quote poller and the core's own last bar; a buy
without `--limit` is checked against it. The trade window shows the same price, notes and halt.

## The loss review

    osa journal losses [--day YYYY-MM-DD] [--write]

Why each losing trade lost: every round trip closed at a loss on that day (default today), on every core, worst
first. For each: the plan the core had at the entry, the fills, the chart at the entry and the exit (session VWAP,
EMA 9 and 20 and RSI of the 5 minute candles, volume, distance from the day's high and low), the candle patterns
there, the news since the last close, the price in the 30 and 60 minutes after the exit, and a likely cause from
fixed rules. A page starts with the count per cause and per core.

It prints the page; `--write` writes `$OSA_PROD_DATA/reports/losses/<day>.md` and `.jsonl` (the job `loss_review`
does, after the close and after the evening session). It reads the core's own records and the news store and makes
no request, so a hold core's losses carry fills and news but no chart. The operator's word on a trade goes in
`reports/losses/notes.jsonl`, one line each: `{"id": "<day>|<core>|<symbol>|<HHMM>", "note": "...", "exit_cause":
"..."}`; the next run shows it. The files are internal: no export or upload reads them.

The causes are rules, not a verdict: an exit order refused, over the position limit, bought more than 5% over VWAP
or 8% over the 20 EMA, a candle pattern against the trade, news in the hour before and a lower price 30 minutes
later, a fill more than 1% through the stop, more lost than the risk per trade, the price back over the entry
within 60 minutes of a stop, a stock under a dollar, a time stop, the flatten.
