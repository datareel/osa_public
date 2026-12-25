# Level 2

The order book as an entry check for the day cores and as data for the AI cores. Virtual only; the book comes from a
broker's market data API (Webull here), never an order path.

Python twin: engine only in this release.

## What is read

The depth job (`webull_depth_shadow`, `osa broker depth-shadow`, [Brokers and the live path](brokers_live_path.md)) reads the
50-level book of every open day position and working order first (the managers' `var/cores/day_symbols*.json`),
then the day AI cores' candidates (the candidates of each day AI core's newest context of the day), then the
SIP day list (in turn when short of room), then the hold AI cores' ideas (`hold_ai`) with the room left, up to `max_symbols` a run (`etc/webull_depth.json`, 1-50; with 40 the whole list each
minute), inside Webull's 60 reads a minute. A read Webull refuses for its rate stops the run and nothing is read for
120 s (`var/level2/backoff.json`).

**The wanted list (off by default).** With `"wanted_list": true` in `etc/webull_depth.json` (the data
root's copy, read by the depth job; each depth run sets `var/level2/wanted_list.on` from it, and the cores write only
while that flag is there), an entry a rules core refused for "no fresh book" (`require_buyers_strong`; before it, such
a stock could wait an hour or more while the day list went round in turn) puts its symbol in
`var/level2/wanted_<day>.json` (`{"symbols": {SYM: epoch}}`, at most once a minute a core). The depth job reads the
symbols wanted in the last 15 minutes, newest first, right after the open positions and working orders and before the
AI candidates and the day list, inside the same `max_symbols` and rate window. The setting is read at each depth run
(no restart). Off: the next depth run removes the flag; nothing is written or read.

**Paced in the window.** Each read is logged with its own time; before, every call carried its run's
start time, so a run that started early counted all of the previous run's calls and stopped after a few reads. When the
rate window is full the run waits for the oldest call to leave it, up to the job's deadline, so each run reads its
stocks and no window holds more than `rate_calls` ([Brokers and the live path](brokers_live_path.md)).

Each read writes one line to `$OSA_PROD_DATA/var/level2/<day>.jsonl`, **derived numbers only** (Webull's terms: no
price, size, level or count of the book is stored):

| Field | What |
|---|---|
| `t`, `time`, `symbol` | when (epoch, US Eastern) and what |
| `ratio` | all bid shares / all ask shares of the read (the older program's `full_book`) |
| `near_ratio` | bid shares within 2 % under the best bid / ask shares within 2 % over the best ask |
| `spread_pct` | 100 * (ask - bid) / mid |
| `full_book` | buyers_strong (ratio >= 2), buyers_lead (>= 1.25), balanced, sellers_lead (<= 0.8), sellers_strong (<= 0.5) |
| `imbalance`, `spread`, `wall_above`, `wall_below` | the older program's near imbalance and spread buckets, a level 3x the side's average within 2 % |

`osa level2 label --day D` (after the day) writes `<day>.labeled.jsonl`: each read with `px` (the close of the last
whole minute at the read), `px_30` / `px_60` and `ret_30` / `ret_60` (percent) from the older program's 1 minute bar feed, so a
threshold can be fit from the data.

## The rules day cores

`settings.level2_mode` (per core):

| Mode | What |
|---|---|
| `off` | not read |
| `shadow` (default) | the older program's `book_gate` logged only: a buy when sellers lead the book, a short when buyers lead, is a `level2` decision with filter `shadow_would_refuse`; the entry goes on |
| `enforce` | the same check refuses the entry `level2: sellers lead the book (...)` |
| `require_buyers_strong` | a buy only with a fresh book whose `ratio` is at least `level2_min_bid_ask_ratio` (default 2.0, buyers_strong); a short only at most its inverse; no fresh book, no entry |

A book older than `level2_max_age_sec` (default 120, 15-900) is missing. In `shadow` and `enforce` a missing book
trades as before and is a `level2` decision with filter `no_level2`. Each symbol and verdict is written once a day.
Every entry placed also writes a `level2_at_entry` decision with the book it saw. The journal is unchanged.

As in the older program, the check never resizes, delays or reprices: it passes or refuses. It runs after the risk check,
the ticker cap and the liquidity floor.

Every answer a core got is kept in its `inputs.jsonl` (`{"type": "level2", "symbol", "now", "max_age_sec",
"book"}`), so a restart's replay answers the same. A recorded day has no book.

## The AI cores

No rule. `level2::context_for(symbols)` (`cpp/src/cores/level2_context.h`) gives the book as data for the AI
context: `{"as_of", "max_age_sec", "symbols": {SYM: {ratio, near_ratio, spread_pct, full_book, ...} | {"missing":
why}}}`, `{"missing": why}` with nothing to give. The manager publishes the data root and its cycle's time.
A day AI core's context carries it as `"level2"`: the book of each candidate, position and working order
(`cpp/src/cores/models.cpp`; CTest `ai_cores`).

## Why shadow is the default

In about 33,000 recorded book reads the label alone barely predicted the next 15 to 60 minutes. Trades taken with
a buyers_strong book did better than the rest, hence `shadow` by default and a separate `require_buyers_strong`
core to test.

Tests: CTest `level2` (cpp/tests/test_level2.cpp), `webull_depth`.
