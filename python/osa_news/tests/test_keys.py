# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Where the news keys come from (keys.py): the encrypted store's check, the dev file, the import into the store."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news import keys as K


class Run:
    def __init__(self, rc=0, out=''):
        self.returncode, self.stdout, self.stderr = rc, out, ''


def dev_file(text):
    d = temp_data()
    path = os.path.join(d, 'news_keys.env')
    with open(path, 'w') as h:
        h.write(text)
    os.chmod(path, 0o600)
    return d, path


class KeysTest(unittest.TestCase):
    def test_status_never_shows_values(self):
        d, path = dev_file('FINNHUB_API_KEY=secret123\nMASSIVE_API_KEY=other456\n')
        out = ('news       FINNHUB_API_KEY               3  news/finnhub      set\n'
               'news       MASSIVE_API_KEY               3  news/massive      missing\n')
        rows, err = K.status(env={'MASSIVE_API_KEY': 'x'}, runner=lambda argv: Run(0, out), path=path,
                             repo=os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + '/../..')
        by = {r[0]: r for r in rows}
        # 12/10/2026: the plain dev file is never read for a key (the "dev file" column stays "no")
        self.assertEqual(by['FINNHUB_API_KEY'][2:], ('yes', 'no', 'no'))
        self.assertEqual(by['MASSIVE_API_KEY'][2:], ('no', 'no', 'yes'))
        self.assertEqual(err, '')
        self.assertNotIn('secret123', repr(rows))
        self.assertEqual(set(K.VARIABLES), {r[0] for r in rows})

    def test_store_unreadable(self):
        rows, err = K.status(env={}, runner=lambda argv: Run(1, ''), path='/nonexistent',
                             repo=os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + '/../..')
        self.assertTrue(err)
        self.assertEqual({r[2] for r in rows}, {'?'})

    def test_import(self):
        # distinctive fake values: a random temp folder name may hold short ones like "sec" (the old flaky failure)
        d, path = dev_file('APCA_API_KEY_ID=id1\nAPCA_API_SECRET_KEY=SeCrEt-9q\\ret\nFINNHUB_API_KEY=FhKey-77x\n')
        conf = os.path.join(d, 'drsecrets.conf')
        with open(conf, 'w') as h:
            h.write('DRSECRETS_KEY_SOURCE=master\nDRSECRETS_MASTER_KEY=/k/master.key\nEPDB_AUTH_TOOL=/bin/epdb\n'
                    f'DRSECRETS_DB={d}/db.ehd\n')
        calls = []

        def run(argv, data):
            calls.append((argv, data))
            # news/alpaca exists (update works), news/finnhub is new (update fails, add works)
            return Run(3 if '--update-record=news/finnhub' in argv else 0)
        lines = []
        self.assertEqual(K.import_keys(apply=False, path=path, runner=run, conf_path=conf, log=lines.append), 0)
        self.assertTrue(all('--dry-run' in a for a, _ in calls))
        self.assertTrue(all('SeCrEt-9q' not in ' '.join(a) and 'FhKey-77x' not in ' '.join(a) for a, _ in calls))
        alpaca = [x for x in calls if '--update-record=news/alpaca' in x[0]][0]
        self.assertEqual(alpaca[1], 'username=id1\npassword=SeCrEt-9q\\\\ret\n')  # values only on stdin, escaped
        add = [x for x in calls if '--add-record=news/finnhub' in x[0]][0]
        self.assertEqual(add[1], 'title=news/finnhub\npassword=FhKey-77x\n')
        self.assertIn('DRY RUN', lines[0])
        calls.clear()
        K.import_keys(apply=True, path=path, runner=run, conf_path=conf, log=lines.append)
        self.assertFalse(any('--dry-run' in a for a, _ in calls))

    def test_import_needs_the_master_key(self):
        d, path = dev_file('FINNHUB_API_KEY=fh\n')
        conf = os.path.join(d, 'drsecrets.conf')
        with open(conf, 'w') as h:
            h.write('DRSECRETS_KEY_SOURCE=kms\n')
        lines = []
        self.assertEqual(K.import_keys(path=path, conf_path=conf, runner=lambda a, d: Run(), log=lines.append), 1)
        self.assertIn('master key', lines[0])


if __name__ == '__main__':
    unittest.main()


class SetKeyTest(unittest.TestCase):
    def conf(self, source='master'):
        d = temp_data()
        conf = os.path.join(d, 'drsecrets.conf')
        with open(conf, 'w') as h:
            h.write(f'DRSECRETS_KEY_SOURCE={source}\nDRSECRETS_MASTER_KEY=/k/master.key\nEPDB_AUTH_TOOL=/bin/epdb\n'
                    f'DRSECRETS_DB={d}/db.ehd\n')
        return conf

    def test_fred_typed_at_a_prompt_goes_to_stdin_only(self):
        calls, lines = [], []

        def run(argv, data):
            calls.append((argv, data))
            return Run(3 if '--update-record=news/fred' in argv else 0)      # a new record: added
        rc = K.set_key('FRED_API_KEY', apply=False, prompt=lambda p: ' FrEdKey-31z \n', runner=run,
                       conf_path=self.conf(), log=lines.append)
        self.assertEqual(rc, 0)
        self.assertTrue(all('--dry-run' in a for a, _ in calls))
        self.assertTrue(all('FrEdKey-31z' not in ' '.join(a) for a, _ in calls))
        self.assertEqual([x for x in calls if '--add-record=news/fred' in x[0]][0][1],
                         'title=news/fred\npassword=FrEdKey-31z\n')
        self.assertFalse(any('FrEdKey-31z' in l for l in lines))
        self.assertIn('DRY RUN - would be added: news/fred', lines)
        calls.clear()
        K.set_key('FRED_API_KEY', apply=True, prompt=lambda p: 'FrEdKey-31z', runner=run, conf_path=self.conf(),
                  log=lines.append)
        self.assertFalse(any('--dry-run' in a for a, _ in calls))

    def test_refusals(self):
        lines = []
        never = lambda a, d: self.fail('epdb_auth_tool must not run')
        self.assertEqual(K.set_key('NOT_A_KEY', prompt=lambda p: 'x', runner=never, conf_path=self.conf(),
                                   log=lines.append), 1)
        self.assertEqual(K.set_key('APCA_API_KEY_ID', prompt=lambda p: 'x', runner=never, conf_path=self.conf(),
                                   log=lines.append), 1)                  # two variables in one record
        self.assertEqual(K.set_key('FRED_API_KEY', prompt=lambda p: 'x', runner=never, conf_path=self.conf('kms'),
                                   log=lines.append), 1)
        self.assertEqual(K.set_key('FRED_API_KEY', prompt=lambda p: '  ', runner=never, conf_path=self.conf(),
                                   log=lines.append), 1)

    def test_drsecrets_map_has_every_news_record(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, '..', '..', '..', 'automate', 'drsecrets.sh')) as h:
            text = h.read()
        for record, fields in K.RECORDS.items():
            for var, _, num in fields:
                self.assertRegex(text, rf'\nnews +{var} +{num} +{record}\n')
