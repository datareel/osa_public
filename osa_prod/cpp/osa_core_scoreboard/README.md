# osa_core_scoreboard

Every core's trades side by side, so the production core can be adjusted to the market (the owner, 2026-11-23).

| | |
|---|---|
| Status | production candidate (book-rules-regime-cores) |
| Language | C++ |
| Builds | `osa_core_scoreboard` -> cpp/bin/osa_core_scoreboard |
| Runs from | automate/osa_core_scoreboard.sh (cron 20:35 weekdays, after the regime refresh) |
| Reads | cores/registry.json, each core's core.json, trade settings and day ledgers (long and _short) |
| Writes | var/osa_core_scoreboard: trades.csv, scoreboard.json, scoreboard.html, history.jsonl |
| Development version | none yet: a new report, not a port (the trades match the trader page: production -6,923.87 over 11/23) |

Per core: all days, the last 5 and 20 trading days, today, long / short, and splits by market state, time of day
(pre, open, late_morning, midday, close, post) and book (list / news). Expectancy is in R, the risk per trade in
force at each entry, so cores of different sizes compare fairly.

The market state is the trend state (bull, pullback, correction, bear) from the regime file's drawdown, close, 50 and
200 day averages, kept per day in history.jsonl. The recommendation names a candidate only when it has 30+ closed
trades in the current state with a positive expectancy at least 0.10 R above production's; it never promotes.
