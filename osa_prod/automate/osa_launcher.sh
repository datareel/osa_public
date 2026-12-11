#!/bin/bash
#
# osa_launcher.sh - osa_prod's app launcher (cpp/bin/osa_launcher, C++): one window of tiles that starts every C++
# OSA window (the monitor and trade windows) from a plain text config, ~/.config/osa/osa_prod_launcher.cfg, written
# from automate/osa_launcher.example.cfg on the first run (the format is in cpp/osa_launcher/launcher_config.h).
# osa_public keeps its own Python launcher (osa_public automate/osa_launcher.sh) for the Python Tk windows.
#
#   osa_launcher.sh [--config=FILE]          the window
#   osa_launcher.sh --list | --check         the apps and whether each can start (no display needed)
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then export TZ="America/New_York"; fi
if [ -z "${OSA_REPO}" ]; then export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null 2>&1
export OSA_DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
BIN=${OSA_REPO}/cpp/bin/osa_launcher
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cpp: cmake with a static wxWidgets; see cpp/osa_launcher/README.md)" >&2
    exit 1
fi
exec "${BIN}" "$@"
