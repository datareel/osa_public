# osa_prod

<img src="cpp/osamon/icons/osa_icon.svg" width="96" height="96" alt="OSA">

OSA production: the finished, tested C++ programs the OSA trading models run from (the owner, 2026-11-16). Development
happens in Python in osa_public (easier to program, nothing to compile); a part comes here only once it is finished,
ported to C++ (faster run times and file I/O) and proven against the Python. See docs/DEVELOPMENT_MODEL.md. Python is used only where an
API exists only in Python (the Webull SDK). Every database is a DataReel 7.5 object database with B-tree and vector
indexes. `osa_data` stays the one data store for production and development.

| | |
|---|---|
| Status | production: the SIP run, managers, trader, regressions, news, TAM / FAM, forecast cone and every core (production and candidates) run from here |
| Language | C++ (Python only behind an API bridge) |
| Builds | `cmake -S cpp -B cpp/build && cmake --build cpp/build -j4` -> `cpp/bin/` |
| Runs from | cron and the C++ process managers (automate/*.sh) |
| Reads / Writes | `~/osa_data` (and `~/osa_data_archive`) |
| Remote | `git-server` = `git@git-server:datareel/osa_prod` (ssh alias git-server = the production git server, a cloud host today), branch `master` (GitHub is only a backup, updated by hand) |
| Plan | claude_code_docs `OSA_PROD_INVENTORY_20261116.md` (what moves, what is built, the database redesign) |
| System packages | DRCM, DRLB and EPDB/fcrypt are installed and updated by RPM only (personal 11/28/2026): `/usr/sbin/drcm_server`, `/usr/sbin/drlb_server` (the replication mux), `/usr/bin/epdb_auth_tool`, `/usr/bin/fdecrypt`, `/usr/bin/fcrypt`. Hand-built copies (`~/drlb_repl_mux/bin`, `~/.config/drsecrets/bin`, `~/apps/epdb_*`, `/usr/sbin/drcm_server.1.4x`) are rollback only. drsecrets.conf names the `/usr/bin` tools |


## Files

| File | What it is for |
| .gitignore | build output, binaries in cpp/bin, Python caches, SDK token files |
| .readme_skip | vendored trees that `automate/readme_check.sh` does not look inside |
|---|---|
| AGENTS.md | instructions for AI agents working in this repo (to be written) |
| CLAUDE.md | instructions for Claude Code sessions in this repo (to be written) |
| COPYING.LESSER | the GNU LGPL v3 text: the license of the vendored DataReel library (cpp/3plibs/datareel), statically linked |
| LICENSE | the GNU General Public License v3 text: OSA is GPL-3.0-or-later (with the additional terms in NOTICE) |
| NOTICE | the copyright, the GPL v3 or later grant and its section 7 additional terms: not financial advice, keep the notices, mark modified versions, use of the project names |
| THIRD_PARTY_NOTICES.txt | the third-party components: vendored in this tree (cpp/3plibs) or installed by the user, with versions and licenses |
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
| licenses/ | the license texts of the vendored third-party code |
| python/ | the API bridges (Python only where the API needs it) |
| site/ | PRIVATE: osa_prod's own code, examples and docs; never copied into the public repo or its osa_prod/ copy (it has its own README.md) |

## License

OSA is free software under the GNU General Public License version 3 or (at your option) any later version, with the
additional terms in NOTICE (not financial advice, notice preservation, modified versions, use of the project names). The vendored
DataReel library is LGPL v3 or later (COPYING.LESSER). Third-party components: THIRD_PARTY_NOTICES.txt and licenses/.
Only the source code in the official ocacore source distribution is open source under the GPL. Provider data, model
core rules and settings, derived algorithmic code that is not in the distribution, database content, reports and
keys are not part of it and stay private to DataReel Software Development; the data, rules and trading methods any
other user or entity creates with the code stay private to them (see "Scope of this license" in [NOTICE](NOTICE)).
OSA is released as source code only; no binaries are distributed.
Each source file carries `SPDX-License-Identifier: GPL-3.0-or-later`; the C++ windows show NOTICE under
Help > About / Legal Notices.

## Build and test

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    cmake --build cpp/build -j4
    cpp/bin/osa_selftest
    automate/readme_check.sh
