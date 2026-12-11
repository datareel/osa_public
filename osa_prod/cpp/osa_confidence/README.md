# osa_confidence

The SIP confidence model in real time, as a native wxWidgets window (static wx 3.3.4, no Python).
It re-reads `~/osa_data/screeners/sip/validation/sip_confidence.json` (the model: validated picks,
confidence score, calibration by score band, patterns and plans; rebuilt at 05:32 and 16:35) and
`sip_session_scores.json` (today's pre-market, day and after-hours lists replayed on their bars,
live until each session is final; hourly at :12) every 5 seconds, when they change.

- **Cards**: the confidence score, every validated pick's win rate and expectancy, today's combined
  session score (live), the session score averages, and how fresh the files are (amber when the
  hourly scores are late).
- **Today (live)**: each session's status and score, and every replayed pick with its outcome.
- **Session scores by day**: a chart and a table of the last days' pre-market, day, after-hours
  and combined scores.
- **Calibration**: win rate and expectancy by SIP score band.
- **Patterns and plans**: the pattern groups (collapse risk, warnings, session, earnings) and the
  model's suggestions.

The picks are the SIP model's, scored against market bars, so this is the same for every broker.
The button runs `automate/osa_sip_session_scores.sh` (what cron runs every hour at :12) for fresh
numbers now; everything else is read only. Tables have light blue striped rows.

    osa_confidence [--data=DIR] [--osa-home=DIR] [--snapshot=FILE.png]

SIP model cores (2026-10-30): the **Core** picker lists the cores of `~/osa_data/cores/registry.json`
(the production core first, then each dev core, with its role and run mode). A dev core shows its own
data root (`~/osa_data/cores/<name>/`) and opens on its run mode (virtual); controls and buttons run their
commands with `--core NAME`. `--core=NAME` picks one on the command line, `--data=DIR` is the main data root.
The **Long / Short** picker (`--side=short`) shows the short side's own files (the short trader's `<day>_short.jsonl`, `sip_validation_<day>_short.csv`, `sip_confidence_short.json`).
