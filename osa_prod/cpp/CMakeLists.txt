# CMake build for osa_prod, the OSA production programs (C++ only).
#
# Builds the vendored DataReel 7.5 library (3plibs/datareel, the final release; see 3plibs/datareel/VENDORED.txt)
# and every osa_prod program into cpp/bin. Programs are added here one at a time as each port is finished and
# tested in osa_public (the development side).
#
#   cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
#   cmake --build cpp/build -j4
#   cpp/bin/osa_selftest            # the DataReel 7.5 check: database, B-tree, vector index
#
# On the workstation, builds run at nice 10 with -j4 (the load rule). Binaries are built on each node and never
# committed. A running binary is never overwritten in place: build, then rename into cpp/bin.

cmake_minimum_required(VERSION 3.16)
project(osa_prod CXX C)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
# OSA_BIN_DIR: where the programs go (default cpp/bin). automate/osa_update.sh builds into a staging folder and moves
# each changed binary in (cp X.new + mv), so a build never writes over a running program.
set(OSA_BIN_DIR "${CMAKE_CURRENT_SOURCE_DIR}/bin" CACHE PATH "where the built programs go")
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${OSA_BIN_DIR})

# No fused multiply-add anywhere: a contracted expression changes the last bit, and the ports must match the
# Python development versions bit for bit
add_compile_options(-ffp-contract=off)

# 12/04/2026 (security + disk): hardened builds, as RHEL builds its own packages. Stack protector, FORTIFY_SOURCE
# (checked libc calls), stack clash protection, CET, position independent executables, full RELRO. None of these
# changes a floating point result. Unused sections are dropped at link time and the binaries are stripped of their
# symbol tables (no debug info is built in Release), which shrinks cpp/bin. -DOSA_HARDEN=OFF builds as before.
option(OSA_HARDEN "hardened, section-collected, stripped Release binaries" ON)
if(OSA_HARDEN AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
  add_compile_options(-fstack-protector-strong -fstack-clash-protection -fcf-protection
                      -ffunction-sections -fdata-sections
                      "$<$<NOT:$<CONFIG:Debug>>:-D_FORTIFY_SOURCE=2>")
  set(CMAKE_POSITION_INDEPENDENT_CODE ON)
  include(CheckPIESupported)
  check_pie_supported()
  add_link_options(-Wl,-z,relro,-z,now -Wl,--gc-sections "$<$<CONFIG:Release>:-s>")
endif()

# DataReel 7.5: the 64-bit database engine and native types (the layout every OSA database is created with)
set(DATAREEL_64BIT_DATABASE ON CACHE BOOL "" FORCE)
set(DATAREEL_NATIVE_TYPES ON CACHE BOOL "" FORCE)
set(DATAREEL_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(GXREPL_TEST_HOOKS OFF CACHE BOOL "" FORCE)
add_subdirectory(3plibs/datareel datareel EXCLUDE_FROM_ALL)

# Header-only third party libraries
add_library(osa_third_party INTERFACE)
target_include_directories(osa_third_party INTERFACE 3plibs/third_party)

# osa_selftest: DataReel 7.5 works on this node (a database record, a B-tree, a vector index)
add_executable(osa_selftest osa_selftest/osa_selftest.cpp)
target_link_libraries(osa_selftest PRIVATE DataReel::datareel)

# ---- the SIP trader (C++ port of osa_public's broker/, tested there against the Python development version) ----
find_package(PkgConfig REQUIRED)
find_package(Threads REQUIRED)
find_package(CURL REQUIRED)
pkg_check_modules(OSA_PCRE2 REQUIRED IMPORTED_TARGET libpcre2-8)
pkg_check_modules(OSA_EXPAT REQUIRED IMPORTED_TARGET expat)
pkg_check_modules(OSA_CRYPTO REQUIRED IMPORTED_TARGET libcrypto zlib)

# osa_keys: OSA's encrypted key store (a port of OOA's src/keys, 12/10/2026: EPDB through epdb_auth_tool; KMS / vault /
# command / smart card unlock), the key source (the live key rule) and the broker session tokens (docs/keys.md)
add_library(osa_keys STATIC osa_keys/sysutil.cpp osa_keys/keystore.cpp osa_keys/unlock.cpp osa_keys/key_source.cpp)
target_include_directories(osa_keys PUBLIC osa_keys)
target_link_libraries(osa_keys PUBLIC osa_third_party)
target_compile_options(osa_keys PRIVATE -Wall -Wextra)
# osa_keystore: the key store's command line (init, set, list, check, token status|import|verify|rm, kms, smartcard)
add_executable(osa_keystore osa_keys/keys_cmd.cpp)
target_link_libraries(osa_keystore PRIVATE osa_keys PkgConfig::OSA_CRYPTO)
# osa_keys_test: the store on scratch databases (osa_keys/tests; run_osa_keys_tests.sh)
add_executable(osa_keys_test osa_keys/tests/test_keys.cpp)
target_include_directories(osa_keys_test PRIVATE osa_keys/tests)
target_link_libraries(osa_keys_test PRIVATE osa_keys)

# the news item store and the news API stack (the toxicity check's headline APIs)
add_library(osa_news_items STATIC osa_managers/news_items.cpp osa_managers/news_store.cpp)
target_include_directories(osa_news_items PUBLIC osa_managers)
target_link_libraries(osa_news_items PUBLIC osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO)
add_library(osa_news_apis STATIC osa_managers/news_apis.cpp osa_managers/news_http.cpp osa_managers/news_feed.cpp
            osa_managers/news_email.cpp)
target_link_libraries(osa_news_apis PUBLIC osa_news_items CURL::libcurl PkgConfig::OSA_EXPAT Threads::Threads
                      DataReel::datareel)   # the email API: gxsIMAPClient (12/02/2026)

# osa_trader: cycle / fast / flatten / night / manual / report / fillcheck / status / check / goal / kill and the
# window's read-only views; Webull in C++ (broker_webull.h), Yahoo-style reads through osa_market_reader (yfinance backup)
add_executable(osa_trader osa_trader/osa_trader.cpp)
target_include_directories(osa_trader PRIVATE osa_cores osa_trader osa_analogs osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_trader PRIVATE osa_keys osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl ZLIB::ZLIB Threads::Threads)
# osa_macro: the macro events command line (osa_macro/macro.h: the CPI / FOMC calendar, readings, events.json;
# automate/osa_macro.sh); osa_macro_parity: the macro code (calendar, scale, the trader's macro gate, the hold advice)
# on recorded cases for automate/tests/run_osa_macro_tests.sh
add_executable(osa_macro osa_macro/osa_macro.cpp)
target_include_directories(osa_macro PRIVATE osa_macro osa_trader osa_regression_fit osa_fetch)
target_link_libraries(osa_macro PRIVATE osa_third_party CURL::libcurl)
add_executable(osa_macro_parity osa_macro/macro_parity.cpp)
target_include_directories(osa_macro_parity PRIVATE osa_macro osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_macro_parity PRIVATE osa_third_party PkgConfig::OSA_PCRE2)
# The parity harnesses of the trader's rules (osa_public's python/osa_sip/tests/test_trader_*_cpp.py run them against
# the Python, the development version): osa_trader_rules, one rule call per JSON line (strategy.h, planner.h,
# plan_rules.h, risk.h, ...); osa_tox_sources_rules, the toxicity pull sources on canned answers. The trader itself
# calls the headers directly.
add_executable(osa_trader_rules osa_trader/osa_trader_rules.cpp)
target_include_directories(osa_trader_rules PRIVATE osa_cores osa_trader osa_analogs osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_trader_rules PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl ZLIB::ZLIB Threads::Threads)
add_executable(osa_tox_sources_rules osa_trader/tox_sources_rules.cpp)
target_include_directories(osa_tox_sources_rules PRIVATE osa_cores osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_tox_sources_rules PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
# osa_similar: similar past setups from the learning database (osa_trader/similar.h, read only; automate/osa_similar.sh)
add_executable(osa_similar osa_trader/osa_similar.cpp)
target_include_directories(osa_similar PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_similar PRIVATE osa_third_party PkgConfig::OSA_PCRE2 Threads::Threads)
# osa_broker_alpaca_test: offline tests of the Alpaca broker (osa_trader/broker_alpaca.h; fake transport, no keys)
add_executable(osa_broker_alpaca_test osa_trader/broker_alpaca_test.cpp)
target_include_directories(osa_broker_alpaca_test PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_broker_alpaca_test PRIVATE osa_keys osa_third_party CURL::libcurl)
# osa_webull_test: the C++ Webull broker against the Python SDK broker it replaced (recorded fixtures, offline)
add_executable(osa_webull_test osa_trader/webull_test.cpp)
target_include_directories(osa_webull_test PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_webull_test PRIVATE osa_keys osa_third_party CURL::libcurl PkgConfig::OSA_CRYPTO)
# osa_live_switch_test: the live / paper switch, the typed confirm, halt, the gate's throttles and its log
# (osa_trader/live_switch.h; scratch folder, no network, no key; automate/tests/run_osa_live_switch_tests.sh)
add_executable(osa_live_switch_test osa_trader/live_switch_test.cpp)
target_include_directories(osa_live_switch_test PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_live_switch_test PRIVATE osa_third_party)
# osa_agent_test: the AI agent core's decision reader (osa_trader/agent.h) on one case (run_osa_agent_core_tests.sh)
add_executable(osa_agent_test osa_trader/agent_test.cpp)
target_include_directories(osa_agent_test PRIVATE osa_cores osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_agent_test PRIVATE osa_third_party PkgConfig::OSA_PCRE2 CURL::libcurl)
# osa_hold_trader: the TAM / FAM hold trader (osa_trader/hold_trader.h; automate/osa_hold_trader.sh): the top 10 plans on
# each hold core's own virtual account; `script` is the parity driver (automate/tests/run_osa_hold_trader_tests.sh)
add_executable(osa_hold_trader osa_trader/osa_hold_trader.cpp)
target_include_directories(osa_hold_trader PRIVATE osa_cores osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_hold_trader PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl)
# osa_hold_agent: a Claude_AI hold core's agent at one decision point (osa_trader/hold_agent.h + agent_runner.h;
# automate/osa_hold_trader.sh agent)
add_executable(osa_hold_agent osa_trader/osa_hold_agent.cpp)
target_include_directories(osa_hold_agent PRIVATE osa_cores osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_hold_agent PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl)
# osa_core_agent: the AI agent core's agent at one decision point (osa_trader/agent_runner.h; automate/osa_core_agent.sh)
add_executable(osa_core_agent osa_trader/osa_core_agent.cpp)
target_include_directories(osa_core_agent PRIVATE osa_cores osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_core_agent PRIVATE osa_third_party PkgConfig::OSA_PCRE2 CURL::libcurl)
# osa_quota_core_test: the core the personal quota acts in (personal_quota.h quota_core; run_osa_china_timing_tests.sh)
add_executable(osa_quota_core_test osa_trader/quota_core_test.cpp)
target_include_directories(osa_quota_core_test PRIVATE osa_cores osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_quota_core_test PRIVATE osa_third_party PkgConfig::OSA_PCRE2 CURL::libcurl)
# osa_alert_pipe_test: the trader's default alert pipe (osa_trader/alert_pipe.h; run_osa_trader_alert_tests.sh)
add_executable(osa_alert_pipe_test osa_trader/alert_pipe_test.cpp)
target_include_directories(osa_alert_pipe_test PRIVATE osa_trader)
# osa_broker_oauth_test: offline tests of the OAuth brokers (broker_http.h, broker_schwab.h, broker_tradestation.h)
add_executable(osa_broker_oauth_test osa_trader/broker_oauth_test.cpp)
target_include_directories(osa_broker_oauth_test PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_broker_oauth_test PRIVATE osa_keys osa_third_party CURL::libcurl)
# osa_broker_login: the browser login of the OAuth brokers (Schwab, TradeStation), run by the account owner
add_executable(osa_broker_login osa_trader/osa_broker_login.cpp)
target_include_directories(osa_broker_login PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_broker_login PRIVATE osa_keys osa_third_party CURL::libcurl)

# osa_sip_trader_manager: the SIP trader's process manager (cycle every 5 minutes, fast passes while something is held
# or working, the scheduled flattens, the overnight passes), running automate/osa_trader.sh; the same source builds
# osa_public's SIP and regression managers (mains.cpp, OSAM_KIND), only the trader's is built here
add_library(osa_managers_lib STATIC osa_managers/mgr_core.cpp osa_managers/sip_manager.cpp osa_managers/trader_manager.cpp
            osa_managers/regression_manager.cpp osa_managers/hold_manager.cpp osa_managers/news_plan.cpp osa_managers/replay.cpp)
target_include_directories(osa_managers_lib PUBLIC osa_managers)
target_link_libraries(osa_managers_lib PUBLIC osa_third_party Threads::Threads)
add_executable(osa_sip_trader_manager osa_managers/mains.cpp)
target_compile_definitions(osa_sip_trader_manager PRIVATE OSAM_KIND=2)
target_link_libraries(osa_sip_trader_manager PRIVATE osa_managers_lib)
target_include_directories(osa_sip_trader_manager PRIVATE osa_cores osa_trader osa_regression_fit)

# osa_hold_manager: the OSA TAM / FAM process manager (--model tam|fam): every core's full and follow runs
add_executable(osa_hold_manager osa_managers/mains.cpp)
target_compile_definitions(osa_hold_manager PRIVATE OSAM_KIND=5)
target_link_libraries(osa_hold_manager PRIVATE osa_managers_lib)
# osa_ai_keys_test: the managers' AI keys (ai_keys.h, 12/11 D3) on made-up values: out of the manager's environment,
# none for a non-agent child, the one key for an api-backend agent job (automate/tests/run_osa_ai_keys_env_tests.sh)
add_executable(osa_ai_keys_test osa_managers/ai_keys_test.cpp)
target_link_libraries(osa_ai_keys_test PRIVATE osa_managers_lib)

# osa_news_hot: the news hot list (the news manager's hot list worker, the instant check, the runner detector, the watch
# list) and the nightly facts cache / rating calibration (automate/osa_news.sh facts | calibrate); Yahoo through
# osa_market_reader (python/osa_yahoo, yfinance, the backup); the news operator commands of osa_news.sh (fetch, show,
# status, apis, check, rate, keys, rebuild: osa_news_hot/news_ops.h) over the news API stack and the store
add_executable(osa_news_hot osa_news_hot/osa_news_hot.cpp)
target_include_directories(osa_news_hot PRIVATE osa_news_hot osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_news_hot PRIVATE osa_news_apis osa_news_items osa_managers_lib osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
# osa_pm_trigger_test: the 1-minute trigger's rule and the movers file reader on canned bars (no network)
add_executable(osa_pm_trigger_test osa_news_hot/pm_trigger_test.cpp)
target_include_directories(osa_pm_trigger_test PRIVATE osa_news_hot osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_pm_trigger_test PRIVATE osa_news_apis osa_news_items osa_managers_lib osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
# osa_news_learn: the nightly news runner-learning job (11/19/2026, the C++ port of osa_public osa_news.sh learn):
# runners / signals / misses / false alarms / closed-market priors / trends / phrases under $OSA_DATA/learn
add_executable(osa_news_learn osa_news_learn/osa_news_learn.cpp)
target_include_directories(osa_news_learn PRIVATE osa_news_learn osa_news_hot osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_news_learn PRIVATE osa_news_items osa_managers_lib osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl ZLIB::ZLIB Threads::Threads)

# ---- the SIP run (C++ ports of osa_public's SIP run, tested there against the Python development version) ----
pkg_check_modules(SIP_RUN_CAIRO REQUIRED IMPORTED_TARGET pangocairo cairo)

# osa_sip_run: one run inputs folder -> the run's lists, CSVs, HTML and charts (the publish), and the bar pool stage
add_executable(osa_sip_run osa_sip_run/osa_sip_run.cpp)
target_include_directories(osa_sip_run PRIVATE osa_sip_run osa_core_eval osa_market osa_ingest)
target_link_libraries(osa_sip_run PRIVATE DataReel::datareel osa_third_party PkgConfig::SIP_RUN_CAIRO)

# osa_market_reader: the yfinance child's reads (python/osa_yahoo/yahoo_child.py: same argv, same JSON) from Alpaca
# market data and Finviz Elite; cpp/osa_trader/yahoo_child.h asks it first, the yfinance child is the backup
add_executable(osa_market_reader osa_market_reader/osa_market_reader.cpp)
target_include_directories(osa_market_reader PRIVATE osa_fetch)
target_link_libraries(osa_market_reader PRIVATE osa_third_party CURL::libcurl)
# osa_market_reader_test: yahoo_child.h's source order (reader / yfinance, the data feeds switch) against fake children
add_executable(osa_market_reader_test osa_market_reader/osa_market_reader_test.cpp)
target_include_directories(osa_market_reader_test PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_market_reader_test PRIVATE osa_third_party CURL::libcurl PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO Threads::Threads)

# osa_fetch: Finviz Elite screens, Alpaca SIP bars and scans, the Finviz profile table, the news database reader
add_executable(osa_fetch osa_fetch/osa_fetch.cpp)
target_include_directories(osa_fetch PRIVATE osa_fetch osa_sip_run)
target_link_libraries(osa_fetch PRIVATE osa_third_party CURL::libcurl)

# osa_sip_inputs: the run inputs folder from files on disk (select, hot list, news, profile table, corrections)
add_executable(osa_sip_inputs osa_sip_inputs/osa_sip_inputs.cpp)
target_include_directories(osa_sip_inputs PRIVATE osa_sip_inputs osa_fetch osa_sip_run)
target_link_libraries(osa_sip_inputs PRIVATE osa_third_party CURL::libcurl)

# osa_market_regime: the shared market regime (the S&P 500 drawdown state), the run's record and the nightly refresh
add_executable(osa_market_regime osa_market_regime/osa_market_regime.cpp)
target_link_libraries(osa_market_regime PRIVATE osa_third_party)

# osa_bounce_list: the multi-day bounce prospects (premium stocks after losing days) for the SIP picks, TAM and FAM
add_executable(osa_bounce_list osa_bounce_list/osa_bounce_list.cpp)
target_link_libraries(osa_bounce_list PRIVATE osa_third_party)

# osa_core_scoreboard: every core's trades side by side (by market state, time of day, book), recommend only
add_executable(osa_core_scoreboard osa_core_scoreboard/osa_core_scoreboard.cpp)
target_link_libraries(osa_core_scoreboard PRIVATE osa_third_party)

# osa_sip_cone / osa_forecast_db: the forecast cone osa_sip_run starts after a publish, and its object database
add_library(osa_chart STATIC osachart/chart_basemap.cpp)
target_include_directories(osa_chart PUBLIC osachart)
target_link_libraries(osa_chart PUBLIC PkgConfig::SIP_RUN_CAIRO)
add_executable(osa_sip_cone osa_sip_cone/osa_sip_cone.cpp)
target_include_directories(osa_sip_cone PRIVATE osa_sip_cone osa_news_db osa_ingest)
target_link_libraries(osa_sip_cone PRIVATE DataReel::datareel osa_third_party osa_chart)
add_executable(osa_forecast_db osa_sip_cone/osa_forecast_db.cpp)
target_include_directories(osa_forecast_db PRIVATE osa_sip_cone osa_news_db osa_ingest osa_oodb)
# zlib: the days on the replication root are gzipped (osa_oodb/osa_dayrepl.h)
find_package(ZLIB REQUIRED)
target_link_libraries(osa_forecast_db PRIVATE DataReel::datareel osa_third_party ZLIB::ZLIB)
# osa_forecast_score: the cone scores, calibration and Calibration Score (score.py's twin; cron every 5 minutes)
add_executable(osa_forecast_score osa_sip_cone/osa_forecast_score.cpp)
target_include_directories(osa_forecast_score PRIVATE osa_sip_cone osa_regression_fit)
target_link_libraries(osa_forecast_score PRIVATE osa_third_party)
# osa_forecast_fit: the cone model fit with the walk-forward head selection (fit.py's twin; cron 20:35)
add_executable(osa_forecast_fit osa_sip_cone/osa_forecast_fit.cpp)
target_include_directories(osa_forecast_fit PRIVATE osa_sip_cone osa_regression_fit)
target_link_libraries(osa_forecast_fit PRIVATE osa_third_party Threads::Threads)
# osa_forecast_tool: the cone's diagnostics (osa_public osa_forecast.py show / bars; automate/osa_forecast.sh)
add_executable(osa_forecast_tool osa_sip_cone/osa_forecast_tool.cpp)
target_include_directories(osa_forecast_tool PRIVATE osa_sip_cone osa_trader osa_regression_fit osa_fetch)
target_link_libraries(osa_forecast_tool PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads ZLIB::ZLIB)

# osa_sip_driver: one SIP run from the screens to the publish (settings + records, screens, select, bars, the direct
# news fetch, the gather, the pool, osa_sip_run, the public pages, the Finviz hot picks feed and check)
add_executable(osa_sip_driver osa_sip_driver/osa_sip_driver.cpp)
target_include_directories(osa_sip_driver PRIVATE osa_sip_driver osa_sip_inputs osa_trader osa_regression_fit osa_managers
                           osa_core_eval osa_sip_run osa_fetch osa_sip_jobs osa_news_hot)
target_link_libraries(osa_sip_driver PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO
                      CURL::libcurl Threads::Threads PkgConfig::SIP_RUN_CAIRO)

# osa_sip_manager: the SIP run's process manager (every run 4:00-20:00 on the tiered cadence), running
# automate/run_osa_sip_model.sh -> osa_sip_driver
add_executable(osa_sip_manager osa_managers/mains.cpp)
target_compile_definitions(osa_sip_manager PRIVATE OSAM_KIND=1)
target_include_directories(osa_sip_manager PRIVATE osa_cores osa_trader osa_regression_fit)
target_link_libraries(osa_sip_manager PRIVATE osa_managers_lib)
# the SIP side jobs (osa_public osa_sip fast_gainers.py, ...): osa_sip_fast_gainers, the 5 minute gainer pickup the SIP
# manager runs between the full runs (automate/osa_sip_fast_gainers.sh)
add_executable(osa_sip_fast_gainers osa_sip_jobs/osa_sip_fast_gainers.cpp)
target_include_directories(osa_sip_fast_gainers PRIVATE osa_sip_jobs osa_news_hot osa_trader osa_regression_fit osa_managers osa_fetch)
target_link_libraries(osa_sip_fast_gainers PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
# osa_sip_level_map: the bot toolkit's nightly level map (automate/osa_sip_level_map.sh, cron 20:45 / 09:20)
add_executable(osa_sip_level_map osa_sip_jobs/osa_sip_level_map.cpp)
target_include_directories(osa_sip_level_map PRIVATE osa_sip_jobs osa_news_hot osa_trader osa_regression_fit osa_managers osa_fetch osa_sip_run)
target_link_libraries(osa_sip_level_map PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
# osa_sip_picks: hot picks from the command line (automate/osa_sip_picks.sh)
add_executable(osa_sip_picks osa_sip_jobs/osa_sip_picks.cpp)
target_include_directories(osa_sip_picks PRIVATE osa_sip_jobs osa_news_hot osa_trader osa_regression_fit)
target_link_libraries(osa_sip_picks PRIVATE osa_third_party)
# osa_pattern_study: the walk-forward pattern study (osa_public osa_patterns.py study): patterns/edges.json, edge_patterns.json
add_executable(osa_pattern_study osa_patterns/osa_pattern_study.cpp)
target_include_directories(osa_pattern_study PRIVATE osa_trader osa_regression_fit)
target_link_libraries(osa_pattern_study PRIVATE osa_third_party PkgConfig::OSA_PCRE2 ZLIB::ZLIB)
# osa_patterns_tool: the pattern database's operator commands (osa_public osa_patterns.py catalog / show / signal)
add_executable(osa_patterns_tool osa_patterns/osa_patterns_tool.cpp)
target_include_directories(osa_patterns_tool PRIVATE osa_trader osa_regression_fit)
target_link_libraries(osa_patterns_tool PRIVATE osa_third_party PkgConfig::OSA_PCRE2 ZLIB::ZLIB)
# osa_analogs: the setup analogs corpus, study and query (automate/osa_analogs.sh; osa_public osa_analogs.py)
add_executable(osa_analogs osa_analogs/osa_analogs.cpp)
target_include_directories(osa_analogs PRIVATE osa_analogs osa_trader osa_regression_fit)
target_link_libraries(osa_analogs PRIVATE osa_third_party PkgConfig::OSA_PCRE2 ZLIB::ZLIB)
# osa_news_archive: the news database's archive step in the nightly log rotate (osa_public osa_news.sh archive)
add_executable(osa_news_archive osa_ops/osa_news_archive.cpp)
target_link_libraries(osa_news_archive PRIVATE ZLIB::ZLIB)
# osa_config_sync: the manual config sync between the two cluster nodes (osa_public config_sync.py's twin)
add_executable(osa_config_sync osa_ops/osa_config_sync.cpp)
target_include_directories(osa_config_sync PRIVATE osa_managers)     # market_calendar.h: the refusal windows
target_link_libraries(osa_config_sync PRIVATE osa_third_party)
# osa_core_rows_compare: the core engine swap check's compare (automate/osa_core_engine.sh swap; engine.compare's twin)
add_executable(osa_core_rows_compare osa_core_eval/osa_core_rows_compare.cpp)
target_include_directories(osa_core_rows_compare PRIVATE osa_regression_fit)
target_link_libraries(osa_core_rows_compare PRIVATE osa_third_party)
# osa_secrets_export: drsecrets.sh's value step (the CSV listing -> export lines / check table), replacing its inline Python
add_executable(osa_secrets_export osa_ops/osa_secrets_export.cpp)
# osa_proc: what is running and what may run, DEV and PROD on one box (osa_ops/osa_proc.h; the SIP manager answers requests)
add_executable(osa_proc osa_ops/osa_proc.cpp)
target_link_libraries(osa_proc PRIVATE osa_third_party)
# osa_patterns_collect: the nightly pattern database collect (automate/osa_patterns.sh; osa_public osa_patterns.py collect)
add_executable(osa_patterns_collect osa_patterns/osa_patterns_collect.cpp)
target_include_directories(osa_patterns_collect PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_patterns_collect PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads ZLIB::ZLIB)
# osa_sip_night_list: the SIP overnight list (the SIP manager's night_list job, automate/osa_sip_night_list.sh)
add_executable(osa_sip_night_list osa_sip_jobs/osa_sip_night_list.cpp)
target_include_directories(osa_sip_night_list PRIVATE osa_sip_jobs osa_news_hot osa_sip_driver osa_sip_inputs osa_trader osa_regression_fit
                           osa_managers osa_core_eval osa_sip_run osa_fetch osa_market osa_ingest)
target_link_libraries(osa_sip_night_list PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads
                      PkgConfig::SIP_RUN_CAIRO)

# ---- the regression models (C++ fits of osa_public's regression/ models, byte for byte with the Python fits) ----
# osa_regression_fit: the SIP and SIP trader regression fits (--live: corrections.json + the reports)
add_executable(osa_regression_fit osa_regression_fit/osa_regression_fit.cpp)
target_include_directories(osa_regression_fit PRIVATE osa_regression_fit)
target_link_libraries(osa_regression_fit PRIVATE osa_third_party)

# osa_sip_regression_manager: one per model (sip, sip_trader), each fit automate/osa_sip_regression.sh fit
add_executable(osa_sip_regression_manager osa_managers/mains.cpp)
target_compile_definitions(osa_sip_regression_manager PRIVATE OSAM_KIND=3)
target_link_libraries(osa_sip_regression_manager PRIVATE osa_managers_lib)

# osa_sip_etf_list: the SIP day trade ETF list (nightly 20:30): the 3x pool's daily bars -> etf_effective.json
add_executable(osa_sip_etf_list osa_sip_driver/osa_sip_etf_list.cpp)
target_include_directories(osa_sip_etf_list PRIVATE osa_sip_driver osa_sip_inputs osa_sip_run osa_fetch)
target_link_libraries(osa_sip_etf_list PRIVATE osa_third_party CURL::libcurl)

# ---- the SIP's scheduled jobs (C++ twins tested in osa_public against the Python development versions) ----
# osa_calendar: early closes for the cron lines (automate/osa_early_close.sh)
add_executable(osa_calendar osa_calendar/osa_calendar.cpp)
target_include_directories(osa_calendar PRIVATE osa_managers)
target_link_libraries(osa_calendar PRIVATE osa_third_party)
# osa_premium_list: the nightly premium list (20:35) -> var/osa_sip_run_cpp/premium_effective.json
add_executable(osa_premium_list osa_premium_list/osa_premium_list.cpp)
target_include_directories(osa_premium_list PRIVATE osa_regression_fit)
target_link_libraries(osa_premium_list PRIVATE osa_third_party)
# osa_asset_names: the trader's ETF guard name cache (20:40) -> var/osa_sip_run_cpp/asset_names.json
add_executable(osa_asset_names osa_asset_names/osa_asset_names.cpp)
target_include_directories(osa_asset_names PRIVATE osa_fetch osa_sip_run)
target_link_libraries(osa_asset_names PRIVATE osa_third_party CURL::libcurl)
# osa_sip_quotes: the Finviz quote poller (every 5 minutes 4:00-20:55) -> screeners/sip/quotes
add_executable(osa_sip_quotes osa_sip_quotes/osa_sip_quotes.cpp)
target_include_directories(osa_sip_quotes PRIVATE osa_fetch osa_sip_run)
target_link_libraries(osa_sip_quotes PRIVATE osa_third_party CURL::libcurl)
# osa_sip_nextday: the next-day runner scan (scan after the close and at 20:00, review)
find_library(OSA_GMP_LIB gmp REQUIRED)
add_executable(osa_sip_nextday osa_sip_nextday/osa_sip_nextday.cpp)
target_include_directories(osa_sip_nextday PRIVATE osa_sip_nextday osa_fetch osa_sip_run osa_sip_inputs)
target_link_libraries(osa_sip_nextday PRIVATE osa_third_party CURL::libcurl ${OSA_GMP_LIB})
# osa_premium_inputs: the premium list's inputs (params + the newest C++ run's universe) for osa_premium_list --inputs
add_executable(osa_premium_inputs osa_sip_driver/osa_premium_inputs.cpp)
target_include_directories(osa_premium_inputs PRIVATE osa_sip_driver osa_sip_inputs osa_sip_run osa_fetch)
target_link_libraries(osa_premium_inputs PRIVATE osa_third_party CURL::libcurl)
# ---- the news manager and the object databases (moved from osa_public, item 9) ----
# osa_news_manager: polls, the store, the Alpaca stream, the C++ hot list worker (osa_news_hot), osa_news_db and
# osa_ingest (osa_prod's own build) as children; the Yahoo slot is a disabled framework API (e9d376a)
add_library(osa_news_stream STATIC osa_managers/news_stream.cpp)
target_link_libraries(osa_news_stream PUBLIC osa_news_items CURL::libcurl Threads::Threads)
add_executable(osa_news_manager osa_managers/mains.cpp osa_managers/news_manager.cpp)
target_compile_definitions(osa_news_manager PRIVATE OSAM_KIND=4)
target_link_libraries(osa_news_manager PRIVATE osa_managers_lib osa_news_apis osa_news_stream)
# the news layers' selftests (osa_public's, one JSON request a line on stdin, one answer a line on stdout):
# automate/tests/run_osa_news_selftests.sh drives them with recorded requests and answers
foreach(_t items apis stream)
  add_executable(osa_news_${_t}_selftest osa_managers/news_${_t}_selftest.cpp)
  target_link_libraries(osa_news_${_t}_selftest PRIVATE osa_news_${_t})
endforeach()

find_package(ZLIB)
# osa_ingest: the realtime object database's one writer (moved from osa_public 11/19: the gxrepl ship log and the
# SQLite backend dropped; the replication goes through the gxObjRepl root, osa_oodb/osa_objrepl.h)
# osa_db_paths_sweep_test: PublishDir() sweeps the retired copies of a folder (osa_ingest/osa_db_paths.h, 12/04/2026)
add_executable(osa_db_paths_sweep_test osa_ingest/osa_db_paths_sweep_test.cpp)
add_executable(osa_ingest osa_ingest/osa_ingest.cpp)
target_include_directories(osa_ingest PRIVATE osa_ingest osa_oodb osa_market)
target_link_libraries(osa_ingest PRIVATE DataReel::datareel osa_third_party)
# osa_pattern_ingest: the pattern database (moved from osa_public 11/19, with its gxObjRepl replication root)
add_executable(osa_pattern_ingest osa_ingest/osa_pattern_ingest.cpp)
target_include_directories(osa_pattern_ingest PRIVATE osa_ingest osa_oodb)
target_link_libraries(osa_pattern_ingest PRIVATE DataReel::datareel osa_third_party ZLIB::ZLIB)   # .jsonl.gz inputs
# osa_learn_ingest: the runner-learning database (moved from osa_public 11/19 without the gxrepl ship log; published
# to db/news_learn; osa_news_learn_db is its object-database replacement in shadow, which carries the replication)
add_executable(osa_learn_ingest osa_ingest/osa_learn_ingest.cpp)
target_include_directories(osa_learn_ingest PRIVATE osa_ingest)
target_link_libraries(osa_learn_ingest PRIVATE DataReel::datareel osa_third_party ZLIB::ZLIB)
# osa_news_db: the news object database writer (--follow beside osa_ingest, --nightly export) and its reader
add_executable(osa_news_db osa_news_db/osa_news_db.cpp)
target_include_directories(osa_news_db PRIVATE osa_news_db osa_ingest osa_market osa_oodb)
target_link_libraries(osa_news_db PRIVATE DataReel::datareel osa_third_party)
# The story vectors (DataReel 7.4 vector index): each MarketStory / WorldEvent root keeps its vector member; the
# day's market.vix / world.vix are built from them (news_store.h, osa_news_db.cpp)
target_compile_definitions(osa_news_db PRIVATE OSA_NEWS_VECTORS=1)
# osa_news_vector: the story vectors, frozen spec v1 (osa_news_db/news_vector_spec.h, twin of the dev Python vectors.py)
add_executable(osa_news_vector osa_news_db/osa_news_vector.cpp)
target_include_directories(osa_news_vector PRIVATE osa_news_db 3plibs/third_party)
# osa_day_reader_probe: a test tool only (test_osa_news_db.py's swap tests: a long-lived reader across a day folder
# swapped by rename, as a replica's apply does it): not in the default build, never installed
add_executable(osa_day_reader_probe EXCLUDE_FROM_ALL osa_ingest/osa_day_reader_probe.cpp)
target_include_directories(osa_day_reader_probe PRIVATE osa_ingest osa_news_db osa_learn_db osa_sip_cone osa_market)
target_link_libraries(osa_day_reader_probe PRIVATE DataReel::datareel osa_third_party)
# osa_oodb: the shared object-database layer. osa_objrepl.h = the gxObjRepl replication root each production
# database writes beside its day stores (claude_code_docs OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md);
# test_osa_objrepl (osa_oodb/test_osa_objrepl.sh) checks it. DataReel 7.5's own tools, built from the vendored source:
# objrepl (status / check / digest / ixcheck / copy / takeover) and vix_rebuild (a .vix from the vector members)
add_executable(test_osa_objrepl osa_oodb/test_osa_objrepl.cpp)
target_include_directories(test_osa_objrepl PRIVATE osa_oodb)
target_link_libraries(test_osa_objrepl PRIVATE DataReel::datareel)
# osa_repl_hub: the ONE DataReel 7.5 gxObjRepl node of a host with every production database (one stream on 2073):
# "primary" takes the databases' OUT spools (osa_oodb/osa_spool.h), "copy" writes their IN spools (osa_oodb/osa_repl_hub.cpp)
# test_setup_vector: realtime/trade/v1 on synthetic bars (osa_oodb/setup_vector.h)
add_executable(test_setup_vector osa_oodb/test_setup_vector.cpp)
target_include_directories(test_setup_vector PRIVATE osa_oodb)
add_executable(osa_repl_hub osa_oodb/osa_repl_hub.cpp)
target_include_directories(osa_repl_hub PRIVATE osa_oodb)
target_link_libraries(osa_repl_hub PRIVATE DataReel::datareel Threads::Threads)
add_executable(objrepl 3plibs/datareel/utils/objrepl/objrepl.cpp)
target_link_libraries(objrepl PRIVATE DataReel::datareel)
add_executable(vix_rebuild 3plibs/datareel/utils/vix_rebuild/vix_rebuild.cpp)
target_link_libraries(vix_rebuild PRIVATE DataReel::datareel)
# osa_news_learn_db: news learning as objects (the nightly import of the learn job's output)
add_executable(osa_news_learn_db osa_news_db/news_learn_db.cpp)
target_include_directories(osa_news_learn_db PRIVATE osa_news_db osa_ingest osa_oodb)
target_link_libraries(osa_news_learn_db PRIVATE DataReel::datareel osa_third_party)
if(ZLIB_FOUND)
  target_link_libraries(osa_news_db PRIVATE ZLIB::ZLIB)
  target_compile_definitions(osa_news_db PRIVATE OSA_NEWS_GZIP=1)
  target_link_libraries(osa_news_learn_db PRIVATE ZLIB::ZLIB)
  target_compile_definitions(osa_news_learn_db PRIVATE OSA_NEWS_GZIP=1)
endif()
# osa_learn_db: the learning object database (trading day > session > run > decision > order / trade / reviews)
add_executable(osa_learn_db osa_learn_db/osa_learn_db.cpp)
target_include_directories(osa_learn_db PRIVATE osa_learn_db osa_news_db osa_market osa_ingest osa_oodb)
target_link_libraries(osa_learn_db PRIVATE DataReel::datareel osa_third_party ZLIB::ZLIB)   # zlib: osa_dayrepl.h
# the core engine: osa_market (the one writer of the market bar store) and osa_core_eval (a core's resident evaluator)
add_executable(osa_market osa_market/osa_market.cpp)
target_include_directories(osa_market PRIVATE osa_market osa_ingest)
target_link_libraries(osa_market PRIVATE DataReel::datareel osa_third_party)
add_executable(osa_core_eval osa_core_eval/osa_core_eval.cpp)
target_include_directories(osa_core_eval PRIVATE osa_core_eval osa_market osa_ingest)
target_link_libraries(osa_core_eval PRIVATE DataReel::datareel osa_third_party)

# ---- operations jobs (C++ twins of osa_public's Python ops tools) ----
# osa_list_alarm: the stale-list alarm (cron every 5 minutes 4-19)
add_executable(osa_list_alarm osa_ops/osa_list_alarm.cpp)
target_include_directories(osa_list_alarm PRIVATE osa_sip_inputs osa_sip_run)
target_link_libraries(osa_list_alarm PRIVATE osa_third_party)
# osa_outcome_labels: the session gainers' / losers' next-session outcome labels (cron 20:12)
add_executable(osa_outcome_labels osa_ops/osa_outcome_labels.cpp)
target_include_directories(osa_outcome_labels PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch osa_sip_inputs)
target_link_libraries(osa_outcome_labels PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)

# osa_market_feed: the core engine's bar feeder (the engine's "feed", automate/osa_core_engine.sh): bars + per-ticker inputs
add_executable(osa_market_feed osa_market_feed/osa_market_feed.cpp)
target_include_directories(osa_market_feed PRIVATE osa_sip_driver osa_sip_inputs osa_fetch osa_sip_run osa_trader osa_regression_fit
                           osa_managers)
target_link_libraries(osa_market_feed PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl
                      Threads::Threads)

# osa_tam_swing: the OSA TAM swing trades (automate/run_osa_tam_model.sh --follow); the shared hold plan engine cpp/osa_hold
add_executable(osa_tam_swing osa_hold/osa_tam_swing.cpp)
target_include_directories(osa_tam_swing PRIVATE osa_hold osa_core_eval osa_sip_inputs osa_fetch osa_trader osa_regression_fit)
target_link_libraries(osa_tam_swing PRIVATE osa_third_party CURL::libcurl)

# osa_fam_hold: the OSA FAM long holds (automate/run_osa_fam_model.sh); fundamentals and company pages in C++ too
add_executable(osa_fam_hold osa_hold/osa_fam_hold.cpp)
target_include_directories(osa_fam_hold PRIVATE osa_hold osa_fam_report osa_tam_report osa_core_eval osa_sip_inputs osa_fetch osa_trader osa_regression_fit)
target_link_libraries(osa_fam_hold PRIVATE osa_third_party CURL::libcurl)

# osa_tam_report: the OSA TAM detailed reports (automate/osa_tam_watchlists.sh): the watch list reports and index pages
add_executable(osa_tam_report osa_tam_report/osa_tam_report.cpp)
target_include_directories(osa_tam_report PRIVATE osa_tam_report osa_hold osa_core_eval osa_sip_inputs osa_fetch osa_trader osa_regression_fit osa_sip_run)
target_link_libraries(osa_tam_report PRIVATE osa_third_party PkgConfig::SIP_RUN_CAIRO)

# osa_ticker_reader: the TAM / FAM per-ticker reads from Alpaca, Finviz Elite and SEC EDGAR (the child yahoo_serve.h
# starts first on the paid data feeds; python/osa_yahoo/ticker_serve.py is the backup)
add_executable(osa_ticker_reader osa_ticker_reader/osa_ticker_reader.cpp)
target_include_directories(osa_ticker_reader PRIVATE osa_fetch)
target_link_libraries(osa_ticker_reader PRIVATE osa_third_party CURL::libcurl)

# yahoo_serve_test: hold::YahooServe against a fake child (automate/tests/run_yahoo_serve_tests.sh)
add_executable(yahoo_serve_test osa_hold/tests/yahoo_serve_test.cpp)
target_include_directories(yahoo_serve_test PRIVATE osa_hold osa_sip_inputs osa_core_eval osa_trader osa_regression_fit osa_fetch)
target_link_libraries(yahoo_serve_test PRIVATE osa_third_party)

# osa_crowdfunding: the nightly crowdfunded-origin cache from SEC EDGAR (automate/osa_news.sh facts)
add_executable(osa_crowdfunding osa_crowdfunding/osa_crowdfunding.cpp)
target_include_directories(osa_crowdfunding PRIVATE osa_hold osa_fetch osa_sip_inputs osa_core_eval osa_trader osa_regression_fit)
target_link_libraries(osa_crowdfunding PRIVATE osa_third_party CURL::libcurl)

# hold_pool_test: one TAM / FAM stock pool as JSON (the screener export / Nasdaq sources on recorded answers) and
# hold_manager_holiday_test: the hold manager's run-day check (automate/tests/run_osa_hold_features_tests.sh)
add_executable(hold_pool_test osa_hold/tests/hold_pool_test.cpp)
target_include_directories(hold_pool_test PRIVATE osa_hold osa_sip_inputs osa_core_eval osa_trader osa_regression_fit osa_fetch)
target_link_libraries(hold_pool_test PRIVATE osa_third_party CURL::libcurl)
# hold_run_cache_test: HoldData's per-symbol hourly start (run_osa_hold_features_tests.sh cache)
add_executable(hold_run_cache_test osa_hold/tests/hold_run_cache_test.cpp)
target_include_directories(hold_run_cache_test PRIVATE osa_hold osa_sip_inputs osa_core_eval osa_trader osa_regression_fit osa_fetch)
target_link_libraries(hold_run_cache_test PRIVATE osa_third_party CURL::libcurl)
add_executable(hold_manager_holiday_test osa_hold/tests/hold_manager_holiday_test.cpp)
target_link_libraries(hold_manager_holiday_test PRIVATE osa_managers_lib)
# hold_manager_slots_test: the hold manager's day slots with the hold trader off / on (run_osa_hold_trader_tests.sh)
add_executable(hold_manager_slots_test osa_hold/tests/hold_manager_slots_test.cpp)
target_link_libraries(hold_manager_slots_test PRIVATE osa_managers_lib)
# hold_manager_sim_test: the hold manager on a script of ticks (fake clock and children; run_osa_hold_trader_tests.sh)
add_executable(hold_manager_sim_test osa_hold/tests/hold_manager_sim_test.cpp)
target_link_libraries(hold_manager_sim_test PRIVATE osa_managers_lib)

# osa_fam_report: the OSA FAM company reports by themselves (osa_fam_hold writes them in its full run) and the
# standalone analyzer (analyze: osa_public osa_fam_analyzer.py, fetch + report the companies given)
add_executable(osa_fam_report osa_fam_report/osa_fam_report.cpp)
target_include_directories(osa_fam_report PRIVATE osa_fam_report osa_tam_report osa_hold osa_core_eval osa_sip_inputs osa_fetch osa_trader osa_regression_fit)
target_link_libraries(osa_fam_report PRIVATE osa_third_party CURL::libcurl)

# osa_sip_validate: the day trade validation + confidence refresh (automate/osa_sip_validate.sh, cron 05:32 and after the
# close) and the session scores (--session-scores, cron :12); the trader replay is cpp/bin/osa_trader replay; the fill
# check and the Yahoo bars backup still run osa_public's Python children
add_executable(osa_sip_validate osa_sip_validate/osa_sip_validate.cpp)
target_include_directories(osa_sip_validate PRIVATE osa_sip_validate osa_sip_nextday osa_fetch osa_sip_run osa_sip_inputs
                           osa_core_eval osa_market osa_ingest)
target_link_libraries(osa_sip_validate PRIVATE osa_third_party CURL::libcurl ${OSA_GMP_LIB} DataReel::datareel)
# osa_scheduled_steps: the one-shot operations steps runner (cron every minute) and its add / list / cancel / status
add_executable(osa_scheduled_steps osa_ops/osa_scheduled_steps.cpp)
target_include_directories(osa_scheduled_steps PRIVATE osa_sip_inputs osa_sip_run)
target_link_libraries(osa_scheduled_steps PRIVATE osa_third_party)
# osa_ready: the premarket readiness preflight (cron 22:00 / 02:30 / 03:30, osa_premarket_ready_cron.sh) and --record
add_executable(osa_ready osa_ops/osa_ready.cpp)
target_include_directories(osa_ready PRIVATE osa_sip_inputs osa_sip_run osa_managers)
target_link_libraries(osa_ready PRIVATE osa_third_party PkgConfig::OSA_CRYPTO)
# osa_journal: the trading journal's scorer (refusals, missed picks, scorecard for the cockpit; cron every 5 minutes 4-23)
add_executable(osa_journal osa_ops/osa_journal.cpp)
target_include_directories(osa_journal PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_journal PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads ZLIB::ZLIB)
# osa_trade_report: the SIP trader's trade and P/L report (Pushover summary + email; cron every 5 minutes, automate/osa_trade_report.sh)
add_executable(osa_trade_report osa_ops/osa_trade_report.cpp)
target_include_directories(osa_trade_report PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_trade_report PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads ZLIB::ZLIB)
# osa_trade_status: the current SIP / TAM / FAM trading status of every core on the command line (read only;
# automate/osa_trade_status.sh)
add_executable(osa_trade_status osa_ops/osa_trade_status.cpp)
target_include_directories(osa_trade_status PRIVATE osa_trader osa_regression_fit osa_managers)
target_link_libraries(osa_trade_status PRIVATE osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO ZLIB::ZLIB)
# osa_ocacore_export: the AI trader cores' results for ocacore.com (osa_cores.json, contract ocacore-site/1; read only
# on the trading data; automate/osa_ocacore_export.sh, a SIP manager job)
add_executable(osa_ocacore_export osa_ops/osa_ocacore_export.cpp)
target_link_libraries(osa_ocacore_export PRIVATE osa_third_party)
# osa_proc_check: the SIP process checker (rows, CSV / TXT / PNG / index for the admin page; cron hourly :07)
add_executable(osa_proc_check osa_ops/osa_proc_check.cpp)
target_include_directories(osa_proc_check PRIVATE osa_managers)
target_link_libraries(osa_proc_check PRIVATE osa_managers_lib osa_third_party PkgConfig::OSA_CRYPTO PkgConfig::SIP_RUN_CAIRO Threads::Threads)
# osa_param_check: is a settings change HOT or does it need a RESTART (hot_reload.py's check / table / classify / stale
# in C++; automate/osa_param_check.sh, the report step's param-check)
add_executable(osa_param_check osa_ops/osa_param_check.cpp)
target_include_directories(osa_param_check PRIVATE osa_cores osa_trader osa_regression_fit osa_managers)
target_link_libraries(osa_param_check PRIVATE osa_managers_lib osa_third_party PkgConfig::OSA_CRYPTO PkgConfig::OSA_PCRE2)
# osa_ctl: the read-only look at the running OSA (stats / params / check / jobs; the preflight and report steps)
add_executable(osa_ctl osa_ops/osa_ctl.cpp)
target_include_directories(osa_ctl PRIVATE osa_trader osa_regression_fit osa_managers osa_core_eval osa_sip_run osa_fetch)
target_link_libraries(osa_ctl PRIVATE osa_third_party PkgConfig::OSA_PCRE2 Threads::Threads)
# osa_core: the SIP core registry (list / show / env / promote; cores.h is shared with the trader and the managers)
add_executable(osa_core osa_cores/osa_core.cpp)
target_include_directories(osa_core PRIVATE osa_cores osa_trader osa_regression_fit)
target_link_libraries(osa_core PRIVATE osa_third_party)
# virtual_parity: the virtual broker (osa_trader/virtual.h) on a script, for the parity with broker/virtual.py
add_executable(virtual_parity osa_trader/virtual_parity.cpp)
target_include_directories(virtual_parity PRIVATE osa_trader osa_regression_fit osa_core_eval osa_sip_run osa_fetch osa_managers)
target_link_libraries(virtual_parity PRIVATE osa_third_party PkgConfig::OSA_CRYPTO PkgConfig::OSA_PCRE2)
# depth_parity: the book narrative collector (osa_trader/depth.h) on a script, for the parity with broker/depth.py
add_executable(depth_parity osa_trader/depth_parity.cpp)
target_include_directories(depth_parity PRIVATE osa_trader osa_regression_fit osa_core_eval osa_sip_run osa_fetch osa_managers)
target_link_libraries(depth_parity PRIVATE osa_news_apis osa_third_party PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
# osa_news_db_alert: one alert per news DB writer outage and one recovered message (osa_news_db_alert.py's twin; cron */5)
add_executable(osa_news_db_alert osa_ops/osa_news_db_alert.cpp)
target_include_directories(osa_news_db_alert PRIVATE osa_regression_fit)
target_link_libraries(osa_news_db_alert PRIVATE osa_third_party)

# osa_news_calendar: the news database's calendar branch input (FOMC, BEA, Census schedules, saved BLS schedule,
# Finnhub earnings + economic calendars, FRED dates and actuals) -> <db>/news/calendar/<day>/calendar.jsonl
# (automate/osa_news_calendar.sh, cron 05:45 / 12:45 / 18:45)
add_executable(osa_news_calendar osa_news_calendar/osa_news_calendar.cpp)
target_link_libraries(osa_news_calendar PRIVATE osa_third_party CURL::libcurl)

# ----------------------------------------------------------- #
# The C++ windows (personal 11/23/2026: osa_prod is their only home; osa_public keeps the Python Tk windows):
#   osamon/        the shared model (no GUI) and the shared views (wxWidgets)
#   osa_launcher/  the app launcher: one window of tiles from a plain text config (automate/osa_launcher.example.cfg)
#   osa_trader_flow osa_trades osa_manual_trade osa_regression osa_confidence osa_validation osa_news osa_learn
#   osa_sip osa_cockpit: the monitor and trade windows
# They need a static wxWidgets 3.3 build (the EPDB builds): -DOSA_WX_CONFIG=/path/to/wx-config, else
# ~/3plibs/wxWidgets-3.3.4_epdb_rhel<N>/bin/wx-config. Without one they are skipped (a server node builds the rest).
# ----------------------------------------------------------- #
enable_language(C)
add_library(osa_sqlite STATIC 3plibs/sqlite/sqlite3.c)
target_include_directories(osa_sqlite PUBLIC 3plibs/sqlite)
target_compile_definitions(osa_sqlite PRIVATE SQLITE_THREADSAFE=1 SQLITE_DEFAULT_WAL_SYNCHRONOUS=1
                           SQLITE_OMIT_LOAD_EXTENSION SQLITE_DQS=0)
target_link_libraries(osa_sqlite PUBLIC Threads::Threads ${CMAKE_DL_LIBS} m)
set_target_properties(osa_sqlite PROPERTIES EXCLUDE_FROM_ALL ON)

add_library(osamon_model STATIC osamon/trader_model.cpp osamon/human_controls.cpp osamon/journal_model.cpp
            osamon/chart_model.cpp)
target_include_directories(osamon_model PUBLIC osamon)
target_link_libraries(osamon_model PUBLIC osa_third_party)
# Writes human controls like the control panel does (checked against the trader's reader); the chart trading view's
# logic (price snapping, click-to-order, armed, fat-finger, tags, levels): exit 0 = pass
add_executable(osamon_human_test osamon/human_controls_test.cpp)
target_link_libraries(osamon_human_test PRIVATE osamon_model)
add_executable(osamon_chart_test osamon/chart_model_test.cpp)
target_link_libraries(osamon_chart_test PRIVATE osamon_model)

set(OSA_WX_CONFIG "" CACHE FILEPATH "wx-config of the static wxWidgets build for the C++ windows")
if(NOT OSA_WX_CONFIG)
  if(EXISTS /etc/os-release)
    file(STRINGS /etc/os-release _osa_ver REGEX "^VERSION_ID=")
  endif()
  string(REGEX MATCH "[0-9]+" _osa_major "${_osa_ver}")
  set(_osa_wx "$ENV{HOME}/3plibs/wxWidgets-3.3.4_epdb_rhel${_osa_major}/bin/wx-config")
  if(EXISTS "${_osa_wx}")
    set(OSA_WX_CONFIG "${_osa_wx}" CACHE FILEPATH "" FORCE)
  endif()
endif()

if(OSA_WX_CONFIG)
  # The wx build's own folder as its prefix (<prefix>/bin/wx-config): a build made elsewhere and copied here still
  # finds its headers and libraries
  get_filename_component(_wx_bin "${OSA_WX_CONFIG}" DIRECTORY)
  get_filename_component(_wx_prefix "${_wx_bin}" DIRECTORY)
  execute_process(COMMAND ${OSA_WX_CONFIG} --prefix=${_wx_prefix} --static=yes --cxxflags core,base
                  OUTPUT_VARIABLE _wx_cxx OUTPUT_STRIP_TRAILING_WHITESPACE)
  execute_process(COMMAND ${OSA_WX_CONFIG} --prefix=${_wx_prefix} --static=yes --libs core,base
                  OUTPUT_VARIABLE _wx_libs OUTPUT_STRIP_TRAILING_WHITESPACE)
  separate_arguments(_wx_cxx UNIX_COMMAND "${_wx_cxx}")
  separate_arguments(_wx_libs UNIX_COMMAND "${_wx_libs}")
  # Help > About / Legal Notices (osamon/legal_notices.cpp): the repo's NOTICE and version.txt built into each window
  file(READ "${CMAKE_CURRENT_SOURCE_DIR}/../NOTICE" OSA_NOTICE_TEXT)
  file(READ "${CMAKE_CURRENT_SOURCE_DIR}/../version.txt" OSA_VERSION_TEXT)
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
               "${CMAKE_CURRENT_SOURCE_DIR}/../NOTICE" "${CMAKE_CURRENT_SOURCE_DIR}/../version.txt")
  configure_file(osamon/legal_notices_text.h.in "${CMAKE_CURRENT_BINARY_DIR}/generated/legal_notices_text.h" @ONLY)
  add_library(osamon_view STATIC osamon/view_common.cpp osamon/trader_control.cpp osamon/regression_control.cpp
              osamon/command_runner.cpp osamon/chart_panel.cpp osamon/legal_notices.cpp)
  target_include_directories(osamon_view PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated")
  target_compile_options(osamon_view PUBLIC ${_wx_cxx})
  target_link_libraries(osamon_view PUBLIC osamon_model ${_wx_libs})
  set(OSA_WINDOW_PROGRAMS osa_trader_flow osa_trades osa_manual_trade osa_hold_manual_trade osa_regression osa_confidence osa_validation
      osa_news osa_learn osa_sip osa_cockpit osa_launcher osa_journal_app osa_picks_app)
  foreach(prog ${OSA_WINDOW_PROGRAMS})
    add_executable(${prog} ${prog}/${prog}.cpp)
    target_link_libraries(${prog} PRIVATE osamon_view)
    if(prog STREQUAL "osa_news" OR prog STREQUAL "osa_learn" OR prog STREQUAL "osa_cockpit")   # the object databases
      target_include_directories(${prog} PRIVATE osa_ingest osa_news_db)
      target_link_libraries(${prog} PRIVATE DataReel::datareel osa_sqlite)
    endif()
  endforeach()
  # Help > About / Legal Notices checks (needs a display: the headless mutter recipe); exit 0 = pass
  add_executable(osamon_legal_test osamon/legal_notices_test.cpp)
  target_link_libraries(osamon_legal_test PRIVATE osamon_view)
  message(STATUS "OSA C++ windows: ${OSA_WINDOW_PROGRAMS} (wx-config ${OSA_WX_CONFIG})")
else()
  message(STATUS "OSA C++ windows skipped: no static wxWidgets (set OSA_WX_CONFIG)")
endif()

# The settings windows (osa_settings, from the 11/10 C++ settings window; personal 11/23/2026: the settings windows in
# PROD) and their settings service in C++ (osa_settings_service: the checks, the save, the history, the impact
# numbers, with the trader's settings::load and the SIP / news managers' load_config; no Python)
add_library(osa_settings_model STATIC osa_settings/settings_model.cpp)
target_include_directories(osa_settings_model PUBLIC osa_settings)
target_link_libraries(osa_settings_model PUBLIC osa_third_party PkgConfig::OSA_CRYPTO)
add_executable(osa_settings_service osa_settings/osa_settings_service.cpp)
target_include_directories(osa_settings_service PRIVATE osa_trader osa_regression_fit osa_core_eval osa_sip_run osa_fetch osa_managers)
target_link_libraries(osa_settings_service PRIVATE osa_settings_model osa_managers_lib osa_news_apis osa_third_party
                      PkgConfig::OSA_PCRE2 PkgConfig::OSA_CRYPTO CURL::libcurl Threads::Threads)
add_executable(osa_settings_model_test osa_settings/settings_model_test.cpp osa_settings/service_client.cpp)
target_link_libraries(osa_settings_model_test PRIVATE osa_settings_model)
if(OSA_WX_CONFIG)
  add_executable(osa_settings osa_settings/osa_settings.cpp osa_settings/service_client.cpp)
  target_link_libraries(osa_settings PRIVATE osamon_view osa_settings_model)
  add_dependencies(osa_settings osa_settings_service)
endif()
# ---- the legacy screeners' readers (osa_public cpp/read_*, the same sources; their Python twins are osa_public
# python/legacy_readers). automate/top10_screener.sh and highrisk_screener.sh run read_finviz_stocks_list.
add_library(osa_legacy_common STATIC osa_legacy_readers/common/m_data_structs.cpp osa_legacy_readers/common/m_log.cpp
            osa_legacy_readers/common/m_utils.cpp)
target_include_directories(osa_legacy_common PUBLIC osa_legacy_readers/common)
target_link_libraries(osa_legacy_common PUBLIC DataReel::datareel)
foreach(_r read_finviz_stocks_list read_sar_macd_data read_trend_forecast)
  add_executable(${_r} osa_legacy_readers/${_r}/${_r}.cpp osa_legacy_readers/${_r}/m_thread.cpp)
  target_include_directories(${_r} PRIVATE osa_legacy_readers/${_r})
  target_link_libraries(${_r} PRIVATE osa_legacy_common Threads::Threads)
endforeach()
