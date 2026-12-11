#!/bin/bash
# osa_core.sh: the SIP cores on osa_prod (cpp/bin/osa_core, cpp/osa_cores/cores.h). Every core runs on the C++
# managers and trader; a core that is not production is a production candidate.
#   automate/osa_core.sh list | devcores | show [NAME] [--json] | env [--core NAME] | webinfo [--core NAME]
#   automate/osa_core.sh keygate CORE | gate live|paper | paper-files [--include-off]
#   automate/osa_core.sh init NAME [--owner U] [--run-mode virtual|paper|replay] [--data-mode shadow|independent] [--preset P]
#   automate/osa_core.sh preset NAME --preset P [--apply]          (dry run without --apply)
#   automate/osa_core.sh promote NAME [--dry-run] [--force] [--note TEXT]
#   eval "$(automate/osa_core.sh env --core NAME)"                 select a core in this shell
# OSA_DATA / OSAdata name the main data root (default ~/osa_data). Dry run first: promote --dry-run, preset without --apply.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/.." && pwd)
BIN=${OSA_CORE_BIN:-${REPO}/cpp/bin/osa_core}
[ -x "${BIN}" ] || { echo "ERROR: no ${BIN}: build it (cmake --build cpp/build --target osa_core)" >&2; exit 2; }
export TZ=${TZ:-America/New_York}
exec "${BIN}" "$@"
