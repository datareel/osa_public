# docs/automation

How-to documents of osa_prod's automate/ tools (the osa_public twins are in osa_public docs/automation).

| | |
|---|---|
| Status | production docs |

## Files

| File | What it is for |
|---|---|
| osa_screener.md | the SIP screeners, one primary (the only one on the data feeds), the AI-owned primary and the AI's suggestions; automate/osa_screener.sh (12/02/2026) |
| osa_news_email.md | e-mail (Gmail over IMAP) as a news source: setup, the rules, the spool; `osa_news.sh feed`, the read-only reader OCA and OOA use (12/02/2026) |
| osa_hot_update.md | hot updates: automate/osa_steps/hot_install.sh (install a tested commit while production trades: targets, steps, the trader rule, rollback) and what needs a restart |
| osa_sip_supervised_jobs.md | the every-minute jobs the production SIP manager runs in place of their crontab lines (news, core engine, TAM / FAM ensures, step runner, promote-due), what stays on cron and why, the checks, the off switch (12/04/2026) |
| osa_ocacore_export.md | the ocacore.com site export: osa_cores.json (contract ocacore-site/1) for the home page's live cores and the /stocks/ cores panel; which cores (never the author's), how the numbers are made, the SIP manager jobs, the upload, checking a file (12/04/2026) |
