# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_macro command line (automate/osa_macro.sh):

  list [--from DAY] [--days N] [--types all|CPI,FOMC]   the calendar's events (enabled types unless --types)
  next                                                    the next CPI and FOMC
  check [--file PATH]                                     validate the calendar (exit 1 on errors)
  set DAY EVENT [STEP] [--consensus k=v ...] [--actual k=v ...] [--prior k=v ...] [--tone N] [--source TEXT]
                                                          record a reading (STEP: -2..2 or a name: very_hot, hawkish,
                                                          in_line ...; 'clear' removes the manual step)
  react DAY EVENT [--dry-run]                             the market reaction from Alpaca 1 minute bars (SPY, QQQ,
                                                          TLT, UUP; keys from the environment only) into the readings
  show DAY [EVENT]                                        the day's readings
  publish                                                 rebuild $OSA_DATA/proc/macro/events.json
  install [--yes]                                         copy the repo calendar to $OSA_DATA/etc (dry run unless --yes;
                                                          never over a newer or edited file without --force)

Numbers for --consensus / --actual / --prior: core_mom, mom, core_yoy, yoy (percent), change_bp / expected_bp (FOMC,
basis points, + = hike), payrolls_k (jobs).
"""

from __future__ import annotations

import argparse
import datetime as dt
import filecmp
import json
import shutil
import sys
from pathlib import Path

from . import calendar_db as cdb, published, scale


def _kv(items) -> dict | None:
    if not items:
        return None
    out = {}
    for it in items:
        k, _, v = str(it).partition('=')
        try:
            out[k.strip()] = float(v)
        except ValueError:
            raise SystemExit(f"{it!r}: expected name=number")
    return out


def cmd_list(a) -> int:
    day = dt.date.fromisoformat(a.from_day) if a.from_day else dt.date.today()
    evs = cdb.upcoming(day, a.days, a.types or None)
    for e in evs:
        r = cdb.reading(e.date, e.event)
        print(f"{e.date} {e.date.strftime('%a')} {e.time} ET  {e.event:<13} {e.label:<24} "
              f"{'' if e.confirmed else '(tentative) '}{r.text()}")
    if not evs:
        print(f"no events from {day} for {a.days} days")
    return 0


def cmd_next(a) -> int:
    today = dt.date.fromisoformat(a.from_day) if a.from_day else dt.date.today()
    for g in ('CPI', 'FOMC'):
        nxt = next((e for e in cdb.upcoming(today, 800, 'all') if e.group == g), None)
        print(f"{g}: {nxt.date} {nxt.time} ET ({nxt.ref})" if nxt else f"{g}: none in the calendar")
    return 0


def cmd_check(a) -> int:
    path = Path(a.file) if a.file else cdb.calendar_path()
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        print(f"ERROR {path}: {error}")
        return 1
    errors, warns = cdb.validate(doc)
    evs = cdb.all_events(doc)
    types = ', '.join(k + ('' if t.get('enabled') else ' (off)') for k, t in (doc.get('types') or {}).items())
    print(f"{path}: {len(evs)} events, types {types}")
    for g in ('CPI', 'FOMC', 'PPI', 'NFP', 'PCE'):
        ds = [e.date for e in evs if e.group == g]
        print(f"  {g:<5} {len(ds):3d}" + (f"  {min(ds)} .. {max(ds)}" if ds else '  (none: the owner to fill)'))
    for w in warns:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    print('OK' if not errors else f"{len(errors)} errors")
    return 1 if errors else 0


def cmd_set(a) -> int:
    day = dt.date.fromisoformat(a.day)
    name = a.event.upper()
    cal = cdb.load_calendar()
    if name not in (cal.get('types') or {}):
        print(f"unknown event type {name} (the calendar has {', '.join(cal.get('types') or {})})")
        return 2
    manual = None
    if a.step is not None:
        if a.step == 'clear':
            manual = 'clear'
        else:
            manual = scale.step_from_name(a.step)
            if manual is None:
                print(f"{a.step!r} is not a step (-2..2, very_hot / hot / in_line / cool / very_cool, "
                      "very_hawkish / hawkish / neutral / dovish / very_dovish)")
                return 2
    actual = _kv(a.actual) or {}
    if a.tone is not None:
        actual['tone'] = a.tone
    rec = cdb.update_reading(day, name, consensus=_kv(a.consensus), prior=_kv(a.prior), actual=actual or None,
                             source=a.source, manual_step=None if manual in (None, 'clear') else manual)
    if manual == 'clear':
        doc = json.loads(cdb.readings_path().read_text())
        doc['readings'][f"{day}/{name}"].pop('manual_step', None)
        cdb.atomic_write_json(cdb.readings_path(), doc)
        cdb._memo.clear()
    print(f"{day} {name}: {cdb.reading(day, name).text() or 'no reading'}  {json.dumps(rec, default=str)}")
    published.write()
    return 0


def fetch_rows(symbols, day: dt.date, start='07:30', end='16:05') -> dict:
    """1 minute Alpaca SIP bars of a day (keys from the environment only, never printed)."""
    py = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(py / 'osa_news'))
    from osa_news import bars
    from .reaction import ET
    h0, m0 = (int(x) for x in start.split(':'))
    h1, m1 = (int(x) for x in end.split(':'))
    s = dt.datetime.combine(day, dt.time(h0, m0), tzinfo=ET)
    e = dt.datetime.combine(day, dt.time(h1, m1), tzinfo=ET)
    return bars.alpaca_bars_many(list(symbols), s, e, timeframe='1Min', adjustment='raw')


def cmd_react(a) -> int:
    from . import reaction
    day = dt.date.fromisoformat(a.day)
    evs = [e for e in cdb.events(day, 'all') if e.event == a.event.upper() or e.group == a.event.upper()]
    if not evs:
        print(f"no {a.event} on {day} in the calendar")
        return 2
    e = evs[0]
    rows = fetch_rows(scale.REACTION_SIGNS, day)
    r = reaction.reaction_of(rows, e.at)
    print(f"{day} {e.event} {e.time}: step {r['step']} score {r['score']} confidence {r['confidence']}  "
          f"{json.dumps(r['moves'])}")
    if not a.dry_run:
        cdb.update_reading(day, e.group, reaction=r)
        published.write()
    return 0


def cmd_show(a) -> int:
    rs = cdb.load_readings()
    for k, v in sorted(rs.items()):
        if k.startswith(a.day) and (not a.event or k.endswith('/' + a.event.upper())):
            print(k, json.dumps(v, default=str))
    return 0


def cmd_publish(a) -> int:
    p = published.write()
    print(f"wrote {p}")
    return 0


def cmd_install(a) -> int:
    dst = cdb.data_root() / 'etc' / 'macro_calendar.json'
    src = cdb.TEMPLATE
    if dst.exists() and filecmp.cmp(src, dst, shallow=False):
        print(f"{dst} is the repo calendar already")
        return 0
    if dst.exists() and not a.force:
        print(f"{dst} exists and differs (edited by hand?): not replaced without --force")
        return 1
    if not a.yes:
        print(f"DRY RUN: would copy {src} -> {dst} (add --yes)")
        return 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.copy2(dst, dst.with_suffix(f".json.{dt.datetime.now():%Y%m%d%H%M%S}"))
    shutil.copy2(src, dst)
    print(f"copied {src} -> {dst}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_macro.sh', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('list')
    s.add_argument('--from', dest='from_day')
    s.add_argument('--days', type=int, default=45)
    s.add_argument('--types', default='')
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser('next')
    s.add_argument('--from', dest='from_day')
    s.set_defaults(fn=cmd_next)
    s = sub.add_parser('check')
    s.add_argument('--file')
    s.set_defaults(fn=cmd_check)
    s = sub.add_parser('set')
    s.add_argument('day')
    s.add_argument('event')
    s.add_argument('step', nargs='?')
    s.add_argument('--consensus', nargs='*')
    s.add_argument('--actual', nargs='*')
    s.add_argument('--prior', nargs='*')
    s.add_argument('--tone', type=float)
    s.add_argument('--source', default=None)
    s.set_defaults(fn=cmd_set)
    s = sub.add_parser('react')
    s.add_argument('day')
    s.add_argument('event')
    s.add_argument('--dry-run', action='store_true')
    s.set_defaults(fn=cmd_react)
    s = sub.add_parser('show')
    s.add_argument('day')
    s.add_argument('event', nargs='?')
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser('publish')
    s.set_defaults(fn=cmd_publish)
    s = sub.add_parser('install')
    s.add_argument('--yes', action='store_true')
    s.add_argument('--force', action='store_true')
    s.set_defaults(fn=cmd_install)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
