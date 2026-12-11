# Building osa_prod from source

How to build the OSA production programs from this source tree, with the vendored DataReel library. OSA is released
as **source code only** (GPL-3.0-or-later with the terms in NOTICE): no binaries, wheels, RPMs or installers are
published, so every install builds its own.

| | |
|---|---|
| DataReel | 7.5.2, vendored in `cpp/3plibs/datareel` (`VENDORED.txt` names the tag and commit). Until branch `release-gate-20261210-datareel752` is merged, master vendors 7.5.1; 7.5.2 is a build fix for MSVC only, files and nodes of 7.5, 7.5.1 and 7.5.2 work together |
| Language | C++17 (`cpp/CMakeLists.txt`), Python 3 only for the API bridges in `python/` |
| Output | `cpp/bin/` (built on each node, never committed) |

## 1. Packages

RHEL 9 / 10 package names (any Linux with the same libraries works; `automate/setup/osa_setup.sh check` lists what
is missing):

| Need | Packages |
|---|---|
| Toolchain | `gcc-c++` (C++17), `cmake` (3.16 or later), `make`, `pkgconf-pkg-config`, `git` |
| Libraries the build requires (`find_package` / `pkg_check_modules` in cpp/CMakeLists.txt) | `libcurl-devel`, `pcre2-devel`, `expat-devel`, `openssl-devel` (libcrypto), `zlib-devel`, `cairo-devel`, `pango-devel` (pangocairo) |
| Run time tools | `bash`, `python3`, `curl`, `flock` (util-linux) |
| Optional: the C++ windows (osamon, the journal, picks, settings, launcher, monitors) | a **static wxWidgets 3.3** build of your own: `-DOSA_WX_CONFIG=/path/to/wx-config`. Without one, CMake prints `OSA C++ windows skipped` and builds everything else (a server node needs no windows) |
| Optional: key handling | EPDB (`epdb_auth_tool`, `fcrypt`, `fdecrypt`), a separate GPL program, called and not linked (docs/keys.md) |

Vendored, nothing to install: DataReel 7.5.2 (LGPL v3 or later), SQLite 3.54.1, nlohmann/json 3.11.3
(`cpp/3plibs/`, THIRD_PARTY_NOTICES.txt).

## 2. Build

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 10 cmake --build cpp/build -j4
    cpp/bin/osa_selftest                       # DataReel works on this node: a record, a B-tree, a vector index

CMake settings (cpp/CMakeLists.txt):

| Setting | Default | What |
|---|---|---|
| `CMAKE_BUILD_TYPE` | Release | |
| `OSA_HARDEN` | ON | stack protector, FORTIFY_SOURCE, stack clash protection, CET, PIE, full RELRO, unused sections dropped, stripped Release binaries; no floating point result changes |
| `OSA_BIN_DIR` | `cpp/bin` | where the programs go; `automate/osa_update.sh` builds into a staging folder and moves each changed binary in |
| `OSA_WX_CONFIG` | empty (then a static wxWidgets under `~/3plibs/wxWidgets-3.3.4_epdb_rhel<N>`) | the static wxWidgets `wx-config` for the windows |

The build always uses `-ffp-contract=off` (no fused multiply-add) so the C++ ports match the Python development
versions bit for bit, and builds DataReel with its 64-bit database engine and native types
(`DATAREEL_64BIT_DATABASE=ON`, `DATAREEL_NATIVE_TYPES=ON`), the layout every OSA database is created with.

One target only: `cmake --build cpp/build -j4 --target osa_trader osa_keystore`.

**Never write over a running binary.** On a node that runs OSA, build into a staging folder
(`-DOSA_BIN_DIR=...`) or use `automate/osa_update.sh update` (stop, pull, build in `$STATE/build`, `cp X.new` + `mv`
each changed binary into `cpp/bin`, restart).

## 3. Python bridges

The `python/` folder holds only the bridges for APIs that have no C++ client (README.md there). Python 3.9 or later
with, from pip (versions on the build machine are in THIRD_PARTY_NOTICES.txt):

    python3 -m pip install --user yfinance pandas numpy matplotlib     # osa_yahoo bridge, cone charts
    python3 -m pip install --user 'webull-openapi-python-sdk>=3.0.4,<4' # only for the Webull watchlist / today list

The DataReel Python package (`import datareel`) is needed only by the standard-key test scripts
(`automate/tests/run_osa_std_key_*_tests.sh`) that read OSA's databases from Python. It is the DataReel 7.5.2 wheel
for CPython 3.12, built from the DataReel source tag `7.5.2` (DataReel `python/docs/building.md`):

    python3.12 -m pip wheel python/ --no-build-isolation --no-deps -w dist/     # in the DataReel source tree
    python3.12 -m pip install --user --no-index dist/datareel-7.5.2-cp312-cp312-linux_x86_64.whl

## 4. Test

Run every build and test at low priority on a node that is trading (`nice -n 19 ionice -c3`, at most `-j4`).

    cpp/bin/osa_selftest
    automate/tests/run_osa_<area>_tests.sh            # one script per area, each on scratch data (automate/tests/README.md)
    python3 cpp/<program>/test_<program>.py           # the C++ programs' own tests (osa_ingest, osa_learn_db, osa_news_db, ...)
    automate/readme_check.sh                          # every directory's README.md table

The tests never touch `~/osa_data`; the ones that read production data take a scratch copy or skip.

## 5. Installing on more than one node

Build on one node only and copy `cpp/bin` to the others (`rsync`, then compare `sha256sum`), so every node runs
byte-identical programs; the source checkout on every node stays at the same commit. See docs/SETUP.md.

## 6. RPM

There is **no OSA RPM**: no spec file is in this tree, and no OSA package or binary is published (source code
only). An install is a source checkout built as above, with the system libraries from the distribution's own
packages (section 1). The separate DataReel tools OSA calls are their own projects with their own packages, built
from their own source:

| Tool | Package | OSA uses |
|---|---|---|
| EPDB | `encrypted-password-database` (its source has `gui/linux/rpm/encrypted-password-database.spec`) | `epdb_auth_tool`, `fcrypt`, `fdecrypt`: the secrets database and the key store |
| DRCM | `drcm_server` | the cluster manager of a two-node install (optional) |
| DRLB | `drlb_server` | the replication mux of a two-node install (optional) |

