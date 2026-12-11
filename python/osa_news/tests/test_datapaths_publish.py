# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_news.datapaths (install 2026-11-02n): a finished database is published to db/ atomically - a reader during a
publish sees the whole old copy or the whole new one, never a mix or a part - and readers fall back to the old place
until the migration copied it."""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE  # noqa: F401  (puts the package on sys.path)

from osa_news import datapaths as D  # noqa: E402

FILES = ('learn.gxd', 'by_day.btx', 'by_ticker.btx', 'by_tag.btx', 'commit.bin')


def make_copy(folder: Path, version: int, size: int = 200_000):
    """A database folder whose every file says its version (first line) and is large enough that a copy takes a
    while; a learn.lock and learn.jnl that the publish must leave out."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        (folder / name).write_text(f"v{version}\n" + (chr(65 + version % 26) * size))
    (folder / 'learn.lock').write_text('')
    (folder / 'learn.jnl').write_text('journal')


class PublishDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.dest = self.tmp / 'db' / 'news_learn'

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def read_set(self):
        """One reader pass the way a C++ reader opens a database: the folder once (its fd), then every file in it.
        None when the folder is not there at that moment."""
        try:
            fd = os.open(str(self.dest), os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            return None
        try:
            names = sorted(os.listdir(fd))
            out = {}
            for n in names:
                f = os.open(n, os.O_RDONLY, dir_fd=fd)
                with os.fdopen(f, 'r') as fh:
                    out[n] = fh.read()
            return out
        finally:
            os.close(fd)

    def test_first_publish_leaves_out_lock_and_journal(self):
        src = self.tmp / 'var' / 'osa_learn'
        make_copy(src, 1, 100)
        D.publish_dir(src, self.dest)
        self.assertEqual(sorted(os.listdir(self.dest)), sorted(FILES))
        self.assertEqual([p.name for p in self.dest.parent.iterdir()], ['news_learn'])     # no tmp left over

    def test_reader_sees_old_or_new_never_a_mix(self):
        src = self.tmp / 'var' / 'osa_learn'
        make_copy(src, 1)
        D.publish_dir(src, self.dest)
        stop = threading.Event()
        seen, bad = [], []

        def reader():
            while not stop.is_set():
                got = self.read_set()
                if got is None:
                    bad.append('missing')                  # the exchange never leaves the folder absent
                    continue
                if sorted(got) != sorted(FILES):
                    bad.append(f"files {sorted(got)}")
                    continue
                versions = {text.split('\n', 1)[0] for text in got.values()}
                lengths = {len(text) for text in got.values()}
                if len(versions) != 1 or len(lengths) != 1:
                    bad.append(f"mixed {versions} {lengths}")
                    continue
                seen.append(versions.pop())

        threads = [threading.Thread(target=reader) for _ in range(3)]
        for t in threads:
            t.start()
        try:
            for v in range(2, 12):
                make_copy(src, v)
                D.publish_dir(src, self.dest)
                time.sleep(0.01)
        finally:
            stop.set()
            for t in threads:
                t.join(10)
        self.assertEqual(bad, [])
        self.assertIn('v11', seen + [self.read_set()['commit.bin'].split('\n', 1)[0]])
        self.assertGreater(len(set(seen)), 1)              # the readers really ran across publishes
        self.assert_only_dest_and_retired()

    def test_fallback_without_exchange_never_shows_a_part(self):
        """Without renameat2 (two renames) the folder is briefly absent - the readers' fallback then reads the var
        copy - but never partial."""
        src = self.tmp / 'var' / 'osa_learn'
        make_copy(src, 1, 1000)
        D.publish_dir(src, self.dest)
        real = D._exchange
        D._exchange = lambda a, b: False
        try:
            make_copy(src, 2, 1000)
            D.publish_dir(src, self.dest)
        finally:
            D._exchange = real
        got = self.read_set()
        self.assertEqual({t.split('\n', 1)[0] for t in got.values()}, {'v2'})
        self.assert_only_dest_and_retired()

    def assert_only_dest_and_retired(self):
        """Left beside dest: only retired old copies (.news_learn.tmp-old-<ns>, kept OLD_GRACE_SEC for readers
        that opened them; the mirror's *.tmp* exclude skips them), never a half-made .tmp-<pid>."""
        names = [p.name for p in self.dest.parent.iterdir()]
        self.assertIn('news_learn', names)
        self.assertEqual([n for n in names if n != 'news_learn' and not n.startswith('.news_learn.tmp-old-')], [])

    def test_retired_copies_are_removed_after_the_grace_time(self):
        src = self.tmp / 'var' / 'osa_learn'
        make_copy(src, 1, 10)
        D.publish_dir(src, self.dest)
        D.publish_dir(src, self.dest)
        old = [p for p in self.dest.parent.iterdir() if p.name.startswith('.news_learn.tmp-old-')]
        self.assertEqual(len(old), 1)
        stale = self.dest.parent / f".news_learn.tmp-old-{time.time_ns() - (D.OLD_GRACE_SEC + 5) * 10 ** 9}"
        old[0].rename(stale)
        D.publish_dir(src, self.dest)
        left = sorted(p.name for p in self.dest.parent.iterdir())
        self.assertNotIn(stale.name, left)
        self.assertEqual(len(left), 2)                     # dest + the copy this publish retired


class PublishFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_reader_sees_whole_files(self):
        src, dest = self.tmp / 'var' / 'scorecard.json', self.tmp / 'db' / 'journal' / 'scorecard.json'
        src.parent.mkdir(parents=True)
        src.write_text('v0\n' + 'x' * 500_000)
        D.publish_file(src, dest)
        stop = threading.Event()
        bad, seen = [], set()

        def reader():
            while not stop.is_set():
                text = dest.read_text()
                v, _, body = text.partition('\n')
                if len(body) != 500_000 + int(v[1:]):
                    bad.append((v, len(body)))
                seen.add(v)

        t = threading.Thread(target=reader)
        t.start()
        try:
            for v in range(1, 15):
                src.write_text(f'v{v}\n' + 'x' * (500_000 + v))
                D.publish_file(src, dest)
        finally:
            stop.set()
            t.join(10)
        self.assertEqual(bad, [])
        self.assertGreater(len(seen), 1)
        self.assertEqual(sorted(p.name for p in dest.parent.iterdir()), ['scorecard.json'])
        self.assertEqual(int(dest.stat().st_mtime), int(src.stat().st_mtime))   # copy2: the mtime kept

    def test_write_text_atomic(self):
        dest = self.tmp / 'db' / 'x.json'
        D.write_text_atomic(dest, '{"a": 1}')
        self.assertEqual(dest.read_text(), '{"a": 1}')
        self.assertEqual([p.name for p in dest.parent.iterdir()], ['x.json'])


class Fallback(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {k: os.environ.pop(k) for k in ('OSAdb', 'OSAvar', 'OSAproc', 'OSA_DATA', 'OSAdata')
                    if k in os.environ}

    def tearDown(self):
        os.environ.update(self.env)
        shutil.rmtree(self.tmp)

    def test_pick(self):
        new, old = self.tmp / 'db' / 'news_learn', self.tmp / 'var' / 'osa_learn'
        self.assertEqual(D.pick(new, old), new)            # neither: a fresh install writes the new one
        old.mkdir(parents=True)
        self.assertEqual(D.pick(new, old), old)            # before the migration: the old one
        new.mkdir(parents=True)
        self.assertEqual(D.pick(new, old), new)            # copied: the new one

    def test_db_dir_and_roots(self):
        data = self.tmp / 'data'
        old = data / 'var' / 'osa_learn'
        old.mkdir(parents=True)
        self.assertEqual(D.db_dir('news_learn', old, data), old)
        (data / 'db' / 'news_learn').mkdir(parents=True)
        self.assertEqual(D.db_dir('news_learn', old, data), data / 'db' / 'news_learn')
        os.environ['OSA_DATA'] = str(data)
        self.assertEqual(D.db_root(), data / 'db')
        os.environ['OSAdb'] = str(self.tmp / 'elsewhere')
        self.assertEqual(D.db_root(), self.tmp / 'elsewhere')
        self.assertEqual(D.db_root(data), data / 'db')      # an explicit data root wins over $OSAdb
        self.assertEqual(D.var_root(data), data / 'var')


if __name__ == '__main__':
    unittest.main()
