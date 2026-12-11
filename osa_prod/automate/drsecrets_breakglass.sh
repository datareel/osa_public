#!/bin/bash
#
# drsecrets_breakglass.sh - a manual unlock of a standby node's secrets for when the workstation (the trusted host that
# normally unlocks the nodes, drsecrets_remote_unlock.sh) is completely down (personal 12/01/2026: "use fcrypt to encrypt a
# copy of drsecrets unlock symmetric key and from a ~/bin script prompt for the decrypt password and unlock").
#
#   drsecrets_breakglass.sh setup NODE ...   ON THE WORKSTATION, interactive: asks once for the emergency password
#                                            (twice, at least 12 characters, never stored), fcrypt-encrypts each
#                                            node's unlock passphrase (~/.config/drsecrets/node_pass/<slot>.pass)
#                                            with it and puts the result on the node as
#                                            ~/.config/drsecrets/breakglass_<slot>.enc. Run it again to change the
#                                            password or after a node's passphrase changes.
#   drsecrets_breakglass.sh unlock           ON THE NODE, interactive (also ~/bin/drsecrets_unlock): fdecrypt asks for
#                                            the emergency password; the passphrase goes over a pipe to
#                                            "drsecrets.sh unlock" (DRSECRETS_KEY_PASSFILE=/dev/stdin), never to a
#                                            file; then "drsecrets.sh check webull" proves the database opens.
#
# What the node holds: its AES-encrypted RSA key (host_key.pem) and that key's passphrase fcrypt-encrypted under the
# emergency password. Neither opens anything without the password, which only personal knows.
# Exit 0 = done, 1 = failed, 64 = usage.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
umask 077
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
DS=${HERE}/drsecrets.sh
CMD=${1:-}; shift 2> /dev/null
case "${CMD}" in
setup)
    [ $# -gt 0 ] || { echo "usage: drsecrets_breakglass.sh setup NODE ..."; exit 64; }
    [ -t 0 ] || { echo "ERROR - setup asks for the emergency password: run it in a terminal"; exit 64; }
    PASSDIR=${DRSECRETS_NODE_PASS_DIR:-${HOME}/.config/drsecrets/node_pass}
    read -r -s -p "Emergency password (at least 12 characters): " p1; echo
    read -r -s -p "Again: " p2; echo
    [ "${p1}" = "${p2}" ] || { echo "ERROR - the two passwords differ"; exit 1; }
    [ ${#p1} -ge 12 ] || { echo "ERROR - at least 12 characters"; exit 1; }
    T=$(mktemp -d -p /dev/shm breakglass.XXXXXX) || exit 1
    trap 'shred -u "${T}"/* 2> /dev/null; rm -rf "${T}"' EXIT
    printf '%s\n' "${p1}" > "${T}/pw"; unset p1 p2
    rc=0
    for n in "$@"; do
        slot=$(ssh -o BatchMode=yes -n "$n" '~/git/osa_prod/automate/drsecrets.sh status 2>&1' | awk '/^slot:/ {print $2; exit}')
        pf=${PASSDIR}/${slot}.pass
        if [ -z "${slot}" ] || [ ! -r "${pf}" ]; then echo "FAIL  $n: slot '${slot}' has no passphrase file ${pf}"; rc=1; continue; fi
        if fcrypt --password-file="${T}/pw" --outfile="${T}/bg.enc" "${pf}" > /dev/null 2>&1 \
           && scp -q -o BatchMode=yes "${T}/bg.enc" "$n:.config/drsecrets/breakglass_${slot}.enc" \
           && ssh -o BatchMode=yes -n "$n" "chmod 600 ~/.config/drsecrets/breakglass_${slot}.enc; mkdir -p ~/bin; ln -sfn ~/git/osa_prod/automate/drsecrets_breakglass.sh ~/bin/drsecrets_unlock"; then
            echo "OK    $n (${slot}): ~/.config/drsecrets/breakglass_${slot}.enc; unlock there with: drsecrets_unlock"
        else
            echo "FAIL  $n (${slot}): encrypt or copy failed"; rc=1
        fi
        rm -f "${T}/bg.enc"
    done
    exit ${rc}
    ;;
unlock|"")
    [ "${CMD}" = unlock ] || [ "$(basename "$0")" = drsecrets_unlock ] || { sed -n '2,24p' "$0"; exit 64; }
    [ -t 0 ] || { echo "ERROR - unlock asks for the emergency password: run it in a terminal"; exit 64; }
    f=$(ls ~/.config/drsecrets/breakglass_*.enc 2> /dev/null | head -1)
    [ -n "${f}" ] || { echo "ERROR - no ~/.config/drsecrets/breakglass_*.enc (run setup from the workstation)"; exit 1; }
    echo "Unlocking this node's secrets with $(basename "${f}")"
    if fdecrypt --password --stdout "${f}" 2> /dev/tty | DRSECRETS_KEY_PASSFILE=/dev/stdin "${DS}" unlock \
       && "${DS}" check webull 2>&1 | grep -q ' set$'; then
        echo "OK - unlocked: the key is in the keyring and the secrets database opens"
        "${DS}" status | grep -E '^(key|locked):'
        exit 0
    fi
    echo "FAIL - wrong password, or the unlock failed (drsecrets.sh status)"; exit 1
    ;;
*) sed -n '2,24p' "$0"; exit 64 ;;
esac
