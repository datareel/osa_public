# automate/tests/hold_trader

Helpers of `automate/tests/run_osa_hold_trader_tests.sh` (the C++ hold trader against osa_public's broker/hold.py).

## Files

| File | What it is |
|---|---|
| make_scripts.py | the parity scripts: the hand made cases of osa_public's test_hold_trader.py, a Claude_AI hold core's canned decisions (applied, clamped, ignored, late, stale, invalid), the macro events (case_macro_*: shadow, on, disabled) and the real TAM / FAM plan books (osa_public's model runs on its offline fixtures) over two weeks of bars, plus the replay's data roots and bars files |
| hold_parity.py | the Python side: a script through broker/hold.py into a work folder (the C++ side: osa_hold_trader script) |
| macro_run_fixture.py | the macro run parity's fixture: the TAM or FAM model's recorded bars from osa_public's fixture provider (FAM: and the company fundamentals cache it read), a saved screener table with sectors, a macro events.json |
| hold_manager_sim.py | the Python side of cpp/bin/hold_manager_sim_test: manager.py on a script of ticks (fake clock and children) |
| hold_manager_slots.py | the Python side of cpp/bin/hold_manager_slots_test: manager.py's day slots with the trader off and on |

## Directories

| Directory | What it holds |
|---|---|
| real/ | the production TAM / FAM plan books of 11/23 (copied read-only from the main data root): the real-data parity cases |
| sims/ | the hold manager's tick scripts (yield windows and SIP's run lock, the light jobs and uploads, the agent after a run) |
