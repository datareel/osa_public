#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA settings: the GUI for every SIP process manager and SIP trader setting, and the same checks,
history and restore from the command line.

  ./osa_sip_settings.py gui                             open the settings window (the default)
  ./osa_sip_settings.py gui --window sip|trader|history   SIP Settings, SIP Trader Settings, or the change history
  ./osa_sip_settings.py show [trader|manager]           every setting, its value and where it comes from
  ./osa_sip_settings.py check [trader|manager]          what the programs would refuse or warn about
  ./osa_sip_settings.py impact [trader|manager]         what the settings do, in numbers
  ./osa_sip_settings.py history [trader|manager] [-n N] recorded changes
  ./osa_sip_settings.py show-change ID                  one recorded change in full
  ./osa_sip_settings.py restore ID before|after -m WHY  put those settings back (backed up and recorded)
  ./osa_sip_settings.py split [--apply]                 one settings file per account (dry run by default)

Targets: trader = the shared trade_settings.json; paper / live = each account's own file
(trade_settings_paper.json, trade_settings_live.json) once split; manager = the SIP manager config.

Normally started through automate/osa_settings_gui.sh, which sets up the OSA environment.
Files: $OSA_DATA/trading/trade_settings.json, $OSAetc/osa_sip_manager/config.json; the change history
and the backups of every version are in $OSA_DATA/db/settings (was $OSAvar/osa_settings).
"""

import argparse
import datetime
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip import manager as mgr                        # noqa: E402
from osa_sip import settings_impact as impact             # noqa: E402
from osa_sip import settings_store as store               # noqa: E402

TARGETS = ('trader', 'paper', 'live', 'manager', 'news-queue', 'news-hot')


def make_target(name, args):
    if name in ('paper', 'live', 'trader-paper', 'trader-live'):
        mode = name.replace('trader-', '')
        return store.AccountTarget(args.file or store.AccountTarget.path_for(mode, args.data_dir), mode)
    if name == 'trader':
        return store.TraderTarget(args.file or store.TraderTarget.default_path(args.data_dir))
    if name == 'news-queue':
        return store.NewsQueueTarget(args.file or store.NewsQueueTarget.default_path())
    if name == 'news-hot':
        return store.NewsHotTarget(args.file or store.NewsHotTarget.default_path(args.data_dir))
    return store.ManagerTarget(args.file or store.ManagerTarget.default_path(args.manager_dir))


def targets(args):
    if getattr(args, 'target', None):
        return [make_target(args.target, args)]
    traders = ['paper', 'live'] if store.split_files_exist(args.data_dir) else ['trader']
    return [make_target(n, args) for n in traders + ['manager', 'news-queue', 'news-hot']]


def build_parser():
    p = argparse.ArgumentParser(prog='osa_sip_settings.py', description=__doc__.split('\n\n')[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--data-dir', default=None, help='$OSA_DATA (default: ~/osa_data)')
    p.add_argument('--manager-dir', default=None, help="The SIP manager's state folder")
    p.add_argument('--store-dir', default=None, help='Change history and backups (default: $OSA_DATA/db/settings, else the old $OSAvar/osa_settings)')
    p.add_argument('--file', default=None, help='One settings file, instead of the default path')
    p.add_argument('--core', default=None, help="The SIP model core whose settings to edit (default the production "
                                                "core, or OSA_CORE): a dev core's are in its own data root")
    sub = p.add_subparsers(dest='command')
    g = sub.add_parser('gui', help='Open the settings window')
    g.add_argument('--window', default='all', choices=('all', 'sip', 'trader', 'api', 'paper', 'live', 'manager', 'news', 'history'),
                   help='One settings window: sip (the SIP process manager), trader (the SIP trader, paper and live), api (its API stack), '
                        'paper / live alone, history (every change); default all: every tab in one window')
    for name, help_text in (('show', 'Print every setting and its value'),
                            ('check', 'Check the settings files'),
                            ('impact', 'Print what the settings do, in numbers')):
        s = sub.add_parser(name, help=help_text)
        s.add_argument('target', nargs='?', choices=TARGETS)
        if name == 'show':
            s.add_argument('--json', action='store_true', help='Print the effective settings as JSON')
            s.add_argument('--set-only', action='store_true', help='Only the settings the file sets')
        if name == 'impact':
            s.add_argument('--date', default=None, help='The day the manager plan simulates (YYYY-MM-DD)')
            s.add_argument('--mode', default='paper', choices=('paper', 'live', 'dry_run'),
                           help="Ledgers AGBRF reads (default: paper)")
    s = sub.add_parser('catalog', help='Every settings page as JSON (files, groups, settings), for other settings windows')
    s = sub.add_parser('split', help='Make one settings file per account from trade_settings.json')
    s.add_argument('--apply', action='store_true', help='Write the files (default: show them only)')
    s.add_argument('-m', '--note', default='', help='Why (kept in the change history)')
    s = sub.add_parser('history', help='Recorded changes, newest first')
    s.add_argument('target', nargs='?', choices=TARGETS)
    s.add_argument('-n', type=int, default=20, help='Changes to show (default: 20)')
    s = sub.add_parser('show-change', help='One recorded change in full')
    s.add_argument('id')
    s = sub.add_parser('restore', help='Put the settings of a recorded change back')
    s.add_argument('id')
    s.add_argument('side', choices=('before', 'after'))
    s.add_argument('-m', '--note', required=True, help='Why (kept in the change history)')
    s.add_argument('--yes', action='store_true', help='Do not ask')
    return p


def print_show(target, args):
    loaded = target.read()
    eff = target.effective(loaded.overrides)
    if loaded.error:
        print(f"WARNING: {loaded.error}")
    if args.json:
        print(json.dumps(eff if not args.set_only else loaded.overrides, indent=2, sort_keys=True))
        return
    print(f"{target.title}: {target.path}" + ('' if loaded.exists else '  (does not exist: all defaults)'))
    defaults = target.defaults()
    for group in target.groups:
        rows = [s for s in group.settings if not args.set_only or s.key in loaded.overrides]
        if not rows:
            continue
        print(f"\n{group.name}")
        for spec in rows:
            where = 'file' if spec.key in loaded.overrides else 'default'
            value = _show(eff.get(spec.key))
            print(f"  {spec.key:<28} {value:<28} [{where}]")
            print(f"      {spec.help}")
            if spec.key in loaded.overrides and eff.get(spec.key) != defaults.get(spec.key):
                print(f"      default: {_show(defaults.get(spec.key))}")


def _show(value):
    if isinstance(value, bool):
        return 'on' if value else 'off'
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (list, dict)):
        text = json.dumps(value)
        return text if len(text) <= 60 else text[:57] + '...'
    return str(value)


def print_check(target):
    loaded = target.read()
    print(f"{target.title}: {target.path}")
    if loaded.error:
        print(f"  ERROR {loaded.error}")
        return 1
    result = target.check(loaded.overrides)
    for e in result.errors:
        print(f"  ERROR   {e}")
    for w in result.warnings:
        print(f"  WARNING {w}")
    if not result.errors and not result.warnings:
        print("  ok")
    return 1 if result.errors else 0


def print_impact(target, args):
    loaded = target.read()
    print(f"{target.title}: {target.path}")
    if target.check(loaded.overrides).errors:
        return print_check(target)
    if target.name == 'trader':
        mode_dir = Path(args.data_dir or store.default_data_dir()) / 'trading' / 'webull' / args.mode
        metrics = impact.trader_metrics(target.settings(loaded.overrides), mode_dir)
    else:
        config = target.effective(loaded.overrides)
        day = (datetime.date.fromisoformat(args.date) if args.date
               else store.next_active_day(config, datetime.date.today()))
        history = mgr.read_history(str(Path(target.path).parent / 'history.jsonl'))
        metrics = impact.manager_metrics(config, day, history)
        runs = impact.manager_plan(config, day, history) if day else []
    for k, v in metrics.items():
        print(f"  {k}: {v}")
    if target.name == 'manager' and runs:
        print()
        print(mgr.format_runs(runs))
    return 0


def print_history(changes):
    if not changes:
        print("No recorded changes yet.")
        return
    for rec in changes:
        keys = ', '.join(c['key'] for c in rec.get('changes', [])) or '(no value change)'
        print(f"{rec['id']}")
        print(f"  {rec['time'].replace('T', ' ')}  {rec['target']}  {rec.get('user')}@{rec.get('host')}  "
              f"{rec.get('action')}")
        print(f"  changed: {keys}")
        print(f"  note: {rec.get('note', '').splitlines()[0] if rec.get('note') else ''}")


def split(args, changes):
    try:
        plan = store.split_plan(args.data_dir)
    except store.SaveError as error:
        print(f"ERROR - {error}")
        return 1
    print("From the shared trade_settings.json, one settings file per account:\n")
    for mode, overrides in plan.items():
        target = store.AccountTarget(store.AccountTarget.path_for(mode, args.data_dir), mode)
        print(f"{target.path}{'   (EXISTS: not overwritten)' if target.path.exists() else ''}")
        print(target.render(overrides, {}))
        check = target.check(overrides)
        for e in check.errors:
            print(f"  ERROR   {e}")
        for w in check.warnings:
            print(f"  WARNING {w}")
        print()
    print("Paper keeps every setting the shared file sets. Live starts from the defaults (none of paper's\n"
          "changes) with the live limits and goal as plain settings. trade_settings.json is left as it is:\n"
          "a trader without the per-account files code keeps reading it; once the files exist the new\n"
          "code reads each account's own file instead.")
    if not args.apply:
        print("\nDry run: nothing written. Write them with: split --apply")
        return 0
    try:
        for rec in store.split(changes, args.data_dir, args.note):
            print(f"written {rec['file']} (change {rec['id']})")
    except store.SaveError as error:
        print(f"ERROR - {error}")
        return 1
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    cmd = args.command or 'gui'
    if args.core or os.environ.get('OSA_CORE'):    # a dev core: its root for every default path below
        from osa_sip.cores import registry
        try:
            registry.activate(args.core)
        except registry.CoreError as error:
            print(f"ERROR - {error}")
            return 2
    changes = store.ChangeStore(args.store_dir)
    if cmd == 'gui':
        from osa_sip import settings_gui
        return settings_gui.run(args.data_dir, args.manager_dir, args.store_dir, window=getattr(args, 'window', 'all'))
    if cmd == 'show':
        for target in targets(args):
            print_show(target, args)
            print()
        return 0
    if cmd == 'check':
        return max(print_check(t) for t in targets(args))
    if cmd == 'impact':
        for target in targets(args):
            print_impact(target, args)
            print()
        return 0
    if cmd == 'catalog':
        from osa_sip import settings_catalog
        print(json.dumps(settings_catalog.to_json(), indent=1))
        return 0
    if cmd == 'split':
        return split(args, changes)
    if cmd == 'history':
        target = {'paper': 'trader-paper', 'live': 'trader-live'}.get(args.target, args.target)
        print_history(changes.history(target, args.n))
        return 0
    if cmd == 'show-change':
        rec = changes.find(args.id)
        if rec is None:
            print(f"ERROR - no change {args.id}")
            return 1
        print(json.dumps(rec, indent=2, sort_keys=True))
        return 0
    if cmd == 'restore':
        rec = changes.find(args.id)
        if rec is None:
            print(f"ERROR - no change {args.id}")
            return 1
        target = make_target(rec['target'], args)
        if str(target.path) != rec['file']:
            print(f"ERROR - change {args.id} is for {rec['file']}, not {target.path}")
            return 1
        loaded = target.read()
        diff = store.diff(target.effective(loaded.overrides), target.effective(rec[args.side]))
        if not diff:
            print("The file already has those settings.")
            return 0
        print(f"Restoring the {rec['target']} settings from {args.side} change {args.id} into {target.path}:")
        for c in diff:
            print(f"  {c['key']}: {store.show(c['old'])} -> {store.show(c['new'])}")
        if not args.yes:
            if not sys.stdin.isatty():
                print("ERROR - no terminal to confirm on; pass --yes")
                return 64
            if input("Write it? [y/N] ").strip().lower() not in ('y', 'yes'):
                print("Not restored.")
                return 1
        try:
            new = changes.restore(target, args.id, args.side, args.note, loaded.sha)
        except store.SaveError as error:
            print(f"ERROR - {error}")
            return 1
        print(f"Restored. Backup of the old file: {new['backup'] or '(none)'}")
        print(target.apply_note())
        return 0
    return 64


if __name__ == '__main__':
    sys.exit(main())
