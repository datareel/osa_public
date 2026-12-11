# osa_validation

The SIP day trade validation in real time, as a native wxWidgets window (static wx 3.3.4, no Python).
It re-reads `~/osa_data/screeners/sip/validation/sip_validation_<day>.csv` (each day's picks
replayed on their bars, with the trader's result), `sip_validation_<day>_trader.csv` (the SIP
trader's round trips) and `sip_session_scores.json` (today, live) every 5 seconds, when they change.

- **Cards**: today live, the shown day's validated net, the SIP trader that day, and every
  validated day together.
- **Chart**: net by day, the validated picks (1000 shares a pick) against the SIP trader, with
  today's live score last.
- **Day**: Today (live) shows each session's list replayed so far; a past day shows every pick
  (score, risk, outcome, entry, exit, targets, max up / down, the trader's result) and the
  trader's round trips.

The picks are the SIP model's, scored against market bars, so this is the same for every broker.
The button runs `automate/osa_sip_session_scores.sh` (what cron runs every hour at :12) for fresh
numbers now; everything else is read only. Tables have light blue striped rows.

    osa_validation [--data=DIR] [--osa-home=DIR] [--day=YYYY-MM-DD] [--snapshot=FILE.png]

SIP model cores (2026-10-30): the **Core** picker lists the cores of `~/osa_data/cores/registry.json`
(the production core first, then each dev core, with its role and run mode). A dev core shows its own
data root (`~/osa_data/cores/<name>/`) and opens on its run mode (virtual); controls and buttons run their
commands with `--core NAME`. `--core=NAME` picks one on the command line, `--data=DIR` is the main data root.
The **Long / Short** picker (`--side=short`) shows the short side's own files (the short trader's `<day>_short.jsonl`, `sip_validation_<day>_short.csv`, `sip_confidence_short.json`).
