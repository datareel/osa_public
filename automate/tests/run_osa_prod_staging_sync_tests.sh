#!/bin/bash
# osa_prod_staging_sync.sh on a made-up PROD repo and name list (scratch only): names replaced, the node map
# (docs/standby_nodes.md, through the repo's own osa_prod_staging.exclude) left out, a name left refused, a binary
# refused, a group-readable list refused, the dry run writes nothing; a second --names list, the internal-only exclude
# list, the leak patterns (/homeN/ path, public IPv4, gmail.com), --check-tree, the owner record, live keys and throttles.
# Publish check blind spots (follow-up P2): name case, Latin-1 files, file/folder names, symlinks, escaped /homeN/, gzip
# and zip contents, unknown archives, executables and binaries refused; clean PNG and Latin-1 text pass. The P1 core.* case.
# 12/11: infrastructure names and bare /homeN mounts by pattern; the narrowed binary allow-list.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
W=$(mktemp -d); trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
ok() { echo "ok   $1"; pass=$((pass + 1)); }
no() { echo "FAIL $1"; fail=$((fail + 1)); }
mkdir -p ${W}/prod/automate ${W}/pub/automate ${W}/pub/osa_prod
git -C ${W}/prod init -q && git -C ${W}/prod config user.email t@t && git -C ${W}/prod config user.name t
printf 'core OWNERX on HOSTY\n' > ${W}/prod/a.txt; printf 'x\n' > ${W}/prod/automate/drsecrets.sh
mkdir -p ${W}/prod/docs; printf 'host 192.0.2.10\n' > ${W}/prod/docs/standby_nodes.md
printf '| a.md | a |\n| standby_nodes.md | the nodes |\n' > ${W}/prod/docs/README.md
git -C ${W}/prod add -A && git -C ${W}/prod commit -qm one
cp ${HERE}/automate/osa_prod_staging_sync.sh ${HERE}/automate/osa_publish_check.py ${HERE}/automate/osa_prod_staging.exclude ${W}/pub/automate/
printf '# test\nOWNERX\tpersonal\nHOSTY\tprimary-host\n' > ${W}/names; chmod 600 ${W}/names
S=${W}/pub/automate/osa_prod_staging_sync.sh
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && [ ! -e ${W}/pub/osa_prod/a.txt ] && ok "dry run writes nothing" || no "dry run"
git -C ${W}/pub init -q
${S} --run --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && [ "$(cat ${W}/pub/osa_prod/a.txt)" = "core personal on primary-host" ] \
    && [ ! -e ${W}/pub/osa_prod/automate/drsecrets.sh ] && ok "names replaced, drsecrets.sh left out" || no "replace: $(cat ${W}/o)"
[ ! -e ${W}/pub/osa_prod/docs/standby_nodes.md ] && ! grep -q standby_nodes ${W}/pub/osa_prod/docs/README.md \
    && grep -q "a.md" ${W}/pub/osa_prod/docs/README.md && ok "node map docs/standby_nodes.md left out" || no "node map"
printf 'OWNERX\t\n' > ${W}/bad; chmod 600 ${W}/bad
printf 'OWN\tOWNERX-again\n' > ${W}/loop; chmod 600 ${W}/loop
${S} --prod ${W}/prod --names ${W}/loop > ${W}/o 2>&1; [ $? -eq 1 ] && grep -q "still holds a listed name" ${W}/o && ok "a name left after the rules: refused" || no "left: $(cat ${W}/o)"
chmod 644 ${W}/names
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1; [ $? -eq 1 ] && grep -q "owner-only" ${W}/o && ok "a list others can read: refused" || no "mode"
chmod 600 ${W}/names
# live keys (12/10/2026): no source switch and no owner's record any more; an old OWNER_EXCEPTION_*.md, should one
# appear, is left out without refusing the copy; the throttle defaults turn to the published ones (PROD_LIMITS false);
# AI_CORES_MAY_TRADE_LIVE copied as it is; <!-- private --> blocks stripped
mkdir -p ${W}/prod/cpp/osa_keys ${W}/prod/cpp/osa_trader ${W}/prod/docs
printf 'record, tag owner-trade-key-exception-20990101\n' > ${W}/prod/OWNER_EXCEPTION_TRADE_KEYS.md
printf 'inline constexpr bool PROD_LIMITS = true;\ninline constexpr bool AI_CORES_MAY_TRADE_LIVE = true;\n' > ${W}/prod/cpp/osa_trader/live_switch.h
printf 'keys\n<!-- private -->\nthe record, tag owner-trade-key-exception-20990101\n<!-- /private -->\nend\n' > ${W}/prod/docs/keys.md
git -C ${W}/prod add -A && git -C ${W}/prod commit -qm keys
${S} --run --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && [ ! -e ${W}/pub/osa_prod/OWNER_EXCEPTION_TRADE_KEYS.md ] \
    && grep -qx 'inline constexpr bool AI_CORES_MAY_TRADE_LIVE = true;' ${W}/pub/osa_prod/cpp/osa_trader/live_switch.h \
    && grep -qx 'inline constexpr bool PROD_LIMITS = false;' ${W}/pub/osa_prod/cpp/osa_trader/live_switch.h \
    && [ "$(cat ${W}/pub/osa_prod/docs/keys.md)" = "$(printf 'keys\nend')" ] \
    && ok "live keys: an old record left out (not refused), published throttles, AI flag copied, private block stripped" || no "live keys: $(cat ${W}/o)"
printf 'inline constexpr bool PROD_LIMITS = maybe;\ninline constexpr bool AI_CORES_MAY_TRADE_LIVE = true;\n' > ${W}/prod/cpp/osa_trader/live_switch.h
git -C ${W}/prod commit -qam sw
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1; [ $? -eq 1 ] && grep -q "PROD_LIMITS = false" ${W}/o && ok "throttle defaults not turned to the published ones: refused" || no "limits: $(cat ${W}/o)"
printf 'inline constexpr bool PROD_LIMITS = true;\ninline constexpr bool AI_CORES_MAY_TRADE_LIVE = true;\n' > ${W}/prod/cpp/osa_trader/live_switch.h
git -C ${W}/prod commit -qam sw2
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && ok "the record retired: no tag check refuses the copy" || no "no tag check: $(cat ${W}/o)"
printf '\177ELF....' > ${W}/prod/prog; git -C ${W}/prod add prog && git -C ${W}/prod commit -qm bin
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1; [ $? -eq 1 ] && grep -q "REFUSED binary prog" ${W}/o && ok "a binary: refused" || no "binary"
git -C ${W}/prod rm -q prog && git -C ${W}/prod commit -qm nobin
# a second list: both lists applied
printf 'core OWNERX on HOSTY at SITEZ\n' > ${W}/prod/a.txt; git -C ${W}/prod commit -qam two
printf 'SITEZ\texample-site\n' > ${W}/names2; chmod 600 ${W}/names2
${S} --run --prod ${W}/prod --names ${W}/names --names ${W}/names2 > ${W}/o 2>&1 \
    && [ "$(cat ${W}/pub/osa_prod/a.txt)" = "core personal on primary-host at example-site" ] && ok "two --names lists" || no "two lists: $(cat ${W}/o)"
# the internal-only exclude list: the file and its README.md index row left out
mkdir -p ${W}/prod/docs; printf 'internal\n' > ${W}/prod/docs/nodes.md; printf '| nodes.md | the nodes |\n| other.md | x |\n' > ${W}/prod/docs/README.md
git -C ${W}/prod add -A && git -C ${W}/prod commit -qm docs
printf '# test\ndocs/nodes.md\n' > ${W}/pub/automate/osa_prod_staging.exclude
${S} --run --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && [ ! -e ${W}/pub/osa_prod/docs/nodes.md ] \
    && [ "$(cat ${W}/pub/osa_prod/docs/README.md)" = "| other.md | x |" ] && ok "exclude list: file and index row left out" || no "exclude: $(cat ${W}/o)"
printf '../x\n' > ${W}/pub/automate/osa_prod_staging.exclude
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1; [ $? -eq 64 ] && grep -q "bad path" ${W}/o && ok "exclude list: a path out of the copy refused" || no "exclude path"
rm -f ${W}/pub/automate/osa_prod_staging.exclude
# P1 (follow-up 12/10): a tracked osa_prod file its own .gitignore matches (core.* is for core dumps) is still staged
mkdir -p ${W}/prod/fixtures/cores/x; printf '{}\n' > ${W}/prod/fixtures/cores/x/core.json; printf 'core.*\n' > ${W}/prod/.gitignore
git -C ${W}/prod add .gitignore && git -C ${W}/prod add -f fixtures/cores/x/core.json && git -C ${W}/prod commit -qm ignored
${S} --run --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && git -C ${W}/pub ls-files --error-unmatch osa_prod/fixtures/cores/x/core.json >/dev/null 2>&1 \
    && [ "$(git -C ${W}/pub ls-files osa_prod | wc -l)" -eq "$(find ${W}/pub/osa_prod -type f | wc -l)" ] \
    && ok "a tracked file the copy's .gitignore matches is staged (staged count = copied count)" || no "ignored file: $(cat ${W}/o)"
# leak patterns: refused by kind, the value never printed
# (made at run time, so this file itself passes --check-tree)
for leak in "/home$((3 + 4))/someone/x" "203.0.$((100 + 14)).9" "jane.doe@$(echo gmail).com"; do
    printf 'x %s\n' "${leak}" > ${W}/prod/a.txt; git -C ${W}/prod commit -qam leak
    ${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1; rc=$?
    [ ${rc} -eq 1 ] && grep -q "REFUSED a.txt holds a" ${W}/o && ! grep -q -F "${leak}" ${W}/o && ok "leak pattern refused, not printed (${leak%%[0-9@]*}...)" || no "leak ${rc}: $(cat ${W}/o)"
done
printf 'x 127.0.0.1 192.0.2.7 /home/user/git someone@imap.gmail.com\n' > ${W}/prod/a.txt; git -C ${W}/prod commit -qam fine
${S} --prod ${W}/prod --names ${W}/names > ${W}/o 2>&1 && ok "loopback, TEST-NET, /home/user and placeholder mail are fine" || no "fine: $(cat ${W}/o)"
# --check-tree: the whole public tree, git files only
git -C ${W}/pub add -A >/dev/null 2>&1
${S} --check-tree ${W}/pub --names ${W}/names > ${W}/o 2>&1 && ok "--check-tree: a clean tree" || no "check clean: $(cat ${W}/o)"
printf 'by OWNERX\n' > ${W}/pub/b.txt; git -C ${W}/pub add b.txt
${S} --check-tree ${W}/pub --names ${W}/names > ${W}/o 2>&1; [ $? -eq 1 ] && grep -q "REFUSED b.txt holds a listed name (rule 1)" ${W}/o \
    && ! grep -q OWNERX ${W}/o && ok "--check-tree: a listed name refused by rule number" || no "check name: $(cat ${W}/o)"
git -C ${W}/pub rm -q --cached b.txt; rm -f ${W}/pub/b.txt
# P2 (follow-up 12/10): the publish check's blind spots; each case added to the index, checked, then removed
P=${W}/pub
refused() {  # refused WHAT PATH... : --check-tree refuses (rc 1, the REFUSED line names the first path), value not printed
    local what=$1; shift
    git -C ${P} add -f -- "$@" >/dev/null 2>&1
    ${S} --check-tree ${P} --names ${W}/names > ${W}/o 2>&1; local rc=$?
    [ ${rc} -eq 1 ] && grep '^REFUSED' ${W}/o | grep -q -F "$(printf '%s' "$1" | sed 's/[Oo][Ww][Nn][Ee][Rr][Xx]/<rule 1>/; s|/.*||')" && ! grep -q -i OWNERX ${W}/o && ok "check: ${what} refused" || no "check ${what} (${rc}): $(cat ${W}/o)"
    git -C ${P} rm -rq --cached -- "$@" >/dev/null 2>&1; rm -rf -- "${@/#/${P}/}"
}
passes() {
    local what=$1; shift
    git -C ${P} add -f -- "$@" >/dev/null 2>&1
    ${S} --check-tree ${P} --names ${W}/names > ${W}/o 2>&1 && ok "check: ${what} passes" || no "check ${what}: $(cat ${W}/o)"
    git -C ${P} rm -rq --cached -- "$@" >/dev/null 2>&1; rm -rf -- "${@/#/${P}/}"
}
printf 'by ownerx\n' > ${P}/c.txt; refused "a name in another letter case" c.txt
printf 'by OWNERX \xe9t\xe9\n' > ${P}/c.txt; refused "a name in a Latin-1 (not UTF-8) file" c.txt
mkdir -p ${P}/OwnerX_dir; printf 'x\n' > ${P}/OwnerX_dir/f.txt; refused "a name in a folder name (masked)" OwnerX_dir/f.txt; grep -q "REFUSED folder <rule 1>_dir/" ${W}/o || no "folder name not masked"
printf 'x\n' > ${P}/notes_OWNERX.txt; refused "a name in a file name" notes_OWNERX.txt
ln -s /etc/hostname ${P}/link; refused "a symlink" link
printf '{"p": "\\/home%d\\/someone"}\n' $((3 + 4)) > ${P}/c.json; refused "a JSON-escaped /homeN/ path" c.json
printf 'u=%%2Fhome%d%%2Fsomeone\n' $((3 + 4)) > ${P}/c.txt; refused "a URL-encoded /homeN/ path" c.txt
printf 'by OWNERX\n' | gzip > ${P}/c.txt.gz; refused "a name inside a gzip file" c.txt.gz
( cd ${W} && printf 'by OWNERX\n' > m.txt && python3 -c 'import zipfile,sys; z=zipfile.ZipFile(sys.argv[1],"w",zipfile.ZIP_DEFLATED); z.write("m.txt"); z.close()' ${P}/c.npz ); refused "a name inside a zip member" c.npz
printf 'x\n' | bzip2 > ${P}/c.bz2; refused "an unknown archive kind (bzip2)" c.bz2
printf 'MZ\x90\x00\x03\x00\x00\x00' > ${P}/c.exe; refused "a PE executable" c.exe
printf '\x00\x01\x02\x03\x04\x05\xfe\xff' > ${P}/c.dat; refused "a binary file of an unknown kind" c.dat
printf '\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\x00\x00\x00\x01' > ${P}/c.png; passes "a clean PNG image" c.png
printf 'ok \xe9t\xe9 caf\xe9\n' > ${P}/c.txt; passes "a clean Latin-1 text file" c.txt
# 12/11 (release gate, infra): private infrastructure names and bare /homeN mounts refused by pattern (no name list
# needed), any letter case; the generic placeholders pass. Values made at run time so this file passes --check-tree.
for infra in "prod-$(echo git)/master" "Do-$(echo Git)" "the $(echo Lin)ode node" "$(echo HOST)GATOR upload" "$(echo digital)ocean" \
             "dr$(echo trader)-x" "for m in / /home$((3 + 1)); do"; do
    printf 'x %s\n' "${infra}" > ${P}/c.txt; refused "an infrastructure name or mount (${infra:0:12}...)" c.txt
done
printf 'git@git-server:x/y origin/master the backup node your web host /data /home/user\n' > ${P}/c.txt; passes "the infra placeholders" c.txt
# 12/11: the binary allow-list narrowed to the kinds the tree holds
printf '\xff\xd8\xff\xe0\x00\x10JFIF\x00' > ${P}/c.jpg; refused "a JPEG (not a kind the tree holds)" c.jpg
printf 'x\n' | gzip > ${P}/c.dat; refused "a gzip file without a .gz name" c.dat
( cd ${W} && printf 'x\n' > m.txt && python3 -c 'import zipfile,sys; z=zipfile.ZipFile(sys.argv[1],"w"); z.write("m.txt"); z.close()' ${P}/c.zip ); refused "a zip other than .npz" c.zip
printf '%%PDF-1.4\x00\x01\x02\x03\x04\x05\xfe\xff' > ${P}/c.bin; refused "PDF bytes without a .pdf name" c.bin
printf 'abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnopqrstuvwxyz\xff\x00\n' > ${P}/c.txt; refused "mostly-text with a NUL outside tests/" c.txt
mkdir -p ${P}/tests; printf 'abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnopqrstuvwxyz\xff\x00\n' > ${P}/tests/c.txt; passes "mostly-text test data under tests/" tests/c.txt
printf '\x00\x00\x01\x00\x01\x00\x10\x10' > ${P}/c.ico; passes "an ICO favicon" c.ico
echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
