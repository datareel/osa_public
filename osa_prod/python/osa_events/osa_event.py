#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_event.py - the OSA event bus from the command line (cpp/osa_news_hot/bus.h is the C++ writer; the same files).

personal 12/07: "all catalysts that move stocks need to be accounted for in the event driver and we need a misc event
type to account for anything else we miss and should have human event input where I can manually send all cores an
event of any kind and have them scan it".

  osa_event.sh add --text "what happened" [--symbol SYM ...] [--kind manual|misc|macro|news|halt|...]
                   [--rating up_lot|down_lot|...] [--source TEXT] [--no-pick]
        one event to every core: appended to news/bus/events.jsonl and news/bus/wake rewritten (the AI cores and the
        TAM / FAM AI cores wake on it). With symbols (unless --no-pick) each becomes a SIP pick for the day
        (cpp/bin/osa_sip_picks add, user "event"), so the SIP run analyzes it and the trader sees its row.
  osa_event.sh list [--day YYYY-MM-DD] [--kind K]      the day's events (default today), oldest first
  osa_event.sh macro-due [--window-min 10]             the macro calendar's releases (CPI, PPI, jobs, Fed decision
        and press conference, every type) as "macro" events at their time, each once (state in news/bus/macro_sent.json);
        the SIP manager runs it every minute (daily job event_macro)

Files: $OSA_DATA/news/bus/events.jsonl, $OSA_DATA/news/bus/wake. The bus only delivers: no rule, no filter.
NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo('America/New_York')
except Exception:          # noqa: BLE001 - no tz database: local time (the hosts run US Eastern)
    ET = None


def data_dir() -> Path:
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or Path.home() / 'osa_data')


def repo_dir() -> Path:
    return Path(os.environ.get('OSA_REPO') or Path(__file__).resolve().parents[2])


def bus_dir(data: Path) -> Path:
    return data / 'news' / 'bus'


def et_now() -> datetime.datetime:
    return datetime.datetime.now(ET) if ET else datetime.datetime.now()


def publish(data: Path, kind: str, symbols: list, title: str, rating: str = '', source: str = 'osa_event',
            by: str = None, now: float = None) -> dict:
    now = time.time() if now is None else now
    d = bus_dir(data)
    d.mkdir(parents=True, exist_ok=True)
    ev = {'id': f'{int(now * 1000)}-{os.getpid()}-py', 'time': datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
          .strftime('%Y-%m-%dT%H:%M:%S.%fZ'), 'ts': now, 'kind': kind, 'symbols': symbols, 'rating': rating,
          'title': title, 'source': source, 'by': by or os.environ.get('USER', 'owner')}
    line = (json.dumps(ev) + '\n').encode()
    fd = os.open(d / 'events.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o664)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
    # the wake file is polled by the C++ hot path: written whole (temp + rename), never seen half written (review 12/10 F7)
    tmp = d / f'.wake.{os.getpid()}.tmp'
    tmp.write_text(json.dumps({'time': now, 'id': ev['id'], 'kind': kind, 'symbols': symbols}))
    os.replace(tmp, d / 'wake')
    return ev


SYMBOL_RE = re.compile(r'^[A-Z][A-Z0-9.\-]{0,9}$')


def save_sent(data: Path, state_p: Path, sent: dict, now: datetime.datetime) -> None:
    bus_dir(data).mkdir(parents=True, exist_ok=True)
    cut = (now.date() - datetime.timedelta(days=60)).isoformat()     # keep 60 days of keys
    keep = {k: v for k, v in sent.items() if k[:10] >= cut}
    tmp = state_p.with_name(f'.{state_p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(keep, indent=1) + '\n')
    os.replace(tmp, state_p)


def add_picks(symbols: list, title: str) -> list:
    out = []
    binp = repo_dir() / 'cpp' / 'bin' / 'osa_sip_picks'
    if not binp.exists():
        return [f'no {binp}: no picks added']
    for s in symbols:
        r = subprocess.run([str(binp), 'add', s, '--reason', ('event: ' + title)[:120], '--expires', 'day',
                            '--user', 'event', '--priority', '3'], capture_output=True, text=True, timeout=60)
        out.append(f'{s}: pick added' if r.returncode == 0 else f'{s}: pick not added ({(r.stderr or r.stdout).strip()[:120]})')
    return out


def events_of(data: Path, day: str) -> list:
    p = bus_dir(data) / 'events.jsonl'
    if not p.exists():
        return []
    out = []
    for line in p.read_text(errors='replace').splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        t = datetime.datetime.fromtimestamp(float(e.get('ts') or 0), ET) if ET else datetime.datetime.fromtimestamp(float(e.get('ts') or 0))
        if t.date().isoformat() == day:
            e['time_et'] = t.strftime('%H:%M:%S')
            out.append(e)
    return out


def macro_calendar(data: Path) -> dict:
    for c in (os.environ.get('OSA_MACRO_CALENDAR'), data / 'etc' / 'macro_calendar.json',
              repo_dir() / 'data' / 'macro' / 'macro_calendar.json'):
        if c and Path(c).is_file():
            return json.loads(Path(c).read_text())
    return {}


def macro_due(data: Path, window_min: float = 10.0, now: datetime.datetime = None) -> list:
    """Each calendar event whose ET time passed less than window_min ago, once (state macro_sent.json)."""
    now = now or et_now()
    cal = macro_calendar(data)
    types = cal.get('types', {})
    state_p = bus_dir(data) / 'macro_sent.json'
    try:
        sent = json.loads(state_p.read_text())
    except (OSError, ValueError):
        sent = {}
    out = []
    for e in cal.get('events', []):
        if e.get('date') != now.date().isoformat() or not e.get('time'):
            continue
        try:        # one bad time ("8:30am", "TBD") skips that entry only, never the whole minute's job (F7)
            hh, mm = (int(x) for x in str(e['time']).split(':')[:2])
            at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        except (ValueError, TypeError):
            print(f"osa_event: macro calendar {e.get('date')} {e.get('event')}: bad time {e.get('time')!r} (HH:MM): skipped",
                  file=sys.stderr)
            continue
        key = f"{e['date']} {e.get('event')}"
        if key in sent or not (at <= now < at + datetime.timedelta(minutes=window_min)):
            continue
        label = types.get(e.get('event'), {}).get('label', e.get('event'))
        ev = publish(data, 'macro', [], f"{label} ({e.get('ref') or ''}) released {e['time']} ET", source='macro_calendar',
                     by='osa_event macro-due')
        sent[key] = ev['id']
        out.append(ev)
        save_sent(data, state_p, sent, now)       # after each event: a later failure never re-sends this one (F7)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_event.sh')
    sub = ap.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('add')
    a.add_argument('--text', required=True)
    a.add_argument('--symbol', action='append', default=[])
    a.add_argument('--kind', default='manual')
    a.add_argument('--rating', default='')
    a.add_argument('--source', default='owner')
    a.add_argument('--no-pick', action='store_true')
    ls = sub.add_parser('list')
    ls.add_argument('--day', default=None)
    ls.add_argument('--kind', default=None)
    md = sub.add_parser('macro-due')
    md.add_argument('--window-min', type=float, default=10.0)
    o = ap.parse_args(argv)
    data = data_dir()
    if o.cmd == 'add':
        syms = []
        for s in o.symbol:
            for x in s.replace(',', ' ').split():
                x = x.strip().upper()
                if x and not SYMBOL_RE.match(x):
                    print(f"osa_event: not a symbol: {x!r} (letters, digits, '.', '-'; up to 10)", file=sys.stderr)
                    return 2
                if x and x not in syms:
                    syms.append(x)
        ev = publish(data, o.kind.strip().lower() or 'manual', syms, o.text.strip(), o.rating.strip(), o.source)
        print(f"event {ev['id']} sent to every core: {ev['kind']} {' '.join(syms) or '(no symbol)'}: {ev['title']}")
        if syms and not o.no_pick:
            for line in add_picks(syms, ev['title']):
                print(line)
        return 0
    if o.cmd == 'list':
        day = o.day or et_now().date().isoformat()
        for e in events_of(data, day):
            if o.kind and e.get('kind') != o.kind:
                continue
            print(f"{e['time_et']}  {e.get('kind', ''):<7} {' '.join(e.get('symbols') or []):<12} {e.get('rating', ''):<9} "
                  f"{e.get('title', '')[:100]}  [{e.get('by', '')}]")
        return 0
    if o.cmd == 'macro-due':
        for ev in macro_due(data, o.window_min):
            print(f"macro event sent: {ev['title']}")
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
