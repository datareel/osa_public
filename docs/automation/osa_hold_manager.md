# OSA TAM / FAM process manager, schedule, cores and params

The Python development version of osa_prod's TAM / FAM scheduling (`cpp/osa_managers/hold_manager.cpp`,
`automate/osa_hold_manager.sh`, `automate/osa_hold_core.sh`, `cpp/osa_hold/hold_params.h`). Same config, schedule,
rules, files and commands; the runs are DEV's Python models through `automate/run_osa_tam_model.sh` and
`automate/run_osa_fam_model.sh`.

NOTICE: Rules based estimate from public market data. It is not financial advice.

## The manager

`automate/osa_hold_manager.sh --model tam|fam COMMAND` runs `python/osa_hold/osa_hold/manager.py` (built on the SIP
manager's supervisor, heartbeat, control files, node gate and `ensure` backstop, as the SIP trader and regression
managers are).

| command | what it does |
|---|---|
| `ensure` | the cron process check: start it if it is not running, restart it if its heartbeat is older than `hang_sec` |
| `start [--foreground]`, `stop [--wait S]` | start (background, with its supervisor) / stop (a running run finishes first) |
| `status [--json]`, `config`, `schedule`, `history [-n N]` | what it does now, the config in effect, today's slots, the last runs |
| `run [--core NAME]`, `follow [--core NAME]` | a full / follow run now (first in line) |
| `pause`, `resume`, `drain`, `reload` | start no runs / again / until restarted; re-read the config (it is also re-read when it changes) |

Config: DEV's own `$OSA_DEV_DATA/etc/osa_hold_manager/<model>.json` (`OSA_HOLD_MANAGER_CONFIG` overrides; osa_public,
12/04/2026: production's `$OSAetc/osa_hold_manager/<model>.json` is never read, its cores are production's). No DEV
list, or `"cores": []`, means DEV has no hold cores: `start` / `ensure` print one line (`no DEV hold cores for tam:
osa_hold_core.sh init tam NAME to make one`) and exit 0; a running manager logs it once and runs nothing. The main
core's params are DEV's `$OSA_DEV_DATA/var/osa_hold/<model>/main/params.json` when DEV has them, else production's
(read only). Any of:

| name | tam | fam |
|---|---|---|
| `full` | `["03:00", "20:30"]` | `["21:30"]` |
| `follow` | `10:35 11:35 12:35 13:35 14:35 15:35` | `10:50 11:50 12:50 13:50 14:50 15:50` |
| `after_close_follow` | `["16:10"]` | `["16:20"]` |
| `cores` | `["main"]` (dev cores added by `osa_hold_core.sh init`) | same |
| `days` | `[0, 1, 2, 3, 4]` (Monday to Friday) | same |
| `full_catch_up_min`, `follow_catch_up_min` | 180, 30 (a slot found later is skipped, logged) | same |
| `full_timeout_sec`, `follow_timeout_sec` | 5400, 900 (SIGTERM to the run's process group, SIGKILL 15 s later) | same |
| `gate`, `gate_timeout_sec`, `gate_check_sec` | `auto` (`automate/drtrade_node_gate.sh` when it exists), 25, 60; a refusal or no answer starts nothing | same |
| `hang_sec`, `supervisor_grace_sec` | 180, 60 | same |
| `early_closes` | `{}` (`{"YYYY-MM-DD": "13:00"}` over the built-in list and the SIP manager's) | same |
| `trader_mode` | `off` (the hold trader, docs/automation/osa_hold_trader.md: `dry_run` or `virtual` add its passes; paper and live refused) | same |
| `trader_cycle` | `09:40`, `09:50` and every 15 min to `15:50` | `09:40`, `10:35` hourly to `15:35`, `15:50` |
| `trader_stops` | every 5 min `09:35`-`16:00` | `15:51` (the Friday weekly-close check) |
| `trader_catch_up_min`, `trader_timeout_sec` | 10, 300 | same |
| `trader_main` | `true` (`false`: main gets no cycle / stops pass while the dev cores, e.g. the AI hold cores, trade) | same |
| `agent_points` | `[]` (`[[point, "HH:MM"], ...]`: a Claude_AI dev hold core's decision points, `osa_hold_trader.sh agent`, dev cores only, while trader_mode is set) | same |
| `yield_windows`, `sip_lock_wait` | `[["09:25", "09:40"], ["15:55", "16:05"]]` (no heavy run starts inside: SIP's open and close), `true` (a full run waits for SIP's run lock) | same |
| `upload_min`, `upload_timeout_sec` | 15, 300 (`osa_admin_upload.sh osa_hold_trader` after a trader pass; 0: never) | same |

An unknown name, a time that is not HH:MM, a bad core name or a wrong type refuses the file (the last good config
stays on a reload).

Rules, each slot once a day per core, one run at a time:

- A market holiday is no run day: the NYSE rules of `python/osa_hold/osa_hold/market_days.py` (with
  `OSA_MARKET_CLOSED` extra days) and the SIP manager config's `holidays` list. (osa_prod 958a428 checks only the
  SIP manager's list; DEV checks both, as the parity table asked for osa_prod too.)
- An early close day (`python/osa_sip/osa_sip/market_calendar.py`: the built-in list, the SIP manager's
  `early_closes`, this config's): no follow run starts at or after the close. The after-close follow moves with the
  close (16:10 -> 13:10, 16:20 -> 13:20 on a 13:00 close), which puts it at or after the close too, so it does not
  run either (osa_prod 958a428 does the same: its `due()` skips every follow slot from the close on; if the moved
  follow is meant to run, both repos need the same change).
- A restart reads today's runs back from `history.jsonl`, so nothing runs twice.

Files (DEV's, 12/04/2026): `$OSA_DEV_DATA/var/osa_hold_manager/<model>/` (`state.json`, `history.jsonl`, heartbeat,
`control/`), logs `$OSA_DEV_DATA/logs/osa_hold_manager_<model>.log` and `osa_hold_mgr_<model>_<date>.log` (each run's
output), its settings change record `$OSA_DEV_DATA/var/hot_reload`; never the main root's `$OSAvar` / `$OSAlogs`
(production's). A command that writes (start, ensure, stop, run, pause, ...) refuses a `--dir` outside
`$OSA_DEV_DATA` with one `ERROR -` line (exit 1); `status`, `config`, `schedule` and `history` only read. The readers
follow: `osa_premarket_ready.sh` checks 2 / 18, `osa_trade_status` (without `--data`) and `osa_proc_check`.
After each ok full or follow run of the main core the manager starts `automate/osa_class_cone.sh <model>` (the class
forecast cone, `python/osa_forecast_classes/hold_cone.py`, osa_prod's twin), one at a time and never waited for; its
output is `$OSA_DEV_DATA/logs/osa_class_cone_<model>_<date>.log` and its files are DEV's
(`$OSA_DEV_DATA/var/osa_forecast/<model>_model.json`, `$OSA_DEV_DATA/var/internal/screeners/<model>/reports/forecast/`).

Cron (the manager):

```
@reboot   ~/git/osa_public/automate/osa_hold_manager.sh --model tam ensure &> /dev/null
* * * * * ~/git/osa_public/automate/osa_hold_manager.sh --model tam ensure &> /dev/null
@reboot   ~/git/osa_public/automate/osa_hold_manager.sh --model fam ensure &> /dev/null
* * * * * ~/git/osa_public/automate/osa_hold_manager.sh --model fam ensure &> /dev/null
```

## The cron equivalents (the fallback, kept commented)

Plain cron has no catch-up, no time limit, no hang kill and no node gate. The holiday and early-close rules go on
the lines through `automate/osa_early_close.sh` (`normal` exits 0 on a 16:00 day, `early` on an early close day) and
`python/osa_hold/osa_hold/market_days.py` (a trading day check):

```
TD='python3 -c "import sys; sys.path.insert(0, \"$HOME/git/osa_public/python/osa_hold\"); from osa_hold.market_days import is_trading_day; import datetime; sys.exit(0 if is_trading_day(datetime.date.today()) else 1)"'
# TAM
0 3 * * mon-fri     eval $TD && ~/git/osa_public/automate/run_osa_tam_model.sh
30 20 * * mon-fri   eval $TD && ~/git/osa_public/automate/run_osa_tam_model.sh
35 10-12 * * mon-fri eval $TD && ~/git/osa_public/automate/run_osa_tam_model.sh --follow
35 13-15 * * mon-fri eval $TD && ~/git/osa_public/automate/osa_early_close.sh normal && ~/git/osa_public/automate/run_osa_tam_model.sh --follow
10 16 * * mon-fri   eval $TD && ~/git/osa_public/automate/osa_early_close.sh normal && ~/git/osa_public/automate/run_osa_tam_model.sh --follow
# FAM
30 21 * * mon-fri   eval $TD && ~/git/osa_public/automate/run_osa_fam_model.sh
50 10-12 * * mon-fri eval $TD && ~/git/osa_public/automate/run_osa_fam_model.sh --follow
50 13-15 * * mon-fri eval $TD && ~/git/osa_public/automate/osa_early_close.sh normal && ~/git/osa_public/automate/run_osa_fam_model.sh --follow
20 16 * * mon-fri   eval $TD && ~/git/osa_public/automate/osa_early_close.sh normal && ~/git/osa_public/automate/run_osa_fam_model.sh --follow
```

(12:35 / 12:50 still run on a 13:00 close; 13:35 and later, and the after-close follow, do not, as in the manager.)

## Core params

`$OSAvar/osa_hold/<model>/<core>/params.json` (`{"params": {name: number}}` or the names at the top level; names
starting with `_` are comments), read at the start of every run by `osa_tam_swing_trades.py` /
`osa_fam_long_holds.py` (`python/osa_hold/osa_hold/params.py`). A name left out keeps its built-in value; an unknown
name or a value that is not a number refuses the whole file (a WARNING in the run log, the built-in values are
used). `OSA_HOLD_PARAMS` names another file. The names and built-in values are osa_prod's: 37 TAM
(`TAM_PARAM_DEFAULTS` in `python/osa_tam/osa_tam/swing.py`) and 42 FAM (`FAM_PARAM_DEFAULTS` in
`python/osa_fam/osa_fam/longhold.py`); examples `python/osa_hold/params_tam.example.json` and
`params_fam.example.json`. The command line's `--top`, `--min-score`, `--pool`, `--keep-runs` go over the file.

## Dev cores

`automate/osa_hold_core.sh list|init|remove|compare|promote MODEL [CORE]` (osa_prod's script). A dev core's root is
`$OSA_DEV_DATA/cores/hold/MODEL/CORE` (DEV's data root since 12/04/2026) (read-only links to main's market data, fundamentals cache, news, all_stocks, etc
and watch lists), its params `$OSAvar/osa_hold/MODEL/CORE/params.json`. `run_osa_tam_model.sh --core NAME` /
`run_osa_fam_model.sh --core NAME` run it: main's bars of the slot (`$OSAvar/osa_hold/MODEL/bars_latest.json`,
written by the main core's `--record-bars`, used when under 6 h old with `--bars-file --bars-fallback`), no
detailed reports, no update time, no upload. The Python commands themselves take `--core main` only.

Test hooks on both commands: `--now ISO`, `--bars-file FILE`, `--bars-fallback`, `--record-bars FILE`
(`python/osa_hold/osa_hold/bars.py`; osa_prod's bars file form).

## Ticker reads (paid / free feeds)

The TAM detailed reports (`osa_tam_analyzer.py`) and the FAM company fundamentals (`osa_fam_long_holds.py`,
`osa_fam_analyzer.py`) read each ticker through `python/get_market_data/ticker_reader.py`: by default yfinance in
this process. With `OSA_TICKER_READER=on` (opt-in, so development never starts paid downloads by default) the Python
port of osa_prod's `osa_ticker_reader`, `python/get_market_data/osa_ticker_reader.py` (Alpaca, Finviz Elite, SEC
EDGAR), runs in process in the C++ reader's place, and the switch `$OSA_DATA/flags/data_feeds` orders the two as
osa_prod's `yahoo_serve.h`: paid = the port first, yfinance the backup; free = yfinance first, the port (SEC EDGAR
balance / income only) the backup. osa_prod's C++ `osa_ticker_reader` itself runs only for a parity run:
`OSA_YAHOO_SOURCE=cpp` without the port takes it from `OSA_TICKER_READER` (a path), else `$OSA_PROD_REPO/cpp/bin`
(default `~/git/osa_prod`). `OSA_TICKER_READER_OFF=1` keeps DEV's plain yfinance provider. The hold plan
bars stay on yfinance, as in osa_prod.
