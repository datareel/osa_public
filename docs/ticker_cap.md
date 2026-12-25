# Ticker cap

Several rules cores can pick the same ticker on the same day. Each core's own limits do not see the others, so
together they could put far more into one ticker than any one core would. The per-ticker cap looks across every core
of the manager.

Production engine: [Cores](engine/cores.md)

## The settings

`$OSA_PUBLIC_DATA/etc/ticker_cap.json` when it is there, else the repo's `etc/ticker_cap.json`. It is re-read
every manager cycle. Unknown keys are refused, and a bad file keeps the last good settings.

| Key | Shipped | Meaning |
|---|---|---|
| `mode` | `shadow` | `off`: no check; `shadow`: log and count, never change an order; `enforce`: refuse the entry |
| `max_dollars_per_ticker` | 16500 | the dollars all cores may have in one ticker: cost held, working entries and this entry (0: no dollar cap) |
| `max_cores_per_ticker` | 2 | how many cores may be in one ticker at once, this one included (0: no core cap) |

## What is checked

- Every new entry (a buy or a short sale) of a rules day core, after the core's own risk gate. Exits are never
  checked.
- Against what the other cores of its own group hold or have working in that ticker, plus what this core already
  has in it. The holders are the rules day cores and the rules hold cores (the cost of their open positions).
- Each group counts only its own: the AI cores (`ai_trader`, `hold_ai`) and the rules cores each run on their own.
  What an AI core holds never counts toward the rules cores' cap.
- AI cores set their own risk: an `ai_trader` or `hold_ai` entry is never checked.

## Shadow and enforce

Over a cap, the core writes one decision per symbol and day to its `decisions.jsonl`:

```json
{"type": "ticker_cap", "symbol": "XYZ", "side": "BUY", "mode": "shadow", "filter": "shadow_would_refuse",
 "why": "...", "order_dollars": 0, "own_dollars": 0, "others_dollars": 0, "others": ["core_a"], "settings": {}}
```

In shadow the order goes ahead as it would without the cap. In enforce it is refused, and the journal's refusal says
`ticker_cap: <why>`. The manager's status counts both, for the manager and per core.

## Restarts

The cap reads what the cores hold now. A restart rebuilds each core's day from its inputs, so the holdings, and the
cap's answers, are the same after a restart.

## Tests

`python/tests/test_manager.py` (`TickerCapTwo`) and `python/tests/test_trading.py`.
