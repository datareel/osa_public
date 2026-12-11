#!/bin/bash
#
# osa_alert_pass.sh - msmtp's passwordeval for the alert mail (OSA's and OCA's: ~/.msmtprc account "osa"), restored in
# osa_prod 11/23 (it had lived only in the retired open_stock checkout, so msmtp exited 78). Prints the Gmail app
# password of the EPDB record "alerts/gmail" (field 3, Password) to stdout, for msmtp only. Spaces are removed (Google shows the app password in groups of 4). Nothing else is
# printed; errors go to stderr. A copy of oca_prod's oca_alert_pass.sh.
# drsecrets.sh is not changed: the "alerts" group lives only in this script's private drsecrets folder
# (~/.config/osa/alert_drsecrets: a drsecrets.map with that one line and a drsecrets.conf that reads the real
# ~/.drsecrets/drsecrets.conf), so no trading job can load it. A `drsecrets.sh lock` (~/.drsecrets/locked) is honored.
# ~/.msmtprc:   passwordeval <osa_prod>/automate/osa_alert_pass.sh
# Exit codes: 0 ok, 1 not found / database error, 3 locked.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

OSA_REPO=${OSA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
REAL=${HOME}/.drsecrets
if [ -f "${REAL}/locked" ]; then
    echo "osa_alert_pass: the secrets database is locked (drsecrets.sh lock)" >&2
    exit 3
fi
PRIV=${HOME}/.config/osa/alert_drsecrets
(umask 077; mkdir -p "${PRIV}") || exit 1
echo 'alerts OSA_ALERT_GMAIL_APP_PASSWORD 3 alerts/gmail' > "${PRIV}/drsecrets.map"
{
    echo "# written by osa_alert_pass.sh: the real settings, the alerts map in this folder"
    echo "[ -f ${REAL}/drsecrets.conf ] && source ${REAL}/drsecrets.conf"
    echo "DRSECRETS_DB=${REAL}/drtrade_secrets.ehd"
} > "${PRIV}/drsecrets.conf"
export DRSECRETS_DIR=${PRIV}
source "${OSA_REPO}/automate/drsecrets.sh" alerts > /dev/null || {
    echo "osa_alert_pass: EPDB record alerts/gmail not loaded" >&2
    exit 1
}
if [ -z "${OSA_ALERT_GMAIL_APP_PASSWORD}" ]; then
    echo "osa_alert_pass: EPDB record alerts/gmail has no Password" >&2
    exit 1
fi
printf '%s\n' "${OSA_ALERT_GMAIL_APP_PASSWORD// /}"
