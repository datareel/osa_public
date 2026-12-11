# automate

The scripts cron and the operator run for osa_public (DEV). Each script that changes anything is a dry run unless it
is given its run flag. Keys come from the secrets database only (osa_keys.sh); nothing here prints one.

| | |
|---|---|
| Status | development version of osa_prod's automate/ (the production node runs osa_prod) |
| Language | bash, a few Python helpers |
| Runs from | cron on a DEV node (osa_models_prod2.crontab block), the managers, or by hand |
| Production version | osa_prod automate/ (C++ programs in cpp/bin; OSA_REPO in place of OSA_PUBLIC_REPO) |

## Files

| File | What it is for |
|---|---|
| count_lines.py | lines of code by language (python3 automate/count_lines.py [DIR]): files, blank, comment and code lines; vendored and build folders skipped |
| download_finvizfinance_table.sh | legacy: download one Finviz screener table (get_finvizfinance_stock_table.py) |
| drsecrets.sh | the encrypted secrets database (EPDB) loader the key scripts source: names and set/missing only, never values |
| drtrade_node_gate.sh | may the OSA / OCA jobs run on this node right now (DRCM primary, not failed over): exit 0 yes, 1 no |
| highrisk_screener.sh | legacy: the old high-risk screener and its daily report |
| kill_all_osa.sh | the master kill switch for LIVE trading only (osa_prod's twin): trips every broker's KILL_live, asks the live trader to cancel (at every switch level: cancels pass a halt; --flatten: and sell, only while live is on), then turns every live switch off (broker/live_switch.py halt); --status, --unkill; paper, virtual and dry_run keep trading |
| highrisk_screener.sh | legacy: the old high-risk screener and its daily report (python/legacy_readers/read_finviz_stocks_list.py) |
| osa_admin_upload.sh | upload of the OSA admin data ($OSAproc/admin) to the website |
| osa_alert_mail.sh | one alert e-mail (body from stdin); --sms a short text to the carrier address |
| osa_alert_push.sh | one Pushover notification to the owner's phone (text from stdin) |
| osa_analogs.sh | the setup analogs prototype (python/osa_sip/osa_analogs.py): build the corpus, study |
| osa_archive.sh | archive / purge: keeps the live web data lean and the run history off the web |
| osa_data_archive.sh | moves every osa_data "archive" folder (and the paths in osa_data_archive.list) to osa_data_archive in the same tree, a link left at the old path; not in a crontab (docs/automation/osa_data_archive.md) |
| osa_data_archive.list | the reviewed list of other osa_data paths osa_data_archive.sh moves |
| osa_broker_accounts.sh | which core trades on which Alpaca paper account (secrets database records alpaca/paper/<account>) |
| osa_broker_login.sh | the browser login of the OAuth brokers (Schwab, TradeStation) for the SIP trader (broker/broker_login.py, the port of osa_prod's cpp/bin/osa_broker_login) |
| osa_config_sync.manifest | the files osa_config_sync.sh copies between the nodes, and the `never` lines (node-specific) |
| osa_config_sync.sh | the manual config sync between the two nodes (python/osa_sip/osa_sip/config_sync.py; osa_prod: cpp/bin/osa_config_sync); refused in trading hours and the no-switch windows of the market calendar (early closes too) |
| osa_core.sh | the SIP cores: list, show, add a dev core, run its managers, gate, paper-files, promote |
| osa_core_agent.sh | runs the agent core at one decision point (python/osa_sip/osa_sip/cores/agent_runner.py) |
| osa_core_engine.sh | the core engine: the resident processes that score every SIP core from the bar store (the Python evaluator per core; the C++ store writer); cron ensure every minute |
| osa_core_eval.sh | the core engine's evaluator of one core (python -m osa_sip.osa_core_eval; osa_core_engine.sh starts it) |
| osa_core_env.sh | SOURCED: selects the SIP core for a wrapper script |
| osa_ctl.sh | one READ-ONLY look at the running OSA: stats, params, check, jobs, settings-check, settings-migrate |
| osa_data_flags.sh | SOURCED: who downloads the primary data and who writes which osa_data folder (osa_data_gate) |
| osa_desktop_files.sh | GNOME menu entries and task bar icons for the OSA windows (dry run unless --install) |
| osa_early_close.sh | the US market early closes for cron lines (market_calendar.py, the list the managers use) |
| osa_fam_long_holds.sh | the FAM long holds worker (run_osa_fam_model.sh execs it): full run or --follow |
| osa_fam_watchlists.sh | optional: the FAM analyzer for every watch list by hand |
| osa_forecast.sh | the forecast cone, Python side (python/osa_sip/osa_sip/forecast) |
| osa_hold_core.sh | the TAM / FAM cores (as osa_prod's osa_hold_core.sh): list, add, params |
| osa_hold_trader.sh | the TAM / FAM hold trader (python/osa_sip/osa_sip/broker/hold.py, the twin of osa_prod's cpp/bin/osa_hold_trader): the top 10 plans on each hold core's own virtual account; off by default (docs/automation/osa_hold_trader.md) |
| osa_hold_manager.sh | the TAM / FAM process manager (python/osa_hold/osa_hold/manager.py, the twin of osa_prod's cpp/bin/osa_hold_manager); cron ensure every minute per model |
| osa_journal_export.sh | a day's journal as a Word file (python/osa_sip/osa_sip/journal_export.py); read only on the trading data |
| osa_journal_gui.sh | the OSA Journal window (Tk): every trade by date and time with its plan and reviews |
| osa_ai_keys.sh | SOURCED by the SIP / trader / hold manager wrappers and the agent wrappers (12/11 D3): the AI agents' keys (ANTHROPIC_API_KEY, GEMINI_API_KEY) as non-exported shell variables; `osa_ai_keys_exec` hands them to the manager over a private pipe (python/osa_sip/osa_sip/ai_keys.py), which gives each agent job only the one key it needs and no other child any |
| osa_keys.sh | SOURCED: the API keys of an OSA job from the encrypted secrets database(s) into its environment only |
| osa_launcher.example.ini | the example of the launcher's app list (copy it, then edit the copy) |
| osa_launcher.sh | the OSA launcher: one window to pick and start every OSA app |
| osa_learn_db_review.sh | the learning object database's nightly 20:00 review (cpp/bin/osa_learn_db --review) |
| osa_list_alarm.sh | a warning when the session's SIP list or the gainers scan is stale, or a SIP run crashed |
| osa_log_rotate.sh | log rotate and purge of $OSAlogs |
| osa_manual_flatten.py | a one-off PAPER flatten of positions carried overnight (osa_steps/manual_flatten.sh runs it) |
| osa_manual_trade_gui.sh | the manual trade window: a trade with your own parameters, placed and managed by the SIP trader |
| osa_market_keys.sh | SOURCED: the market data keys (Alpaca bars and gainers scan; Finviz quotes and Yahoo are the backups) |
| osa_market_regime.sh | the shared market regime (python/osa_sip/osa_sip/market_regime.py), nightly |
| osa_macro.sh | the macro events (CPI / FOMC calendar, readings, events.json; python/osa_macro/osa_macro/cli.py): list, next, check, set, react, show, publish, install; by hand |
| osa_news.sh | the news reader and news database command line (python/osa_news/osa_news/cli.py) |
| osa_news_db_alert.py | one alert when the news object database writer is down, one when it is healthy again |
| osa_news_db_stdkey_rebuild.sh | rebuilds the news / news learning days of the old index layout (store version 1) as version 2, the standard key (osa_std_key.h); dry run unless --apply; the writers must be stopped |
| osa_news_learn.sh | the nightly news learning, then the learning database (cpp/bin/osa_learn_ingest --once) |
| osa_news_manager.sh | the news process manager: cron @reboot + every minute ensure |
| osa_outcome_labels.sh | the outcome labels of the session gainers and losers (next session's move) |
| osa_param_check.sh | is a settings change HOT or does it need a RESTART; the audit table |
| osa_pattern_ingest.sh | the pattern database (cpp/bin/osa_pattern_ingest) from the pattern job's JSONL |
| osa_prod_staging_sync.sh | refreshes the PROD staging area osa_prod/ from osa_prod's master (git archive), the internal-only files of osa_prod_staging.exclude left out, the names of the private lists (~/.config/osa/publish_names.list, more with --names) replaced and checked (refused if one is left, a binary is in the copy or osa_publish_check.py finds a leak pattern); dry run unless --run; stages, never commits; --check-tree DIR checks the whole public tree |
| osa_prod_staging.exclude | the osa_prod files that never go into the staging copy (internal-only notes of the live nodes) |
| osa_publish_check.py | the publish leak check: a private list's name, a /homeN path or mount, a private infrastructure name (git server remotes, hosting providers, node names), a public IPv4 address or a gmail.com address in a text file is refused (reported by rule or kind, never the value) |
| osa_patterns.sh | the candlestick / chart / day trade setup pattern job (python/osa_sip/osa_patterns.py) |
| osa_picks_gui.sh | the OSA picks window (Tk): every SIP list's picks with ratings and headlines |
| osa_premarket_ready.sh | the READ-ONLY 4 AM readiness preflight: one PASS / WARN / FAIL row per check |
| osa_premarket_ready_cron.sh | the scheduled readiness run (Sun-Thu 22:00, Mon-Fri 02:30 / 03:30), never silent on a failed run |
| osa_proc.sh | what is running and what may run (python/osa_sip/osa_sip/osa_proc.py, the twin of osa_prod's cpp/bin/osa_proc) |
| osa_scheduled_steps.sh | one-shot operations steps run by the system crontab (osa_steps/) |
| osa_settings_gui.sh | the settings window for every SIP process manager and SIP trader setting |
| osa_similar.sh | similar past setups from the learning database (read only) |
| osa_sip_asset_names.sh | the trader's ETF guard name cache, nightly |
| osa_sip_cone_upload.sh | upload of the forecast cone charts (internal only) for the admin page |
| osa_sip_etf_list.sh | the SIP day trade ETF list, nightly |
| osa_sip_fast_gainers.sh | the SIP 5 minute gainer pickup, run by the SIP manager's fast_gainers job |
| osa_sip_finviz_picks.sh | the Finviz hot picks feed and the Finviz check by hand |
| osa_sip_journal.sh | the trading journal's scorer for the cockpit window |
| osa_sip_level_map.sh | the bot toolkit level map (shadow only, no orders) |
| osa_sip_manager.config.example.json | the example SIP manager config (schedule, early_closes) |
| osa_sip_manager.sh | the SIP process manager: the SIP runs one at a time instead of cron; cron ensure every minute |
| osa_sip_nextday_scan.sh | the next-day runner scan after the close, and its review |
| osa_sip_night_list.sh | the SIP overnight list (the night session's own top 10) |
| osa_sip_picks.sh | hot picks from the command line: add, remove, list, expire |
| osa_sip_premium_list.sh | the SIP premium list, nightly |
| osa_sip_process_check.sh | did a day's SIP processing run the way the schedule says (CSV / TXT / PNG for the admin page) |
| osa_sip_quick_charts.sh | the 5 minute pick chart refresh between full SIP runs (python -m osa_sip.quick_charts; minute bars through cpp/bin/osa_market --dump) |
| osa_sip_quote_poller.sh | the Finviz quote poller, every 5 minutes |
| osa_sip_regression.sh | fit the SIP regression models now (then the C++ shadow fit through osa_sip_regression_cpp.sh) |
| osa_sip_regression_cpp.sh | the regression models' C++ fits beside the Python fits: shadow, compare, switch (run by osa_sip_regression.sh) |
| osa_sip_regression_manager.sh | a regression model's process manager: cron ensure every minute |
| osa_sip_screener.sh | the SIP screener run |
| osa_sip_session_scores.sh | scores the day's SIP lists for the confidence page, hourly on weekdays |
| osa_sip_trader.sh | the old name of osa_trader.sh (11/21): runs it with the same arguments, for old crontab lines and hand-written commands |
| osa_sip_trader_manager.sh | the old name of osa_trader_manager.sh (11/21): runs it with the same arguments |
| osa_sip_validate.sh | the SIP validation of a day, and --confidence (the confidence model only) |
| osa_study.sh | a study, replay or backtest in a container, isolated from production (osa_study/Containerfile) |
| osa_tam_watchlists.sh | the TAM model for every watch list |
| osa_trade_status.sh | the current SIP, TAM and FAM trading status of every core (python/osa_sip/osa_sip/trade_status.py, the DEV twin of osa_prod's cpp/bin/osa_trade_status: the same options, lines and exit codes), read only (dev reads production's ~/osa_data; nothing written) and safe in market hours: health (managers, cycling, errors), one-line summaries, then per core P/L, fills, positions, orders, AI plan / runs / cost, refusal reasons; --brief / --core NAME / --model sip\|tam\|fam / --day / --stale MIN / --data DIR; exit 1 when a problem is found, 64 bad options. Tests: tests/run_osa_trade_status_tests.sh, python/osa_sip/tests/test_trade_status.py |
| osa_ocacore_export.sh | the AI trader cores' results for ocacore.com (python/osa_sip/osa_sip/ocacore_export.py), the DEV twin of osa_prod's (cpp/bin/osa_ocacore_export, byte-for-byte on the same folder): osa_cores.json in the contract ocacore-site/1, written to $OSA_DEV_DATA/ocacore/ only; never uploads, never in a manager; the owner's cores never in it; --force / --print / --cores / --now / --data; tests automate/tests/run_osa_ocacore_export_tests.sh |
| osa_trader.sh | the SIP trader with its environment (paths, broker keys, market keys); `switch` (the live / paper switches, docs/safeguards.md) and `halt` (the switch-level kill: every switch off, then for a live halt the live trader's kill cancels working orders and trips KILL_live; resume = `unkill --mode live` + the switch confirm); `switch` and the halt's switch step load no key |
| osa_trader_manager.sh | the SIP trader's process manager for one mode: cron ensure every minute |
| osa_trader_switches.sh | SOURCED: the trader's on / off switches that are not secrets |
| osa_update.sh | the code update helper: stop the OSA jobs, install new code, restart what was stopped |
| osa_upload.sh | SOURCED: upload to the OSA website with rsync over ssh, timeouts and retries |
| osa_key_files_migrate.sh | the one-time move of the plaintext key files (~/.config/osa/*_api_key, a core's agent.key_file, secrets.env, the news dev key file) into the encrypted secrets store: import, read back and compare, back up and fix core.json, shred; --dry-run first; stale copies with --shred-stale (docs/automation/osa_keys.md) | <!-- plain-key-refusal -->
| osa_webull_2fa_migrate.sh | the one-time move of the plain broker session token files (Webull 2FA token.txt, Schwab / TradeStation oauth.json) into OSA's encrypted key store (python3 -m osa_sip.keys): import, read back and compare, shred; --dry-run first (docs/automation/osa_keys.md) |
| run_osa_fam_model.sh | the FAM cron entry point (execs osa_fam_long_holds.sh) |
| run_osa_sip_model.sh | the SIP cron entry point |
| run_osa_tam_model.sh | the TAM cron entry point: full run or --follow |
| top10_screener.sh | legacy: the old top 10 screener (python/legacy_readers/read_finviz_stocks_list.py) |
| user_profile_analysis.sh | legacy stub: loads the environment and exits 0 |

## Folders

| Folder | What it is for |
|---|---|
| osa_steps/ | the steps osa_scheduled_steps.sh runs: preflight, premarket_ready, report, halt_paper, resume_paper, manual_flatten, hot_install (install a tested commit while production trades: rebuilt binaries, one manager restart at a time, auto-rollback; the twin of osa_prod's) (_lib.sh is shared) |
| osa_study/ | the study container (Containerfile) osa_study.sh builds |
| tests/ | the offline test suites (run_*.sh) and their fixtures; build_cpp_for_tests.sh builds the C++ they need |

Retired 11/21/2026 (nothing called them): osa_manager_cpp_plan.sh (the plan-only followers' wrapper) and
osa_sip_driver_snapshots.sh (the dev side's SIP input snapshots; `python -m osa_sip.driver_snapshot` still runs by
hand).
