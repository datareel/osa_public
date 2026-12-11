#!/bin/bash
#
# osa_sip_trader_manager.sh - the old name of automate/osa_trader_manager.sh (renamed 11/21 to PROD's name). Kept so
# hand-written commands and crontab lines (the 'ensure' process check) keep working: it runs osa_trader_manager.sh
# with the same arguments. Use osa_trader_manager.sh in new lines.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

echo "NOTE - osa_sip_trader_manager.sh is now osa_trader_manager.sh (this old name still works)" >&2
exec "$(dirname "${BASH_SOURCE[0]}")/osa_trader_manager.sh" "$@"
