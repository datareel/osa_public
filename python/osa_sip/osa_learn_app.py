#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA News Learning: what ran, what the news stack caught and missed, the phrases and sources behind it (see
osa_sip/learn_app.py; the DEV port of production's C++ osa_learn, with the same --dump text). Read only. Normally
started through automate/osa_learn_gui.sh or the OSA launcher.

  ./osa_learn_app.py [--data DIR] [--learn DIR] [--var DIR] [--db DIR] [--days N] [--day YYYY-MM-DD]
                     [--dump] [--smoke] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_learn_app.py', description=__doc__.strip().split('\n\n')[0])
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='the OSA data root (default $OSA_DATA, else ~/osa_data)')
    p.add_argument('--learn', default=None, help="the learn job's output (default $OSA_LEARN_OUT or <data>/learn)")
    p.add_argument('--var', default=None, help="accepted as the C++ window's (DEV reads the learn JSONL)")
    p.add_argument('--db', default=None, help="accepted as the C++ window's (DEV reads the learn JSONL)")
    p.add_argument('--days', type=int, default=30, help='days read, back from the newest (default 30)')
    p.add_argument('--day', default=None, help='the day shown first (default the newest; --dump: every day)')
    p.add_argument('--dump', action='store_true', help='print the tables as text and exit (no window)')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close it (start test)')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    from osa_sip import learn_app as L
    if a.version:
        print(f"osa_learn_app version {L.VERSION} ({L.DESCRIPTION})")
        return 0
    learn = L.learn_dir(a.data, a.learn)
    days = max(1, a.days)
    if a.dump:
        sys.stdout.write(L.dump(L.state_for(learn, days), a.day or ''))
        return 0
    if a.smoke:
        return L.smoke(learn, days, a.day)
    return L.run(learn, days, a.day)


if __name__ == '__main__':
    sys.exit(main())
