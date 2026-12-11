# osa_news_calendar

The news database's calendar branch input in C++: scheduled macro releases, FOMC meetings and company earnings, one
JSONL file per scheduled ET day (`<db>/news/calendar/<YYYY-MM-DD>/calendar.jsonl`), which cpp/bin/osa_news_db turns
into CalendarDay / CalendarEntry objects. Same commands, options, fields, line order and stdout as the DEV Python.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_news_calendar` -> cpp/bin/osa_news_calendar |
| Runs from | automate/osa_news_calendar.sh (cron 05:45 / 12:45 / 18:45, node gated; also `osa_news.sh calendar`) |
| Reads | federalreserve.gov FOMC calendar, bea.gov and census.gov release schedules, Finnhub earnings + economic calendars (FINNHUB_API_KEY), FRED release dates and ALFRED actuals (FRED_API_KEY), `<out>/inputs/` (a saved BLS schedule: bls*.ics, cpi.htm, ...; manual.jsonl) |
| Writes | `<out>/<day>/calendar.jsonl` (append-only: a changed state adds a line), `<out>/inputs/manual.jsonl` (set); `<out>` = $OSAdb/news/calendar |
| Development version | osa_public python/osa_news/osa_news/calendar (sources.py, entries.py, __main__.py) |

## Files

| File | What it is for |
|---|---|
| osa_news_calendar.cpp | fetch / set / show, the HTTP client (libcurl; the PROD test options --now, --replay, --record) |
| cal_sources.h | the sources: FOMC, BEA, Census page parsers, BLS saved files, Finnhub earnings / economic, FRED dates and actuals |
| cal_entries.h | the entries: ids, merging with revisions (both sources), status and surprise, FRED's actual, manual overrides, the store |
| cal_json.h | what must match the Python byte for byte: json.dumps (float repr, ensure_ascii), truthiness, float(), round(), html.unescape, Unicode whitespace |
| html_entities.h | the HTML5 named character references (generated once from the standard's table) |

## Build and test

    cmake --build cpp/build -j4 --target osa_news_calendar
    automate/tests/run_osa_news_calendar_tests.sh                 # offline: recorded answers vs the DEV Python's output
    OSA_NEWS_CALENDAR_PARITY=1 automate/tests/run_osa_news_calendar_tests.sh   # + the DEV Python run now
    OSA_NEWS_CALENDAR_LIVE=1 automate/tests/run_osa_news_calendar_tests.sh     # + one live fetch, both on its answers

## Notes

- Keys from the environment only (osa_keys.sh news), never in an argv, a file or a log; error texts redact them.
  FRED's key goes in its query (FRED's API has no header for it); the recorded answer keys drop it.
- bls.gov refuses automated clients: BLS's schedule is never requested (bls_file reads what a person saved, or FRED).
- Finnhub's economic calendar is a premium endpoint: a 403 is reported as `not_on_plan` and the official schedules
  stand alone (the current key's plan, 11/20).
- The page parsers follow the DEV regular expressions match for match, written out by hand (std::regex is not safe
  on 100 KB pages). Known gaps, none seen in the pages: Python's Unicode-aware `lower()` and `\d` (ASCII here), and
  NaN / Infinity in a stored line (Python reads them, nlohmann does not; no source gives them).
