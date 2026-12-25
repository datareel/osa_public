# CMake build for the OSA production engine (C++17), osa_prod/cpp in osa_public. From inside osa_prod/:
#
#   cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
#   nice -n 10 cmake --build cpp/build -j4
#   ctest --test-dir cpp/build --output-on-failure        (when the tests are built: OSA_BUILD_TESTS)
#
# (automate/osa_build.sh does all three.) Programs go to cpp/bin unless OSA_BIN_DIR says otherwise; neither
# folder is ever committed. The shared etc/, cores/, docs/ and tests/fixtures/ are at the repository root, two
# folders up (OSA_REPO_ROOT).

cmake_minimum_required(VERSION 3.16)
project(osa_public_engine CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
# the repository root: the shared etc/, cores/, tests/fixtures/, NOTICE and version.txt (osa_prod/cpp is two below)
get_filename_component(OSA_REPO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)
set(OSA_BIN_DIR "${CMAKE_CURRENT_SOURCE_DIR}/bin" CACHE PATH "where the built programs go")
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${OSA_BIN_DIR})
# No fused multiply-add: a replay must give the same answer bit for bit on every node
add_compile_options(-ffp-contract=off -Wall -Wextra)

add_library(osa_lib_third_party INTERFACE)
target_include_directories(osa_lib_third_party INTERFACE 3plibs/third_party)

# DataReel 7.5.2 (3plibs/datareel, VENDORED.txt): the object database (POD: gxDatabase + gxBtree + gxdJournal) under
# the memory stores. The 64-bit engine and native types, as the old OSA and oca_prod build it; the library only.
set(DATAREEL_64BIT_DATABASE ON CACHE BOOL "" FORCE)
set(DATAREEL_NATIVE_TYPES ON CACHE BOOL "" FORCE)
set(DATAREEL_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(GXREPL_TEST_HOOKS OFF CACHE BOOL "" FORCE)
add_subdirectory(3plibs/datareel datareel EXCLUDE_FROM_ALL)

# core: value types, the one JSON / atomic file helper; calendar: sessions, holidays, early closes
add_library(osa_lib_core STATIC src/core/json_io.cpp src/core/screeners.cpp src/core/output_root.cpp src/core/sip_plan_settings.cpp src/calendar/calendar.cpp src/calendar/macro_calendar.cpp)
target_include_directories(osa_lib_core PUBLIC src/core src/calendar)
target_link_libraries(osa_lib_core PUBLIC osa_lib_third_party)

# settings: the typed core config and its loader
add_library(osa_lib_settings STATIC src/settings/settings.cpp src/settings/cash_flows.cpp src/settings/tech_names.cpp)
target_include_directories(osa_lib_settings PUBLIC src/settings)
target_link_libraries(osa_lib_settings PUBLIC osa_lib_core)

# live_limits: what a PROD (paper / live) core needs to run and the ceilings it runs under (src/live/live_limits.h)
add_library(osa_lib_live_limits STATIC src/live/live_limits.cpp)
target_include_directories(osa_lib_live_limits PUBLIC src/live)
target_link_libraries(osa_lib_live_limits PUBLIC osa_lib_settings osa_lib_audit)

# alerts: the one alert path ($OSA_PROD_DATA/var/alerts.jsonl)
add_library(osa_lib_alerts STATIC src/manager/alerts.cpp)
target_include_directories(osa_lib_alerts PUBLIC src/manager)
target_link_libraries(osa_lib_alerts PUBLIC osa_lib_core)

# audit: the one audit path (AuditSink) and its default sink, the hash-chained day files ($OSA_PROD_DATA/audit;
# docs/audit.md). SHA-256 from OpenSSL's libcrypto, which the build already links through DataReel.
find_package(OpenSSL 1.1.1 REQUIRED)
add_library(osa_lib_audit STATIC src/audit/audit.cpp src/audit/audit_chain.cpp)
target_include_directories(osa_lib_audit PUBLIC src/audit)
target_link_libraries(osa_lib_audit PUBLIC osa_lib_alerts PRIVATE OpenSSL::Crypto)

# broker + store + trading: the virtual broker, the market source, the session with its risk gate, the executor
add_library(osa_lib_trading STATIC src/broker/virtual_broker.cpp src/broker/fill_rules.cpp src/store/market_source.cpp src/store/options_lean.cpp src/store/halts.cpp src/trading/session.cpp src/trading/level2_book.cpp src/trading/ticker_cap.cpp src/trading/owner_controls.cpp
            src/trading/executor.cpp src/trading/ext_exit.cpp)
target_include_directories(osa_lib_trading PUBLIC src/broker src/store src/trading)
target_link_libraries(osa_lib_trading PUBLIC osa_lib_settings osa_lib_audit)

# store: RecordDb, the one OODB record store (trade_memory and the AI memory, A60), its check / repair / backup and
# its writer claim (src/store/record_db.h), and the record replication to the backup node (memory_repl.h)
add_library(osa_lib_recdb STATIC src/store/record_db.cpp src/store/memory_repl.cpp)
target_include_directories(osa_lib_recdb PUBLIC src/store)
target_link_libraries(osa_lib_recdb PUBLIC osa_lib_core PRIVATE DataReel::datareel)

# audit_anchor: the daily anchoring of the audit day seals (OpenTimestamps, the site, a local git repo; docs/audit.md
# "Anchoring"), off by default; run_command from the store library runs ots and git (never a shell)
add_library(osa_lib_audit_anchor STATIC src/audit/audit_anchor.cpp)
target_link_libraries(osa_lib_audit_anchor PUBLIC osa_lib_audit osa_lib_recdb)

# cores: the models (SIP rules, AI trader), the core host, the day runner
add_library(osa_lib_cores STATIC src/cores/switches.cpp src/cores/models.cpp src/cores/ai_limits.cpp src/cores/api_model.cpp src/cores/core_host.cpp src/cores/runner.cpp src/cores/trade_memory.cpp src/cores/regime.cpp src/cores/simple_rules.cpp src/cores/edge_rules.cpp src/cores/manual_orders.cpp)
target_sources(osa_lib_cores PRIVATE src/cores/ai_memory.cpp)   # an AI core's own memory (notes, setups, trades)
target_sources(osa_lib_cores PRIVATE src/cores/ai_memory_edit.cpp)   # the owner's notes edit (osa ai memory edit)
target_sources(osa_lib_cores PRIVATE src/cores/short_rules.cpp src/cores/market_table.cpp src/cores/ai_learning.cpp)   # the short side of sip_rules (plan_side short)
target_sources(osa_lib_cores PRIVATE src/cores/level2_context.cpp)   # Level 2 as data in an AI core's context (docs/level2.md)
target_sources(osa_lib_cores PRIVATE src/cores/tech_checks.cpp)   # the timeframe technical entry checks (docs/tech_checks.md)
target_include_directories(osa_lib_cores PUBLIC src/cores)
target_link_libraries(osa_lib_cores PUBLIC osa_lib_trading osa_lib_live_limits osa_lib_recdb osa_lib_hold_data)   # hold_data: hold_ind's ewm

# brokerapi: the broker accounts' one interface and its adapters (Alpaca, Webull bridge, Schwab, TradeStation).
# Trading calls only (no market data); no HTTPS transport in this build: nothing can reach a broker.
add_library(osa_lib_brokerapi STATIC src/brokerapi/api_broker.cpp src/brokerapi/api_http.cpp src/brokerapi/api_alpaca.cpp
            src/brokerapi/api_schwab.cpp src/brokerapi/api_tradestation.cpp src/brokerapi/api_bridge.cpp
            src/brokerapi/api_registry.cpp)
target_include_directories(osa_lib_brokerapi PUBLIC src/brokerapi)
target_link_libraries(osa_lib_brokerapi PUBLIC osa_lib_core)
# broker_https: the REST brokers' HTTPS transport (libcurl) behind the network gate (api_https.h,
# etc/broker_network.json, off as shipped). Linked into the PROD venue (osa_lib_live) only, never into data code:
# OSA_BROKER_NET comes with this library alone, and api_https.h does not compile without it (CTest
# broker_https_isolation also checks the data programs carry none of it).
find_package(CURL REQUIRED)
find_package(Threads REQUIRED)
add_library(osa_lib_broker_https STATIC src/brokerapi/api_https.cpp)
target_link_libraries(osa_lib_broker_https PUBLIC osa_lib_brokerapi PRIVATE CURL::libcurl)
target_compile_definitions(osa_lib_broker_https PUBLIC OSA_BROKER_NET=1)

# live: the live protection of a PROD core (LiveGuard: breaker, rate limits, resting stops) and the kill switch
add_library(osa_lib_live STATIC src/live/live_guard.cpp src/live/broker_switches.cpp src/live/prod_venue.cpp
            src/brokerapi/api_depth.cpp    # the Webull Level 2 shadow read (A90): HALT and the network switch live here
            src/brokerapi/api_watchlist.cpp)   # a SIP core's picks to its Webull watch list (A211): the same switches
target_include_directories(osa_lib_live PUBLIC src/live)
target_link_libraries(osa_lib_live PUBLIC osa_lib_cores osa_lib_live_limits osa_lib_alerts osa_lib_brokerapi osa_lib_broker_https osa_lib_providers)   # providers: the feeds registry (a disabled broker)

# hold: the TAM / FAM hold cores (plan book reader, the multi-day book, the hold models, their daily steps)
add_library(osa_lib_hold STATIC src/hold/hold_plans.cpp src/hold/hold_book.cpp src/hold/hold_model.cpp src/hold/hold_facts.cpp src/hold/hold_manager.cpp)
target_include_directories(osa_lib_hold PUBLIC src/hold)
target_link_libraries(osa_lib_hold PUBLIC osa_lib_cores)

# manager: the job scheduler (the crontab's jobs) and the process runner
add_library(osa_lib_manager STATIC src/manager/scheduler.cpp src/manager/sip_manager.cpp src/manager/health.cpp src/manager/watchdog.cpp src/manager/node_check.cpp src/manager/job_check.cpp src/manager/ledger_export.cpp)
target_include_directories(osa_lib_manager PUBLIC src/manager)
# report: the daily and weekly scorecards, the PROD review, the go-live gate, the PROD regime guard (docs/reports.md)
target_sources(osa_lib_manager PRIVATE src/report/scorecard.cpp src/report/daily_report.cpp
            src/report/gate.cpp src/report/prod_review.cpp src/report/regime_guard.cpp src/report/ready_guard.cpp
            src/report/trade_report.cpp src/report/last_prices.cpp src/manager/notify.cpp src/manager/alert_push.cpp)
target_include_directories(osa_lib_manager PUBLIC src/report)
target_link_libraries(osa_lib_manager PUBLIC osa_lib_cores osa_lib_hold osa_lib_alerts osa_lib_live osa_lib_news PRIVATE z)   # z: the rotated manager logs (job_check)

# ready: `osa ready`, the daily readiness check (docs/readiness.md): every check, its files, the alert on a FAIL
add_library(osa_lib_ready STATIC src/ready/ready.cpp src/ready/ready_site.cpp)
target_include_directories(osa_lib_ready PUBLIC src/ready)
target_link_libraries(osa_lib_ready PUBLIC osa_lib_manager osa_lib_export osa_lib_providers osa_lib_audit_anchor)

# export: the website file (ocacore.com /stocks), read-only on the cores' files
add_library(osa_lib_export STATIC src/export/site_export.cpp src/report/trader_report.cpp)
target_include_directories(osa_lib_export PUBLIC src/export)
target_link_libraries(osa_lib_export PUBLIC osa_lib_settings osa_lib_audit osa_lib_hold)   # osa_lib_audit: SHA-256 for the name guard; osa_lib_hold: the hold books (A208)

# gui model: what the windows show, read from osa_prod's files (no GUI code; CTest test_gui_models runs it headless)
add_library(osa_lib_gui_model STATIC src/gui/gui_model.cpp src/gui/gui_model_pages.cpp src/gui/manual_check.cpp)
target_include_directories(osa_lib_gui_model PUBLIC src/gui)
target_link_libraries(osa_lib_gui_model PUBLIC osa_lib_manager osa_lib_providers osa_lib_lists osa_lib_audit)
target_compile_definitions(osa_lib_gui_model PUBLIC OSA_BUILD_REPO_DIR="${OSA_REPO_ROOT}")

# admin: the operator's commands over the cores (docs/core_admin.md): status, core create, presets, journal export
add_library(osa_lib_admin STATIC src/admin/core_status.cpp src/admin/core_admin.cpp src/admin/order_cli.cpp src/admin/journal_export.cpp src/admin/loss_review.cpp src/admin/docx.cpp)
target_include_directories(osa_lib_admin PUBLIC src/admin)
target_link_libraries(osa_lib_admin PUBLIC osa_lib_gui_model z)

# data: the provider chain every data service uses (paid primary, free backups; docs/data_providers.md)
# and the feeds registry (etc/feeds.json: which provider of the market, news and broker stacks is in use; its repo
# copy is the catalog, read through OSA_BUILD_REPO_DIR unless $OSA_REPO says otherwise)
add_library(osa_lib_providers STATIC src/data/provider_chain.cpp src/data/feeds_registry.cpp)
target_include_directories(osa_lib_providers PUBLIC src/data)
target_link_libraries(osa_lib_providers PUBLIC osa_lib_alerts)
target_compile_definitions(osa_lib_providers PRIVATE OSA_BUILD_REPO_DIR="${OSA_REPO_ROOT}")

# data/news: the news service (sources, store, staleness, OOA / OTT files, the news veto view); docs/news_service.md
find_package(PkgConfig REQUIRED)
pkg_check_modules(OSA_NEWS_DEPS REQUIRED IMPORTED_TARGET libpcre2-8 expat libcurl)
file(GLOB OSA_NEWS_SOURCES src/data/news/*.cpp src/data/news/sources/*.cpp)
list(REMOVE_ITEM OSA_NEWS_SOURCES ${CMAKE_CURRENT_SOURCE_DIR}/src/data/news/news_cli.cpp)
add_library(osa_lib_news STATIC ${OSA_NEWS_SOURCES})
target_include_directories(osa_lib_news PUBLIC src/data/news)
target_link_libraries(osa_lib_news PUBLIC osa_lib_settings osa_lib_providers PkgConfig::OSA_NEWS_DEPS PRIVATE DataReel::datareel)   # datareel: the e-mail source's IMAP client
# data/calendar: the economic and earnings calendar (the old OSA's calendar code; its source pages and APIs under sources/)
target_sources(osa_lib_news PRIVATE src/data/calendar/news_calendar.cpp)
# the shared rate limiter of the rate-limited providers (one state file per provider; docs/data_providers.md)
target_sources(osa_lib_news PRIVATE src/data/rate_limit.cpp)
target_include_directories(osa_lib_news PUBLIC src/data/calendar)
# the hot picks library (docs/lists.md "Hot picks") sits in osa_lib_news, so the news hot path can write picks too
# (osa_lib_lists links osa_lib_news; A196, A197)
target_sources(osa_lib_news PRIVATE src/data/lists/picks.cpp src/data/lists/picks_feed.cpp src/data/lists/lists_common.cpp)
target_include_directories(osa_lib_news PUBLIC src/data/lists)
add_executable(osa_services src/api/osa_services.cpp src/data/news/news_cli.cpp)
target_link_libraries(osa_services PRIVATE osa_lib_news)
# ai_live: the api backend's key (the key store through etc/key_map.json) and the kill switch gate; the manager only
# (api_live.h). No vendor transport is shipped: an api core makes no call (api_model.h)
add_library(osa_lib_ai_live STATIC src/cores/api_live.cpp)
target_link_libraries(osa_lib_ai_live PUBLIC osa_lib_cores PRIVATE osa_lib_live osa_lib_news)
target_link_libraries(osa_lib_manager PUBLIC osa_lib_ai_live)
# charts: the SIP per-ticker charts (cairo + pango PNGs) and their retention rule; docs/sip_charts.md
pkg_check_modules(OSA_CHART_DEPS REQUIRED IMPORTED_TARGET pangocairo cairo)
add_library(osa_lib_charts STATIC src/charts/sip_charts.cpp src/charts/sip_timelines.cpp src/charts/chart_retention.cpp)
target_include_directories(osa_lib_charts PUBLIC src/charts src/data/sip)
target_link_libraries(osa_lib_charts PUBLIC osa_lib_core osa_lib_providers PkgConfig::OSA_CHART_DEPS)
target_compile_options(osa_lib_charts PRIVATE -Wno-dangling-reference)
# data/sip: the SIP plan producer (run inputs -> each core's plan CSVs, the short list); docs/sip_plan.md
add_library(osa_lib_sipplan STATIC src/data/sip/sip_run.cpp src/data/sip/sip_pages.cpp src/data/sip/sip_core_lists.cpp)
target_include_directories(osa_lib_sipplan PUBLIC src/data/sip)
# osa_lib_lists: the overnight list's fragment for the published-lists pages (sip_pages.h)
target_link_libraries(osa_lib_sipplan PUBLIC osa_lib_core osa_lib_settings osa_lib_providers osa_lib_charts osa_lib_lists)
# GCC 14 flags get(row, key) (a reference into the row or a static) as possibly dangling: a false positive here
target_compile_options(osa_lib_sipplan PRIVATE -Wno-dangling-reference)
target_sources(osa_services PRIVATE src/data/sip/sip_cli.cpp)
target_link_libraries(osa_services PRIVATE osa_lib_sipplan)
# data/sip confidence: the plan outcome store, the confidence model and the session scores (docs/sip_confidence.md)
add_library(osa_lib_sipconf STATIC src/data/sip/sip_outcomes.cpp src/data/sip/sip_confidence.cpp src/data/sip/sip_validation.cpp
            src/data/sip/sip_conf_cli.cpp)
# sip_validation.cpp reads the SIP page helpers (sip_html.h): the same GCC 14 false positive as osa_lib_sipplan
set_source_files_properties(src/data/sip/sip_validation.cpp PROPERTIES COMPILE_OPTIONS -Wno-dangling-reference)
target_include_directories(osa_lib_sipconf PUBLIC src/data/sip)
target_link_libraries(osa_lib_sipconf PUBLIC osa_lib_core osa_lib_cores)
target_link_libraries(osa_services PRIVATE osa_lib_sipconf)
# data/hold: the TAM swing / FAM long hold plan runs (plan books, pages, CSV files); docs/hold_plans.md
file(GLOB OSA_HOLD_DATA_SOURCES src/data/hold/*.cpp)
list(REMOVE_ITEM OSA_HOLD_DATA_SOURCES ${CMAKE_CURRENT_SOURCE_DIR}/src/data/hold/hold_cli.cpp)
add_library(osa_lib_hold_data STATIC ${OSA_HOLD_DATA_SOURCES})
target_include_directories(osa_lib_hold_data PUBLIC src/data/hold)
target_link_libraries(osa_lib_hold_data PUBLIC osa_lib_core osa_lib_third_party)
target_sources(osa_services PRIVATE src/data/hold/hold_cli.cpp)
target_link_libraries(osa_services PRIVATE osa_lib_hold_data)
target_compile_definitions(osa_services PRIVATE OSA_BUILD_REPO_DIR="${OSA_REPO_ROOT}")
# data/lists: the list builders (ETF, premium, asset names; their provider calls under sources/); docs/lists.md
file(GLOB OSA_LISTS_SOURCES src/data/lists/*.cpp src/data/lists/sources/*.cpp)
list(REMOVE_ITEM OSA_LISTS_SOURCES ${CMAKE_CURRENT_SOURCE_DIR}/src/data/lists/lists_cli.cpp
     ${CMAKE_CURRENT_SOURCE_DIR}/src/data/lists/picks.cpp ${CMAKE_CURRENT_SOURCE_DIR}/src/data/lists/picks_feed.cpp
     ${CMAKE_CURRENT_SOURCE_DIR}/src/data/lists/lists_common.cpp)
add_library(osa_lib_lists STATIC ${OSA_LISTS_SOURCES})
target_include_directories(osa_lib_lists PUBLIC src/data/lists)
target_link_libraries(osa_lib_lists PUBLIC osa_lib_news osa_lib_charts)   # osa_lib_charts: the overnight list's chart (sip_timelines.h)
target_compile_options(osa_lib_lists PRIVATE -Wno-dangling-reference)   # the SIP headers sip_timelines.h includes
target_sources(osa_services PRIVATE src/data/lists/lists_cli.cpp)
target_link_libraries(osa_services PRIVATE osa_lib_lists)
# data/market: the market data service (bar feed, 1 minute cache, quotes, TAM / FAM history); docs/market_data.md
file(GLOB OSA_MARKET_SOURCES src/data/market/*.cpp src/data/market/sources/*.cpp)
list(REMOVE_ITEM OSA_MARKET_SOURCES ${CMAKE_CURRENT_SOURCE_DIR}/src/data/market/market_cli.cpp
     ${CMAKE_CURRENT_SOURCE_DIR}/src/data/market/sip_gather_cli.cpp)
add_library(osa_lib_market STATIC ${OSA_MARKET_SOURCES})
target_include_directories(osa_lib_market PUBLIC src/data/market)
# the SIP run inputs (sip_gather) run the plan's pool stage: the market library uses the SIP plan library
target_link_libraries(osa_lib_market PUBLIC osa_lib_news osa_lib_sipplan)
set_source_files_properties(src/data/market/sip_gather.cpp src/data/market/sip_gather_cli.cpp src/data/market/sip_picks_feed.cpp PROPERTIES COMPILE_OPTIONS -Wno-dangling-reference)
target_sources(osa_services PRIVATE src/data/market/market_cli.cpp src/data/market/sip_gather_cli.cpp)
target_link_libraries(osa_services PRIVATE osa_lib_market)
# data/tamreport: the TAM report data files (all_stocks/: bars, options, summary CSVs) through the provider chains,
# and (A218) its pages and charts (tam_render, tam_chart: the ticker report, the PNGs, the summary page);
# docs/market_data.md "TAM report"
file(GLOB OSA_TAMREPORT_SOURCES src/data/tamreport/*.cpp)
add_library(osa_lib_tamreport STATIC ${OSA_TAMREPORT_SOURCES})
target_include_directories(osa_lib_tamreport PUBLIC src/data/tamreport)
target_link_libraries(osa_lib_tamreport PUBLIC osa_lib_market osa_lib_hold_data osa_lib_charts)
target_compile_options(osa_lib_tamreport PRIVATE -Wno-dangling-reference)   # the chart code (chart_plot.h), as osa_lib_charts
target_link_libraries(osa_services PRIVATE osa_lib_tamreport)
# data/probe: the daily live feed probe (`osa_services providers check --probe`, job feed_probe): one small read-only call
# per feed of the chains through the services' own request builders and fetcher (docs/data_providers.md "The feed probe")
add_library(osa_lib_feed_probe STATIC src/data/probe/feed_probe.cpp src/data/probe/feed_probe_cal.cpp src/data/probe/feed_probe_cli.cpp)
target_include_directories(osa_lib_feed_probe PUBLIC src/data/probe)
target_link_libraries(osa_lib_feed_probe PUBLIC osa_lib_market)
target_link_libraries(osa_services PRIVATE osa_lib_feed_probe)
# osa_market: the old OSA's program name and read options for OTT (market_store.h)
add_executable(osa_market src/api/osa_market.cpp)
target_link_libraries(osa_market PRIVATE osa_lib_market)

add_executable(osa src/api/osa_cli.cpp)
target_link_libraries(osa PRIVATE osa_lib_manager osa_lib_export osa_lib_ready osa_lib_admin)
target_compile_definitions(osa PRIVATE OSA_BUILD_REPO_DIR="${OSA_REPO_ROOT}")

# ---- the C++ windows (wxWidgets 3.3, the static build, as ooa_prod's windows; docs/gui.md) ----
#   osa_cockpit       cores, trades, journal, settings (core.json through the loader), hold books, picks, the daily
#                      report, system (readiness, data services, alerts, audit verify), AI memory versions
#   osa_sip           the SIP plan rows each core trades, the old OSA's SIP lists and validation (read only)
#   osa_news          the news items of a day, the hot list, the news sources (read only)
#   osa_manual_trade  manual order requests the manager runs through the core's risk gate (virtual only)
#   osa_launcher      the app launcher (~/.config/osa/osa_launcher.cfg from automate/osa_launcher.example.cfg)
# -DOSA_WX_CONFIG=/path/to/wx-config (a static wxWidgets 3.3 build); without one they are skipped (the model code
# and its tests build anyway).
set(OSA_WX_CONFIG "" CACHE FILEPATH "wx-config of the static wxWidgets build for the C++ windows")
set(OSA_WINDOW_PROGRAMS "")
if(OSA_WX_CONFIG)
  get_filename_component(_wx_bin "${OSA_WX_CONFIG}" DIRECTORY)
  get_filename_component(_wx_prefix "${_wx_bin}" DIRECTORY)
  execute_process(COMMAND ${OSA_WX_CONFIG} --prefix=${_wx_prefix} --static=yes --cxxflags core,base
                  OUTPUT_VARIABLE _wx_cxx OUTPUT_STRIP_TRAILING_WHITESPACE)
  execute_process(COMMAND ${OSA_WX_CONFIG} --prefix=${_wx_prefix} --static=yes --libs core,base
                  OUTPUT_VARIABLE _wx_libs OUTPUT_STRIP_TRAILING_WHITESPACE)
  separate_arguments(_wx_cxx UNIX_COMMAND "${_wx_cxx}")
  separate_arguments(_wx_libs UNIX_COMMAND "${_wx_libs}")
  add_library(osa_lib_gui STATIC src/gui/view_common.cpp src/gui/gui_common.cpp)
  target_include_directories(osa_lib_gui PUBLIC src/gui)
  target_compile_options(osa_lib_gui PUBLIC ${_wx_cxx})
  target_link_libraries(osa_lib_gui PUBLIC osa_lib_gui_model ${_wx_libs} ${CMAKE_DL_LIBS})
  # the Help menu's Legal Notices / About text: the repo's NOTICE and version.txt, embedded at build time
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${OSA_REPO_ROOT}/NOTICE
               ${OSA_REPO_ROOT}/version.txt)
  file(READ ${OSA_REPO_ROOT}/NOTICE OSA_NOTICE_TEXT)
  file(STRINGS ${OSA_REPO_ROOT}/version.txt OSA_VERSION_TEXT LIMIT_COUNT 1)
  if(NOT OSA_VERSION_TEXT)
    set(OSA_VERSION_TEXT "unknown")
  endif()
  configure_file(src/gui/osa_notice_text.h.in ${CMAKE_CURRENT_BINARY_DIR}/generated/osa_notice_text.h @ONLY)
  target_include_directories(osa_lib_gui PRIVATE ${CMAKE_CURRENT_BINARY_DIR}/generated)
  set(OSA_WINDOW_PROGRAMS osa_cockpit osa_sip osa_news osa_manual_trade osa_launcher)
  foreach(prog ${OSA_WINDOW_PROGRAMS})
    # the target osa_lib_news is the news service library: the news window's target is osa_news_window, its program
    # cpp/bin/osa_news
    set(_t ${prog})
    if(prog STREQUAL "osa_news")
      set(_t osa_news_window)
    endif()
    add_executable(${_t} src/gui/${prog}.cpp)
    set_target_properties(${_t} PROPERTIES OUTPUT_NAME ${prog})
    target_link_libraries(${_t} PRIVATE osa_lib_gui)
  endforeach()
  message(STATUS "OSA C++ windows: ${OSA_WINDOW_PROGRAMS} (wx-config ${OSA_WX_CONFIG})")
else()
  message(STATUS "OSA C++ windows skipped: no static wxWidgets (set OSA_WX_CONFIG)")
endif()

# learn: the learning database (docs/learning_db.md), a side program: no trading program links it or waits for it
add_library(osa_lib_learning STATIC src/learn/learning_db.cpp)
target_include_directories(osa_lib_learning PUBLIC src/learn)
target_link_libraries(osa_lib_learning PUBLIC osa_lib_cores osa_lib_recdb)
add_executable(osa_learn src/learn/osa_learn.cpp)
target_link_libraries(osa_learn PRIVATE osa_lib_learning)
target_compile_definitions(osa_learn PRIVATE OSA_BUILD_REPO_DIR="${CMAKE_CURRENT_SOURCE_DIR}/..")

# ---- tests (CTest) ----
# The tests live in cpp/tests; a tree without that folder builds the programs only.
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/tests")
  set(_osa_tests_default ON)
else()
  set(_osa_tests_default OFF)
endif()
option(OSA_BUILD_TESTS "build the CTest suite (cpp/tests)" ${_osa_tests_default})
if(OSA_BUILD_TESTS)
enable_testing()
set(OSA_BUILD_REPO "${OSA_REPO_ROOT}")
foreach(t calendar settings risk broker executor golden core_host journal market_source scheduler manager manager_groups hold site_export health trade_memory simple_rules edge_rules
        gui_models manual_orders live prod_venue brokers ai_cores ai_memory_oodb record_db memory_repl audit macro_pause options_lean trade_report
        alert_push job_check ledger_export hold_memory ticker_cap extended_hours node_check market_table level2)
  add_executable(test_${t} tests/test_${t}.cpp)
  target_link_libraries(test_${t} PRIVATE osa_lib_manager osa_lib_export)
  target_include_directories(test_${t} PRIVATE tests)
  target_compile_definitions(test_${t} PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
  add_test(NAME ${t} COMMAND test_${t})
endforeach()
# short selling: the broker / session / executor short side, the short list reader, the short_bias core;
# report: scorecards, weekly scoring and alerts, the go-live gate, the PROD regime guard, candidates, AI vs rules;
# ready: `osa ready` (every check with pass and fail fixtures, the PROD entry block, dev cores not blocked)
foreach(t shorts report ready)
  add_executable(test_${t} tests/test_${t}.cpp)
  target_link_libraries(test_${t} PRIVATE osa_lib_manager osa_lib_export osa_lib_ready)
  target_include_directories(test_${t} PRIVATE tests)
  target_compile_definitions(test_${t} PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
  add_test(NAME ${t} COMMAND test_${t})
endforeach()
add_executable(test_learning_db tests/test_learning_db.cpp)
target_link_libraries(test_learning_db PRIVATE osa_lib_learning)
target_include_directories(test_learning_db PRIVATE tests)
add_test(NAME learning_db COMMAND test_learning_db)
add_executable(test_sip_plan tests/test_sip_plan.cpp)
target_link_libraries(test_sip_plan PRIVATE osa_lib_sipplan)
target_include_directories(test_sip_plan PRIVATE tests)
target_compile_definitions(test_sip_plan PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME sip_plan COMMAND test_sip_plan)
# each core's own SIP lists from one production run (docs/sip_plan.md "Each core's own lists")
add_executable(test_sip_core_lists tests/test_sip_core_lists.cpp)
target_link_libraries(test_sip_core_lists PRIVATE osa_lib_sipplan)
target_include_directories(test_sip_core_lists PRIVATE tests)
target_compile_definitions(test_sip_core_lists PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME sip_core_lists COMMAND test_sip_core_lists)
# the SIP site pages (docs/sip_pages.md): the old OSA's fragments byte for byte, from the published lists and from a run
add_executable(test_sip_pages tests/test_sip_pages.cpp)
target_link_libraries(test_sip_pages PRIVATE osa_lib_sipplan osa_lib_sipconf)
target_include_directories(test_sip_pages PRIVATE tests)
target_compile_definitions(test_sip_pages PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
target_compile_options(test_sip_pages PRIVATE -Wno-dangling-reference)
add_test(NAME sip_pages COMMAND test_sip_pages)
add_executable(test_sip_confidence tests/test_sip_confidence.cpp)
target_link_libraries(test_sip_confidence PRIVATE osa_lib_sipconf)
target_include_directories(test_sip_confidence PRIVATE tests)
target_compile_definitions(test_sip_confidence PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME sip_confidence COMMAND test_sip_confidence)
# the SIP day validation pages (docs/sip_confidence.md): the old OSA's pages byte for byte, a recorded day end to end
add_executable(test_sip_validation tests/test_sip_validation.cpp)
target_link_libraries(test_sip_validation PRIVATE osa_lib_sipconf osa_lib_export)
target_include_directories(test_sip_validation PRIVATE tests)
target_compile_definitions(test_sip_validation PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
target_compile_options(test_sip_validation PRIVATE -Wno-dangling-reference)
add_test(NAME sip_validation COMMAND test_sip_validation)
add_test(NAME sip_confidence_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_sip_confidence_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa_services>)
# the overnight venue's session at the command level: market snapshots --feed boats and news hot boats (CHANGELOG A98)
add_test(NAME overnight_session_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_overnight_session_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa_services>)
add_executable(test_sip_charts tests/test_sip_charts.cpp)
target_link_libraries(test_sip_charts PRIVATE osa_lib_sipplan osa_lib_charts)
target_include_directories(test_sip_charts PRIVATE tests)
target_compile_options(test_sip_charts PRIVATE -Wno-dangling-reference)
target_compile_definitions(test_sip_charts PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME sip_charts COMMAND test_sip_charts)
foreach(t news news_contract news_stream providers news_facts news_email news_hot news_backcheck news_watch)
  add_executable(test_${t} tests/test_${t}.cpp)
  target_link_libraries(test_${t} PRIVATE osa_lib_news)
  target_include_directories(test_${t} PRIVATE tests)
  target_compile_definitions(test_${t} PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
  add_test(NAME ${t} COMMAND test_${t})
endforeach()
# the feeds registry (etc/feeds.json, docs/data_providers.md "The feeds registry"): the catalog, the loader, the hot
# reload, a disabled provider skipped (not a FAIL), the last paid one disabled (a FAIL), no key loaded for it
add_executable(test_feeds tests/test_feeds.cpp)
target_link_libraries(test_feeds PRIVATE osa_lib_news osa_lib_brokerapi)
target_include_directories(test_feeds PRIVATE tests)
target_compile_definitions(test_feeds PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME feeds COMMAND test_feeds)
add_test(NAME feeds_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_feeds_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa> $<TARGET_FILE:osa_services>)
# A497: the readiness rules script (automate/osa_ready_policy.py) and `osa ready write`
add_test(NAME ready_policy COMMAND python3 -I ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_ready_policy.py ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
# A499: `osa replay day` and the day-diff script (automate/osa_day_diff.py)
add_test(NAME day_diff COMMAND python3 -I ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_day_diff.py ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
foreach(t hold_data hold_data_parity)
  add_executable(test_${t} tests/test_${t}.cpp)
  target_link_libraries(test_${t} PRIVATE osa_lib_hold_data)
  target_include_directories(test_${t} PRIVATE tests)
  target_compile_definitions(test_${t} PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
  add_test(NAME ${t} COMMAND test_${t})
endforeach()
target_link_libraries(test_gui_models PRIVATE osa_lib_gui_model)
add_executable(test_core_admin tests/test_core_admin.cpp)
target_link_libraries(test_core_admin PRIVATE osa_lib_admin)
target_include_directories(test_core_admin PRIVATE tests)
target_compile_definitions(test_core_admin PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME core_admin COMMAND test_core_admin)
# the cockpit's Hold, Picks, Report, System and Memory pages and the news window (gui_model_pages), no display
add_executable(test_gui_pages tests/test_gui_pages.cpp)
target_link_libraries(test_gui_pages PRIVATE osa_lib_gui_model)
target_include_directories(test_gui_pages PRIVATE tests)
target_compile_definitions(test_gui_pages PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME gui_pages COMMAND test_gui_pages)
add_executable(test_output_root tests/test_output_root.cpp)
target_link_libraries(test_output_root PRIVATE osa_lib_core)
target_include_directories(test_output_root PRIVATE tests src/core)
add_test(NAME output_root COMMAND test_output_root)
add_executable(test_lists tests/test_lists.cpp)
target_link_libraries(test_lists PRIVATE osa_lib_lists)
target_include_directories(test_lists PRIVATE tests)
target_compile_definitions(test_lists PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME lists COMMAND test_lists)
add_executable(test_lists_picks tests/test_lists_picks.cpp)
target_link_libraries(test_lists_picks PRIVATE osa_lib_lists)
target_include_directories(test_lists_picks PRIVATE tests)
target_compile_definitions(test_lists_picks PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME lists_picks COMMAND test_lists_picks)
add_executable(test_lists_night tests/test_lists_night.cpp)
target_link_libraries(test_lists_night PRIVATE osa_lib_lists)
target_include_directories(test_lists_night PRIVATE tests)
target_compile_definitions(test_lists_night PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME lists_night COMMAND test_lists_night)
# the TAM / FAM bars file's symbols: the plan run writes them, market history works them out when missing (CHANGELOG A101)
# the feed probe: one probe per chain feed, paid-first FAILs, the Level 2 SKIP, the read-only mailbox, the alert (stubs only)
add_executable(test_feed_probe tests/test_feed_probe.cpp)
target_link_libraries(test_feed_probe PRIVATE osa_lib_feed_probe)
target_include_directories(test_feed_probe PRIVATE tests)
target_compile_definitions(test_feed_probe PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}" OSA_SERVICES_BIN="$<TARGET_FILE:osa_services>")
add_test(NAME feed_probe COMMAND test_feed_probe)
foreach(t market market_parity fetchers sip_gather fam_fund rate_limit)
  add_executable(test_${t} tests/test_${t}.cpp)
  target_link_libraries(test_${t} PRIVATE osa_lib_market)
  target_include_directories(test_${t} PRIVATE tests)
  target_compile_definitions(test_${t} PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
  add_test(NAME ${t} COMMAND test_${t})
endforeach()
# the ported the old OSA core switches (CHANGELOG A55, cpp/src/cores/switches.h)
add_executable(test_switches tests/test_switches.cpp)
target_link_libraries(test_switches PRIVATE osa_lib_manager osa_lib_export)
target_include_directories(test_switches PRIVATE tests)
target_compile_definitions(test_switches PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME switches COMMAND test_switches)
# the manual switches (docs/manual_switches.md): every one off in the defaults (the live cores' snapshot test is private)
add_executable(test_manual_switches tests/test_manual_switches.cpp)
target_link_libraries(test_manual_switches PRIVATE osa_lib_manager osa_lib_export)
target_include_directories(test_manual_switches PRIVATE tests)
target_compile_definitions(test_manual_switches PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME manual_switches COMMAND test_manual_switches)
# the technical entry checks (cores/tech_checks.h, docs/tech_checks.md) and their tech-bars file (market_tech.h)
add_executable(test_tech_checks tests/test_tech_checks.cpp)
target_link_libraries(test_tech_checks PRIVATE osa_lib_manager osa_lib_export osa_lib_market)
target_include_directories(test_tech_checks PRIVATE tests)
target_compile_definitions(test_tech_checks PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME tech_checks COMMAND test_tech_checks)
add_executable(test_screeners tests/test_screeners.cpp)
target_link_libraries(test_screeners PRIVATE osa_lib_manager osa_lib_export)
target_include_directories(test_screeners PRIVATE tests)
target_compile_definitions(test_screeners PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME screeners COMMAND test_screeners)
add_executable(test_tam_report tests/test_tam_report.cpp)
target_link_libraries(test_tam_report PRIVATE osa_lib_tamreport)
target_include_directories(test_tam_report PRIVATE tests)
target_compile_definitions(test_tam_report PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}" OSA_SERVICES_BIN="$<TARGET_FILE:osa_services>")
add_dependencies(test_tam_report osa_services)
add_test(NAME tam_report COMMAND test_tam_report)
# the TAM report pages and charts against the old OSA's 12/18 run (A218)
add_executable(test_tam_pages tests/test_tam_pages.cpp)
target_link_libraries(test_tam_pages PRIVATE osa_lib_tamreport)
target_include_directories(test_tam_pages PRIVATE tests)
target_compile_definitions(test_tam_pages PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME tam_pages COMMAND test_tam_pages)
target_link_libraries(test_fam_fund PRIVATE osa_lib_audit)
# OSA's own company ratios, the EPS flag and the A219 FAM score: ANT, MARA and AI goldens (CHANGELOG A219)
add_executable(test_fam_calc tests/test_fam_calc.cpp)
target_link_libraries(test_fam_calc PRIVATE osa_lib_market osa_lib_hold_data)
target_include_directories(test_fam_calc PRIVATE tests)
target_compile_definitions(test_fam_calc PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME fam_calc COMMAND test_fam_calc)
# the HTTPS transport through the conformance suite on a loopback HTTPS mock (a throwaway test CA made at run time)
add_executable(test_brokers_https tests/test_brokers_https.cpp)
target_link_libraries(test_brokers_https PRIVATE osa_lib_manager osa_lib_export OpenSSL::SSL OpenSSL::Crypto Threads::Threads)
target_include_directories(test_brokers_https PRIVATE tests)
target_compile_definitions(test_brokers_https PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME brokers_https COMMAND test_brokers_https)
# the Webull Level 2 shadow read (CHANGELOG A90, cpp/src/brokerapi/api_depth.h): a stub transport only
add_executable(test_webull_depth tests/test_webull_depth.cpp)
target_link_libraries(test_webull_depth PRIVATE osa_lib_live)
target_include_directories(test_webull_depth PRIVATE tests)
target_compile_definitions(test_webull_depth PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME webull_depth COMMAND test_webull_depth)
# a SIP core's picks to its Webull watch list (CHANGELOG A211, cpp/src/brokerapi/api_watchlist.h): a stub transport only
add_executable(test_webull_watchlist tests/test_webull_watchlist.cpp)
target_link_libraries(test_webull_watchlist PRIVATE osa_lib_live)
target_include_directories(test_webull_watchlist PRIVATE tests)
target_compile_definitions(test_webull_watchlist PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME webull_watchlist COMMAND test_webull_watchlist)
add_test(NAME broker_https_isolation COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_https_isolation.sh ${OSA_BUILD_REPO}
         $<TARGET_FILE:osa_services> $<TARGET_FILE:osa_market> $<TARGET_FILE:osa>)
add_test(NAME core_files_valid COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_core_files.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
add_test(NAME upload_dry_run COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_upload_dry.sh ${OSA_BUILD_REPO})
add_test(NAME upload_run COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_upload_run.sh ${OSA_BUILD_REPO})
add_test(NAME repo_dir COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_repo_dir.sh ${OSA_BIN_DIR})
add_test(NAME sip_plan_wiring COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_sip_plan_wiring.sh ${OSA_BUILD_REPO})
add_test(NAME maint_script COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_maint.sh ${OSA_BUILD_REPO})
add_test(NAME replay_archive COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_replay_archive.sh ${OSA_BUILD_REPO})
add_test(NAME memory_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_memory_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
add_test(NAME memory_repl_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_memory_repl_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
# A210: osa manager --group all|rules|ai on a scratch data root (locks, stop, ensure, a frozen / killed ai manager)
add_test(NAME manager_groups_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_manager_groups_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
set_tests_properties(manager_groups_cli PROPERTIES TIMEOUT 300)
# the windows' headless snapshots: only with wx, and only under a private headless display (else SKIP)
if(OSA_WINDOW_PROGRAMS)
  add_test(NAME gui_snapshots COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_gui_snapshot.sh ${OSA_BUILD_REPO} ${OSA_BIN_DIR})
  set_tests_properties(gui_snapshots PROPERTIES TIMEOUT 240)
endif()
add_executable(test_audit_anchor tests/test_audit_anchor.cpp)
target_link_libraries(test_audit_anchor PRIVATE osa_lib_audit_anchor osa_lib_core)
target_include_directories(test_audit_anchor PRIVATE tests)
target_compile_definitions(test_audit_anchor PRIVATE OSA_BUILD_REPO="${OSA_BUILD_REPO}")
add_test(NAME audit_anchor COMMAND test_audit_anchor)
add_test(NAME audit_anchor_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_audit_anchor_cli.sh $<TARGET_FILE:osa>)
add_test(NAME audit_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_audit_cli.sh $<TARGET_FILE:osa>)
add_test(NAME alert_push_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_alert_push_cli.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa>)
add_test(NAME broker_check_cli COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_broker_check.sh $<TARGET_FILE:osa>)
add_test(NAME cli_help COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_cli_help.sh ${OSA_BUILD_REPO} $<TARGET_FILE:osa> $<TARGET_FILE:osa_services>)
# The engine against the Python code base's synthetic fixtures (tests/fixtures/*/make_goldens.sh): each run in a
# temporary copy must write the fixture's expected files byte for byte (cpp/tests/run_golden.sh).
foreach(fx hold_synth lists_synth market_synth market_chain_synth market_store_synth tam_report_synth sip_synth
        sip_conf_synth sip_pages_synth sip_gather_synth news/feed news/hot news/replay_2026-12-11 news/email news/contract
        news_calendar_2026-11 replay_archive_synth replay_synth site_synth)
  string(REPLACE "/" "_" _gname "golden_${fx}")
  add_test(NAME ${_gname} COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/run_golden.sh ${OSA_BUILD_REPO}
           $<TARGET_FILE_DIR:osa_services> ${CMAKE_BINARY_DIR} ${fx})
  set_tests_properties(${_gname} PROPERTIES TIMEOUT 900)
endforeach()
endif()
