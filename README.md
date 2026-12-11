# osa_public

Open Stock Analysis (OSA) development: the Python (and C++ twin) code where OSA features are written and proven
before they move to osa_prod. Nothing runs in production from here. docs/README.md is the documentation index.

## Files

| File | What it is for |
|---|---|
| AGENTS.md | instructions for AI agents working in this repo (to be written) |
| CLAUDE.md | instructions for Claude Code sessions in this repo (to be written) |
| COPYING.LESSER | the GNU LGPL v3 text: the license of the vendored DataReel library (cpp/3plibs/datareel) |
| LICENSE | the GNU General Public License v3 text: OSA is GPL-3.0-or-later (with the additional terms in NOTICE) |
| NOTICE | the copyright, the GPL v3 or later grant and its section 7 additional terms: not financial advice, keep the notices, mark modified versions, use of the project names |
| THIRD_PARTY_NOTICES.txt | the third-party components: vendored in this tree (cpp/3plibs) or installed by the user, with versions and licenses |
| version.txt | the osa_public version |

## Directories

| Directory | What it is for |
|---|---|
| automate/ | the scripts cron and the operator run in development |
| bash/ | shell environment and post-analysis scripts |
| bin/ | reserved (README only) |
| cpp/ | the C++ twins, their build and the vendored libraries (cpp/3plibs) |
| data/ | reference data and HTML templates |
| docs/ | the documentation (docs/README.md) |
| licenses/ | the license texts of the vendored third-party code |
| osa_prod/ | the PROD staging copy of osa_prod (automate/osa_prod_staging_sync.sh), with osa_prod's own notices |
| python/ | the Python packages (SIP, TAM, FAM, news, agents and the rest) |

## Build

OSA is released as source code only; build it yourself: docs/BUILDING.md (DataReel 7.5.2 is vendored), then
docs/osa_setup.md. The learned model files: docs/ml_files.md. Releases: docs/RELEASING.md.

## License

OSA is free software under the GNU General Public License version 3 or (at your option) any later version, with the
additional terms in NOTICE (not financial advice, notice preservation, modified versions, use of the project names). The vendored
DataReel library is LGPL v3 or later (COPYING.LESSER). Third-party components: THIRD_PARTY_NOTICES.txt and licenses/.
Only the source code in the official ocacore source distribution is open source under the GPL: this osa_public
repository, including its `osa_prod/` folder (the cleaned copy of the OSA production source), at a published release.
Provider data, model core rules and settings, derived algorithmic code that is not in the distribution, database
content, reports and keys are not part of it and stay private to DataReel Software Development; the data, rules and
trading methods any other user or entity creates with the code stay private to them (see "Scope of this license" in
[NOTICE](NOTICE)).
OSA is released as source code only; no binaries are distributed.
Each source file carries `SPDX-License-Identifier: GPL-3.0-or-later`; the Tk windows show NOTICE under
Help > About / Legal Notices.
