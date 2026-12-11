# OSA SIP cores (phases 1-3: the core layer, dev cores, the virtual broker, shadow mode and replay compare)

A **core** is a named SIP model: its stage code, its settings, its own data folder and its own regression.
Today's model is the core **public**. One core in the registry holds the **production** role: it runs on
today's paths (the main `$OSA_DATA`) and only it can trade live. Every other core is a **dev** core with its own
data root, `$OSA_DEV_DATA/cores/<name>/`.

DEV (12/04/2026): osa_public is the development repo, and the main root's `cores/` folder (`~/osa_data/cores`) is
production's: osa_prod runs its own cores there. So osa_public keeps its registry, manifests, promotion requests and
every dev core under DEV's data root, `$OSA_DEV_DATA` (`~/osa_public_data`), and never writes under the main root:
every write of the registry, the promotions, the agent and the hold cores is checked with `python/osa_devdb.py`
`check_dev_write` (`DevWriteRefused`). The dev cores still read production's data, the main root
(`OSA_CORE_MAIN_DATA` once a core is activated): bars, screeners, news and lists. The production core's agent files
go to `$OSA_DEV_DATA/agent/`, and a promotion carries the settings into `$OSA_DEV_DATA/trading/` and
`$OSA_DEV_DATA/var/osa_core_engine/main/` (DEV's own main files, read before production's). The cores DEV made in the
main root before 12/04 are copied over only by hand, with `automate/osa_dev_core_migrate.sh` (a dry run by default,
`--run` copies; the source is never changed).

Design: OSA SIP cores design doc (personal, 2026-10-30). Code: `python/osa_sip/osa_sip/cores/`.

## Nothing changes without a core

No `$OSA_DEV_DATA/cores/registry.json` means one core, `public`, production, on today's paths. Without `--core`
(or with the production core) no script changes its environment or paths: the wrappers do not even start
Python to resolve it. A registry file that names an unknown production core stops the scripts rather than
guess which core trades.

## Files

    $OSA_DEV_DATA/cores/registry.json      {"version": 1, "production": "public",
                                            "cores": {"public": {}, "personal": {"owner": "personal"}}}
    $OSA_DEV_DATA/cores/<name>/core.json   the manifest (every key optional)
    $OSA_DEV_DATA/cores/<name>/            a dev core's root: screeners/sip, trading/<api>/<mode>, var/, agent/, logs/

Manifest keys (defaults for a dev core; production defaults to run_mode paper, data_mode independent):

| key | default | meaning |
|---|---|---|
| name | the folder | must match the folder |
| owner | "" | login user; dev cores show only on their owner's login (later phase) |
| base | public | the core it starts from (only public in phase 1) |
| version | 1 | |
| role | dev | informational: the registry's `production` decides |
| run_mode | virtual | live, paper, virtual, replay; a dev core can never ask for live |
| data_mode | shadow | shadow (production's inputs) or independent (its own screener) |
| node | "" | the machine it runs on |
| broker_profiles | ["webull"] | broker APIs it has trading profiles for |
| broker_accounts | {} | the core's OWN broker accounts (run_mode paper): {api: {"account_id": ..., "env": {STANDARD: CORE_VAR}}}; for alpaca without env the core's own EPDB pair (record `alpaca/paper/<core>` = OSA_CORE_&lt;NAME&gt;_ALPACA_PAPER_KEY_ID / _SECRET) |
| paper_api | "" | the broker API it trades paper through ('' = its trading profile's `api`); `alpaca` = its own Alpaca PAPER account (needs broker_accounts.alpaca) |
| live_api | "" | production only (a dev core is never live) |
| sip_settings | [] | analyzer options put before the run's own, e.g. ["--candidates", "30"] |
| lists | {} | list sizes: daytrade_top (the long lists, the analyzer's --daytrade-top), short_top (the short lists, once built) |
| weights | {} | scoring weights (phase 5) |
| stages | {} | per stage options: screener, indicators, sip_score, daytrade, lists, intraday, regression, trading, risk |
| hotstart | {"enabled": true, "direct": true} | its own daily hot list; entries go straight in |

## Selecting a core

`--core NAME` or `OSA_CORE=NAME` on: `osa_sip_analyzer.py` (runs, `--validate`, `--confidence`,
`--session-scores`), `osa_sip_trader.py`, `osa_sip_manager.py`, `osa_sip_trader_manager.py`,
`osa_sip_regression_manager.py`, `osa_sip_regression.py`, and their wrappers `osa_sip_screener.sh`
(`run_osa_sip_model.sh`), `osa_sip_manager.sh`, `osa_trader.sh`, `osa_trader_manager.sh`,
`osa_sip_regression.sh`, `osa_sip_regression_manager.sh`, `osa_sip_validate.sh`, `osa_sip_session_scores.sh`.

A dev core is activated by pointing the OSA environment at its root (`OSA_DATA`, `OSAdata`, `OSAvar`,
`OSAlogs`, `OSAscreeners`, `OSAall_stocks`, `OSAproc`, `OSAetc`, `OSAprofiles`, the SIP and trader manager
state folders) and `OSA_UPLOAD=0` (a dev core never uploads to the public website). Every child process of a
dev core's manager inherits it; `OSA_CORE_MAIN_DATA` keeps the main root so a child resolves the same core.
The wrappers do it through `automate/osa_core_env.sh`, the Python programs through `registry.activate`.

## Gates

* **Live**: on top of the broker's live switch (`on`, docs/safeguards.md) and the DRCM node gate, `check_mode` refuses live
  unless the selected core is the registry's production core and the trader's data root is the main root.
* **Broker accounts**: a dev core never reaches a broker account, not even read-only (`check`, `status`):
  live never; paper only when its manifest says `run_mode: paper` (a sandbox account of its own; personal
  2026-10-30: the Webull paper account stays with production). `dry_run`, `report` and `unkill` run.
  The virtual broker for dev cores is phase 2.

## osa_core.sh

    osa_core.sh list
    osa_core.sh show [NAME] [--json]
    osa_core.sh env --core NAME
    osa_core.sh init NAME [--owner USER] [--run-mode virtual|paper|replay] [--data-mode shadow|independent]
    osa_core.sh managers start|stop|status|ensure NAME [--mode virtual]
    osa_core.sh promote NAME --when now|weekend|"YYYY-MM-DD HH:MM" [--dry-run] [--force] [--skip-cpp-check] [--note TEXT]
    osa_core.sh promotions | promote-cancel [NAME] | promote-due
    osa_core.sh registry-switch NAME [--force] [--note TEXT]
    osa_core.sh paper-files [--include-off] | gate live|paper

`init` adds a dev core to the registry (making registry.json if there is none) and lays out cores/<name>/:
core.json from Public's defaults, screeners/sip, trading/<api>/virtual, var/, logs/, hotstart/, and a copy of
production's trade_settings_paper.json as its trading profile (virtual reads the paper profile).

`managers` runs a dev core's own SIP manager and trader manager, their state and locks under cores/<name>/var.
The production core's managers keep them running (design rule 2026-10-30: "this should all run from the SIP process
manager"): every 60 s the production SIP manager starts each dev core's SIP manager that is not running, and
the production paper trader manager (after the node gate) each dev core's virtual trader manager. No crontab
lines; they run only where production's managers run, so never on the backup standby. `managers stop NAME` by hand
keeps a core stopped (cores/<name>/var/managers.off) until `start` or `ensure`. osa_update.sh stops every dev
core's managers first (`managers stop --all --update`) and production's managers start them again.
The SIP manager starts only for a data_mode independent core (shadow runs are phase 3). A dev core's SIP
manager gives way to production: no run while production's run lock is held, nor from core_yield_before_min
(10) minutes before to core_yield_after_min (5) after production's 9:30 and 16:00 anchor runs; it only ever
follows and stops runs of its own core (its own run lock). No crontab lines are installed for dev cores.

`promote NAME --when now|weekend|"YYYY-MM-DD HH:MM"` makes NAME the production core with its settings, as osa_prod's
`osa_core promote` (python/osa_sip/osa_sip/cores/promote.py, the twin of cpp/osa_cores/promote.h): it stops the
candidate's own SIP and virtual trader managers (production's keep running, nothing restarts), carries the paper
trade settings, the core engine params and core.json over (every replaced file kept as `.bak_<stamp>`; the old
production keeps its own settings in cores/<old>/ and becomes a virtual shadow dev core on this node), then switches
the registry. Production must be flat today (no shares held, no working orders in the main root's ledgers) unless
`--force`, and no promotion runs in the no-switch windows 03:50-04:15, 09:25-09:35, 15:50-16:05 and 19:45-20:05.
`--when weekend` is the coming Friday 20:05 (now on a weekend); a later time is a request in cores/promotions.json
that `promote-due` (cron, every minute) carries out; a due request that cannot run yet waits up to 60 minutes,
then fails. `promotions` lists the requests, `promote-cancel [NAME]` drops a pending one. `--dry-run` checks only.
DEV only: a core whose runs C++ will publish must pass runner.promote_check when the request is made
(`--skip-cpp-check` skips it).

`registry-switch NAME` is the registry alone (the old promote): only after 20:00 or before 04:00 US Eastern on a
weekday, or on the weekend, and only with no open positions or working orders in today's trader ledgers of the main
root; `--force` overrides both (personal: "an override to switch model cores at any time"). It moves no data.

## Input snapshots and shadow mode (phase 3)

Every production SIP run records what it fetched (python/osa_sip/osa_sip/snapshot.py): the screened universe,
the gainers screen, every daily and 5 minute bar history, the ticker info, news, analyst grades and calendar it
read, the errors it got, its time and its settings. The recording is a pass-through wrapper: the run's outputs
are unchanged (tests/test_snapshot.py). At the end of the run it writes
screeners/sip/reports/archive/inputs/<stamp>/ (snapshot.pkl.gz, manifest.json, READY last; kept 7 days; not
uploaded). OSA_SNAPSHOTS=off records nothing.

A dev core with data_mode shadow (the default) runs no screener: its SIP manager watches production's
snapshots and starts one run on each new one (`osa_sip_analyzer.py --snapshot DIR`), so the core's own stages
(scoring, lists, timing, its own regression) run on exactly production's inputs with no Finviz, Yahoo or Webull
calls. It skips older snapshots it missed, and waits only while production's run holds its run lock. Its
quote fallback reads production's Finviz quote ticks (a read-only link). data_mode independent keeps its own
screener on the cadence (for screener changes). The core's virtual trader still reads its bars through the
trader's own 5 minute loader.

## Replay compare (phase 3)

    osa_core.sh replay --core NAME --from YYYY-MM-DD [--to YYYY-MM-DD] [--jobs N]

For each weekday, in a scratch folder (cores/<name>/proc/compare/work/<day>/): production's archived lists
against the core's (re-run on production's input snapshots of the day, at production's write times; days
before snapshots existed replay the trader only, on production's lists), both through broker/replay with their
own trade settings on the same 5 minute bars (fetched once per symbol and day, cached in
cores/<name>/proc/compare/bars/), with the same empty ledger history. Per day and in total: picks, overlap,
trades, wins, net and the difference (side long). Written to cores/<name>/proc/compare/compare_<from>_<to>.csv
and .html. Days replay in parallel: --jobs N worker processes (default min(4, cpus - 1), --jobs 1 = one at a
time), each at nice 10 so the production runs keep the CPU; rows always come out in day order, a failed day is
a "failed: ..." row and never stops the others.

## Virtual mode

`--mode virtual` trades a local simulated account (broker/virtual.py), the default for dev cores; production
may use it for testing, its paper and live behavior is unchanged. The account is
trading/<api>/virtual/account.json (starting cash virtual_cash), the ledger trading/<api>/virtual/<day>.jsonl in
the trader's usual format, plus `virtual_miss` lines saying why an order did not fill. It reads the trader's own
5 minute bars (loaded once per symbol per run). The fill model and every knob (virtual_* trade settings, the
SIP Trader Settings "Virtual" group) are described at the top of broker/virtual.py: fills only on closed bars
after placement, stops first, trade-through and seeded touch fills, volume participation and partial fills,
the largest order as a share of ADV, fast markets and gaps, halts and reopens, thin bars and wide spreads, the
open and close bars, extended-hours liquidity and slippage, half the spread plus slippage on marketable orders,
and for shorts (SHORT sales, buy-to-cover exits, a margin flag, 150% margin, a borrow fee per night, the short
sale rule and a hard-to-borrow list). The trader's short strategy is a separate branch.

Yahoo's pre-market and after-hours bars carry no volume, so there the volume is treated as unknown (no halt or
low-volume miss) and the capacity comes from the median regular-session bar.

## The Claude_AI core (branch sip-cores-ai)

A core whose core.json has `"agent": {"enabled": true, "backend": "claude_code" | "api", "model": "...",
"deadlines": {...}, "max_age_min": 30, "timeout_sec": 300}` gets its decisions from an AI agent
(python/osa_sip/osa_sip/cores/agent.py, agent_runner.py, prompts/). The model name is set there only.

Decision points, each a JSON file under cores/<name>/agent/<day>/ with a schema and "side": "long":
session_plan (per session: trade or not, at most N entries), pick_review (keep / drop picks of the list),
sizing (a factor 0.1-1.0 per ticker), exits (everything at Target 1), nightly_tune (proposals for the owner,
never applied). Each is checked against the trade limits and clamped; a missing, late (past its deadline after
its context) or stale decision falls back to Public's (no change); every outcome goes to decisions.jsonl. The
trader merges them with the owner's controls, the most careful winning, and logs `agent_controls` lines.

Who runs the agent (no crontab): the core's own SIP manager runs session_plan before each session (04:00, 09:20,
15:58), pick_review after each shadow run and nightly_tune at 20:15; its virtual trader manager runs sizing on
each new list and exits every 15 minutes while something is held. Each run is
`automate/osa_core_agent.sh run --core NAME --point P`: the claude_code backend runs headless `claude -p` in the
day's agent folder with its tools limited to reading that folder and writing the decision file (no MCP, no
Bash, no web); the api backend uses the Anthropic SDK with the key only from ANTHROPIC_API_KEY (the encrypted secrets store,
drsecrets.sh anthropic; a plaintext key file is refused). Nothing calls the agent while agent.enabled is false (the default).

## Short selling (branch sip-cores-shorts)

- Short list (python/osa_sip/osa_sip/shorts.py): --short-top N / core.json lists.short_top (0 = none, the default:
  long outputs unchanged). Mirrored levels (entry at the usual pop, cover stop above, cover targets at the usual
  dips), a short score with squeeze and bullish-trend penalties. Files sip_daytrade_short_top10[_<phase>].csv, every
  row Side short. List sizes by core: all long 10/0, all short 0/10, both sides 5/5.
- Short trader (broker/short_trader.py): trade setting allow_short (default false), only on a MARGIN account (a cash
  account is long only), live with the pattern day trader rule under $25,000 (3 day trades in 5 business days),
  the long trader's kill switch. SHORT limit entries, buy-to-cover OCO exits (regular) or a watched stop (extended
  hours), covers at the flatten. Its own ledger trading/<api>/<mode>/<day>_short.jsonl, every line side short.
- Short validation (short_validate.py): sip_validation_<day>_short.csv, learning_short.jsonl and
  sip_confidence_short.json, apart from the long side's.
- Not yet: live on a margin account (the long trader still requires a cash account live, and the day trade rule
  would have to gate the long side too), session scores and regression corrections by side, short cards on the
  website, fast passes for shorts (they are managed every 5 minute cycle).

## Trading plan rules (branch sip-cores-personal-plan)

the owner's Trading_Plan (2026-10-30) as SIP trader options, in `python/osa_sip/osa_sip/broker/plan_rules.py`, set in a
core's trade settings file (`cores/<name>/trading/trade_settings_paper.json`, which virtual mode also reads). Every
option is off by default, so Public and production trade exactly as before (10/28 and 10/29 replays byte-identical).

| Setting | Off | The plan (personal core) |
|---|---|---|
| position_pct_of_capital | 0 | 2: a position costs at most 2% of the day's capital (settled cash at the first cycle); max_risk_per_trade stays the stop cap |
| position_lot | 0 | 1000: positions of 1,000 shares or more round down to whole lots |
| add_enabled | true | false: one buy at Buy_Start, no add or flush buys (no averaging down) |
| entry_gate | false | true: at / under VWAP or at most entry_vwap_max_over_pct (1%) over it, RSI 14 under entry_rsi_max (70) and falling, in an uptrend a red candle first (entry_red_candle) |
| pressure_exits | false | true: nothing sold under target_min_pct (3%) but the stop, or back to cost once it got there; from 3% sell when buyer pressure fades; over target_max_pct (7%) also a trailing stop trail_pct (2%) under the high. The resting target is a cap at pressure_cap_pct (25%) |
| post_news_only | false | true: after-hours buys only for picks with news (earnings or a catalyst); post_entry_end 18:30 |
| pre_blackout_start / _end | 07:00 / 07:00 | 06:55 / 07:15: no new pre-market buys in the 7:00 swings |
| max_trades_per_day / max_tickers_scope | 0 / day | 3 tickers bought (filled, fully or partly) per session; a buy cancelled unfilled does not count. With max_open_positions 3, goal_trades_per_day 3 and goal_stop_on_day_target true |

Runner mode (personal, 2026-10-30: "chase massive gains from the runners in each session"; `broker/runner.py`,
all off by default): `runner_mode` trades each session's biggest % gainers with real volume (the session's
`sip_movers_<phase>.csv` gainers list and its session list, ranked by the session gain on the bars, at least
`runner_min_gain_pct` 10%; regular session at least `runner_min_bar_volume` 50K shares a 5 minute bar, outside
9:30-16:00 the list's volume or a gainers-screen pick), bought on the first pullback after a spike: a red bar after a
green bar of `runner_spike_pct` 3%+, its low holding the 9 EMA or the breakout level, volume at least the session
average, RSI under `runner_rsi_max` 80 and falling, at least `runner_no_chase_pct` 3% under the session high. One
buy (no adds), the stop `runner_stop_buffer_pct` under the pullback low / 9 EMA. Exits for runners: the stop, back to
cost once +3% was reached, a trailing stop from `trail_from_pct` 3% (`trail_pct` 2% under the high, `trail_wide_pct`
3% from `trail_wide_from_pct` 10%), and the buyer pressure fade only from `fade_from_pct` 7%. With `resting_breakeven_pct` / `resting_trail_from_pct` the stop itself moves: to cost once the high reached +3%, then trailing the high from +5% - the resting stop order at Webull in the regular session (re-placed each pass, so it triggers between the trader's passes), watched every 30 s outside it. `runner_min_gain_pre_pct` / `_regular_pct` / `_post_pct` give each session its own minimum gain. The movers lists are
not archived, so a trader replay sees only the session lists.

Buyer pressure is a proxy from the 5 minute bars (the plan reads level 2 and the tape): up-bar vs down-bar volume,
the volume trend, where the last bar closed in its range, and the VWAP slope; two or more reads on the sellers' side
is a fade. Yahoo's extended-hours bars have no volume, so outside 9:30-16:00 only the price reads count. Webull's
level 2 data (a paid OpenAPI subscription) could replace the proxy later; it is not built. Not automated: level 2
and tape reading, and the plan's tax-loss timing.

## Not in phases 1 and 2

The SIP run and the trader still call today's functions directly (Public is a pass-through the later phases
route through); no hot start lists, wizard or crontab lines for dev cores; the trader's short strategy is on its own branch; `osa_sip_quote_poller.sh` and `osa_sip_process_check.sh` take no `--core`.

## The GUIs (2026-10-30)

Every OSA window follows the cores. The C++ windows (osa_trader_flow, osa_trades, osa_manual_trade,
osa_regression, osa_confidence, osa_validation) have a **Core** picker (the registry's cores, production
first, each with its role and run mode) and `--core=NAME`; a dev core shows its own root, opens on its run
mode (virtual, now in every mode list), and the controls and buttons pass `--core`. Trader Flow, Trades,
Confidence and Validation also have a **Long / Short** picker for the short side's files. The Python settings
windows have a Core bar (picking a core reopens the window on its settings) and `--core`;
`osa_sip_manual_trade.py` and the Tk manual trade window take `--core` (a dev core's tickets are in its root).

## A dev core's own Alpaca paper account

design rule 2026-11-04: each dev core may trade its own Alpaca PAPER account (production stays on Webull).

1. Open an Alpaca paper account for the core; in the EPDB GUI add a record titled `alpaca/paper/<core>` with the
   API Key ID in Username and the Secret Key in Password (docs/automation/osa_keys.md, group alpaca-paper).
2. In `cores/<core>/core.json`: `"run_mode": "paper", "paper_api": "alpaca",
   "broker_accounts": {"alpaca": {"account_id": "<the paper account number, PA...>"}}`.
3. `osa_trader.sh --core <core> check --mode paper` shows the account (the trader refuses an account other than
   the declared one).

The trader wrapper loads the group for a dev core only; `osa_keys.sh` keeps only the core's own pair,
`registry.broker_env` maps it to ALPACA_PAPER_KEY_ID / _SECRET and scrubs every other broker variable. The Alpaca
API (`broker/apis/alpaca.py`) is paper only (the host is fixed to paper-api.alpaca.markets; live raises). Outside
9:30-16:00 it takes limit day orders with extended_hours (the trader watches the stop); OCO exit pairs are one
Alpaca order_class=oco order in regular hours; no brackets; the overnight session is refused.
