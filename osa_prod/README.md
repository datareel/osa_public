# osa_prod: the C++ engine

The C++17 engine of OSA (the programs `osa`, `osa_services`, `osa_market` and the windows), copied from the
production repository and cleaned for this public tree, as oca_public and ooa_public keep theirs under `oca_prod/`
and `ooa_prod/`. The Python twin of the same models is in `python/osa/` at the repository root.

| Path | What it is |
|---|---|
| `cpp/` | the sources (`src/`), the tests (`tests/`), the prompts (`prompts/`) and the vendored libraries (`3plibs/`: DataReel 7.5.2, LGPL v3, and the header-only libraries) |
| `automate/` | the engine's scripts: the build, the news feed, maintenance, the replay archive, the site upload (a dry run by default) |
| `COPY_REVISION` | the production commit this copy was taken from |

`etc/`, `cores/`, `docs/` and `tests/fixtures/` stay at the repository root and are shared with the Python twin: the
engine finds them through the repository root (`osa_prod/..`), set at configure time.

## Build and test

From inside `osa_prod/`:

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 10 cmake --build cpp/build -j4
    ctest --test-dir cpp/build -j6          # the C++ tests, the shell tests and the golden runs against tests/fixtures

The programs land in `cpp/bin/`; `cpp/build/` and `cpp/bin/` are git-ignored. `automate/osa_build.sh` does the
same build (no tests) for the job manager; put `osa_prod/cpp/bin` on `PATH` for the jobs in `etc/jobs.json`, which
run from the repository root.

This copy is not edited by hand: a change to the engine goes to the production source first and comes over with
`tools/sync/prod_diff.py` (see `docs/developer_workflow.md`). The license is GPL-3.0-or-later with the additional
terms in the repository's `NOTICE`; source only, no binaries are published.
