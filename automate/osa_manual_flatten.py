#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_manual_flatten.py - one-off PAPER flatten of positions carried overnight (design rule 11/12 20:29: "Sell them at
4 AM" for NTHI 177 / MTRI 36 left by the unfilled 19:55 flatten). Not trading code: the SIP trader never sees
these orders (client ids osam<yymmdd>..., not its osa<yymmdd> prefix) and treats the tickers as held outside it.

  osa_manual_flatten.py --day 2026-11-13 --stale-prefix osa261112 NTHI:177 MTRI:36 [--place | --dry-run] [--fake-broker]

A DRY RUN unless --place (as PROD's osa_trader manual-flatten, the owner's go 11/20; --dry-run is still taken): a dry
run reads the account read-only and shows the cancel / place lines without sending them. --place asks the DRCM node
gate first (automate/drtrade_node_gate.sh, as the trader's commands): a node that is not trading the paper account
runs nothing (exit 3). The step automate/osa_steps/manual_flatten.sh adds --place unless it is given --dry-run.

1. Cancel any still-open order for those tickers whose client id starts with --stale-prefix, then wait (up to
   --cancel-wait seconds) for each cancel to reach a final status and read the positions again before sizing the
   sells: a stale SELL that fills while its cancel is in flight never leaves a new SELL for shares already sold (a
   short, or a reject on the CASH paper account). A ticker whose cancel is not confirmed gets no order (alerted).
2. Quote snapshot; no bid and no last trade / prior close for a ticker = place nothing for it and alert.
3. SELL LIMIT, session ALL, DAY, at bid - first_pct% (at least min_cents under the bid), for min(asked, held) shares
   (never more than the account holds; nothing when it holds none).
   The bid sanity band (11/13 04:16: MTRI bid 7.51 against an 18.35 close sold about $380 too low): a bid more than
   --bid-band-pct (10) under max(last trade, prior close) is junk: the limit is priced from the last trade (else
   the prior close) instead, and the run alerts. No limit ever goes under that band floor.
4. At +reprice_after seconds (twice by default), sync; anything unfilled is replaced at the current sane bid -
   second_pct% (never under the band floor).
   A broker error on one ticker (place, sync, re-price) is logged for that ticker; the others go on, and the
   report and alert still run.
5. Report: every step goes to $OSA_DATA/trading/webull/paper/manual_flatten_<yyyymmdd>.jsonl; the summary is
   emailed and pushed (automate/osa_alert_mail.sh / osa_alert_push.sh) and printed.
PAPER ONLY: the broker is made with mode 'paper'; anything else is refused. Never prints keys or account ids.
Exit codes: 0 all sold, 1 something unsold / an error, 2 no bid (nothing placed), 3 the node gate refused, 64 usage.
"""

import argparse
import datetime
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / 'python' / 'osa_sip'))

FINAL = {'FILLED', 'CANCELLED', 'FAILED', 'REJECTED', 'EXPIRED'}


def now_s():
    return datetime.datetime.now().strftime('%Y-%m-%dT%H:%M:%S')


class Log:
    def __init__(self, path, dry):
        self.path, self.dry, self.lines = path, dry, []

    def __call__(self, event, **kw):
        rec = {'time': now_s(), 'event': event, **kw}
        if self.dry:
            rec['dry_run'] = True
        self.lines.append(rec)
        print(json.dumps(rec), flush=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, 'a') as f:
                f.write(json.dumps(rec) + '\n')
        except OSError as e:
            print('log write failed: {}'.format(e), file=sys.stderr)


def price_text(p):
    return '{:.4f}'.format(p) if p < 1 else '{:.2f}'.format(p)


def limit_under(bid, pct, min_cents):
    p = min(bid * (1 - pct / 100.0), bid - min_cents / 100.0)
    p = round(p, 4 if p < 1 else 2)
    return max(p, 0.01)


SIP_MAX_AGE = 300          # seconds: an older Alpaca SIP trade confirms nothing


def sane_limit(quote, pct, min_cents, band_pct, confirm_pct=25.0, tol_pct=5.0, now=None):
    """(limit, base, note) from a snapshot row {'bid', 'ask', 'last', 'close'}, the trader's rule
    (python/osa_sip/osa_sip/broker/flatten_price.py): ONE anchor, max(last trade, prior close), sets the band and
    the floor. A bid is used only at or over the floor, capped at the last trade and the ask (a junk high bid);
    else the limit is priced from the last trade, or from the anchor when that trade is itself under the floor (a
    junk print). No limit is ever under the floor. (None, None, why) when there is nothing to price from."""
    q = quote or {}
    bid, ask, last, close = q.get('bid'), q.get('ask'), q.get('last'), q.get('close')
    anchor = max([x for x in (last, close) if x] or [0])
    if not anchor:
        if not bid:
            return None, None, 'no bid and no last trade or prior close'
        return None, None, 'bid {} with no last trade or prior close to check it against: nothing placed'.format(bid)
    floor = anchor * (1 - band_pct / 100.0)
    notes = []
    suspect = False
    if last and last < floor:
        drop = 1 - last / anchor
        sip, sip_t = q.get('sip'), q.get('sip_time')    # the Alpaca SIP last trade and its time (epoch s)
        now = time.time() if now is None else now
        fresh = bool(sip and sip_t is not None and now - sip_t <= SIP_MAX_AGE)
        confirmed = drop * 100 <= confirm_pct or bool(fresh and abs(sip - last) <= tol_pct / 100.0 * last)
        book_low = bool(ask and bid and ask < floor and bid < floor and bid <= ask)    # both sides, not crossed
        if book_low and not confirmed:
            suspect = True
            notes.append('unconfirmed extreme drop: the last trade {} is {:.0f}% under {} (no SIP trade near it): '
                         'held at the floor {:.2f}, sell by hand if real'.format(last, 100 * drop, anchor, floor))
        elif book_low:                      # bid AND ask agree: a real drop, the trade anchors
            notes.append('real drop over {:g}%: the last trade {} and the ask {} are under {:.2f} ({})'.format(
                band_pct, last, ask, floor, anchor))
            anchor = last
            floor = anchor * (1 - band_pct / 100.0)
        else:                               # a bid or ask at the floor, or one missing: a junk print (hold)
            suspect = True
            notes.append('the last trade {} is {:.0f}% under {}: suspect, the floor {:.2f} stands'.format(
                last, 100 * (1 - last / anchor), anchor, floor))
    if bid and bid >= floor:
        base = min([bid] + [x for x in ((None if suspect else last), ask) if x and x > 0])   # never a junk print
        if base < bid:
            notes.append('bid {} is over the last / ask: capped at {}'.format(bid, base))
    else:
        base = last if last and last >= floor else anchor
        what = 'last trade' if base == last else 'anchor (max of last trade, prior close)'
        notes.append(('bid {} is {:.0f}% under {} (band {}%): priced from the {} {}'.format(
            bid, 100 * (1 - bid / anchor), anchor, band_pct, what, base)
            if bid else 'no bid: priced from the {} {}'.format(what, base)))
    p = max(limit_under(base, pct, min_cents), floor)
    return round(p, 4 if p < 1 else 2), base, '; '.join(notes)


class FakeBroker:
    """Tests: positions, a quote and fills on request (OSA_FAKE_FILL=NTHI,MTRI fills those on the 2nd sync)."""
    def __init__(self):
        self.pos = {'NTHI': 177.0, 'MTRI': 36.0}
        self.bids = {'NTHI': 4.71, 'MTRI': 16.0}
        self.last = {'NTHI': 4.85, 'MTRI': 16.2}
        self.close = {'NTHI': 4.85, 'MTRI': 16.5}
        self.asks, self.sip = {}, {}
        if os.environ.get('OSA_FAKE_JUNKBID'):       # 11/13 04:16: junk pre-market bids, no trades yet
            self.bids, self.last, self.close = {'NTHI': 1.96, 'MTRI': 7.51}, {}, {'NTHI': 4.85, 'MTRI': 18.35}
        if os.environ.get('OSA_FAKE_THIN'):          # a thin Webull book: 1.96 / 2.00, a 1.98 print, close 4.85
            self.bids, self.asks, self.last = {'NTHI': 1.96, 'MTRI': 16.0}, {'NTHI': 2.00}, {'NTHI': 1.98, 'MTRI': 16.2}
            self.close = {'NTHI': 4.85, 'MTRI': 16.5}
        for item in filter(None, os.environ.get('OSA_FAKE_SIP', '').split(',')):    # TICKER:PRICE[:AGE_S]
            t, _, rest = item.partition(':')
            p, _, age = rest.partition(':')
            self.sip[t] = (float(p), time.time() - float(age or 0))
        self.open = {'osa261112NTHIflv1': {'symbol': 'NTHI', 'status': 'SUBMITTED'}}
        self.orders, self.syncs, self.stale = {}, 0, {}
        # OSA_FAKE_STALE_FILL=NTHI: that ticker's stale SELL fills while its cancel is in flight (its shares are gone);
        # OSA_FAKE_STALE_STUCK=NTHI: its cancel is never confirmed; OSA_FAKE_PLACE_ERROR=NTHI: place raises
        self.stale_fill = set(filter(None, os.environ.get('OSA_FAKE_STALE_FILL', '').split(',')))
        self.stale_stuck = set(filter(None, os.environ.get('OSA_FAKE_STALE_STUCK', '').split(',')))
        self.place_error = set(filter(None, os.environ.get('OSA_FAKE_PLACE_ERROR', '').split(',')))
        self.fill = set(filter(None, os.environ.get('OSA_FAKE_FILL', '').split(',')))
        if os.environ.get('OSA_FAKE_NOBID'):
            self.bids['MTRI'] = None
        self.mode, self.read_only = 'paper', False

    def positions(self):
        return dict(self.pos)

    def open_order_details(self):
        return dict(self.open)

    def cancel(self, cid):
        d = self.open.pop(cid, None) or {}
        sym = d.get('symbol')
        if sym in self.stale_fill:
            self.stale[cid] = 'FILLED'
            self.pos[sym] = 0.0
        elif sym in self.stale_stuck:
            self.stale[cid] = 'PENDING_CANCEL'
        else:
            self.stale[cid] = 'CANCELLED'
        return {'client_order_id': cid}

    def snapshot(self, syms):
        return {s: {'bid': self.bids.get(s), 'ask': self.asks.get(s), 'last': self.last.get(s),
                    'close': self.close.get(s), 'sip': (self.sip.get(s) or (None, None))[0],
                    'sip_time': (self.sip.get(s) or (None, None))[1]} for s in syms}

    def place(self, orders):
        for o in orders:
            if o['symbol'] in self.place_error:
                raise RuntimeError('fake broker: place refused')
            self.orders[o['client_order_id']] = dict(o, status='SUBMITTED', filled='0')
        return {'ok': True}

    def replace(self, cid, limit_price=None):
        self.orders[cid]['limit_price'] = price_text(limit_price)
        return {'ok': True}

    def order(self, cid):
        if cid in self.stale:
            return {'status': self.stale[cid], 'filled_quantity': '0'}
        self.syncs += 1
        o = self.orders[cid]
        if o['symbol'] in self.fill and self.syncs >= 2:
            o.update(status='FILLED', filled=o['quantity'])
        return {'status': o['status'], 'filled_quantity': o['filled'], 'filled_price': o.get('limit_price')}


class PaperBroker:
    def __init__(self, data_dir, dry):
        logging.disable(logging.WARNING)
        from osa_sip.broker.settings import TradePaths
        from osa_sip.broker.apis import webull as W
        self.W = W
        self.b = W.make_broker('paper', TradePaths(Path(data_dir)), read_only=dry)
        if self.b.mode != 'paper':
            raise SystemExit('REFUSED: not the paper broker')

    def positions(self):
        return self.b.positions()

    def open_order_details(self):
        return self.b.open_order_details()

    def cancel(self, cid):
        return self.b.cancel(cid)

    def snapshot(self, syms):
        md = self.b._market_data()
        if md is None:
            return {}
        data = self.b._call('quotes', md.get_snapshot, ','.join(syms), 'US_STOCK', extend_hour_required=True)
        out = {}
        for q in self.W._items(data):
            try:
                bid = float(q.get('bid')) if q.get('bid') not in (None, '') else None
            except (TypeError, ValueError):
                bid = None
            row = {'bid': bid if bid and bid > 0 else None, 'ask': None}
            # close: the snapshot's latest regular close ('close'; pre_close is the session before), as the trader
            for key, names in (('ask', ('ask',)), ('last', ('extend_hour_last_price', 'price')),
                               ('close', ('close', 'pre_close'))):
                for n in names:
                    try:
                        v = float(q.get(n))
                    except (TypeError, ValueError):
                        continue
                    if v > 0:
                        row[key] = v
                        break
            out[str(q.get('symbol')).upper()] = row
        try:                                    # the Alpaca SIP last trades (market data, not a broker call)
            sys.path.insert(0, str(REPO / 'python' / 'osa_news'))
            from osa_news import bars as nb
            if not nb.alpaca_paused():
                for sym, sn in nb.alpaca_snapshots(list(syms), feed='sip', timeout=5).items():
                    tr = (sn or {}).get('latestTrade') or {}
                    if tr.get('p') and tr.get('t') and str(sym).upper() in out:
                        ts = datetime.datetime.fromisoformat(str(tr['t'])[:26].rstrip('Z') + '+00:00').timestamp()
                        out[str(sym).upper()].update(sip=float(tr['p']), sip_time=ts)
        except Exception as e:
            print('SIP snapshot unavailable: {}'.format(type(e).__name__), file=sys.stderr)
        return out

    def place(self, orders):
        return self.b.place(orders)

    def replace(self, cid, limit_price=None):
        return self.b.replace(cid, limit_price=limit_price)

    def order(self, cid):
        return self.b.order(cid) or {}


def alert(subject, text, log):
    for cmd in (['osa_alert_mail.sh', subject], ['osa_alert_push.sh']):
        try:
            p = subprocess.run([str(HERE / cmd[0])] + cmd[1:], input=text, universal_newlines=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=90)
            log('alert', via=cmd[0], rc=p.returncode)
        except Exception as e:
            log('alert', via=cmd[0], rc='error {}'.format(type(e).__name__))


def node_gate():
    """(True, '') when this node may trade the paper account now: the trader's own gate (broker/cli.py node_gate,
    automate/drtrade_node_gate.sh; a DRCM node without the script fails closed)."""
    from osa_sip.broker import cli
    return cli.node_gate('manual_flatten', 'paper', os.environ)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('positions', nargs='+', help='TICKER:SHARES')
    ap.add_argument('--day', required=True, help='YYYY-MM-DD (the client id date)')
    ap.add_argument('--stale-prefix', default='')
    ap.add_argument('--first-pct', type=float, default=3.0)
    ap.add_argument('--second-pct', type=float, default=5.0)
    ap.add_argument('--min-cents', type=float, default=5.0)
    ap.add_argument('--bid-band-pct', type=float, default=10.0,
                    help='a bid more than this %% under max(last trade, prior close) is never used (default 10)')
    ap.add_argument('--confirm-drop-pct', type=float, default=25.0,
                    help='a drop deeper than this needs the Alpaca SIP last trade to agree (default 25)')
    ap.add_argument('--reprice-after', type=float, default=150.0, help='seconds between syncs (default 150)')
    ap.add_argument('--reprices', type=int, default=2)
    ap.add_argument('--cancel-wait', type=float, default=60.0,
                    help='seconds to wait for the stale cancels to be final before sizing the sells (default 60)')
    ap.add_argument('--place', action='store_true', help='send the orders (without it: a dry run)')
    ap.add_argument('--dry-run', action='store_true', help='read-only broker: place / replace / cancel shown only '
                                                           '(the default; wins over --place)')
    ap.add_argument('--fake-broker', action='store_true', help='tests: no network at all')
    ap.add_argument('--no-alert', action='store_true')
    a = ap.parse_args(argv)
    data = Path(os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data'))
    ymd = a.day.replace('-', '')
    write = a.place and not a.dry_run
    if write and not a.fake_broker:
        ok, why = node_gate()
        if not ok:
            print('this node is not trading the paper account ({}): manual-flatten not run'.format(why))
            return 3
    log = Log(data / 'trading' / 'webull' / 'paper' / 'manual_flatten_{}.jsonl'.format(ymd), not write or a.fake_broker)
    want = {}
    for p in a.positions:
        t, _, q = p.partition(':')
        if not t or not q.isdigit():
            print('bad position {!r} (TICKER:SHARES)'.format(p), file=sys.stderr)
            return 64
        want[t.upper()] = int(q)
    b = FakeBroker() if a.fake_broker else PaperBroker(data, not write)
    log('start', want=want, first_pct=a.first_pct, second_pct=a.second_pct, mode='paper')

    held = {k.upper(): float(v if not isinstance(v, dict) else v.get('quantity') or v.get('qty') or 0)
            for k, v in b.positions().items()}
    sell = {t: int(min(q, held.get(t, 0))) for t, q in want.items()}
    log('positions', held={t: held.get(t, 0) for t in want}, sell=sell)

    cancelled, failed = {}, {}           # failed: ticker -> why nothing (more) was done for it (a broker error)
    for cid, d in b.open_order_details().items():
        sym = str(d.get('symbol') or '').upper()
        if a.stale_prefix and cid.startswith(a.stale_prefix) and sym in want:
            log('cancel_stale', ticker=sym, client_order_id=cid)
            if write:
                try:
                    b.cancel(cid)
                    cancelled[cid] = sym
                except Exception as e:
                    failed[sym] = 'cancel of {} failed: {}'.format(cid, type(e).__name__)
                    log('cancel_failed', ticker=sym, client_order_id=cid, error=type(e).__name__)
    if cancelled:
        # the cancels are fire-and-forget: wait for each to be final, then size the sells from the positions as they
        # are now (a stale SELL that filled meanwhile sold those shares already)
        pending = dict(cancelled)
        deadline = time.time() + (a.cancel_wait if not a.fake_broker else 0)
        while True:
            for cid in list(pending):
                try:
                    st = str((b.order(cid) or {}).get('status') or '').upper()
                except Exception as e:
                    st = 'error {}'.format(type(e).__name__)
                if st in FINAL:
                    log('cancel_final', ticker=pending[cid], client_order_id=cid, status=st)
                    del pending[cid]
            if not pending or time.time() >= deadline:
                break
            time.sleep(2)
        for cid, sym in pending.items():
            failed[sym] = 'the cancel of {} is not confirmed'.format(cid)
            log('cancel_unconfirmed', ticker=sym, client_order_id=cid, reason='no order placed for this ticker')
        try:
            held = {k.upper(): float(v if not isinstance(v, dict) else v.get('quantity') or v.get('qty') or 0)
                    for k, v in b.positions().items()}
            sell = {t: int(min(q, held.get(t, 0))) for t, q in want.items()}
            log('positions_after_cancel', held={t: held.get(t, 0) for t in want}, sell=sell)
        except Exception as e:
            for t in want:
                failed.setdefault(t, 'positions not readable after the cancels: {}'.format(type(e).__name__))
            log('positions_failed', error=type(e).__name__, reason='nothing placed')
    for t in failed:
        sell[t] = 0

    snap = b.snapshot(sorted(t for t, q in sell.items() if q > 0))
    orders, nobid, junk = {}, [], []
    for t, q in sell.items():
        if t in failed:
            continue
        if q <= 0:
            log('skip', ticker=t, reason='the account holds none')
            continue
        bid = (snap.get(t) or {}).get('bid')
        px, base, note = sane_limit(snap.get(t), a.first_pct, a.min_cents, a.bid_band_pct, a.confirm_drop_pct)
        if px is None:
            nobid.append(t)
            log('no_bid', ticker=t, reason=note + ': nothing placed')
            continue
        if note:
            junk.append('{}: {}'.format(t, note))
            log('bid_refused', ticker=t, reason=note, **{k: (snap.get(t) or {}).get(k) for k in ('bid', 'last', 'close')})
        cid = 'osam{}{}fl1'.format(ymd[2:], t)[:32]
        order = {'client_order_id': cid, 'combo_type': 'NORMAL', 'symbol': t, 'instrument_type': 'EQUITY',
                 'market': 'US', 'order_type': 'LIMIT', 'side': 'SELL', 'quantity': str(q), 'entrust_type': 'QTY',
                 'time_in_force': 'DAY', 'support_trading_session': 'ALL', 'limit_price': price_text(px)}
        log('place', ticker=t, client_order_id=cid, qty=q, bid=bid, limit=px)
        if write:
            try:
                b.place([order])
            except Exception as e:
                failed[t] = 'place failed: {}'.format(type(e).__name__)
                log('place_failed', ticker=t, client_order_id=cid, error=type(e).__name__)
                continue
        orders[t] = {'cid': cid, 'qty': q, 'limit': px, 'status': 'SUBMITTED', 'filled': 0}

    for n in range(a.reprices + 1):
        if not orders or not write:
            break
        time.sleep(a.reprice_after if not a.fake_broker else 0)
        open_ = [t for t, o in orders.items() if o['status'] not in FINAL]
        for t in open_:
            try:
                d = b.order(orders[t]['cid']) or {}
            except Exception as e:
                log('sync_failed', ticker=t, error=type(e).__name__)
                continue
            st = str(d.get('status') or '').upper()
            filled = float(d.get('filled_quantity') or d.get('filled_qty') or 0)
            orders[t].update(status=st or orders[t]['status'], filled=filled, fill_price=d.get('filled_price'))
            log('sync', ticker=t, status=orders[t]['status'], filled=filled, of=orders[t]['qty'])
        if n == a.reprices:
            break
        snap = b.snapshot([t for t, o in orders.items() if o['status'] not in FINAL])
        for t, o in orders.items():
            if o['status'] in FINAL:
                continue
            bid = (snap.get(t) or {}).get('bid')
            px, base, note = sane_limit(snap.get(t), a.second_pct, a.min_cents, a.bid_band_pct, a.confirm_drop_pct)
            if px is None:
                log('reprice_skipped', ticker=t, reason=note)
                continue
            if note:
                log('bid_refused', ticker=t, reason=note)
            if px < o['limit']:
                log('reprice', ticker=t, bid=bid, old=o['limit'], new=px)
                try:
                    b.replace(o['cid'], limit_price=px)
                    o['limit'] = px
                except Exception as e:
                    log('reprice_failed', ticker=t, error=type(e).__name__)

    left = {t: int(o['qty'] - o['filled']) for t, o in orders.items() if o['qty'] - o['filled'] > 0}
    lines = ['OSA manual paper flatten {} ({}):'.format(a.day, 'DRY RUN' if not write else 'done')]
    for t, o in orders.items():
        lines.append('  {} {}/{} filled, status {}, last limit {}{}'.format(
            t, int(o['filled']), o['qty'], o['status'], o['limit'],
            ', fill price {}'.format(o.get('fill_price')) if o.get('fill_price') and o['filled'] else ''))
    for t in nobid:
        lines.append('  {}: NO BID, nothing placed'.format(t))
    for j in junk:
        lines.append('  JUNK BID refused, {}'.format(j))
    for t, why in failed.items():
        lines.append('  {}: NOT SOLD, {}'.format(t, why))
    if left:
        lines.append('  STILL UNFILLED: ' + ', '.join('{} {}'.format(t, q) for t, q in left.items()))
    text = '\n'.join(lines)
    log('report', orders={t: {k: o[k] for k in ('qty', 'filled', 'status', 'limit')} for t, o in orders.items()},
        no_bid=nobid, unfilled=left, failed=failed)
    print(text)
    if not a.no_alert and not a.fake_broker:
        alert('OSA manual paper flatten {}{}'.format(a.day, ': UNFILLED' if (left or nobid or failed) else
                                                     ': junk bid refused' if junk else ': all sold'),
              text, log)
    if nobid and not orders and not failed:
        return 2
    return 1 if (left or nobid or failed) else 0


if __name__ == '__main__':
    sys.exit(main())
