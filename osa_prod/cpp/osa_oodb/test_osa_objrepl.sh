#!/bin/bash
# test_osa_objrepl.sh - osa_objrepl.h / osa_spool.h's test (cpp/bin/test_osa_objrepl, built from this tree) in a
# scratch folder. Never touches ~/osa_data.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
BIN=$HERE/../bin/test_osa_objrepl
[ -x "$BIN" ] || { echo "not built: $BIN (cmake --build <build> --target test_osa_objrepl)"; exit 2; }
S=$(mktemp -d "${TMPDIR:-/tmp}/osa_objrepl_test.XXXXXX")
trap 'rm -rf "$S"' EXIT
"$BIN" "$S/run"
