# cpp

The osa_prod C++ programs, their CMake build, and the vendored libraries. Every program builds into `cpp/bin/`.
Programs are added one at a time, each once its port is finished and tested in osa_public.

| | |
|---|---|
| Status | the DataReel 7.5 base, the selftest, the SIP trader (osa_trader) and the news hot list (osa_news_hot) |
| Language | C++17, built with `-ffp-contract=off` (bit-exact with the development versions) |
| Builds | `cmake -S cpp -B cpp/build && cmake --build cpp/build -j4` |

## Files

| File | What it is for |
|---|---|
| CMakeLists.txt | the build: DataReel 7.5 (64-bit engine, native types), the header-only libraries, every program |

## Directories

| Directory | What it is for |
|---|---|
| osa_learn_db/ | the learning object database (cpp/bin/osa_learn_db) |
| 3plibs/ | vendored libraries: DataReel 7.5, nlohmann/json |
| bin/ | the built programs (built on each node, never committed) |
| osa_core_eval/ | the SIP model's rule library header the trader includes |
| osa_fetch/ | the SIP run's screens, bars, profile table and news reader (cpp/bin/osa_fetch); the HTTP client the trader includes |
| osa_managers/ | the process managers (cpp/bin/osa_sip_manager, osa_sip_trader_manager), the news API stack, the news items and the NYSE calendar |
| osa_news_hot/ | the news hot list in C++ (cpp/bin/osa_news_hot): the news manager's hot list worker, facts cache, calibration |
| osa_regression_fit/ | reg_py.h: the Python behavior the ports need bit for bit |
| osa_selftest/ | the program that checks DataReel 7.5 works on a node |
| osa_sip_run/ | the SIP run's publish (cpp/bin/osa_sip_run); its shared headers the trader includes |
| osa_sip_jobs/ | the SIP side jobs in C++: the 5 minute gainer pickup (cpp/bin/osa_sip_fast_gainers) |
| osa_trader/ | the SIP trader in C++ (cpp/bin/osa_trader) |
| osa_keys/ | OSA's encrypted key store and the brokers' session tokens in it (cpp/bin/osa_keystore; the live key rule) |
| osa_ingest/ | database path, platform, record and replication-copy headers the SIP run includes (frozen copies) |
| osa_market/ | the bar store header osa_sip_run includes |
| osa_hold/ | the TAM / FAM hold plan engine and the TAM swing trades (cpp/bin/osa_tam_swing) |
| osamon/ | the C++ windows' shared model (no GUI) and views (wxWidgets); osamon/test_gui_start.sh starts every window |
| osa_journal_app/ | the OSA Journal window (cpp/bin/osa_journal_app; its data: osa_journal view / totals / note, osa_ops/journal_view.h) |
| osa_picks_app/ | the SIP picks window: technical checks, points, gate verdict, latest refusal and headlines (cpp/bin/osa_picks_app) |
| osa_settings/ | the settings windows (cpp/bin/osa_settings --window=sip / trader / api / news) and their C++ settings service (cpp/bin/osa_settings_service: checks, save, backup, change history, restore, impact) |
| osa_launcher/ | the app launcher (cpp/bin/osa_launcher, automate/osa_launcher.sh): tiles from the plain text automate/osa_launcher.example.cfg; GNOME menu entries: automate/osa_desktop_files.sh --install |
| osa_trader_flow/, osa_trades/, osa_manual_trade/, osa_regression/, osa_confidence/, osa_validation/, osa_sip/, osa_news/, osa_learn/, osa_cockpit/ | the C++ monitor and trade windows (moved from osa_public 11/23/2026: osa_prod is their only home; they need a static wxWidgets 3.3, else the build skips them) |
| osa_fam_report/ | the FAM company reports and the fundamentals summary (osa_fam_hold full runs; cpp/bin/osa_fam_report alone) |
| osa_tam_report/ | the TAM detailed reports: every ticker's analysis, CSV files and page, the summary, the watch list reports (cpp/bin/osa_tam_report) |
| osa_market_feed/ | the core engine's bar feeder (cpp/bin/osa_market_feed) |
| osa_market_regime/ | the shared market regime (cpp/bin/osa_market_regime) |
| osa_macro/ | the macro events (CPI / FOMC calendar, readings, surprise scale, events.json; cpp/bin/osa_macro), the header the trader, the SIP driver and the hold helper share |
| osa_market_reader/ | the yfinance child's reads from Alpaca + Finviz Elite (cpp/bin/osa_market_reader; yahoo_child.h asks it first) |
| osa_news_db/ | the news database object layer headers the forecast cone database uses |
| osa_sip_cone/ | the forecast cone and its object database (cpp/bin/osa_sip_cone, osa_forecast_db) |
| osa_sip_driver/ | one SIP run from the screens to the publish (cpp/bin/osa_sip_driver) |
| osa_sip_inputs/ | the SIP run inputs gather (cpp/bin/osa_sip_inputs; in process in the driver) |
| osachart/ | the cairo base map of the cone charts |
| osa_asset_names/ | the trader's ETF guard name cache (cpp/bin/osa_asset_names) |
| osa_calendar/ | early closes for the cron lines (cpp/bin/osa_calendar) |
| osa_news_calendar/ | the news calendar branch input: FOMC / BEA / Census schedules, Finnhub, FRED -> news/calendar/<day>/calendar.jsonl (cpp/bin/osa_news_calendar) |
| osa_premium_list/ | the nightly premium list (cpp/bin/osa_premium_list) |
| osa_legacy_readers/ | the legacy screeners' readers (cpp/bin/read_finviz_stocks_list, read_sar_macd_data, read_trend_forecast) |
| osa_sip_nextday/ | the next-day runner scan (cpp/bin/osa_sip_nextday) |
| osa_sip_validate/ | the SIP day trade validation and confidence model (cpp/bin/osa_sip_validate) |
| osa_sip_quotes/ | the Finviz quote poller (cpp/bin/osa_sip_quotes) |
| osa_ops/ | operations jobs: the stale-list alarm, the outcome labels (cpp/bin/osa_list_alarm, osa_outcome_labels) |
| osa_cores/ | the SIP core registry, environments, gates and promotion (cpp/bin/osa_core; cores.h is shared with the trader and the managers) |
| osa_analogs/ | the setup analogs: the corpus, the walk-forward study and one bar's analogs from the pattern database's candles (cpp/bin/osa_analogs) |

## Build and test

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 10 cmake --build cpp/build -j4
    cpp/bin/osa_selftest
    OSA_UPLOAD=0 OSAdata=<scratch root> automate/osa_trader.sh status --mode dry_run

## Notes

Never overwrite a running binary in place: build, then rename the new file into `cpp/bin`.
