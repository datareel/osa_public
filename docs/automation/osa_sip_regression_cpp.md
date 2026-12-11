# The SIP regression models in C++ (cpp/osa_regression_fit)

**osa_public, 11/23/2026:** the live corrections are always the Python fit's. `osa_sip_regression.sh fit` no longer
reads the `fit.<model>` switch or runs the C++ shadow after each fit; `osa_sip_regression_cpp.sh shadow` compares
osa_prod's `osa_regression_fit` (`$OSA_PROD_REPO/cpp/bin`) with the Python fit by hand. The rest of this page
describes osa_prod.

design rule 2026-11-04: port the regression models to C++, running side by side by Mon 11/09. Python is the
development version, C++ the compiled production version once it is proven; the Python fits
(`python/osa_sip/osa_sip/regression/`) stay as the dev version and the reference. Nothing in Python changes.

`cpp/bin/osa_regression_fit` fits both models (`sip`, `sip_trader`) from the same inputs as the Python fits
(`validation/learning.jsonl`, `validation/sip_session_scores.json`, the trader ledgers
`trading/<api>/<mode>/<day>.jsonl`), and writes the same `corrections.json` schema and the same reports. The caps,
the shrinkage, the 5 trade activation and the "live takes only paper's size / floor" rule are unchanged: the fits
write what the Python fits write, and the readers (`apply.py` for SIP and the trader, `osa_sip_run` from the run
inputs) are untouched. The 36 h maximum age and the UTC offset rule stay where they are applied (`store.read`);
the C++ `generated` time carries its offset like the Python one.

Build (not committed, built on the node like `osa_sip_run`):

    cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_regression_fit

## Shadow (the default)

After every real fit, `automate/osa_sip_regression.sh fit` (what the regression managers run) runs
`automate/osa_sip_regression_cpp.sh shadow --model M`, when the binary is built and the shadow is not parked:

1. `osa_regression_fit --model M --data $OSA_DATA` copies the inputs into
   `$OSA_DATA/var/osa_regression_cpp/M/snapshot/` and fits that copy into `$OSA_DATA/var/osa_regression_cpp/M/`
   (`corrections.json`, `history/`, `report/M_regression.{json,html}`, `last_fit.json`). Never the live
   `var/osa_regression/M/corrections.json`, never `proc/admin`.
2. `python -m osa_sip.regression.cpp_shadow compare --model M` fits the same snapshot in Python at the C++ fit's own
   `generated` time and compares: every field, the file's bytes, and both report files. Results:
   `compare.txt` (readable), `compare.json`, and one line per compare in `parity.jsonl`.

The shadow's output goes to `$OSAlogs/osa_regression_cpp_M_YYYYMMDD.log`, so the fit's last output line (the
manager's summary) is unchanged. It runs at nice 10 with a 180 s limit (`OSA_REGRESSION_CPP_TIMEOUT`), inside the
manager's fit time limit; a failed Python fit skips it.

    automate/osa_sip_regression_cpp.sh status                 the switch and the last compare of each model
    automate/osa_sip_regression_cpp.sh shadow --model sip     one shadow fit + compare now
    automate/osa_sip_regression_cpp.sh park | unpark          stop / resume the shadow (var/osa_regression_cpp/shadow_parked)

`OSA_REGRESSION_SHADOW=off` in the fit's environment also skips it.

## The switch (default off)

Who writes the live corrections, first that is set:

1. `OSA_REGRESSION_FIT=python|cpp` in the fit's environment (the emergency switch);
2. `$OSA_DATA/var/osa_regression_cpp/fit.<model>` (one word, read at every fit: no restart):
   `automate/osa_sip_regression_cpp.sh switch --model M cpp|python|default`;
3. else `python`.

With `cpp` (coordinator 11/06: C++ production, the Python fit kept as its gate, automatic fallback), each real fit is:

1. the C++ fit of a fresh snapshot of the inputs into the shadow folder (`osa_regression_fit`, under
   `OSA_REGRESSION_CPP_TIMEOUT`, 180 s);
2. the Python fit of the same snapshot at the C++ fit's own `generated` time, compared field by field
   (`cpp_shadow compare`: 1e-9, the reports byte for byte);
3. only on a match: the same C++ fit written live, from that snapshot as it is (`--live --from-snapshot
   <shadow>/snapshot --now <generated>`): exactly the document the compare checked.

A C++ error, a timeout, a difference, a failed compare or a failed live write = the Python fit writes the live
corrections (`WARNING ... FALLBACK` in the fit's output). Each fit adds one line to
`$OSA_DATA/var/osa_regression_cpp/fit_gate.jsonl` (`published` cpp / python, `why`). The fit's last output line is the
summary either way (the manager keeps it). A missing binary with the switch on cpp runs the Python fit (logged).
Rollback: `osa_sip_regression_cpp.sh switch --model M python` (the next fit).

The fit check off (design rule 11/09, shadow_checks.py): `$OSA_DATA/var/osa_regression_cpp/fit_check.off` (touch; rollback:
rm) or `OSA_REGRESSION_FIT_CHECK=off` (wins; `on` overrides the file). With the switch at cpp each fit is then one
`osa_regression_fit --live` (it snapshots the inputs and fits that copy, writing the same document the gate's steps
1 + 3 write: tests/test_shadow_checks.py FitCheck, byte for byte at one time); no shadow fit and no Python compare.
A C++ error or a timeout = the Python fit (FALLBACK), as with the check on. fit_gate.jsonl lines say `"check": "off"`.

`OSA_REGRESSION=off` still turns every correction off where they are applied; neither fit reads it.

Cut-over gate (coordinator 11/06, for Mon 11/09): every recorded fit of 11/02-11/06 replayed equal (`regression.cpp_replay`), the tests, then the owner's word.

## Parity and tolerance

The comparer's numeric tolerance is 1e-9 absolute, but the target met is byte for byte: the C++ file is
`json.dumps(indent=1, sort_keys=True)` of the Python fit, so `bytes_equal` is the real bar and the 1e-9 only keeps
a ULP-level change from being called a difference while the report still shows it. Rounded fields (score
offsets to 0.01, factors to 0.0001, ...) flip by a whole rounding step when an input to `round()` moves by an ULP
across a tie, so ULP-level drift is not harmless; the port therefore reproduces the Python float order exactly:

- `sum()`: CPython 3.12+ adds floats with Neumaier compensated summation (both nodes run 3.12.15). A left to right
  sum in C++ changed the bytes of 74 of 80 fixture fits and moved 3 of them beyond 1e-9 (a rounding flip), so
  `reg_py.h` `py_sum` is CPython's algorithm (3,000 of 3,000 random sums bit-equal).
- `round(x, n)` = printf's `%.nf` (both round the exact binary value, ties to even); `x ** 2` and `log1p` go
  through libm like CPython (no constant folding); `-ffp-contract=off` (no fused multiply-add).
- `min` / `max` keep Python's argument rules (NaN stays put), `json.loads` keeps NaN / Infinity
  (`learning.jsonl` carries NaN features), ints stay ints, keys keep their order for the findings and the report.
- The ridge regression is the same Gaussian elimination (pivot choice, loop order, `sum` of each dot product).

Results 2026-11-04 (`python/osa_sip/tests/test_regression_cpp.py`, `python -m osa_sip.regression.cpp_replay`):
- fixtures: 80 seeded random fits (NaN / string / missing features, partial fills, re-entries, open positions,
  every entry type, broker errors, torn lines, empty and missing folders) byte for byte;
- the real inputs (a read-only copy): both models byte for byte, reports equal;
- the real fits kept in `var/osa_regression/*/history`, replayed on their inputs rebuilt as of each fit: 11/04
  365 (165 sip, 200 sip_trader), C++ = Python 365 / 365; 11/05 after the rebase on main 80754e3, 368 (168, 200),
  C++ = Python 368 / 368; C++ = the real fit on 130 / 168 and 183 / 200, exactly the
  fits where Python = the real fit too. The others are input rebuild limits, not the port: learning records
  rewritten later (10/30-11/02) and the 11/04 sessions still open at fit time.

Known gaps (inputs no real file has; the C++ fit refuses or differs only there): Python `str()` of a dict or list
value (a ledger `message` that is not a string), ints beyond 64 bits, `fromisoformat` forms without colons
(`T0931`), a learning or session file that is not valid UTF-8, `str.upper()` of non-ASCII tickers.

## Install (shadow on, switch python) and rollback

Nothing restarts: the regression managers start `osa_sip_regression.sh fit` for every fit, and the shadow runs
only once `cpp/bin/osa_regression_fit` exists, so pulling before building is safe.

    # workstation, after the owner's OK (the git server's master has the merge of the branch)
    ~/git/osa_public/automate/osa_update.sh update --remote server --crontab ~/git/osa_public/automate/osa_models_prod2.crontab
    cd ~/git/osa_public/cpp && cmake -S . -B build && cmake --build build --target osa_regression_fit
    ~/git/osa_public/automate/osa_sip_regression_cpp.sh switch --model sip          # must print: python (default)
    ~/git/osa_public/automate/osa_sip_regression_cpp.sh switch --model sip_trader   # must print: python (default)
    ~/git/osa_public/automate/osa_sip_regression_manager.sh --model sip run         # one fit now (and sip_trader)
    ~/git/osa_public/automate/osa_sip_regression_cpp.sh status                       # result: match, parity.jsonl 1 of 1
    # backup: the same pull, then rsync cpp/bin from the workstation (never build there; without the binary its shadow simply stays off)

Rollback, fastest first: `osa_sip_regression_cpp.sh park` (the shadow stops at the next fit; the Python fit was never
affected); `rm ~/git/osa_public/cpp/bin/osa_regression_fit` (same effect); or revert the merge on main and
`osa_update.sh update` (the wrapper's Python path is today's command). The live corrections stay Python's throughout.

## Tests

    cd python/osa_sip
    env -u WAYLAND_DISPLAY DISPLAY=:2 XAUTHORITY=... python3 -m unittest tests.test_regression_cpp
    python3 -m osa_sip.regression.cpp_replay --data ~/osa_data --scratch /some/scratch   # every real fit

Skipped when the binary is not built; the real data tests skip without `~/osa_data` and only read it
(copies go to a temporary folder; the replay refuses a scratch folder inside the data folder).
