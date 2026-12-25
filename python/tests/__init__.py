# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python tests. Run from the top of the source tree:
    python3 -m unittest discover -s python/tests -t python
The package osa is python/osa; a test that runs a module as its own program (python3 -m osa....) finds it through
PYTHONPATH, set here once for every child process the tests start."""
import os

_PY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
if _PY not in _paths:
    os.environ["PYTHONPATH"] = os.pathsep.join([_PY] + _paths)
