#!/bin/bash
#
# osa_setup.sh - set up a new OSA install from this checkout, the way the production server runs: the C++ build,
# the data folders, the production core, the readiness lineup, a check of the encrypted secrets store, a
# single-server node gate when the checkout has none, and a crontab made from the production template for this
# user's paths. Safe to run again: it never overwrites a file that exists (data, settings, crontab).
#
#   automate/setup/osa_setup.sh check                     what is installed and what is missing (changes nothing)
#   automate/setup/osa_setup.sh install [options]         set it up
#     --data DIR        the data root (default $OSAdata, else ~/osa_data)
#     --no-build        skip the C++ build (cpp/bin is already built)
#     --jobs N          build jobs (default: the CPU count)
#     --dry-run         say what it would do, change nothing
#
# After install: put the keys your jobs use into the encrypted secrets store (automate/drsecrets.sh, an EPDB database;
# no plaintext key file is ever read, owner 12/10/2026; docs/SETUP.md), review
# the crontab it wrote ($OSAetc/osa_setup/crontab.generated) and install it with `crontab FILE` (or merge it into
# yours), then run automate/osa_premarket_ready.sh. Paper and virtual trading only until you decide otherwise: the
# live switch stays off in the code.
#
# Docs: docs/SETUP.md (the essentials); the comprehensive guide is osa_public/docs/osa_setup.md.
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
CMD=${1:-}
[ $# -gt 0 ] && shift
DATA=${OSAdata:-${HOME}/osa_data}
BUILD=1
JOBS=$(nproc 2>/dev/null || echo 4)
DRY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --data) DATA=$2; shift 2 ;;
        --no-build) BUILD=0; shift ;;
        --jobs) JOBS=$2; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        *) echo "unknown option $1"; exit 64 ;;
    esac
done
case "${CMD}" in check|install) ;; *) sed -n '3,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 64 ;; esac

TALLY=$(mktemp "${TMPDIR:-/tmp}/osa_setup_XXXXXX")     # counts survive the steps that run in a pipe
trap 'rm -f -- "${TALLY}"' EXIT
say()  { echo "$*"; }
good() { echo ok >> "${TALLY}"; echo "ok      $*"; }
need() { echo missing >> "${TALLY}"; echo "missing $*"; }
do_() {             # run a step (or only show it on a dry run / a check)
    if [ "${CMD}" == "check" ] || [ ${DRY} -eq 1 ]; then echo "would:  $*"; return 0; fi
    eval "$@"
}
write_new() {       # write_new FILE MODE: stdin to FILE unless it exists
    local f=$1 mode=$2
    if [ -e "${f}" ]; then good "${f} (kept as it is)"; cat > /dev/null; return 0; fi
    if [ "${CMD}" == "check" ] || [ ${DRY} -eq 1 ]; then need "${f}"; cat > /dev/null; return 0; fi
    mkdir -p "$(dirname "${f}")"
    cat > "${f}"
    chmod "${mode}" "${f}"
    good "${f} written"
}

say "== OSA setup (${CMD}${DRY:+$([ ${DRY} -eq 1 ] && echo ', dry run')}) from ${REPO}, data ${DATA}"

# 1. tools
for t in git cmake make g++ python3 curl flock; do
    if command -v "${t}" > /dev/null 2>&1; then good "tool ${t}"; else need "tool ${t} (install it with your package manager)"; fi
done
command -v pkg-config > /dev/null 2>&1 && good "tool pkg-config" || need "tool pkg-config"
for m in libcurl libpcre2-8 expat libcrypto zlib cairo pangocairo; do      # cpp/CMakeLists.txt's libraries
    if pkg-config --exists "${m}" 2> /dev/null; then good "library ${m}"; else need "library ${m} (its -devel / -dev package)"; fi
done

# 2. the C++ build
if [ ${BUILD} -eq 1 ]; then
    if [ -x "${REPO}/cpp/bin/osa_core" ] && [ "${CMD}" == "check" ]; then
        good "cpp/bin built ($(ls "${REPO}/cpp/bin" | wc -l) programs)"
    else
        do_ "cmake -S '${REPO}/cpp' -B '${REPO}/cpp/build' > /dev/null && cmake --build '${REPO}/cpp/build' -j${JOBS} 2>&1 | tail -3"
    fi
fi

# 3. the generic stand-in for the production-only node gate (a single server). There is no plain-file secrets loader:
# automate/drsecrets.sh reads only the encrypted secrets store (owner 12/10/2026: nothing stays plain text for keys)
for pair in "drtrade_node_gate.sh:drtrade_node_gate_single.sh"; do
    dst=${REPO}/automate/${pair%%:*}; src=${REPO}/automate/setup/${pair#*:}
    if [ -e "${dst}" ]; then good "automate/${pair%%:*}"
    else do_ "cp -p '${src}' '${dst}' && chmod 755 '${dst}'"; [ "${CMD}" == "check" ] && need "automate/${pair%%:*} (install copies automate/setup/${pair#*:})"; fi
done

# 4. the data folders
export OSAdata=${DATA}
if [ -d "${DATA}" ]; then good "data root ${DATA}"
elif [ "${CMD}" == "check" ]; then need "data root ${DATA}"
else do_ "mkdir -p '${DATA}'"; fi
do_ "OSA_REPO='${REPO}' OSAdata='${DATA}' bash '${REPO}/bash/env/make_osa_dirs.sh' > /dev/null"
for d in trading cores etc/osa_ready logs var db screeners/sip/reports news; do
    [ -d "${DATA}/${d}" ] && good "${DATA}/${d}" || do_ "mkdir -p '${DATA}/${d}'"
done

# 5. the production core and the readiness lineup (no dev cores: add them with automate/osa_core.sh init NAME)
write_new "${DATA}/cores/registry.json" 644 <<'EOF'
{
  "cores": {
    "public": {"node": "", "owner": ""}
  },
  "production": "public",
  "version": 1
}
EOF
write_new "${DATA}/etc/osa_ready/dev_cores" 644 <<'EOF'
# the expected dev core lineup (readiness check 5): add the dev cores you run to "on", the ones you keep stopped to "off"
on:
off:
EOF

# 6. the encrypted secrets store (automate/drsecrets.sh; owner 12/10/2026: no plaintext key file). A plain key file
# from an older setup (the env files, *_api_key) is refused with the migration command.
DRS_DIR=${DRSECRETS_DIR:-${HOME}/.drsecrets}
if [ -f "${DRS_DIR}/drtrade_secrets.ehd" ]; then good "encrypted secrets store ${DRS_DIR}/drtrade_secrets.ehd"
else need "encrypted secrets store ${DRS_DIR}/drtrade_secrets.ehd (epdb_auth_tool --create-db, then a record per key: docs/SETUP.md)"; fi
for f in "${HOME}"/.config/osa/secrets.env "${HOME}"/.config/osa/news_keys.env "${HOME}"/.config/osa/*_api_key; do    # plain-key-refusal
    [ -e "${f}" ] && need "no plaintext key file: ${f} is refused (automate/osa_key_files_migrate.sh --dry-run, then without)"
done

# 7. the crontab from the production template, for this user's paths
TEMPLATE=${REPO}/automate/osa_models_prod.crontab
OUT=${DATA}/etc/osa_setup/crontab.generated
if [ -f "${TEMPLATE}" ]; then
    # the template's own home: the folder in front of /git/osa_prod/automate/ in its first job line
    src_home=$(grep -o '[^ :=]*/git/osa_prod/automate/' "${TEMPLATE}" | head -1 | sed 's#/git/osa_prod/automate/$##')
    if [ -z "${src_home}" ]; then
        need "crontab: no /git/osa_prod/automate/ path in ${TEMPLATE}"
    else
        sed -e "s#${src_home}/git/osa_prod#${REPO}#g" -e "s#${src_home}/osa_data#${DATA}#g" -e "s#${src_home}#${HOME}#g" \
            -e 's#^OSA_QUOTA_CORE=.*#OSA_QUOTA_CORE=#' "${TEMPLATE}" | write_new "${OUT}" 644
    fi
else
    need "the crontab template ${TEMPLATE}"
fi

# 8. what is left for the owner
ok=$(grep -c '^ok' "${TALLY}"); missing=$(grep -c '^missing' "${TALLY}")
say ""
say "== ${ok} ok, ${missing} missing"
if [ "${CMD}" == "install" ] && [ ${DRY} -eq 0 ]; then
    say "Next:"
    say "  1. put your keys in the encrypted secrets store (docs/SETUP.md), then: automate/drsecrets.sh check"
    say "  2. review ${OUT}, then install it: crontab ${OUT}   (or merge its OSA block into your crontab)"
    say "  3. automate/osa_premarket_ready.sh   (the readiness check)"
    say "  4. the trading settings start at the code defaults: review them with cpp/bin/osa_settings (paper / virtual only)"
fi
[ "${CMD}" == "check" ] && [ ${missing} -gt 0 ] && exit 1
exit 0
