# automate/tests/macro

The cases, the development side and the recorded answers of run_osa_macro_tests.sh.

| | |
|---|---|
| Status | production tests |
| Language | Python (the development side), JSON |
| Runs from | automate/tests/run_osa_macro_tests.sh |
| Development version | osa_public python/osa_macro and python/osa_sip/osa_sip/broker/macro_gate.py, trader.py |

## Files

| File | What it is for |
|---|---|
| gen_cases.py | writes cases.json (the real calendar data/macro/macro_calendar.json plus synthetic rows, readings, settings, trader steps, hold queries) |
| cases.json | the parity cases cpp/bin/osa_macro_parity and dev_macro.py both run |
| dev_macro.py | the cases through osa_public's Python (OSA_PARITY_DEV): the trader's _macro_* methods on a stand-in trader with the real Ledger |
| dev_cli.py | osa_public's osa_macro.cli on a fixed clock (OSA_MACRO_NOW) and file bars (OSA_MACRO_BARS), as the C++ program's test options |
| sip_lists.py | osa_public's SessionGainerSpots SIP run fixture through this repo's cpp/bin/osa_sip_run with a macro record (the Macro_Event / Macro_Surprise columns and the pre-market factor, C++ lists = Python lists) |

## Directories

| Directory | What it is for |
|---|---|
| expected/ | the recorded Python answers (its own README.md) |
