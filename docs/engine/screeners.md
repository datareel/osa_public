# Screeners

One screener is active at a time: the rules screener (this engine's own) or one AI agent screener. Switching is one
value in a file; the limit that matters is the data providers' request rate, not the AI cost.

Python twin: engine only in this release (the twin reads `etc/screeners.json` but runs the rules screener only).

## What counts as screener requests

The rules screener's requests are the **screens stage of `sip_gather`**: the movers / gainers export and the free
screens, every 5 minutes ([SIP plan](sip_plan.md)). The market data jobs (`market_screener`, `market_fundamentals`,
`market_info_table`, `market_snapshots_sip`, `market_gainers`) are not a screener and run whichever screener is
active. The market table (`cpp/src/cores/market_table.h`) is built from their files and sends nothing.

## The registry

`etc/screeners.json` (`screeners/1`; `$OSA_PROD_DATA/etc/screeners.json` wins over the repo's). A bad file is refused
with its reasons and the next one is used, else a rules-only registry.

| key | meaning |
|---|---|
| `active` | the one screener in use; switching is editing this value (read at every check, no restart) |
| `screeners[].name` | lower case letters, digits, `_`, `-`; `rules` must exist (it is the fallback) |
| `kind` | `rules` (this engine's) or `agent` (an AI agent's) |
| `agent` | an agent screener's login name (the AI cooldown, [Cores](cores.md)) |
| `model`, `call` | its model (optional); how it is reached: `core` (an AI core's decisions write it; `core` names the core), `cli`, `api` |
| `key` | an agent's key record NAME (`etc/key_map.json`); never a key |
| `rpm`, `rpd`, `timeout_sec` | its request limits (0: none known) and call time limit |
| `stale_min` | an agent screen older than this during the session (04:00-20:00 ET) is not used (default 30) |

Every agent screener reads the same market table and writes the same `screen/1` result
(`$OSA_PROD_DATA/screeners/<name>/screen.json`, each version appended to `<name>/<day>.jsonl`).

## Exactly one sends: the lease

`$OSA_PROD_DATA/var/screeners/lease.json` (`screener_lease/1`, under an flock). Before any screener request the sender
takes or renews the lease for its own name (`cpp/src/core/screeners.h`). It is granted only to the screener in use; one
no longer in use is refused and gives the lease up at once, so two never send together.

## Fallback

An agent screener with no usable screen (missing, not `screen/1`, of another day, or older than its `stale_min` during
the session) is not used: the rules screener is, and the manager raises one `screener_fallback:<name>` warning per
reason. The default is `rules`.

## The rules cores while an AI screener is in use

The SIP plan runs on the saved tables as always, but its universe is the saved tables' rows for the AI screener's picks
(our scoring, filters and top 10 over the AI's picks; the news hot list, the hot picks and the run's ETFs are added as
always). No screener request is sent. The screen in use is copied into the run's inputs (`screen.json`), so a replay
sees the same screen. A core with `sel_order` `screen_rank` orders its list by the screen's order.

Tests: CTest `screeners` (`cpp/tests/test_screeners.cpp`).
