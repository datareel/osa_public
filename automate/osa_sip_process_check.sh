#!/bin/bash
#
# OSA SIP process checker - did today's (or any day's) SIP processing run the way the schedule says?
# Checks, organized by date and time:
#   manager   the SIP process manager and its supervisor are up (not hung, not paused), its log has
#             no crashes, hangs or errors
#   schedule  the 9:30:00 open, 16:00:00 close and 20:00 after-hours close runs started on time; the
#             pre-open / pre-close runs finished just before 9:29:30 / 15:59:30; every cadence window
#             (manager config) was served; no two runs overlapped; nothing held the lock at an anchor
#   runs      each run's result (ok / failed / stopped / lock busy) and run time against its estimate
#   run log   each run's log: the Finviz Elite token and universe, the gainers screen of the right
#             session (pre-market / intraday / after-hours), the stocks analyzed against the run's
#             profile options (--candidates, --daytrade-gainers), tracebacks, errors, rate limits,
#             the website upload
#   cron      the crontab (manager ensure lines in, no old SIP run lines left), osa_sip_validate.sh at
#             5:32, the quote poller and the SIP trader's 15:55 flatten
#   archive   each good run's archived report set, the keep-runs pruning into archive/history, the
#             website update stamp, osa_archive.sh at 20:30 (archive + log purge), disk space
#   logs      osa_log_rotate.sh rotate (01:10) and purge (01:40), rotating log sizes, per-run logs
#             or log archive day folders older than OSA_LOG_KEEP_DAYS
#
# Each check is PASS (green), FAIL (bold red: the schedule or a requirement was not met), ERROR (red:
# a processing error), WARN (yellow), NO IMPACT (blue: went wrong but was recovered) or INFO (blue).
#
# Output, in ${OSAproc}/admin/osa_process_checking/sip (~/osa_data/proc/admin/...):
#   sip_process_check_<YYYYmmdd>.csv / .txt / .png, sip_process_runs_<YYYYmmdd>.csv and
#   sip_process_check_index.json (the days checked, read by the website's admin page)
#
# USAGE
#   osa_sip_process_check.sh [--date YYYY-MM-DD|today|yesterday] [--days N] [--quiet] [--no-png]
#                            [--color auto|always|never] [--keep-days N] [--crontab FILE] [--upload]
#     --date      the (last) day to check (default today: what is due so far)
#     --days N    check N days ending with --date
#     --quiet     one summary line per day instead of the full report
#     --upload    afterwards upload ~/osa_data/proc/admin to the website (automate/osa_admin_upload.sh)
#
# The PNG needs matplotlib, so the checker runs with OSA_PYTHON (the analyzer's Python) when it is
# set; with the plain system python3 everything but the PNG works (Python 3.6+, RHEL 8, 9, 10).
#
# Example crontab (America/New_York): every hour, and after the night's log rotation re-check
# yesterday as well (its logs are then in logs/archive):
#   CRON_TZ=America/New_York
#   7 4-23 * * *  ~/git/osa_public/automate/osa_sip_process_check.sh --quiet --upload &> ~/osa_data/logs/osa_sip_process_check_cron.log
#   7 2 * * *     ~/git/osa_public/automate/osa_sip_process_check.sh --days 2 --quiet --upload &> ~/osa_data/logs/osa_sip_process_check_cron.log
#
# Exit codes: 0 no FAIL or ERROR (warnings allowed), 1 a FAIL or ERROR was found (or the upload
# failed), 64 bad options.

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

UPLOAD=0
ARGS=()
for arg in "$@"; do
    case "${arg}" in
        --upload) UPLOAD=1 ;;
        -h|--help) sed -n '2,46p' "$0"; exit 0 ;;
        *) ARGS+=("${arg}") ;;
    esac
done

${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_process_check.py "${ARGS[@]}"
RC=$?
[ ${RC} -eq 64 ] && exit 64

if [ ${UPLOAD} -eq 1 ]; then
    ${OSA_PUBLIC_REPO}/automate/osa_admin_upload.sh osa_process_checking/sip || RC=1
fi
exit ${RC}
