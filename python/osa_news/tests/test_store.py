# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Items (ids, tags, times, merges), the store (dedupe across APIs, indexes, rebuild, archive), the reader
and the keys file."""

import datetime
import gzip
import json
import os
import stat
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE, NOW, temp_data

from osa_news import items as I
from osa_news import reader
from osa_news.secrets import Secrets, read_env_file
from osa_news.store import Store


def wjson(path, data):
    with open(path, 'w') as handle:
        json.dump(data, handle)


def rjson(path):
    with open(path) as handle:
        return json.load(handle)


def item(api, title, when, symbols, **kw):
    return I.make_item(api, title, when, symbols, fetched=NOW, **kw)


class ItemsTest(unittest.TestCase):
    def test_same_headline_same_day_same_id(self):
        a = item('finviz', 'Xandar Debt Tumbles!', '2026-10-30 12:28:56', ['XRX'])
        b = item('google', 'xandar debt tumbles - Reuters', '2026-10-30T20:00:00Z', ['XRX'])
        c = item('finviz', 'Xandar Debt Tumbles!', '2026-10-31 12:28:56', ['XRX'])
        self.assertEqual(a['id'], b['id'])
        self.assertNotEqual(a['id'], c['id'])

    def test_merge(self):
        a = item('finviz', 'Xandar Debt Tumbles', '2026-10-30 12:28:56', ['XRX'], publisher='Pitchbook')
        b = item('alpaca', 'Xandar debt tumbles', '2026-10-30 12:00:00', ['XRX', 'HPQ'], publisher='Benzinga',
                 summary='more', kind='analyst')
        m, changed = I.merge(a, b)
        self.assertTrue(changed)
        self.assertEqual(m['symbols'], ['XRX', 'HPQ'])
        self.assertEqual(m['apis'], ['finviz', 'alpaca'])
        self.assertEqual(m['publishers'], ['Pitchbook', 'Benzinga'])
        self.assertEqual(m['time'], '2026-10-30T16:00:00Z')        # the earliest
        self.assertEqual(m['summary'], 'more')
        self.assertEqual(m['kind'], 'analyst')
        self.assertFalse(I.merge(m, b)[1])

    def test_tags_keep_the_sip_catalyst_tags(self):
        sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))
        from osa_sip.catalysts import CATALYST_TAGS
        self.assertEqual({k: I.TAGS[k] for k in CATALYST_TAGS}, CATALYST_TAGS)
        self.assertEqual(I.SIP_TAGS, list(CATALYST_TAGS))
        self.assertIn('Offering', I.tag('Company prices $10 million registered direct offering'))
        self.assertIn('13D', I.tag('Activist discloses 9% stake in Xandar (Schedule 13D)'))
        self.assertIn('Halt', I.tag('XYZ trading halted, news pending'))

    def test_times(self):
        self.assertEqual(I.iso(I.parse_time('2026-10-30 12:00:00')), '2026-10-30T16:00:00Z')   # EDT
        self.assertEqual(I.iso(I.parse_time('2026-12-01 12:00:00')), '2026-12-01T17:00:00Z')   # EST
        self.assertEqual(I.iso(I.parse_time('Fri, 30 Oct 2026 08:01:00 -0400')), '2026-10-30T12:01:00Z')
        self.assertEqual(I.iso(I.parse_time(1793370240)), '2026-10-30T14:24:00Z')
        self.assertIsNone(I.parse_time('not a time'))

    def test_us_eastern_fallback(self):
        tz = I._UsEastern()
        for when, offset in (('2026-10-30T16:00:00', -4), ('2026-11-02T16:00:00', -5), ('2026-03-09T16:00:00', -4),
                             ('2026-03-07T16:00:00', -5)):
            utc = datetime.datetime.fromisoformat(when).replace(tzinfo=datetime.timezone.utc)
            local = utc.astimezone(tz)
            self.assertEqual(local.utcoffset(), datetime.timedelta(hours=offset), when)

    def test_bad_items_dropped(self):
        self.assertIsNone(item('x', '', '2026-10-30 12:00', ['XRX']))
        self.assertIsNone(item('x', 'title', 'never', ['XRX']))
        self.assertIsNone(item('x', 'title', '2026-10-30 12:00', ['not a ticker!']))
        self.assertEqual(item('x', 'A <b>bold</b> &amp; title', '2026-10-30', ['brk/b'])['title'], 'A bold & title')
        self.assertEqual(item('x', 't', '2026-10-30', ['brk/b'])['symbols'], ['BRK.B'])


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        self.store = Store(os.path.join(self.data, 'news'), clock=lambda: NOW)

    def test_add_dedupe_merge_index(self):
        a = item('finviz', 'Xandar debt tumbles', '2026-10-30 12:28:56', ['XRX'])
        b = item('alpaca', 'Xandar debt tumbles', '2026-10-30 12:00:00', ['XRX', 'HPQ'])
        c = item('yahoo', 'Xandar cuts dividend', '2026-10-29 12:00:00', ['XRX'])
        st = self.store.add([a, c])
        self.assertEqual((st['new'], st['merged']), (2, 0))
        st = self.store.add([b, a])
        self.assertEqual((st['new'], st['merged']), (0, 1))
        self.assertEqual(st['symbols'], {'XRX', 'HPQ'})
        self.assertEqual(self.store.add([a, b])['merged'], 0)          # nothing new: nothing written
        with open(self.store.day_file('2026-10-30')) as handle:
            lines = handle.read().splitlines()
        self.assertEqual(len(lines), 2)                                 # appended, the last line wins
        fresh = Store(os.path.join(self.data, 'news'), clock=lambda: NOW)
        merged = fresh.get(a['id'], '2026-10-30')
        self.assertEqual(merged['apis'], ['finviz', 'alpaca'])
        hpq = rjson(fresh.index_file('HPQ'))['items']
        self.assertEqual([i['title'] for i in hpq], ['Xandar debt tumbles'])
        xrx = reader.news_for('XRX', data=self.data)
        self.assertEqual([i['title'] for i in xrx], ['Xandar debt tumbles', 'Xandar cuts dividend'])
        self.assertIsNotNone(self.store.last_write())

    def test_another_writer_is_seen(self):
        a = item('finviz', 'One', '2026-10-30 10:00', ['XRX'])
        other = Store(os.path.join(self.data, 'news'), clock=lambda: NOW)
        self.store.add([a])
        other.items_of_day('2026-10-30')
        b = item('yahoo', 'One', '2026-10-30 09:00', ['XRX'])
        self.store.add([b])
        self.assertEqual(other.add([a])['new'], 0)          # it reads the first writer's lines before merging

    def test_torn_last_line(self):
        a = item('finviz', 'One', '2026-10-30 10:00', ['XRX'])
        self.store.add([a])
        with open(self.store.day_file('2026-10-30'), 'a') as h:
            h.write('{"id": "torn')
        fresh = Store(os.path.join(self.data, 'news'), clock=lambda: NOW)
        b = item('finviz', 'Two', '2026-10-30 11:00', ['XRX'])
        self.assertEqual(fresh.add([b])['new'], 1)
        again = Store(os.path.join(self.data, 'news'), clock=lambda: NOW)
        self.assertEqual({i['title'] for i in again.items_of_day('2026-10-30')}, {'One', 'Two'})

    def test_items_older_than_keep_days_dropped(self):
        st = self.store.add([item('finviz', 'Year old', '2025-10-01 10:00', ['XRX'])])
        self.assertEqual((st['new'], st['too_old']), (0, 1))
        self.assertEqual(self.store.days(), [])

    def test_index_max_symbols(self):
        # 12/04/2026 (osa_prod news_store.h index_max_symbols): an item naming more symbols than the cap goes only
        # under its subjects; 0 (the default) under every symbol
        syms = ['XRX'] + ['Z%02d' % n for n in range(40)]
        a = item('nasdaq', 'XRX beats estimates', '2026-10-30 12:00:00', syms)
        self.store.index_max_symbols = 25
        self.store.add([a])
        names = sorted(os.listdir(self.store.index_dir))
        self.assertEqual(names, ['XRX.json'])
        d2 = temp_data()
        other = Store(os.path.join(d2, 'news'), clock=lambda: NOW)
        other.add([a])
        self.assertEqual(len(os.listdir(other.index_dir)), 41)

    def test_index_keeps_days(self):
        old = item('finviz', 'Ancient', '2026-06-01 10:00', ['XRX'])
        new = item('finviz', 'Recent', '2026-10-30 10:00', ['XRX'])
        Store(os.path.join(self.data, 'news'), clock=lambda: NOW - datetime.timedelta(days=100)).add([old])
        self.store.add([new])
        self.assertEqual([i['title'] for i in reader.news_for('XRX', data=self.data)], ['Recent'])
        self.assertEqual(self.store.rebuild()['symbols'], 1)
        self.assertEqual(self.store.days(), ['2026-06-01', '2026-10-30'])
        self.assertEqual(self.store.archive(), ['2026-06-01'])          # dry run
        self.assertTrue(os.path.exists(self.store.day_file('2026-06-01')))
        self.store.archive(apply=True)
        self.assertEqual(self.store.days(), ['2026-10-30'])
        gz = os.path.join(self.store.archive_dir, '2026-06-01.news.jsonl.gz')     # db/news/archive (2026-11-02n)
        with gzip.open(gz) as handle:
            self.assertIn(b'Ancient', handle.read())


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.data = temp_data()
        s = Store(os.path.join(self.data, 'news'))
        s.add([item('finviz', 'News', '2026-10-30 10:00', ['XRX']),
               item('sec', '8-K Xandar', '2026-10-30 07:00', ['XRX'], kind='filing', tags=['Earnings']),
               item('yahoo', 'Week old', '2026-10-24 10:00', ['XRX'])])

    def test_since_kinds_summary(self):
        self.assertEqual(len(reader.news_for('xrx', data=self.data)), 3)
        self.assertEqual([i['title'] for i in reader.news_for('XRX', kinds=['filing'], data=self.data)], ['8-K Xandar'])
        self.assertEqual(len(reader.news_for('XRX', since='2026-10-29T00:00:00Z', data=self.data)), 2)
        self.assertEqual(reader.news_for('NONE', data=self.data), [])
        s = reader.summarize(reader.news_for('XRX', data=self.data))
        self.assertEqual(s['count'], 3)
        self.assertEqual(s['latest']['title'], 'News')
        self.assertEqual(s['kinds']['filing'], 1)
        self.assertEqual(s['apis'], ['finviz', 'sec', 'yahoo'])

    def test_coverage(self):
        root = os.path.join(self.data, 'var', 'osa_news_manager')
        os.makedirs(root)
        os.environ['OSA_NEWS_MANAGER_DIR'] = root
        try:
            self.assertFalse(reader.Coverage(self.data).covered('XRX'))       # no manager
            import fcntl
            lock = open(os.path.join(root, 'manager.lock'), 'a+')
            self.addCleanup(lock.close)
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)                       # the manager runs (holds its lock)
            wjson(os.path.join(root, 'state.json'), {'active': True})
            open(os.path.join(root, 'heartbeat'), 'w').close()
            wjson(reader.watch_file(self.data),
                  {'symbols': {'XRX': {'polled': time.time() - 60}, 'OLD': {'polled': time.time() - 7200}}})
            cov = reader.Coverage(self.data)
            self.assertTrue(cov.covered('xrx'))
            self.assertFalse(cov.covered('OLD'))
            self.assertFalse(cov.covered('NEW'))
            os.utime(os.path.join(root, 'heartbeat'), (time.time() - 600, time.time() - 600))
            self.assertFalse(reader.Coverage(self.data).covered('XRX'))       # stale manager
            os.utime(os.path.join(root, 'heartbeat'), None)
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            self.assertFalse(reader.Coverage(self.data).covered('XRX'))       # killed: fresh heartbeat, no lock
        finally:
            del os.environ['OSA_NEWS_MANAGER_DIR']


class SecretsTest(unittest.TestCase):
    def test_env_only_plain_file_refused(self):
        d = temp_data()
        path = os.path.join(d, 'news_keys.env')
        with open(path, 'w') as h:
            h.write('# keys\nexport BENZINGA_API_KEY="abc123"\nAPCA_API_KEY_ID=id9\nbad line\n')
        os.chmod(path, 0o600)
        # the environment only (design rule 2026-11-03; 12/10/2026: a plain key file is refused, never read)
        with self.assertLogs('osa_news.secrets', 'ERROR') as logs:
            s = Secrets(env={'APCA_API_KEY_ID': 'fromenv'}, path=path)
            self.assertEqual(s.get('BENZINGA_API_KEY'), '')
            self.assertEqual(s.get('APCA_API_KEY_ID'), 'fromenv')
        self.assertEqual(len(logs.output), 1)
        self.assertIn('plaintext key file refused (news keys): ' + path, logs.output[0])
        self.assertIn('osa_key_files_migrate.sh', logs.output[0])
        self.assertNotIn('abc123', logs.output[0])
        # OSA_NEWS_ENV_FILE=1 no longer reads it either
        with self.assertLogs('osa_news.secrets', 'ERROR'):
            s = Secrets(env={'APCA_API_KEY_ID': 'fromenv', 'OSA_NEWS_ENV_FILE': '1'}, path=path)
            self.assertEqual(s.get('BENZINGA_API_KEY'), '')
        os.unlink(path)
        s = Secrets(env={'OSA_NEWS_ENV_FILE': '1'}, path=path)
        with self.assertLogs('osa_news.secrets', 'ERROR'):
            self.assertEqual(s.get('BENZINGA_API_KEY'), '')
        # no file, not asked for: quiet
        s = Secrets(env={'APCA_API_KEY_ID': 'fromenv'}, path=path)
        self.assertEqual(s.get('APCA_API_KEY_ID'), 'fromenv')
        # read_env_file stays for the one-time import (keys.import_keys) only
        with open(path, 'w') as h:
            h.write('APCA_API_KEY_ID=id9\n')
        os.chmod(path, 0o644)
        with self.assertLogs('osa_news.secrets', 'WARNING'):
            self.assertEqual(read_env_file(path), {})
        self.assertFalse(os.stat(path).st_mode & stat.S_IWOTH)

if __name__ == '__main__':
    unittest.main()
