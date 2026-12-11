# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Finviz Elite token (Settings.finviz_auth) is never written to a file: a SIP run's input snapshot, its settings
record (archive/settings/<stamp>.json) and a run inputs folder's meta.json carry the settings without it.
"""

import datetime
import gzip
import json
import pickle
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import run_inputs, snapshot  # noqa: E402
from osa_sip.config import Paths, Settings, settings_record  # noqa: E402

TOKEN = 'test-token-0123456789abcdef'


class NoToken(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_record(self):
        d = settings_record(Settings(finviz_auth=TOKEN))
        self.assertNotIn('finviz_auth', d)
        self.assertNotIn(TOKEN, json.dumps(d, default=str))
        self.assertEqual(settings_record({'finviz_auth': TOKEN, 'top': 10}), {'top': 10})

    def test_snapshot_and_inputs(self):
        class Rec:
            history_calls, tickers = {}, {}
        import pandas as pd
        now = datetime.datetime(2026, 11, 4, 4, 0)
        snap = snapshot.build(Rec(), now, 'pre', Settings(finviz_auth=TOKEN), pd.DataFrame(), pd.DataFrame(), [], [])
        self.assertNotIn('finviz_auth', snap['settings'])
        folder = snapshot.write(Paths(self.tmp / 'data'), '20261104_040000', snap)
        with gzip.open(folder / 'snapshot.pkl.gz', 'rb') as f:
            self.assertNotIn(TOKEN.encode(), pickle.dumps(pickle.load(f)))
        out = run_inputs.write(self.tmp / 'in', now, 'pre', '20261104_040000', [], {'finviz_auth': TOKEN, 'top': 10},
                               pd.DataFrame(), pd.DataFrame(), [], {})
        self.assertNotIn(TOKEN, (out / 'meta.json').read_text())

    def test_scrub_old_snapshots(self):
        import pandas as pd
        paths = Paths(self.tmp / 'data')
        old = {'version': 1, 'side': 'long', 'now': datetime.datetime(2026, 11, 3, 4, 0), 'phase': 'pre',
               'settings': {'finviz_auth': TOKEN, 'top': 10}, 'universe': pd.DataFrame(), 'gainers': pd.DataFrame(),
               'symbols': ['A'], 'tickers': [], 'history': {}, 'ticker_fields': {}}
        folder = snapshot.write(paths, '20261103_040000', old)
        self.assertEqual(len(snapshot.scrub_secrets(paths)), 1)                    # dry run: unchanged
        self.assertEqual(snapshot.load(folder)['settings'].get('finviz_auth'), TOKEN)
        snapshot.scrub_secrets(paths, apply=True)
        snap = snapshot.load(folder)
        self.assertNotIn('finviz_auth', snap['settings'])
        self.assertEqual(snap['settings']['top'], 10)
        self.assertEqual(snap['symbols'], ['A'])
        self.assertEqual(snapshot.scrub_secrets(paths), [])

    def test_pipeline_settings_record(self):
        from osa_sip import pipeline
        result = pipeline.RunResult(stamp='20261104_040000', generated='2026-11-04 04:00:00')
        pipeline._write_settings(Paths(self.tmp / 'data'), Settings(finviz_auth=TOKEN), result)
        text = (Paths(self.tmp / 'data').archive / 'settings' / '20261104_040000.json').read_text()
        self.assertNotIn(TOKEN, text)
        self.assertNotIn('finviz_auth', text)


if __name__ == '__main__':
    unittest.main()
