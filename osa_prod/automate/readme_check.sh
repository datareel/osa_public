#!/bin/bash
#
# readme_check.sh - every osa_prod directory has a README.md whose tables name every file and subdirectory in it
#
#   automate/readme_check.sh            check the whole repo (tracked files plus new, not ignored ones)
#
# Rules (docs/README_FORMAT.md):
#   - every directory that holds a file has a README.md
#   - a "## Files" table row "| name | ... |" for each file in the directory (README.md itself excepted)
#   - a "## Directories" table row "| name/ | ... |" for each subdirectory
#   - no row names a file or directory that is not there
#   - vendored trees listed in .readme_skip (one path per line) are not checked inside: their parent's README names
#     them, and their own docs travel with them
# Exit 0 when every directory passes, 1 otherwise (each problem printed). Run it before every merge to master.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

cd "$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "not in a git checkout"; exit 2; }
SKIP=$(sed -e 's/#.*//' -e 's/[[:space:]]*$//' .readme_skip 2>/dev/null | grep -v '^$')
skipped() { local p=$1 s; for s in ${SKIP}; do case "${p}" in "${s}"|"${s}"/*) return 0 ;; esac; done; return 1; }

FILES=$(git ls-files --cached --others --exclude-standard | sort -u)
# every directory with a file in it (and the root), minus the skipped trees
DIRS=$( { echo .; echo "${FILES}" | grep / | sed 's#/[^/]*$##' | awk -F/ '{p=$1; print p; for(i=2;i<=NF;i++){p=p"/"$i; print p}}'; } | sort -u)
bad=0; n=0
for d in ${DIRS}; do
    skipped "${d}" && continue
    n=$((n + 1))
    readme=$([ "${d}" = . ] && echo README.md || echo "${d}/README.md")
    if [ ! -f "${readme}" ]; then echo "MISSING ${readme}"; bad=1; continue; fi
    # the first cell of each table row under "## Files" and "## Directories" only
    rows=$(awk '/^## /{on=($0 ~ /^## (Files|Directories)[[:space:]]*$/); next} on && /^\|/' "${readme}" \
           | grep -oE '^\| *`?[^|`]+`? *\|' | sed -E 's/^\| *`?//; s/`? *\|$//' | grep -vE '^(File|Directory|-+)$')
    prefix=$([ "${d}" = . ] && echo "" || echo "${d}/")
    # files directly in d
    while IFS= read -r f; do
        [ -z "${f}" ] && continue
        name=${f#${prefix}}
        [ "${name}" = README.md ] && continue
        echo "${rows}" | grep -qxF -- "${name}" || { echo "${readme}: no row for file ${name}"; bad=1; }
    done < <(echo "${FILES}" | grep -E "^${prefix//./\\.}[^/]+$")
    # subdirectories directly in d
    while IFS= read -r s; do
        [ -z "${s}" ] && continue
        echo "${rows}" | grep -qxF -- "${s}/" || { echo "${readme}: no row for directory ${s}/"; bad=1; }
    done < <(echo "${FILES}" | grep -E "^${prefix//./\\.}[^/]+/" | sed -E "s#^${prefix//./\\.}([^/]+)/.*#\1#" | sort -u)
    # rows that name nothing
    while IFS= read -r r; do
        [ -z "${r}" ] && continue
        [ -e "${prefix}${r%/}" ] || { echo "${readme}: row names ${r}, which is not there"; bad=1; }
    done <<< "${rows}"
done
echo "readme_check: ${n} directories, $([ ${bad} = 0 ] && echo 'all good' || echo 'PROBLEMS above')"
exit ${bad}
