# osa_manual_trade

The manual trade window in C++ (static wxWidgets 3.3.4), next to the Tk
window `python/osa_sip/osa_sip/manual_gui.py`. Enter a trade with your own
parameters and the SIP trader places and manages it, outside its limits.

The layout follows a classic broker order ticket (light, `--dark` for a dark
look): the symbol and last price, Buy / Sell tabs, Order Type next to
Quantity (with 25-100 % quick sizes: of the free settled cash for a buy, of
the free shares for a sell), Limit Price, Time-in-Force next to Trading
Hours, Stop-Loss Order and Take-Profit Order with their estimated P&L, a
folded "Scale in / out" section for a ladder of orders, and the order button
with the estimated total under it. On the right: the order summary, and the
Positions and Manual tickets tabs (double click a position to sell it).

- **New trade**: buy (scale in: a ladder of limit buys, an optional stop and a
  ladder of sell targets) or sell shares held (scale out). The right side
  shows every order, the cost and average, the targets' gains, the stop's
  risk or the proceeds, and the warnings (live, kill switch, session,
  capital reserve, unsettled cash, free shares, limits far from the price).
- **Tickets**: every ticket and what it did (its manual ledger lines); work
  the tickets now; cancel a ticket.

The window never talks to the broker and has no ticket logic of its own:

| What | Command |
|---|---|
| the ticket, errors, warnings, preview | `osa_sip_manual_trade.py check` (form JSON on stdin) |
| send | `osa_sip_manual_trade.py submit`, then `osa_trader.sh manual` (retried while a cycle holds the lock) |
| account, quotes | `osa_trader.sh manual-status [--quote T]` |
| tickets, history, cancel | `osa_sip_manual_trade.py tickets / history ID / cancel ID` |

so both windows build the same tickets (`broker/manual_form.py`). These
JSON commands are on branch human-controls; the window warns at start when
the checkout does not have them. Live is view only while live trading is off
in code.

```
osa_manual_trade                      # paper
osa_manual_trade --mode=dry_run
osa_manual_trade --osa-home=DIR       # another osa_public checkout (default ~/git/osa_public)
osa_manual_trade --ticker=XRX --side=long    # what osa_news's double-click / Buy long starts
osa_manual_trade --ticker=XRX --side=short   # osa_news's Sell short
```

`--ticker` and `--side` (2026-10-31, for osa_news) only fill the form in: the ticket is checked as you
edit it and goes nowhere until you press the order button and confirm. `--side=short` opens on the
**Sell short** tab (2026-11-04: short tickets, below), `--side=sell` on Sell. The Tk window still takes
`automate/osa_manual_trade_gui.sh gui --ticker XRX --side long|short` and does not sell short.

## Sell short (2026-11-04)

A third side next to Buy and Sell: a ladder of limit short sales (each higher), a stop over them that
must be set (buy to cover) and an optional cover target under them (`broker/manual.py` side SHORT).
The account must pass the short gate of the SIP trader (`broker/short_trader.short_gate`: allow_short,
a MARGIN account, the kill switch, live the pattern day trader rule); `manual-status` reports it as
`short`, and the tab is greyed with the reason when it refuses. A cash account (the live Webull account,
and the Webull paper account reports CASH too) is refused: "the account is CASH: a cash account trades
long only". A virtual account with its margin flag on can short.

## Chart only view (2026-11-04)

View > Ticket | Chart only, `Ctrl+K`, or `--view=chart` at start. The chart (`cpp/osamon/chart_panel`,
native wx drawing) fills the window under a thin bar: ticker, PAPER / VIRTUAL / DRY RUN / LIVE (red),
last price, size (shares, remembered), candle size (1m / 5m / 15m) and **Armed**.

```
osa_manual_trade --view=chart --ticker=SEGG          # paper
osa_manual_trade --view=chart --mode=virtual --ticker=SEGG
```

- The chart: candles 4:00-20:00 ET with the pre-market and after-hours shading, volume, VWAP, the prior
  close, the SIP pick's entry / add / T1-T3 / stop from the current session's list, the account's
  working orders and position averages (`manual-status`). Wheel = zoom around the mouse; drag = pan
  (the middle button always, the left one while not armed).
- The crosshair: the right axis shows the price under the mouse snapped to the tick ($0.01 at $1+,
  $0.0001 under $1); the tag says what a click does: under the last price
  `Buy long LMT 2.05 x 100 sh ($205.00), risk $6.00 to stop 1.99`, over it `Sell short LMT ...`.
- Clicks act only while **Armed** (off at start, after every confirm dialog, on another ticker or
  account; Esc disarms). Left click = Buy long limit (Sell short over the last price), Shift+click or the
  right-click menu = Sell short limit, a drag = the entry at the press and the stop at the release. The
  right-click menu also has `Sell held shares` when the account holds free shares.
- **A click never sends.** It fills the form (limit, the size, the drag's stop or the ticket's Stop-Loss
  %, extended hours outside 9:30-16:00), the ticket is checked by `osa_sip_manual_trade.py check` and the
  usual confirm dialog opens; Send / Cancel as from the ticket.
- Fat-finger guard: a click more than 10 % from the last price is refused (`fat_finger_pct` in the
  window's saved settings, `~/.osa_manual_trade`).
- Candles: `osa_trader.sh manual-bars --ticker T --interval 5m` (read-only, lock free, no broker,
  no log file) every 5 seconds on its own runner, so a ticket check never waits behind it. About 7 s a
  call on the workstation (the wrapper loads the keys from the EPDB), so a new candle shows within ~10 s.
  Nothing is stored.

Other windows open this view filled in (they never send): osa_sip (Pick chart, session chart, their
right-click menus), the ticker menu of osa_trader_flow / osa_trades (`Chart trade T`), osa_news's row
menu (`Chart trade`).

The logic without a GUI is `cpp/osamon/chart_model` with its test `cpp/build/osamon_chart_test` (tick
snapping, click-to-order, armed, fat-finger, the tag, manual-bars JSON, VWAP, the pick's levels).
Screenshots and tests on a sandbox only: `--test-armed`, `--test-hover=PRICE[:shift]`,
`--test-click=PRICE[:short][:stop=S]` work on dry_run or virtual and never with `~/git/osa_public`.

Tested on a dry_run sandbox with `--prefill` and `--test-send` (sends the
prefilled ticket without the dialog; refused unless dry_run with another
checkout): the ticket file was written and the trader placed its buy.

SIP model cores (2026-10-30): the **Core** picker lists the cores of `~/osa_data/cores/registry.json`
(the production core first, then each dev core, with its role and run mode). A dev core shows its own
data root (`~/osa_data/cores/<name>/`) and opens on its run mode (virtual); controls and buttons run their
commands with `--core NAME`. `--core=NAME` picks one on the command line, `--data=DIR` is the main data root.
