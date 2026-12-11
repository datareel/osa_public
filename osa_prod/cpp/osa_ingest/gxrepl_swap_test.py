# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""gxrepl_swap_test.py - test helpers (no production use): gxrepl F7's swap of a newer commit of a database folder,
done by hand as gxrepl's stage_swap does it (11/13/2026), and the long-lived reader probe that reads across it.

  swap_in(day_dir)   the folder's files replaced by new files (a copy: same content, new inodes) carrying a
                     generation 2 higher: the live commit.bin made odd first, the data files renamed in, the new
                     commit.bin last
  probe(): the path of cpp/bin osa_day_reader_probe (or $OSA_DAY_READER_PROBE), None when it is not built
  read_across_a_swap(test, args, day_dir): runs the probe (args after the program), swaps the folder 1 s in,
                     returns the probe's last line
"""
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path


def probe():
    p = os.environ.get('OSA_DAY_READER_PROBE') or str(Path(__file__).resolve().parents[1] / 'bin' / 'osa_day_reader_probe')
    return p if os.path.exists(p) else None


def _gen(path, add=None):
    with open(path, 'r+b') as h:
        h.seek(8)
        g = struct.unpack('<Q', h.read(8))[0]
        if add is not None:
            h.seek(8)
            h.write(struct.pack('<Q', g + add(g)))
            h.flush()
            os.fsync(h.fileno())
    return g


def prepare_swap(day_dir, broken=False):
    """The slow half of a swap, done before the reader is watched: the copy of the day (new files, generation 2
    higher; broken: no valid magic). Returns the stage folder for apply_swap. 11/13/2026: under a loaded box the copy
    alone outlasted the probe's window (107 s run), so the swap landed after the probe had stopped reading."""
    day_dir = str(day_dir)
    stage = day_dir.rstrip('/') + '.swaptest'
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    for n in os.listdir(day_dir):
        if os.path.isfile(os.path.join(day_dir, n)):
            shutil.copy2(os.path.join(day_dir, n), os.path.join(stage, n))
    _gen(os.path.join(stage, 'commit.bin'), lambda g: 2 if g % 2 == 0 else 1)      # the newer commit: even
    if broken:
        with open(os.path.join(stage, 'commit.bin'), 'r+b') as h:
            h.write(b'\0\0\0\0')
    return stage


def apply_swap(day_dir, stage):
    """The swap itself, as stage_swap does it: the live commit.bin made odd first, the data files renamed in, the
    new commit.bin last (milliseconds)."""
    day_dir = str(day_dir)
    _gen(os.path.join(day_dir, 'commit.bin'), lambda g: 1 if g % 2 == 0 else 0)    # the live one: odd first
    for n in sorted(os.listdir(stage)):
        if n != 'commit.bin':
            os.rename(os.path.join(stage, n), os.path.join(day_dir, n))
    os.rename(os.path.join(stage, 'commit.bin'), os.path.join(day_dir, 'commit.bin'))
    os.rmdir(stage)


def swap_in(day_dir, broken=False):
    apply_swap(day_dir, prepare_swap(day_dir, broken))


def read_across_a_swap(test, args, day_dir, secs=15, broken=False):
    # 11/13/2026: the copy first (it can take seconds on a loaded box), then the probe; only the renames happen
    # inside its window, 1 s after it opened, leaving it secs - 1 s to read the swapped day
    stage = prepare_swap(day_dir, broken)
    p = subprocess.Popen([probe(), *args, str(secs)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        test.assertEqual(p.stdout.readline().strip(), 'open')
        time.sleep(1)
        apply_swap(day_dir, stage)
        out, err = p.communicate(timeout=secs + 30)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    test.assertEqual(p.returncode, 0, err)
    return out.strip().splitlines()[-1]


def find_day_dir(root, name='commit.bin'):
    hits = sorted(str(Path(x).parent) for x in Path(root).rglob(name))
    return hits[0] if hits else None
