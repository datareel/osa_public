# osa_macro

The macro events (CPI 08:30, FOMC 14:00 + press conference 14:30, PPI / jobs / PCE / minutes off by default) in C++:
the calendar, the readings and their surprise / reaction scale (-2..+2, + = hot inflation / a hawkish Fed: measured,
never forecast), the SIP run's macro record, the published events.json, and the command line. Every rule built on it
may only block, cancel, shrink or tighten, and every one is off by default.

| | |
|---|---|
| Status | production port, nothing installed (no cron line; every rule off: macro_mode off, macro_pre_score_factor 1, the hold block disabled) |
| Language | C++ |
| Builds | `osa_macro` -> cpp/bin/osa_macro, `osa_macro_parity` -> cpp/bin/osa_macro_parity (test program) |
| Runs from | automate/osa_macro.sh (by hand); macro.h is compiled into osa_trader (macro_gate.h), osa_sip_driver (the run's macro_record) and the hold helper (cpp/osa_hold/hold_macro.h) |
| Reads | `$OSA_DATA/etc/macro_calendar.json` (input, hand-kept; until `install` the repo copy data/macro/macro_calendar.json), `$OSA_DATA/db/macro/readings.json`, Alpaca 1 minute bars (react; keys from the environment only), `<db>/news/calendar` (news) |
| Writes | `$OSA_DATA/db/macro/readings.json` (set / react; durable), `$OSA_DATA/proc/macro/events.json` (set / react / publish; rebuilt from the two inputs), `$OSA_DATA/etc/macro_calendar.json` (install --yes) |
| Development version | osa_public python/osa_macro (calendar_db.py, scale.py, published.py, reaction.py, cli.py, hold.py) and python/osa_sip/osa_sip/broker/macro_gate.py; docs/automation/osa_macro.md there |

## Files

| File | What it is for |
|---|---|
| macro.h | calendar_db.py + scale.py + published.py + reaction.py: the calendar and readings files, the day's events and blackout windows, the reading of an event (manual > consensus vs actual > the market reaction), for_run / run_record (settings.macro_record of a SIP run), validate, events.json build / load, the reaction from 1 minute bars |
| osa_macro.cpp | the command line: list, next, check, set, react, show, publish, install as cli.py, and news (PROD only: the calendar's CPI / FOMC against the news calendar's, cpp/osa_news_calendar) |
| macro_parity.cpp | osa_macro_parity: the macro code on recorded cases (automate/tests/macro/cases.json), one JSON line per case, byte-equal to the Python's (automate/tests/macro/dev_macro.py) |

## Build and test

    make -C cpp/build osa_macro osa_macro_parity
    automate/tests/run_osa_macro_tests.sh                                    # offline, against recorded Python answers
    OSA_PARITY_DEV=~/git/osa_public automate/tests/run_osa_macro_tests.sh    # + the Python live, the SIP lists, the driver

## Use

    automate/osa_macro.sh list [--from DAY] [--days 45] [--types all|CPI,FOMC]
    automate/osa_macro.sh next | check [--file PATH] | show DAY [EVENT] | publish
    automate/osa_macro.sh set 2026-12-10 CPI --consensus core_mom=0.3 --prior core_mom=0.2 --actual core_mom=0.4
    automate/osa_macro.sh set 2026-12-09 FOMC hawkish            # a manual step wins; 'clear' removes it
    automate/osa_macro.sh react 2026-12-10 CPI [--dry-run]       # SPY / QQQ / TLT / UUP 1, 5, 15 min after
    automate/osa_macro.sh install [--yes] [--force]              # dry run unless --yes
    automate/osa_macro.sh news [--from DAY] [--days N]           # the macro calendar against db/news/calendar

## Notes

- The consumers, all off by default: the SIP trader's macro rule (cpp/osa_trader/macro_gate.h; TradeSettings macro_*,
  macro_mode off / shadow / on, live shadow at most), the SIP lists' Macro_Event / Macro_Surprise columns (the driver
  records the run's macro_record; empty unless the day has an event) and macro_pre_score_factor (1 = off), the TAM /
  FAM hold advice (cpp/osa_hold/hold_macro.h; core.json "macro" block, enabled false).
- The trade settings defaults (cpp/osa_trader/settings_defaults.h) and the SIP settings record
  (cpp/osa_sip_driver/sip_settings_defaults.h) are generated from osa_public's Python: regenerate them after any
  macro_* setting changes there (cpp/osa_trader/gen_settings_defaults.py with OSA_PUBLIC_REPO, and osa_public's
  cpp/osa_sip_driver/gen_sip_settings.py).
- The news calendar (cpp/osa_news_calendar, db/news/calendar) fetches FOMC and the BLS / BEA dates and actuals too;
  `news` compares the two calendars' CPI and FOMC days and times. The readings are still entered by hand or from the
  market reaction (no consensus source).
- Test options, never in production: OSA_MACRO_NOW (a fixed clock), OSA_MACRO_BARS (react's bars from a file),
  OSA_MACRO_NEWS_CALENDAR (the news calendar folder).
