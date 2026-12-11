#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
gen_sip_settings.py: writes the C++ SIP driver's sip_settings_defaults.h from the Python development version
(config.Settings + cli.build_parser + model_params; python/osa_sip/osa_sip/driver_settings.py), or checks a header
against it (the settings parity gate between DEV and PROD).

    python/cpp_headers/gen_sip_settings.py OUT.h            # writes the header (e.g. osa_prod's
                                                            # cpp/osa_sip_driver/sip_settings_defaults.h)
    python/cpp_headers/gen_sip_settings.py --check [HEADER] # default HEADER: osa_prod/cpp/osa_sip_driver/
                                                            # sip_settings_defaults.h (the PROD copy in this repo)
Exit 0 = written / the same, 1 = differences (one line each), 2 = unreadable header.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / 'python' / 'osa_sip'))

from osa_sip import driver_settings  # noqa: E402


def main(argv):
    if argv and argv[0] == '--check':
        header = argv[1] if len(argv) > 1 else str(REPO / 'osa_prod' / 'cpp' / 'osa_sip_driver' / 'sip_settings_defaults.h')
        return driver_settings.main(['check', header])
    if not argv:
        print('usage: gen_sip_settings.py OUT.h | --check [HEADER]', file=sys.stderr)
        return 2
    out = argv[0]
    return driver_settings.main(['write', out])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
