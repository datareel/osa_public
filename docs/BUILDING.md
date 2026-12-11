# Building OSA from source

OSA (Open Stock Analysis) is released as **source code only**, under the GNU GPL v3 or later with the additional
terms in NOTICE: no binaries, wheels, RPMs or installers are published. Everyone builds their own from a source
release (or a checkout) as below.

This repository holds two things, built separately:

| Tree | What | Build |
|---|---|---|
| top level (`python/`, `cpp/`, `automate/`) | the Python development version (the dev twins) plus the few C++ programs it needs for the DataReel object databases and the bar store | Python packages (section 3), `cpp/` (section 2a) |
| `osa_prod/` | the C++17 production source (a cleaned copy of the production tree; do not edit it here) | `osa_prod/cpp/` (section 2b) and `osa_prod/docs/BUILDING.md` |

DataReel 7.5.2 is vendored in both trees (`cpp/3plibs/datareel`, `osa_prod/cpp/3plibs/datareel`; `VENDORED.txt` names
the release tag). Files and nodes of DataReel 7.5, 7.5.1 and 7.5.2 work together.

## 1. Packages

RHEL 9 / 10 names; other Linux distributions have the same libraries under their own names.

| Need | Packages |
|---|---|
| Toolchain | `gcc-c++` (C++17), `cmake` 3.16 or later, `make`, `pkgconf-pkg-config`, `git` |
| Libraries (osa_prod build) | `libcurl-devel`, `pcre2-devel`, `expat-devel`, `openssl-devel`, `zlib-devel`, `cairo-devel`, `pango-devel` |
| Run time | `bash`, `python3` (3.12 for the DataReel Python package), `curl`, `flock` |
| Optional | a static wxWidgets 3.3 build for the production C++ windows (`-DOSA_WX_CONFIG=.../wx-config`; without it they are skipped); Tk (`python3-tkinter`) for the Python windows; EPDB (`epdb_auth_tool`, `fcrypt`) for encrypted keys (docs/automation/osa_keys.md) |

Vendored (nothing to install): DataReel 7.5.2 (LGPL v3 or later), SQLite, nlohmann/json; see THIRD_PARTY_NOTICES.txt.

## 2a. The development C++ programs (top level)

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 19 cmake --build cpp/build -j4

The programs go to `cpp/bin/` (not tracked): osa_ingest, osa_learn_ingest, osa_pattern_ingest, osa_learn_db,
osa_news_db, osa_news_learn_db, osa_market, osa_forecast_db and the three legacy readers (cpp/README.md).

## 2b. The production C++ programs (`osa_prod/`)

    cmake -S osa_prod/cpp -B osa_prod/cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 19 cmake --build osa_prod/cpp/build -j4
    osa_prod/cpp/bin/osa_selftest

Settings (`OSA_HARDEN`, `OSA_BIN_DIR`, `OSA_WX_CONFIG`) and the tests: `osa_prod/docs/BUILDING.md`. The parity tests
of the top level find this build through `$OSA_PROD_REPO/cpp/bin` (python/osa_sip/osa_sip/prod_bin.py) and skip when
it is not built.

## 3. Python packages

Python 3.12 is the tested version. Use a virtual environment:

    python3.12 -m venv ~/venv/osa && . ~/venv/osa/bin/activate
    pip install -r python/osa_sip/requirements.txt -r python/osa_tam/requirements.txt -r python/osa_fam/requirements.txt
    pip install -r python/osa_sip/requirements-trading.txt     # only for Webull paper trading (the Webull SDK)

| File | Packages |
|---|---|
| python/osa_sip/requirements.txt | yfinance, pandas, numpy, finvizfinance |
| python/osa_tam/requirements.txt | yfinance, pandas, numpy, matplotlib |
| python/osa_fam/requirements.txt | yfinance, pandas, numpy |
| python/osa_sip/requirements-trading.txt | webull-openapi-python-sdk 3.x (it pins an older `cryptography`; keep it in its own environment) |

The packages run from the source tree (`cd python/<package>`, or the `automate/*.sh` wrappers); nothing is installed
as an OSA wheel.

**DataReel for Python.** `python/osa_oodb` (reading the object databases) and the standard-key tests need the
`datareel` package, DataReel 7.5.2 for CPython 3.12. Build its wheel from the DataReel source, tag `7.5.2`
(DataReel's `python/docs/building.md`):

    python3.12 -m pip wheel python/ --no-build-isolation --no-deps -w dist/          # in the DataReel source tree
    python3.12 -m pip install --no-index dist/datareel-7.5.2-cp312-cp312-linux_x86_64.whl

Without it, `osa_oodb.open_db` raises `NoDatareel` with this hint.

## 4. Tests

Run them at low priority (`nice -n 19`); they use scratch folders and never need a key or the network.

    cd python/osa_sip && python3 -m unittest discover -s tests       # the same in osa_tam, osa_fam, osa_hold, osa_news, osa_macro, osa_oodb
    automate/tests/run_osa_<area>_tests.sh                           # the wrappers and dev twins, one script per area
    python3 cpp/osa_ingest/test_osa_ingest.py                        # the C++ programs' own tests (also osa_learn_db, osa_news_db)

## 5. Next

Setting up the data folders, keys and schedule: docs/osa_setup.md. The learned files (models, priors, regressions,
cones): docs/ml_files.md.
