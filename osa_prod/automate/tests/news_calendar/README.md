# automate/tests/news_calendar

The recorded answers, inputs and expected output of run_osa_news_calendar_tests.sh (cpp/bin/osa_news_calendar).

| | |
|---|---|
| Status | test data |
| Language | text (HTTP answers, JSONL), Python (dev_replay.py: the opt-in DEV side only, never production) |
| Runs from | automate/tests/run_osa_news_calendar_tests.sh |
| Reads | - |
| Writes | expected/ again with OSA_NEWS_CALENDAR_RECORD_EXPECTED=1 (from the DEV Python) |

## Files

| File | What it is for |
|---|---|
| dev_replay.py | osa_public's DEV osa_news.calendar main() with a fixed now and these answers (the C++ --now / --replay twin) |

## Directories

| Directory | What it is for |
|---|---|
| answers/ | one HTTP answer a file, `<key>.body` or `<key>.status` (the key: the URL without scheme and api_key): the FOMC, BEA and Census pages of 2026-11-11 (US government pages) and synthetic Finnhub / FRED answers; no keys |
| inputs/ | a saved BLS schedule (synthetic bls.ics, cpi.htm) and a file that is not one, copied into the scratch calendar's inputs/ |
| expected/ | what the DEV Python wrote over the steps: steps.txt (each step's exit code and stdout), out.requests (the request keys in order), out/ (the calendar tree) |
