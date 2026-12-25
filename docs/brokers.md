# Brokers

Where a core's orders go. In the twin every order goes to the virtual broker, which fills it on recorded 1-minute
bars. The twin has no real broker, no broker key and no broker call.

Production engine: [Brokers and the live path](engine/brokers_live_path.md)

## The layers

| Layer | In the twin |
|---|---|
| the strategy | decides entries; acts only through its context |
| the executor | turns an entry plan into orders: the entry, the stop, the targets, the exits |
| the session | the risk gate every order passes, the journal, the books |
| the order venue | an interface only (`python/osa/trading/order_venue.py`); unset, which is always the case here |
| the broker | `VirtualBroker` (`python/osa/broker/broker.py`) |

The engine plugs a real account in at the order venue. The twin has none: the tests implement the interface to check
the session's and the executor's venue paths, and nothing else does.

## Virtual fills

How the virtual broker fills an order is set in `etc/virtual_fills.json` (`$OSA_PUBLIC_DATA/etc/` first, else
the repo's copy; code `python/osa/broker/fill_rules.py`, CHANGELOG A435). The file is a list of changes, each with the
time it starts (US Eastern). A bar fills under the last change that started by the bar's own time, so a replay of an
old day gives the fills that were made then. To change the fills, add an entry with a later time; never edit an old
one. A file that cannot be read is refused with a note, and the simple rules apply. The engine's page is
[Virtual fills](engine/virtual_fills.md).

There are two modes:

- `simple` (the rule before the first entry): the best case, in the table below. A touched price fills in full, with
  no spread and no slippage.
- `realistic` (shipped, from 2026-12-24 00:00): what a real account pays.

Under `realistic`:

- a market or stop fill pays a half spread and slippage: `half_spread_bps` 5 in the regular session,
  `half_spread_ext_bps` 20 before and after it, at least `min_half_spread` 0.005 dollars, plus `slippage_bps` 2;
- a limit fills when the bar opens at or beyond it (paying the spread, never past the limit) or trades a tick through
  it, not on a touch;
- an entry fills once `participation_pct` (10) percent of the volume traded at its price covers the order;
- an exit always fills; one larger than that part of the bar's volume pays `impact_bps` (10) more per multiple of
  it, up to `impact_max_bps` (100);
- an exit checked against a quote fills at the bid or ask with nothing added. An order is never filled in part;
- a SIP day's journal snapshot and a hold core's daily equity record carry `"fills": "realistic"`.

`order_delay_sec` (either mode; 0 when not set) is the seconds between an order's date (the end of the minute it was
decided on) and the time it really exists. An order fills only on a bar (or quote) that starts that many seconds or
more after its date, so no fill uses a price from before the order was written. The shipped file sets 75 seconds
from 2026-12-25 04:00, the SIP manager's lag. It applies to the day cores only: a hold step's orders are written when
they are dated, so the hold cores use 0.

The simple rules, and where an order starts to work, on a 1-minute bar (with no order delay an order works from the
first bar that starts at or after it was placed):

| Order | Fills when | At |
|---|---|---|
| market | the next bar | the bar's open |
| buy limit | low at or under the limit | the lower of the open and the limit |
| sell limit | high at or over the limit | the higher of the open and the limit |
| sell stop | low at or under the stop | the lower of the open and the stop (a gap fills at the open) |

In one bar the sell stops of a symbol are filled before its sell limits: when both are touched, the careful answer is
the stop. The short side mirrors this: a short sale limit fills as a sell limit, a cover limit as a buy limit, and a
cover stop (a buy stop over the price) fills when the high reaches it, at the higher of the open and the stop. Cover
stops go before cover limits.

Outside the regular session no broker rests a plain stop order. A pre-market or post-market bar that trades through
an exit stop triggers it, with no fill on that bar, and it fills at the next bar's open. The price of an exit sent
outside the regular session is a marketable limit with a re-price ladder (`python/osa/trading/ext_exit.py`, the
`ext_exit` block of [Core settings](core_settings.md)).

## How a core gets its broker

Every core in the twin is virtual. The core host refuses a `core.json` whose `run_mode` is `paper` or `live`, and
`osa core gate NAME` answers "virtual broker: the twin has no broker account" (or the reason the file is refused).
A `broker` key may name one of the engine's account kinds; the loader checks the name, and the twin never uses it.

## Keys

The twin reads no broker key, from any file or store. The settings loader refuses a credential-like key in
`core.json`.

## Commands

```sh
osa core gate NAME              # what the core runs on (always the virtual broker here)
osa broker halt [REASON]        # the kill switch on
osa broker resume --confirm RESUME
osa broker status
```

The kill switch is on [Live path](live_path.md).

## Files

| File | What |
|---|---|
| `cores/<core>/<day>/journal.jsonl` | every order, fill, cancel and refusal |
| `brokers/HALT` | the kill switch |
| `brokers/broker_log.jsonl` | one line per halt and resume |

## Not in the twin

The engine's broker adapters, its key checks, its order reconcile and its live protection are not ported, and will
not be: the twin is a development copy that never trades.
