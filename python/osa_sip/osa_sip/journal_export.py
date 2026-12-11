# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The journal's exports (design rule 11/02): a Word file of a day for people, and trade packets for Claude Code. Read only on
the trading data; internal (news headlines inside): never under a web upload tree.

    journal.py export --day YYYY-MM-DD [--core NAME|all] [--out DIR]
        DEV's $OSA_DEV_DATA/journal/exports/journal_<day>_<core>.docx: the daily summary (P&L, win rate, payoff per model and
        entry type), every fill and round trip (losers red, winners green), and the loss reviews
        (DEV's $OSA_DEV_DATA/journal/losses/<day>.jsonl) with their technicals, patterns, toxicity, news and likely cause; landscape.
    journal.py packet --day YYYY-MM-DD [--core NAME|all] [--losses] [--trade ID] [--out DIR]
        DEV's $OSA_DEV_DATA/journal/packets/<day>/<core>_<ticker>_<entryHHMM>.json (schema_version 1) + a .md
        summary with a suggested prompt, per round trip.

DEV (12/04/2026): the exports and packets are written only under $OSA_DEV_DATA (~/osa_public_data), never the main
root's journal/ (production's): the default folders are journal.exports_dir / packets_dir, and every write (an --out
DIR too) is checked with osa_devdb.check_dev_write first; the CLI refuses a folder outside $OSA_DEV_DATA with one
ERROR line, exit 1. --data DIR (the trading data) is only read; the notes are journal_view.load_notes' (DEV's).

--core: 'all' (default), 'public' / 'production' (the main paper and night accounts), or a core's name. The last
stdout line is `OUTPUT <absolute path>`; exit 0 written, 2 nothing to write (no trades / data), 1 an error (stderr).
automate/osa_journal_export.sh is the cockpit's / the Journal app's entry point.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
from . import journal_view
import sys
from pathlib import Path

from .broker.depth import scrub_record

SCHEMA_VERSION = 1
GREEN, RED, GREY = '00803C', 'C00000', '808080'


def data_root() -> Path:
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or Path.home() / 'osa_data').expanduser()


def check_write(path: Path) -> Path:
    """The path, when it is under $OSA_DEV_DATA; else DevWriteRefused (a PermissionError): never production's."""
    from .journal import _devdb
    return _devdb().check_dev_write(path)


def core_of(account: str) -> str:
    """'public' for production's accounts (paper, live, paper-night), else the core's name."""
    return account.split(':')[1] if account.startswith('core:') else 'public'


def want_core(core: str, name: str) -> bool:
    core = (core or 'all').lower()
    return core == 'all' or name == ('public' if core == 'production' else core)


def core_off(data: Path, name: str) -> bool:
    return name != 'public' and (journal_view.cores_dir(data) / name / 'var' / 'managers.off').exists()


def trades(data: Path, day: str, core: str = 'all') -> list[dict]:
    """The day's round trips of the chosen accounts, each with its fills, plan, entry type and exit reasons."""
    from . import journal
    from .broker import report
    from .broker.ledger import Ledger
    from .broker.trader import entry_types
    out = []
    d = datetime.date.fromisoformat(day)
    for account, path in journal.ledgers(data, day):
        name = core_of(account)
        if not want_core(core, name):
            continue
        led = Ledger(path)
        recs = led.records
        rows, _ = report.day_trades(d, led)
        types = entry_types(recs)
        state = led.state()
        for r in rows:
            t = r['Ticker']
            fills = [{'time': x['time'], 'client_order_id': x.get('client_order_id'),
                      'leg': (state.orders.get(x.get('client_order_id')) or {}).get('leg'),
                      'side': (state.orders.get(x.get('client_order_id')) or {}).get('side'),
                      'order_type': (state.orders.get(x.get('client_order_id')) or {}).get('order_type'),
                      'qty': x.get('filled_qty'), 'price': x.get('filled_price')}
                     for x in recs if x.get('event') == 'status' and x.get('ticker') == t
                     and x.get('status') in ('FILLED', 'PARTIALLY_FILLED') and (x.get('filled_qty') or 0) > 0]
            levels = next((x.get('levels') for x in reversed(recs) if x.get('event') == 'entry_levels'
                           and x.get('ticker') == t), {}) or {}
            mtf = next((x.get('mtf') for x in reversed(recs) if x.get('event') == 'entry_levels'
                        and x.get('ticker') == t and x.get('mtf')), None)
            exits = [{'time': x['time'], 'event': x['event'], 'reason': x.get('reason') or x.get('note') or '',
                      'stop': x.get('stop') or x.get('stop_price')}
                     for x in recs if x.get('ticker') == t and x.get('event') in
                     ('plan_exit', 'ext_stop', 'exit_fallback', 'exit_protect', 'target_refused', 'flattened')]
            out.append({'account': account, 'core': name, 'off': core_off(data, name), 'ticker': t,
                        'entry_type': types.get(t, 'plan_limit'), 'session': r.get('Session'),
                        'result': r.get('Result'), 'net': r.get('Net'), 'net_pct': r.get('Net_Pct'),
                        'shares': r.get('Shares'), 'avg_buy': r.get('Avg_Buy'), 'avg_sell': r.get('Avg_Sell'),
                        'plan': {k: levels.get(k) for k in ('Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1',
                                                           'Sell_Target_2', 'Reward_Risk')},
                        'fills': fills, 'exits': exits, 'ledger': str(path), 'mtf': mtf})
    return out


def loss_reviews(data: Path, day: str) -> list[dict]:
    """The loss review lines of the day (DEV's $OSA_DEV_DATA/journal/losses/<day>.jsonl, loss_review.py), [] when none."""
    from .journal import losses_dir
    p = losses_dir(data) / f'{day}.jsonl'
    out = {}
    try:
        for line in p.read_text(encoding='utf-8').splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            out[r.get('id') or len(out)] = r          # append only: a later line of the same id is the newer one
    except OSError:
        pass
    return list(out.values())


def _review_for(reviews: list, t: dict) -> dict:
    for r in reviews:
        if str(r.get('ticker')) == t['ticker'] and core_of(str(r.get('account') or '')) == t['core'] and \
                str(r.get('account') or '') == t['account']:
            return r
    return {}


def _mtf_text(m) -> str:
    from . import mtf_matrix
    return mtf_matrix.text(m) if m else '-'


def _money(v) -> str:
    try:
        return f"{'+' if float(v) > 0 else ''}{float(v):,.2f}".replace('+-', '-')
    except (TypeError, ValueError):
        return ''


def _pct(v) -> str:
    try:
        return f"{100 * float(v):+.2f}%"
    except (TypeError, ValueError):
        return ''


def summary(rows: list[dict]) -> list[list]:
    """[[group, trades, wins, losses, win %, net, avg win, avg loss, payoff]] per model then per entry type."""
    def stats(name, xs):
        closed = [x for x in xs if x['result'] in ('Win', 'Loss')]
        wins = [x['net'] for x in closed if (x['net'] or 0) > 0]
        losses = [x['net'] for x in closed if (x['net'] or 0) <= 0]
        aw = sum(wins) / len(wins) if wins else 0.0
        al = sum(losses) / len(losses) if losses else 0.0
        return [name, len(xs), len(wins), len(losses), f"{100 * len(wins) / len(closed):.0f}%" if closed else '-',
                _money(sum((x['net'] or 0) for x in closed)), _money(aw) if wins else '-', _money(al) if losses else '-',
                f"{aw / -al:.2f}" if wins and losses and al else '-']
    out = []
    for key, label in (('account', 'model'), ('entry_type', 'entry type')):
        for name in sorted({x[key] for x in rows}):
            off = any(x['off'] for x in rows if x[key] == name) and key == 'account'
            out.append(stats(f"{label}: {name}{' (off)' if off else ''}", [x for x in rows if x[key] == name]))
    return out


def export_docx(data: Path, day: str, core: str, out_dir: Path) -> Path | None:
    from .docx_lite import Docx
    rows = trades(data, day, core)
    reviews = loss_reviews(data, day)
    if not rows:
        return None
    doc = Docx(landscape=True)
    doc.heading(f"OSA journal {day} ({core})", 1)
    doc.paragraph('Internal: news headlines and trade data. Not for publication.', color=GREY)
    doc.heading('Summary', 2)
    doc.table([['Group', 'Trades', 'Wins', 'Losses', 'Win %', 'Net $', 'Avg win', 'Avg loss', 'Payoff']] + summary(rows),
              align_right={1, 2, 3, 5, 6, 7, 8})
    doc.heading('Round trips', 2)
    table = [['Account', 'Ticker', 'Entry type', 'Session', 'Shares', 'Avg buy', 'Avg sell', 'Net $', 'Net %',
              'Plan buy / stop / T1', 'Exit']]
    colors = [None]
    for t in sorted(rows, key=lambda x: (x['fills'][0]['time'] if x['fills'] else '', x['ticker'])):
        p = t['plan']
        table.append([t['account'], t['ticker'], t['entry_type'], t['session'], t['shares'], t['avg_buy'], t['avg_sell'],
                      _money(t['net']), _pct(t['net_pct']),
                      ' / '.join(str(p.get(k) if p.get(k) is not None else '-') for k in ('Buy_Start', 'Stop_Exit', 'Sell_Target_1')),
                      '; '.join(f"{e['time'][11:16]} {e['event']}" for e in t['exits'][-2:]) or t['result']])
        colors.append(GREY if t['result'] == 'Open' else GREEN if (t['net'] or 0) > 0 else RED)
    doc.table(table, colors=colors, align_right={4, 5, 6, 7, 8})
    reviews_mtf = [(t, t.get('mtf') or _review_for(reviews, t).get('mtf_entry')) for t in rows]
    reviews_mtf = [(t, m) for t, m in reviews_mtf if m]
    if reviews_mtf:                     # the owner's 9 x 4 checklist at the entry, one compact row per trade
        from . import mtf_matrix
        doc.heading('Indicator checklist at entry (1m / 5m / 15m / 4h)', 2)
        g = [['Account', 'Ticker', 'Net $', '1m', '5m', '15m', '4h', 'Align']]
        for t, m in reviews_mtf:
            g.append([t['account'], t['ticker'], _money(t['net'])] +
                     ([f"{m[tf]['s']}/{m[tf]['n']} {m[tf]['l']} {m[tf]['c']}" if tf in m else 'na'
                       for tf in mtf_matrix.TFS] if not m.get('na') else ['na'] * 4) +
                     [f"{m.get('align')}/4" if m.get('align') is not None else 'na'])
        doc.table(g, align_right={2})
        doc.paragraph('Checks in order: ' + ', '.join(mtf_matrix.CHECKS) + " (1 bullish, 0 not, - warming up). "
                      "bull: 6+ of 9 (2/3 of the counted checks), bear: 3 or fewer (1/3).", color=GREY)
    ds = journal_view.drivers_of(data, day, core)    # the trade driver scorecard: every attempt, filled or not
    if ds:
        doc.heading('Trade drivers (every attempted entry, filled or not)', 2)
        dt = [['Time ET', 'Core', 'Ticker', 'Entry type', 'Filled', 'Exit', 'Net $', 'R'] + list(journal_view.DRIVER_NAMES)]
        dcol = [None]
        for d in ds:
            sc = d.get('scores') or {}
            dt.append([(d.get('time') or '')[11:16], d.get('core'), d.get('ticker'), d.get('entry_type'),
                       'yes' if d.get('filled') else 'no', d.get('exit'),
                       _money(d['net']) if d.get('net') is not None else '-', d.get('r') if d.get('r') is not None else '-'] +
                      [sc.get(n, '-') for n in journal_view.DRIVER_NAMES])
            dcol.append(GREY if not d.get('filled') or d.get('net') is None else GREEN if d['net'] > 0 else RED)
        doc.table(dt, colors=dcol, align_right={6, 7} | {8 + i for i in range(len(journal_view.DRIVER_NAMES))})
        doc.paragraph('Scores 0-100 (50 neutral or unknown). technical: the trend grid and indicators; fundamentals: '
                      'toxicity, market cap, float, short float; news: catalyst; cone: odds of Sell 1 before the stop; '
                      "learned: the learning database's similar setups; instinct: the plan's own score and reasons; "
                      'intuition: the market state and daily trend; discipline: stop at entry, entry at the plan\'s level, '
                      'gates passed, exit by a rule. Grey: not filled or still open.', color=GREY)
    doc.heading('Fills', 2)
    fills = [['Time ET', 'Account', 'Ticker', 'Leg', 'Side', 'Type', 'Qty', 'Price', 'Order id']]
    fcolors = [None]
    for t in rows:
        for f in t['fills']:
            fills.append([f['time'][11:19], t['account'], t['ticker'], f['leg'], f['side'], f['order_type'], f['qty'],
                          f['price'], f['client_order_id']])
            fcolors.append(GREEN if f['side'] == 'BUY' else RED)
    fills = [fills[0]] + sorted(fills[1:], key=lambda r: r[0])
    doc.table(fills, align_right={6, 7})
    losers = [t for t in rows if t['result'] == 'Loss']
    if losers:
        doc.heading('Loss reviews', 2)
    for t in losers:
        rv = _review_for(reviews, t)
        doc.heading(f"{t['ticker']} ({t['account']}, {t['entry_type']}): {_money(t['net'])}", 3)
        if not rv:
            doc.paragraph('No loss review yet (the loss review runs with the journal job).', color=GREY)
            continue
        for k in ('likely_cause', 'exit_reason', 'toxicity', 'toxicity_reasons'):
            if rv.get(k) not in (None, '', []):
                v = '; '.join(map(str, rv[k])) if isinstance(rv[k], list) else rv[k]
                doc.paragraph(f"{k.replace('_', ' ')}: {v}", bold=(k == 'likely_cause'))
        for k, v in rv.items():
            if k in ('likely_cause', 'exit_reason', 'toxicity', 'toxicity_reasons', 'ticker', 'account', 'mtf_entry'):
                continue
            if isinstance(v, dict):
                doc.table([['Field', k]] + [[a, json.dumps(b, default=str)[:200] if isinstance(b, (dict, list)) else b]
                                            for a, b in v.items()])
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                keys = list(dict.fromkeys(kk for item in v[:50] for kk in item))[:8]
                doc.paragraph(k.replace('_', ' '), bold=True)
                doc.table([keys] + [[str(item.get(kk, ''))[:120] for kk in keys] for item in v[:50]])
            elif v not in (None, '', []):
                doc.paragraph(f"{k.replace('_', ' ')}: {v}")
    n = journal_view.load_notes(data, day)         # DEV's notes (the main root's, read only, for an older day)
    if n:
        doc.heading('Notes', 2)
        doc.table([['Trade', 'Note']] + [[k, v.get('text', '') if isinstance(v, dict) else v]
                                         for k, v in sorted(n.items())])
    check_write(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"journal_{day}_{core}.docx"
    doc.save(path)
    return path


def _git_commit_at(when: str) -> str:
    """The osa_public commit checked out at a time (the reflog), else HEAD."""
    repo = Path(os.environ.get('OSA_PUBLIC_REPO') or Path.home() / 'git' / 'osa_public')
    try:
        log = subprocess.run(['git', '-C', str(repo), 'reflog', '--date=iso', '--format=%h %gd'],
                             capture_output=True, text=True, timeout=10).stdout.splitlines()
        stamp = when.replace('T', ' ')[:19]
        for line in log:                    # newest first: the first checkout at or before the time
            h, _, rest = line.partition(' ')
            at = rest[rest.find('{') + 1:rest.find('}')][:19] if '{' in rest else ''
            if at and at <= stamp:
                return h
        return subprocess.run(['git', '-C', str(repo), 'rev-parse', '--short', 'HEAD'], capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def _settings_snapshot(data: Path, t: dict) -> dict:
    p = Path(t['ledger'])
    mode_dir = p.parent                          # .../trading/<api>/<mode>
    f = mode_dir.parent.parent / f"trade_settings_{'paper' if mode_dir.name in ('paper', 'virtual') else mode_dir.name}.json"
    try:
        return {'source': 'current', 'path': str(f), 'settings': json.loads(f.read_text())}
    except (OSError, ValueError):
        return {'source': 'none', 'path': str(f), 'settings': {}}


def _bars(ticker: str, start: datetime.datetime, end: datetime.datetime, fetch=None) -> list:
    try:
        if fetch is None:
            from osa_news import bars as B
            fetch = lambda s, a, b: B.alpaca_bars_many([s], a, b, feed='sip', timeout=30).get(s) or []
        return [{'t': b.get('t'), 'o': b.get('o'), 'h': b.get('h'), 'l': b.get('l'), 'c': b.get('c'), 'v': b.get('v')}
                for b in fetch(ticker, start, end)]
    except Exception:          # noqa: BLE001 - a packet without bars is still a packet
        return []


def _same_trip(key: str, ticker: str, first: str) -> bool:
    """The journal app's row key (journal_view.trip_key: 'account|TICKER|entry time') names this round trip: the
    same ticker and the same entry minute (11/02: Export for Claude on a selected row matched nothing)."""
    parts = str(key).split('|')
    return len(parts) == 3 and parts[1] == ticker and bool(parts[2]) and parts[2][:16] == str(first)[:16]


def packets(data: Path, day: str, core: str, out_dir: Path, losses_only=False, trade_id='', fetch=None) -> list[Path]:
    rows = trades(data, day, core)
    reviews = loss_reviews(data, day)
    check_write(out_dir)
    notes = journal_view.load_notes(data, day)     # DEV's notes (the main root's, read only, for an older day)
    written = []
    for t in rows:
        if losses_only and t['result'] != 'Loss':
            continue
        first = t['fills'][0]['time'] if t['fills'] else f"{day}T00:00:00"
        tid = f"{t['core']}_{t['ticker']}_{first[11:13]}{first[14:16]}"
        if trade_id and trade_id != tid and not _same_trip(trade_id, t['ticker'], first):
            continue
        led = [json.loads(line) for line in Path(t['ledger']).read_text().splitlines() if line.strip()]
        events = [scrub_record(r) for r in led                # old lines: never the Webull book / tick fields
                  if (r.get('ticker') or (r.get('intent') or {}).get('ticker')) == t['ticker'] and
                  r.get('event') in ('placed', 'replaced', 'cancel_requested', 'status', 'reject', 'error',
                                     'entry_levels', 'entry_mode', 'stop_level', 'plan_exit', 'ext_stop', 'exit_fallback',
                                     'exit_protect', 'target_refused', 'news_entry', 'refused', 'flattened', 'human')]
        last = t['fills'][-1]['time'] if t['fills'] else first
        a = datetime.datetime.fromisoformat(first) - datetime.timedelta(minutes=60)
        b = datetime.datetime.fromisoformat(last) + datetime.timedelta(minutes=60)
        rv = _review_for(reviews, t)
        pkt = {'schema_version': SCHEMA_VERSION, 'id': tid, 'day': day, 'account': t['account'], 'core': t['core'],
               'entry_type': t['entry_type'], 'ticker': t['ticker'], 'result': t['result'], 'net': t['net'],
               'net_pct': t['net_pct'], 'shares': t['shares'], 'avg_buy': t['avg_buy'], 'avg_sell': t['avg_sell'],
               'plan': t['plan'], 'fills': t['fills'], 'exits': t['exits'], 'events': events,
               'settings': _settings_snapshot(data, t), 'git_commit': _git_commit_at(first),
               'bars_1m': _bars(t['ticker'], a, b, fetch),
               'review': rv, 'htf': rv.get('htf_entry') or {}, 'mtf': t.get('mtf') or rv.get('mtf_entry') or {}, 'likely_cause': rv.get('likely_cause'), 'notes': notes.get(tid) or notes.get(t['ticker']),
               'internal': 'news headlines and trade data: never publish'}
        d = out_dir / day
        d.mkdir(parents=True, exist_ok=True)
        jp = d / f"{tid}.json"
        jp.write_text(json.dumps(pkt, indent=1, default=str))
        md = [f"# {t['ticker']} {t['account']} {day} ({t['entry_type']}): {t['result']} {_money(t['net'])} ({_pct(t['net_pct'])})",
              '', f"Entry {first[11:19]} ET, {t['shares']} shares, avg buy {t['avg_buy']}, avg sell {t['avg_sell']}.",
              f"Plan: buy {t['plan'].get('Buy_Start')}, stop {t['plan'].get('Stop_Exit')}, T1 {t['plan'].get('Sell_Target_1')}.",
              f"Exits: {'; '.join(e['time'][11:19] + ' ' + e['event'] + ' ' + str(e['reason'])[:60] for e in t['exits']) or '-'}",
              f"Likely cause: {'; '.join(rv['likely_cause']) if isinstance(rv.get('likely_cause'), list) else rv.get('likely_cause') or '(no loss review yet)'}",
              f"Indicator checklist at entry: {_mtf_text(pkt['mtf'])}",
              f"Commit at entry: {pkt['git_commit']}",
              f"Settings snapshot: {pkt['settings']['source']} ({pkt['settings']['path']})", '',
              '## Suggested prompt', '',
              f"Analyze this trade packet ({jp.name}): what went wrong, what rule would have avoided it, and replay "
              "that rule on the other trades of the same day and since 10/26 (the ledgers under ~/osa_data); report "
              "the effect on net and trade count before proposing a setting.", '',
              '(Internal: news headlines and trade data. Never publish.)']
        (d / f"{tid}.md").write_text('\n'.join(md) + '\n')
        written.append(jp)
    return written


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='journal.py export|packet')
    ap.add_argument('what', choices=('export', 'packet'))
    ap.add_argument('--day', default=datetime.date.today().isoformat())
    ap.add_argument('--core', default='all')
    ap.add_argument('--out', default='')
    ap.add_argument('--losses', action='store_true')
    ap.add_argument('--trade', default='')
    ap.add_argument('--data', default='')
    a = ap.parse_args(argv)
    data = Path(a.data).expanduser() if a.data else data_root()
    from .journal import exports_dir, packets_dir
    out = Path(a.out).expanduser() if a.out else exports_dir() if a.what == 'export' else packets_dir()
    try:
        check_write(out)
    except PermissionError as error:    # DevWriteRefused: outside $OSA_DEV_DATA, nothing written
        print(f"ERROR - {error}", file=sys.stderr)
        return 1
    try:
        datetime.date.fromisoformat(a.day)
        if a.what == 'export':
            path = export_docx(data, a.day, a.core, out)
            if path is None:
                print(f"no trades for {a.day} ({a.core})")
                return 2
            print(f"OUTPUT {path.resolve()}")
            return 0
        got = packets(data, a.day, a.core, out, losses_only=a.losses, trade_id=a.trade)
        if not got:
            print(f"no trades for {a.day} ({a.core})")
            return 2
        for p in got:
            print(p)
        print(f"OUTPUT {(out / a.day).resolve()}")
        return 0
    except Exception as error:          # noqa: BLE001 - the GUI shows stderr
        print(f"journal {a.what} failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
