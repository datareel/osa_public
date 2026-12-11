# osa_sip_jobs

The SIP side jobs in C++: the light passes and nightly jobs around the SIP run (the run itself is cpp/osa_sip_driver).
The 5 minute gainer pickup (one Alpaca SIP gainers scan; a new top gainer the last full run did not analyze writes
wake.json and the SIP manager starts a full run) the bot toolkit's nightly level map, the hot picks command and the overnight
list (20:00-04:00). The C++ production versions of osa_public's python/osa_sip/osa_sip/fast_gainers.py,
bots/levels.py, picks.py and night_list.py (the Python stays the development version
and the reference).

| | |
|---|---|
| Status | production code: fast gainers runs from the SIP manager once it runs from osa_prod; the level map from cron |
| Language | C++17 |
| Builds | `osa_sip_fast_gainers`, `osa_sip_level_map`, `osa_sip_picks`, `osa_sip_night_list` -> cpp/bin |
| Runs from | the SIP manager's fast_gainers and night_list jobs (automate/osa_sip_fast_gainers.sh, osa_sip_night_list.sh); cron 20:45 / 09:20 (automate/osa_sip_level_map.sh); by hand (automate/osa_sip_picks.sh) |
| Reads | screeners/sip/reports/archive/inputs (the last run's manifest), var/osa_sip/cache/alpaca_assets.json, var/osa_sip_run_cpp premium / ETF files, Alpaca market data, Yahoo option chains (python/osa_yahoo) |
| Writes | var/osa_sip_manager/fast_gainers (state.json, wake.json), the asset cache, var/osa_sip_run_cpp/level_map.json, picks/ (requests.jsonl, active.json), the overnight list (reports, its HTML / chart / public copy, var/osa_sip/night) |
| Development version | osa_public git-server branch sip-side-jobs-cpp: python/osa_sip/osa_sip/fast_gainers.py, bots/levels.py, picks.py + tests/test_fast_gainers_cpp.py, test_level_map_cpp.py, test_picks_cpp.py, test_night_list_cpp.py |

## Files

| File | What it is for |
|---|---|
| levels.h | bots/levels.py: rows, ATRs, round numbers, option walls, a ticker's levels, the sweep table, the map |
| picks.h | picks.py: the request lines, the fold (manual over feeds, the manual remove's block), active.json, the folder lock |
| osa_sip_picks.cpp | the hot picks command: add / remove / list / expire, as osa_sip.picks main |
| night_list.h | night_list.py: candidates, the after-hours read, levels, the night's technical check, ranking, CSVs, HTML, quote history |
| night_chart.h | the overnight chart (charts.session_timeline 'night': one price ladder a pick) and its click map |
| osa_sip_night_list.cpp | the overnight list program: the broker view, the bars (Alpaca, Yahoo), the parity runner |
| osa_sip_level_map.cpp | the level map program: the group, the Alpaca / Yahoo fetch, build / show, the parity runner |
| fast_gainers.h | fast_gainers.py: the last run's symbols, the new gainers, one pass with its state / wake files and log lines |
| osa_sip_fast_gainers.cpp | the program: options, the session phase (early closes), the scan, exit 1 on a failed scan |

## Build and test

    cmake --build cpp/build --target osa_sip_fast_gainers -j4        # at nice 10 on the workstation
    # parity (osa_public branch sip-side-jobs-cpp, python/osa_sip):
    OSA_SIP_FAST_GAINERS_BIN=<osa_prod>/cpp/bin/osa_sip_fast_gainers python3 -m unittest tests.test_fast_gainers_cpp

## Notes

--scan-file and --now-us are test hooks only. The shared helpers (times, JSON in Python's forms) come from
cpp/osa_news_hot/nh_py.h.
