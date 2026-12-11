# osa_sip_validate

The SIP day trade validation in C++ (moved from osa_public cpp/osa_sip_validate): a past day's day trade top 10
backtested with fixed shares on the day's 5 minute bars, the trader replay of the day (cpp/bin/osa_trader replay),
the fill check, the learning records, the validation pages and the confidence model. The C++ production version of
osa_public's python/osa_sip/osa_sip/validate.py, confidence.py, session_scores.py and pipeline.run_validation / run_session_scores (the Python stays the
development version and the reference).

| | |
|---|---|
| Status | production code: cron 05:32 (the previous day) and 16:35 / 13:35 early close (the same day) |
| Language | C++17 |
| Builds | `osa_sip_validate` -> cpp/bin |
| Runs from | automate/osa_sip_validate.sh; automate/osa_sip_session_scores.sh (`--session-scores`, cron hourly :12 5-20) |
| Reads | screeners/sip/reports (the archived lists), the trade settings and paper / live ledgers, Alpaca SIP 5 minute bars (Yahoo through osa_public's `osa_sip.validate_cpp bars`), validation/learning.jsonl |
| Writes | screeners/sip/validation (sip_session_scores.*, sip_validation_* CSV / HTML / public copies, archive, learning.jsonl, sip_confidence.*), trader/fills CSVs (the fill check child) |
| Children | cpp/bin/osa_trader replay (the trader replay); osa_public's Python `osa_sip.validate_cpp fills` and `bars` (OSA_PUBLIC_REPO) |
| Development version | osa_public python/osa_sip/osa_sip/validate.py, validate_cpp.py (`live` parity: the C++ against Python on the same inputs) |

## Files

| File | What it is for |
|---|---|
| osa_sip_validate.cpp | the program: the list, the bars, the simulation, the trader replay and fill check children, the pages, the confidence model |
| session_scores.inc | the session scores (session_scores.py, run_session_scores, render_session_scores): `--session-scores [today|DAY]` |
| validate_py.h | the Python behavior the validation pages need bit for bit (formats, rounding, sums) |

## Notes

Exit codes: 0 done, 10 nothing validated (the wrapper reports 1), 130 cancelled. `--record DIR` keeps every bars answer
(bars_day.jsonl, bars_replay.jsonl) and `--inputs DIR` replays them, for parity runs with no network.
