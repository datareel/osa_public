# Hold plans

The TAM swing model and the FAM long hold model write the plan books the hold cores follow, the pages the website
shows and the CSV files other programs read. This page covers the plan runs (`osa_services hold`) and how the hold
cores trade the books.

Production engine: [Hold plans](engine/hold_plans.md)

Code: `python/osa/data/hold_data/` (the plan runs), `python/osa/hold/` (the hold cores). Tests: `python/tests/test_hold_data.py`,
`python/tests/test_hold_data_parity.py`, `python/tests/test_hold.py`, `python/tests/test_hold_memory.py`.

## Commands

```sh
osa_services hold tam|fam run|follow|watchlists [--core NAME] [--now ISO] [--bars FILE] [--hot FILE|none]
          [--params FILE] [--osa-data DIR] [--core-in DIR] [--out DIR] [--user NAME] [--no-watchlists]
          [--log FILE] [TICKER ...]
```

| Command | What it does |
|---|---|
| `run` | the full run: the stock pool scored, the top 10 plans issued and followed, every watch list's plans, every page and file. Extra tickers join the pool |
| `follow` | each open plan moved on the hourly bars since its last check, every page written again; the scores and the top 10 stay those of the last full run |
| `watchlists` | the watch lists' plans and pages only |

One run, then exit. `OSA_PUBLIC_DATA` and a stock project folder to read (`--osa-data` or
`OSA_PUBLIC_OSA_DATA`) are required.

| Option | Default |
|---|---|
| `--core` | `main`; another core reads and writes `cores/hold/<model>/<core>/` |
| `--osa-data` | `OSA_PUBLIC_OSA_DATA`, read only |
| `--core-in` | the core's folder under the stock project's data: its watch lists, previous books and rows |
| `--out` | `$OSA_PUBLIC_DATA/staging/osa_data` (another core: `.../cores/hold/<model>/<core>`); an output folder inside the folder it reads is refused |
| `--bars` | `var/osa_hold/<model>/bars_latest.json` under the stock project's data |
| `--hot` | `news/hot/hot_list.json` under the stock project's data (`none`: no news events) |
| `--params` | `$OSA_PUBLIC_DATA/etc/hold/<model>/<core>/params.json`, else the stock project's; none: the built-in values |
| `--now` | the clock (tests and replays) |
| `--log` | `$OSA_PUBLIC_DATA/logs/hold_<model>_<core>_<day>.log` |

## Inputs

Files only, no market-data call:

| Input | Where |
|---|---|
| daily and hourly bars | a bars file: `{"1d": {SYM: [[day, o, h, l, c, v]]}, "60m": {SYM: [[UTC seconds, o, h, l, c, v]]}}` |
| the stock pool | the newest saved screener tables (overview joined with ownership, at most 96 hours old), else the seed list `python/osa/data/hold_data/seed_pool.txt` |
| TAM earnings dates | the TAM report's summary (`Next_Earnings`) |
| FAM fundamentals | the fundamentals cache `var/osa_fam/fundamentals/<T>.json` ([Market data](market_data.md)) |
| news events | the hot list: strongly up-rated names join the full run's pool; strongly down-rated items after a plan was issued give it a TRIM or SELL warning |
| watch lists | `profiles/<user>/watchlists/*.txt` of the core |
| params | the model's parameter table (below) |

## Outputs

Relative to the output root, in the stock project's layout:

| File | What |
|---|---|
| `screeners/<m>/reports/<m>_plans.json` | the plan book: `{"active": {...}, "closed": [...], "cooldown": {...}}` |
| `screeners/<m>/reports/<m>_top10.csv` | the top 10 (public form: no banned words) |
| `screeners/<m>/reports/<m>_top10.inc.html`, `_top10_public.inc.html`, `_top10.html` | the pages |
| `screeners/<m>/reports/<m>_candidates.csv`, `<m>_summary.json` | every analyzed stock, the run's summary |
| `screeners/<m>/reports/archive/...` | the dated copies |
| `profiles/<user>/reports/<m>/<list>.*`, `watchlists.json` | each watch list's page, CSV and plans |
| `fam/<T>/...`, `fam/summary_reports/...` | the FAM company reports and the fundamentals summary |
| `var/internal/...` | the internal twins of the public CSV files and `<m>_rows.json` (the follow run reads it) |

Every file is written atomically, and every CSV file through the one CSV writer.

## The life of a plan

Issued (an entry fills at once when the price is in the zone), then WAITING, then OPEN on the entry, adds (only
before Sell 1), sells at the targets (the stop moves to break-even after `breakeven_after`), and ended: STOPPED, SOLD
(a sell warning, the time stop, the most hold time), CLOSED (every target sold, or no price for 10 trading days),
EXPIRED (no entry by the buy-by time) or CANCELLED (a SELL warning, or out of the top 10, before the entry).

## Parameters

Each model's rule numbers are a typed table: a name, a built-in value, a range, and whole or not. A params file
(`{"params": {name: number}}`, or the names at the top level; `_` keys are comments) may set any of them. An unknown
name, a value that is not a number, one out of range or one not whole where it must be refuses the file, and the run
does not start.

## The hold cores

A `tam_rules`, `fam_rules` or `hold_ai` core follows a plan book. Its trading day is made of steps, as in the engine
(A467; `python/osa/hold/manager.py`, `HoldManager`):

- **start**, 09:30: the DAY orders of an earlier day expire, splits and dividends are applied; the stops, targets and
  exits of the shares held work from the open on. It is stamped 09:30 also when it runs late (the bars missed are
  read);
- **open**, at `open_at` (09:40): the first trading pass (`HoldModel.on_open`): waiting plans past their buy-by are
  retired, new plans adopted, the orders placed (exits, entries, the average-down legs, the stop, the targets).
  `hold_ai` makes its first AI call of the day here;
- **intraday**: every 5 minutes the new 5-minute bars fill the orders (stops, targets, entries, FAM's weekly close).
  TAM every 15 minutes (09:50 to 15:50) and FAM every hour (10:35 to 15:35, then 15:50) it is a trading pass too
  (`hold_pass_times`): the plan book is read again, an ended or dropped plan is sold at once, new plans are bought,
  missing orders placed. An early close ends the passes 10 minutes before it;
- **close**, at the close plus `close_delay_min` (16:40, or 13:40 on an early close): the bars not read yet (or the
  daily bar of a symbol with no 5-minute bars), the DAY orders cancelled, every position marked at its close;
  `HoldModel.on_close` retires sold-out positions and decides the next open's exits; the equity is journaled.

An order works from the real time of its pass: a pass that runs late never fills on a bar already gone by. With
`hold.extended_hours` (A488) the core's day is 04:00 to 20:00 and the times above move with it. A day whose close step
never ran (the manager was down past midnight) is closed first on the next cycle. One hold core's error (a bad file, a
source that raises) is that core's: it never stops another core's step (A183).

| Model | Stop |
|---|---|
| `tam_rules` | a DAY sell stop: a low at or under it sells everything; break-even after Sell 1 |
| `fam_rules` | `stop_rule` `plan`: checked on the week's last trading day, a close under it sells at the next open; the default `disaster`: a DAY sell stop `disaster_stop_pct` under the last average-down level |

Both average down: the entry for its weight of `plan_dollars`, then each average-down level for its weight, until
Sell 1 fills. Every buy passes the hold book's money gate (`max_exposure` and cash). The fills follow the virtual
broker's fill rules of the step's record (A435, `python/osa/broker/fill_rules.py`); a record made before them fills
as before.

- **A full core (A434).** A plan that finds `max_open_plans` taken waits (journal type `wait`) and is offered the next
  free slot, oldest issue first, until its buy-by. A plan whose stock is at or under its stop takes no slot. An AI
  plan is for its own day and is still skipped.
- **A plan the model closed (A434).** It buys no more average-down shares from the next pass. SOLD or CLOSED sells the
  position at that pass; STOPPED sells it only when the core's `stop_rule` is the plan's stop.
- **Splits (A433).** On a split's ex date (`market/splits.json`) the start step multiplies a held position's shares by
  new / old and divides its stop, targets and add levels by the same ratio, the cost unchanged; a part of a share is
  paid in cash. A waiting plan or ticket issued before the ex date is put at the new scale too. Each split is applied
  once (the position's `splits`).
- **Dividends (A439).** Paid on the ex date to the shares bought before it (the position's `dividends`).
- Each step record carries `"rules"` (2 since A434, 3 since the day in steps, 4 since the AI's own rules) and is
  always replayed under its own rules.

### The AI hold core

A `hold_ai` core's AI makes its own rules (A468): its prices, sizes, stops, targets, parts and days as it gives them;
what is left is the account and the order (cash, an entry that can be an order, the cost cap, HALT). Besides the
first call at the open it has later calls in the day (`ai_call_times`): every `ai.hold_every_min` minutes (0: the
book's own spacing) or at the times in `ai.hold_call_times`, and a decision may choose the times of the calls still to
come today with `next_calls`, as many as are left (A488). A call that ended makes a trading pass at once. A late call
(the manager was down at its time) takes the place of a call due right after it (A486); a call cut by a restart is
journaled as lost and the next one is at its own time. A call is started and polled each cycle, never waited on
(A223). The twin calls no AI: its decisions are recorded, or a stub answers no plans.

A step's inputs are written to `hold/steps.jsonl` before the step is applied, so the book can always be rebuilt from
it with the same answer. A step missed by a whole day is not made up later. Files, in `cores/<name>/hold/`:
`steps.jsonl`, `book.json`, `journal.jsonl`, `status.json`, `decisions.jsonl`.

## Manual tickets

A `manual_order/1` request ([Window models](gui.md)) for a hold core:

- **buy**: a ticket for shares at a limit, an optional stop and targets, good for some trading days (default 5).
  Only a `tam_rules` or `fam_rules` core with `hold.manual_buys` true takes one. The next trading pass (at once while
  the market is open) adopts it like a plan of the book.
- **sell**: the whole position, at the next 5-minute bar while the market is open, else at the next open; with a
  `limit`, offered at it each day until it sells, the stop still working (A436).
- **levels** (A485): the owner's new stop and / or target for a held position, the same change an AI core can make.
- **pause / resume / block / unblock / size** (A485): the owner's controls on the core (`python/osa/trading/owner_controls.py`):
  new entries paused, a stock blocked, or a smaller size, until the owner lifts it.
- **cancel**: a ticket or a plan still waiting.
- **flatten**: everything.

The request is written to `steps.jsonl` with what the core allowed at that time, so a rebuild answers the same.

## Trade memory

The hold cores record their closed plans in trade memory and look up their history in shadow mode
([Memory](memory.md)).

## Parity

`python/tests/test_hold_data_parity.py` runs three runs (TAM full, TAM follow, a FAM core's full run) on the synthetic
`hold_synth` fixture and compares every file with the engine's output: same bytes, none missing, none extra. A
real-data check runs only where a maintainer keeps local inputs.

## Jobs

`hold_tam_full` (03:00, 20:30), `hold_tam_follow` (after the close), `hold_fam_full` (21:30) and `hold_fam_follow`
are in `etc/jobs.json`, off.
