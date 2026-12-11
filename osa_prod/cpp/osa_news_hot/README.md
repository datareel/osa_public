# osa_news_hot

The news hot list in C++: new items rated explode / up_lot / down_lot / dumped about a liquid stock go on the hot
list, each gets the instant check (chart, volume after the news, options note, facts, a recent offering), a checked
up item wakes the SIP trader and asks the SIP manager for a run, closed-market items are checked again and made fresh
at 20:00 (the night session) and at the 4:00 open, and every minute the runner detector writes news/hot/runners.json
for the trader's runner mode. Plus the nightly facts cache and the rating calibration. The C++ production version of
osa_public's python/osa_news/osa_news hot.py, check.py, bars.py, options.py, runners.py, watch.py, facts.py,
calibrate.py, reader.py (news_for), cpp_worker.py and the NewsManager hot methods (manager.py); those stay the
development versions and the reference. Yahoo is read through python/osa_yahoo (yfinance); Alpaca with libcurl.

| | |
|---|---|
| Status | production code, not yet run by cron (the switch from osa_public's Python is an install step) |
| Language | C++17 (headers + one program) |
| Builds | `osa_news_hot` -> cpp/bin/osa_news_hot |
| Runs from | the news manager (`osa_news_hot worker`, the hot list worker's JSON lines protocol); automate/osa_news.sh hot / facts / calibrate and the operator commands fetch / show / status / apis / check / rate / keys / rebuild |
| Reads | news/hot, news/facts, news/calibration, db/news (store, by_symbol, sec), the Finviz tables (the profile table for the float fill), screeners/sip/gainers/history, sip_candidates.csv, the SIP lists and movers, trading/ ledgers, TAM / FAM reports, profiles watch lists, var/osa_fam/fundamentals, learn/priors |
| Writes | news/hot (hot_list.json, events.jsonl, trader_wake, wake_dedupe.json, runners.json), news/facts/facts.json, news/calibration, var/osa_sip_manager/control (a 'run' ask), var/hot_reload |
| Development version | osa_public git-server branch news-hot-cpp: python/osa_news/osa_news + the parity tests python/osa_news/tests/test_news_hot_cpp.py, test_news_hot_worker_cpp.py |

## Files

| File | What it is for |
|---|---|
| calibrate.h | calibrate.py: each rating's / rule's hit rate on the reaction day, calibrated confidences, report.txt, the daily bar cache |
| check.h | check.py + bars.py + options.py + reader.news_for: the instant check, its minute bars, options note, store / apply |
| exact_mean.h | statistics.mean of floats exactly as CPython (an exact sum, one rounding) |
| facts_cache.h | facts.py: the Facts reader (reload timing, company names), the FAM fundamentals row, the nightly facts cache build; since 12/08/2026 (C++ only) the SIP gainers of the last 10 sessions read first and the float fill: float_shares for every listing from the newest Finviz profile table (var/stock_market_data/finvizelite_profile_stock_table_*.csv, written by the SIP run), then shares_outstanding, each marked float_from (yahoo, fam, finviz_profile, shares_outstanding) and float_as_of (tests: automate/tests/run_osa_facts_float_tests.sh) |
| nh_py.h | the Python behavior the port needs: microsecond times, ISO parsing, US Eastern, JSON in Python's forms, paths |
| news_ops.h | cli.py, fetch.py, reader.py, keys.py status, framework.py describe / write_settings: the operator commands of osa_news.sh (fetch, show, status, apis [--init], check, rate, keys, rebuild); OSA_NEWS_HTTP_FIXTURES / OSA_NEWS_FAKE_NOW for the tests |
| hot.h | hot.py: the hot list (qualify, add, story copies), read_hot, requeue, refilter, the run probability (learn priors) |
| osa_news_hot.cpp | the program: worker / hot / facts / calibrate / rules (the parity runner) / the news_ops.h commands |
| runners.h | runners.py + watch.py: the runner detector and the news manager's watch list |
| worker.h | cpp_worker.py + the NewsManager hot methods: adds, checks, wakes and their dedupe, queue passes, rechecks, detector |

## Build and test

    cmake --build cpp/build --target osa_news_hot -j4        # at nice 10 on the workstation
    # parity (from an osa_public checkout of branch news-hot-cpp, python/osa_news):
    OSA_NEWS_HOT_BIN=<osa_prod>/cpp/bin/osa_news_hot python3 -m unittest tests.test_news_hot_cpp tests.test_news_hot_worker_cpp
    # the operator commands (and osa_news_learn --queue / --csv): outputs recorded from osa_public's Python, offline
    automate/tests/run_osa_news_ops_tests.sh

## Notes

The worker speaks the protocol of osa_public's cpp_worker.py, so the C++ news manager runs it by pointing its worker
command at `osa_news_hot worker` (the news manager's move to osa_prod). OSA_NEWS_HOT_FAKE_IO / OSA_NEWS_HOT_FAKE_CLOCK
are test hooks only (canned reads, the tick's clock). Parity found no Python bug to keep.
