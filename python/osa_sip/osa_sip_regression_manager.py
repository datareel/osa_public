#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA regression process manager (see osa_sip/regression/manager.py): ./osa_sip_regression_manager.py --model sip start"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.regression.manager import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
