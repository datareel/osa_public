# osa_ops

Operations jobs in C++ (the production twins of osa_public's Python operations tools, which stay the development
versions): checks and labels that run on cron beside the SIP run.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_list_alarm`, `osa_outcome_labels`, `osa_scheduled_steps`, `osa_ready`, `osa_ctl`, `osa_proc_check`, `osa_journal`, `osa_param_check`, `osa_trade_report`, `osa_trade_status`, `osa_ocacore_export` -> cpp/bin |
| Runs from | automate/osa_list_alarm.sh (cron every 5 minutes 4-19), automate/osa_outcome_labels.sh (cron 20:12), automate/osa_premarket_ready_cron.sh (cron 22:00, 02:30, 03:30) |
| Reads | screeners/sip (lists, gainers / losers history), logs/run_osa_sip_model_mgr_*.log, Alpaca SIP 1 minute bars |
| Writes | var/osa_monitor/list_alarm.json, screeners/sip/labels/<day>.jsonl, proc/admin/premarket_ready.json + .txt, ~/.config/osa_ready/osa_prod_install_record.json (--record) |
| Development version | osa_public python/osa_sip/osa_sip/list_alarm.py, outcome_labels.py, scheduled_steps.py, premarket_ready.py, osa_ctl.py, proc_check.py, journal.py, loss_review.py, hot_reload.py |

## Files

| File | What it is for |
|---|---|
| osa_list_alarm.cpp | the stale-list alarm: the session's SIP list or the gainers scan over 15 minutes old, a crashed run (a traceback or "NOTHING PUBLISHED" in a run log of the last 30 minutes) |
| osa_news_db_alert.cpp | osa_news_db_alert: one alert per news DB writer outage and one recovered message (osa_news_db_alert.py's twin) |
| osa_scheduled_steps.cpp | the one-shot operations steps runner and its queue commands (scheduled_steps.py's twin: the same queue, results, runner log and locks) |
| osa_ready.cpp | the read-only premarket readiness preflight, 19 PASS / WARN / FAIL checks (premarket_ready.py's twin, pointed at osa_prod's cpp/bin, git checkout, trader and keys; gxrepl and the backup checkout stay osa_public's), --record, --remedy |
| osa_ctl.cpp | the read-only look at the running OSA: stats / params / check / jobs / finviz-status + settings-check (osa_ctl.py's twin pointed at osa_prod; the Python shadow rows are gone, osa_prod has none) |
| osa_proc_check.cpp | the SIP process checker (proc_check.py's twin): ~40 checks of the day's SIP processing, CSV / TXT / PNG (cairo) / index; equal to the Python rows on past days |
| osa_journal.cpp | the trading journal's scorer (journal.py's twin): refusals + follow-ups, missed picks, scorecard (rules, shadow fields, graduation, quota), the bar cache, publish to db/journal; byte-equal to the Python from 10/26 to 11/18 |
| osa_trade_report.cpp | the SIP trader's trade and P/L report (oca_prod oca_hourly_report's OSA twin): decides from the schedule (trading days hourly 04-08, every 15 min 08:30-10:30, hourly 11-16 or to an early close; otherwise only on a new fill, state $OSAvar/osa_trade_report/state.json) and sends a Pushover summary + an email per paper / live account from the ledgers (round trips, fills, open positions marked at the bar cache, AGBRF capital, broker cash); automate/osa_trade_report.sh |
| osa_trade_status.cpp | the current SIP / TAM / FAM trading status of every core on the command line (read only): overall health (managers running, SIP cores cycling in the last --stale minutes, error records, failed manager runs), one-line summaries like the pre-market updates, then per core P/L, fills, open positions, orders, AI trader runs / cost / current plan and the grouped refusal reasons; --brief, --core, --model sip|tam|fam, --day; automate/osa_trade_status.sh |
| osa_ocacore_export.cpp | the AI trader cores' results for ocacore.com in the contract ocacore-site/1 (read only on the ledgers, accounts, hold books, AI plans and costs): per core the score (equity, P&L, realized / open, today, win rate, max drawdown, AI cost and the net after it), one equity per trading day, open positions with stop and targets, the last 50 round trips with the entry and exit reasons; SIP paper + the Claude / Gemini SIP, TAM and FAM AI cores, never the author's; automate/osa_ocacore_export.sh |
| loss_review.h | the daily loss review (loss_review.py's twin, in osa_journal; `osa_journal loss-review`): fills, plan, exit reason, technicals, higher timeframe, indicator checklist, patterns, toxicity, news, after-exit moves, likely cause; .jsonl / .md byte-equal on 11/12, 11/13, 11/17 |
| journal_export.h | the journal's Word export and trade packets (journal_export.py + docx_lite.py's twin, in osa_journal; `osa_journal export` / `packet`, automate/osa_journal_export.sh): the same files as the Python on the recorded fixture |
| osa_outcome_labels.cpp | the session gainers' / losers' next-session outcome labels (append only) |
| osa_param_check.cpp | HOT or RESTART for a settings change (hot_reload.py's check / table / classify / stale): validates with the readers' own loaders, reads var/hot_reload/state for the pending edits, and lists long-running processes whose binary was rebuilt since they started; automate/osa_param_check.sh, the report step's param-check |

## Build and test

    cmake --build cpp/build -j4 --target osa_list_alarm osa_outcome_labels osa_scheduled_steps osa_ready osa_ctl osa_proc_check osa_journal
    automate/tests/run_osa_premarket_ready_tests.sh      # osa_ready, offline (117 checks)

Checked 11/18: list_alarm.json equal to the Python one; the 11/16 labels (240 records) byte for byte.
