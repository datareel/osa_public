# OSA hold trader: TAM / FAM plans traded in virtual

The TAM swing plans and the FAM long hold plans (python/osa_hold, the plan books
`screeners/<model>/reports/<model>_plans.json`) traded by a trader of their own, on each hold core's own virtual
account. Brought back from the retired open_stock hold-cores branches (h2 virtual accounts and time in force, h3 the
hold trader, h5 the Claude_AI hold agent) and fitted to today's hold cores (`automate/osa_hold_core.sh`: main and
the dev cores under `$OSA_DEV_DATA/cores/hold/<model>/<core>`). osa_prod has the C++ twins (cpp/osa_hold/hold_trader.h,
cpp/bin/osa_hold_trader, cpp/bin/osa_hold_agent) proven against this Python on the same recorded inputs.

Everything starts off: the trader's mode is `off` until a core's settings or the hold manager's config name
`dry_run` or `virtual`; paper and live are refused for holds. With no trader configured the TAM / FAM runs write
exactly the files they wrote before (python/osa_tam/tests/test_hold_cores.py checks it byte for byte).

## Virtual accounts (h2)

Every TAM / FAM core trades its own virtual account (python/osa_sip/osa_sip/broker/virtual.py), never SIP's:

| | SIP (unchanged) | TAM | FAM |
|---|---|---|---|
| main (production) | trading/webull/virtual/account.json | trading/webull/virtual_tam/account.json | trading/webull/virtual_fam/account.json |
| dev core | cores/NAME/trading/webull/virtual/ | cores/hold/tam/NAME/trading/webull/virtual/ | cores/hold/fam/NAME/trading/webull/virtual/ |

(`virtual.hold_account_path`). A hold account file carries `"owner": {"model": ..., "core": ...}` and the broker
refuses to open it for any other owner, or for SIP (SIP's accounts have no owner key: their files are unchanged).
Starting cash: the hold settings' virtual_cash, $25,000 per model.

Time in force: an order's `time_in_force` is read, DAY by default (every SIP order: unchanged). GTC keeps an order
working across days (regular-session bars for a CORE order) until it fills, is cancelled, or is 90 days old
(GTC_DAYS). Anything else is refused at placement (INVALID_TIME_IN_FORCE). The hold trader itself places DAY orders
and re-places them each trading day; GTC is there for later, if the broker API takes it.

Multi-day fills: the walk over closed 5 minute bars resumes where the last sync stopped, so a sync after a weekend
replays the missed bars in order. A position carries over; a sale's cash settles the next weekday (T+1).

The watched stop: the hold trader decides a stop on closed bars and places a STOP_LOSS sell with `fill_from`, the
bar that crossed the stop (virtual only). It fills from that bar with STOP_LOSS's gap rule: a bar that opened under
the stop (an overnight gap) fills at the open less the slippage, else at the stop.

Tests: `cd python/osa_sip && python3 -m unittest tests.test_virtual_hold`; osa_prod's
automate/tests/run_osa_virtual_tests.sh (script synthetic_hold) compares the C++ broker with this one.

## The hold trader (h3)

`automate/osa_hold_trader.sh COMMAND --model tam|fam [--core NAME] [--mode off|dry_run|virtual]`
(python/osa_sip/osa_sip/broker/hold.py, entered through `osa_sip_trader.py hold`): a path of its own inside the SIP
trader package; the day-trade cycle, its flatten and its ledger code are untouched. Commands: cycle, stops (the light
stop watch), status, results, replay, kill / unkill (trading/KILL_hold_<model>; trading/KILL stops it too). The
wrapper loads no broker credentials (only the market data key for bars).

Cores: `--core main` (the default, or `$OSA_TAM_CORE` / `$OSA_FAM_CORE`) trades on the main data root; a dev core
made by `osa_hold_core.sh init MODEL CORE` trades on its own root `$OSA_DEV_DATA/cores/hold/MODEL/CORE`, reading its own
plan book (the dev core's runs write it there).

Files, per core and mode: trading/<api>/<mode>/hold_<model>/book.json (positions across days, sorted keys),
<day>.jsonl (the SIP trader's ledger format: placed / status / cancel / stop_level / ext_stop / plan_exit / reject /
risk_refusal / hold_adopt / hold_skip; every intent carries position_side long, model, plan_id, core), the virtual
account above. Settings: trading/hold_settings_<model>.json under the core's root (HoldSettings: virtual_cash 25000,
plan_dollars 2500, max_open_plans 10, max_exposure 25000, start_day, entry_at 09:35, cycle_until 15:50, fam_stop_at
15:50, min_price 1, buy_pad_pct / sell_pad_pct 1, virtual {VirtualModel knobs}); read on every pass.

Plans: only the model's main (top 10) book, never the watch lists; only plans issued from start_day (the book's
first day when unset). Plan to orders (all DAY, re-placed each trading day):

| Plan step | Order | When |
|---|---|---|
| Entry zone, until buy-by | limit buy at entry_high (at most the last + 1 %) for entry_weight of $2,500 | from 09:35 |
| Average down 1 and 2 | limit buys of each add's weight at its level | daily, until Sell 1 fills |
| Sell 1-3 | limit sells of each target's part of what is held then (re-placed when the shares change) | daily, after the entry fills |
| TAM stop | trader-watched: a closed 5 minute bar at or under the stop sells all (STOP_LOSS from that bar in virtual) | every stop watch pass |
| FAM stop | market sell if the last price is under the stop | Friday from 15:50 |
| Break-even after Sell 1 (TAM) | the watched stop moves to the average cost + 0.05 % | when the trader's Sell 1 fills |
| Model closed the plan (SELL warning, time stop, max hold) | market sell what is left (plan_exit) | next cycle |
| Buy-by passed, plan cancelled / expired | cancel the open buys | next cycle |

Client order ids: "ost" (TAM) / "osf" (FAM) + yymmdd + ticker + leg (e, a1, a2, x1t-x3t, x1s, xs; r<n> for a
re-placement). Buys only with settled cash net of working buys; at most 10 open plans and $25,000 exposure; a second
plan on a ticker already held is skipped. In mode off, status and results read the virtual book and write nothing.

Replay: `osa_hold_trader.sh replay --model tam --from 2026-10-26 [--to ...] [--out DIR] [--bars-file FILE]` reads the
plan book, takes the 5 minute bars from FILE or downloads them once (DIR/bars.json), runs the cycles (TAM every 15
min, FAM hourly, from 09:35) and the stop watch (TAM every 5 min) in a fresh virtual account under DIR, and writes
results.csv / .json and summary.txt.

The hold manager (python/osa_hold/osa_hold/manager.py, docs/automation/osa_hold_manager.md) runs the passes when its
config sets `trader_mode` (off by default; dry_run or virtual; paper and live refused): `trader_cycle` (TAM 09:40,
09:50 every 15 min to 15:50; FAM 09:40, 10:35 hourly to 15:35, 15:50) and `trader_stops` (TAM every 5 min
09:35-16:00; FAM 15:51), each for every core of its cores list, catch-up `trader_catch_up_min` 10, limit
`trader_timeout_sec` 300, none at or after an early close. With trader_mode off the manager's schedule, state and
history are exactly as before.

Tests: `cd python/osa_sip && python3 -m unittest tests.test_hold_trader`; `cd python/osa_hold && python3 -m unittest
tests.test_manager`; `cd python/osa_tam && python3 -m unittest tests.test_hold_cores` (the TAM / FAM files byte for
byte with and without the trader).

## Claude_AI hold cores (h5)

A Claude_AI hold core is a dev hold core (`osa_hold_core.sh init tam claude_ai`) whose hold settings turn the agent
on: `$OSA_DEV_DATA/cores/hold/<model>/<core>/trading/hold_settings_<model>.json` `"agent": {"enabled": true, "backend":
"claude_code", "model": "...", "deadlines": {...}, "timeout_sec": 300}`. Never main: the agent runs only on a dev
core, and the trader reads its decisions only there, in dry_run or virtual, beside main for comparison by replay
before any promotion. The model name lives in that settings file only.

python/osa_sip/osa_sip/cores/hold_agent.py: the agent reviews the model's work at fixed points and writes a decision
file under the core's agent/hold_<model>/<day>/ (context_<point>_<stamp>.json, <point>_<key>.json, decisions.jsonl).
Prompts: python/osa_sip/osa_sip/cores/prompts/hold_<point>.md.

| Point | May decide |
|---|---|
| pick_review | keep or drop each new plan (dropped: never adopted) |
| entry_review | hold back today's entry / average-down, size factor 0.1-1.0 |
| warning_review | sell now, trim half now, or none |
| plan_adjust | raise the stop, lower a Sell target, shorten max hold |
| nightly_tune | settings proposals, logged only |

Tighten only: a size over 1.0 is clamped, a lower stop, a higher target or a later max hold is ignored (noted in
decisions.jsonl); a stock not on the plans is ignored; a pick review cannot add a stock. A missing, late (past the
point's deadline after its context), stale (a warning review over 2 h old) or invalid decision falls back to no
change. Every schema carries "side": "long" and the model. Backends: the SIP agent's (cores/agent_runner.py):
claude_code by default (headless, tools limited to the day's folder and the one decision file); api built and tested
with a fake client, off unless the agent config names it (the key only from ANTHROPIC_API_KEY, the
encrypted secrets store; a plaintext key file is refused).

`osa_hold_trader.sh agent --model tam --core claude_ai --point entry_review` runs one point by hand. The hold manager
runs them at `agent_points` (`[["entry_review", "09:15"], ["plan_adjust", "16:15"], ["pick_review", "20:45"]]`, default
none) for its dev cores while trader_mode is set.

The blank slate (osa_prod 8147350): with `etc/agent_blank_slate.on` or the hold settings' agent `"blank_slate": true`
the trade_plan point uses `prompts/hold_trade_plan_blank.md`, sees the class cone and its own settings and playbook,
and an applied plan writes its playbook, tunes its own hold settings (same type, backed up, never live) and leaves
screener suggestions. sip_free (osa_prod 5bc1580): the agent's `"sip_free": true` (implies the blank slate) leaves the
model's judgment out: plans keep only the ticker and last price, no cone, and `universe` lists the class's stocks as
raw facts in ticker order (`hold_agent.hold_universe`: the model's bars, the watched stocks' daily bars and the
screener table's market columns, osa_prod 6ad9e50).

Tests: `cd python/osa_sip && python3 -m unittest tests.test_hold_agent` (canned decisions and mocked backends, never a
model call).

## Manual tickets (the owner's own trades on a dev core)

`automate/osa_hold_manual.py buy|sell|cancel|list|status MODEL CORE ...` (and `quote TICKER`) writes the owner's
tickets to `<core root>/trading/hold_manual_<model>.json`: the model book's plan shape with `"manual": true` and a
fixed share count. A dev core's hold trader reads them beside its plans (`HoldPaths.manual`): a ticket is adopted
without the `max_open_plans` limit, buys its own shares at its limit (a DAY order each day until it fills or its
buy-by date), no stop and no target is buy and hold, and a manual sell closes the ticket (SOLD) so the trader sells
everything on its next pass. Main never reads manual tickets. The window: `automate/osa_hold_manual_gui.sh` (Tk,
launcher tile HM.py; osa_prod's is the C++ `osa_hold_manual_trade`). Tests: `python3 -m unittest tests.test_hold_manual
tests.test_hold_manual_gui`.

## On the website (h6)

Each hold trader pass (cycle, stops, status, results) writes proc/admin/osa_hold_trader/<model>_<core>_<mode>.json
under the MAIN root (broker/hold.py write_status): the account (start cash, settled, unsettled, open value, equity,
realized), the positions, the fills of the last 30 days and the results by plan (the trader's own beside the plan
book's), with the core's owner (the hold setting "owner"). No keys, news or paths. The hold manager runs
`automate/osa_admin_upload.sh osa_hold_trader` after a trader pass, at most every upload_min (15) minutes (0, or
OSA_UPLOAD=0: never); it lands off the web root with the rest of proc/admin. The website's pages are the websites
repo's part.

## The managers, the update and the process checker

The hold manager (docs/automation/osa_hold_manager.md) puts SIP first: no heavy run (full, follow, cycle, agent) starts
inside `yield_windows` (09:25-09:40, 15:55-16:05) and, with `sip_lock_wait`, a full run waits while SIP's run lock
(screeners/sip/.osa_sip.lock) is held; a waiting slot still runs inside its catch-up window. The light jobs (the stop
watch, the uploads) run beside a heavy one; a cycle waits for a running stop watch and the stop watch for a running
cycle. A Claude_AI dev hold core gets a pick_review after each of its full runs and a warning_review after a follow
run that leaves a warning on a plan its trader holds.

automate/osa_update.sh drains, stops and restarts the two hold managers like the other managers
(automate/tests/run_osa_update_hold_tests.sh). The process checker (proc_check.py check_hold_managers) adds, for each
model with a crontab `ensure` line: the manager running, each core's full runs on time, follow runs and hold trader
cycles due vs run, the stop watch passes, the agent points and the website uploads.
