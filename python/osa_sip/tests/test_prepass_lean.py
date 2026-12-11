# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The lean Python export beside the C++ inputs gather (retire-python-prepass; inputs_cpp.lean_export, run_inputs
lean / complete_export, runner.publish_cpp_early).

    python3 -m unittest tests.test_prepass_lean        (from python/osa_sip)

  export    a lean export is the full one minus inputs.json / corrections.json; complete_export makes it the full
            export byte for byte (a synthetic snapshot and the newest recorded production snapshots, read-only)
  switch    default full; env wins over the file; lean only with the cpp gather, its binary and the diff off
  runner    lean + cpp gather: published from the C++ folder, the Python folder has no scored files; a failed gather =
            the lean folder completed and published, the same published files as the full export's fallback
"""

import contextlib
import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import inputs_cpp, run_inputs, runner, snapshot  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402


def synthetic_snap():
    from tests.test_sip_run_cpp import daily
    import dataclasses
    now = datetime.datetime(2026, 11, 3, 10, 15)
    uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2'], 'Company': ['Zero Inc', 'One, Inc', 'Two Co'],
                        'Change': [0.1, 0.05, 0.01], 'Source': ['Finviz movers'] * 3, 'Pre_Score': [90.0, 80.0, 70.0]})
    hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1', 'U2'])}
    tf = {s: {'info': ('ok', {'longName': s + ' Corp', 'floatShares': 1e7}),
              'news': ('ok', [{'title': f'{s} wins a contract', 'providerPublishTime': 1762180000}])}
          for s in ['U0', 'U1', 'U2']}
    return {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular',
            'settings': dataclasses.asdict(Settings(charts=False, candidates=5)), 'universe': uni,
            'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist, 'ticker_fields': tf,
            'symbols': ['U0', 'U1', 'U2']}


def folder_bytes(folder):
    return {p.name: p.read_bytes() for p in sorted(Path(folder).iterdir()) if p.is_file()}


class Export(unittest.TestCase):
    def check(self, snap, all_stocks=None, data_dir=None):
        tmp = Path(tempfile.mkdtemp())
        try:
            with runner._held_now(snap['now']):
                full = run_inputs.export_snapshot(snap, tmp / 'full', all_stocks=all_stocks, data_dir=data_dir)
                lean = run_inputs.export_snapshot(snap, tmp / 'lean', all_stocks=all_stocks, data_dir=data_dir,
                                                  lean=True)
            fb, lb = folder_bytes(full), folder_bytes(lean)
            self.assertEqual(set(fb) - set(lb), set(run_inputs.LEAN_SKIPS))
            for name in lb:
                self.assertEqual(fb[name], lb[name], name)
            self.assertTrue(run_inputs.is_lean(lean))
            self.assertFalse(run_inputs.is_lean(full))
            with runner._held_now(snap['now']):
                run_inputs.complete_export(snap, lean, all_stocks=all_stocks, data_dir=data_dir)
            self.assertEqual(folder_bytes(lean), fb)
            self.assertFalse(run_inputs.is_lean(lean))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_synthetic(self):
        with mock.patch.dict(os.environ, {'OSA_REGRESSION': 'off'}):
            self.check(synthetic_snap())

    def test_recorded_snapshots(self):
        real = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')
        folders = snapshot.ready(Paths(real))[-3:]
        if not folders:
            self.skipTest('no recorded snapshot')
        from osa_sip import run_parity  # noqa: F401 - python/ on sys.path for the pickled errors
        for f in folders:
            with self.subTest(f.name):
                self.check(snapshot.load(f), Paths(real).all_stocks, real)


class Switch(unittest.TestCase):
    def test_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(inputs_cpp.export_mode(root, env={}), ('full', 'default'))
            (root / 'py_export.public').write_text('lean\n')
            self.assertEqual(inputs_cpp.export_mode(root, env={})[0], 'lean')
            self.assertEqual(inputs_cpp.export_mode(root, env={'OSA_SIP_PY_EXPORT': 'full'}), ('full', 'OSA_SIP_PY_EXPORT'))
            (root / 'py_export.public').write_text('fast\n')        # ignored
            self.assertEqual(inputs_cpp.export_mode(root, env={})[0], 'full')
            (root / 'py_export.dev1').write_text('lean\n')
            self.assertEqual(inputs_cpp.export_mode(root, env={'OSA_CORE': 'dev1'})[0], 'lean')

    def test_lean_needs_cpp_binary_and_diff_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            base = {'OSA_SIP_PY_EXPORT': 'lean', 'OSA_SIP_INPUTS': 'cpp', 'OSA_SIP_INPUTS_DIFF': 'off'}
            with mock.patch.object(inputs_cpp, 'available', return_value=True):
                self.assertEqual(inputs_cpp.lean_export(paths, env=base)[0], True)
                self.assertFalse(inputs_cpp.lean_export(paths, env={**base, 'OSA_SIP_PY_EXPORT': 'full'})[0])
                self.assertFalse(inputs_cpp.lean_export(paths, env={**base, 'OSA_SIP_INPUTS': 'shadow'})[0])
                self.assertFalse(inputs_cpp.lean_export(paths, env={**base, 'OSA_SIP_INPUTS_DIFF': 'on'})[0])
                self.assertFalse(inputs_cpp.lean_export(paths, env={k: v for k, v in base.items()
                                                                    if k != 'OSA_SIP_PY_EXPORT'})[0])
            with mock.patch.object(inputs_cpp, 'available', return_value=False):
                ok, why = inputs_cpp.lean_export(paths, env=base)
                self.assertFalse(ok)
                self.assertIn('not built', why)

    def test_complete_if_lean(self):
        snap = synthetic_snap()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'OSA_REGRESSION': 'off'}):
            paths = Paths(Path(tmp) / 'data')
            with runner._held_now(snap['now']):
                lean = run_inputs.export_snapshot(snap, Path(tmp) / 'lean', lean=True)
            other = Path(tmp) / 'cpp'
            self.assertIsNone(inputs_cpp.complete_if_lean(lean, other, snap, paths))   # C++ folder published
            self.assertTrue(run_inputs.is_lean(lean))
            self.assertIn('completed', inputs_cpp.complete_if_lean(lean, lean, snap, paths))
            self.assertFalse(run_inputs.is_lean(lean))
            self.assertIsNone(inputs_cpp.complete_if_lean(lean, lean, snap, paths))    # already whole


try:                        # the module, not its classes (unittest would collect an imported TestCase)
    import tests.test_runner as _test_runner
    _PUBLISH = {'cls': _test_runner.Publish}
    del _test_runner
    from tests.test_sip_run_cpp import BINARY as RUN_BINARY
except Exception:           # noqa: BLE001
    _PUBLISH, RUN_BINARY = {}, Path('/nonexistent')


@unittest.skipUnless(inputs_cpp.BINARY.exists() and RUN_BINARY.exists() and 'cls' in _PUBLISH,
                     'osa_sip_inputs / osa_sip_run not built')
class Runner(unittest.TestCase):
    def setUp(self):
        self.pub = _PUBLISH['cls']('run_once')
        self.pub.setUp()

    def tearDown(self):
        self.pub.tearDown()

    def run_mode(self, export, fail=False, name=None):
        env = {'OSA_SIP_INPUTS': 'cpp', 'OSA_SIP_INPUTS_DIFF': 'off', 'OSA_SIP_PY_EXPORT': export,
               'OSA_SIP_NEWS': 'stack', 'OSA_SIP_INPUTS_FEEDS': 'off'}
        real_wait = inputs_cpp.Gather.wait

        def failing(self):
            real_wait(self)
            self.error = self.error or 'forced failure (test)'
            return False
        seen = {}
        real_complete = run_inputs.complete_export

        def spy(snap, folder, **kw):
            seen['lean_before'] = run_inputs.is_lean(folder)
            return real_complete(snap, folder, **kw)
        from osa_sip import public, shadows_off_check
        held = shadows_off_check.held_mtimes(public, datetime.datetime(2026, 11, 3, 10, 15))   # the pages' 'Updated'
        with mock.patch.dict(os.environ, env), mock.patch.object(run_inputs, 'complete_export', spy), held, \
                (mock.patch.object(inputs_cpp.Gather, "wait", failing) if fail else contextlib.nullcontext()):
            paths, rec = self.pub.run_once(name or f"{export}{'_fail' if fail else ''}")
        return paths, rec, seen

    def published(self, paths):
        return {p.relative_to(paths.reports).as_posix(): p.read_bytes() for p in sorted(paths.reports.rglob('*'))
                if p.is_file() and 'archive/inputs' not in p.as_posix()}

    def test_lean_publishes_from_cpp(self):
        paths, rec, seen = self.run_mode('lean')
        self.assertEqual(rec['published'], 'cpp', rec)
        self.assertEqual(rec['py_export'], 'lean')
        self.assertEqual(rec['inputs_gather']['published_from'], 'cpp')
        self.assertNotIn('lean_before', seen)           # nothing completed: the C++ folder had everything
        fpaths, frec, _ = self.run_mode('full')
        self.assertTrue(frec['py_export'].startswith('full'), frec['py_export'])
        self.assertEqual(self.published(paths), self.published(fpaths))

    def test_failed_gather_completes_and_publishes_python(self):
        paths, rec, seen = self.run_mode('lean', fail=True)
        self.assertEqual(rec['published'], 'cpp', rec)
        self.assertEqual(rec['inputs_gather']['published_from'], 'python')
        self.assertTrue(seen.get('lean_before'))
        self.assertIn('completed', rec['py_export'])
        fpaths, frec, fseen = self.run_mode('full', fail=True)
        self.assertEqual(frec['inputs_gather']['published_from'], 'python')
        self.assertNotIn('lean_before', fseen)
        self.assertEqual(self.published(paths), self.published(fpaths))

    def test_uncompletable_lean_folder_is_never_published(self):
        with mock.patch.object(inputs_cpp, 'complete_if_lean', side_effect=OSError('disk full')):
            paths, rec, _ = self.run_mode('lean', fail=True, name='broken')
        self.assertEqual(rec['published'], 'python')
        self.assertIn('lean inputs not completed', rec['why'])


if __name__ == '__main__':
    unittest.main()
