#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Writes cases.json ({calendars, cases}: a case's "cal" / "doc" '@name' is calendars[name]), the parity cases of run_osa_macro_tests.sh (cpp/bin/osa_macro_parity and dev_macro.py run each one).
Run it again only to change the cases (then record expected/parity.jsonl again: run_osa_macro_tests.sh --record).

    python3 automate/tests/macro/gen_cases.py
"""

import copy
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAL = json.loads((HERE.parents[2] / 'data' / 'macro' / 'macro_calendar.json').read_text())

# readings of the real calendar's days: a consensus CPI (hot), a reaction FOMC (hawkish, +2), a manual step, a press
# conference read through its group, a jobs report and a float manual step
READINGS = {
    '2026-12-10/CPI': {'consensus': {'core_mom': 0.3}, 'actual': {'core_mom': 0.4}, 'prior': {'core_mom': 0.2},
                       'reaction': {'step': 1, 'score': 1.4, 'confidence': 0.75, 'moves': {'SPY': {'1': -0.2}}},
                       'source': 'by hand'},
    '2026-12-09/FOMC': {'reaction': {'step': 2, 'score': 2.31, 'confidence': 1.0}},
    '2026-11-10/CPI': {'manual_step': -1},
    '2026-12-04/NFP': {'consensus': {'payrolls_k': 150}, 'actual': {'payrolls_k': 260}},
    '2027-01-13/CPI': {'consensus': {'mom': 0.2}, 'actual': {'mom': 0.0}, 'reaction': {'step': -1, 'score': -1.1, 'confidence': 0}},
    '2027-01-27/FOMC': {'consensus': {'expected_bp': -20}, 'actual': {'change_bp': 0, 'tone': 1}},
    '2027-02-10/CPI': {'manual_step': 1.0, 'data_step': 0},
}


def scale_case():
    return {'name': 'scale', 'op': 'scale',
            'cpi': [[0.4, 0.3], [0.3, 0.2], [0.5, 0.3], [0.1, 0.3], [0.2, 0.3], [0.25, 0.3], [None, 0.3], ['0.4', '0.2'],
                    [0.30000000000000004, 0.2], [True, 0.0], [float('nan'), 0.1], [0.15, 0.05]],
            'fomc': [[0, -20], [-25, -20], [-25, -5], [25, 0], [0, 0, 2], [0, 0, -1.5], [None, None, 2], [None, None],
                     [-50, -25, 0], [5, 0, -2], [0, -4.99]],
            'reaction': [{'SPY': -0.3, 'QQQ': -0.4, 'TLT': -0.25, 'UUP': 0.12}, {'SPY': 0.6, 'QQQ': 0.9},
                         {'SPY': -0.1}, {}, {'SPY': 0.0, 'QQQ': 0.0}, {'TLT': '0.5', 'UUP': None, 'XXX': 4},
                         {'SPY': -0.7, 'QQQ': -0.9, 'TLT': 0.3, 'UUP': 0.2}],
            'names': ['very_hot', 'hawkish', '+1', '-2', '3', 'in line', 'In-Line', ' cool ', 'nope', '', 'very dovish',
                      '+0', '1_0']}


def cal_with_extra():
    c = copy.deepcopy(CAL)
    c['types']['ODD'] = {'label': 'Odd', 'enabled': True, 'group': 'odd', 'kind': 'cpi', 'session': 'pre'}
    c['events'] += [{'date': '2026-12-09', 'event': 'odd', 'time': '13:15', 'source': 'x'},
                    {'date': '2026-12-09', 'event': 'UNKNOWN', 'time': '10:00'},
                    {'date': 'bad', 'event': 'CPI', 'time': '08:30'},
                    {'date': '2026-12-11', 'event': 'CPI', 'time': '8:30'},
                    {'event': 'CPI', 'time': '08:30'},
                    {'date': '20261216', 'event': 'PPI', 'time': '09:45', 'confirmed': False}]
    return c


def cases():
    out = [scale_case()]
    for day, ev in [('2026-12-10', 'CPI'), ('2026-12-09', 'FOMC'), ('2026-12-09', 'FOMC_PRESS'), ('2026-11-10', 'cpi'),
                    ('2026-12-04', 'NFP'), ('2027-01-13', 'CPI'), ('2027-01-27', 'FOMC'), ('2027-02-10', 'CPI'),
                    ('2026-12-15', 'PPI'), ('2026-12-15', 'NOPE')]:
        out.append({'name': f"reading {day} {ev}", 'op': 'reading', 'day': day, 'event': ev, 'cal': CAL,
                    'readings': READINGS})
    for day, types, b, a, f in [('2026-12-09', 'true', 15, 15, 30), ('2026-12-09', 'all', 7.5, 0, 45),
                                ('2026-12-10', 'CPI,FOMC,PPI', 240, 240, 240), ('2026-12-04', 'CPI,FOMC,PPI,NFP', 15, 15, 30),
                                ('2026-12-04', None, 15, 15, 30), ('2026-12-09', 'off', 15, 15, 30),
                                ('2026-12-09', ['fomc', 'odd'], 15, 15, 30), ('2026-12-09', True, 15, 15, 30),
                                ('2026-12-09', False, 15, 15, 30)]:
        out.append({'name': f"windows {day} {types} {b}", 'op': 'windows', 'day': day, 'types': types, 'before': b,
                    'after': a, 'fomc_after': f, 'cal': cal_with_extra()})
    for now, types in [('2026-12-10T08:15:00', 'true'), ('2026-12-10T08:30:00', 'true'), ('2026-12-10T09:31:12', 'true'),
                       ('2026-12-09T13:59:59', 'true'), ('2026-12-09T14:00:00.500000', 'true'), ('2026-12-09T15:00:00', 'CPI'),
                       ('2026-12-04T07:00:00', 'all'), ('2026-12-04T09:00:00', 'CPI,FOMC,PPI,NFP'), ('2026-12-05T09:00:00', 'true'),
                       ('2026-12-09T16:00:00', 'all')]:
        out.append({'name': f"for_run {now} {types}", 'op': 'for_run', 'now': now, 'types': types, 'cal': cal_with_extra(),
                    'readings': READINGS})
    for now, ev, f in [('2026-12-10T08:00:00', 'true', 0.8), ('2026-12-10T08:00:00', 'true', 1.0),
                       ('2026-12-10T08:45:00', 'true', 0.8), ('2026-12-09T08:00:00', 'true', 0.8),
                       ('2026-12-10T08:00:00', 'FOMC', 0.5), ('2026-12-10T08:00:00', 'true', 0),
                       ('2026-12-10T08:00:00', 'true', 1.5), ('2026-11-24T08:00:00', 'true', 0.8)]:
        out.append({'name': f"run_record {now} {ev} {f}", 'op': 'run_record', 'now': now, 'list_events': ev,
                    'pre_score_factor': f, 'cal': CAL, 'readings': READINGS})
    bad = copy.deepcopy(CAL)
    bad['types']['XX'] = {'kind': 'gdp', 'enabled': 'yes'}
    bad['types']['YY'] = 'nope'
    bad['events'] += [{'date': '2026-12-12', 'event': 'CPI', 'time': '08:30', 'source': 's'},
                      {'date': '2026-12-10', 'event': 'CPI', 'time': '25:00', 'source': 's'},
                      {'date': 20261211, 'event': 'cpi', 'time': '08:30'}, 'junk',
                      {'date': '2026-13-01', 'event': 'CPI'}, {'date': None, 'event': 'CPI'},
                      {'date': '2027-03-03', 'event': 'XX', 'time': '10:00', 'confirmed': False, 'note': 'maybe'}]
    for name, doc in [('real', CAL), ('extra', cal_with_extra()), ('bad', bad), ('not a dict', [1, 2]),
                      ('empty', {}), ('no events', {'types': CAL['types']})]:
        out.append({'name': f"validate {name}", 'op': 'validate', 'doc': doc})
    for now in ('2026-12-09T14:29:00', '2026-12-10T08:30:00', '2027-02-10T12:00:00'):
        out.append({'name': f"build {now}", 'op': 'build', 'now': now, 'cal': CAL, 'readings': READINGS})
    out += reaction_cases()
    out += gate_cases()
    out += trader_cases()
    out += hold_cases()
    return out


def bars(day, start_utc_h, closes, start_min=0, gap_at=None):
    rows = []
    for i, c in enumerate(closes):
        if gap_at is not None and i in gap_at:
            continue
        m = start_min + i
        rows.append({'t': f"{day}T{start_utc_h + m // 60:02d}:{m % 60:02d}:00Z", 'o': c, 'h': c + 0.05, 'l': c - 0.05, 'c': c,
                     'v': 1000})
    return rows


def reaction_cases():
    # 2026-12-10 is EST (UTC-5): 08:30 ET = 13:30Z; 2026-03-11 is EDT (UTC-4): 08:30 ET = 12:30Z (the DST check)
    spy = [600 + 0.1 * i for i in range(10)] + [600.5 - 0.3 * i for i in range(20)]
    qqq = [500 + 0.05 * i for i in range(10)] + [500.2 - 0.4 * i for i in range(20)]
    tlt = [90 - 0.01 * i for i in range(30)]
    uup = [27 + 0.002 * i for i in range(30)]
    out = []
    for day, h in (('2026-12-10', 13), ('2026-03-11', 12)):
        rows = {'SPY': bars(day, h, spy, 20), 'QQQ': bars(day, h, qqq, 20, gap_at={13, 14, 15}),
                'TLT': bars(day, h, tlt, 20), 'UUP': bars(day, h, uup, 20) + [{'t': 'bad'}, {'t': f"{day}T{h}:59:00Z", 'o': None}]}
        out.append({'name': f"reaction {day}", 'op': 'reaction', 'rows': rows, 'at': f"{day}T08:30:00"})
    out.append({'name': 'reaction no base', 'op': 'reaction', 'rows': {'SPY': bars('2026-12-10', 12, spy, 0)},
                'at': '2026-12-10T08:30:00'})
    out.append({'name': 'reaction empty', 'op': 'reaction', 'rows': {}, 'at': '2026-12-10T08:30:00'})
    return out


def gate_cases():
    out = [{'name': 'gate validate', 'op': 'gate_validate', 'cases': [
        {}, {'macro_mode': 'maybe'}, {'macro_mode': True}, {'macro_rate_sensitive': 'yes'}, {'macro_stop_mode': 'trail'},
        {'macro_size_scope': 'week'}, {'macro_no_entry_before_min': 241}, {'macro_no_entry_after_min': -1},
        {'macro_fomc_no_entry_after_min': True}, {'macro_stop_lead_min': '5'}, {'macro_step_extend_min': 0},
        {'macro_lift_after_min': 240.0}, {'macro_size_factor': 0}, {'macro_size_factor': 1.5}, {'macro_size_factor': 1},
        {'macro_rate_sensitive_max_cap': -1}, {'macro_rate_sensitive_max_cap': 'x'}, {'macro_rate_sensitive_max_cap': True},
        {'macro_step_size': ''}, {'macro_step_size': 'very_hot:0.5,hot:0.75,very_hawkish:0.5,hawkish:0.75'},
        {'macro_step_size': 'scorching:0.5'}, {'macro_step_size': 'hot:abc'}, {'macro_step_size': 'hot'},
        {'macro_step_size': 'hot:1.5'}, {'macro_step_size': ' Hot : 0.5 ,,'}, {'macro_step_lift': 'in_line,neutral'},
        {'macro_step_lift': '+1'}, {'macro_step_lift': 'warm'}, {'macro_step_lift': 'IN_LINE, cool'}]}]
    base = {'macro_mode': 'on'}
    q_cpi = [{'now': t, 'ticker': 'ABC', 'row': {'Ticker': 'ABC', 'Market_Cap': 5e9}} for t in (
        '2026-12-10T08:14:59', '2026-12-10T08:15:00', '2026-12-10T08:30:00', '2026-12-10T08:44:59', '2026-12-10T08:45:00',
        '2026-12-10T09:00:00', '2026-12-10T09:29:59', '2026-12-10T09:30:00', '2026-12-10T12:00:00', '2026-12-10T16:30:00')]
    q_fomc = [{'now': t, 'ticker': 'SMOL', 'row': {'Ticker': 'SMOL', 'Market_Cap': '1.5e9'}, 'mode': m} for t, m in (
        ('2026-12-09T13:44:00', 'on'), ('2026-12-09T13:45:00', 'shadow'), ('2026-12-09T14:30:00', 'on'),
        ('2026-12-09T15:00:00', 'on'), ('2026-12-09T15:14:59', 'on'), ('2026-12-09T15:15:00', 'on'),
        ('2026-12-09T15:59:00', 'shadow'), ('2026-12-09T16:00:00', 'on'), ('2026-12-09T19:00:00', 'on'))]
    q_fomc.append({'now': '2026-12-09T15:20:00', 'ticker': '', 'row': {'Ticker': 'xyz', 'Market_Cap': None}})
    q_fomc.append({'now': '2026-12-09T15:20:00', 'ticker': 'LIST'})
    for name, day, st, q in [
            ('cpi defaults', '2026-12-10', base, q_cpi),
            ('cpi day scope', '2026-12-10', {**base, 'macro_size_scope': 'day', 'macro_size_factor': 0.4}, q_cpi),
            ('cpi lift in_line', '2026-12-10', {**base, 'macro_step_lift': 'hot', 'macro_lift_after_min': 2}, q_cpi),
            ('cpi no cancel', '2026-12-10', {**base, 'macro_cancel_working_buys': False, 'macro_step_size': 'hot:0.3'}, q_cpi),
            ('fomc +2 extend', '2026-12-09', base, q_fomc),
            ('fomc rate sensitive', '2026-12-09', {**base, 'macro_rate_sensitive': 'on',
                                                   'macro_rate_sensitive_tickers': ['list', ' Abc ']}, q_fomc),
            ('fomc rate sensitive str', '2026-12-09', {**base, 'macro_rate_sensitive': 'shadow',
                                                       'macro_rate_sensitive_tickers': 'LIST,xyz',
                                                       'macro_rate_sensitive_max_cap': 1e9, 'macro_step_extend_min': 0}, q_fomc),
            ('fomc events CPI only', '2026-12-09', {**base, 'macro_events_on': 'CPI'}, q_fomc),
            ('nfp all', '2026-12-04', {**base, 'macro_events_on': 'all', 'macro_no_entry_before_min': 7.5},
             [{'now': t, 'ticker': 'J'} for t in ('2026-12-04T08:22:29', '2026-12-04T08:22:30', '2026-12-04T08:45:00',
                                                   '2026-12-04T09:31:00')]),
            ('no event day', '2026-12-08', base, q_cpi[:2])]:
        out.append({'name': f"gate entry {name}", 'op': 'gate_entry', 'day': day, 'settings': st, 'cal': CAL,
                    'readings': READINGS, 'queries': q})
    qx = [{'now': t, 'cost': c, 'stop': s, 'last': lst} for t, c, s, lst in (
        ('2026-12-10T08:24:00', 10.0, 9.5, 10.4), ('2026-12-10T08:25:00', 10.0, 9.5, 10.4),
        ('2026-12-10T08:25:00', 10.0, 9.5, 9.9), ('2026-12-10T08:25:00', 10.0, None, 9.9),
        ('2026-12-10T08:31:00', 10.0, 9.5, 10.01), ('2026-12-10T08:31:00', 10.0, 10.0, 10.003),
        ('2026-12-10T08:44:00', 10.0, 9.5, 9.4), ('2026-12-10T08:45:00', 10.0, 9.5, 10.4),
        ('2026-12-10T08:30:00', 0, 9.5, 10.4), ('2026-12-10T08:30:00', 10.0, 9.5, None),
        ('2026-12-10T08:26:00', 3.3333, 3.0, 3.6667))]
    for name, st in [('tighten', {**base, 'macro_stop_mode': 'tighten', 'resting_breakeven_pad_pct': 0.1}),
                     ('tighten no pad', {**base, 'macro_stop_mode': 'tighten', 'resting_breakeven_pad_pct': 0}),
                     ('flatten', {**base, 'macro_stop_mode': 'flatten_before', 'macro_stop_lead_min': 10}),
                     ('hold', base)]:
        out.append({'name': f"gate exit {name}", 'op': 'gate_exit', 'day': '2026-12-10', 'settings': st, 'cal': CAL,
                    'readings': READINGS, 'queries': qx})
    return out


def trader_cases():
    out = []
    row = {'Ticker': 'ABC', 'Market_Cap': 1e9}
    entries = [{'client_order_id': 'b1-ABC-1', 'ticker': 'ABC', 'purpose': 'entry'},
               {'client_order_id': 'b1-XYZ-1', 'ticker': 'XYZ', 'purpose': 'entry'}]
    exits = [{'client_order_id': 'x1s-ABC', 'order_type': 'STOP_LOSS', 'stop_price': 9.5},
             {'client_order_id': 'x1t-ABC', 'order_type': 'LIMIT', 'limit_price': 11.0},
             {'client_order_id': 'x2s-ABC', 'order_type': 'STOP_LOSS', 'stop_price': None}]

    def steps(day, t_entry, t_after, t_pass):
        return [
            {'now': f"{day}T{t_pass[0]}", 'call': 'pass', 'entries': entries},
            {'now': f"{day}T{t_entry}", 'call': 'entry', 'ticker': 'ABC', 'row': row, 'quantities': [100, 50, 1]},
            {'now': f"{day}T{t_entry}", 'call': 'entry', 'ticker': 'ABC', 'row': row, 'quantities': [100, 50, 1]},
            {'now': f"{day}T{t_pass[1]}", 'call': 'pass', 'entries': entries},
            {'now': f"{day}T{t_pass[1]}", 'call': 'pass'},
            {'now': f"{day}T{t_after}", 'call': 'entry', 'ticker': 'ABC', 'row': row, 'quantities': [100, 50, 1]},
            {'now': f"{day}T{t_after}", 'call': 'entry', 'ticker': 'ABC', 'row': row, 'quantities': [1]},
            {'now': f"{day}T{t_after}", 'call': 'entry', 'ticker': 'BIG', 'row': {'Ticker': 'BIG', 'Market_Cap': 9e9},
             'quantities': [7]},
            {'now': f"{day}T{t_pass[0]}", 'call': 'exit', 'ticker': 'ABC', 'cost': 10.0, 'stop': 9.5, 'last': 10.4,
             'open_exits': exits},
            {'now': f"{day}T{t_pass[0]}", 'call': 'exit', 'ticker': 'ABC', 'cost': 10.0, 'stop': 9.5, 'last': 10.4,
             'open_exits': exits, 'extended': True},
            {'now': f"{day}T{t_pass[0]}", 'call': 'exit', 'ticker': 'ABC', 'cost': 10.0, 'stop': 9.5, 'last': 9.9,
             'open_exits': exits},
            {'now': f"{day}T{t_pass[0]}", 'call': 'exit', 'ticker': 'ABC', 'cost': 10.0, 'stop': 10.05, 'last': 10.06,
             'open_exits': exits}]

    cpi = steps('2026-12-10', '08:20:00', '09:00:00', ('08:27:00', '08:31:30'))
    fomc = steps('2026-12-09', '13:50:00', '16:30:00', ('13:58:00', '14:10:00'))
    for mode in ('on', 'shadow'):
        for name, day, st, sts in [
                ('cpi tighten', '2026-12-10', {'macro_stop_mode': 'tighten', 'resting_breakeven_pad_pct': 0.2,
                                               'macro_size_scope': 'day'}, cpi),
                ('cpi flatten', '2026-12-10', {'macro_stop_mode': 'flatten_before', 'macro_size_factor': 0.01}, cpi),
                ('fomc rate sensitive', '2026-12-09', {'macro_rate_sensitive': 'on', 'macro_stop_mode': 'tighten',
                                                       'macro_step_size': 'very_hawkish:0.25'}, fomc),
                ('fomc rs shadow', '2026-12-09', {'macro_rate_sensitive': 'shadow', 'macro_cancel_working_buys': False}, fomc),
                ('plain day', '2026-12-08', {'macro_stop_mode': 'tighten'}, steps('2026-12-08', '08:20:00', '09:00:00',
                                                                                   ('08:27:00', '08:31:30')))]:
            out.append({'name': f"trader {mode} {name}", 'op': 'trader', 'mode': 'paper', 'day': day,
                        'settings': {**st, 'macro_mode': mode}, 'cal': CAL, 'readings': READINGS, 'steps': sts})
    out.append({'name': 'trader off', 'op': 'trader', 'mode': 'paper', 'day': '2026-12-10',
                'settings': {'macro_stop_mode': 'tighten'}, 'cal': CAL, 'readings': READINGS, 'steps': cpi})
    out.append({'name': 'trader bad calendar', 'op': 'trader', 'mode': 'virtual', 'day': '2026-12-10',
                'settings': {'macro_mode': 'on', 'macro_stop_mode': 'tighten'}, 'cal': {'types': 'x', 'events': [1]},
                'readings': READINGS, 'steps': cpi})
    return out


def hold_cases():
    doc = {'schema_version': 1, 'events': [
        {'id': '2026-10-28/FOMC', 'date': '2026-10-28', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
         'group': 'FOMC', 'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hawkish Fed',
         'surprise_basis': 'reaction'},
        {'id': '2026-11-10/CPI', 'date': '2026-11-10', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
         'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hot inflation', 'surprise_basis': 'reaction'},
        {'id': '2026-11-13/PPI', 'date': '2026-11-13', 'event': 'PPI', 'kind': 'ppi', 'time_et': '08:30', 'group': 'PPI',
         'enabled': False, 'status': 'upcoming', 'surprise': None},
        {'id': '2026-11-20/CPI', 'date': '2026-11-20', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
         'enabled': True, 'status': 'released', 'surprise': -2, 'label': 'very cool inflation', 'surprise_basis': 'consensus'},
        {'id': '2026-12-09/FOMC', 'date': '2026-12-09', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
         'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None},
        {'id': '2026-12-09/FOMC_PRESS', 'date': '2026-12-09', 'event': 'FOMC_PRESS', 'kind': 'fomc', 'time_et': '14:30',
         'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None},
        {'id': '2026-12-10/CPI', 'date': '2026-12-10', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
         'enabled': True, 'status': 'upcoming', 'surprise': None}]}
    tech = {'Ticker': 'NXPI', 'Sector': 'Technology', 'Industry': 'Semiconductors', 'Market_Cap': 5e10}
    bank = {'Ticker': 'XB', 'Sector': 'Financial', 'Industry': 'Banks - Regional', 'Market_Cap': 1e9}
    home = {'Ticker': 'HB', 'Sector': 'Consumer Cyclical', 'Industry': 'Home Builders', 'Market_Cap': '3e9'}
    reit = {'Ticker': 'RT', 'Sector': 'Real Estate', 'Industry': 'REIT - Office', 'Market_Cap': None}
    on = {'macro': {'enabled': True, 'mode': 'on'}}
    tilt = {'macro': {'enabled': True, 'score_tilt': {'tech_growth': {'hot': -3, 'cool': 0}, 'small_caps': {'hot': -1.5},
                                                      'financials': {'cool': -2}}, 'reading_days': 5}}
    small = {'macro': {'enabled': True, 'entry_timing': 'smaller', 'event_size_factor': 0.5, 'reading_size_factor': 0.75,
                       'hold_through': 'tighten', 'hold_window_days': 2, 'watch_groups': ['tech_growth', 'regional_banks']}}
    reduce = {'macro': {'enabled': True, 'entry_timing': 'off', 'hold_through': 'reduce', 'reading_size_factor': 0.5,
                        'reading_days': 10, 'watch_min_step': 2}}
    configs = [{}, on, tilt, small, reduce, {'macro': {'mode': 'maybe'}}, {'macro': {'macro_drift': 'on'}},
               {'macro': {'event_size_factor': 1.5}}, {'macro': {'nope': 1, 'zap': 2}},
               {'macro': {'score_tilt': {'tech_growth': {'hot': 2}}}}, {'macro': {'watch_groups': ['crypto', 'x']}},
               {'macro': {'entry_timing': 'later'}}, {'macro': {'hold_through': 'sell'}},
               {'macro': {'event_size_factor': True}}, None, {'macro': None}]
    qs = []
    for now, buy_by in (('2026-11-10T12:00:00', '2026-11-11'), ('2026-11-12T09:00:00', '2026-11-12'),
                        ('2026-12-07T10:00:00', '2026-12-08'), ('2026-12-08T15:00:00', '2026-12-09'),
                        ('2026-12-09T14:15:00', '2026-12-09'), ('2026-12-09T15:00:00', '2026-12-12'),
                        ('2026-11-21T10:00:00', '2026-11-30'), ('2026-12-03T23:59:30', '2026-12-04')):
        for m in ({}, on, tilt, small, reduce):
            for row in (tech, bank, home, reit):
                qs.append({'now': now, 'buy_by': buy_by, 'manifest': m, 'row': row})
    return [{'name': 'hold', 'op': 'hold', 'doc': doc, 'configs': configs, 'queries': qs}]


def shared(cs):
    """{'calendars': {name: doc}, 'cases': [...]}: each calendar written once, a case's "cal" / "doc" names it."""
    cals, out = {}, []
    for c in cs:
        c = dict(c)
        for k in ('cal', 'doc'):
            if isinstance(c.get(k), dict) and c.get('op') != 'hold':
                key = json.dumps(c[k], sort_keys=True)
                name = next((n for n, d in cals.items() if json.dumps(d, sort_keys=True) == key), None)
                if name is None:
                    name = f"cal{len(cals) + 1}"
                    cals[name] = c[k]
                c[k] = '@' + name
        out.append(c)
    return {'calendars': cals, 'cases': out}


if __name__ == '__main__':
    doc = shared(cases())
    lines = ['{"calendars": ' + json.dumps(doc['calendars']) + ', "cases": [']
    lines += [json.dumps(c) + (',' if i + 1 < len(doc['cases']) else '') for i, c in enumerate(doc['cases'])]
    (HERE / 'cases.json').write_text('\n'.join(lines) + ']}\n')
    print(f"wrote {HERE / 'cases.json'}")
