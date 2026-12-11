# CMake build for the OSA C++ programs.
#
# Builds the vendored DataReel 7 library (3plibs/datareel), the OSA
# support library (common/) and the programs osa_public keeps in C++ (README.md:
# the object database and bar store writers and readers, which have no Python API), and writes the
# programs to bin/ so the OSA scripts find them in one place.
#
#   cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
#   cmake --build build -j
#
# The DataReel copy is pinned on purpose: a new DataReel release never
# changes OSA until the copy in 3plibs/datareel is updated.

cmake_minimum_required(VERSION 3.16)
project(OSA_CPP LANGUAGES CXX)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Same database settings as the DataReel 5.10 makefiles used
# (64-bit engine, native types), so any database file stays readable
set(DATAREEL_64BIT_DATABASE ON CACHE BOOL "" FORCE)
set(DATAREEL_NATIVE_TYPES ON CACHE BOOL "" FORCE)
set(DATAREEL_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
add_subdirectory(3plibs/datareel datareel EXCLUDE_FROM_ALL)

# OSA support library: logging, data structures, utilities
add_library(osa_common STATIC
  common/m_data_structs.cpp
  common/m_log.cpp
  common/m_utils.cpp)
target_include_directories(osa_common PUBLIC include)
target_link_libraries(osa_common PUBLIC DataReel::datareel)

set(OSA_PROGRAMS read_finviz_stocks_list read_sar_macd_data read_trend_forecast)
foreach(prog ${OSA_PROGRAMS})
  add_executable(${prog} ${prog}/${prog}.cpp ${prog}/m_thread.cpp)
  target_include_directories(${prog} PRIVATE ${prog})
  target_link_libraries(${prog} PRIVATE osa_common)
  set_target_properties(${prog} PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
endforeach()

# gxrepl (DataReel 7.3 page-shipping replication, retired 11/19) is no longer built: DataReel 7.5 removed
# utils/gxrepl (datareel 0f7a8503); replication is gxObjRepl.

# The C++ windows (osamon and the monitor / trade windows) and the C++ app launcher moved to osa_prod on
# 11/23/2026 (the owner: osa_prod is their only home). osa_public keeps the Python Tk windows and the Python launcher.

# The OSA realtime object database writer (phase 2; news first): DataReel 7 gxDatabase + gxBtree, no GUI.
# On a live node build only this target: cmake --build build --target osa_ingest
# SQLite, vendored (3plibs/sqlite/VENDORED.txt): the news database's second backend (osa_ingest --backend sqlite)
enable_language(C)
add_library(osa_sqlite STATIC 3plibs/sqlite/sqlite3.c)
target_include_directories(osa_sqlite PUBLIC 3plibs/sqlite)
target_compile_definitions(osa_sqlite PRIVATE SQLITE_THREADSAFE=1 SQLITE_DEFAULT_WAL_SYNCHRONOUS=1
                           SQLITE_OMIT_LOAD_EXTENSION SQLITE_DQS=0)
find_package(Threads REQUIRED)
target_link_libraries(osa_sqlite PUBLIC Threads::Threads ${CMAKE_DL_LIBS})
if(NOT WIN32)
  target_link_libraries(osa_sqlite PUBLIC m)
endif()

add_executable(osa_ingest osa_ingest/osa_ingest.cpp)
target_include_directories(osa_ingest PRIVATE osa_ingest 3plibs/third_party)
target_link_libraries(osa_ingest PRIVATE DataReel::datareel osa_sqlite)
if(MSVC)                                    # Windows (osa_ingest/osa_platform.h): the CRT's "secure" warnings off
  target_compile_definitions(osa_ingest PRIVATE _CRT_SECURE_NO_WARNINGS)
  target_compile_options(osa_ingest PRIVATE /utf-8 /EHsc)
endif()
set_target_properties(osa_ingest PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
# 11/13/2026: a test tool only (test_osa_ingest.py): not in the default build, never installed
add_executable(osa_day_reader_probe EXCLUDE_FROM_ALL osa_ingest/osa_day_reader_probe.cpp)
target_include_directories(osa_day_reader_probe PRIVATE osa_ingest osa_news_db osa_learn_db osa_forecast_db osa_market
                           3plibs/third_party)
target_link_libraries(osa_day_reader_probe PRIVATE DataReel::datareel osa_sqlite)

# The news object database (osa_news_db/, docs/design/osa_news_oodb.md): typed news objects beside osa_ingest (shadow)
# The nightly exports are gzipped (DD.txt.gz, news_export.h); without zlib they are written as plain DD.txt
find_package(ZLIB)
add_executable(osa_news_db osa_news_db/osa_news_db.cpp)
target_include_directories(osa_news_db PRIVATE osa_news_db osa_ingest osa_market 3plibs/third_party)
target_link_libraries(osa_news_db PRIVATE DataReel::datareel osa_sqlite)
if(MSVC)
  target_compile_definitions(osa_news_db PRIVATE _CRT_SECURE_NO_WARNINGS)
  target_compile_options(osa_news_db PRIVATE /utf-8 /EHsc)
endif()
set_target_properties(osa_news_db PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
if(ZLIB_FOUND)
  target_link_libraries(osa_news_db PRIVATE ZLIB::ZLIB)
  target_compile_definitions(osa_news_db PRIVATE OSA_NEWS_GZIP=1)
endif()

# News learning as objects (osa_news_db/news_learn_db.cpp, design step 2): osa_learn_ingest's replacement, in shadow
add_executable(osa_news_learn_db osa_news_db/news_learn_db.cpp)
target_include_directories(osa_news_learn_db PRIVATE osa_news_db osa_ingest 3plibs/third_party)
target_link_libraries(osa_news_learn_db PRIVATE DataReel::datareel)
if(MSVC)
  target_compile_definitions(osa_news_learn_db PRIVATE _CRT_SECURE_NO_WARNINGS)
  target_compile_options(osa_news_learn_db PRIVATE /utf-8 /EHsc)
endif()
set_target_properties(osa_news_learn_db PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
if(ZLIB_FOUND)
  target_link_libraries(osa_news_learn_db PRIVATE ZLIB::ZLIB)
  target_compile_definitions(osa_news_learn_db PRIVATE OSA_NEWS_GZIP=1)
endif()

# The learning object database (osa_learn_db/): TradingDay > Session > Run > Decision > Order / Trade / reviews, on the
# news database's object layer (osa_news_db/news_store.h), minute bars from osa_market
add_executable(osa_learn_db osa_learn_db/osa_learn_db.cpp)
target_include_directories(osa_learn_db PRIVATE osa_learn_db osa_news_db osa_market osa_ingest 3plibs/third_party)
target_link_libraries(osa_learn_db PRIVATE DataReel::datareel)
set_target_properties(osa_learn_db PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")

# The learning database (osa_ingest/osa_learn_ingest.cpp): the learn job's JSONL in a DataReel OODB
# (zlib reads the archived .jsonl.gz days; without zlib the target is skipped, osa_ingest is not)
find_package(ZLIB)
if(ZLIB_FOUND)
  add_executable(osa_learn_ingest osa_ingest/osa_learn_ingest.cpp)
  target_include_directories(osa_learn_ingest PRIVATE osa_ingest 3plibs/third_party)
  target_link_libraries(osa_learn_ingest PRIVATE DataReel::datareel ZLIB::ZLIB)
  if(MSVC)
    target_compile_definitions(osa_learn_ingest PRIVATE _CRT_SECURE_NO_WARNINGS)
    target_compile_options(osa_learn_ingest PRIVATE /utf-8 /EHsc)
  endif()
  set_target_properties(osa_learn_ingest PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
  # The pattern database (osa_ingest/osa_pattern_ingest.cpp): the pattern job's JSONL in its own DataReel OODB
  add_executable(osa_pattern_ingest osa_ingest/osa_pattern_ingest.cpp)
  target_include_directories(osa_pattern_ingest PRIVATE osa_ingest 3plibs/third_party)
  target_link_libraries(osa_pattern_ingest PRIVATE DataReel::datareel ZLIB::ZLIB)
  if(MSVC)
    target_compile_definitions(osa_pattern_ingest PRIVATE _CRT_SECURE_NO_WARNINGS)
    target_compile_options(osa_pattern_ingest PRIVATE /utf-8 /EHsc)
  endif()
  set_target_properties(osa_pattern_ingest PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
else()
  message(STATUS "osa_learn_ingest skipped: no zlib")
endif()

# ----------------------------------------------------------- #
# The market bar store (docs/automation/osa_core_engine.md): osa_market, the one writer of the market bar store
# (DataReel 7 OODB) and its reader. The core engine's evaluator is Python (osa_sip.osa_core_eval); the C++
# osa_core_eval is osa_prod's.
# ----------------------------------------------------------- #
add_executable(osa_market osa_market/osa_market.cpp)
target_include_directories(osa_market PRIVATE osa_market osa_ingest 3plibs/third_party)
target_link_libraries(osa_market PRIVATE DataReel::datareel)
set_target_properties(osa_market PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")

# The bar store must round as Python / pandas do: no fused multiply-add contraction (GCC contracts a*b + c*d into an
# FMA on x86-64-v3, RHEL 10's baseline, and that changes the last bit of an EWM or a VWAP)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
  target_compile_options(osa_market PRIVATE -ffp-contract=off)
endif()

# The forecast store (osa_forecast_db/, docs/automation/osa_sip_cone.md): the cones and their scores as typed objects,
# one POD per ET day, on the news database's object layer (forecast_objects.h, forecast_store.h, forecast_db.h).
# The cones themselves are evaluated and drawn in Python (python/osa_sip/osa_sip/forecast); osa_sip_cone is osa_prod's.
add_executable(osa_forecast_db osa_forecast_db/osa_forecast_db.cpp)
target_include_directories(osa_forecast_db PRIVATE osa_forecast_db osa_news_db osa_ingest 3plibs/third_party)
target_link_libraries(osa_forecast_db PRIVATE DataReel::datareel)
set_target_properties(osa_forecast_db PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bin")
