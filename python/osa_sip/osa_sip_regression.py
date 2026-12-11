#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP regression models (see osa_sip/regression/): fit, show and report the corrections the SIP model
and the SIP trader apply.

    osa_sip_regression.py fit --model sip|sip_trader     fit now, write the corrections and the report
    osa_sip_regression.py show --model sip|sip_trader    the corrections in effect and what to do better
    osa_sip_regression.py fit --model sip --dry-run      fit and print, write nothing

The regression process manager (osa_sip_regression_manager.py) runs `fit` when the inputs change.
"""

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.cores import registry  # noqa: E402
from osa_sip.regression import MODELS, report, store  # noqa: E402

log = logging.getLogger('osa_sip.regression')


def summary_line(model: str, doc: dict) -> str:
    finds = doc.get('findings') or []
    worst = sorted(finds, key=lambda f: report.SEVERITY.get(f.get('severity'), 9))
    top = worst[0]['text'] if worst else 'no findings'
    if model == 'sip':
        p = doc['phases']
        shifts = ', '.join(f"{k} {v.get('score_offset', 0):+.1f}" for k, v in p.items())
        return f"sip fit: {doc['inputs']['learning_records']} picks, score offsets {shifts}; {top}"
    modes = doc['apis'].get('webull', {})
    act = ', '.join(f"{m} {'active' if v.get('active') else 'not active'} ({v.get('closed_trades', 0)} trades)"
                    for m, v in modes.items())
    return f"sip_trader fit: {act}; {top}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description='OSA SIP regression models')
    p.add_argument('command', choices=('fit', 'show'))
    p.add_argument('--model', choices=MODELS, required=True)
    p.add_argument('--data-dir', type=lambda s: Path(s).expanduser(), default=None)
    p.add_argument('--core', default=None, help='SIP core (default: $OSA_CORE, else the production core)')
    p.add_argument('--dry-run', action='store_true', help='fit: print the result, write nothing')
    p.add_argument('--json', action='store_true', help='show: the whole corrections file')
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format='%(asctime)s %(levelname)-7s %(message)s')
    try:
        core = registry.activate(args.core)
    except registry.CoreError as error:
        print(f"ERROR - {error}", file=sys.stderr)
        return 64
    data = args.data_dir or (store.default_data_dir() if core.production else Path(core.root))
    if args.command == 'fit':
        if args.model == 'sip':
            from osa_sip.regression import sip_model as model
        else:
            from osa_sip.regression import trader_model as model
        doc = model.fit(data)
        if args.dry_run:
            print(json.dumps(doc, indent=1, default=str))
            print(summary_line(args.model, doc))
            return 0
        store.write(args.model, doc, data)
        report.write(data, args.model, doc, 'Applied automatically by every SIP run and SIP trader cycle '
                                            '(OSA_REGRESSION=off turns it off).')
        print(summary_line(args.model, doc))
        return 0
    doc, why = store.read(args.model, data, datetime.datetime.now())
    if why:
        print(f"{args.model}: no corrections in effect ({why})")
        return 3
    if args.json:
        print(json.dumps(doc, indent=1, default=str))
        return 0
    print(f"{args.model}: fit {doc.get('generated')} on {doc.get('host')}")
    for f in sorted(doc.get('findings') or [], key=lambda f: report.SEVERITY.get(f.get('severity'), 9)):
        print(f"  {f['severity']:<6} {f['area']}: {f['text']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
