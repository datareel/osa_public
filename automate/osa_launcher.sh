#!/bin/bash
#
# OSA launcher (Python Tk): one window to pick and start osa_public's Python apps (the journal, picks, settings
# and manual trade windows, and any app added later). The C++ windows have their own C++ launcher in osa_prod
# (automate/osa_launcher.sh there; moved 11/23/2026). The apps are in ~/.config/osa/osa_launcher.ini,
# written from automate/osa_launcher.example.ini on the first run; add one with the window's Add button
# or by editing the file. The GNOME menu entry (osa_desktop_files.sh --install) is under Other.
#
#   osa_launcher.sh [--config FILE]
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
exec ${OSA_LAUNCHER_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_launcher.py "$@"
