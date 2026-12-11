# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
automate/osa_news.sh - the news stack from the command line:

  fetch SYM ... [--api A,B] [--no-store]    read the symbols' news through the stack now (into the store)
  show SYM [--days N] [--kinds K,K] [--json] the symbol's news from the database, newest first
  feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
                                            read only: the items as JSON lines, oldest first (12/02/2026: OCA and
                                            OOA read the OSA news database with it; feed.py)
  email-rules [--filters FILE] [--only NAME,NAME] [--apply]
                                            the email API's rules from Thunderbird's message filters (email_rules.py;
                                            --apply writes the shared settings file only when DEV owns the mailbox)
  status [--json]                           the database and the news manager
  apis [--init] [--json]                    every API: kind, implemented, keys, settings file
  check [--symbols S,S] [--api A,B]         read-only: asks each usable API once (nothing stored), shows its
                                            status, items, time and first headline; keys are never printed
  hot [--hours N] [--json]                  the news hot list (explode / up_lot / down_lot / dumped items)
  rate "headline" [--summary TEXT]          how the rating rules rate a headline (to tune the rules)
  facts [--symbols A,B] [--max N]           the nightly facts cache (cash runway, float, short float ...)
  keys [--import | --set VAR] [--apply]                where each news key comes from (encrypted store, dev file, environment;
                                            never a value); --import copies the old plain dev file into the store
  rebuild                                   writes every by_symbol index again from the day files
  archive [--apply]                         lists (dry run) or gzips the days older than keep_days
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import time

from . import apis as stack
from . import paths, reader
from .fetch import fetch_symbols
from .items import _et, parse_iso
from .store import Store


def local(ts_text: str) -> str:
    ts = parse_iso(ts_text)
    return ts.astimezone(_et()).strftime('%m/%d %H:%M') if ts else '?'


def print_items(items, width: int = 110) -> None:
    for i in items:
        tags = f" [{', '.join(i.get('tags') or [])}]" if i.get('tags') else ''
        src = '+'.join(i.get('apis') or [])
        print(f"{local(i.get('time'))}  {i.get('kind', ''):<13} {(i.get('title') or '')[:width]}{tags}")
        print(f"{'':13} {i.get('publisher') or '-'} via {src}  {i.get('url') or ''}")


def cmd_fetch(args) -> int:
    names = args.api.split(',') if args.api else None
    store = None if args.no_store else Store(paths.news_root())
    out = fetch_symbols(args.symbols, names=names, store=store)
    for name, rec in out['apis'].items():
        err = rec.get('error') or (f"{len(rec['errors'])} partial errors: {rec['errors'][0][1][:80]}" if rec['errors'] else '')
        print(f"{name:<13} {rec['items']:>4} items  {rec['requests']:>3} requests  {rec['seconds']:>6.2f}s  {err}")
    if out.get('stats'):
        print(f"store: {out['stats']['new']} new, {out['stats']['merged']} merged, {out['stats']['symbols']} symbols")
    for s in args.symbols:
        mine = [i for i in out['items'] if s.upper() in i['symbols']]
        print(f"\n{s.upper()}: {len(mine)} items")
        print_items(sorted(mine, key=lambda i: i['time'], reverse=True)[:args.limit])
    return 0 if out['items'] or not out['apis'] else 2


def cmd_show(args) -> int:
    kinds = args.kinds.split(',') if args.kinds else None
    items = reader.news_for(args.symbol, days=args.days, kinds=kinds, limit=args.limit)
    if args.json:
        print(json.dumps(items, indent=1))
        return 0
    s = reader.summarize(items)
    print(f"{args.symbol.upper()}: {s['count']} items in {args.days:g} days; tags "
          f"{', '.join(f'{k} {v}' for k, v in s['tags'].items()) or '-'}; via {', '.join(s['apis']) or '-'}")
    print_items(items)
    return 0


def cmd_feed(args) -> int:
    from .feed import feed, parse_since
    from .items import utc_now
    now = utc_now()
    try:
        since = parse_since(args.since) if args.since else now - datetime.timedelta(hours=args.hours or 24)
    except ValueError as error:
        print(f"ERROR - {error}", file=sys.stderr)
        return 64
    split = lambda v: [s for s in (v or '').split(',') if s.strip()]        # noqa: E731
    lines, save_cursor = feed(paths.store_root(), since, split(args.symbols), split(args.apis), split(args.kinds),
                              args.cursor, args.limit, now=now, window_given=bool(args.since or args.hours))
    try:
        for line in lines:
            sys.stdout.write(line + '\n')
        sys.stdout.flush()
    except OSError:
        return 1
    if save_cursor:
        save_cursor()                       # after the items are out
    return 0


def cmd_email_rules(args) -> int:
    import os
    from .apis.email_imap import dev_owns_mailbox
    from .email_rules import apply_rules, compile_rules, default_filters_file
    path = args.filters or default_filters_file()
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            text = handle.read()
    except (OSError, TypeError):
        print(f"ERROR - no Thunderbird filter file ({path or 'no default profile'}): give --filters FILE",
              file=sys.stderr)
        return 1
    rules, notes = compile_rules(text, (args.only or '').split(','))
    for n in notes:
        print(f"note: {n}", file=sys.stderr)
    if not args.apply:
        print(json.dumps(rules, indent=1, ensure_ascii=False))
        return 0
    owner, why = dev_owns_mailbox()
    target = os.path.join(paths.api_dir('email'), 'api_settings.json')
    if not owner:
        # the settings file is prod's too (shared $OSA_DATA): DEV writes it only when it owns the mailbox
        print(f"ERROR - not written: {target} is prod's email settings and {why}", file=sys.stderr)
        return 1
    try:
        updated, added = apply_rules(rules, target)
    except ValueError as error:
        print(f"ERROR - {error}", file=sys.stderr)
        return 1
    print(f"{target}: {updated} rules updated, {added} added")
    return 0


def cmd_status(args) -> int:
    st = Store(paths.news_root()).stats()
    mgr = reader.manager_state()
    if args.json:
        print(json.dumps({'store': st, 'manager': mgr}, indent=1, default=str))
        return 0
    lw = st.get('last_write')
    print(f"News database {paths.news_root()}: {st['days']} days ({st['first_day']} .. {st['last_day']}), "
          f"{st['today_items']} items today, {st['symbols']} symbols indexed, last write "
          f"{'-' if not lw else datetime.datetime.fromtimestamp(lw).strftime('%m/%d %H:%M:%S')}")
    age = mgr.get('heartbeat_age')
    up = mgr.get('running') and age is not None and age < reader.FRESH_SEC
    print(f"News manager: {'running' if up else 'not running'}"
          f"{'' if age is None else f' (heartbeat {age:.0f}s ago)'} - osa_news_manager.sh status for more")
    return 0


def cmd_apis(args) -> int:
    rows = []
    for api in stack.all_apis():
        if args.init and api.IMPLEMENTED:
            from .apis.framework import write_settings
            path = write_settings(api)
            if path:
                print(f"wrote {path}")
        rows.append(api.describe())
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    print(f"{'API':<13} {'kind':<12} {'impl':<5} {'keys':<38} usable")
    for r in rows:
        print(f"{r['name']:<13} {r['kind']:<12} {'yes' if r['implemented'] else 'no':<5} "
              f"{', '.join(r['keys']) or '-':<38} {r['available']}")
    return 0


def print_keys() -> None:
    from .keys import status
    rows, err = status()
    print(f"{'Key':<22} {'record':<18} {'store':<6} {'dev file':<9} {'loaded':<6}")
    for var, record, store, dev, env in rows:
        print(f"{var:<22} {record:<18} {store:<6} {dev:<9} {env:<6}")
    if err:
        print(f"(the encrypted store could not be read here: {err})")
    import os
    from .secrets import env_file
    if os.path.lexists(env_file()):          # 12/10/2026: never read, named as refused (news_ops.h print_keys)
        print(f"(plaintext key file refused: {env_file()}; move the keys into the encrypted secrets store: "
              "automate/osa_key_files_migrate.sh --dry-run, then automate/osa_key_files_migrate.sh)")
    print()


def cmd_keys(args) -> int:
    if args.set_var:
        from .keys import set_key
        return set_key(args.set_var, apply=args.apply)
    if args.do_import:
        from .keys import import_keys
        return import_keys(apply=args.apply)
    print_keys()
    return 0


def cmd_check(args) -> int:
    import os
    os.environ['OSA_NEWS_READ_ONLY'] = '1'    # the email API: EXAMINE only, nothing marked read or moved (12/02/2026)
    print_keys()
    symbols = [s.strip().upper() for s in args.symbols.split(',') if s.strip()]
    names = args.api.split(',') if args.api else list(stack.NEWS_API_NAMES)
    bad = 0
    print(f"{'API':<13} {'status':<8} {'items':>5} {'secs':>6}  detail")
    for name in names:
        api = stack.get(name)
        why = api.available()
        if why:
            print(f"{name:<13} {'off':<8} {'':>5} {'':>6}  {why}")
            continue
        t0 = time.time()
        try:
            res = api.fetch(() if api.KIND == 'market_wide' else symbols)
        except Exception as error:      # noqa: BLE001 - reported, redacted
            bad += 1
            print(f"{name:<13} {'FAIL':<8} {'':>5} {time.time() - t0:>6.2f}  {api.redact(error)[:120]}")
            continue
        newest = max(res.items, key=lambda i: i['time']) if res.items else None
        detail = f"newest {local(newest['time'])} {newest['symbols'][0]}: {newest['title'][:70]}" if newest else 'no items'
        if res.errors:
            detail += f" ({len(res.errors)} partial errors, first: {res.errors[0][1][:60]})"
        print(f"{name:<13} {'ok':<8} {len(res.items):>5} {time.time() - t0:>6.2f}  {detail}")
    return 1 if bad else 0


def cmd_hot(args) -> int:
    from .hot import read_hot, refilter
    if args.refilter:
        gone = refilter(apply=args.apply)
        for e in gone:
            print(f"{'removed' if args.apply else 'would remove'}: {e['symbol']:<6} {e['rating']:<10} {e['title'][:90]}")
        print(f"{len(gone)} hot item(s) only mention their ticker" + ('' if args.apply or not gone else
                                                                     ' (dry run: --apply)'))
        return 0
    entries = read_hot(max_age_min=args.hours * 60)
    if args.json:
        print(json.dumps(entries, indent=1))
        return 0
    print(f"News hot list: {len(entries)} item(s) in {args.hours:g} hours")
    for e in entries:
        lag = ''
        p, s = parse_iso(e.get('published')), parse_iso(e.get('seen'))
        if p and s:
            lag = f" seen +{(s - p).total_seconds() / 60:.0f} min"
        print(f"{local(e['published'])}  {e['symbol']:<6} {e['rating']:<11} {e.get('rule', ''):<22} "
              f"{(e.get('title') or '')[:80]}")
        print(f"{'':13} {e.get('publisher') or '-'} via {'+'.join(e.get('apis') or [])}, liquidity "
              f"{e.get('liquidity')}{lag}")
    return 0


def cmd_rate(args) -> int:
    from .rating import rate
    r, rule, conf = rate({'title': args.headline, 'summary': args.summary})
    print(f"{r} ({rule}, confidence {conf})")
    return 0


def cmd_facts(args) -> int:
    from .facts import build_cache
    symbols = [s.strip() for s in args.symbols.split(',') if s.strip()] or None
    from .facts import FactsBusy
    try:
        st = build_cache(symbols=symbols, max_symbols=args.max, rate_per_min=args.rate, fresh_hours=args.fresh_hours,
                         workers=args.workers, runway_max_cap=args.runway_max_cap, max_minutes=args.max_minutes,
                         request_timeout=args.request_timeout, progress=lambda text: print(text, flush=True))
    except FactsBusy as error:
        print(f"facts: {error}")
        return 3
    print(f"Facts cache: {st['symbols']} symbols ({st['large']} large left out), {st['fresh']} still fresh, "
          f"{st['fam']} from the FAM cache, {st['yahoo']} from Yahoo, {st['failed']} failed"
          f"{', stopped at --max-minutes' if st['timed_out'] else ''}", flush=True)
    if st['failed'] or st['timed_out']:     # a Yahoo request may still hang in its thread: never wait for it
        import os
        import sys
        sys.stderr.flush()
        os._exit(0)
    return 0


def cmd_calibrate(args) -> int:
    from .calibrate import CalibrateBusy, calibrate, report
    try:
        doc = calibrate(days=args.days, min_n=args.min_n, max_minutes=args.max_minutes, max_symbols=args.max_symbols)
    except CalibrateBusy as error:
        print(f"calibrate: {error}")
        return 3
    print(json.dumps(doc, indent=1) if args.json else report(doc))
    return 0


def cmd_rebuild(args) -> int:
    out = Store(paths.news_root(), keep_days=args.keep_days).rebuild()
    print(f"Rebuilt {out['symbols']} symbol indexes from {out['items']} items")
    return 0


def cmd_archive(args) -> int:
    days = Store(paths.news_root(), keep_days=args.keep_days).archive(apply=args.apply)
    if not days:
        print(f"No day older than {args.keep_days} days")
    elif args.apply:
        print(f"Archived {len(days)} days: {days[0]} .. {days[-1]}")
    else:
        print(f"DRY RUN - would archive {len(days)} days ({days[0]} .. {days[-1]}); pass --apply")
    return 0


def cmd_learn(args) -> int:
    from .learn.cli import run
    return run(args)


def build_parser():
    p = argparse.ArgumentParser(prog='osa_news', description='OSA news reader and news database')
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('fetch', help='read symbols through the stack now')
    s.add_argument('symbols', nargs='+')
    s.add_argument('--api', default='', help='only these APIs (comma separated)')
    s.add_argument('--no-store', action='store_true', help='do not write the items to the database')
    s.add_argument('--limit', type=int, default=10)
    s = sub.add_parser('show', help="a symbol's news from the database")
    s.add_argument('symbol')
    s.add_argument('--days', type=float, default=7)
    s.add_argument('--kinds', default='')
    s.add_argument('--limit', type=int, default=50)
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('feed', help='read only: the news items as JSON lines, oldest first (OCA / OOA)')
    s.add_argument('--since', default='', help='an ISO time or Unix seconds (default: --hours back)')
    s.add_argument('--hours', type=float, default=0, help='hours back (default 24)')
    s.add_argument('--symbols', default='')
    s.add_argument('--apis', default='')
    s.add_argument('--kinds', default='')
    s.add_argument('--cursor', default='', help="the reader's own cursor file: only what is new since its last run")
    s.add_argument('--limit', type=int, default=0, help='the newest N only')
    s = sub.add_parser('email-rules', help="the email API's rules from Thunderbird's message filters")
    s.add_argument('--filters', default='', help='msgFilterRules.dat (default: the default profile, Gmail account)')
    s.add_argument('--only', default='', help='only these filter names (comma separated)')
    s.add_argument('--apply', action='store_true', help='write them into news/email/api_settings.json')
    s = sub.add_parser('status', help='the database and the manager')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('apis', help='the API stack')
    s.add_argument('--init', action='store_true', help='write each API settings file that does not exist yet')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('check', help='read-only check of every usable API (nothing stored, keys never shown)')
    s.add_argument('--symbols', default='AAPL')
    s.add_argument('--api', default='')
    s = sub.add_parser('hot', help='the news hot list')
    s.add_argument('--hours', type=float, default=24)
    s.add_argument('--refilter', action='store_true',
                   help='list (--apply: remove) the hot items whose ticker is only mentioned, not the subject')
    s.add_argument('--apply', action='store_true')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('rate', help='rate a headline with the rating rules')
    s.add_argument('headline')
    s.add_argument('--summary', default='')
    s = sub.add_parser('facts', help='build the nightly facts cache')
    s.add_argument('--symbols', default='')
    s.add_argument('--max', type=int, default=1500)
    s.add_argument('--rate', type=float, default=300, help='Yahoo requests a minute (all workers together)')
    s.add_argument('--workers', type=int, default=6, help='Yahoo requests at once')
    s.add_argument('--max-minutes', type=float, default=30, help='stop (saving what was read) after this long')
    s.add_argument('--request-timeout', type=float, default=30, help='a Yahoo request unanswered this long fails')
    s.add_argument('--runway-max-cap', type=float, default=2e9,
                   help='only companies under this market cap (or unknown) are read for the cash runway; 0 = all')
    s.add_argument('--fresh-hours', type=float, default=20,
                   help='skip symbols read less than this long ago (resumes a stopped run; 0 = read them all)')
    s = sub.add_parser('calibrate', help='how often each rating / rule was right about the next price move')
    s.add_argument('--days', type=int, default=90)
    s.add_argument('--min-n', type=int, default=20, help='items a rule needs before it is calibrated')
    s.add_argument('--max-minutes', type=float, default=20, help='no new Yahoo request after this long')
    s.add_argument('--max-symbols', type=int, default=3000, help='at most this many symbols (the most named first)')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('keys', help='where each news key comes from (never a value); --import to the encrypted store')
    s.add_argument('--import', dest='do_import', action='store_true',
                   help='copy the old plain dev key file into the encrypted secrets database (dry run)')
    s.add_argument('--set', dest='set_var', metavar='VARIABLE', default='',
                   help='one key typed at a hidden prompt into the encrypted secrets database (dry run)')
    s.add_argument('--apply', action='store_true', help='with --import / --set: write the records')
    s = sub.add_parser('learn', help='the runner-learning job: runners, signals, misses, priors, phrases (read-only)')
    from .learn.cli import add_arguments
    add_arguments(s)
    for name, text in (('rebuild', 'rebuild the by_symbol indexes'), ('archive', 'gzip days older than keep_days')):
        s = sub.add_parser(name, help=text)
        s.add_argument('--keep-days', type=int, default=90)
        if name == 'archive':
            s.add_argument('--apply', action='store_true', help='archive (default: dry run)')
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not args.command:
        build_parser().print_help()
        return 64
    return {'fetch': cmd_fetch, 'show': cmd_show, 'feed': cmd_feed, 'email-rules': cmd_email_rules, 'status': cmd_status, 'apis': cmd_apis, 'check': cmd_check,
            'hot': cmd_hot, 'rate': cmd_rate, 'facts': cmd_facts, 'calibrate': cmd_calibrate, 'keys': cmd_keys, 'learn': cmd_learn, 'rebuild': cmd_rebuild, 'archive': cmd_archive}[args.command](args)


if __name__ == '__main__':
    sys.exit(main())
