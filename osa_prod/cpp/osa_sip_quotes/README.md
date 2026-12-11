# osa_sip_quotes

The Finviz quote poller: the picks' quotes every 5 minutes into the quote store the SIP run's fallback bars read.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_sip_quotes` -> cpp/bin/osa_sip_quotes |
| Runs from | automate/osa_sip_quote_poller.sh (cron every 5 minutes 4:00-20:55) |
| Reads | screeners/sip/reports (the lists) |
| Writes | screeners/sip/quotes/<day>.csv |
| Development version | osa_public python/osa_sip/osa_sip/quotes.py |

## Files

| File | What it is for |
|---|---|
| osa_sip_quotes.cpp | osa_sip_quotes: the SIP quote poller in C++, the production twin of |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_quotes

Parity is tested in osa_public (the development side) before a change comes here.
