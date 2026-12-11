# osa_fetch

The SIP run's data fetching in C++: the Finviz Elite screens (universe, gainers, after hours), the free candidate sources (Nasdaq screener, Yahoo predefined screens, a seed list: --source nasdaq | yahoo | seed | none, auto = Finviz, then Nasdaq, then Yahoo), Alpaca SIP bars and the gainers scan, the Finviz profile table and the news database reader; the HTTP client (libcurl, keys from the environment only) the trader includes too.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_fetch` -> cpp/bin/osa_fetch |
| Runs from | osa_sip_driver (screens, bars) |
| Reads | var/stock_market_data, var/osa_sip/cache, screeners/sip/watchlists/sip_seed.txt (--source seed) |
| Writes | var/stock_market_data (the Finviz tables), var/osa_sip/finviz_gainers |
| Development version | osa_public cpp/osa_fetch (the same files) |

## Files

| File | What it is for |
|---|---|
| alpaca_bars.h | bars from Alpaca market data (feed sip; iex with the free data feeds), as the SIP |
| data_feeds.h | the paid / free data feeds switch (flags/data_feeds, OSA_DATA_FEEDS): osafeeds::mode(data_dir) |
| alpaca_gainers.h | the Alpaca SIP gainers scan (osa_sip/alpaca_gainers.py): |
| fetch_common.h | the C++ data fetchers' shared pieces: |
| finviz.h | Finviz Elite in C++ (get_market_data/finvizelite/client.py and |
| free_screens.h | the candidate sources without Finviz Elite (universe.py nasdaq / yahoo / seed, SOURCE_CHAINS): the Nasdaq screener API, the Yahoo screens through python/osa_yahoo yahoo_child screen, the seed list; the test fixtures (OSA_FETCH_HTTP_REPLAY / OSA_FETCH_HTTP_RECORD) |
| news_db.h | the SIP run's news from the OSA news database (no request): |
| osa_fetch.cpp | osa_fetch: the SIP run's data fetching in C++ (docs/automation/osa_sip_run_cpp.md, item 3); `osa_fetch table` (osa_prod only): one Finviz Elite table saved as get_finvizelite_stock_table.py saves it, for download_finvizfinance_table.sh |
| screens.h | the SIP run's screens in C++ (osa_sip/universe.py, |

## Build and test

    cmake --build cpp/build -j4 --target osa_fetch

Parity is tested in osa_public (the development side) before a change comes here. The free screens: automate/tests/run_osa_sip_features_tests.sh (recorded answers, byte for byte against the development universe).
