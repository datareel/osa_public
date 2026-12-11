# osa_calendar

US market early closes (half days) for the cron lines: automate/osa_early_close.sh asks it whether a day closes
early, so each 16:00 job has a 13:00 twin line.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_calendar` -> cpp/bin/osa_calendar |
| Runs from | automate/osa_early_close.sh (cron line guards) |
| Reads | $OSAetc (or $OSAvar)/osa_sip_manager/config.json "early_closes" |
| Development version | osa_public python/osa_sip/osa_sip/market_calendar.py |

## Files

| File | What it is for |
|---|---|
| osa_calendar.cpp | kind / show / list on cpp/osa_managers/market_calendar.h |

## Build and test

    cmake --build cpp/build -j4 --target osa_calendar
    cpp/bin/osa_calendar list
