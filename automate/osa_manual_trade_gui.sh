#!/bin/bash
#
# OSA manual trades - enter a trade with your own parameters and have the SIP trader place and manage it.
#
#   osa_manual_trade_gui.sh [--mode paper|dry_run|live]       open the manual trade window
#   osa_manual_trade_gui.sh list [--mode paper] [--all]       the tickets and what they have done
#   osa_manual_trade_gui.sh show ID [--mode paper]            one ticket and its manual ledger lines
#   osa_manual_trade_gui.sh cancel ID [--mode paper]          cancel a ticket (the next trader run does it)
#
# Buy (scale in: a ladder of limit buys, an optional stop and a ladder of sell targets) or sell shares
# already held (scale out). Manual trades do not count toward the trader's limits (orders, positions,
# exposure, AGBRF caps, capital floor) and are never flattened at the end of the day; a buy warns when
# it would leave the settled cash under the capital reserve. The window writes the ticket to
# $OSAdata/trading/webull/<mode>/manual/tickets and runs `osa_trader.sh manual` to place it at once;
# every trader cycle (cron) keeps working it.
#
# Webull credentials come from ~/.config/osa/webull.env (as for osa_trader.sh): the window reads the
# account (cash, positions) through `osa_sip_trader.py manual-status`, which is read-only.
# Needs Tk (dnf install python3-tkinter) for the window; list / show / cancel do not.
# Optional: OSA_TRADER_PYTHON (default python3).
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
# The SIP core (--core NAME / OSA_CORE): a dev core's tickets are in its own root, $OSA_DEV_DATA/cores/<name>
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64

# The data flags (osa_data_flags.sh): on the production core the window and cancel write the main root's trading/
# folder (tickets, and the trader run they start), so they need flags/writers/trading to let this repo (else exit 0,
# logged); list / show / tickets / history / check only read. The production Webull keys load only when that flag names this repo.
source ${OSA_PUBLIC_REPO}/automate/osa_data_flags.sh
_GUI_RO=0
for _a in "$@"; do
    case "${_a}" in
        list|show|tickets|history|check) _GUI_RO=1; break ;;
        gui|cancel|submit) break ;;
    esac
done
osa_dev_trading_gate osa_manual_trade_gui ${_GUI_RO} || exit 0
unset _a _GUI_RO

if [ "${OSA_DEV_WEBULL_KEYS}" != "1" ]; then
    unset WEBULL_PAPER_APP_KEY WEBULL_PAPER_APP_SECRET WEBULL_PAPER_ACCOUNT_ID WEBULL_LIVE_APP_KEY WEBULL_LIVE_APP_SECRET \
          WEBULL_LIVE_ACCOUNT_ID
else
    # The Webull keys from the encrypted secrets database (automate/osa_keys.sh; no plain-text file)
    source ${OSA_PUBLIC_REPO}/automate/osa_keys.sh webull
    source ${OSA_PUBLIC_REPO}/automate/osa_trader_switches.sh     # OSA_WEBULL_LIVE (not a secret)
fi

exec ${OSA_TRADER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_manual_trade.py "$@"
