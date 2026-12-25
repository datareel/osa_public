#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Every core file in the repo loads with the typed loader (no unknown keys, ranges, cross-field rules).
repo="${1:?usage: test_core_files.sh REPO OSA}"
osa_bin="${2:?usage: test_core_files.sh REPO OSA}"
bad=0
n=0
for f in "$repo"/cores/*/core.json; do
  n=$((n + 1))
  "$osa_bin" check "$f" || { echo "BAD: $f"; bad=1; }
done
[ $n -gt 0 ] || { echo "no core files"; exit 1; }
exit $bad
