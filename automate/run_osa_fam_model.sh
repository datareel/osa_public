#!/bin/bash
#
# OSA FAM (Fundamental Analysis Model) runner - the cron entry point, named to match
# run_osa_tam_model.sh and run_osa_sip_model.sh. It execs the worker osa_fam_long_holds.sh (the long
# holds top 10 and every watch list's long hold plans, the company reports of the stocks they show,
# the update time and the upload) and passes any options through, for example --follow.
#
# Schedule (osa_prod's, US Eastern, weekdays that are trading days): a full run at 21:30; --follow at :50 10-15 and
# 16:20 (13:20 on an early close day, and no follow run at or after the early close). The TAM / FAM manager runs
# it (automate/osa_hold_manager.sh --model fam ensure from cron); docs/automation/osa_hold_manager.md has the
# cron lines that are the fallback. --core NAME runs a dev core (automate/osa_hold_core.sh; see
# osa_fam_long_holds.sh).
#
# The per-company fundamentals reports alone: python/osa_fam/osa_fam_analyzer.py (or the older
# osa_fam_watchlists.sh for every watch list ticker). The original swing trade analysis is the command
# line tool python/osa_fam/osa_fam_swing_trade.py.
#
# Exit codes come from osa_fam_long_holds.sh: 0 done, 1 error, 2 done but some stocks failed, 3 another
# run active, 64 bad options.
#
# NOTICE: Output is a rules based estimate from public market and company data. Not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
# this script's own checkout (osa_public), as osa_prod's OSA_REPO; OSA_PUBLIC_REPO is what set_vars.sh reads
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=${OSA_REPO}
fi

# the data flags (osa_data_flags.sh, design rule 11/18): who writes screeners fam (a dev core writes only its own
# root)
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
case " $* " in
    *" --core "*) ;;
    *) osa_data_gate run_osa_fam_model write screeners fam || exit 0 ;;
esac
exec ${OSA_PUBLIC_REPO}/automate/osa_fam_long_holds.sh "$@"
