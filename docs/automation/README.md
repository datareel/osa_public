# OSA automation

How OSA runs unattended: the production crontab, the SIP process manager, the wrappers in
automate/, uploads, safe code updates, log rotation and the SIP process checker.

Full documentation (open in a browser): ../html/automation.html, ../html/logging.html,
../html/process_check.html, ../html/archiving.html

Notes in this folder:
- osa_sip_manager.md        the SIP process manager
- osa_log_rotate.md         osa_log_rotate.sh (log rotate and purge)
- osa_data_archive.md       osa_data_archive.sh (archive folders moved to osa_data_archive, links left)
- osa_sip_process_check.md  osa_sip_process_check.sh and osa_admin_upload.sh
- osa_sip_trader_manager.md the SIP trader process manager
- osa_ocacore_export.md     the ocacore.com site export (osa_cores.json; the DEV twin of osa_prod's)
- osa_sip_regression.md     the SIP and SIP trader regression models, their corrections and managers
- osa_sip_regression_cpp.md the regression fits in C++: shadow, compare, the switch
- osa_core.md               SIP cores: the registry, --core / OSA_CORE, the live gate, osa_core.sh
- osa_news_manager.md       the OSA news reader, news database and news process manager (SIP, TAM, FAM news)
- osa_news_email.md         e-mail (IMAP) as a news source (read only in DEV unless DEV owns the mailbox), the
                            rules from Thunderbird filters, `osa_news.sh feed` for OCA and OOA (12/02/2026)
- osa_hold_manager.md       the TAM / FAM process manager and schedule, the cron fallback, core params, dev cores,
                            the paid / free ticker reads
- osa_technical_gate.md     the technical confirmation gate on every list and entry, and what the public files may carry
- osa_sip_picks.md          hot picks (manual + feeds, one input), the Finviz hot picks feed, the standing Finviz check
- osa_analogs.md            setup analogs prototype: past setups like this one (vector search, Python dev version)
- osa_market_data.md        market data: Alpaca SIP first, Yahoo as the backup (OSA_MARKET_DATA=yahoo: Yahoo only)
- osa_scheduled_steps.md    one-shot operations steps from cron (resume / halt paper, preflight, report, hot_install): queue, runner
- osa_hot_update.md         hot_install (install a tested commit while production trades), per-core hot update
                            (osa_update.sh core-update), live parameter reloads, osa_param_check.sh,
                            osa_ctl.sh (read-only status), safe-to-abort jobs on stop
- osa_screener.md           the SIP screeners, one primary (the only one on the data feeds), the AI-owned primary and
                            the AI's suggestions; automate/osa_screener.sh (12/02, DEV twin: its own screener root)
- osa_macro.md              macro events (CPI 08:30, FOMC): the calendar, the surprise scale, the SIP trader macro rule,
                            the SIP list columns, the TAM / FAM hold advice (all off by default)
