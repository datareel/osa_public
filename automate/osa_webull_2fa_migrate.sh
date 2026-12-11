#!/bin/bash
#
# osa_webull_2fa_migrate.sh - the ONE-TIME move of the brokers' plain text session token files into OSA's encrypted
# key store (a session token is a key, so it is encrypted at rest, the same way as OCA and OOA). After it, the
# trader keeps Webull's 2FA token and the OAuth tokens only in the store and refuses a plain token file.
#
#   automate/osa_webull_2fa_migrate.sh --dry-run       what it would do (reads nothing secret, changes nothing)
#   automate/osa_webull_2fa_migrate.sh                 import, read back and compare, then shred each plain file
#   options: --data DIR (default $OSA_DATA, else ~/osa_public_data), --keystore CMD (default python3 -m osa_sip.keys),
#            --no-drsecrets (do not load the store's password from the secrets database: use OSA_KEYS_* or a prompt)
#            --token-dir-mode paper|live   the mode of $WEBULL_OPENAPI_TOKEN_DIR's token (default: told from a "paper" or
#                                          "live" folder in its path; SKIPPED when it cannot be told)
#            --overwrite     replace a store record that already holds a DIFFERENT token (default: refuse, keep the file)
#            --shred-older   also shred older copies that differ from the imported token (default: listed, kept)
#
# The files (each mapped to its store record, field notes):
#   <data>/trading/webull/<mode>/token/token.txt          -> webull/<mode>/token        (the 2FA token, expiry, status)
#   $WEBULL_OPENAPI_TOKEN_DIR/token.txt (when set)        -> webull/<mode>/token (mode: --token-dir-mode, or the path)
#   <data>/trading/<api>/<mode>/token/oauth.json          -> <api>/<mode>/oauth        (Schwab, TradeStation)
#   <data>/cores/<core>/trading/... the same files of a core's own root -> the same records (one token a broker
#   and mode for this user: when two files give one record, the newest is imported; an older copy is shredded only
#   when it holds the same token as the verified record, else it is listed and kept unless --shred-older)
#   *.tmp leftovers of those files next to them are shredded with them.
#
# Each file: imported with `python3 -m osa_sip.keys token import` (the value on epdb_auth_tool's standard input only), read back
# and compared (SHA-256, in memory: never printed), compared once more (`token verify`), then `shred -u -z`. A file
# that fails any step is left as it is (exit 1). No value is ever printed, logged or copied anywhere else.
#
# The store: ~/.config/osa/keys/osa_keys.ehd ($OSA_KEYS_DB), unlocked by OSA_KEYS_DB_PASSWORD from the secrets
# database (automate/osa_keys.sh osa-keys, record osa/keys/db), or the other OSA_KEYS_* unlock settings, or the
# password at the terminal. A missing store is made first (`python3 -m osa_sip.keys init`) unless --dry-run.
# Run it with the trader stopped or between cycles (the trader refuses the plain file until it is migrated).
# Exit 0 done (or nothing to do), 1 a file failed (named), 64 usage.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
umask 077
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DRY=0
DATA=${OSA_DATA:-${HOME}/osa_public_data}
KS=""
DRS=1
TDMODE=""
OVER=0
OLDSHRED=0
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run|-n) DRY=1; shift ;;
        --data) DATA=$2; shift 2 ;;
        --keystore) KS=$2; shift 2 ;;
        --no-drsecrets) DRS=0; shift ;;
        --token-dir-mode) TDMODE=$2; shift 2
            case "${TDMODE}" in paper|live) ;; *) echo "ERROR - --token-dir-mode is paper or live" >&2; exit 64 ;; esac ;;
        --overwrite) OVER=1; shift ;;
        --shred-older) OLDSHRED=1; shift ;;
        -h|--help) sed -n '2,35p' "$0"; exit 0 ;;
        *) echo "usage: $0 [--dry-run] [--data DIR] [--keystore CMD] [--no-drsecrets] [--token-dir-mode paper|live] [--overwrite] [--shred-older]" >&2; exit 64 ;;
    esac
done
# the key tool: --keystore CMD, else the Python one of this tree
ks() { if [ -n "${KS}" ]; then "${KS}" "$@"; else PYTHONPATH="${REPO}/python/osa_sip" python3 -m osa_sip.keys "$@"; fi; }
ks path > /dev/null 2>&1 || { echo "ERROR - the key tool does not run (${KS:-python3 -m osa_sip.keys})" >&2; exit 64; }
[ -d "${DATA}" ] || { echo "ERROR - no data folder ${DATA}" >&2; exit 64; }
command -v shred > /dev/null || { echo "ERROR - shred (coreutils) not found" >&2; exit 64; }

# record of a file (empty: not a token file this tool knows)
record_of() {
    local f=$1 d mode api
    case "${f##*/}" in
        token.txt)
            if [ -n "${WEBULL_OPENAPI_TOKEN_DIR:-}" ] && [ "${f%/*}" == "${WEBULL_OPENAPI_TOKEN_DIR%/}" ]; then
                # its mode: --token-dir-mode, else a "live" or "paper" folder in the path (one of them only)
                mode=${TDMODE}
                if [ -z "${mode}" ]; then
                    case "/${WEBULL_OPENAPI_TOKEN_DIR%/}/" in */live/*) mode=live ;; esac
                    case "/${WEBULL_OPENAPI_TOKEN_DIR%/}/" in */paper/*) [ -z "${mode}" ] && mode=paper || mode="" ;; esac
                fi
                [ -n "${mode}" ] && echo "webull/${mode}/token" || echo "?"
                return
            fi
            d=${f%/token/token.txt}; mode=${d##*/}; d=${d%/*}; api=${d##*/}
            [ "${api}" == "webull" ] && case "${mode}" in paper|live) echo "webull/${mode}/token" ;; esac ;;
        oauth.json)
            d=${f%/token/oauth.json}; mode=${d##*/}; d=${d%/*}; api=${d##*/}
            case "${api}" in schwab|tradestation) case "${mode}" in paper|live) echo "${api}/${mode}/oauth" ;; esac ;; esac ;;
    esac
}

# the plain files: the data root and every core root under it, and the shared paper token folder
mapfile -t FILES < <( { find "${DATA}/trading" "${DATA}"/cores/*/trading -mindepth 4 -maxdepth 4 -path '*/token/*' \
                             \( -name token.txt -o -name oauth.json \) 2> /dev/null
                         [ -n "${WEBULL_OPENAPI_TOKEN_DIR:-}" ] && [ -e "${WEBULL_OPENAPI_TOKEN_DIR%/}/token.txt" ] && echo "${WEBULL_OPENAPI_TOKEN_DIR%/}/token.txt"
                       } | sort -u )
declare -A NEWEST=() OLDER=()
for f in "${FILES[@]}"; do
    [ -n "${f}" ] || continue
    r=$(record_of "${f}")
    if [ -z "${r}" ]; then echo "SKIP  ${f}: not a token file this tool knows"; continue; fi
    if [ "${r}" == "?" ]; then
        echo "SKIP  ${f}: WEBULL_OPENAPI_TOKEN_DIR's mode (paper or live) cannot be told from its path: give --token-dir-mode paper|live"
        continue
    fi
    if [ -L "${f}" ] || [ ! -f "${f}" ]; then echo "FAIL  ${f}: not a regular file (left as it is)"; continue; fi
    if [ -z "${NEWEST[${r}]:-}" ]; then NEWEST[${r}]=${f}
    elif [ "${f}" -nt "${NEWEST[${r}]}" ]; then OLDER[${r}]="${OLDER[${r}]:-} ${NEWEST[${r}]}"; NEWEST[${r}]=${f}
    else OLDER[${r}]="${OLDER[${r}]:-} ${f}"; fi
done
# leftovers of an interrupted write (token.txt.tmp, oauth.json.tmp.<pid>): may hold a token, shredded with the rest
mapfile -t TMPS < <(find "${DATA}/trading" "${DATA}"/cores/*/trading -mindepth 4 -maxdepth 4 -path '*/token/*' \
                         \( -name 'token.txt.tmp*' -o -name 'oauth.json.tmp*' \) -type f 2> /dev/null | sort -u)

if [ ${#NEWEST[@]} -eq 0 ] && [ ${#TMPS[@]} -eq 0 ]; then
    echo "nothing to migrate: no plain token file under ${DATA}${WEBULL_OPENAPI_TOKEN_DIR:+ or ${WEBULL_OPENAPI_TOKEN_DIR}}"
    exit 0
fi

# the store's password from the secrets database (never printed; the key tool drops it from its own environment)
if [ ${DRS} -eq 1 ] && [ -z "${OSA_KEYS_DB_PASSWORD:-}${OSA_KEYS_KEY_FILE:-}" ]; then
    set +u; source "${REPO}/automate/osa_keys.sh" osa-keys; set -u
    [ -n "${OSA_KEYS_DB_PASSWORD:-}" ] || echo "NOTE  no OSA_KEYS_DB_PASSWORD from the secrets database (record osa/keys/db): the key tool asks for the password"
fi
DB=$(ks path)
if [ ! -f "${DB}" ]; then
    if [ ${DRY} -eq 1 ]; then echo "DRY RUN  would make the key store ${DB} (key tool init)"
    elif [ -n "${OSA_KEYS_DB_PASSWORD:-}" ]; then
        ks init < /dev/null || { echo "FAIL  could not make the key store ${DB}"; exit 1; }
    else
        ks init < /dev/tty || { echo "FAIL  could not make the key store ${DB}"; exit 1; }
    fi
fi

rc=0
KEPT=0
for r in "${!NEWEST[@]}"; do
    f=${NEWEST[${r}]}
    if [ ${DRY} -eq 1 ]; then
        echo "DRY RUN  would import ${f} -> ${r}, read it back, compare, then shred it"
        for o in ${OLDER[${r}]:-}; do echo "DRY RUN  would shred the older copy ${o} (same record ${r}) after ${r} is verified, if it holds the same token$([ ${OLDSHRED} -eq 1 ] && echo ' (or any token: --shred-older)')"; done
        continue
    fi
    # a record that already holds a DIFFERENT token is never replaced unless --overwrite (a kept older copy, a second run)
    ks token verify "${r}" "${f}" > /dev/null 2>&1; vrc=$?
    if [ ${vrc} -eq 0 ]; then echo "      ${r} already holds the same token as ${f}"
    else
        st=$(ks token status "${r}" < /dev/null 2>&1); src=$?
        if [ ${src} -eq 0 ] && [ ${OVER} -eq 0 ]; then
            echo "FAIL  ${f} -> ${r}: the store already holds a different token (the file is left as it is; --overwrite replaces it)"; rc=1; continue
        fi
        out=$(ks token import "${r}" "${f}" 2>&1)
        if [ $? -ne 0 ]; then echo "FAIL  ${f} -> ${r}: ${out} (the file is left as it is)"; rc=1; continue; fi
        echo "      ${out}"
    fi
    if ! ks token verify "${r}" "${f}" > /dev/null 2>&1; then
        echo "FAIL  ${f} -> ${r}: the second read back differs (the file is left as it is)"; rc=1; continue
    fi
    if shred -u -z "${f}" && [ ! -e "${f}" ]; then echo "OK    ${f} -> ${r}: imported, verified, shredded"
    else echo "FAIL  ${f}: imported and verified, but shred failed: remove it by hand (shred -u -z)"; rc=1; continue; fi
    # an older copy: shredded only when it holds the token just verified (else another app's or an old token: kept)
    for o in ${OLDER[${r}]:-}; do
        if ks token verify "${r}" "${o}" > /dev/null 2>&1; then why="the same token as ${r}"
        elif [ ${OLDSHRED} -eq 1 ]; then why="differs from ${r} (--shred-older)"
        else
            echo "KEEP  ${o}: an older copy for ${r} holding a different token: left as it is (check it; --shred-older shreds it)"
            KEPT=1; continue
        fi
        if shred -u -z "${o}" && [ ! -e "${o}" ]; then echo "OK    ${o}: older copy, ${why}, shredded"
        else echo "FAIL  ${o}: shred failed"; rc=1; fi
    done
done
# the leftovers only once every token is safely in the store (a failed import keeps everything as it was)
for t in "${TMPS[@]}"; do
    [ -n "${t}" ] || continue
    if [ ${DRY} -eq 1 ]; then echo "DRY RUN  would shred the leftover ${t}"; continue; fi
    [ ${rc} -eq 0 ] || { echo "SKIP  ${t}: left as it is (a token above failed)"; continue; }
    if shred -u -z "${t}" && [ ! -e "${t}" ]; then echo "OK    ${t}: leftover shredded"; else echo "FAIL  ${t}: shred failed"; rc=1; fi
done
unset OSA_KEYS_DB_PASSWORD
[ ${KEPT} -eq 1 ] && [ ${rc} -eq 0 ] && { echo "KEPT  older copies that differ from the store are left (named above): exit 1"; rc=1; }
if [ ${DRY} -eq 1 ]; then echo "DRY RUN: nothing changed (run without --dry-run to migrate)"
elif [ ${rc} -eq 0 ]; then echo "done: the tokens are in ${DB}; check with: python3 -m osa_sip.keys token status webull/paper/token"
fi
exit ${rc}
