#!/bin/bash
#
# osa_key_files_migrate.sh - the ONE-TIME move of the plaintext key files into the encrypted secrets store (owner
# 12/10/2026: "Nothing can stay plain text for keys."). After it every key comes only from automate/drsecrets.sh (the
# EPDB database ~/.drsecrets/drtrade_secrets.ehd); the jobs refuse a plaintext key file with this command's name.
#
#   automate/osa_key_files_migrate.sh --dry-run     what it would do (prints names only, changes nothing)
#   automate/osa_key_files_migrate.sh               import, read back and compare, back up + fix the configs, shred
#   options: --data DIR        a data root whose cores/*/core.json may name an agent.key_file (repeatable; default
#                              $OSA_DATA or ~/osa_data, and ~/osa_public_data when it is there)
#            --shred-stale     also shred the stale plain copies it lists (webull.env~, *.bak*, *.plain*, ...): they
#                              are never imported (an old copy must not overwrite the current record); check them first
#            --overwrite       replace a record field that already holds a DIFFERENT value (default: refuse, keep the file)
#
# The plaintext key files (each value goes to the record and field the drsecrets map names: `drsecrets.sh groups`):
#   ~/.config/osa/<name>_api_key          one key: ANTHROPIC_API_KEY -> anthropic (osa/anthropic/ai/trader),
#                                         GEMINI_API_KEY -> gemini (osa/gemini/ai/trader), ...
#   agent.key_file in <data>/cores/*/core.json   the file is imported as the core's agent.key_env (default
#                                         ANTHROPIC_API_KEY); then the setting is removed from core.json (a backup
#                                         core.json.bak_keyfiles_<time> is kept next to it, same mode)
#                                         A key file outside ~/.config/osa and the data roots (e.g. another
#                                         program's shared key file) is imported but never shredded: a NOTE asks
#                                         the owner to remove it by hand
#   ~/.config/osa/secrets.env ($DRSECRETS_ENV), ~/.config/osa/news_keys.env ($OSA_NEWS_ENV), and webull.env /
#   ~/.finviz_auth when they hold NAME=value lines instead of a drsecrets loader: every NAME=value line
#   stale copies in ~/.config/osa (*.env~, *.env.bak*, *.env.plain*, *_api_key.*, ...) and ~/.finviz_auth.*: listed;
#                                         shredded only with --shred-stale
#
# Each file: every value written with epdb_auth_tool (--update-record, else --add-record; the value only on its
# standard input, never an argv, the environment of another process, a log or the screen), read back with --get-field
# and compared in memory, then the file is shredded (shred -u -z). A record that already holds the same value is only
# compared. Any failure leaves that file (and its config) as it is, named, exit 1. Writing needs the database's master
# key (DRSECRETS_KEY_SOURCE=master in drsecrets.conf: the workstation). At the end: `drsecrets.sh check` of each group
# it touched (names and set/missing only). Run it after the close (the AI cores' managers read the keys at start).
# Exit 0 done (or nothing to do), 1 a file failed (named), 64 usage / setup.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
set +x
umask 077
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DRY=0; STALE=0; OVER=0; DATAS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run|-n) DRY=1; shift ;;
        --shred-stale) STALE=1; shift ;;
        --overwrite) OVER=1; shift ;;
        --data) DATAS+=("$2"); shift 2 ;;
        -h|--help) sed -n '2,35p' "$0"; exit 0 ;;
        *) echo "usage: $0 [--dry-run] [--data DIR]... [--shred-stale] [--overwrite]" >&2; exit 64 ;;
    esac
done
if [ ${#DATAS[@]} -eq 0 ]; then
    DATAS=("${OSA_DATA:-${HOME}/osa_data}")
    [ -d "${HOME}/osa_public_data" ] && DATAS+=("${HOME}/osa_public_data")
fi
command -v shred > /dev/null || { echo "ERROR - shred (coreutils) not found" >&2; exit 64; }
command -v jq > /dev/null || { echo "ERROR - jq not found (core.json edits)" >&2; exit 64; }
CONF=${HOME}/.config/osa
DRS=${REPO}/automate/drsecrets.sh

# the drsecrets settings (no secrets): the tool, the database, the master key file
DRSECRETS_DIR=${DRSECRETS_DIR:-${HOME}/.drsecrets}
DRSECRETS_KEY_SOURCE=${DRSECRETS_KEY_SOURCE:-}
DRSECRETS_MASTER_KEY=${DRSECRETS_MASTER_KEY:-}
DRSECRETS_DB=${DRSECRETS_DB:-}
[ -f "${DRSECRETS_DIR}/drsecrets.conf" ] && source "${DRSECRETS_DIR}/drsecrets.conf"
DRSECRETS_DB=${DRSECRETS_DB:-${DRSECRETS_DIR}/drtrade_secrets.ehd}
EPDB=${EPDB_AUTH_TOOL:-$(command -v epdb_auth_tool 2> /dev/null || echo "${HOME}/bin/epdb_auth_tool")}
CAN_WRITE=0
if [ "${DRSECRETS_KEY_SOURCE:-master}" == "master" ] && [ -n "${DRSECRETS_MASTER_KEY}" ] && [ -f "${DRSECRETS_MASTER_KEY}" ] \
   && [ -f "${DRSECRETS_DB}" ] && [ -x "${EPDB}" ]; then CAN_WRITE=1; fi

# the map: NAME -> "record<TAB>field" (drsecrets.sh groups: the built-in map or DRSECRETS_DIR/drsecrets.map)
declare -A REC=() FLD=() GRP=()
while read -r g v f r; do
    [ -n "${g}" ] && [ "${g:0:1}" != "#" ] || continue
    REC[${v}]=${r}; FLD[${v}]=${f}; GRP[${v}]=${g}
done < <(DRSECRETS_DIR=${DRSECRETS_DIR} bash "${DRS}" groups 2> /dev/null | tr -s ' \t' ' ')
[ ${#REC[@]} -gt 0 ] || { echo "ERROR - no drsecrets map (${DRS} groups)" >&2; exit 64; }
# NAME -> its record, field and group (alpaca-paper: OSA_CORE_<CORE>_ALPACA_PAPER_KEY_ID / _SECRET -> alpaca/paper/<core>)
lookup() {
    local n=$1 core
    L_REC=""; L_FLD=""; L_GRP=""
    if [ -n "${REC[${n}]:-}" ]; then L_REC=${REC[${n}]}; L_FLD=${FLD[${n}]}; L_GRP=${GRP[${n}]}; return 0; fi
    if [[ ${n} =~ ^OSA_CORE_([A-Z0-9_]+)_ALPACA_PAPER_(KEY_ID|SECRET)$ ]]; then
        core=${BASH_REMATCH[1],,}
        L_REC="alpaca/paper/${core}"; L_GRP=alpaca-paper
        [ "${BASH_REMATCH[2]}" == "KEY_ID" ] && L_FLD=${FLD[OSA_CORE_*_ALPACA_PAPER_KEY_ID]:-2} || L_FLD=${FLD[OSA_CORE_*_ALPACA_PAPER_SECRET]:-3}
        return 0
    fi
    return 1
}

KEYNAME_RE='^[[:space:]]*(export[[:space:]]+)?[A-Z][A-Z0-9_]*[[:space:]]*='
# the NAMES of an env file's NAME=value lines with a value (never prints a value)
env_names() {
    local line k v
    while IFS= read -r line || [ -n "${line}" ]; do
        [[ ${line} =~ ^[[:space:]]*# ]] && continue
        [[ ${line} =~ ${KEYNAME_RE} ]] || continue
        line=${line#"${line%%[![:space:]]*}"}; line=${line#export }; line=${line#"${line%%[![:space:]]*}"}
        k=${line%%=*}; k=${k%"${k##*[![:space:]]}"}; v=${line#*=}
        v=${v#"${v%%[![:space:]]*}"}; v=${v%"${v##*[![:space:]]}"}
        [ -n "${v}" ] && echo "${k}"
    done < "$1"
    line=""; v=""
}
# the value of NAME in an env file, into the variable VAL (never printed)
env_value() {
    local f=$1 n=$2 line k v
    VAL=""
    while IFS= read -r line || [ -n "${line}" ]; do
        [[ ${line} =~ ^[[:space:]]*# ]] && continue
        [[ ${line} =~ ${KEYNAME_RE} ]] || continue
        line=${line#"${line%%[![:space:]]*}"}; line=${line#export }; line=${line#"${line%%[![:space:]]*}"}
        k=${line%%=*}; k=${k%"${k##*[![:space:]]}"}
        [ "${k}" == "${n}" ] || continue
        v=${line#*=}; v=${v#"${v%%[![:space:]]*}"}; v=${v%"${v##*[![:space:]]}"}
        if [ ${#v} -ge 2 ] && { [[ ${v} == \"*\" ]] || [[ ${v} == \'*\' ]]; }; then v=${v:1:${#v}-2}; fi
        VAL=${v}
    done < "${f}"
    line=""; v=""
}
# a one-key file's value into VAL (surrounding white space stripped)
file_value() {
    VAL=$(< "$1")
    VAL=${VAL#"${VAL%%[![:space:]]*}"}; VAL=${VAL%"${VAL##*[![:space:]]}"}
}

# store access (the master key; values only on epdb_auth_tool's standard input / captured output)
store_get() {          # store_get RECORD FIELD -> GOT ('' when none); 0 when the record is there
    GOT=$("${EPDB}" --key="${DRSECRETS_MASTER_KEY}" --non-interactive --get-field="$1:field$2" "${DRSECRETS_DB}" 2> /dev/null)
}
escape() { local s=$1; s=${s//\\/\\\\}; s=${s//$'\n'/\\n}; s=${s//$'\t'/\\t}; ESC=${s}; }
store_put() {          # store_put RECORD FIELD (value in VAL)
    escape "${VAL}"
    printf 'field%s=%s\n' "$2" "${ESC}" | "${EPDB}" --key="${DRSECRETS_MASTER_KEY}" --non-interactive \
        --update-record="$1" --record-fd=0 "${DRSECRETS_DB}" > /dev/null 2>&1 \
    || printf 'title=%s\nfield%s=%s\n' "$1" "$2" "${ESC}" | "${EPDB}" --key="${DRSECRETS_MASTER_KEY}" --non-interactive \
        --add-record="$1" --record-fd=0 "${DRSECRETS_DB}" > /dev/null 2>&1
    local rc=$?
    ESC=""
    return ${rc}
}
# import VAL as NAME: compare with the store, write when needed, read back and compare. 0 ok (prints a line, no value)
import_value() {
    local f=$1 n=$2
    lookup "${n}" || { echo "FAIL  ${f}: ${n} has no drsecrets record (add it to the drsecrets map: drsecrets.sh groups)"; return 1; }
    if [ -z "${VAL}" ]; then echo "SKIP  ${f}: ${n} is empty"; return 0; fi
    if [ ${DRY} -eq 1 ]; then
        echo "DRY RUN  would import ${n} from ${f} -> record ${L_REC} field ${L_FLD} (group ${L_GRP}), read it back, compare"
        TOUCHED[${L_GRP}]=1; return 0
    fi
    store_get "${L_REC}" "${L_FLD}"
    if [ -n "${GOT}" ] && [ "${GOT}" == "${VAL}" ]; then
        GOT=""; echo "      ${n}: record ${L_REC} already holds the same value (compared)"; TOUCHED[${L_GRP}]=1; return 0
    fi
    if [ -n "${GOT}" ] && [ ${OVER} -eq 0 ]; then
        GOT=""; echo "FAIL  ${f}: record ${L_REC} already holds a DIFFERENT ${n}: left as it is (check which is current; --overwrite replaces it)"
        return 1
    fi
    GOT=""
    store_put "${L_REC}" "${L_FLD}" || { echo "FAIL  ${f}: ${n} -> ${L_REC}: epdb_auth_tool could not write the record"; return 1; }
    store_get "${L_REC}" "${L_FLD}"
    if [ "${GOT}" != "${VAL}" ]; then GOT=""; echo "FAIL  ${f}: ${n} -> ${L_REC}: the read back differs"; return 1; fi
    GOT=""
    echo "      ${n} -> record ${L_REC} field ${L_FLD}: written, read back, equal"
    TOUCHED[${L_GRP}]=1
    return 0
}
shred_file() {
    if [ ${DRY} -eq 1 ]; then echo "DRY RUN  would shred ${1}"; return 0; fi
    if shred -u -z "$1" 2> /dev/null && [ ! -e "$1" ]; then echo "OK    $1: shredded"; return 0; fi
    echo "FAIL  $1: shred failed: remove it by hand (shred -u -z)"; return 1
}
is_loader() { grep -qE 'drsecrets\.sh|osa_keys\.sh' "$1" && ! grep -qE "${KEYNAME_RE}[[:space:]]*[^[:space:]]" "$1"; }

declare -A TOUCHED=() KEYFILES=() CFGS=() FOREIGN=()
# OSA's own folders (review 12/10 P4): a key file elsewhere (e.g. another program's shared key file, named by a
# core.json agent.key_file) is imported but never shredded: the owner removes it by hand once nothing else reads it
osa_owned() {
    local p d r
    p=$(realpath -m -- "$1" 2> /dev/null) || return 1
    for d in "${CONF}" "${DATAS[@]}"; do
        r=$(realpath -m -- "${d}" 2> /dev/null) || continue
        case "${p}" in "${r}"/*) return 0 ;; esac
    done
    return 1
}
rc=0

# 1. the files: one-key files (~/.config/osa/*_api_key and every agent.key_file), env files, stale copies
for f in "${CONF}"/*_api_key; do
    [ -e "${f}" ] || continue
    b=${f##*/}; KEYFILES[${f}]=${b^^}
done
for d in "${DATAS[@]}"; do
    for c in "${d}"/cores/*/core.json; do
        [ -f "${c}" ] || continue
        kf=$(jq -r '.agent.key_file // empty | strings' "${c}" 2> /dev/null)
        [ -n "${kf}" ] || continue
        ke=$(jq -r '.agent.key_env // empty | strings' "${c}" 2> /dev/null)
        [ "${kf:0:1}" == "~" ] && kf=${HOME}${kf:1}
        CFGS[${c}]=${kf}
        [ -e "${kf}" ] && KEYFILES[${kf}]=${ke:-ANTHROPIC_API_KEY}
    done
done
ENVFILES=()
for f in "${DRSECRETS_ENV:-${CONF}/secrets.env}" "${OSA_NEWS_ENV:-${CONF}/news_keys.env}"; do
    [ -f "${f}" ] && ENVFILES+=("${f}")
done
for f in "${CONF}/webull.env" "${HOME}/.finviz_auth"; do
    [ -f "${f}" ] || continue
    if is_loader "${f}" || [ -z "$(env_names "${f}")" ]; then echo "keep  ${f}: a drsecrets loader (no values)"
    else ENVFILES+=("${f}"); fi
done
STALES=()
for f in "${CONF}"/*.env~ "${CONF}"/*.env.bak* "${CONF}"/*.env.plain* "${CONF}"/*.env.orig "${CONF}"/*.env.save \
         "${CONF}"/*_api_key.* "${CONF}"/*_api_key~ "${HOME}"/.finviz_auth.* "${HOME}"/.finviz_auth~; do
    [ -f "${f}" ] || continue
    case "${f}" in
        *_api_key*) STALES+=("${f}") ;;
        *) if grep -qE "${KEYNAME_RE}[[:space:]]*[^[:space:]]" "${f}" && ! is_loader "${f}"; then STALES+=("${f}")
           else echo "keep  ${f}: no NAME=value line (a loader copy or settings)"; fi ;;
    esac
done

if [ ${#KEYFILES[@]} -eq 0 ] && [ ${#ENVFILES[@]} -eq 0 ] && [ ${#CFGS[@]} -eq 0 ] && [ ${#STALES[@]} -eq 0 ]; then
    echo "nothing to migrate: no plaintext key file in ${CONF}, no agent.key_file in ${DATAS[*]}"
    exit 0
fi
if [ ${CAN_WRITE} -eq 0 ]; then
    msg="the encrypted secrets store cannot be written here (needs DRSECRETS_KEY_SOURCE=master, DRSECRETS_MASTER_KEY and ${DRSECRETS_DB}; tool ${EPDB})"
    if [ ${DRY} -eq 1 ]; then echo "NOTE  ${msg}: the real run would stop"; else echo "ERROR - ${msg}: nothing changed" >&2; exit 64; fi
fi

# 2. one-key files
for f in "${!KEYFILES[@]}"; do
    n=${KEYFILES[${f}]}
    if [ -L "${f}" ] || [ ! -f "${f}" ]; then echo "FAIL  ${f}: not a regular file (left as it is)"; rc=1; continue; fi
    file_value "${f}"
    if import_value "${f}" "${n}"; then
        VAL=""
        if osa_owned "${f}"; then shred_file "${f}" || rc=1
        else
            FOREIGN[${f}]=1
            echo "NOTE  ${f}: imported, NOT shredded: it is outside OSA's folders (${CONF}, the data roots) and may be another" \
                 "program's key file: remove it by hand (shred -u -z) once nothing else reads it"
        fi
    else VAL=""; rc=1; fi
done
# 3. env files: every NAME=value line first, then the file
for f in "${ENVFILES[@]}"; do
    ok=1
    for n in $(env_names "${f}"); do
        env_value "${f}" "${n}"
        import_value "${f}" "${n}" || ok=0
        VAL=""
    done
    if [ ${ok} -eq 1 ]; then shred_file "${f}" || rc=1
    else echo "FAIL  ${f}: left as it is (a key above failed)"; rc=1; fi
done
# 4. the configs: agent.key_file out of each core.json, once its file is gone (backup first, same mode)
for c in "${!CFGS[@]}"; do
    kf=${CFGS[${c}]}
    if [ -e "${kf}" ] && [ ${DRY} -eq 0 ] && [ -z "${FOREIGN[${kf}]:-}" ]; then echo "FAIL  ${c}: agent.key_file ${kf} is still there: core.json left as it is"; rc=1; continue; fi
    if [ ${DRY} -eq 1 ]; then echo "DRY RUN  would back up ${c} and remove its agent.key_file (${kf})"; continue; fi
    bak=${c}.bak_keyfiles_$(date +%Y%m%d_%H%M%S)
    tmp=${c}.tmp_keyfiles.$$
    if cp -p "${c}" "${bak}" && cp -p "${c}" "${tmp}" && jq --indent 2 'del(.agent.key_file)' "${c}" > "${tmp}" && mv -f "${tmp}" "${c}"; then
        echo "OK    ${c}: agent.key_file removed (backup ${bak})"
    else rm -f "${tmp}"; echo "FAIL  ${c}: could not remove agent.key_file (left as it is)"; rc=1; fi
done
# 5. stale copies (never imported)
for f in "${STALES[@]}"; do
    if [ ${STALE} -eq 1 ]; then
        if [ ${rc} -ne 0 ] && [ ${DRY} -eq 0 ]; then echo "SKIP  ${f}: stale copy left as it is (a step above failed)"; continue; fi
        shred_file "${f}" || rc=1
    else
        echo "STALE ${f}: an old plaintext copy (not imported): check it, then rerun with --shred-stale (or shred -u -z it)"
    fi
done
# 6. the groups it touched, through the real loader (names and set/missing only)
if [ ${DRY} -eq 0 ] && [ ${#TOUCHED[@]} -gt 0 ]; then
    echo "check (automate/drsecrets.sh check ${!TOUCHED[*]}):"
    DRSECRETS_DIR=${DRSECRETS_DIR} bash "${DRS}" check "${!TOUCHED[@]}" 2>&1 | sed 's/^/      /'
fi
unset VAL GOT ESC
if [ ${DRY} -eq 1 ]; then echo "DRY RUN: nothing changed (run without --dry-run to migrate)"
elif [ ${rc} -eq 0 ]; then echo "done: no plaintext key file left; the jobs load the keys with automate/drsecrets.sh"
fi
exit ${rc}
