# Live path

In the engine, the live path is how a core moves from virtual to paper or live trading: promotion, hard limits, a
live guard and the kill switch. The twin has only the kill switch. Every core in it is virtual, and nothing on this
page can make it trade.

Production engine: [Brokers and the live path](engine/brokers_live_path.md)

## What the twin does instead

| The engine's step | In the twin |
|---|---|
| `run_mode` `paper` or `live` in `core.json` | refused by the core host: the core does not run |
| hard live limits (`etc/live_limits.json`) | not read |
| a promotion record (`osa core promote`) | no such command |
| the owner's live switch (`etc/live_switch.json`) | not read |
| the live guard on a running PROD core | not ported |
| the production review and the PROD gate | the report side is ported, read only ([Reports](reports.md)) |
| `osa core gate NAME` | always "virtual broker: the twin has no broker account" |
| the HALT kill switch | ported (below) |

The `live` block of `core.json` (`max_drawdown_from_peak`, `max_orders_per_minute`, `max_orders_per_day`) is checked
by the loader so the twin refuses the same files the engine refuses, but nothing uses its values.

## HALT: the kill switch

```sh
osa broker halt "reason"            # on: no core opens a new entry
osa broker status                   # on or off, since when, why
osa broker resume --confirm RESUME  # off
```

The switch is one file, `$OSA_PUBLIC_DATA/brokers/HALT` (mode 600). While it is there:

- no core opens a new entry: the manager's entry guard `halt` holds every day core, and the hold cores skip their
  buys;
- each cycle the working entry orders are cancelled;
- orders that lower the risk still go: stops, targets, exits, flattens and cancels.

Setting it needs no confirmation, because stopping never waits. Clearing it needs the word `RESUME`. A `brokers/`
folder that cannot be read counts as halted. Each halt and resume is a line in `brokers/broker_log.jsonl` and an
event in the audit trail ([Audit trail](audit.md)).

## Tests

`python/tests/test_manager.py`: the switch on and off, a HALT set during a trading day holding every new entry, the hold
cores under HALT.
