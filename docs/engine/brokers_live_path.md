# Brokers and the live path

Where a core's orders go, and the gate a core must pass before any of them reaches a broker account: the live
limits, promotion, the owner's switch, the LiveGuard, the kill switch and the network switch.

Python twin: [Brokers](../brokers.md), [Live path](../live_path.md)

As shipped every core is virtual, live orders are off in code and the broker network switch is off: no broker call
can leave the process.

## The layers

| Layer | What it does |
|---|---|
| `Broker` | the interface every venue implements: orders and fills |
| the virtual broker | fills on 1-minute bars (day cores) and daily / 5-minute bars (hold cores); every core's default |
| the order venue | unset: the virtual broker fills; set: the virtual broker only books, the venue sends to the account |
| the PROD venue | a promoted core's account: client order ids, sends, fills read back, positions reconciled, the LiveGuard |
| the broker adapters | several broker APIs behind one interface; trading calls only, never market data |
| the bridge | one broker API's own SDK behind a JSON-lines process |
| the switches | HALT, the shared broker log, the one-core-per-account lock, under `$OSA_PROD_DATA/brokers/` |

## Virtual fills

An order works from the first bar that starts at or after it was placed. For the SIP cores the repo's
`etc/virtual_fills.json` adds a delay from 2026-12-25 04:00: the first bar that starts 75 seconds or more after the
order's date (`order_delay_sec`, [Virtual fills](virtual_fills.md)).

| Order | Fills when | At |
|---|---|---|
| market | the next bar | its open |
| buy limit | the low is at or under the limit | the lower of the open and the limit |
| sell limit | the high is at or over the limit | the higher of the open and the limit |
| sell stop | the low is at or under the stop | the lower of the open and the stop |
| short sale, cover limit, cover stop | the same, mirrored | |

In one bar a symbol's stops fill before its limits. Outside the regular session an exit stop is watched, not rested:
a bar through it sends a marketable exit that fills at the next bar's open, as no broker rests a plain stop then.

## What a core needs to run PROD

1. `core.json`: `run_mode` paper or live, and `broker` naming the account.
2. `$OSA_PROD_DATA/etc/live_limits.json`, the owner's hard ceilings: every key present and above 0, or the core is
   refused.
3. A promotion record written by `osa core promote NAME`.
4. The owner's switch for the core in `$OSA_PROD_DATA/etc/live_switch.json` (`live`, `paper` or `off`).

With 1 and 2 only, the core runs virtual under the ceilings. With all four it runs on its account at the lower of
its run mode and its switch. `osa core gate NAME` says what a core would run on now and why.

### The ceilings

`max_position_dollars`, `max_total_exposure`, `max_risk_per_trade`, `max_shares`, `min_price`, `max_price`,
`max_open_positions`, `max_daily_loss`, `max_drawdown_from_peak`, `max_orders_per_minute`, `max_orders_per_day`. A
core's own settings can only tighten them. The file is read every cycle; a file that stops loading blocks new
entries at once.

### Promotion

`osa core promote NAME [--override REASON]` checks the config, the ceilings, the run mode, the broker, that the
model is covered by the test suite, the declared regime against the day's (override allowed, with a reason) and the
go-live gate (two red weeks in a row refuse, no override). When all pass it writes the dated record. It never turns
live on.

## The LiveGuard

Before an order is booked:

* HALT, a tripped breaker, a reconcile mismatch or an unreadable limits file refuses every new entry; stops,
  targets, exits and flattens still go.
* An entry without a stop is refused, and so is a market entry. Its size comes from the stop that will rest at the
  broker.
* No entry outside the regular session when the broker cannot rest a stop then.
* No market order outside the regular session: an exit then goes as a limit with extended hours on, priced from
  the last price, never under a floor band, re-priced down a short ladder to a final marketable limit before the
  session ends (the core's `ext_exit` block).
* A refused protective stop with no other stop working closes the position.
* The order rate limits count every core on the account, from the shared broker log.

Once a cycle: the circuit breaker (the day's loss or the fall from the day's peak equity) cancels every order,
sells every position and stops the core for the day; every share must have a resting stop within two cycles; a
PROD core makes no made-up fill at the day's end.

### When the broker refuses, delays or part fills an order

| What happens | What the core does |
|---|---|
| A closing sale is refused, or ended by the broker with shares still held | `close_retry` in the journal; tried again every cycle, the position's other sales cancelled first; an alert at the third refusal |
| A target is refused beside the stop | `target_watched`: the first bar that reaches it cancels the stop and sells at the market |
| An entry fills in part | the stop covers the shares held; the rest expires at `entry_ttl_min` |
| An order fills while it is being cancelled | the next cycle hands the fill to the strategy, which places the stop and target |
| A fill comes without a price | booked at the order's own price (else the last price) with an alert to check it |
| Many orders at once | each place or cancel waits its turn in the call budget, 5 s at most |
| A buy after a sale the same day | today's proceeds are not counted as cash (they settle later) |
| A restart runs the day again | orders already sent are adopted; an entry of a past minute is not sent |

## HALT, the kill switch

    osa broker halt [REASON]              # no confirmation
    osa broker resume --confirm RESUME
    osa broker status

While `$OSA_PROD_DATA/brokers/HALT` exists no core opens a new entry, virtual or PROD, day or hold; working entries
are cancelled each cycle; orders that lower the risk still go. An unreadable `brokers` folder counts as halted.
The AI cores make no AI call while it is on, and the Level 2 shadow read reads nothing. A hold core's step at or
after the HALT adopts no new plan and places no entry or average-down buy; its record in `steps.jsonl` carries the
HALT, so a rebuild gives the same book (the book journals `halt`).

### The older program's kill files

The engine also obeys the older stock program's kill files, read each cycle under its data root
(`$OSA_DATA`):

| File | Stops |
|---|---|
| `trading/KILL` | every SIP day core |
| `trading/KILL_live`, `trading/<api>/KILL_live` | the live cores |
| `trading/KILL_paper`, `trading/<api>/KILL_paper` | the paper and the virtual cores (the older program's paper mode was its simulated one) |

While one is there the core opens no new entry, its working entries are cancelled and its exits go on, exactly as
HALT (entry guard `old_kill`, from the trip's own `time`, so a restart's replay is unchanged); an alert
`old_kill:<core>:<day>` says it once a day. A trip whose `auto_reset_at` has passed counts as cleared. The engine never
writes or removes these files. The hold cores are not stopped by them (HALT stops those).

## The broker adapters

The adapters ship in the public tree with live orders off:

* Live orders are compiled off: `kLiveOrdersEnabled = false` in `cpp/src/brokerapi/api_broker.h` makes a live
  account read only, and a live order is refused.
* The broker network switch, `etc/broker_network.json`, ships off, so no broker call leaves the process until the
  owner turns it on in the data root's copy.
* The Python twin has no broker code at all: only the virtual broker, no adapter and no broker network calls.

Trading calls only: the account, positions, one order, open orders, place, cancel, replace. No adapter asks for a
quote, a bar or a snapshot; a guard test checks it.

* The host comes from the mode, in code, so paper keys never reach a live host. Live order calls are off in code;
  turning them on is a reviewed code change, never a setting.
* A guard before every write that no adapter can skip: live off, read only, the switches, then the order's own
  checks.
* Deterministic client order ids, written to the day folder before the place; after a restart an id already sent is
  looked up and adopted, never sent twice.
* A place whose answer is lost is read again each cycle; unknown after three reads, it is ended.
* Fills and positions are read from the broker each cycle; a position difference on two cycles in a row blocks new
  entries and raises an alert.
* A call budget per broker, error classes (`reject`, `auth`, `rate`, `infra`, `config`, `bridge`) and redacted
  error texts: no key, token or account number is ever logged.
* One PROD core per broker account.
* One HTTPS transport (libcurl) for the REST brokers, linked only into the broker side, behind
  `etc/broker_network.json`; it reaches only the broker's trading and sign-in hosts, and writes one redacted line
  per attempt.

A broker account disabled in `etc/feeds.json` (`osa feeds disable broker/<api> --reason TEXT`) is not used: the
PROD venue makes no broker for it and reads no key, `osa broker check` says so, and readiness shows its rows
DISABLED (a FAIL while a paper / live core names it).

## Level 2 shadow

One broker's Level 2 book read, ported as a **shadow**: the read itself is recorded and drives no gate, size, stop
or exit. A rules day core reads the recorded book only through its own `level2_mode` (default `shadow`, logged
only; `enforce` and `require_buyers_strong` can refuse an entry): [Level 2](level2.md). Code: `cpp/src/brokerapi/api_depth`. `osa broker depth-shadow [--symbols A,B] [--dry-run]`
reads each named symbol, or `max_symbols` names of the SIP day list in turn; the job `webull_depth_shadow` runs it
every minute 04:00-20:00 on trading days and ships **disabled**.

The gate, in order; the first "no" ends the run with no key read, no call and nothing written:

1. `depth_shadow` true in `etc/webull_depth.json`;
2. no HALT;
3. the owner's live switch for that broker at `view` or `on` in `$OSA_PROD_DATA/etc/broker_switches.json`
   (`{"switches": {"webull": {"live": "off" | "view" | "on"}}}`; missing or unreadable is `off`; no code writes it);
4. the broker network switch on;
5. room in the rate window (`rate_calls` a `rate_window_sec`, counted from the calls log).
   Each call is logged with its own time, and a call of second S counts through S + `rate_window_sec`. When the
   window is full the run waits for the oldest call to leave it, up to the job's deadline (`OSA_JOB_DEADLINE` less
   5 s; 45 s by hand), so a run a minute after a full one still reads its `max_symbols` and no `rate_window_sec` span
   holds more than `rate_calls` (before, every call carried its run's start time and the runs
   alternated between full and nearly empty). A run that stops at its own full window says so and exits 0.

Settings (`etc/webull_depth.json`): `depth_shadow` (true), `depth_levels` (50, 1-50), `rate_calls` / `rate_window_sec`
(60 a 60 s), `max_symbols` (4, 1-50: held names a pass; the book read takes at most 15, Level 2 trading 40,
[Level 2](level2.md)), `wanted_list` (false: read the stocks a core's entry was refused for with
no fresh book right after the held names, [Level 2](level2.md) "The wanted list"). The broker's terms allow no storage of the book, so no price, size or level
leaves the process: only word buckets (book, imbalance, spread, walls) go to
`proc/osa_forecast/<day>/level2.jsonl` under the output root, and one redacted line per attempt to
`brokers/webull/live/depth_calls.jsonl`. **The public tree does not ship that broker's bridge program**, so even
with every switch open the read ends as a `bridge` error; CTest `webull_depth` runs the gate and the parse on a stub
transport.

## The borrow check

A short sale follows the broker's borrow facts from `shortable_check_since` (2026-12-25 04:00 by default). Before,
the risk gate checked only the `hard_to_borrow` settings list, so a rules core could sell short a stock the broker
would not let the account borrow. Now the day's asset list (the broker's shortable flag) is kept in each core's day
inputs (`inputs.jsonl`, `borrow`), and a rules core's short is refused "not shortable at the broker" when that day's
list says so. A list that is missing or was not refreshed that day is "unknown" and refuses nothing (a missing input never refuses an entry by itself); a list in which every stock is shortable is known ("shortable"). The manager reads it again each cycle until
that day's list is there, each reading kept with the first order time it applies to, and warns once after
`borrow_list_warn_after` (04:30, alert `borrow_list:<day>`). `allow_locate_shorts` (off) lets a not-shortable stock
through. AI cores are not refused: their status is written in a `borrow` decision. Earlier days replay as they ran,
since the readings are in the inputs. Settings: [Configuration](configuration.md).

## Keys

Keys live in an encrypted key store and are loaded into the environment of the one process that runs the PROD core.
`osa broker check [--api A] [--mode paper|live]` prints the key names an account needs, set or missing, never a
value. `osa broker groups` prints the key store group of each account.

## Files

| Path (under `$OSA_PROD_DATA`) | What |
|---|---|
| `brokers/HALT` | the kill switch |
| `brokers/broker_log.jsonl` | one line per order or cancel attempt, written before it is sent (mode 600) |
| `brokers/<broker>/<mode>/order_map.json`, the lock | our ids to the broker's; one PROD core per account |
| `brokers/<broker>/<mode>/https_calls.jsonl` | one redacted line per HTTPS attempt |
| `cores/<core>/<day>/broker_orders.json`, `live_guard.json` | the day's client order ids, the breaker state |
| `etc/broker_network.json` | the network switch |

## Before a first paper test

1. Store the paper account's keys in the key store; `osa broker check` shows what is missing.
2. Check the broker's answer shapes against the recorded ones in the tests.
3. Write `etc/live_limits.json`, set the core's `run_mode` paper and `broker`, run `osa core promote NAME`, and set
   the core's switch to paper.
4. Turn the network switch on in `$OSA_PROD_DATA/etc/broker_network.json`.
5. Watch the first paper day (alerts, `broker_orders.json`, `https_calls.jsonl`, the reconcile) before any thought
   of live, which needs its own reviewed code change.
