#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
make_learn_fixture.py - the closed learning days of run_osa_std_key_learn_tests.sh, made at test time from made-up
inputs (the live days rotate: since 11/23 the newest three include days that were never version 1, and a new day
can bring a ticker the checks had not met, such as the one-letter A):

    make_learn_fixture.py OSA_LEARN_DB GROUPS FIXTURES DAY [DAY ...]

For each DAY, seeded by the day (the same bytes on every run): a trader ledger per account (made-up round trips:
winners at a target, losers stopped, one stop filled in two parts, refusals), loss reviews, the journal's refusals,
missed picks and scorecard, archived SIP runs (top 10 and candidates) and a news store day. The tickers include the
one-letter A and made-up tickers that start with it (AZQ, AZQX, ...): A sorts first in by_ticker, so the test's
prefix check meets a ticker that is the prefix of others. OSA_LEARN_DB --build makes the days in FIXTURES/gen and
--export writes them where the test reads a day (the OSA_STD_KEY_DATA layout):

    FIXTURES/db/learning/export/YYYY/MM/DD.txt                  the day's export (the source of the import checks)
    FIXTURES/var/osa_learn_db/oodb.v1-old/YYYY/MM/DD/           the built day marked as the old index layout
                                                                (version 1 in commit.bin and in the day head, the
                                                                fields the store checks: learn_store.h old_layout)

The marked day's indexes are the new key's bytes under the old mark; nothing reads them (every reader and the
writer refuse the day on its version), as make_realtime_fixture.py. --mark-v1-only DAY_DIR marks one built day in
place (a copy the caller made). Writes only under FIXTURES.
"""

import json
import os
import random
import shutil
import struct
import subprocess
import sys

TICKERS = ['A', 'AZQ', 'AZQX', 'AZRB', 'BLVX', 'DRVA', 'KTRA', 'MOVN', 'NEXO', 'PLXW', 'QSRN', 'TRBX', 'ZTPH',
           'ZZWIN', 'ZZLOS']
ACCOUNTS = [('webull', 'paper'), ('alpaca', 'paper')]
ENTRY_TYPES = ['gap_and_go', 'vwap_reclaim', 'bull_flag', 'orb']
CAUSES = ['gap through the stop', 'chased over VWAP', 'faded after the open', 'news sold']
REFUSE = ['list runner: not enough bars', 'spread too wide', 'over VWAP by more than 5%', 'toxicity']
SIP_HEAD = 'DT_Rank,Session_Day,Ticker,Company,Day_Trade_Score,Entry_Style,Buy_Start,Stop_Exit,Sell_Target_1,' \
           'Sell_Target_2,Change,Close,RVOL,Session_Score\n'
HEAD_MAGIC, COMMIT_MAGIC = 0x484C534F, 0x434C534F   # 'OSLH' (objects.gxd static area), 'OSLC' (commit.bin)


def jl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as h:
        h.write(''.join(json.dumps(r) + '\n' for r in rows))


def hm(day, minutes):
    return '%sT%02d:%02d:%02d' % (day, minutes // 60, minutes % 60, 0)


def ledger(day, r, tag, picks):
    rows = [{'time': day + 'T04:00:09', 'event': 'start_of_day', 'settled_cash': 25000.0},
            {'time': day + 'T04:00:09', 'event': 'cash', 'settled': 25000.0, 'unsettled': 0, 'cash_balance': 25000.0,
             'start_settled': 25000.0, 'bought_today': 0, 'working_buys': 0, 'sold_today': 0, 'spendable': 25000.0}]
    losers, t, n = [], 9 * 60 + 35, 0
    for k, tk in enumerate(picks):
        t += r.randint(3, 14)
        n += 1
        buy = round(r.uniform(1.5, 12.0), 2)
        stop, t1 = round(buy * 0.96, 2), round(buy * 1.07, 2)
        qty = r.choice([100, 200, 300, 500])
        cid = 'osa%s%d' % (tag, n)
        et = r.choice(ENTRY_TYPES)
        if k % 5 == 4:
            rows.append({'time': hm(day, t), 'event': 'refused', 'ticker': tk, 'reason': r.choice(REFUSE)})
            continue
        rows += [{'time': hm(day, t), 'event': 'entry_mode', 'ticker': tk, 'mode': 'full', 'reads': {'Entry_State': 'ok'}},
                 {'time': hm(day, t), 'event': 'entry_levels', 'ticker': tk, 'entry_type': et, 'model': 'v3',
                  'levels': {'Buy_Start': buy, 'Stop_Exit': stop, 'Sell_Target_1': t1, 'Sell_Target_2': round(buy * 1.12, 2)},
                  'toxicity': r.randint(0, 40), 'toxicity_reasons': 'spread', 'patterns': {'Pattern_Names': 'bull_flag@1m'}},
                 {'time': hm(day, t + 1), 'event': 'placed', 'intent': {'ticker': tk, 'leg': 'b1', 'side': 'BUY',
                  'order_type': 'LIMIT', 'quantity': qty, 'client_order_id': cid + ' b1', 'limit_price': buy,
                  'purpose': 'entry'}, 'order_id': 'X%s%db' % (tag, n), 'version': 1, 'slot': 'regular'},
                 {'time': hm(day, t + 1), 'event': 'status', 'client_order_id': cid + ' b1', 'ticker': tk,
                  'status': 'FILLED', 'filled_qty': qty, 'filled_price': buy, 'order_id': 'X%s%db' % (tag, n)}]
        win = r.random() < 0.55
        if win:
            rows += [{'time': hm(day, t + 2), 'event': 'placed', 'intent': {'ticker': tk, 'leg': 'x1', 'side': 'SELL',
                      'order_type': 'LIMIT', 'quantity': qty, 'client_order_id': cid + ' x1', 'limit_price': t1,
                      'purpose': 'target'}, 'order_id': 'X%s%dx' % (tag, n), 'version': 1, 'slot': 'regular'},
                     {'time': hm(day, t + r.randint(4, 30)), 'event': 'status', 'client_order_id': cid + ' x1',
                      'ticker': tk, 'status': 'FILLED', 'filled_qty': qty, 'filled_price': t1,
                      'order_id': 'X%s%dx' % (tag, n)}]
        else:
            losers.append((tk, et, qty, buy, stop, t1))
            rows.append({'time': hm(day, t + 2), 'event': 'placed', 'intent': {'ticker': tk, 'leg': 'x1s', 'side': 'SELL',
                         'order_type': 'STOP_LOSS', 'quantity': qty, 'client_order_id': cid + ' x1s', 'stop_price': stop,
                         'purpose': 'exit'}, 'order_id': 'X%s%ds' % (tag, n), 'version': 1})
            out = t + r.randint(4, 30)
            if qty >= 200 and r.random() < 0.5:          # a stop filled in two parts
                rows.append({'time': hm(day, out), 'event': 'status', 'client_order_id': cid + ' x1s', 'ticker': tk,
                             'status': 'PARTIALLY_FILLED', 'filled_qty': qty // 2, 'filled_price': stop})
            rows.append({'time': hm(day, out + 1), 'event': 'status', 'client_order_id': cid + ' x1s', 'ticker': tk,
                         'status': 'FILLED', 'filled_qty': qty, 'filled_price': stop})
    rows.append({'time': hm(day, 15 * 60 + 55), 'event': 'goal', 'period': 'weekly', 'goal_amount': 5000.0,
                 'day_target': 1000.0, 'period_pnl': 0.0, 'today_pnl': 0.0, 'entries_today': n, 'entries_left': 2})
    return rows, losers


def loss_review(day, account, lo, r):
    tk, et, qty, buy, stop, t1 = lo
    pnl = round((stop - buy) * qty, 2)
    return {'id': '%s|%s|%s' % (day, account, tk), 'day': day, 'account': account, 'ticker': tk, 'entry_type': et,
            'session': 'Day', 'shares': qty, 'cost': round(buy * qty, 2), 'avg_buy': buy, 'avg_sell': stop, 'pnl': pnl,
            'pnl_pct': round((stop - buy) / buy * 100, 2), 'exit_reason': 'stop', 'likely_cause': [r.choice(CAUSES)],
            'plan': {'buy': buy, 'stop': stop, 't1': t1, 't2': round(buy * 1.12, 2)},
            'tech_entry': {'price': buy, 'vwap': round(buy * 0.93, 2), 'ema9_5m': round(buy * 0.98, 2),
                           'rsi14_5m': r.randint(40, 90), 'pct_from_hod': -0.4, 'macd_hist_5m': 0.01,
                           'rel_volume_1m': 2.0, 'prior_close': round(buy * 0.8, 2), 'pct_from_prior_close': 25},
            'mtf_entry': {'align': 1}, 'htf_entry': {'4h': {'bias': r.choice(['bearish', 'bullish'])}},
            'toxicity': r.randint(0, 40),
            'after': {'max_up_30m_pct': 2.0, 'max_down_30m_pct': -6.0, 'max_up_60m_pct': 9.0, 'max_up_close_pct': 9.0},
            'news': [], 'final': True}


def inputs(data, day):
    r = random.Random('learn:' + day)
    news, reviews = [], []
    for ai, (api, mode) in enumerate(ACCOUNTS):
        picks = r.sample(TICKERS, 10)
        if ai == 0 and 'A' not in picks:
            picks[0] = 'A'                                # the one-letter ticker is on every day
        rows, losers = ledger(day, r, 'WA'[ai], picks)
        jl(os.path.join(data, 'trading', api, mode, day + '.jsonl'), rows)
        reviews += [loss_review(day, mode if ai == 0 else api + '_' + mode, lo, r) for lo in losers]
    jl(os.path.join(data, 'journal', 'losses', day + '.jsonl'), reviews)
    os.makedirs(os.path.join(data, 'db', 'journal', 'refusals'), exist_ok=True)
    with open(os.path.join(data, 'db', 'journal', 'refusals', day + '.json'), 'w') as h:
        json.dump({'day': day, 'refusals': [
            {'account': 'paper', 'ticker': tk, 'time': day + 'T09:36:00', 'last_time': day + 'T10:04:04', 'rule': 'runner',
             'reason': 'list runner (+15%): not enough bars this session', 'times': r.randint(2, 50),
             'list_levels': {'Stop_Exit': 9.6, 'Sell_Target_1': 10.1},
             'follow': {'max_up_pct': 48.0, 'max_down_pct': -3.0, 'last_pct': 22.0, 'verdict': r.choice(['cost', 'saved'])}}
            for tk in r.sample(TICKERS, 3)]}, h)
    os.makedirs(os.path.join(data, 'db', 'journal', 'missed'), exist_ok=True)
    with open(os.path.join(data, 'db', 'journal', 'missed', day + '.json'), 'w') as h:
        json.dump({'day': day, 'picks': [
            {'phase': 'regular', 'session': 'Market hours', 'rank': k + 1, 'ticker': tk,
             'list_outcome': r.choice(['Win', 'Loss']), 'list_why': 'hit 2 of 4 targets', 'list_net_pct': 0.031,
             'reasons': []} for k, tk in enumerate(r.sample(TICKERS, 4))]}, h)
    with open(os.path.join(data, 'db', 'journal', 'scorecard.json'), 'w') as h:
        json.dump({'rules': [{'rule': 'runner', 'refusals': 40, 'saved': 22, 'cost': 18, 'right_pct': 55.0}]}, h)
    hist = os.path.join(data, 'screeners', 'sip', 'reports', 'archive', 'history')
    os.makedirs(hist, exist_ok=True)
    c = day.replace('-', '')
    for hhmmss in ('093004', '100004', '113004', '140004'):
        top = r.sample(TICKERS, 10)
        with open(os.path.join(hist, 'sip_daytrade_top10_%s_%s.csv' % (c, hhmmss)), 'w') as h:
            h.write(SIP_HEAD)
            for k, tk in enumerate(top):
                p = round(r.uniform(1.5, 12.0), 2)
                h.write('%d,%s,%s,"Made-up %s, Inc",%.1f,%s,%.2f,%.2f,%.2f,%.2f,%.2f,%.2f,%.1f,%d\n' % (
                    k + 1, day, tk, tk, r.uniform(40, 90), r.choice(['Scale in', 'Full size']), p, p * 0.96, p * 1.07,
                    p * 1.12, r.uniform(-0.1, 0.4), p, r.uniform(1, 9), r.randint(30, 90)))
        with open(os.path.join(hist, 'sip_candidates_%s_%s.csv' % (c, hhmmss)), 'w') as h:
            h.write('Ticker,SIP_Score,Action,Close,Change,Gap,Entry,Stop,Target_1,Target_2,Company\n')
            for tk in r.sample(TICKERS, 5):
                p = round(r.uniform(1.5, 12.0), 2)
                h.write('%s,%d,WATCH,%.2f,0.15,0.04,%.2f,%.2f,%.2f,%.2f,Made-up %s\n' % (
                    tk, r.randint(50, 95), p, p, p * 0.96, p * 1.07, p * 1.12, tk))
    for k in range(60):
        tk = r.choice(TICKERS)
        news.append({'id': '%016x' % r.getrandbits(64), 'symbols': [tk], 'time': '%sT%02d:%02d:00Z' % (
            day, r.randint(9, 20), r.randint(0, 59)), 'title': 'Made-up news %d on %s' % (k, tk),
            'rating': r.choice(['up_lot', 'up_little', 'down_little', 'down_lot'])})
    jl(os.path.join(data, 'db', 'news', 'store', day, 'news.jsonl'), news)


def mark_v1(day_dir):
    """version 1 in commit.bin and in the day head (the objects.gxd static area): the old index layout's mark"""
    with open(os.path.join(day_dir, 'commit.bin'), 'r+b') as h:
        magic, ver = struct.unpack('<II', h.read(8))
        if magic != COMMIT_MAGIC or ver != 2:
            raise SystemExit('%s: commit.bin is not a version 2 learning day (magic %x, version %d)' % (day_dir, magic, ver))
        h.seek(4)
        h.write(struct.pack('<I', 1))
    with open(os.path.join(day_dir, 'objects.gxd'), 'r+b') as h:
        b = h.read(65536)
        at = b.find(struct.pack('<II', HEAD_MAGIC, 2))
        if at < 0:
            raise SystemExit('%s: no version 2 day head in objects.gxd' % day_dir)
        h.seek(at + 4)
        h.write(struct.pack('<I', 1))
    for f in os.listdir(day_dir):
        if f == 'learn.jnl' or f.startswith('.gxrepl_'):
            os.remove(os.path.join(day_dir, f))       # committed: the closed day's files are the truth
    open(os.path.join(day_dir, 'learn.jnl'), 'w').close()   # as a closed day keeps it: empty


def main(argv):
    if len(argv) == 3 and argv[1] == '--mark-v1-only':
        mark_v1(argv[2])
        return 0
    if len(argv) < 5:
        print(__doc__.strip(), file=sys.stderr)
        return 64
    binary, groups, fixtures, days = argv[1], argv[2], argv[3], sorted(argv[4:])
    gen = os.path.join(fixtures, 'gen')
    shutil.rmtree(gen, ignore_errors=True)
    data, out, exp = (os.path.join(gen, x) for x in ('data', 'oodb', 'exp'))
    env = dict(os.environ, TZ='America/New_York', OSA_DATA=data, OSAdata=data)
    common = ['--data', data, '--out', out, '--exports', exp, '--groups', groups, '--market', os.path.join(gen, 'no_market')]
    for day in days:
        inputs(data, day)
        p = '%s/%s/%s' % (day[:4], day[5:7], day[8:10])
        r = subprocess.run([binary, '--build', day] + common, capture_output=True, text=True, env=env, timeout=600)
        if r.returncode != 0:
            print('%s: osa_learn_db --build failed (exit %d): %s' % (day, r.returncode, r.stderr[-400:]), file=sys.stderr)
            return 1
        r2 = subprocess.run([binary, '--export', day] + common, capture_output=True, text=True, env=env, timeout=600)
        src = os.path.join(exp, p + '.txt')
        if r2.returncode != 0 or not os.path.isfile(src):
            print('%s: osa_learn_db --export failed (exit %d): %s' % (day, r2.returncode, r2.stderr[-400:]), file=sys.stderr)
            return 1
        to = os.path.join(fixtures, 'db', 'learning', 'export', p + '.txt')
        os.makedirs(os.path.dirname(to), exist_ok=True)
        shutil.copyfile(src, to)
        v1 = os.path.join(fixtures, 'var', 'osa_learn_db', 'oodb.v1-old', p)
        shutil.rmtree(v1, ignore_errors=True)
        shutil.copytree(os.path.join(out, p), v1)
        mark_v1(v1)
        try:
            objs = sum(json.loads(r.stdout)[0]['objects'].values())
        except (ValueError, LookupError, TypeError, AttributeError):
            objs = '?'
        print('%s: made-up learning day, %s objects, marked version 1 copy' % (day, objs))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
