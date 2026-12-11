# osa_selftest

Checks that the vendored DataReel 7.5 works on this node, before any osa_prod program runs on it: a database record
written and read back, 1,000 B-tree keys inserted, found and walked in order, and 500 vectors in a vector index where
`Exact()` finds each stored vector first and `Search()` agrees with it.

| | |
|---|---|
| Status | production (a check) |
| Language | C++ |
| Builds | `osa_selftest` -> cpp/bin/osa_selftest |
| Runs from | by hand, after every build on a node |
| Writes | a scratch folder under `$TMPDIR` or `/tmp` (removed), or the folder given as its argument |

## Files

| File | What it is for |
|---|---|
| osa_selftest.cpp | the checks; one line per check, exit 0 when all pass |

## Build and test

    cmake --build cpp/build --target osa_selftest && cpp/bin/osa_selftest
