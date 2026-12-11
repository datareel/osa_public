#!/bin/bash
#
# Shared upload of the OSA admin data (${OSAproc}/admin, i.e. ~/osa_data/proc/admin) to the website,
# for every admin job (the SIP process checker now; TAM / FAM checkers later). It lands in
# ${OSA_UPLOAD_DEST}/proc/admin on the server, outside the web root: the website shows it only
# on the admin page (/stocks/osa_admin_page/, its own login; docs/website/README.md).
#
# USAGE
#   osa_admin_upload.sh [FOLDER ...]
#     FOLDER   a folder under ${OSAproc}/admin to upload, e.g. osa_process_checking/sip
#              (default: all of ${OSAproc}/admin)
#   e.g. osa_admin_upload.sh osa_process_checking/sip
#
# rsync over ssh with timeouts and retries (automate/osa_upload.sh: OSA_UPLOAD_HOST, OSA_UPLOAD_PORT,
# OSA_UPLOAD_DEST, OSA_UPLOAD_KEY ...). --relative recreates proc/admin/<FOLDER> on the server, so
# the folders need not exist there first. Two uploads at the same time wait for each other (flock).
# OSA_UPLOAD=0 skips the upload (testing).
#
# Exit codes: 0 uploaded (or nothing to do), 1 an upload failed, 64 bad options.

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

ADMIN=${OSAproc}/admin
FOLDERS=()
for arg in "$@"; do
    case "${arg}" in
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        -*) echo "ERROR - unknown option: ${arg} (try --help)" >&2; exit 64 ;;
        *)
            # a plain relative path under proc/admin: no "..", no leading "/"
            if [[ "${arg}" == /* || "/${arg}/" == */../* ]]; then
                echo "ERROR - FOLDER must be a path under ${ADMIN}: ${arg}" >&2
                exit 64
            fi
            FOLDERS+=("${arg%/}")
            ;;
    esac
done
[ ${#FOLDERS[@]} -eq 0 ] && FOLDERS=(".")

if [ "${OSA_UPLOAD:-1}" == "0" ]; then
    echo "OSA_UPLOAD=0: not uploading ${ADMIN}"
    exit 0
fi
if [ ! -d "${ADMIN}" ]; then
    echo "Nothing to upload: no ${ADMIN}"
    exit 0
fi

# One upload at a time (an hourly checker run can meet one started by hand)
if command -v flock > /dev/null 2>&1; then
    mkdir -p "${OSAvar}" 2>/dev/null
    exec 9> "${OSAvar}/osa_admin_upload.lock"
    flock -w 600 9 || { echo "ERROR - another admin upload has held the lock for 10 minutes"; exit 1; }
fi

source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
export OSA_UPLOAD_SITE=internal          # the internal (admin) site: website/internal.updaters decides who uploads
RC=0
for f in "${FOLDERS[@]}"; do
    # The /./ marks where --relative starts: the server gets proc/admin/<FOLDER> under OSA_UPLOAD_DEST
    SRC="$(dirname "${OSAproc}")/./$(basename "${OSAproc}")/admin"
    [ "${f}" != "." ] && SRC="${SRC}/${f}"
    if [ ! -d "${SRC}" ]; then
        echo "WARNING - no ${ADMIN}/${f}, skipped"
        continue
    fi
    osa_upload "${SRC}" . --relative --exclude="*.tmp" || RC=1
done
exit ${RC}
