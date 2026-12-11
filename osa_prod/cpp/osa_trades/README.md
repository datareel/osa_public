# osa_trades

OSA monitor view of the SIP trader's positions and results, live, as a
native wxWidgets window (static wx 3.3.4, no Python). Read only.

It reads every trader event file of the mode
(`~/osa_data/trading/webull/<mode>/*.jsonl`) and the SIP quote file
(`~/osa_data/screeners/sip/quotes/YYYY-MM-DD.csv`), and checks for new lines
every second.

- **Header cards**: today's P&L (closed and open, day target), open
  positions (cost and value), working orders (buys and exits), the week
  (closed P&L, goal remaining) and all days (trades, win rate).
- **Intraday P&L**: closed + open P&L minute by minute from 04:00 to 20:00
  (open P&L from the quotes), closed only as a dashed line, a dot and the
  net at every round trip close.
- **Net by day**: the closed P&L of the last 20 days.
- **Tables**: open positions with live P&L, stop, targets and their
  working exit orders; today's round trips; working orders with their age
  and version; every trade of every day; the days with their notes (kill
  switch, AGBRF stop, flattened).

The round trips are computed from the fills the same way as the trader
report. `osa_trades --dump` prints them as CSV with the report's columns;
on 2026-10-29 every row and number matched
`screeners/sip/trader/sip_trader_trades.csv` (15 trades over 4 days).

```
osa_trades                          # today, paper, live
osa_trades --mode=live
osa_trades --day=2026-10-28
osa_trades --dump                   # every trade as CSV, no window
osa_trades --snapshot=trades.png    # header and charts to a PNG, then exit
```

Data root: `--data=DIR`, else `$OSA_DATA`, else `~/osa_data`.

Controls (personal, 2026-10-30: "a right click on the tickers ... like we have in OSA SIP trader flow"):
the Trader panel on the right is the same as osa_trader_flow's (kill, unkill, flatten, pauses, the
commands of today), and a right-click on a ticker in Open positions, Round trips or Working orders
opens that ticker's controls (block new entries, size down, buy lower, cancel or reprice one pending
buy, raise the stop, cancel buys, sell now). They act on today only. `--osa-home=DIR` picks the
osa_public checkout whose trader the controls run, `--no-control` makes the window watch only.

SIP model cores (2026-10-30): the **Core** picker lists the cores of `~/osa_data/cores/registry.json`
(the production core first, then each dev core, with its role and run mode). A dev core shows its own
data root (`~/osa_data/cores/<name>/`) and opens on its run mode (virtual); controls and buttons run their
commands with `--core NAME`. `--core=NAME` picks one on the command line, `--data=DIR` is the main data root.
The **Long / Short** picker (`--side=short`) shows the short side's own files (the short trader's `<day>_short.jsonl`, `sip_validation_<day>_short.csv`, `sip_confidence_short.json`).
