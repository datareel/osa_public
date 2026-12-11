#!/bin/bash
#
# drsecrets.sh - API keys, tokens and the upload ssh key of the OSA and OCA jobs, read from an encrypted
# Encrypted Password Database (EPDB, epdb_auth_tool) and fcrypt files, so no secret sits in plain text on
# disk, in EBS snapshots, in backups or in the DRCM copies of osa_data/oca_data.
#
# Each server opens the database its own way (DRSECRETS_KEY_SOURCE):
#   kms     (AWS)          its RSA key slot; the private key exists only as AWS KMS ciphertext
#                          (host_key.kms) and the instance's IAM role decrypts it
#   file                   its RSA key slot; the private key in a PEM file, optionally with a passphrase file
#   master  (workstation)  the database's own symmetric master key file (epdb_auth_tool/fdecrypt --key),
#                          outside every replicated folder; it opens everything, so never copy it to AWS
# For kms and file, unlock puts the plain RSA key in the user's persistent kernel keyring (never in a
# file). Each load writes it for the length of one epdb_auth_tool/fdecrypt call to a private tmpfs folder
# under /dev/shm, because epdb_auth_tool takes the key only as a regular file, and removes it again.
#
# Run:
#   drsecrets.sh unlock               put the host key in the keyring (and clear a lock; master: clear only)
#   drsecrets.sh lock                 drop the key, stop the upload ssh-agent, refuse loads until unlock
#   drsecrets.sh status               key in keyring?, locked?, files present
#   drsecrets.sh check [group ...]    which variables each group finds (names only, never values)
#   drsecrets.sh groups               the variable map
#   drsecrets.sh keygen-kms           AWS: make the host key in RAM, keep only its KMS ciphertext, print the
#                                     public key to add as a slot (epdb_auth_tool / fcrypt --add-rsa-key)
#   drsecrets.sh keygen-file          workstation: make the host key as a PEM file (DRSECRETS_KEY_FILE)
# Source (exports one or more groups into the calling shell):
#   source drsecrets.sh webull        WEBULL_PAPER_* and WEBULL_LIVE_*
#   source drsecrets.sh finviz        FINVIZ_AUTH_TOKEN
#   source drsecrets.sh coinbase      COINBASE_API_KEY/SECRET (the view-only market data key)
#   source drsecrets.sh coinbase-trade COINBASE_TRADE_API_KEY/SECRET (the trader only)
#   source drsecrets.sh news          the OSA news API keys and the SEC User-Agent (osa_news.sh keys)
#   source drsecrets.sh databento     DATABENTO_API_KEY (Databento market data: level 2, in memory only)
#   source drsecrets.sh anthropic     ANTHROPIC_API_KEY (record osa/anthropic/ai/trader: an AI core's agent key, agent.auth
#                                     api_key; no plaintext key files: automate/osa_key_files_migrate.sh moves them)
#   source drsecrets.sh gemini        GEMINI_API_KEY (record osa/gemini/ai/trader: an agent.key_env GEMINI_API_KEY core)
#   source drsecrets.sh alpaca-paper  OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET for every record titled
#                                     alpaca/paper/<name> (Username = key id, Password = secret): one
#                                     Alpaca PAPER account per dev core (osa_keys.sh keeps only the core's own)
#   source drsecrets.sh alpaca-live   ALPACA_LIVE_KEY_ID / _SECRET (record alpaca/live: Username = key id,
#                                     Password = secret): the Alpaca CASH live account (read-only in the trader)
#   source drsecrets.sh schwab        SCHWAB_APP_KEY / _APP_SECRET / _ACCOUNT_NUMBER (record schwab/live: Username =
#                                     app key, Password = secret, field 6 = account number; tokens: the broker login)
#   source drsecrets.sh tradestation  TRADESTATION_CLIENT_ID / _CLIENT_SECRET / _LIVE_ACCOUNT_ID (record
#                                     tradestation/app: Username, Password, field 6 = the live account id)
#   source drsecrets.sh gxrepl-ws     GXREPL_KEY, the workstation's gxrepl TLS key (gxrepl-aws: AWS's)
#   source drsecrets.sh upload        starts the ssh-agent with the upload key if needed, then exports
#                                     SSH_AUTH_SOCK and OSA_UPLOAD_KEY/OCA_UPLOAD_KEY = the key's .pub file
# The old files can become one-line loaders, so no crontab line changes:
#   ~/.finviz_auth              source ~/git/osa_public/automate/drsecrets.sh finviz
#   ~/.config/osa/webull.env    source ~/git/osa_public/automate/drsecrets.sh webull
#
# Files in DRSECRETS_DIR (default ~/.drsecrets, mode 700; replicate only *.ehd/*.ehx/*.enc/*.pub):
#   drsecrets.conf        settings below (no secrets)
#   drtrade_secrets.ehd   the EPDB database (+ .ehx index)
#   drsecrets.map         optional: replaces the built-in variable map (same format as `groups`)
#   host_key.kms          kms: the host's RSA private key as KMS ciphertext (never replicate)
#   upload_key.enc        the upload ssh private key, encrypted with fcrypt
#   upload_key.pub        its public key (selects the key in the agent with ssh -i ... -o IdentitiesOnly)
#   locked                written by lock
# Settings (drsecrets.conf or the environment):
#   DRSECRETS_USER        the RSA slot name (--rsa-key-username), e.g. aws-osa or primary-host
#   DRSECRETS_KEY_SOURCE  kms, file or master
#   DRSECRETS_KEY_FILE    file: the PEM private key         DRSECRETS_KEY_PASSFILE  file: its passphrase file
#   DRSECRETS_MASTER_KEY  master: the database's symmetric key file (chmod 600)
#   DRSECRETS_KMS_KEY_ID  keygen-kms: the KMS key id or alias (alias/drsecrets)
#   DRSECRETS_KMS_CONTEXT KMS encryption context (default purpose=drsecrets)
#   DRSECRETS_AWS         the aws cli (default aws)        AWS_REGION / AWS_DEFAULT_REGION
#   DRSECRETS_KEY_TIMEOUT seconds the key stays in the keyring (default 86400; a load unlocks again)
#   EPDB_AUTH_TOOL, FDECRYPT   the tools (default: PATH, then ~/bin)
#
# Records: one per account, Title = the record name in the map, values in the usual EPDB columns
# (1 Title, 2 Username, 3 Password, 4 Previous Password, 5 Security Questions, 6 Account Information,
# 7 Website Link, 8 Notes). A PEM key goes in Notes as is.
# Exit/return codes: 0 ok, 1 error (message on stderr), 3 locked, 64 usage.
#
# Setup, the database on primary-host, how the keys were imported and the operator runbook:
# claude_code_docs/DRSECRETS_SETUP.md and claude_code_docs/EPDB_SECRETS_DATABASE.md

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

_drs_map_default='# group     variable                    field  record (the EPDB Title, may contain spaces)
webull      WEBULL_PAPER_APP_KEY        2      webull/paper
webull      WEBULL_PAPER_APP_SECRET     3      webull/paper
webull      WEBULL_PAPER_ACCOUNT_ID     6      webull/paper
webull      WEBULL_LIVE_APP_KEY         2      webull/live
webull      WEBULL_LIVE_APP_SECRET      3      webull/live
webull      WEBULL_LIVE_ACCOUNT_ID      6      webull/live
finviz      FINVIZ_AUTH_TOKEN           3      finviz
coinbase    COINBASE_API_KEY            2      coinbase/view
coinbase    COINBASE_API_SECRET         8      coinbase/view
coinbase-trade COINBASE_TRADE_API_KEY     2      coinbase/trade
coinbase-trade COINBASE_TRADE_API_SECRET  8      coinbase/trade
news        OSA_SEC_USER_AGENT          3      news/sec
news        APCA_API_KEY_ID             2      news/alpaca
news        APCA_API_SECRET_KEY         3      news/alpaca
news        MASSIVE_API_KEY             3      news/massive
news        FINNHUB_API_KEY             3      news/finnhub
news        ALPHAVANTAGE_API_KEY        3      news/alphavantage
news        MARKETAUX_API_TOKEN         3      news/marketaux
news        BENZINGA_API_KEY            3      news/benzinga
news        POLYGON_API_KEY             3      news/polygon
news        TIINGO_API_KEY              3      news/tiingo
news        FRED_API_KEY                3      news/fred
news        OSA_GMAIL_USER              2      alerts/gmail
news        OSA_GMAIL_APP_PASSWORD      3      alerts/gmail
databento   DATABENTO_API_KEY           3      databento
anthropic   ANTHROPIC_API_KEY           3      osa/anthropic/ai/trader
gemini      GEMINI_API_KEY              3      osa/gemini/ai/trader
alpaca-paper OSA_CORE_*_ALPACA_PAPER_KEY_ID 2   alpaca/paper/*
alpaca-paper OSA_CORE_*_ALPACA_PAPER_SECRET 3   alpaca/paper/*
alpaca-live ALPACA_LIVE_KEY_ID         2      alpaca/live
alpaca-live ALPACA_LIVE_SECRET         3      alpaca/live
schwab      SCHWAB_APP_KEY              2      schwab/live
schwab      SCHWAB_APP_SECRET           3      schwab/live
schwab      SCHWAB_ACCOUNT_NUMBER       6      schwab/live
tradestation TRADESTATION_CLIENT_ID     2      tradestation/app
tradestation TRADESTATION_CLIENT_SECRET 3      tradestation/app
tradestation TRADESTATION_LIVE_ACCOUNT_ID 6    tradestation/app
osa-keys    OSA_KEYS_DB_PASSWORD        3      osa/keys/db
gxrepl-ws   GXREPL_KEY                  8      gxrepl/workstation
gxrepl-aws  GXREPL_KEY                  8      gxrepl/aws'

# Reads the CSV of epdb_auth_tool --db-list --csv on stdin; prints export lines (or, with --check,
# "group variable set|missing") for the map lines given as arguments.
_drs_py='
import csv, shlex, sys
check = sys.argv[1] == "--check"
rows = {}
for row in csv.reader(sys.stdin):
    if row:
        rows.setdefault(row[0], row)
import re
def one(group, var, n, field, record, row):
    value = row[n - 1] if row and 0 < n <= len(row) else ""
    if check:
        state = "set" if value else "missing"
        print(f"{group:10s} {var:28s} {field:>2s}  {record:16s}  {state}")
    elif value:
        print(f"export {var}={shlex.quote(value)}")
for line in sys.argv[2:]:
    group, var, field, record = line.split(None, 3)
    n = int(field)
    if record.endswith("/*") and "*" in var:
        # one record per account: Title prefix/<name> -> the variable with * = NAME (A-Z, 0-9, _)
        prefix = record[:-1]
        found = sorted(t for t in rows if t.startswith(prefix) and len(t) > len(prefix))
        for title in found:
            name = re.sub(r"[^A-Za-z0-9]", "_", title[len(prefix):]).upper()
            one(group, var.replace("*", name), n, field, title, rows[title])
        if check and not found:
            print(f"{group:10s} {var:28s} {field:>2s}  {record:16s}  none")
        continue
    one(group, var, n, field, record, rows.get(record))
'

_drs_err() { echo "drsecrets: $*" >&2; }

_drs_setup() {
    DRSECRETS_DIR=${DRSECRETS_DIR:-${HOME}/.drsecrets}
    if [ -f "${DRSECRETS_DIR}/drsecrets.conf" ]; then
        source "${DRSECRETS_DIR}/drsecrets.conf"
    fi
    DRSECRETS_DB=${DRSECRETS_DB:-${DRSECRETS_DIR}/drtrade_secrets.ehd}
    DRSECRETS_KMS_BLOB=${DRSECRETS_KMS_BLOB:-${DRSECRETS_DIR}/host_key.kms}
    DRSECRETS_KMS_CONTEXT=${DRSECRETS_KMS_CONTEXT:-purpose=drsecrets}
    DRSECRETS_AWS=${DRSECRETS_AWS:-aws}
    DRSECRETS_KEY_TIMEOUT=${DRSECRETS_KEY_TIMEOUT:-86400}
    DRSECRETS_UPLOAD_ENC=${DRSECRETS_UPLOAD_ENC:-${DRSECRETS_DIR}/upload_key.enc}
    DRSECRETS_UPLOAD_PUB=${DRSECRETS_UPLOAD_PUB:-${DRSECRETS_DIR}/upload_key.pub}
    DRSECRETS_SHM=${DRSECRETS_SHM:-/dev/shm/drsecrets-$(id -u)}
    if [ -z "${EPDB_AUTH_TOOL}" ]; then
        EPDB_AUTH_TOOL=$(command -v epdb_auth_tool 2>/dev/null || echo ${HOME}/bin/epdb_auth_tool)
    fi
    if [ -z "${FDECRYPT}" ]; then
        FDECRYPT=$(command -v fdecrypt 2>/dev/null || echo ${HOME}/bin/fdecrypt)
    fi
}

_drs_map() {
    if [ -f "${DRSECRETS_DIR}/drsecrets.map" ]; then
        grep -v '^\s*#' "${DRSECRETS_DIR}/drsecrets.map" | grep -v '^\s*$'
    else
        echo "${_drs_map_default}" | grep -v '^\s*#'
    fi
}

# A daemon outlives the login or cron session that started it, and pam_keyinit "revoke" (RHEL's system-auth, sshd)
# revokes that session keyring when the session closes: get_persistent @s then fails ("Key has been revoked") and every
# load of a long-running manager fails (11/29/2026 on the backup node: the trader manager's 23:00 run "did not load webull / news").
# This shell joins a fresh session keyring first (keyctl new_session replaces the caller's), so the persistent keyring
# (the KMS-unlocked key) is linked and possessed again. Must run in the shell that loads, not in a $( ) subshell.
_drs_session() {
    command -v keyctl > /dev/null 2>&1 || return 0
    keyctl get_persistent @s > /dev/null 2>&1 && return 0
    keyctl new_session > /dev/null 2>&1 || true
}
_drs_keyring() { keyctl get_persistent @s 2>/dev/null; }

_drs_key_id() {
    local KR
    KR=$(_drs_keyring) || return 1
    keyctl search ${KR} user "drsecrets:${DRSECRETS_USER}" 2>/dev/null
}

# The private folder in RAM for the agent socket and the one-call key copies
_drs_shm() {
    if [ "$(stat -f -c %T /dev/shm 2>/dev/null)" != "tmpfs" ]; then
        _drs_err "/dev/shm is not a tmpfs, refusing to write the key there"
        return 1
    fi
    if [ ! -d "${DRSECRETS_SHM}" ]; then
        (umask 077; mkdir -p "${DRSECRETS_SHM}") || return 1
    fi
    if [ "$(stat -c '%u %a' "${DRSECRETS_SHM}")" != "$(id -u) 700" ]; then
        _drs_err "${DRSECRETS_SHM} must be owned by you with mode 700"
        return 1
    fi
}

# The plain PEM private key on stdout, from KMS or the key file
_drs_fetch_key() {
    case "${DRSECRETS_KEY_SOURCE}" in
        kms)
            if [ ! -f "${DRSECRETS_KMS_BLOB}" ]; then
                _drs_err "missing ${DRSECRETS_KMS_BLOB} (run keygen-kms)"
                return 1
            fi
            # Decrypt reads the key id from the ciphertext; the context must match the one used to encrypt
            ${DRSECRETS_AWS} kms decrypt --ciphertext-blob "fileb://${DRSECRETS_KMS_BLOB}" \
                --encryption-context "${DRSECRETS_KMS_CONTEXT}" --query Plaintext --output text | base64 -d
            [ ${PIPESTATUS[0]} -eq 0 ] || { _drs_err "aws kms decrypt failed"; return 1; }
            ;;
        file)
            if [ ! -f "${DRSECRETS_KEY_FILE}" ]; then
                _drs_err "missing DRSECRETS_KEY_FILE ${DRSECRETS_KEY_FILE}"
                return 1
            fi
            if [ -n "${DRSECRETS_KEY_PASSFILE}" ]; then
                openssl pkey -in "${DRSECRETS_KEY_FILE}" -passin "file:${DRSECRETS_KEY_PASSFILE}" || return 1
            else
                cat "${DRSECRETS_KEY_FILE}" || return 1
            fi
            ;;
        *)
            _drs_err "DRSECRETS_KEY_SOURCE must be kms, file or master (set it in ${DRSECRETS_DIR}/drsecrets.conf)"
            return 1
            ;;
    esac
}

_drs_unlock() {
    if [ "${DRSECRETS_KEY_SOURCE}" == "master" ]; then
        rm -f "${DRSECRETS_DIR}/locked"   # the master key file is read by each call, nothing to unlock
        return 0
    fi
    if [ -z "${DRSECRETS_USER}" ]; then
        _drs_err "DRSECRETS_USER is not set (the RSA slot name, in ${DRSECRETS_DIR}/drsecrets.conf)"
        return 1
    fi
    local KR ID
    KR=$(_drs_keyring) || { _drs_err "no persistent keyring (keyutils installed?)"; return 1; }
    # An encrypted key file with no passphrase must not reach keyctl: padd would replace the good key in the
    # keyring with the encrypted PEM (or an empty one), and every later load would fail, or hang at epdb_auth_tool's
    # "RSA key passphrase:" prompt. 12/06/2026 on backup: a job that could not see the key re-unlocked unattended
    # and cached the encrypted PEM; the hourly remote unlock saw "in keyring" and logged OK.
    if [ "${DRSECRETS_KEY_SOURCE}" == "file" ] && [ -z "${DRSECRETS_KEY_PASSFILE}" ] \
       && grep -q 'ENCRYPTED' "${DRSECRETS_KEY_FILE}" 2> /dev/null; then
        _drs_err "${DRSECRETS_KEY_FILE} is encrypted: unlock needs its passphrase (the workstation's drsecrets_remote_unlock.sh, or drsecrets_unlock on this node)"
        return 1
    fi
    # keyctl reads the key from the pipe: it is never in a file or on a command line
    ID=$(set -o pipefail; _drs_fetch_key | keyctl padd user "drsecrets:${DRSECRETS_USER}" ${KR}) || {
        _drs_err "unlock failed"
        return 1
    }
    keyctl timeout ${ID} ${DRSECRETS_KEY_TIMEOUT} > /dev/null
    keyctl setperm ${ID} 0x3f010000 > /dev/null   # possessor all, owner view only, nobody else
    rm -f "${DRSECRETS_DIR}/locked"
}

# Runs "$@" with KEYARGS set to the epdb_auth_tool/fdecrypt key options: for kms and file a one-call
# copy of the RSA key in RAM, removed afterwards; for master the master key file
_drs_with_key() {
    if [ -f "${DRSECRETS_DIR}/locked" ]; then
        _drs_err "locked (drsecrets.sh unlock)"
        return 3
    fi
    _drs_shm || return 1
    if [ "${DRSECRETS_KEY_SOURCE}" == "master" ]; then
        if [ ! -f "${DRSECRETS_MASTER_KEY}" ]; then
            _drs_err "missing DRSECRETS_MASTER_KEY ${DRSECRETS_MASTER_KEY}"
            return 1
        fi
        (
            umask 077
            KEYDIR=$(mktemp -d -p "${DRSECRETS_SHM}" key.XXXXXX) || exit 1
            trap 'rm -rf "${KEYDIR}"' EXIT
            KEYARGS=(--key="${DRSECRETS_MASTER_KEY}")
            "$@"
        )
        return $?
    fi
    local ID
    ID=$(_drs_key_id)
    if [ -z "${ID}" ]; then
        _drs_unlock || return 1   # timed out or rebooted: unlock again, unattended
        ID=$(_drs_key_id)
    fi
    (
        umask 077
        KEYDIR=$(mktemp -d -p "${DRSECRETS_SHM}" key.XXXXXX) || exit 1
        trap 'rm -rf "${KEYDIR}"' EXIT
        KEYFILE=${KEYDIR}/host_key.pem
        keyctl pipe ${ID} > "${KEYFILE}" || exit 1
        KEYARGS=(--rsa-key="${KEYFILE}" --rsa-key-username="${DRSECRETS_USER}")
        "$@"
    )
}

_drs_list_csv() {
    "${EPDB_AUTH_TOOL}" "${KEYARGS[@]}" --db-list --csv "${DRSECRETS_DB}" 2> "${KEYDIR}/epdb.err"
    local RC=$?
    if [ ${RC} -ne 0 ]; then
        # epdb_auth_tool's own codes (2 wrong key, 3 not found, 4 locked, ...) are reported, not passed on:
        # 3 means "locked by drsecrets.sh lock" here
        _drs_err "epdb_auth_tool exit ${RC} on ${DRSECRETS_DB}: $(grep -m1 ERROR "${KEYDIR}/epdb.err")"
        return 1
    fi
    return 0
}

# Prints export lines (mode export) or the check table (mode --check) for the groups given
_drs_values() {
    local MODE=$1
    shift
    local LINES=() G L
    for G in "$@"; do
        while read -r L; do
            [ "${L%% *}" == "${G}" ] && LINES+=("${L}")
        done < <(_drs_map | tr -s ' \t' ' ')
    done
    if [ ${#LINES[@]} -eq 0 ]; then
        _drs_err "no variables for group(s): $*"
        return 64
    fi
    if [ ! -f "${DRSECRETS_DB}" ]; then
        _drs_err "missing database ${DRSECRETS_DB}"
        return 1
    fi
    _drs_with_key _drs_values_run "${MODE}" "${LINES[@]}"
}

_drs_values_run() {
    local MODE=$1
    shift
    set -o pipefail
    _drs_list_csv | python3 -I -c "${_drs_py}" "${MODE}" "$@"
}

_drs_agent_up() {
    SSH_AUTH_SOCK=${DRSECRETS_SHM}/agent.sock ssh-add -l > /dev/null 2>&1
}

_drs_upload() {
    if [ ! -f "${DRSECRETS_UPLOAD_ENC}" ] || [ ! -f "${DRSECRETS_UPLOAD_PUB}" ]; then
        _drs_err "missing ${DRSECRETS_UPLOAD_ENC} or ${DRSECRETS_UPLOAD_PUB}"
        return 1
    fi
    _drs_shm || return 1
    if ! _drs_agent_up; then
        if [ -f "${DRSECRETS_DIR}/locked" ]; then
            _drs_err "locked (drsecrets.sh unlock)"
            return 3
        fi
        rm -f "${DRSECRETS_SHM}/agent.sock"
        ssh-agent -a "${DRSECRETS_SHM}/agent.sock" > "${DRSECRETS_SHM}/agent.env" || return 1
        _drs_with_key _drs_upload_add || return 1
    fi
    echo "export SSH_AUTH_SOCK=${DRSECRETS_SHM}/agent.sock"
    echo "export OSA_UPLOAD_KEY=${DRSECRETS_UPLOAD_PUB}"
    echo "export OCA_UPLOAD_KEY=${DRSECRETS_UPLOAD_PUB}"
}

_drs_upload_add() {
    set -o pipefail
    "${FDECRYPT}" "${KEYARGS[@]}" --stdout "${DRSECRETS_UPLOAD_ENC}" 2> "${KEYDIR}/fdecrypt.err" \
        | SSH_AUTH_SOCK=${DRSECRETS_SHM}/agent.sock ssh-add -q - 2>/dev/null
    local RC=$?
    if [ ${RC} -ne 0 ]; then
        _drs_err "cannot load the upload key: $(grep -m1 ERROR "${KEYDIR}/fdecrypt.err")"
        return 1
    fi
    return 0
}

_drs_lock() {
    local ID KR
    KR=$(_drs_keyring)
    ID=$(_drs_key_id)
    if [ -n "${ID}" ]; then
        keyctl unlink ${ID} ${KR} > /dev/null
    fi
    if [ -f "${DRSECRETS_SHM}/agent.env" ]; then
        (source "${DRSECRETS_SHM}/agent.env" > /dev/null; ssh-agent -k > /dev/null 2>&1)
    fi
    rm -rf "${DRSECRETS_SHM}"
    mkdir -p "${DRSECRETS_DIR}" && touch "${DRSECRETS_DIR}/locked"
}

_drs_status() {
    echo "dir:        ${DRSECRETS_DIR}"
    echo "slot:       ${DRSECRETS_USER:-(DRSECRETS_USER not set)}  source: ${DRSECRETS_KEY_SOURCE:-(not set)}"
    echo "database:   ${DRSECRETS_DB} $([ -f "${DRSECRETS_DB}" ] && echo present || echo MISSING)"
    if [ "${DRSECRETS_KEY_SOURCE}" == "master" ]; then
        echo "key:        master key file ${DRSECRETS_MASTER_KEY} $([ -f "${DRSECRETS_MASTER_KEY}" ] && echo present || echo MISSING)"
    else
        echo "key:        $([ -n "$(_drs_key_id)" ] && echo "in keyring" || echo "not in keyring")"
    fi
    echo "locked:     $([ -f "${DRSECRETS_DIR}/locked" ] && echo yes || echo no)"
    echo "upload key: $([ -f "${DRSECRETS_UPLOAD_ENC}" ] && echo present || echo none), agent $(_drs_agent_up && echo running || echo stopped)"
    echo "tools:      ${EPDB_AUTH_TOOL} $([ -x "${EPDB_AUTH_TOOL}" ] || echo MISSING), ${FDECRYPT} $([ -x "${FDECRYPT}" ] || echo MISSING)"
}

_drs_keygen_kms() {
    if [ -z "${DRSECRETS_KMS_KEY_ID}" ]; then
        _drs_err "set DRSECRETS_KMS_KEY_ID (e.g. alias/drsecrets)"
        return 64
    fi
    if [ -f "${DRSECRETS_KMS_BLOB}" ]; then
        _drs_err "${DRSECRETS_KMS_BLOB} exists, move it away first"
        return 1
    fi
    _drs_shm || return 1
    (
        umask 077
        KEYDIR=$(mktemp -d -p "${DRSECRETS_SHM}" keygen.XXXXXX) || exit 1
        trap 'rm -rf "${KEYDIR}"' EXIT
        openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "${KEYDIR}/k.pem" 2>/dev/null || exit 1
        ${DRSECRETS_AWS} kms encrypt --key-id "${DRSECRETS_KMS_KEY_ID}" --plaintext "fileb://${KEYDIR}/k.pem" \
            --encryption-context "${DRSECRETS_KMS_CONTEXT}" --query CiphertextBlob --output text \
            | base64 -d > "${DRSECRETS_KMS_BLOB}.new" || exit 1
        [ -s "${DRSECRETS_KMS_BLOB}.new" ] || { _drs_err "aws kms encrypt failed"; rm -f "${DRSECRETS_KMS_BLOB}.new"; exit 1; }
        mv "${DRSECRETS_KMS_BLOB}.new" "${DRSECRETS_KMS_BLOB}"
        openssl pkey -in "${KEYDIR}/k.pem" -pubout -out "${DRSECRETS_DIR}/${DRSECRETS_USER}.pub"
        echo "Wrote ${DRSECRETS_KMS_BLOB} (KMS ciphertext only) and ${DRSECRETS_DIR}/${DRSECRETS_USER}.pub"
        echo "Add the slot on the workstation with that .pub, as user ${DRSECRETS_USER}"
    )
}

_drs_keygen_file() {
    if [ -z "${DRSECRETS_KEY_FILE}" ] || [ -f "${DRSECRETS_KEY_FILE}" ]; then
        _drs_err "set DRSECRETS_KEY_FILE to a new file name"
        return 1
    fi
    (
        umask 077
        if [ -n "${DRSECRETS_KEY_PASSFILE}" ]; then
            openssl genpkey -quiet -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -aes-256-cbc \
                -pass "file:${DRSECRETS_KEY_PASSFILE}" -out "${DRSECRETS_KEY_FILE}" || exit 1
            openssl pkey -in "${DRSECRETS_KEY_FILE}" -passin "file:${DRSECRETS_KEY_PASSFILE}" -pubout \
                -out "${DRSECRETS_DIR}/${DRSECRETS_USER}.pub" || exit 1
        else
            openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "${DRSECRETS_KEY_FILE}" 2>/dev/null || exit 1
            openssl pkey -in "${DRSECRETS_KEY_FILE}" -pubout -out "${DRSECRETS_DIR}/${DRSECRETS_USER}.pub" || exit 1
        fi
        echo "Wrote ${DRSECRETS_KEY_FILE} and ${DRSECRETS_DIR}/${DRSECRETS_USER}.pub"
    )
}

_drs_cleanup() {
    unset -f _drs_err _drs_setup _drs_map _drs_keyring _drs_key_id _drs_shm _drs_fetch_key _drs_unlock \
        _drs_with_key _drs_list_csv _drs_values _drs_values_run _drs_agent_up _drs_upload _drs_upload_add \
        _drs_lock _drs_status _drs_keygen_kms _drs_keygen_file _drs_main _drs_cleanup
    unset _drs_map_default _drs_py _drs_out _drs_rc _drs_g _drs_groups
}

_drs_main() {
    _drs_session
    _drs_setup
    case "$1" in
        unlock) _drs_unlock ;;
        lock) _drs_lock ;;
        status) _drs_status ;;
        groups) _drs_map ;;
        check)
            shift
            if [ $# -eq 0 ]; then
                set -- $(_drs_map | awk '{print $1}' | sort -u)
            fi
            _drs_values --check "$@"
            ;;
        keygen-kms) _drs_keygen_kms ;;
        keygen-file) _drs_keygen_file ;;
        *)
            awk 'NR > 2 && /^#/ { print; next } NR > 2 { exit }' "${BASH_SOURCE[0]}"
            return 64
            ;;
    esac
}

if [ "${BASH_SOURCE[0]}" != "${0}" ]; then
    _drs_session          # sourced: this shell (a manager's run) joins a live session keyring before the loads
    # Sourced: export the groups named as arguments into the calling shell
    _drs_rc=0
    if [ $# -eq 0 ]; then
        _drs_err "source drsecrets.sh needs a group: webull, finviz, coinbase, coinbase-trade or upload"
        _drs_rc=64
    else
        _drs_setup
        _drs_groups=()
        _drs_out=""
        for _drs_g in "$@"; do
            if [ "${_drs_g}" == "upload" ]; then
                _drs_out+="$(_drs_upload)"$'\n' || _drs_rc=$?
            else
                _drs_groups+=("${_drs_g}")
            fi
        done
        if [ ${_drs_rc} -eq 0 ] && [ ${#_drs_groups[@]} -gt 0 ]; then
            _drs_out+="$(_drs_values export "${_drs_groups[@]}")" || _drs_rc=$?
        fi
        if [ ${_drs_rc} -eq 0 ]; then
            eval "${_drs_out}"
        fi
    fi
    _drs_out=""
    eval "_drs_cleanup; return ${_drs_rc}"
else
    _drs_main "$@"
    exit $?
fi
