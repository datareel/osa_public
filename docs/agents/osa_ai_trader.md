# OSA ai_trader cores: a guide for AI agents

This guide is written for an AI agent (Claude Code, or any other AI tool that has a CLI or an API key). It covers
how an AI trader core works, how to set its trading options, and how to add a new one for SIP (day trades), TAM
(swing trades) or FAM (long holds).

NOTICE: rules-based research from public market data. It is not financial advice. Live trading is off by default
(the per-broker live switch, docs/safeguards.md). An AI trader core runs virtual first and can run paper; it may go
live on the user's own account only behind the same live switch, typed confirm, limits, throttles and kill switch
(open question 8.1, Option B: `AI_CORES_MAY_TRADE_LIVE` true in broker/live_switch.py).

Paths: in osa_public (DEV) every `cores/...` path below is under DEV's data root, `$OSA_DEV_DATA` (`~/osa_public_data`;
12/04/2026, docs/DEVELOPMENT_MODEL.md "DEV's cores"). The main root's `cores/` (`~/osa_data/cores`) is production's.

## 1. What an ai_trader core is

A **core** is one complete trading setup: its own settings, lists, ledgers, virtual account and results. The
production core is `public`. Dev cores run beside it on the same market data (`data_mode: shadow`) and are compared
every night on the core scoreboard (`osa_core_scoreboard`, 20:35 ET).

An **ai_trader core** is a core whose agent places its **own** trades:

- The agent reads a context file (the model's lists or plans, the trader's day, the limits) and the judgment inputs
  (`inputs/`: the learning database, the trade driver scores, hot news, the forecast cone, the market regime, the
  bounce list).
- It writes one JSON decision, a **trade plan**, into the day's agent folder.
- The core's trader validates the plan, sizes every entry with the core's own risk settings, and places and manages
  the orders: stops, targets, break even, max hold. The agent never places an order itself, and it can never go past
  the settings' limits.
- A missing, late, or invalid decision changes nothing. A single bad entry is left out with a note, and the rest of
  the plan stands.

Without `own_trades`, an agent core only reviews what the rules picked (pick_review, sizing, exits and so on). It
can
only make the trader more careful.

## 2. Plugging in an AI agent

The agent block of a core picks how the agent is called. For SIP it lives in `cores/<name>/core.json`. For TAM and
FAM it lives in the core's `trading/hold_settings_<model>.json`.

| key | values | meaning |
|---|---|---|
| `enabled` | true / false | the agent runs at all (default false) |
| `own_trades` | true / false | an ai_trader core: the trader trades only the agent's trade plans |
| `backend` | `claude_code` (default), `api`, `command` | how the agent is called |
| `auth` | `api_key` (default), `cli` | `cli`: the tool's own logged-in session, no key needed. `api_key`: the core does not start without a key |
| `model` | text | the model name (needed for `api`; optional for `claude_code`) |
| `windows` | `[["07:30","08:30"], ["09:30","10:30"]]` | the agent runs only inside these ET windows (start included, end excluded). Empty: any time |
| `every_min` | 10 | SIP: minutes between trade plans inside the windows (fewer runs = less usage) |
| `timeout_sec` | 300 | time limit of one agent run |
| `max_cost_usd_per_day` | e.g. 5 | the agent stops for the day once its runs cost this much (held positions are still managed) |
| `kill_if_net_negative_days` | e.g. 5 | the nightly scoreboard writes `agent/KILL` after this many cost days in a row where the day's P&L was under its AI cost |
| `price_usd_per_mtok` | `{"in": 4, "out": 20}` | backend `api`: the model's prices, so each run's cost is recorded |
| `deadlines` | `{"trade_plan": 300}` | seconds from the context to the decision before the decision counts as late |
| `command` | argv list | backend `command`: the agent CLI's argv. `{prompt}`, `{context_file}`, `{decision_file}` and `{folder}` are filled in (no shell) |
| `reply` | `file` (default), `stdout` | backend `command`: the agent writes the decision file itself, or prints the JSON on stdout |
| `key_env` | e.g. `OTHER_AI_API_KEY` | `auth api_key`: the variable that holds the key (default `ANTHROPIC_API_KEY`). It is handed to the command in that variable only |
| `key_file` | e.g. `~/.config/osa/other_ai_key` | `auth api_key`: an owner-only key file (chmod 600) used when the variable is unset |
| `live_ok` | true / false | the core may trade live once it is the production core (default false) |

Keys never go into a core.json, an argv, or a log. Use only `key_env` or a `key_file` with mode 600.

Examples:

```json
"agent": {"enabled": true, "own_trades": true, "backend": "claude_code", "auth": "cli",
          "windows": [["07:30", "08:30"], ["09:30", "10:30"]], "timeout_sec": 300}
```

```json
"agent": {"enabled": true, "own_trades": true, "backend": "command", "auth": "cli", "reply": "stdout",
          "command": ["other-ai", "exec", "--cd", "{folder}", "{prompt}"],
          "windows": [["09:30", "10:30"]]}
```

```json
"agent": {"enabled": true, "own_trades": true, "backend": "command", "auth": "api_key",
          "key_env": "OTHER_AI_API_KEY",
          "command": ["/path/to/other_ai_wrapper.sh", "{context_file}", "{decision_file}"]}
```

The prompt the agent gets is `prompts/trade_plan.md` (SIP) or `prompts/hold_trade_plan.md` (TAM / FAM), followed by
the context and decision file paths. With `claude_code`, the tools are limited to reading the day's agent folder and
writing the one decision file.

### Operating cost

Every agent run that reports a cost (Claude Code's `total_cost_usd`, in API-equivalent dollars even on a Max plan;
the `api` backend from its token counts and `price_usd_per_mtok`; a `command` CLI that prints `total_cost_usd` in
JSON) adds a line to the day's `costs.jsonl`. The nightly core scoreboard shows each AI core's cost and its P&L net
of it (today, 5 days, 20 days, all). The AI trader has to pay for itself: use `max_cost_usd_per_day` to limit it and
`kill_if_net_negative_days` to stop it when it does not.

### The kill switch

`cores/<core>/agent/KILL` (any text; its first line is logged as the reason) stops the core's agent at once: no more
agent runs, no new AI entries (SIP: no plan rows; TAM / FAM: each plan's buy-by ends at the kill file's time).
Positions already held keep their stops, targets and max hold. Remove the file to resume. With `agent.enabled`
false, an ai_trader core trades nothing new either: it never falls back to the model's list. To stop the whole core
(its trader too): `automate/osa_core.sh managers stop <name>`.

## 3. The decisions an ai_trader writes

### SIP: `trade_plan/1` (day trades)

```json
{"schema": "trade_plan/1", "day": "YYYY-MM-DD", "phase": "pre|regular|post", "side": "long",
 "entries": [{"ticker": "ABC", "buy": 12.34, "stop": 11.80, "target": 13.40, "reason": "..."}],
 "reason": "...", "context": "<the context file name>"}
```

- Up to 5 entries, with stop < buy < target. Tickers do not have to be on the list.
- The newest valid plan of the day replaces the earlier ones. A plan lasts all day, and a pre-market plan carries
  into the regular session.
- Each entry becomes a plan row (Model `ai_trader`, Entry_State `AI trade plan`, full size). The trader buys when
  the price reaches `buy`, then manages the stop and target.
- File: `cores/<core>/agent/<day>/trade_plan_<stamp>.json`.

### TAM / FAM: `hold_trade_plan/1` (swing and long holds)

```json
{"schema": "hold_trade_plan/1", "day": "YYYY-MM-DD", "model": "tam|fam", "side": "long",
 "entries": [{"ticker": "ABC", "entry_low": 90.1, "entry_high": 91.2, "stop": 84.9,
              "targets": [93.6, 97.5, 102.2], "entry_by": "YYYY-MM-DD", "max_hold": "YYYY-MM-DD",
              "reason": "..."}],
 "reason": "...", "context": "<the context file name>"}
```

- Up to 5 new plans, with 0 < stop < entry_low <= entry_high < the first target, rising targets (1 to 4), and today
  <= entry_by < max_hold.
- Every valid trade plan of the last 1100 days stays in the core's plan book until the trader closes it. Exits are
  at the stop, the last target, or max hold. The stop moves to break even after Sell 1, and each target sells an
  equal part of what is left.
- File: `cores/hold/<model>/<core>/agent/hold_<model>/<day>/trade_plan_<stamp>.json`.

## 4. The trading options

The trader sizes and limits whatever the agent asks for. Set these in the core's own files. The trader reads them
live, so no restart is needed.

### SIP: `cores/<core>/trading/trade_settings_paper.json` (virtual and paper)

| setting | what it does |
|---|---|
| `max_risk_per_trade` | dollars lost at the stop per trade (the sizing; 1% of the capital is the book rule) |
| `max_position_dollars` | the largest position |
| `max_open_positions` | positions at once |
| `goal_trades_per_day` | entries per day |
| `max_daily_loss` | a day's loss limit (pauses and kills act on the live trader only; virtual and paper play the day out) |
| `entry_end`, `extended_hours`, `pre_entry_end`, `post_entry_end` | when new entries may start |
| `confirm_entry` | buy on a confirmed break (a pullback high over VWAP, with volume) instead of a dip limit |
| `similar_setups` | the learning database gate: skip, halve, or boost by how similar setups ended |
| `cone_skip_p_t1` | skip when the forecast cone's odds of Sell 1 before the stop are below this |
| `leveraged_mode` | 3x ETFs: holdings breadth instead of a tight stop, plus a catastrophe stop |
| `regime_overlays` | smaller risk and fewer trades in a correction or bear market |

The live file (`trade_settings_live.json`) is separate. Never change it from an agent.

### TAM / FAM: `cores/hold/<model>/<core>/trading/hold_settings_<model>.json`

| setting | what it does |
|---|---|
| `virtual_cash` | the virtual account's start |
| `plan_dollars` | dollars per plan |
| `max_open_plans` | plans held or waiting at once |
| `max_exposure` | dollars in positions and working buys |
| `entry_at`, `cycle_until` | the daily window for entries |
| `min_price`, `buy_pad_pct` | the entry filters |
| `agent` | the agent block from section 2 |

## 5. Adding a new ai_trader core

### SIP

1. `automate/osa_core.sh init <name> --owner <owner>` (a virtual dev core, data_mode shadow).
2. Put `# SIP and trader on C++` into `cores/<name>/var/managers.cpp`.
3. Set the agent block in `cores/<name>/core.json` (section 2) with `"own_trades": true`.
4. Copy the production paper settings into `cores/<name>/trading/trade_settings_paper.json`, drop `goal_start`, and
   tune them (section 4).
5. Add the name to the `on:` line of `$OSAdata/etc/osa_ready/dev_cores`, the readiness lineup.
6. The SIP manager starts the core's managers within a minute. The core's SIP manager runs the trade plan every 10
   minutes inside `agent.windows`, so no crontab line is needed.
7. Check it: `automate/osa_core.sh show <name>`, `cpp/bin/osa_core keygate <name>` (must print ok), and the core's
   `logs/osa_sip_manager.log` ("is an ai_trader core").
8. For a test run outside the windows, use `OSA_AGENT_TEST_NOW=YYYY-MM-DDTHH:MM:SS automate/osa_core_agent.sh run
   --core <name> --point trade_plan`. It writes into that day's folder, so move the test plan aside afterwards.

### TAM / FAM (disabled by default)

1. `automate/osa_hold_core.sh init <tam|fam> <name>`.
2. In its `trading/hold_settings_<model>.json`, set
   `"agent": {"enabled": false, "own_trades": true, "backend": ..., "auth": ...}` and its money settings.
3. To turn it on: set `"enabled": true`, and set `trader_mode` to `virtual` in
   `$OSAetc/osa_hold_manager/<model>.json`. After each full model run, the hold manager runs a trade_plan for the
   core. You can add more times with `"agent_points": [["trade_plan", "09:40"]]`.

### Promotion and live

Compare the core on the nightly scoreboard first. `automate/osa_core.sh promote <name>` makes it the production
core, on its owner's word only. Live trading needs `agent.live_ok: true`, the owner's go-ahead, and the code's live
switch. An AI agent never turns these on by itself.

## 6. Rules for an AI agent that works on these files

- Change only the core you were asked to change. Never change `trade_settings_live.json`, the production core, or
  the registry's `production`.
- Never write or log an API key. Use `key_env` or a chmod 600 `key_file`.
- Keep the C++ (osa_prod) and Python (osa_public) versions the same. The parity tests are
  `automate/tests/run_osa_agent_core_tests.sh`, `run_osa_agent_runner_tests.sh`, `run_osa_core_tests.sh`, and
  `run_osa_hold_trader_tests.sh`.
- Run new jobs from the SIP, TAM, and FAM process managers, not from the crontab.
- Expect bull and bear traps. Protect the capital first: a stop under real support, a first target at least twice the
  risk away, and no chasing a stock that is already far extended.
