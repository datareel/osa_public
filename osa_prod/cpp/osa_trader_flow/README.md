# osa_trader_flow

First OSA monitor view: the SIP trader's day, live, as a native wxWidgets
window (static wx 3.3.4, no Python, no webkit). Read only: it never places,
cancels or changes anything.

It reads the trader's event file and the SIP quote file every second:

- `~/osa_data/trading/webull/<mode>/YYYY-MM-DD.jsonl`
- `~/osa_data/screeners/sip/quotes/YYYY-MM-DD.csv` (last price for open P&L)

What it shows:

- **Header cards**: mode and day (LIVE in red), time of the last trader cycle
  (amber after 10 min, red after 20 min between 04:00 and 20:00), the goal
  (today, day target, period, entries left, risk per trade), cash (spendable,
  settled, unsettled, working buys), P&L from fills and quotes, and the
  trader's health (cycles, errors, kill switch, flatten).
- **One lane per ticker**: state (Refused, Candidate, Working, Cancelled,
  Held, Exiting, Closed; `!` when it traded under its stop), entry and exit
  mode, position and P&L, levels, and a 04:00-20:00 timeline with the
  pre-market and after-hours shaded: buy and sell orders placed and filled,
  cancels, replacements, mode changes, refusals and under-stop events. Hover
  a lane for its orders, click it to filter the event log to that ticker.
- **Event log**, newest first, filtered (no cycle_ok, all, orders, decisions,
  errors).
- **Time slider**: replays the day up to any minute; **Live** follows the file.
  Past days and the other modes (live, dry_run, live_preview) are in the
  Mode and Day lists.

```
osa_trader_flow                         # today, paper, live
osa_trader_flow --mode=live
osa_trader_flow --day=2026-10-28 --at=09:45
osa_trader_flow --dump --day=2026-10-29 # lanes as text, no window (ssh)
osa_trader_flow --snapshot=flow.png     # header and lanes to a PNG, then exit
```

Data root: `--data=DIR`, else `$OSA_DATA`, else `~/osa_data`.

The P&L per ticker is computed from the fills in the event file; for
2026-10-29 it matches `screeners/sip/trader/sip_trader_trades.csv` to the
cent (IOVA -351.12, NUWE -227.42, TDOC +42.02).

This version reads the source files directly. When the realtime database
(osa_ingest, phase 2) is built it reads that instead, and the same view
library serves the other five views and the combined osa_monitor window.

Build: part of `cpp/CMakeLists.txt` when a static wxWidgets 3.3 build is found
(`-DOSA_WX_CONFIG=/path/to/wx-config`, default
`~/3plibs/wxWidgets-3.3.4_epdb_rhel<N>/bin/wx-config`).

## Trader control panel (human bias)

The panel on the right acts on the trader of the mode shown, through the
trader's own commands in the installed checkout
(`~/git/osa_public/automate/osa_trader.sh`, or `--osa-home=DIR`):

| Button | Command | What it does |
|---|---|---|
| Stop new buys (kill) | `kill --mode M --reason "human: ..."` | no new buys, working entries cancelled, exits stay |
| Kill and sell everything | `kill --mode M --flatten --reason ...` | cancels the trader's orders, sells what it holds |
| Flatten now (no kill) | `flatten --mode M` | sells what it holds; the next cycle may buy again |
| Remove kill (resume) | `unkill --mode M` | clears the mode's kill switch |
| Kill every mode | `kill --reason ...` | trips trading/KILL (no orders cancelled) |
| Remove every-mode kill | `unkill` | clears trading/KILL |

Every button shows the account and the exact command and runs only after
"Run it". When a cycle or fast pass holds the trader lock, the command is
retried every 2 s for up to 3 minutes. Each action is recorded in
`~/osa_data/var/osa_monitor/human_actions.jsonl` (time, action, mode, reason,
command, exit code, output): the start of the human bias record the
regressions will learn from. The kill reason starts with `human:` in the
trader's ledger too. The header shows the kill files' state (an unkill
leaves no ledger line). `--no-control` hides the panel.

Tested with `--test-control` (runs actions without the dialog; refused
unless the mode is dry_run and the checkout is not the default) on a
sandbox data folder: every action, and the lock retry (4 tries while a
held lock was released).

## Human controls (needs the trader of branch human-controls)

Right-click a ticker's lane (today, live) for its controls: block or unblock
new entries today, size new entries down (x0.75, x0.5, x0.25), buy lower
(-0.5, -1, -2 %), cancel working buys, sell now; and per order: each pending
buy can be cancelled on its own or repriced lower, and a held trade's stop
can be raised (above the current stop, under the last price). The Trader tab also has
the pause boxes for new entries (all, pre, regular, post). They write
`~/osa_data/trading/webull/<mode>/human/controls.json` and
`human/commands/<id>.json`; the trader reads them in its next cycle or fast
pass and writes `human_controls` and `human` lines to its ledger (shown as
purple diamonds on the lanes). When the installed trader has no
`broker/human.py`, the controls are disabled with a note.

The Regressions tab shows each model's fit (SIP: score, buy, targets, stop
per session; SIP trader: buy offset, size, floor per session for the mode)
and sets the owner's override in
`~/osa_data/var/osa_regression/<model>/human.json`: apply on or off, off
per session, strength 0-100 %, freeze on the current fit (copied to
`frozen.json`). Overrides only make corrections smaller or older.

Every change is confirmed and recorded in
`~/osa_data/var/osa_monitor/human_actions.jsonl`.

SIP model cores (2026-10-30): the **Core** picker lists the cores of `~/osa_data/cores/registry.json`
(the production core first, then each dev core, with its role and run mode). A dev core shows its own
data root (`~/osa_data/cores/<name>/`) and opens on its run mode (virtual); controls and buttons run their
commands with `--core NAME`. `--core=NAME` picks one on the command line, `--data=DIR` is the main data root.
The **Long / Short** picker (`--side=short`) shows the short side's own files (the short trader's `<day>_short.jsonl`, `sip_validation_<day>_short.csv`, `sip_confidence_short.json`).
