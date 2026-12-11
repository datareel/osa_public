# osa_bounce_list

The multi-day bounce prospects (the owner, 2026-11-24): premium stocks after one or more losing days or a big one-day
drop, carried up to 5 sessions until they bounce or break down, handed off to the SIP (morning hot picks for the
regular session, bought only on a confirmed turn by confirm_entry) and to the TAM and FAM models (a processed watch
list, profiles/<user>/watchlists/bounce.txt).

| | |
|---|---|
| Status | production (book-rules work, 11/24) |
| Language | C++ |
| Builds | `osa_bounce_list` -> cpp/bin/osa_bounce_list |
| Runs from | automate/osa_bounce_list.sh refresh (cron 20:45 weekdays) and picks (cron 09:05 weekdays) |
| Reads | var/osa_sip_run_cpp/premium_effective.json, 6 months of daily bars through cpp/bin/osa_fetch |
| Writes | var/osa_bounce/prospects.json / .csv, profiles/*/watchlists/bounce.txt, hot picks (osa_sip_picks add) |
| Development version | none yet (a new tool, not a port) |

A prospect: 2+ losing closes in a row down 3%+ together, or a one-day drop of 4%+ and 1.5x its ATR %, not more than
30% under its 100 day average. It leaves the list on a bounce (a close over the day before's high), a breakdown (15%+
under its close when added) or after 5 sessions.
