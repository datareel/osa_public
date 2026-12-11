# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Which symbols an item is about (subject.py): only those can make it hot or feed the news gate."""

import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news import hot as H
from osa_news import items as I
from osa_news import subject as S
from osa_news.store import Store

NOW = datetime.datetime.now(datetime.timezone.utc)
NAMES = {'ZGLE': 'Zenith Alpha Inc. Class C', 'ZDIT': 'Zeddit, Inc.', 'GRDX': 'Gridworks Holdings Inc',
         'XRX': 'Xandar Imaging Holdings Corp', 'AQSR': 'AQ Skyrelay, Inc.', 'C': 'Cobalt Bank Inc', 'ZTPH': 'Zeta Pharma'}


def item(title, symbols, apis=('yahoo',), kind='news'):
    it = I.make_item(apis[0], title, NOW - datetime.timedelta(minutes=5), list(symbols), kind=kind, fetched=NOW)
    it['apis'] = list(apis)
    return it


class SubjectTest(unittest.TestCase):
    def subj(self, it):
        return S.subjects(it, lambda s: NAMES.get(s, ''))

    def test_mentioned_is_not_the_subject(self):
        self.assertEqual(self.subj(item('Zeddit stock plunges 29.2% as Zoogle AI cuts US traffic', ['ZGLE'],
                                        ('finnhub', 'yahoo'))), [])
        self.assertEqual(self.subj(item('The Nasdaq 100 Briefly Fell Into a Correction', ['AMZN', 'INTC'])), [])

    def test_ticker_or_name_in_the_headline(self):
        self.assertEqual(self.subj(item('Why is Gridworks (GRDX) stock rocketing higher today', ['GRDX'])),
                         ['GRDX'])
        self.assertEqual(self.subj(item('Xandar cuts guidance', ['XRX'])), ['XRX'])
        self.assertEqual(self.subj(item('Zeta Pharma receives FDA approval', ['ZTPH'])), ['ZTPH'])
        self.assertEqual(self.subj(item('AQ Skyrelay prices offering', ['AQSR'])), ['AQSR'])
        self.assertEqual(self.subj(item('Banks rally; C stock leads', ['C'])), ['C'])
        self.assertEqual(self.subj(item('A cut, a C grade, nothing else', ['C'])), [])      # one letter: strict

    def test_sources_that_name_the_company(self):
        self.assertEqual(self.subj(item('424B5', ['BOOM'], ('sec',), kind='filing')), ['BOOM'])
        self.assertEqual(self.subj(item('trading halted', ['QRTO'], ('nasdaq_halts',), kind='halt')), ['QRTO'])
        self.assertEqual(self.subj(item('Board approves plan', ['XYZ'], ('finviz',))), ['XYZ'])
        self.assertEqual(self.subj(item('Board approves plan', ['A1', 'B1', 'C1'], ('finviz',))), [])

    def test_name_words(self):
        self.assertEqual(S.name_words('Zenith Alpha Inc. Class C'), 'zenith')
        self.assertEqual(S.name_words('AQ Skyrelay, Inc.'), 'aq skyrelay')
        self.assertEqual(S.name_words(''), '')


class HotSubjectTest(unittest.TestCase):
    def test_hot_list_and_store(self):
        d = temp_data()
        sec = os.path.join(d, 'news', 'sec')
        os.makedirs(sec)
        with open(os.path.join(sec, 'company_tickers.json'), 'w') as f:
            json.dump({'0': {'ticker': 'ZGLE', 'title': 'Zenith Alpha Inc.'}, '1': {'ticker': 'ZDIT', 'title': 'Zeddit, Inc.'}}, f)
        st = Store(os.path.join(d, 'news'))
        res = st.add([item('Zeddit stock plunges 29.2% as Zoogle AI cuts US traffic', ['ZGLE'], ('finnhub', 'yahoo')),
                      item('Zeddit stock plunges 40% after traffic warning', ['ZDIT'], ('finnhub',))])
        by = {i['symbols'][0]: i for i in res['items']}
        self.assertEqual((by['ZGLE']['subjects'], by['ZDIT']['subjects']), ([], ['ZDIT']))
        new = H.HotList(d).add(res['items'])
        self.assertEqual([e['symbol'] for e in new], ['ZDIT'])
        # an old hot list from before subjects: refilter finds and removes the mention
        path = os.path.join(H.hot_dir(d), 'hot_list.json')
        with open(path) as f:
            doc = json.load(f)
        doc['items'].append({**doc['items'][0], 'key': 'x:ZGLE', 'symbol': 'ZGLE',
                             'title': 'Zeddit stock plunges 29.2% as Zoogle AI cuts US traffic', 'apis': ['finnhub']})
        with open(path, 'w') as f:
            json.dump(doc, f)
        self.assertEqual([e['symbol'] for e in H.refilter(d)], ['ZGLE'])
        self.assertEqual(len(H.read_hot(d)), 2)                    # dry run
        H.refilter(d, apply=True)
        self.assertEqual([e['symbol'] for e in H.read_hot(d)], ['ZDIT'])
        idx = json.load(open(st.index_file('ZGLE')))['items'][0]
        self.assertEqual(idx['subjects'], [])                      # the gate sees it is not about ZGLE


if __name__ == '__main__':
    unittest.main()
