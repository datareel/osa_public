# AI cores

An AI core is a core with `"model": "ai_trader"` (or `hold_ai` for the hold books). In the engine it asks the AI
Trader for a decision once a cycle. The twin calls no AI model: it replays recorded decisions, or a stub answers
with no entries.

Production engine: [Cores](engine/cores.md)

## The backends

`ai.backend` in `core.json` picks where the decisions come from:

| Backend | In the engine | In the twin |
|---|---|---|
| `live` | the AI Trader is asked | a stub that answers no entries (with a note that the twin calls no AI model) |
| `recorded` | recorded decisions, replayed in time order | the same: the decision written at or before the minute |
| `api` | one HTTPS request per decision to an AI service's API (`osa_prod/cpp/src/cores/api_model.h`); the public engine ships no vendor transport, so it makes no call until you add your own | a stub that answers no entries |
| `stub` | a fixed answer (tests) | the same |

Any other value loads as the stub, and the loader adds a warning that names the value. The shipped `ai_trader`,
`tam_ai` and `fam_ai` cores use `recorded`. No prompt files are shipped; the manager reads them from
`OSA_PUBLIC_PROMPTS` when one is set.

**The kill switch.** While `brokers/HALT` is on an AI core's entries are held and it makes no AI call at all, on
every backend: each cycle logs an error decision ("kill switch on (...): no AI call") and nothing is started, not
even a context file. The calls resume on the first cycle after `osa broker resume`.

**The AI login's rate limits**. Every call of the
`live` backend (the AI Trader's decisions and reviews, the hold AI cores' calls) goes through one AI login, and every
call of the `api` backend through one key. When an answer says the login is rate limited, over its usage limit or
overloaded (the AI CLI's error reply with HTTP 429 / 529, "usage limit", "rate limit", "overloaded"; the API's HTTP 429
or 503), `python/osa/cores/ai_limits.py` blocks that login for every core: one file,
`$OSA_PUBLIC_DATA/var/ai_limits/<login>.json` (`ai_limit/1`: `blocked_until`, `strikes`, `reason`, under an flock;
the twin's logins are `ai_cli` and `ai_api`). The block lasts until the reset time the answer names, else 5 minutes
doubled per such answer in a row, at most 60 minutes. The call is not retried; while the block holds no call of that
login starts (the decision is logged as an error, `ai_cli rate limited until HH:MM ET (...): no AI CLI call`), and the
next due call after it is the retry. A normal answer clears the count. The manager raises one
`ai_rate_limited:<login>` warning per block. The kill switch is checked first. Shipped off: it works only when
`$OSA_PUBLIC_DATA/etc/ai_limits.json` says `{"enabled": true}`; without it every call goes as before. The twin
calls no AI, so the answers it reads are recorded ones: a stub's or a recorded reply that is the AI CLI's error reply
(`{"is_error": true, ...}`) is an error, and a limit answer starts the block (`python/tests/test_ai_limits.py`).

**The `api` backend** is for an `ai_trader` core only. It counts each call's cost from the answer's token counts and
`ai.price_in_usd_per_mtok` / `ai.price_out_usd_per_mtok` (both required over 0, so the daily cost cap counts it), and
its model name is `a-z`, `0-9`, `.` and `-` only. Before every call it checks, in order: the core is enabled, the kill
switch is off, the run has a transport (replays and tests have none). Each refusal is an error decision, and no key
is read and no request sent. The key comes from the key store record `ai/alt` (names only in `etc/key_map.json`).
The daily review answers its notes and setups as JSON, which the code checks and saves as for any AI core.

`cores/ai_alt` is a second AI SIP core on this backend, shipped **disabled** as a stub: an example model name, no
prompts, not in the registry and never on the site. Its memory starts empty: it is never seeded from another core.

In the manager every AI reply is written to the day's `inputs.jsonl` before it is traded, so a restart replays the
same replies instead of asking again. A minute already too old when the manager first reaches it is not asked about
("not asked: the minute was past when the manager reached it").

## Risk: the AI sets its own in virtual

An AI core in virtual that is not the production core is on its own gate (`ai_virtual_free`). It has:

- no exposure, position size, risk per trade, open position, trades per day, losses per day or daily loss limit;
- no trading rules from the core at all: the AI makes its own (see "The own-rules prompts" below); the core's trade settings are not shown to it and not applied (in virtual only its
  default size, `max_position_dollars` / `max_risk_per_trade`, when a plan names no size);
- no required stop or target and no stop distance limit, on a long and, with `ai.own_short_levels`, on a short sale
  alike: a stop and a target are placed when the plan gives them (a short's stop over the sale, its target under
  it); a short with no stop has no R, so no break-even or trail, as a long;
- with `ai.own_short_levels`: no short sale price band (`short_limit_band_pct`) and no short size factor on a size
  the AI names. Shipped off: until it is set an AI short needs its stop and target and the band applies, as before;
- no minimum reward to risk, no price band, no share cap;
- no entry window other than the market being open;
- no entry time limit and no flatten: a position is held until the AI exits it or its own stop or target fills;
- overnight holds: the longs held at 20:00 are carried into the next session (`carry_out`, then `carry_in`). A short
  still held is carried only to be covered at the next session's first bar or usable quote.

What always applies:

1. **Cash.** An order the account cannot pay for is refused ("not enough cash"). A size is never cut down.
2. **The plan check.** A decision that is not a well-formed `trade_plan/1` is rejected whole and written to the
   day's `decisions.jsonl` with the reason.
3. **The daily cost cap.** `ai.max_cost_usd_per_day`: once reached, no more calls that day. Recorded replies carry
   their cost, so a replay keeps the cap.

The core's `max_position_dollars` and `max_risk_per_trade` give the default size of an entry that names none.

An AI core that is the production core is on the rules gate, like any rules core: its settings are its ceilings,
one entry per position applies, and it is flattened. `gate_mode()` in `python/osa/trading/session.py` is the one place that
decides.

## The trade plan (`trade_plan/1`)

```json
{"schema": "trade_plan/1", "day": "YYYY-MM-DD", "phase": "pre|regular|post", "side": "long|short|both",
 "entries": [{"ticker": "ABC", "buy": 12.34, "stop": 11.80, "target": 13.40, "shares": 100,
              "setup": "a name", "reason": "..."}],
 "cancel": ["ABC"], "cancel_all": false, "exit": ["XYZ"], "reason": "..."}
```

- `schema` is required; everything else is optional.
- An entry needs a `ticker` and a `buy` over 0, or `"entry": "marketable"` (a limit `ai.marketable_pct` over the
  last price).
- A stop must be under the buy and a target over it. Leave either out and none is placed.
- `cancel` cancels working entries, `cancel_all` every one, `exit` sells a held position at the market.
- A short entry needs the core's `allow_short`, a stop over the sale and a target under it; with
  `ai.own_short_levels` (virtual only) only its sale price, its stop and target placed when given.

The check is `validate_trade_plan()` in `python/osa/cores/ai_trader.py`.

## The own-rules prompts

The engine has two more prompts for an AI core in a virtual account, `trade_plan_own_rules.md` and
`daily_review_own_rules.md`, for a core that sets its own trading rules. The engine then applies only the technical
limits (cash, a valid plan, the AI cost cap, the market open, the kill switch, no fill from a stale price). A core uses them with `ai.prompt_file` and
`ai.review_prompt_file`; until those are set it keeps its prompts. Like every prompt of the engine they are private
and are not shipped. `ai.prompt_note` (at most 1000 characters, empty by default) is one note from the operators
added to the end of the trade and review prompts, for example that a section of the core's notes they wrote was
removed. Paper and live keep every rule.

## The context

Each decision is made from a context: the SIP candidates (each with its options lean), what the core holds and has
working, a `risk` object (in virtual: the cash, the buying power, the default size, the day's AI cost and its cap)
and, with memory on, the core's memory.

## Memory

Each AI core keeps its own learning store in `$OSA_PUBLIC_DATA/cores/<core>/memory/`:

| File | What |
|---|---|
| `trades.jsonl` | its own closed trades, one record each |
| `notes.md`, `setups.json` | the current lessons and setups the AI keeps |
| `notes/<id>.md`, `setups/<id>.json` | every version, kept |
| `versions.jsonl`, `current.json` | the version log and the current pointer |
| `reviews.jsonl` | one record per daily review |
| `staging/` | where a review writes its new notes and setups |

A short round trip of the AI Trader is kept in `trades.jsonl` as a short (`"side": "short"`), with its R over the
risk above the sale, as in the engine. Before, a short was kept as a long with a negative risk and
so no R; records kept before stay as they were (`python/tests/test_ai.py`, `test_records_a_short_as_a_short`).

Notes and setups change only through the daily review, at `ai.review_at`. The review's output is checked (size caps
`ai.max_notes_kb` and `ai.max_setups_kb`; setups must be JSON) and saved as a new version; a refused one leaves the
current version in place. In the twin a review runs only with a model that can review (a stub in the tests).

```sh
osa ai memory versions CORE          # every version
osa ai memory show CORE              # the current context
osa ai memory rollback CORE VERSION  # make an older version current again (saved as a new version)
```

The engine's seed of an AI core's memory from older notes is not in the twin. See [Memory](memory.md).

## hold_ai: the AI hold core

A `hold_ai` core holds positions over days on the TAM or FAM book (`hold.book`). At its first call of the day (the
open step) and at its later calls (A468, A486-A488: every `ai.hold_every_min` minutes, at `ai.hold_call_times`, or
at the times its last decision chose with `next_calls`) it reads one `hold_plan/1` decision: its own plans (ticker,
buy, stop, targets, size, days; it makes its own rules), with the main plan book shown as ideas and the news and facts
of each stock (A462). A decision that ended makes a trading pass at once. In the twin the decision is recorded or a
stub. In virtual it makes its own calls; the hold book's cash still applies.
See [Hold plans](hold_plans.md).

## Tests

`python/tests/test_ai.py` covers the plan check, the gate, the backends, the cost cap, the context and the memory store and
review. `python/tests/test_ai_limits.py` covers the AI login's cooldown. `python/tests/test_trading.py` covers the overnight carry, and `python/tests/test_manager.py` the replies kept in
`inputs.jsonl` across a restart.
