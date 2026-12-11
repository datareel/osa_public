#!/bin/bash
# osa_oodb (python/osa_oodb): the offline layout / export tests; OSA_OODB_PARITY=1 also runs the live parity against
# production's databases (read only: small datareel.Reader calls on the host's node, the nightly export files).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "${HERE}/python" || exit 2
env -u DISPLAY -u WAYLAND_DISPLAY python3 -m unittest discover -s osa_oodb/tests || exit 1
if [ "${OSA_OODB_PARITY:-0}" = "1" ]; then
    python3 -m osa_oodb parity || exit 1
fi
echo "osa_oodb tests: ok"
