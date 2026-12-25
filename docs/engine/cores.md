# Cores

A core is one trading account with one model and one config file. Every core runs inside the one manager, behind
one interface: the model decides, the Session's risk gate checks, the Executor places orders on the core's broker.

Python twin: [Cores](../cores.md), [AI cores](../ai_cores.md), [Ticker cap](../ticker_cap.md)

## Models

| Model | Kind | What it trades |
|---|---|---|
| `sip_rules` | day (SIP) | its SIP plan rows by fixed rules: the long list, or the short list with `plan_side` short |
| `simple_rules` | day (SIP) | its SIP plan rows with one small shared rule set (the `simple` block) |
| `edge_rules` | day | one fixed private setup, not a SIP list; virtual only; a private core stub in this tree ([Edge cores](edge_cores.md)) |
| `ai_trader` | day (SIP) | the AI Trader writes one `trade_plan/1` decision a cycle: longs, and shorts where the core has `allow_short` |
| `tam_rules` | hold | the TAM swing plan book (days to weeks), averaging down per plan |
| `fam_rules` | hold | the FAM long-hold plan book (weeks to months), averaging down per plan, a wide disaster stop |
| `hold_ai` | hold | the AI Trader trades its own hold plans by its own rules, with the TAM or FAM book as ideas |

A day core is flat at the end of each day: everything is sold at `flatten_at` (rules cores). A long still held at
20:00 in virtual (the flatten found no bar after it) is not sold at a made-up price: it is journaled
`held_at_day_end`, carried out, and sold at the open of the symbol's first bar of the next session (tag `carried`).
A thin stock with no bar in the next session is sold at the bid of its first usable quote in the regular session
instead (`exit_via` `quote_carried`, the quote kept in `inputs.jsonl` so a restart sells it the same way); with
neither all session it is carried again. The first carry raises `carried:<core>:<day>:<symbol>` and a second one
`carried_again:...` (both errors). An AI core's own overnight hold in virtual is not this carry: it is the AI's plan,
kept with its stop and target, and not alerted. Paper and live cores never carry. A short still held at 20:00 in
virtual is carried the same way and covered at the next session's first bar, or at the ask of its first usable quote
(its `carry_out` and `carry_in` records say `side` short, and `held`, the cash held against it); an AI core's short is
carried so too, not alerted the first time. A hold core carries cash and positions from day to day in its book.

## The shipped cores

The reviewed cores in `cores/`: `public` (the production core, sip_rules, bull), its `simple_rules` twin, the open
momentum pair, the short list pair (bear), the main TAM and FAM rules cores, and the AI Trader day and hold cores
(the hold ones, `tam_ai` and `fam_ai`, off: virtual, a clean book, 7 and 2 AI calls a trading day), the two edge
cores `tqqq_trend` and `runner_shorts` (private stubs, [Edge cores](edge_cores.md)), and `ai_alt`, a second AI day core on the
`api` backend, shipped off as a stub. Every shipped core is virtual. Private cores are shipped as stubs. `osa cores DIR` lists the
cores of a folder and the production core.

## The production core and dev cores

`cores/registry.json` names the one production core; every other core is a dev core.

| | Production core | Dev core |
|---|---|---|
| regime guard | by `prod_regime_filter`: `shadow` (default) warns and trades, `enforce` opens no new entries on a day whose regime differs from its declared one | a shadow record, unless `regime_filter` is enforce |
| readiness FAIL | keeps trading: an alert only (readiness never blocks) | keeps trading |
| alerts (red day, red week, review) | to the alert file | in the report only |
| auto pause after red weeks | applies | ignored |

## Regimes

One function labels each trading day bull, bear or neutral from SPY's daily closes before the day: over its 20-day
average is bull, under it bear, and 20% or more under the 252-session high is bear whatever the average says. It is
kept in `$OSA_PROD_DATA/regime/<day>.json` (`osa regime DAY --keep`). Too few closes gives `unknown`, which never
holds entries back.

## One entry per position

A SIP rules core enters a position once: one buy or one short sale at the plan's price, no scaling in, no
averaging down. The TAM / FAM hold cores average down per plan, the entry and then its average-down levels, never
chased and only until the first sell fills.

## Run modes

| `run_mode` | Broker | Needs |
|---|---|---|
| `virtual` (default) | the virtual broker: fills on 1-minute bars (day cores) or daily and 5-minute bars (hold cores) | nothing |
| `paper` | the account named in `broker`, its paper host | the PROD gate: limits file, promotion record, switch |
| `live` | the same, its live host | the same, and live orders turned on in code |

A hold core is virtual only in this build. A change of `run_mode` or `broker` waits until the core is flat.
[Brokers and the live path](brokers_live_path.md).

## Config changes without a restart

At the start of every manager cycle (about every 5 seconds) the core host reads each core.json and compares its
content hash with the last one:

| The file is | What happens |
|---|---|
| unchanged | nothing |
| changed and valid | the new config is used from this cycle; every changed key is journaled with its old and new value |
| changed and invalid | the last good config stays; `var/status.json` shows `config_ok: false` and the reason |
| `enabled` false | working entries cancelled, no new entries; held shares keep their exits |
| a new folder | loaded and started; a bad first file is never started |
| a removed folder | stopped |

`virtual_cash` moves the day's cash by the difference. A `model`, `plan_side`, `broker` or `run_mode` change waits
until the core is flat. A restart never changes what a day traded on: the day's starting config and every change
are kept in its `inputs.jsonl` and replayed at the minute they first applied.

## The AI Trader cores

An `ai_trader` core hands the AI Trader a context file once a cycle (`ai.every_min`, `ai.every_min_ext` outside the
regular session, inside `ai.window_start` to `ai.window_end`) and reads back one `trade_plan/1` decision; the shared
executor places the entries. A strong news item on the news bus (explode, up_lot, down_lot, dumped) brings the next
decision forward, at most every `ai.wake_gap_min` (default 2) minutes after the last: the manager hands the item to
the core at the next minute and keeps it in that minute's record, so a restart decides at the same minute; news of
the closed market waits for the next session's 04:00. The AI command runs as a child process with a time limit, its
tools limited to reading its own folders and writing its one decision file. Tests never call it: they use a stub and
recorded replies.

* **In virtual a dev AI core sets its own risk:** no size, exposure, loss or stop limits, no entry time limit, no
  flatten, overnight holds carried into the next day. Such a hold ends only at the AI's own exit, its stop or its
  target (on bars only), so it may be carried day after day. What always holds: the cash, the plan's format check
  and the daily AI cost cap (`ai.max_cost_usd_per_day`).
* **The plan check.** A decision that is not a well-formed `trade_plan/1` is rejected whole and logged with the
  reason; a null field counts as left out; numbers are capped (a price at most 1,000,000 dollars, shares 10,000,000,
  dollars 1,000,000,000). A plan that still fails while it is applied is logged as rejected, and the day goes on.
* **The cost cap.** The daily memory review counts against the same cap. A call killed at `ai.timeout_sec` reports
  no cost of its own: it counts `ai.timeout_cost_usd` (default 0.50), logged with `"cost_estimated": true`.
* **The context.** Each candidate carries what the rules cores see, when known: `score`, `change_pct`, `rvol`,
  `news_points`, `reward_risk`, `entry_state`, and `session` (today's minute bars so far: volume, high, low, VWAP,
  the 30-minute move, above VWAP). A decision woken by a news item has the item in `news_now`. The context also names
  the market table and the learning tables (below); the owner's controls in force are in `owner_controls`.
* **In paper and live, and as the production core even in virtual,** the core's own settings are its ceilings, a
  stop and a target are required, every entry has its time limit and every position is flattened.
* Each AI core keeps its own memory: its closed trades and the notes and setups its daily review writes, every
  version kept ([Memory and replication](memory_replication.md)). `osa ai memory review CORE` asks for the last day
  to be reviewed again (TAM and FAM AI cores; the manager takes the request on its next cycle while no trading day
  is open; the notes are a new version of the same day). The owner replaces a SIP AI core's notes with
  `osa ai memory show CORE --notes` and `osa ai memory edit CORE --notes FILE` (UTF-8, not empty, within
  `ai.max_notes_kb`; a new version with source `owner`, every older one kept). While the manager runs it holds the
  memory, so the edit is queued in `cores/<core>/memory/owner_edits/` and saved on its next cycle (moved to
  `owner_edits/done/`, or `owner_edits/refused/` with a `.why` file; an info alert says which). Switching a core's
  memory needs the manager stopped (it refuses while `var/manager.lock` or the AI group manager's
  `var/manager_ai.lock` is held).
* The day AI cores may also leave a screener list (`"screen"` in `trade_plan/1`, on a live day only) and enter a
  stock that is not a candidate by a `buy` price; the feed follows it from the working order on.
* `hold_ai` trades its own hold plans by its own rules (below).

* **The kill switch** (`brokers/HALT`) also stops every AI call, on every backend: no AI command is started and no
  request is sent until `osa broker resume`.
* **The `api` backend** (`ai.backend: "api"`, an `ai_trader` core only; `cpp/src/cores/api_model.h`) sends one HTTPS
  request per decision instead of running the AI command: no tools and no file access (the context carries the
  memory), the answer's JSON is the decision. Busy, rate and server answers are tried again after 15 and 45 s while
  `ai.timeout_sec` allows. Its cost is counted from the token counts and `ai.price_in_usd_per_mtok` /
  `price_out_usd_per_mtok` (both required). Gates before every call: the core is enabled, HALT is off, the run has a
  transport; the key (record `ai/alt`) is read only past them, never logged. The transport is made by the manager
  only (`api_live.h`): **the public engine ships no vendor transport**, so the backend makes no call until you add
  your own. `cores/ai_alt` is the example core on it, shipped disabled, not in the registry; its memory starts empty.

The prompts live in `osa_prod/cpp/prompts/`; private prompts and presets are shipped as stubs.

## Hold cores

A hold core (tam_rules, fam_rules, hold_ai) has a `hold` block instead of `settings`. It is watched all day, in
steps:

* **start**, 09:30: the DAY orders of an earlier day expire, splits and dividends; the stops, targets and exits of
  the shares held work from the open on;
* **morning pass** at `open_at` (default 09:40, at :20 seconds): adopts new plans from the plan book, prices entries
  from the last 5-minute close, places the entries and average-down buys. hold_ai makes its first AI call of the day
  here;
* **every 5 minutes** the new 5-minute bars fill the orders: stops, targets, entries, FAM's weekly close;
* **trading passes** after the morning's: TAM at 09:50 and every 15 minutes to 15:50, FAM at 10:35 and every hour to
  15:35, then 15:50 (an early close ends them 10 minutes before it). The plan book is read again: a plan the model
  ended or dropped (`sell_on_drop`), or one out of time, is sold at once, new plans are bought, missing orders placed;
* **evening step** `close_delay_min` after the close: the bars not read yet, the day's orders cancelled, the book
  marked to market. What ends after the close is sold at the next open.

With `hold.extended_hours` (shipped on the AI hold cores) the day is 04:00 to 20:00: the start step is at 04:00, the
bars and passes of the early and late sessions count (a stop touched then sells at the next bar's open), and the
evening step is `close_delay_min` after 20:00 (17:00 on an early close day). An order works from the time of its
pass: a pass that runs late buys nothing at a price of before it; the stops and targets of shares held are resting
orders, so the bars missed are read when the manager is back. The targets (Sell 1 / 2 / 3) work from the bar after
a buy, also on the entry's own day. A TAM stop sells on the first closed 5-minute bar at or under it; FAM's
weekly-close stop sells near the close of the week's last trading day. Every step's inputs are kept in
`hold/steps.jsonl` before the step is applied, so a rebuild gives the same book; a step missed by a whole day is not
made up later. One core's error is contained: it never stops another core's step.

### The AI hold cores (tam_ai, fam_ai)

At its calls of the day a `hold_ai` core's AI reads a `hold_context/1` file (its positions, cash and `risk`, the rules
model's plan book for its `book` as ideas, its own memory, `facts` per stock, the market table) and writes one
`hold_plan/1` decision: `plans`, `adjust`, `exit`, `cancel`, and optionally `screen` and `next_calls`. The prompt is
`cpp/prompts/hold_plan.md`.

* **It makes its own rules.** The core gives it no trading rule and changes none of its numbers; what is left is the
  account and the order: cash for a buy, an entry that can be an order, the AI cost cap, HALT. A plan needs a
  `ticker` and a `buy` over 0; `good_until`, `stop` with `stop_check` (`every_bar` or `week_end`), `targets` (each
  with a `part`), `shares` / `dollars` and `max_hold_days` are optional. Any US stock may be named.
* **Short sales.** `"side": "short"` with `sell` in place of `buy`: the stop over it, the targets under it. The
  amount sold is set aside from the cash and comes back at the cover with the gain or loss; no borrow fee is charged;
  the borrow state of the day's asset list is kept with the trade and refuses nothing. The rules hold cores never
  short.
* **Changes.** `exit` sells at the next bar (all, or `shares` / `part`); `cancel` drops a waiting plan; `adjust`
  changes a held position's stop, stop check, targets or last day in any direction, each part alone, what is not
  taken journaled with why. An entry that cannot be an order is left out alone (`left_out`, `ai_not_taken`); only an
  answer that is not `hold_plan/1` at all is rejected. A day recorded before these rules is replayed under the rules
  of its time (`rules` in the step).
* **Its own screener.** The context's market table (`cpp/src/cores/market_table.h`; `$OSA_PROD_DATA/market/table/`
  `all.csv`, `by_change.csv`, `by_dollar_volume.csv`, `by_gap.csv`, built from the newest whole-market snapshot,
  the asset names and the screener's universe; no request) lets it pick from the whole market. A `screen` list is
  written as `$OSA_PROD_DATA/screeners/<name>/screen.json` (`screen/1`) and appended to `<day>.jsonl`. A stock the
  5-minute feed does not carry is planned at its last trade; its orders fill only on the feed's own bars.
* **The calls of a day.** The first at the morning step, then every `ai.hold_every_min` minutes (0: the book's own,
  60 on tam and 355 on fam), or at the times in `ai.hold_call_times` (shipped: 08:00 then 09:30 to 17:00 every 90
  minutes on tam_ai, 09:30 and 15:25 on fam_ai). An answer's `next_calls` moves the calls still to come today, never
  adds one; `calls_left` tells the AI how many remain. A late call also takes the place of one due less than half
  that time after it. A call that fails is not repeated; one cut by a restart is `"lost"`. The morning call is
  recorded as `ai_start` before it runs, so a restart never asks again that day.
* **Never waited on.** A call is started and polled by later manager cycles; past `ai.timeout_sec` it is killed with
  its process group. Its decision goes into a trading pass made when it ends, at that time's prices. A call still
  running at the close is stopped (its time-out cost counted). The morning call starts only before the close less
  `ai.timeout_sec`; later, the step is made with `"result": "skipped"` and costs nothing. The rules cores never wait.
* **Clean start, replays.** A new core starts with its `virtual_cash` and nothing held; nothing is seeded. The step
  records the decision and its cost, so a rebuild never calls the AI again. The learning tables, once written, are
  named in the context; an answer's `suggest` list goes to `cores/<core>/suggestions.jsonl` and nothing applies it
  ([Learning database](learning_db.md)).

The owner's controls and levels (`pause`, `resume`, `block`, `unblock`, `size`, `levels`) work on a hold core too
([Windows](windows.md) "osa_manual_trade").

## Guards around every entry

| Guard | Where set | What it does |
|---|---|---|
| the risk gate | the core's `settings` | size, exposure, loss, price band, entry window and reward/risk limits |
| the per-ticker cap | `etc/ticker_cap.json` | dollars and cores per ticker against the other cores of its group (shadow by default); the AI cores are never checked and never count toward the rules cores' cap |
| the liquidity floor | `liquidity_floor`, `liquidity_floor_refuse` | a thin symbol's entry logged (or refused) by bars and dollar volume in a window; rules day cores only |
| Level 2 | `level2_mode` | the order book check ([Level 2](level2.md)); shadow by default |
| the owner's controls | `manual/controls.json` | pause, block or size down new entries for the day |
| the news veto | `news_veto` | no entry on fresh dilution, offering, bankruptcy or delisting news |
| the macro pause | `pause_on_major_event` | no entry around a major macro event |
| the options lean filter | `options_lean_filter` | no long on a bearish lean, no short on a bullish one |
| trade memory | `memory` block | shadow or enforce verdict from past round trips (an AI core's short round trip is kept as a short, its R over the risk above the sale; records kept before stay as they were) |
| the regime guard | `regime`, `regime_filter` | no entry on a day whose regime differs |
| readiness | `osa ready` | an alert only: readiness never blocks entries |
| HALT | `osa broker halt` | no new entry for any core |
| the older program's kill files | `trading/KILL*` under its data root | no new entry for the SIP day cores ([Brokers and the live path](brokers_live_path.md)) |

Every refusal is journaled once per symbol and reason.

## What a core writes

Under `$OSA_PROD_DATA/cores/<name>/`:

| Path | What |
|---|---|
| `<day>/journal.jsonl` | orders, fills, cancels, refusals, config changes, the day-end snapshot |
| `<day>/decisions.jsonl` | the model's decisions, memory lookups, guards |
| `<day>/inputs.jsonl` | each minute's inputs: a restart replays them |
| `<day>/summary.json` | the day's result, written at 20:00 |
| `<day>/broker_orders.json`, `live_guard.json` | PROD cores: client order ids, the breaker state |
| `var/status.json`, `var/config_journal.jsonl` | the config in use, every change and refusal |
| `var/gate.json` | the go-live gate, written by the day-end report |
| `hold/` | hold cores: the book, its journal, each step's inputs, the status |
| `memory/` | AI cores: their own memory |
| `manual/requests/`, `manual/done/` | manual orders from the window |
| `promotions/<day>.json` | promotion records |
