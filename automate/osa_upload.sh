#!/bin/bash
#
# Upload to the OSA website with rsync over ssh, with timeouts and retries. Sourced by
# run_osa_tam_model.sh, osa_sip_screener.sh and osa_fam_watchlists.sh:
#
#   source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
#   osa_upload <local file or folder> <folder under OSA_UPLOAD_DEST> [more rsync options]
#   e.g. osa_upload ${OSAall_stocks} . --exclude=archive
#
# Returns 0 when the upload worked (rsync exit 0, or 24: some source files vanished during the
# copy, which happens when the analyzer replaces a file), else the last rsync exit code.
# Messages go to the console and, when LOGFILE is set, to that log file.
#
# Why uploads fail from cron and what this does about it:
#   - cron has no ssh agent and no terminal. ssh runs with BatchMode=yes, so a missing key or an
#     unknown host key fails at once with exit 255 instead of waiting for a password or a "yes"
#     that never comes. Set OSA_UPLOAD_KEY to the private key file if the key is not one of
#     ssh's defaults (~/.ssh/id_ed25519, ~/.ssh/id_rsa, ...) or needs the agent.
#   - A connection that never opens: ssh ConnectTimeout.
#   - A connection that stalls: ssh ServerAlive checks and rsync --timeout (seconds without any
#     data), plus a time limit for the whole attempt (the timeout command, when installed).
#   - A network or server hiccup: up to OSA_UPLOAD_RETRIES more attempts, waiting
#     OSA_UPLOAD_WAIT seconds before the first retry and twice as long before each next one.
#     --partial keeps partly copied files, so a retry carries on where the last attempt stopped.
#   Errors a retry cannot fix (rsync exit 1, 2 or 4: bad options or protocol) are not retried.
#
# Settings (environment variables; the defaults are the current website):
#   OSA_UPLOAD_HOST      web.example.com     OSA_UPLOAD_PORT          2222
#   OSA_UPLOAD_DEST      /home/USER/osa_data    OSA_UPLOAD_KEY           (ssh default keys)
#   OSA_UPLOAD_RETRIES   4                           OSA_UPLOAD_WAIT          30 (seconds)
#   OSA_UPLOAD_IO_TIMEOUT 300 (seconds with no data) OSA_UPLOAD_MAX_TIME      1800 (seconds per attempt)
#   OSA_UPLOAD_CONNECT_TIMEOUT 30 (seconds)
#
# Going easy on the server (11/10: the web host refused ssh from the workstation after ~80 connections an hour):
#   - PAUSE: while the file OSA_UPLOAD_OFF_FILE ($OSAvar/osa_upload.off) exists, no upload connects; each call logs
#     "Upload paused" and returns 0. touch it to pause every OSA upload, rm it to resume.
#   - HOLD after a refusal: when ssh says "Connection refused" (the server's firewall), no retry; the time goes into
#     OSA_UPLOAD_REFUSED_FILE ($OSAvar/osa_upload.refused) and every upload for OSA_UPLOAD_REFUSED_HOLD seconds
#     (600) skips at once (returns 255) instead of reconnecting. rm the file to try again right away.
#   - ONE CONNECTION: OSA_UPLOAD_MUX=1 (default) shares one ssh connection between uploads (ControlMaster auto,
#     ControlPersist OSA_UPLOAD_MUX_PERSIST seconds, 600); OSA_UPLOAD_MUX=0 connects for every upload as before.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

OSA_UPLOAD_HOST=${OSA_UPLOAD_HOST:-web.example.com}
OSA_UPLOAD_PORT=${OSA_UPLOAD_PORT:-2222}
OSA_UPLOAD_DEST=${OSA_UPLOAD_DEST:-/home/USER/osa_data}
OSA_UPLOAD_RETRIES=${OSA_UPLOAD_RETRIES:-4}
OSA_UPLOAD_WAIT=${OSA_UPLOAD_WAIT:-30}
OSA_UPLOAD_IO_TIMEOUT=${OSA_UPLOAD_IO_TIMEOUT:-300}
OSA_UPLOAD_MAX_TIME=${OSA_UPLOAD_MAX_TIME:-1800}
OSA_UPLOAD_CONNECT_TIMEOUT=${OSA_UPLOAD_CONNECT_TIMEOUT:-30}
OSA_UPLOAD_OFF_FILE=${OSA_UPLOAD_OFF_FILE:-${OSAvar:-${HOME}/osa_data/var}/osa_upload.off}
OSA_UPLOAD_REFUSED_FILE=${OSA_UPLOAD_REFUSED_FILE:-${OSAvar:-${HOME}/osa_data/var}/osa_upload.refused}
OSA_UPLOAD_REFUSED_HOLD=${OSA_UPLOAD_REFUSED_HOLD:-600}
OSA_UPLOAD_MUX=${OSA_UPLOAD_MUX:-1}
OSA_UPLOAD_MUX_PERSIST=${OSA_UPLOAD_MUX_PERSIST:-600}

function osa_upload_log {
    if [ -n "${LOGFILE}" ]; then
        echo "$@" | tee -a ${LOGFILE}
    else
        echo "$@"
    fi
}

function _osa_upload_send {   # the upload itself; osa_upload (below) checks the website update flag first
    local SRC="${1}"
    local SUBDIR="${2:-.}"
    shift $(( $# < 2 ? $# : 2 ))
    # A dev SIP core (automate/osa_core_env.sh, core.json "web": {"upload": true}) uploads under the server's
    # cores/<name>/ only: never to production's paths
    if [ -n "${OSA_UPLOAD_PREFIX}" ]; then
        if ! [[ "${OSA_UPLOAD_PREFIX}" =~ ^cores/[a-z][a-z0-9_-]{0,31}$ ]]; then
            osa_upload_log "ERROR - OSA_UPLOAD_PREFIX ${OSA_UPLOAD_PREFIX} is not cores/<name>: not uploading"
            return 1
        fi
        if [ "${SUBDIR}" == "." ]; then
            SUBDIR="${OSA_UPLOAD_PREFIX}"
        else
            SUBDIR="${OSA_UPLOAD_PREFIX}/${SUBDIR}"
        fi
        OSA_UPLOAD_MKDIR=1
    fi
    if [ ! -e "${SRC}" ]; then
        osa_upload_log "ERROR - Upload source does not exist: ${SRC}"
        return 1
    fi
    if [ -e "${OSA_UPLOAD_OFF_FILE}" ]; then
        osa_upload_log "Upload paused (${OSA_UPLOAD_OFF_FILE} exists): not uploading ${SRC}"
        return 0
    fi
    if [ -f "${OSA_UPLOAD_REFUSED_FILE}" ]; then
        local REFUSED_AT NOW_S
        REFUSED_AT=$(head -c 20 "${OSA_UPLOAD_REFUSED_FILE}" 2> /dev/null | tr -cd '0-9')
        NOW_S=$(date +%s)
        if [ -n "${REFUSED_AT}" ] && [ $(( NOW_S - REFUSED_AT )) -lt ${OSA_UPLOAD_REFUSED_HOLD} ]; then
            osa_upload_log "WARNING - Upload held: ${OSA_UPLOAD_HOST} refused ssh $(( NOW_S - REFUSED_AT ))s ago (hold ${OSA_UPLOAD_REFUSED_HOLD}s, ${OSA_UPLOAD_REFUSED_FILE}): not uploading ${SRC}"
            return 255
        fi
    fi

    # With the encrypted secrets set up (drsecrets.sh), an ssh-agent in RAM holds the upload key and
    # OSA_UPLOAD_KEY names its .pub file; otherwise the key file as before
    if [ -f "${DRSECRETS_DIR:-${HOME}/.drsecrets}/upload_key.enc" ]; then
        source "$(dirname "${BASH_SOURCE[0]}")/drsecrets.sh" upload || osa_upload_log "WARNING - drsecrets: the upload key is not loaded"
    fi
    local SSH="ssh -p ${OSA_UPLOAD_PORT} -o BatchMode=yes -o ConnectTimeout=${OSA_UPLOAD_CONNECT_TIMEOUT}"
    SSH="${SSH} -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
    if [ -n "${OSA_UPLOAD_KEY}" ]; then
        SSH="${SSH} -i ${OSA_UPLOAD_KEY} -o IdentitiesOnly=yes"
    fi
    if [ "${OSA_UPLOAD_MUX}" == "1" ]; then     # one shared connection (a race to start it falls back to its own)
        # The socket path must fit a Unix socket name (108 bytes, and ssh adds ".<16 random>" while it starts the
        # master): a private folder with a short name, never under a long $HOME (11/10: ~/.ssh/osa_upload_cm_%C was
        # 125 bytes and every upload failed with "too long for Unix domain socket").
        local CM_DIR=${OSA_UPLOAD_MUX_DIR:-/tmp/osa_cm_$(id -u)}
        if mkdir -p -m 700 "${CM_DIR}" 2> /dev/null && [ -O "${CM_DIR}" ] && [ ! -L "${CM_DIR}" ] &&
                [ $(( ${#CM_DIR} + 1 + 40 + 17 )) -le 100 ]; then
            chmod 700 "${CM_DIR}"
            SSH="${SSH} -o ControlMaster=auto -o ControlPath=${CM_DIR}/%C -o ControlPersist=${OSA_UPLOAD_MUX_PERSIST}"
        else
            osa_upload_log "WARNING - no usable folder for the shared ssh connection (${CM_DIR}): one connection per upload"
        fi
    fi
    local OUT
    OUT=$(mktemp "${TMPDIR:-/tmp}/osa_upload.XXXXXX") || OUT=/dev/null
    # A time limit for each whole attempt, when the timeout command (GNU coreutils) is installed
    local LIMIT=""
    if command -v timeout > /dev/null 2>&1; then
        LIMIT="timeout --kill-after=30 ${OSA_UPLOAD_MAX_TIME}"
    fi
    local DEST="${OSA_UPLOAD_HOST}:${OSA_UPLOAD_DEST}/."
    if [ "${SUBDIR}" != "." ]; then
        DEST="${OSA_UPLOAD_HOST}:${OSA_UPLOAD_DEST}/${SUBDIR}/."
    fi
    if [ -n "${OSA_UPLOAD_MKDIR}" ]; then     # a dev core's folder may not exist on the server yet
        ${SSH} "${OSA_UPLOAD_HOST}" "mkdir -p '${OSA_UPLOAD_DEST}/${SUBDIR}'" < /dev/null 2>&1 | head -3
        unset OSA_UPLOAD_MKDIR
    fi

    local ATTEMPT=1
    local TRIES=$((OSA_UPLOAD_RETRIES + 1))
    local WAIT=${OSA_UPLOAD_WAIT}
    local RC=0
    while true; do
        osa_upload_log "Uploading ${SRC} to ${DEST} (attempt ${ATTEMPT} of ${TRIES})"
        if [ -n "${LOGFILE}" ]; then
            ${LIMIT} rsync -a --force --stats --sparse --partial --timeout=${OSA_UPLOAD_IO_TIMEOUT} \
                --exclude="*~" --exclude=".*.tmp" "$@" -e "${SSH}" "${SRC}" "${DEST}" 2>&1 | tee ${OUT} | tee -a ${LOGFILE}
            RC=${PIPESTATUS[0]}
        else
            ${LIMIT} rsync -a --force --stats --sparse --partial --timeout=${OSA_UPLOAD_IO_TIMEOUT} \
                --exclude="*~" --exclude=".*.tmp" "$@" -e "${SSH}" "${SRC}" "${DEST}" 2>&1 | tee ${OUT}
            RC=${PIPESTATUS[0]}
        fi
        case ${RC} in
            0)
                rm -f "${OUT/#\/dev\/null/}"
                osa_upload_log "Upload of ${SRC} complete"
                return 0
                ;;
            24)
                rm -f "${OUT/#\/dev\/null/}"
                osa_upload_log "WARNING - Some files of ${SRC} were replaced during the upload (rsync exit 24); the rest was uploaded"
                return 0
                ;;
            1|2|4)
                rm -f "${OUT/#\/dev\/null/}"
                osa_upload_log "ERROR - Upload of ${SRC} failed with rsync exit code ${RC} (bad options or protocol), not retrying"
                return ${RC}
                ;;
        esac
        case ${RC} in
            124|137) osa_upload_log "WARNING - Upload attempt ${ATTEMPT} took longer than ${OSA_UPLOAD_MAX_TIME}s and was stopped" ;;
            30)      osa_upload_log "WARNING - Upload attempt ${ATTEMPT} timed out: no data for ${OSA_UPLOAD_IO_TIMEOUT}s (rsync exit 30)" ;;
            255)     osa_upload_log "WARNING - Upload attempt ${ATTEMPT}: the ssh connection failed or dropped (exit 255); ssh's own message is above" ;;
            *)       osa_upload_log "WARNING - Upload attempt ${ATTEMPT} failed with rsync exit code ${RC}" ;;
        esac
        if [ ${RC} -eq 255 ] && grep -q "Connection refused" "${OUT}" 2> /dev/null; then
            date +%s > "${OSA_UPLOAD_REFUSED_FILE}" 2> /dev/null
            rm -f "${OUT/#\/dev\/null/}"
            osa_upload_log "ERROR - ${OSA_UPLOAD_HOST} refused the ssh connection (its firewall?): no retry; uploads hold for ${OSA_UPLOAD_REFUSED_HOLD}s (rm ${OSA_UPLOAD_REFUSED_FILE} to retry sooner)"
            return ${RC}
        fi
        if [ ${ATTEMPT} -ge ${TRIES} ]; then
            rm -f "${OUT/#\/dev\/null/}"
            osa_upload_log "ERROR - Upload of ${SRC} failed after ${TRIES} attempts (last rsync exit code ${RC})"
            if [ ${RC} -eq 255 ]; then
                osa_upload_log "ERROR - ssh failed every time. From cron this is usually the ssh key: set OSA_UPLOAD_KEY, or check the host key is in ~/.ssh/known_hosts"
            fi
            return ${RC}
        fi
        osa_upload_log "Retrying in ${WAIT}s"
        sleep ${WAIT}
        WAIT=$((WAIT * 2))
        ATTEMPT=$((ATTEMPT + 1))
    done
}

# WHO UPDATES THE WEBSITES (design rule 2026-11-18: "an osa_data directory that holds the website update flag so we know
# who is updating the public websites and who is updating internal websites"). The flags are in the main data root's
# website/ folder ($OSA_CORE_MAIN_DATA or $OSAdata, ~/osa_data/website), the same for osa_prod and osa_public:
#   website/public.updaters     the repos that may update the public site (the open pages and their data)
#   website/internal.updaters   the repos that may update the internal site (the admin pages: proc/admin,
#                               var/internal; scripts set OSA_UPLOAD_SITE=internal)
#   website/updates.log         one line per upload: time, repo, site, source, server folder, result
# A flag file holds repo names (osa_prod, osa_public), one or more, or "none". A repo not named there
# does not upload to that site (logged, returns 0). No flag file: the upload goes ahead, logged as "no flag".
# This repo's name: OSA_UPLOAD_UPDATER, else the folder name of the repo (osa_prod's checkout -> osa_prod).
function osa_upload_site_dir {
    echo "${OSA_UPLOAD_SITE_DIR:-${OSA_CORE_MAIN_DATA:-${OSAdata:-${HOME}/osa_data}}/website}"
}
function osa_upload_updater {
    if [ -n "${OSA_UPLOAD_UPDATER}" ]; then echo "${OSA_UPLOAD_UPDATER}"; return; fi
    local R
    R=$(basename "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)")
    case "${R}" in
        osa_prod*) echo osa_prod ;;
        osa_public*) echo osa_public ;;
        *) echo "${R}" ;;
    esac
}
function osa_upload {
    local SITE=${OSA_UPLOAD_SITE:-public}
    [ "${SITE}" == "internal" ] || SITE=public
    local DIR WHO FLAG ALLOWED RC
    DIR=$(osa_upload_site_dir)
    WHO=$(osa_upload_updater)
    FLAG="${DIR}/${SITE}.updaters"
    if [ -f "${FLAG}" ]; then
        ALLOWED=$(grep -v '^#' "${FLAG}" | tr ',\t' '  ' | tr -s ' \n' ' ')
        if [[ " ${ALLOWED} " != *" ${WHO} "* ]]; then
            osa_upload_log "Upload skipped: ${WHO} is not a ${SITE} site updater (${FLAG}: ${ALLOWED:-none}): not uploading ${1}"
            mkdir -p "${DIR}" 2> /dev/null && \
                printf '%s %s %s %s %s skipped\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "${WHO}" "${SITE}" "${1}" "${2:-.}" >> "${DIR}/updates.log"
            return 0
        fi
        ALLOWED="flag"
    else
        ALLOWED="no flag"
    fi
    _osa_upload_send "$@"
    RC=$?
    mkdir -p "${DIR}" 2> /dev/null && \
        printf '%s %s %s %s %s rc=%s (%s)\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "${WHO}" "${SITE}" "${1}" "${2:-.}" "${RC}" "${ALLOWED}" >> "${DIR}/updates.log"
    return ${RC}
}
