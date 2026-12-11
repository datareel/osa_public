#!/bin/bash
#
# osa_sip_trader.sh - the old name of automate/osa_trader.sh (renamed 11/21 to PROD's name). Kept so hand-written
# commands and crontab lines keep working: it runs osa_trader.sh with the same arguments. Use osa_trader.sh in new lines.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

echo "NOTE - osa_sip_trader.sh is now osa_trader.sh (this old name still works)" >&2
exec "$(dirname "${BASH_SOURCE[0]}")/osa_trader.sh" "$@"
