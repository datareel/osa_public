#!/bin/bash
#
# osa_prod_staging_sync.sh - refresh the PROD staging area osa_public/osa_prod from osa_prod's master (the owner,
# 11/21/2026: "a copy of the PROD code goes under ~/git/osa_public/osa_prod", "that is the prod staging area"), with
# the names that never go into a published copy replaced first (the owner: "create an exclude name list for
# publication"). DRY RUN unless --run.
#
#   automate/osa_prod_staging_sync.sh [--run] [--prod DIR] [--ref REF] [--names FILE]...
#   automate/osa_prod_staging_sync.sh --check-tree DIR [--names FILE]...
#     --prod    the osa_prod checkout to copy from (default ~/git/osa_prod, the production checkout; never written)
#     --ref     the commit to copy (default its $OSA_GIT_REMOTE/master, else origin/master, else its first remote's
#               master, else master)
#     --names   the private name list (default ~/.config/osa/publish_names.list, owner-only: it holds the names):
#               "FROM<TAB>TO" a line, # comments; applied longest FROM first to every copied text file. Give
#               --names more than once for more lists (all applied together; given lists replace the default)
#     --check-tree  check only, no copy: automate/osa_publish_check.py over DIR's git files (the whole public tree:
#               a listed name or a leak pattern anywhere is REFUSED)
#
# Steps: git archive of REF into a scratch folder; osa_prod's site/ folder is left out (REFUSED if it is still there); the files osa_public keeps its own of are left out
# (automate/drsecrets.sh, automate/drtrade_node_gate.sh); osa_prod's internal-only files listed in
# automate/osa_prod_staging.exclude are left out (with their "| name |" row in that folder's README.md);
# osa_prod/README_osa_prod.md is kept; osa_prod's private
# repository notes (NOTICE "PRIVATE REPOSITORY" block, the <!-- private --> blocks of every Markdown file) are stripped;
# an owner's exception record, should one ever appear, is left out (REFUSED otherwise); the live key switches stay as
# osa_prod has them (12/10/2026: the published code may accept live keys from the encrypted store for the user's own
# account; live trading stays off by default behind the runtime live switch) and the throttle defaults are turned to
# the published ones (live_switch.h PROD_LIMITS false, REFUSED otherwise); the private AI
# prompts and core presets are swapped for osa_prod's generic examples (prompts.public/, core_presets.public.json,
# REFUSED if a real one would stay); every FROM of the list
# replaced; REFUSED if any FROM is still in the copy, or a file is a binary (ELF), or automate/osa_publish_check.py
# finds a leak pattern (a /homeN path or mount, an infrastructure name, a public IPv4 or gmail.com address); then (--run) osa_prod/ is replaced
# with the copy and staged (git add -f, REFUSED unless every copied file is staged), never committed or pushed here. Exit 0 done / dry run fine, 1 refused, 64 options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PROD=${HOME}/git/osa_prod
REF=""
NAMES=()
CHECK=""
RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --run) RUN=1; shift ;;
        --prod) PROD=$2; shift 2 ;;
        --ref) REF=$2; shift 2 ;;
        --names) NAMES+=("$2"); shift 2 ;;
        --check-tree) CHECK=$2; shift 2 ;;
        *) echo "usage: $0 [--run] [--prod DIR] [--ref REF] [--names FILE]... | --check-tree DIR [--names FILE]..." >&2; exit 64 ;;
    esac
done
[ ${#NAMES[@]} -eq 0 ] && NAMES=("${HOME}/.config/osa/publish_names.list")
for f in "${NAMES[@]}"; do
    [ -f "${f}" ] || { echo "ERROR - no name list ${f} (FROM<TAB>TO a line)" >&2; exit 1; }
    case "$(stat -c %a "${f}")" in 600|400) ;; *) echo "ERROR - ${f} must be owner-only (chmod 600)" >&2; exit 1 ;; esac
done
CHECKER=${HERE}/automate/osa_publish_check.py
[ -f "${CHECKER}" ] || { echo "ERROR - no ${CHECKER}" >&2; exit 64; }
[ -n "${CHECK}" ] && { python3 "${CHECKER}" --git "${CHECK}" "${NAMES[@]}"; exit $?; }
[ -d "${PROD}/.git" ] || { echo "ERROR - ${PROD} is not a git checkout" >&2; exit 64; }
if [ -z "${REF}" ]; then
    for r in ${OSA_GIT_REMOTE:-} origin $(git -C "${PROD}" remote | head -n 1); do
        REF=$(git -C "${PROD}" rev-parse --verify -q "${r}/master") && break
    done
    [ -n "${REF}" ] || REF=$(git -C "${PROD}" rev-parse --verify -q master)
fi
SHORT=$(git -C "${PROD}" rev-parse --short "${REF}") || exit 64
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_prod_staging.XXXXXX")
trap 'rm -rf "${W}"' EXIT
git -C "${PROD}" archive "${REF}" | tar -x -C "${W}" || { echo "ERROR - git archive of ${REF} failed" >&2; exit 1; }
# osa_prod/site/ is private to osa_prod (the owner, 12/10/2026): its code, examples and docs never go into the public copy
find "${W}" -mindepth 1 -maxdepth 1 -iname site -exec rm -rf {} +   # site, Site, SITE, or a link of that name
for f in automate/drsecrets.sh automate/drtrade_node_gate.sh; do [ -e "${W}/${f}" ] && unlink "${W}/${f}"; done
# defensive (the owner's exception record is retired, 12/10/2026): an old OWNER_EXCEPTION_*.md is left out if present
for f in "${W}"/OWNER_EXCEPTION_*.md; do [ -e "${f}" ] && unlink "${f}"; done
# osa_prod's internal-only files (release gate 12/10/2026: host names, addresses and node keys of the live nodes):
# automate/osa_prod_staging.exclude, one path a line (# comments); each one's "| name |" index row goes too
if [ -f "${HERE}/automate/osa_prod_staging.exclude" ]; then
    while IFS= read -r f; do
        case "${f}" in ''|'#'*) continue ;; /*|*..*) echo "ERROR - bad path in osa_prod_staging.exclude: ${f}" >&2; exit 64 ;; esac
        rm -rf "${W:?}/${f}"
        idx=${W}/$(dirname "${f}")/README.md
        b=$(basename "${f}" | sed 's/[.]/[.]/g')
        [ -f "${idx}" ] && sed -i "/^| ${b} |/d" "${idx}"
    done < "${HERE}/automate/osa_prod_staging.exclude"
fi
# Live broker keys and live trading (12/10/2026, handoff "live keys and safeguards"): the published code accepts live
# keys from the encrypted store for the user's own account (the same setup as OCA and OOA: no source switch and no
# owner's exception record; the gates are the store, the primary node and the live switch). Live trading stays off by default (the runtime live switch,
# cpp/osa_trader/live_switch.h, off until the user turns it on with a typed confirm). The throttle defaults: osa_prod's
# production numbers are turned to the published ones (PROD_LIMITS false), REFUSED otherwise.
LS="${W}/cpp/osa_trader/live_switch.h"
[ -f "${LS}" ] && sed -i 's/^inline constexpr bool PROD_LIMITS = true;/inline constexpr bool PROD_LIMITS = false;/' "${LS}"
if [ -f "${LS}" ] && ! grep -q '^inline constexpr bool PROD_LIMITS = false;' "${LS}"; then
    echo "REFUSED - the public copy must have PROD_LIMITS = false (cpp/osa_trader/live_switch.h: the published throttles)" >&2; exit 1
fi
# (AI_CORES_MAY_TRADE_LIVE, open question 8.1, is copied as osa_prod has it: Option B true since 12/10/2026; Option A is that one line false)
[ -f "${HERE}/osa_prod/README_osa_prod.md" ] && cp -p "${HERE}/osa_prod/README_osa_prod.md" "${W}/"
# osa_prod is a private repository (the owner, 12/09): its NOTICE "PRIVATE REPOSITORY" block and the <!-- private -->
# blocks of every Markdown file never go into the public copy; REFUSED if one is still there after the strip
[ -f "${W}/NOTICE" ] && sed -i '/^PRIVATE REPOSITORY$/,/^$/d' "${W}/NOTICE"
find "${W}" -name '*.md' -exec sed -i '/^<!-- private -->$/,/^<!-- \/private -->$/d' {} +
if grep -q -x -e 'PRIVATE REPOSITORY' "${W}/NOTICE" 2>/dev/null || grep -rq --include='*.md' -F -e '<!-- private -->' "${W}" 2>/dev/null; then
    echo "REFUSED - the private repository notes are still in the copy's NOTICE or a Markdown file" >&2; exit 1
fi
# OSA's AI prompt policies and core presets are private (the owner, 12/09): the copy gets the generic examples osa_prod
# keeps beside them (prompts.public/, core_presets.public.json); REFUSED when a prompt has no example or a real prompt
# or the real presets would still be anywhere in the copy
python3 - "${W}" <<'EOF' || exit 1
import json, os, shutil, sys
root = sys.argv[1]
bad = 0
real = []
for d in ('cpp/osa_trader/prompts', 'python/osa_screener/prompts'):
    D, P = os.path.join(root, d), os.path.join(root, d + '.public')
    if not os.path.isdir(D):
        continue
    for n in sorted(os.listdir(D)):
        if n.endswith('.md') and n != 'README.md':
            real.append((d + '/' + n, open(os.path.join(D, n)).read().rstrip('\n')))
    if not os.path.isdir(P):
        print('REFUSED %s has no %s.public examples' % (d, d)); bad += 1; continue
    for name, _ in real:
        if name.startswith(d + '/') and not os.path.isfile(os.path.join(P, os.path.basename(name))):
                print('REFUSED %s has no example in %s.public' % (name, d)); bad += 1
    shutil.rmtree(D)
    shutil.move(P, D)
presets = None
pre = os.path.join(root, 'cpp/osa_cores/core_presets.json')
pub = os.path.join(root, 'cpp/osa_cores/core_presets.public.json')
if os.path.isfile(pre):
    presets = json.load(open(pre))
    if not os.path.isfile(pub):
        print('REFUSED cpp/osa_cores/core_presets.json has no core_presets.public.json example'); bad += 1
    else:
        os.replace(pub, pre)
for dirpath, dirs, names in os.walk(root):
    for n in names:
        f = os.path.join(dirpath, n)
        if os.path.islink(f):
            continue
        try:
            text = open(f, encoding='utf-8').read()
        except (UnicodeDecodeError, OSError):
            continue
        rel = os.path.relpath(f, root)
        for name, body in real:
            if body and body in text:
                print('REFUSED %s holds the real prompt %s' % (rel, name)); bad += 1
        if presets is not None and n.endswith('.json'):
            try:
                if json.loads(text) == presets:
                    print('REFUSED %s holds the real core presets' % rel); bad += 1
            except ValueError:
                pass
print('private: %d prompts and %s swapped for the generic examples' % (len(real), 'the core presets' if presets is not None else 'no presets'))
sys.exit(1 if bad else 0)
EOF
python3 - "${W}" "${NAMES[@]}" <<'EOF' || exit 1
import os, sys
root = sys.argv[1]
rules = []
for names in sys.argv[2:]:
    for line in open(names, encoding='utf-8'):
        line = line.rstrip('\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if '\t' not in line:
            sys.exit('ERROR - a name list line without a TAB (a line of %d characters)' % len(line))
        a, b = line.split('\t', 1)
        if a:
            rules.append((a, b))
rules.sort(key=lambda r: (-len(r[0]), r[0]))
changed = left = binary = 0
for d, _, files in os.walk(root):
    for f in files:
        p = os.path.join(d, f)
        if os.path.islink(p):
            continue
        with open(p, 'rb') as h:
            raw = h.read()
        if raw[:4] == b'\x7fELF':
            print('REFUSED binary %s' % os.path.relpath(p, root)); binary += 1; continue
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            continue                                   # not text: only a binary check
        new = text
        for a, b in rules:
            new = new.replace(a, b)
        for a, _ in rules:
            if a in new:
                print('REFUSED %s still holds a listed name' % os.path.relpath(p, root)); left += 1; break
        if new != text:
            with open(p, 'w', encoding='utf-8') as h:
                h.write(new)
            changed += 1
print('names: %d rules, %d files changed' % (len(rules), changed))
sys.exit(1 if left or binary else 0)
EOF
# Checked again after every step that renames or adds files, and before anything in the public repo changes (a dry
# run refuses too)
if [ -n "$(find "${W}" -mindepth 1 -maxdepth 1 -iname site -print -quit)" ]; then
    echo "REFUSED - osa_prod/site/ is private and never goes into the public copy" >&2; exit 1
fi
python3 "${CHECKER}" "${W}" "${NAMES[@]}" | grep -v '^publish check: .* 0 findings$'; [ "${PIPESTATUS[0]}" -eq 0 ] || exit 1
N=$(find "${W}" -type f | wc -l)
if [ ${RUN} -eq 0 ]; then
    echo "DRY RUN - would replace ${HERE}/osa_prod with osa_prod ${SHORT} (${N} files, names replaced); --run does it"
    exit 0
fi
cd "${HERE}" || exit 1
git rm -rq --cached osa_prod >/dev/null 2>&1
rm -rf "${HERE}/osa_prod"
# -f: the copy brings osa_prod's own .gitignore (core.* is for core dumps), which would otherwise hide tracked osa_prod
# files such as the agent_runner core.json fixtures; REFUSED when the staged count is not the copied count
mkdir -p "${HERE}/osa_prod" && cp -a "${W}/." "${HERE}/osa_prod/" && git add -A -f osa_prod || { echo "ERROR - copy failed" >&2; exit 1; }
STAGED=$(git ls-files osa_prod | wc -l)
if [ "${STAGED}" -ne "${N}" ]; then
    echo "REFUSED - ${STAGED} files staged under osa_prod/ but ${N} copied (an ignore rule or a copy error); check git status" >&2; exit 1
fi
echo "osa_prod/ is now osa_prod ${SHORT} (${N} files, staged, not committed): git commit -m \"Resync: osa_prod copy at ${SHORT}\""
