# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Hot picks: ONE input for the SIP stack, for manual entries and for feeds (design rule 2026-11-05: "Just like the manual hot
picks entry we need a finviz hot picks init"). docs/automation/osa_sip_picks.md.

    $OSA_DATA/picks/requests.jsonl   append-only, one request a line:
        {id, ticker, side (long; short is accepted and recorded but not traded yet), reason,
         source (manual:<user> | finviz:<screen>), created (US Eastern, ISO), expires (an ISO time or the end of a
         session: pre | regular | post | day), expires_at (that time resolved, ISO), size_factor (0.1-1; above 1 only up
         to the trade setting pick_size_factor_max, applied by the trader), sessions (the sessions it applies in:
         pre / regular / post), priority (0-9, higher first), action (add | remove)}
    $OSA_DATA/picks/active.json      the requests folded (written atomically after every request): expired and removed
                                     picks dropped, one pick per ticker - a manual pick always wins over a feed pick
                                     of the same ticker and a feed never overwrites it

A dev core keeps its own picks under its own root (<core root>/picks). The folder is internal (never uploaded).

The fold, in file order: an add enters the pick; a remove by id drops that pick, a remove by ticker drops the ticker's
picks (a manual remove: every source's; a feed remove: its own source's only); a manual remove also keeps the feeds
from adding that ticker again until the remove's own expiry (default: the end of the day), while a later manual add
brings it back. A pick is active while its expires_at is after now.

The SIP run (pipeline.run, cpp/osa_sip_inputs) records the picks active at its time in its inputs (snapshot 'picks',
the run inputs folder's picks.json); then, for the run's session and side long only (run_picks): the picks are
analyzed (select_symbols, Source 'Hot pick' when no screen found them), each row gets Pick_Id / Pick_Source /
Pick_Reason / Pick_Size_Factor / Pick_Priority (mark_pick) and the day trade lists hold up to sip.pick_slots spots for
them (daytrade.hold_pick_slots; the technical gate, the 3x ETF rule, the price floors and the news down_lot / dumped
block still apply). The trader sizes a pick's entry by its size factor, capped by pick_size_factor_max, and its own
rules (deny list, human controls, ...) still apply. The C++ twin is cpp/osa_sip_run/sip_run_select.h (run_picks,
add_picks) and sip_run_lists.h (mark_pick).

    python3 -m osa_sip.picks add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]
                                 [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME]
    python3 -m osa_sip.picks remove TICKER | --id ID [--reason TEXT] [--expires ...]
    python3 -m osa_sip.picks list [--all] [--json]
    python3 -m osa_sip.picks expire
  (each: [--data-dir DIR | --core NAME]; automate/osa_sip_picks.sh is the wrapper). Prints only; never needs a key.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import getpass
import json
import logging
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path

log = logging.getLogger('osa_sip.picks')

FOLDER = 'picks'
REQUESTS = 'requests.jsonl'
ACTIVE = 'active.json'
SESSIONS = ('pre', 'regular', 'post')
SESSION_END = {'pre': (9, 30), 'regular': (16, 0), 'post': (20, 0), 'day': (20, 0)}
SIDES = ('long', 'short')
ACTIONS = ('add', 'remove')
SIZE_MIN, SIZE_HARD_MAX = 0.1, 3.0      # the trader caps it again at pick_size_factor_max (default 1)
PRIORITY_RANGE = (0, 9)
MANUAL_PRIORITY, FEED_PRIORITY = 5, 1
SOURCE_RE = re.compile(r'^(manual|finviz):[A-Za-z0-9_.@-]{1,40}$')
TICKER_RE = re.compile(r'^[A-Z][A-Z0-9.\-]{0,9}$')
REASON_MAX = 300
PICK_COLUMNS = ('Pick_Id', 'Pick_Source', 'Pick_Reason', 'Pick_Size_Factor', 'Pick_Priority')
HOT_PICK_SOURCE = 'Hot pick'            # the Source of a pick no screen found


class PickError(ValueError):
    """A request that cannot be taken (bad ticker, size factor, expiry, ...)."""


# ------------------------------------------------------------------ paths and time
def folder(root) -> Path:
    return Path(root) / FOLDER


def eastern_now() -> datetime.datetime:
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo('America/New_York')).replace(tzinfo=None, microsecond=0)


def _naive_et(t: datetime.datetime) -> datetime.datetime:
    if t.tzinfo is not None:
        from zoneinfo import ZoneInfo
        t = t.astimezone(ZoneInfo('America/New_York')).replace(tzinfo=None)
    return t


def _iso(t: datetime.datetime) -> str:
    return _naive_et(t).replace(microsecond=0).isoformat()


def session_end(now: datetime.datetime, which: str) -> datetime.datetime:
    """The end of a session (pre 9:30, regular 16:00, post / day 20:00) today, or on the next weekday when it is over."""
    hh, mm = SESSION_END[which]
    day = now.date()
    while True:
        end = datetime.datetime.combine(day, datetime.time(hh, mm))
        if day.weekday() < 5 and end > now:
            return end
        day += datetime.timedelta(days=1)


def resolve_expires(expires, now: datetime.datetime) -> datetime.datetime:
    text = str(expires or 'day').strip()
    if text.lower() in SESSION_END:
        return session_end(now, text.lower())
    try:
        t = _naive_et(datetime.datetime.fromisoformat(text))
    except ValueError:
        raise PickError(f"expires {text!r}: an ISO time (2026-11-05T15:30) or pre / regular / post / day") from None
    if t <= now:
        raise PickError(f"expires {text}: already past ({_iso(now)})")
    return t


def is_manual(source) -> bool:
    return str(source or '').startswith('manual:')


def normalize_ticker(ticker) -> str:
    t = str(ticker or '').strip().upper()
    if not TICKER_RE.match(t):
        raise PickError(f"ticker {ticker!r} is not a ticker")
    return t


def manual_source(user: str | None = None) -> str:
    user = re.sub(r'[^A-Za-z0-9_.@-]', '', user or os.environ.get('OSA_PICKS_USER') or getpass.getuser() or 'user')
    return f"manual:{user[:40] or 'user'}"


# ------------------------------------------------------------------ requests
def make_request(ticker, action: str = 'add', side: str = 'long', reason: str = '', source: str | None = None,
                 expires='day', size_factor: float = 1.0, sessions=None, priority=None, now=None,
                 target_id: str = '') -> dict:
    """One validated request line (raises PickError)."""
    now = _naive_et(now or eastern_now())
    if action not in ACTIONS:
        raise PickError(f"action {action!r}: add or remove")
    source = source or manual_source()
    if not SOURCE_RE.match(source):
        raise PickError(f"source {source!r}: manual:<user> or finviz:<screen>")
    ticker = normalize_ticker(ticker) if (ticker or action == 'add') else ''
    side = str(side or 'long').strip().lower()
    if side not in SIDES:
        raise PickError(f"side {side!r}: long or short")
    try:
        size_factor = float(size_factor)
    except (TypeError, ValueError):
        raise PickError(f"size factor {size_factor!r} is not a number") from None
    if not SIZE_MIN <= size_factor <= SIZE_HARD_MAX:
        raise PickError(f"size factor {size_factor}: {SIZE_MIN}-1 (above 1 up to {SIZE_HARD_MAX}, and the trader caps "
                        f"it at its pick_size_factor_max)")
    if sessions is None or sessions == '' or sessions == []:
        sessions = list(SESSIONS)
    if isinstance(sessions, str):
        sessions = [s for s in re.split(r'[,\s]+', sessions) if s]
    sessions = [str(s).strip().lower() for s in sessions]
    bad = [s for s in sessions if s not in SESSIONS]
    if bad:
        raise PickError(f"sessions {', '.join(bad)}: pre, regular, post")
    sessions = [s for s in SESSIONS if s in sessions]
    if priority is None:
        priority = MANUAL_PRIORITY if is_manual(source) else FEED_PRIORITY
    try:
        priority = int(priority)
    except (TypeError, ValueError):
        raise PickError(f"priority {priority!r} is not a whole number") from None
    if not PRIORITY_RANGE[0] <= priority <= PRIORITY_RANGE[1]:
        raise PickError(f"priority {priority}: {PRIORITY_RANGE[0]}-{PRIORITY_RANGE[1]}")
    reason = ' '.join(str(reason or '').split())[:REASON_MAX]
    created = _iso(now)
    stamp = now.strftime('%Y%m%d%H%M%S')
    return {'id': f"{stamp}-{ticker or 'X'}-{uuid.uuid4().hex[:6]}", 'ticker': ticker, 'side': side, 'reason': reason,
            'source': source, 'created': created, 'expires': str(expires or 'day'),
            'expires_at': _iso(resolve_expires(expires, now)), 'size_factor': round(size_factor, 4),
            'sessions': sessions, 'priority': priority, 'action': action,
            **({'target_id': str(target_id)} if target_id else {})}


def _valid_line(r) -> bool:
    try:
        return (isinstance(r, dict) and r.get('action') in ACTIONS and SOURCE_RE.match(str(r.get('source', '')))
                and isinstance(r.get('created'), str) and isinstance(r.get('expires_at'), str)
                and (r['action'] == 'remove' or TICKER_RE.match(str(r.get('ticker', '')))))
    except Exception:       # noqa: BLE001
        return False


def read_requests(root) -> list[dict]:
    """The request lines in file order (a torn or bad line is skipped and logged)."""
    path = folder(root) / REQUESTS
    out = []
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return out
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            log.warning("%s line %d: not JSON, skipped", path, n)
            continue
        if _valid_line(r):
            out.append(r)
        else:
            log.warning("%s line %d: not a pick request, skipped", path, n)
    return out


def _at(text) -> datetime.datetime:
    return datetime.datetime.fromisoformat(str(text))


def order_key(p: dict):
    """Manual first, then priority (high first), then the oldest, then the ticker."""
    return (0 if is_manual(p.get('source')) else 1, -int(p.get('priority') or 0), str(p.get('created') or ''),
            str(p.get('ticker') or ''))


def fold_state(requests, now: datetime.datetime) -> tuple[list[dict], dict]:
    """(the active picks, {ticker: until} of the manual removes that keep the feeds out now)."""
    now = _naive_et(now)
    entries: dict[str, dict] = {}
    blocks: dict[str, tuple[str, str]] = {}          # ticker: (from, until) of the latest manual remove
    for r in requests:
        t = r.get('ticker') or ''
        if r['action'] == 'add':
            b = blocks.get(t)
            if not is_manual(r['source']) and b and b[0] <= r['created'] < b[1]:
                continue                            # a feed add while a manual remove keeps the ticker out
            entries[r['id']] = r
            continue
        manual = is_manual(r['source'])
        target = r.get('target_id')
        for pid, e in list(entries.items()):
            if (target and pid == target) or (not target and t and e['ticker'] == t):
                if manual or e['source'] == r['source']:
                    entries.pop(pid)
                    if target:
                        t = e['ticker']
        if manual and t:
            blocks[t] = (r['created'], r['expires_at'])
    best: dict[str, dict] = {}
    for e in entries.values():
        try:
            if _at(e['expires_at']) <= now:
                continue
        except ValueError:
            continue
        cur = best.get(e['ticker'])
        if cur is None:
            best[e['ticker']] = e
            continue
        rank = lambda p: (1 if is_manual(p['source']) else 0, p['created'], p['id'])     # noqa: E731
        if rank(e) > rank(cur):
            best[e['ticker']] = e
    blocked = {t: b[1] for t, b in blocks.items() if b[0] <= _iso(now) < b[1]}
    return sorted(best.values(), key=order_key), blocked


def fold(requests, now: datetime.datetime) -> list[dict]:
    return fold_state(requests, now)[0]


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _locked(root):
    import fcntl
    d = folder(root)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / '.lock', 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def write_active(root, now: datetime.datetime | None = None, requests=None) -> dict:
    now = _naive_et(now or eastern_now())
    requests = read_requests(root) if requests is None else requests
    active, blocked = fold_state(requests, now)
    doc = {'generated': _iso(now), 'picks': active, 'blocked': blocked,
           'counts': {'active': len(active), 'manual': sum(is_manual(p['source']) for p in active),
                      'feed': sum(not is_manual(p['source']) for p in active), 'requests': len(requests)}}
    _write_atomic(folder(root) / ACTIVE, json.dumps(doc, indent=1) + '\n')
    return doc


def append(root, requests: list[dict], now: datetime.datetime | None = None) -> dict:
    """Append request lines (one write, under the folder lock) and write active.json. Returns the new active doc."""
    if not requests:
        return read_active(root)
    with _locked(root):
        path = folder(root) / REQUESTS
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(''.join(json.dumps(r, sort_keys=False) + '\n' for r in requests))
            handle.flush()
            os.fsync(handle.fileno())
        return write_active(root, now)


def add(root, ticker, reason: str = '', source: str | None = None, expires='day', size_factor: float = 1.0,
        sessions=None, priority=None, side: str = 'long', now=None) -> dict:
    r = make_request(ticker, 'add', side, reason, source, expires, size_factor, sessions, priority, now)
    append(root, [r], now)
    return r


def remove(root, ticker=None, pick_id: str = '', reason: str = '', source: str | None = None, expires='day',
           now=None) -> dict:
    if not ticker and not pick_id:
        raise PickError('remove: a ticker or --id')
    r = make_request(ticker or '', 'remove', 'long', reason, source, expires, 1.0, None, None, now, target_id=pick_id)
    append(root, [r], now)
    return r


def read_active(root) -> dict:
    try:
        doc = json.loads((folder(root) / ACTIVE).read_text(encoding='utf-8'))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ the SIP run's side
def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return env.get('OSA_SIP_PICKS', '').strip().lower() not in ('off', '0', 'no')


def for_run(root, now: datetime.datetime, env=None) -> list[dict]:
    """The picks active at the run's time (every side and session: the run records them all; run_picks chooses):
    active.json's picks whose expires_at is after now, refolded from requests.jsonl when that file is newer (a writer
    stopped between its append and its fold). [] with OSA_SIP_PICKS=off. Never raises."""
    if not enabled(env):
        return []
    try:
        d = folder(root)
        req, act = d / REQUESTS, d / ACTIVE
        if not req.exists():
            return []
        if not act.exists() or req.stat().st_mtime > act.stat().st_mtime + 1e-6:
            picks = fold(read_requests(root), _naive_et(now))
        else:
            picks = [p for p in read_active(root).get('picks') or [] if isinstance(p, dict)]
        now_iso = _naive_et(now).isoformat()
        return sorted((p for p in picks if str(p.get('expires_at') or '') > now_iso), key=order_key)
    except Exception as error:      # noqa: BLE001 - a run never fails on its picks
        log.warning("hot picks not read (%s): none this run", error)
        return []


def run_picks(entries, phase: str) -> list[dict]:
    """The picks a run uses: side long, the run's session among the pick's sessions, one per ticker, in order."""
    out, seen = [], set()
    for p in sorted((e for e in entries or [] if isinstance(e, dict)), key=order_key):
        t = p.get('ticker')
        if not t or t in seen or p.get('side', 'long') != 'long' or phase not in (p.get('sessions') or SESSIONS):
            continue
        seen.add(t)
        out.append(p)
    return out


def add_picks(entries, screened: dict, symbols: list, phase: str) -> list:
    """The run's picks join its analysis (Source 'Hot pick' when no screen found them), after the news hot list."""
    added = []
    for p in run_picks(entries, phase):
        s = p['ticker']
        screened.setdefault(s, {'Ticker': s, 'Source': HOT_PICK_SOURCE})
        if s not in symbols:
            symbols.append(s)
            added.append(s)
    return added


def mark_pick(row: dict, entries, phase: str) -> None:
    """Pick_Id / _Source / _Reason / _Size_Factor / _Priority on an analyzed row that is one of the run's picks."""
    p = next((e for e in run_picks(entries, phase) if e['ticker'] == row.get('Ticker')), None)
    if p is None:
        return
    row.update({'Pick_Id': str(p.get('id') or ''), 'Pick_Source': str(p.get('source') or ''),
                'Pick_Reason': str(p.get('reason') or ''), 'Pick_Size_Factor': float(p.get('size_factor') or 1.0),
                'Pick_Priority': float(p.get('priority') or 0)})


# ------------------------------------------------------------------ the CLI
def _root(args) -> Path:
    if args.data_dir:
        return Path(args.data_dir).expanduser()
    if args.core:
        from .cores import registry
        return Path(registry.resolve(args.core).root)
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()


def _line(p: dict) -> str:
    sf = f" size x{p['size_factor']:g}" if float(p.get('size_factor') or 1) != 1 else ''
    ses = '' if list(p.get('sessions') or SESSIONS) == list(SESSIONS) else f" [{','.join(p['sessions'])}]"
    side = '' if p.get('side') == 'long' else f" {p.get('side')} (recorded, not traded)"
    return (f"  {p['ticker']:<6} {p['source']:<22} until {p['expires_at'][5:16].replace('T', ' ')}{ses} "
            f"p{p.get('priority')}{sf}{side}  {p.get('reason') or ''}  ({p['id']})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_sip_picks.sh', description='Hot picks: add, remove, list, expire '
                                 '(docs/automation/osa_sip_picks.md)')
    ap.add_argument('--data-dir', default=None, help='the OSA data folder (default $OSA_DATA, else ~/osa_data)')
    ap.add_argument('--core', default=None, help="a dev SIP core's own picks (<core root>/picks)")
    sub = ap.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('add', help='add a hot pick')
    a.add_argument('ticker')
    a.add_argument('--reason', default='')
    a.add_argument('--expires', default='day', help='day (20:00, default) | pre (9:30) | regular (16:00) | post (20:00) '
                   '| an ISO time (US Eastern)')
    a.add_argument('--size-factor', type=float, default=1.0, help='0.1-1 (above 1: capped by the trade setting '
                   'pick_size_factor_max, default 1)')
    a.add_argument('--sessions', default='', help='pre,regular,post (default all)')
    a.add_argument('--priority', type=int, default=None, help='0-9, higher first (manual default 5)')
    a.add_argument('--side', default='long', help='long (short is recorded but not traded yet)')
    a.add_argument('--user', default=None, help='the name in source manual:<user> (default the login)')
    a.add_argument('--json', action='store_true')
    r = sub.add_parser('remove', help="remove a ticker's hot picks (a manual remove keeps the feeds out until it expires)")
    r.add_argument('ticker', nargs='?', default='')
    r.add_argument('--id', default='')
    r.add_argument('--reason', default='')
    r.add_argument('--expires', default='day', help='how long the feeds stay out of the ticker (default day)')
    r.add_argument('--user', default=None)
    r.add_argument('--json', action='store_true')
    ls = sub.add_parser('list', help='the active hot picks')
    ls.add_argument('--all', action='store_true', help='every request line of today too')
    ls.add_argument('--json', action='store_true')
    sub.add_parser('expire', help='fold again and rewrite active.json (drops the expired picks)')
    args = ap.parse_args(argv)
    try:
        root = _root(args)
    except Exception as error:      # noqa: BLE001
        print(f"error: {error}", file=sys.stderr)
        return 64
    now = eastern_now()
    try:
        if args.cmd == 'add':
            req = add(root, args.ticker, args.reason, manual_source(args.user), args.expires, args.size_factor,
                      args.sessions or None, args.priority, args.side, now)
            if args.json:
                print(json.dumps(req))
            else:
                print(f"added {req['ticker']} ({req['source']}, until {req['expires_at']}, id {req['id']})")
                if req['size_factor'] > 1:
                    print("note: a size factor above 1 is capped by the trade setting pick_size_factor_max (default 1)")
                if req['side'] != 'long':
                    print("note: short picks are recorded but not traded yet")
            return 0
        if args.cmd == 'remove':
            req = remove(root, args.ticker or None, args.id, args.reason, manual_source(args.user), args.expires, now)
            print(json.dumps(req) if args.json else f"removed {req['ticker'] or req.get('target_id')} "
                  f"(feeds kept out until {req['expires_at']})")
            return 0
        if args.cmd == 'expire':
            before = read_active(root).get('picks') or []
            doc = write_active(root, now)
            gone = sorted({p['ticker'] for p in before} - {p['ticker'] for p in doc['picks']})
            print(f"{doc['counts']['active']} active, expired or removed since the last fold: {', '.join(gone) or 'none'}")
            return 0
        reqs = read_requests(root)
        active, blocked = fold_state(reqs, now)
        if args.json:
            print(json.dumps({'now': _iso(now), 'picks': active, 'blocked': blocked}, indent=1))
            return 0
        print(f"{len(active)} active hot pick(s) at {_iso(now)} ({folder(root)}):")
        for p in active:
            print(_line(p))
        if blocked:
            print("kept out of the feeds (manual remove): " + ', '.join(f"{t} until {u[11:16]}" for t, u in blocked.items()))
        if args.all:
            day = now.date().isoformat()
            print("today's requests:")
            for q in reqs:
                if q['created'].startswith(day):
                    print(f"  {q['created'][11:]} {q['action']:<6} {q.get('ticker') or q.get('target_id', ''):<6} "
                          f"{q['source']} {q.get('reason') or ''}")
        return 0
    except PickError as error:
        print(f"error: {error}", file=sys.stderr)
        return 64
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
