# osa_sip_driver

One SIP run in C++, from the screens to the published lists: the production twin of osa_public's Python run glue
(cli.main + cli.production_cpp + pipeline.run with every C++ switch on), which stays the development version.
The SIP manager starts it for every run through automate/run_osa_sip_model.sh -> automate/osa_sip_screener.sh.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_sip_driver` -> cpp/bin/osa_sip_driver |
| Runs from | the SIP manager (automate/osa_sip_manager.sh), each run |
| Reads | var/osa_core_engine/main/params.json, var/osa_sip_run_cpp (ETF / premium lists, switches), news/, picks/, var/market_regime, var/stock_market_data |
| Writes | screeners/sip (lists, public pages, gainers / losers side files, validation/finviz_check), var/osa_sip_run_cpp/driver/<stamp> (the work folder, 20 kept), var/osa_sip_run_cpp/production.jsonl, var/osa_sip/cache (bars1m, news_stack), the news database (direct fetch) |
| Development version | osa_public python/osa_sip/osa_sip (cli, pipeline, runner, public, finviz_picks) |

## Files

| File | What it is for |
|---|---|
| osa_sip_driver.cpp | the run: lock, progress, settings, screens, select, bars (Yahoo child and quote store backups), news, gather, pool, publish, public pages, Finviz check |
| driver_records.h | the settings record (generated defaults + the run's options) and the records: model params, ETFs, premium list, employees, crowdfunding, market regime |
| driver_news.h | the direct news fetch of the symbols the news manager does not cover (30 s budget) into the news database and the SIP cache |
| driver_finviz_check.h | the standing Finviz check and the hot picks feed after each publish (finviz_picks.after_run); by hand: --finviz-picks-run, the offline --finviz-picks-replay (automate/osa_sip_finviz_picks.sh) |
| sip_public.h | the open website's public SIP pages and their scrubbed charts (public.py + public_charts.py) |
| osa_sip_etf_list.cpp | the nightly day trade ETF list (cpp/bin/osa_sip_etf_list: osa_fetch daily bars -> osa_sip_run --etf-list -> etf_effective.json) |
| osa_premium_inputs.cpp | the premium list's inputs (cpp/bin/osa_premium_inputs: the params and the newest run's universe) |
| sip_settings_defaults.h | GENERATED in osa_public (cpp/osa_sip_driver/gen_sip_settings.py): the settings defaults, the option table, the model params defaults |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_driver
    cpp/bin/osa_sip_driver --print-settings      # the settings record a run would use now

The settings parity gate runs here (automate/tests/run_osa_sip_settings_parity.sh); the driver's features are tested
by automate/tests/run_osa_sip_features_tests.sh. osa_public no longer has the driver_cpp records / replay / export
gate; `--offline DIR` still runs on a recorded inputs folder (offline.json, the screens, hot / picks entries, the bar
files) kept from an earlier export.

## Notes

Exit codes: 0 ok, 1 failed (nothing published), 2 published with failed tickers, 3 busy, 64 usage, 130 stopped.
OSA_PUBLIC_FRAGMENTS=off skips the public pages; OSA_FINVIZ_CHECK=off the Finviz check; OSA_SIP_CACHE=off the direct
news fetch.
