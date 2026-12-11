# automate

The scripts cron and the operator run for osa_prod. Each script is a dry run unless it is given its run flag.

| | |
|---|---|
| Status | production code (the trader's wrapper and what it sources), plus the README check |
| Language | bash |
| Runs from | the SIP trader manager / cron (osa_trader.sh), by hand (readme_check.sh before every merge to master) |
| Development version | osa_public automate/ (copies; OSA_REPO in place of OSA_PUBLIC_REPO) |

## Files

| File | What it is for |
|---|---|
| osa_core_engine.sh | the core engine: the C++ feed (osa_market_feed), the bar store writer (osa_market) and one evaluator per core (osa_core_eval); cron ensure every minute |
| osa_news_manager.sh | the OSA news manager (cpp/bin/osa_news_manager): cron @reboot + every minute `ensure`; keys from the secrets database |
| drsecrets.sh | the encrypted secrets database (EPDB) loader the key scripts source (a copy of osa_public's) |
| drtrade_node_gate.sh | may this node trade the account now (DRCM: the primary, not failed over); the trader asks before each order command |
| osa_alert_mail.sh | one alert e-mail (the trader's kill switch and trouble alerts, paper and live) |
| osa_alert_pass.sh | msmtp's passwordeval for ~/.msmtprc account "osa" (OSA and OCA alert mail): the Gmail app password from the EPDB record alerts/gmail, through a private drsecrets folder |
| osa_alert_push.sh | one Pushover notification to the owner's phone (the same alerts), keys from the EPDB record alerts/pushover |
| osa_alert.sh | one de-duplicated alert (email + text + push via osa_alert_mail.sh / osa_alert_push.sh): open / event / clear ("recovered") per key, quiet windows, mute files, state in $OSAvar/osa_alerts (11/23 alert gaps) |
| osa_cron_alert.sh | the cron jobs' failure alert, appended to a crontab line (`; osa_cron_alert.sh NAME $? LOG`); `--propose` prints the crontab with it on every job line without its own alert, plus the replication watch line |
| osa_keys.sh | SOURCED: the job's API keys from the secrets database into its environment only (production core: one database) |
| osa_market_keys.sh | SOURCED: the Alpaca market data keys (bars, quotes, the news slots' volumes) |
| osa_news.sh | the news command line (cpp/bin/osa_news_hot): hot, the nightly facts cache, the rating calibration, `calendar` (runs osa_news_calendar.sh), and the operator commands fetch, show, status, apis [--init], check (the live API check), rate, keys (no values), rebuild (the per-symbol indexes), learn (cpp/bin/osa_news_learn, incl. --queue / --csv) |
| osa_news_calendar.sh | the news calendar branch input (cpp/bin/osa_news_calendar): fetch (cron 05:45 / 12:45 / 18:45, documented in the script), set, show; keys from osa_keys.sh news |
| osa_macro.sh | the macro events command line (cpp/bin/osa_macro): list, next, check, set, react, show, publish, install, news (the calendar against the news calendar); by hand, no cron line |
| osa_sip_picks.sh | hot picks from the command line (cpp/bin/osa_sip_picks): add, remove, list, expire |
| osa_sip_level_map.sh | the bot toolkit's level map (cpp/bin/osa_sip_level_map build), cron 20:45 / 09:20 |
| osa_sip_finviz_picks.sh | the Finviz hot picks feed + check by hand: run (the newest driver run folder), status (osa_ctl finviz-status), replay (offline, the day's driver run folders: osa_sip_driver --finviz-picks-replay) |
| osa_sip_fast_gainers.sh | the SIP 5 minute gainer pickup (cpp/bin/osa_sip_fast_gainers), run by the SIP manager's fast_gainers job |
| osa_trader.sh | the SIP trader (cpp/bin/osa_trader) with its environment: paths, Webull keys, market keys; uploads the paper page after report; `switch` (the live / paper switches, a typed confirm to turn one up) and `halt` (every switch off, no confirm; exit 4 on a non-active node), docs/safeguards.md |
| count_lines.py | lines of code by language (git ls-files; leaves out cpp/3plibs and build folders; --json, --by-dir, --all) |
| osa_key_files_migrate.sh | the one-time move of the plaintext key files (~/.config/osa/*_api_key, a core's agent.key_file, secrets.env, news_keys.env) into the encrypted secrets store: import, read back and compare, back up and fix core.json, shred; --dry-run first; stale copies with --shred-stale (docs/DEPLOYMENT_KEYS.md) | <!-- plain-key-refusal -->
| osa_ai_keys.sh | sourced by the SIP / trader / hold managers: the AI agents' keys (drsecrets groups anthropic, gemini) into the environment; never a key file |
| osa_webull_2fa_migrate.sh | the one-time move of the plain broker session token files (Webull 2FA token.txt, Schwab / TradeStation oauth.json) into OSA's encrypted key store: import, read back and compare, shred; --dry-run first (docs/keys.md) |
| kill_all_osa.sh | the master kill switch for LIVE trading only: writes trading/KILL_live and trading/<api>/KILL_live (no broker call), then asks the live trader to cancel its entries (--flatten: and sell); on a node the DRCM node gate refuses it still stops locally but exits 4 and says the active node must be killed too; --status, --unkill (paper / virtual keep trading); then turns every live switch off (osa_trader halt, docs/safeguards.md) |
| osa_trader_manager.sh | the SIP trader's process manager (cpp/bin/osa_sip_trader_manager) for one mode: cron `ensure` every minute |
| osa_sip_regression.sh | the regression models' live fits in C++ (cpp/bin/osa_regression_fit): fit / show --model sip|sip_trader |
| osa_sip_regression_manager.sh | a regression model's process manager (cpp/bin/osa_sip_regression_manager): cron `ensure` every minute |
| osa_sip_process_check.sh | the SIP process checker (cpp/bin/osa_proc_check): the day's SIP processing against the schedule, CSV / TXT / PNG / index for the admin page; cron hourly :07 + 02:07 --days 2, --upload |
| osa_sip_quick_charts.sh | the 5 minute pick chart refresh between full runs (osa_sip_run --quick-charts) + upload |
| osa_sip_nextday_scan.sh | the next-day runner scan / review (cpp/bin/osa_sip_nextday) |
| osa_sip_quote_poller.sh | the Finviz quote poller (cpp/bin/osa_sip_quotes), cron every 5 minutes |
| osa_sip_asset_names.sh | the nightly ETF guard name cache (cpp/bin/osa_asset_names), cron 20:40 |
| osa_sip_premium_list.sh | the nightly premium list (osa_premium_inputs + osa_premium_list), cron 20:35 |
| osa_sip_etf_list.sh | the nightly day trade ETF list (cpp/bin/osa_sip_etf_list), cron 20:30 |
| osa_admin_upload.sh | copies one $OSAproc/admin report folder to the server's osa_data/proc/admin (off the web root): the process checker's --upload |
| osa_archive.sh | the nightly archive of old run files off the website (20:30) and old log purge; moved from osa_public unchanged |
| top10_screener.sh | the legacy top 10 gainers and losers screener: the overview table, cpp/bin/read_finviz_stocks_list CSV / HTML reports, the watch list; node gated (not in a crontab) |
| highrisk_screener.sh | the legacy high risk screener (top 10 lists over --lower_price=10 --upper_volume=5M), like top10_screener.sh |
| download_finvizfinance_table.sh | the legacy screeners' table download: a Finviz table newer than MIN_HOURS is reused, else cpp/bin/osa_fetch table (Finviz Elite in C++; osa_public scrapes finviz.com with finvizfinance) |
| user_profile_analysis.sh | the legacy user profile analysis: a stub that loads the environment and exits 0, as in osa_public |
| osa_data_archive.sh | moves every osa_data "archive" folder (and the paths in osa_data_archive.list) to osa_data_archive in the same tree, a link left at the old path: status, check, move (dry run) / move --run; not in a crontab (docs/osa_data_archive.md) |
| osa_data_archive.list | the reviewed list of other osa_data paths osa_data_archive.sh moves (data the website and the trading models do not read) |
| osa_data_flags.sh | the data flags (~/osa_data/flags): who runs the primary data download and who writes which osa_data folder; sourced by the download and writer wrappers. Also documents flags/data_feeds (`paid` or `free`, first non-comment word, missing = paid; OSA_DATA_FEEDS overrides): paid = Alpaca SIP + Finviz Elite first (cpp/bin/osa_market_reader) and yfinance the backup, free = yfinance first and Alpaca IEX the backup; read by the C++ programs at start (cpp/osa_fetch/data_feeds.h) |
| osa_ctl.sh | the read-only look at the running OSA (cpp/bin/osa_ctl): stats, params, check, jobs; the preflight and report steps call it |
| osa_core.sh | the SIP cores (cpp/bin/osa_core): list, show, env, gates, init, preset, promote --when now / weekend / a time, promotions, promote-due (cron every minute) |
| osa_core_agent.sh | the AI agent core's agent at one decision point (cpp/bin/osa_core_agent, the port of osa_public's agent_runner.py): run --core NAME --point session_plan / pick_review / sizing / exits / nightly_tune [--key K]; claude_code (headless claude -p, restricted tools) or api backend from core.json; dev cores with run_mode virtual only; not scheduled |
| osa_forecast_fit.sh | the forecast cone model fit (cpp/bin/osa_forecast_fit; cron 20:35 weekdays) |
| osa_forecast_score.sh | the forecast cone scores, calibration and Calibration Score (cpp/bin/osa_forecast_score; cron every 5 minutes 4-20) |
| osa_early_close.sh | early closes for the cron line guards (cpp/bin/osa_calendar): early / normal / show / list |
| osa_hold_core.sh | the TAM / FAM cores: list, init (a dev core: shadow on the shared data, its own params, virtual), remove, compare, promote |
| osa_hold_manager.sh | the OSA TAM / FAM process manager (cpp/bin/osa_hold_manager --model tam or fam): every core's full and follow runs; cron ensure every minute |
| osa_hold_trader.sh | the OSA TAM / FAM hold trader (cpp/bin/osa_hold_trader): the top 10 plans on each hold core's own virtual account; off by default, paper and live refused; no broker credentials |
| osa_learn_db_review.sh | the learning object database's nightly 20:00 review (cpp/bin/osa_learn_db --review; cron weekdays) |
| osa_log_rotate.sh | rotate (01:10) / purge (01:40) / status of ~/osa_data/logs; the news database archive is cpp/bin/osa_news_archive |
| osa_models_prod.crontab | the OSA crontab block ("# >>> OSA crontab" .. "# <<< OSA crontab"), taken from the live crontab 11/23 with the retired-repo and gxrepl lines dropped or pointed at osa_prod; install only with osa_update.sh --crontab FILE (a merge, never `crontab FILE`) |
| make_failover_crontab.sh | builds the backup standby's /etc/cron.d file (DRCM resource osaoca) from osa_models_prod.crontab + oca_prod's oca_prod.crontab (gated lines get the user field, the regression managers go to a reference always-on file, ungated lines are refused); --check CURRENT diffs; the bash port of open_stock's make_failover_crontab.py, writes only the files named, installs nothing |
| osa_list_alarm.sh | the stale-list alarm (cpp/bin/osa_list_alarm), cron every 5 minutes |
| osa_outcome_labels.sh | the gainers / losers next-session outcome labels (cpp/bin/osa_outcome_labels), cron 20:12 |
| osa_param_check.sh | is a settings change HOT or does it need a RESTART (cpp/bin/osa_param_check, osa_public's twin): --core NAME / --all, --key K --value V, --confirm; table, classify, stale; settings-check goes to osa_ctl |
| osa_broker_accounts.sh | which core trades on which Alpaca paper account (attach / move / detach, dry run first): $OSAetc/osa_broker/alpaca_paper.json, core main = production |
| osa_broker_login.sh | the browser login of the OAuth brokers (Schwab weekly, TradeStation once): keys from the secrets database, tokens to trading/<api>/<mode>/token (cpp/bin/osa_broker_login) |
| osa_premarket_ready.sh | the read-only premarket readiness preflight (cpp/bin/osa_ready): --record after each install, --remedy, --alert |
| osa_premarket_ready_cron.sh | the scheduled readiness run (22:00 / 02:30 / 03:30): flock, timeout, alerts when a run does not complete |
| osa_scheduled_steps.sh | one-shot operations steps (cpp/bin/osa_scheduled_steps): add / list / cancel / status / steps; run (cron every minute, node gated) |
| osa_trade_report.sh | the SIP trader's trade and P/L report (cpp/bin/osa_trade_report): Pushover summary + email, paper and live labelled; cron every 5 minutes, the program decides (trading days hourly 04-08, every 15 min 08:30-10:30, hourly 11-16 or to an early close; after hours, overnight, weekends only on a new fill); --send / dry run / --why / --force |
| osa_trade_status.sh | the current SIP, TAM and FAM trading status of every core (cpp/bin/osa_trade_status), read only and safe in market hours: health (managers, cycling, errors), one-line summaries, then per core P/L, fills, positions, orders, AI plan / runs / cost, refusal reasons; --brief / --core NAME / --model sip\|tam\|fam / --day / --stale MIN; exit 1 when a problem is found |
| osa_ocacore_export.sh | the AI trader cores' results for ocacore.com (cpp/bin/osa_ocacore_export): writes $OSAdata/ocacore/osa_cores.json (contract ocacore-site/1, websites tools/ocacore/SITE_EXPORT_CONTRACT.md) and with --upload copies just that file to the server's osa_data/ocacore/ (no --delete); the author's cores never in it; a SIP manager job every 10 minutes 04:00-20:15 ET on market days plus 20:40 --force; --print / --cores / --now; OSA_OCACORE_UPLOAD=off stops the upload |
| osa_sip_journal.sh | the trading journal's scorer (cpp/bin/osa_journal): refusals and what followed, the rules scorecard, missed picks, the daily loss review; cron every 5 minutes |
| osa_journal_export.sh | the journal of a day as a Word file, or its trade packets (`packet`; cpp/bin/osa_journal export / packet): the cockpit's "Export journal..." entry point, read only on the trading data |
| osa_sip_manager.sh | the SIP manager (cpp/bin/osa_sip_manager): cron `ensure` every minute; start, stop, status, reload |
| run_osa_sip_model.sh | one SIP run with the production options (the SIP manager's run script) |
| run_osa_fam_model.sh | OSA FAM in C++ (cpp/bin/osa_fam_hold): the full run (cron 21:30) and --follow (cron :50 10-15, 16:20); uploads |
| run_osa_tam_model.sh | OSA TAM in C++ (cpp/bin/osa_tam_swing): the full run (20:30 / 03:00; its detailed reports: osa_tam_watchlists.sh) and --follow (:35 10-15, 16:10); uploads |
| osa_tam_watchlists.sh | The TAM detailed reports of every watch list ticker and the TAM / FAM top 10 in C++ (cpp/bin/osa_tam_report analyze + watchlists); (no Python) |
| osa_sip_screener.sh | one SIP run: cpp/bin/osa_sip_driver, the last update stamp, the website upload, the cone upload |
| osa_sip_cone_upload.sh | uploads the forecast cone files once the run wrote them |
| osa_sip_night_list.sh | the SIP overnight list (cpp/bin/osa_sip_night_list), run by the SIP manager's night_list job; uploads it |
| osa_sip_session_scores.sh | the SIP session scores (cpp/bin/osa_sip_validate --session-scores), cron hourly :12 5-20; uploads them |
| osa_sip_validate.sh | the SIP validation of a past day (cpp/bin/osa_sip_validate with the C++ trader replay), cron 05:32 and 16:35 (13:35 early close); uploads it |
| osa_similar.sh | similar past setups from the learning database (cpp/bin/osa_similar, read only): a decision, a feature vector or a label |
| osa_analogs.sh | the setup analogs (cpp/bin/osa_analogs): build the corpus, the walk-forward study, one bar's analogs, status; with no options builds yesterday and today; no cron line |
| osa_trader_switches.sh | SOURCED: the trader's plain OSA_* switches from ~/.config/osa (not secrets; a file holding a key is refused); live is not one of them (osa_trader.sh switch) |
| osa_upload.sh | SOURCED: osa_upload SRC DEST, the website upload of the trader page |
| readme_check.sh | checks that every directory's README.md names every file and subdirectory in it (and nothing else) |


## Directories

| Directory | What it is for |
|---|---|
| osa_steps/ | the step library of the scheduled steps (it has its own README.md) |
| tests/ | offline test suites of the automate tools (it has its own README.md) |
