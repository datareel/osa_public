# osa_market_feed

The core engine's bar feeder in C++: the C++ production version of osa_public's python/osa_sip/osa_sip/market_feed.py
(the Python stays the development version and the reference). It keeps the SIP symbols' bars and per-ticker inputs
flowing to the engine: cpp/bin/osa_market --follow upserts its feed lines into the DataReel bar store and the
evaluators (cpp/bin/osa_core_eval) re-read its inputs.json.

| | |
|---|---|
| Status | production code: the engine's "feed" process (automate/osa_core_engine.sh start feed / ensure) |
| Language | C++17 |
| Builds | `osa_market_feed` -> cpp/bin |
| Runs from | automate/osa_core_engine.sh (cron ensure every minute and @reboot) |
| Reads | screeners/sip/reports/sip_candidates.csv, sip_movers_{pre,regular,post}.csv, market/inputs/extra_symbols.txt, Alpaca SIP bars (Yahoo backup through python/osa_yahoo), var/stock_market_data Finviz profile tables (profile switch var/osa_sip_run_cpp/profile.<core>), var/osa_sip/cache info + news_stack, the news database |
| Writes | market/feed/<day>/bars.jsonl, market/feed/state.json, market/inputs/inputs.json |
| Development version | osa_public python/osa_sip/osa_sip/market_feed.py |

## Files

| File | What it is for |
|---|---|
| osa_market_feed.cpp | the feeder: symbols, daily backfill + recent bars, 5 minute bars, inputs, the poll loop |

## Notes

Differences from the Python feeder: a symbol the news manager does not cover is fetched the way the SIP run does it
(all such symbols at once within 30 s, osa_sip_driver/driver_news.h; the Python feeder asks them one at a time), and
the Yahoo bar backup asks per symbol (yfinance's bulk download in Python). Parity 11/18 on copies of the live data:
one full pass of 143 symbols, the same 113,045 bar lines (0 differences), 5 s against 9.5 min; inputs 107 of 140
symbols identical, the rest news counts of directly fetched symbols (Python's pass took 15 minutes, so its fetches came
later and one symbol at a time); `--inputs-only` runs one inputs pass for such checks.
