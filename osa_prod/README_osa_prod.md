# osa_prod

OSA production: the finished, tested C++ programs the OSA trading models run from (personal, 2026-11-16). Development
happens in Python in osa_public (easier to program, nothing to compile); a part comes here only once it is finished,
ported to C++ (faster run times and file I/O) and proven against the Python. See docs/DEVELOPMENT_MODEL.md. Python is used only where an
API exists only in Python (the Webull SDK). Every database is a DataReel 7.4 object database with B-tree and vector
indexes. `osa_data` stays the one data store for production and development.

| | |
|---|---|
| Status | production: the SIP run, managers, trader, regressions, news, TAM / FAM, forecast cone and every core (production and candidates) run from here |
| Language | C++ (Python only behind an API bridge) |
| Builds | `cmake -S cpp -B cpp/build && cmake --build cpp/build -j4` -> `cpp/bin/` |
| Runs from | cron and the C++ process managers (automate/*.sh) |
| Reads / Writes | `~/osa_data` (and `~/osa_data_archive`) |
| Remote | `git-server` = `git@git-server:datareel/osa_prod`, branch `master` (GitHub is only a backup, updated by hand) |
| Plan | claude_code_docs `OSA_PROD_INVENTORY_20261116.md` (what moves, what is built, the database redesign) |

## Files

| File | What it is for |
|---|---|
| .gitignore | build output, binaries in cpp/bin, Python caches, SDK token files |
| .readme_skip | vendored trees that `automate/readme_check.sh` does not look inside |
| AGENTS.md | instructions for AI agents working in this repo (to be written) |
| CLAUDE.md | instructions for Claude Code sessions in this repo (to be written) |
| LICENSE | the license |
| NOTICE | the notice |
| version.txt | the osa_prod version |

## Directories

| Directory | What it is for |
|---|---|
| automate/ | the scripts cron and the operator run (each with its README row) |
| bash/ | shell environment scripts |
| bin/ | reserved by the initial setup (empty) |
| cpp/ | the C++ programs, their build, and the vendored libraries |
| data/ | reviewed reference data the programs read (the ETF leverage overrides) |
| docs/ | documents that are not one directory's README: DEVELOPMENT_MODEL.md (the Python / C++ split), the README format |
| python/ | the API bridges (Python only where the API needs it) |

## Build and test

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    cmake --build cpp/build -j4
    cpp/bin/osa_selftest
    automate/readme_check.sh
