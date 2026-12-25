#!/bin/sh
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# Remakes ./expected: the reference engine's replay archive script, DRY RUNS ONLY, on the invented scene of
# make_inputs.py.
#   REPLAY_ENGINE=/path/to/engine/automate/osa_replay_archive.sh sh make_goldens.sh
# REPLAY_ENGINE is the reference engine's script, run read-only with --dry-run (a dry run writes nothing, takes no
# lock and makes no folder). Every root it reads (OSA_DATA, OSA_PROD_DATA, OSA_ARCHIVE), HOME and TMPDIR
# are the engine's own variables, pointed into a fresh temporary folder; nothing else is read or written, except
# the engine's own repo (its cores' osa_core names, its git commit), read only.
#
#   expected/<case>.out   standard output (the temporary folder written @TMP@; the engine's pack name .tar.zst
#                         written as the twin's .tar.gz)
#   expected/<case>.rc    the engine's exit code
#   cases: runs, trim, trim_open (--day 2026-12-15, not closed), trim_missing (--day 20261299), pack, cap
set -eu
: "${REPLAY_ENGINE:?set REPLAY_ENGINE to the reference engine replay archive script}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_archive_golden.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
rm -rf "$here/expected"
mkdir -p "$here/expected"
engine() {
  name=$1; shift
  rm -rf "$tmp/s"
  mkdir -p "$tmp/s/home" "$tmp/s/t"
  python3 "$here/make_inputs.py" "$tmp/s" zst
  set +e
  LC_ALL=C OSA_DATA="$tmp/s/osa" OSA_PROD_DATA="$tmp/s/v2" OSA_ARCHIVE="$tmp/s/arc" HOME="$tmp/s/home" \
    TMPDIR="$tmp/s/t" OSA_ARCHIVE_TODAY=2026-12-15 OSA_ARCHIVE_NOW=15:00 \
    bash "$REPLAY_ENGINE" "$@" --dry-run > "$tmp/out.txt" 2>/dev/null
  rc=$?
  set -e
  echo "$rc" > "$here/expected/$name.rc"
  sed -e "s|$tmp/s|@TMP@|g" -e 's|\.tar\.zst|.tar.gz|g' "$tmp/out.txt" > "$here/expected/$name.out"
}
engine runs runs
engine trim trim
engine trim_open trim --day 2026-12-15
engine trim_missing trim --day 20261299
engine pack pack
engine cap cap
echo "expected/ written"
