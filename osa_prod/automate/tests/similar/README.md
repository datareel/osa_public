# automate/tests/similar

The cases, fixture and recorded answers of `automate/tests/run_osa_similar_tests.sh`: similar setups in C++
(`cpp/osa_trader/similar.h`, `cpp/bin/osa_similar`) against osa_public's `python/osa_sip/osa_sip/similar.py`.
Synthetic data only (no real trades, tickers or accounts).

## Files

| File | What it is for |
|---|---|
| cli_cases.txt | the osa_similar command lines (one a line); the fixture's --exports / --annotations / --history are added |
| hook_inline.json | the trader hook script (osa_similar --hook-test): entry decisions with list rows, sessions, prices and times, prior 'similar' ledger lines, a day rollover; @FIX@ / @CACHE@ filled by the suite |
| bg_cold.tpl | the background load script: an answer while loading, the wait, the answer after |
| bg_warm.tpl | one decision: fills the setup cache, then the warm-cache wait and the changed-export case |
| replay_setup.sh | the scratch dry_run replay day: one archived list with one ticker (SIMX) and its recorded 5 minute bars |
| README.md | this file |

## Directories

| Directory | What it holds |
|---|---|
| fixture/ | the learning exports (export/YYYY/MM/DD[.vN].txt: a superseded 11.txt beside 11.v2.txt, the reader's v1 test day 11/05), annotations.jsonl (learn false, another account, a repeated id, a bad line) and the SIP run inputs (history/: universe, top 10 and candidates CSVs) |
| expected/ | osa_public's answers on the same inputs: cli_NN.txt (stdout, then rc=N) and hook_inline.txt (the 'similar' line data or null per decision); `OSA_CORE_PY_DIR=... run_osa_similar_tests.sh --record` writes them again |
