# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Where OSA keeps each kind of file under $OSA_DATA (personal, 2026-11-02: "var is a processing dir", "proc is for
process states", "db should be under a db directory"):

    db/     finished databases and permanent stores: backed up and mirrored by DRCM (osa_sync_list.sh)
              db/news/{store,by_symbol,archive,tox_flags,sec}   the news database (written in place, append only)
              db/news_learn_ingest/ the news learning OODB, published from var/osa_learn (11/20: its own folder; db/news_learn
                                    keeps osa_news_learn_db oodb/ + export/, its old learn files are read until then)
              db/realtime/<day>/    closed days of the realtime OODB, published from var/osa_monitor/realtime
              db/patterns/          the pattern OODB, published from <var>/osa_patterns
              db/journal/           the cockpit scorer's history (scorecard.json, refusals/, missed/)
              db/monitor/human_actions.jsonl   the monitors' human override records
              db/regression/<model>/{human.json,frozen.json}   the owner's regression overrides
              db/settings/{changes.jsonl,backups/}             the settings GUI's change history
    var/    processing space and caches (not backed up): builders work here and PUBLISH to db/
              var/osa_sip/cache, var/osa_sip/night, var/osa_sip/finviz_gainers, var/osa_fam/fundamentals,
              var/stock_market_data, var/internal, var/osa_tam, var/osa_pattern_studies
    proc/   process state only: pids, status, heartbeats, locks, run state, the admin status reports
    logs/   logs

Migration (install 2026-11-02n, ~/golive_phase2/install_20261102n/migrate_paths.py): until a new path exists,
every reader and writer falls back to the old one (pick()), so nothing changes before the copy runs. The choice is
made at the root of each moved tree, never per file, so a writer and its readers always agree.

Publishing a finished database (publish_dir / publish_file): the files are copied to a hidden
<dest>.tmp-<pid> sibling, each fsynced, then the folder is swapped in with one rename (renameat2
RENAME_EXCHANGE when the destination exists, so there is never a moment without it); a reader sees the old or the
new copy, never part of one. The DRCM mirror's "*.tmp*" exclude keeps the half-made copy off the other node.
The old copy is kept as <dest>.tmp-old-<time> until a later publish (at least OLD_GRACE_SEC): a reader that opened
the old folder just before the swap still finds every file in it.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import shutil
import time
from pathlib import Path

__all__ = ['data_root', 'db_root', 'var_root', 'proc_root', 'pick', 'db_dir', 'var_dir', 'publish_dir',
           'publish_file', 'news_db_root']


def data_root(data=None) -> Path:
    if data:
        return Path(data).expanduser()
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or Path.home() / 'osa_data').expanduser()


def db_root(data=None) -> Path:
    """$OSAdb, else <data>/db (an explicit data root wins over $OSAdb)."""
    if data is None and os.environ.get('OSAdb'):
        return Path(os.environ['OSAdb']).expanduser()
    return data_root(data) / 'db'


def var_root(data=None) -> Path:
    if data is None and os.environ.get('OSAvar'):
        return Path(os.environ['OSAvar']).expanduser()
    return data_root(data) / 'var'


def proc_root(data=None) -> Path:
    if data is None and os.environ.get('OSAproc'):
        return Path(os.environ['OSAproc']).expanduser()
    return data_root(data) / 'proc'


def pick(new, old) -> Path:
    """The new path when it exists, else the old one when that exists, else the new one (a fresh install)."""
    new, old = Path(new), Path(old)
    if new.exists():
        return new
    if old.exists():
        return old
    return new


def db_dir(name: str, old, data=None) -> Path:
    """db/<name>, falling back to its old place until the migration copied it."""
    return pick(db_root(data) / name, old)


def var_dir(name: str, old, data=None) -> Path:
    """var/<name> for something that moved out of proc/, falling back to its old place."""
    return pick(var_root(data) / name, old)


def news_db_root(news_data=None) -> Path:
    """db/news of the news data root (osa_news.paths.data_dir(): a dev core reads the main node's news)."""
    return db_root(news_data) / 'news'


# ---- atomic publish ----

_RENAME_EXCHANGE = 2
_AT_FDCWD = -100


def _exchange(a: str, b: str) -> bool:
    """renameat2(a, b, RENAME_EXCHANGE): swap two existing paths in one step. False when not supported."""
    try:
        libc = ctypes.CDLL(ctypes.util.find_library('c') or 'libc.so.6', use_errno=True)
        fn = libc.renameat2
    except (OSError, AttributeError):
        return False
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    return fn(_AT_FDCWD, os.fsencode(a), _AT_FDCWD, os.fsencode(b), _RENAME_EXCHANGE) == 0


def _fsync_path(path: Path, directory: bool = False):
    fd = os.open(str(path), os.O_RDONLY | (os.O_DIRECTORY if directory else 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy_tree(src: Path, dst: Path, skip):
    dst.mkdir(parents=True, exist_ok=True)
    for entry in sorted(src.iterdir()):
        if skip(entry.name):
            continue
        target = dst / entry.name
        if entry.is_dir() and not entry.is_symlink():
            _copy_tree(entry, target, skip)
        elif entry.is_file():
            shutil.copy2(str(entry), str(target))
            _fsync_path(target)
    _fsync_path(dst, directory=True)


def _default_skip(name: str) -> bool:
    return name.endswith(('.lock', '.jnl')) or '.tmp' in name


OLD_GRACE_SEC = 120


def _retire(old: Path, dest: Path):
    """Keep the swapped-out copy for readers that opened it: renamed <dest>.tmp-old-<ns>; earlier ones past the
    grace time are removed."""
    stamp = time.time_ns()
    os.rename(str(old), str(dest.parent / f".{dest.name}.tmp-old-{stamp}"))
    for p in dest.parent.glob(f".{dest.name}.tmp-old-*"):
        try:
            if time.time() - int(p.name.rsplit('-', 1)[1]) / 1e9 > OLD_GRACE_SEC:
                shutil.rmtree(str(p), ignore_errors=True)
        except ValueError:
            pass


def publish_dir(src, dest, skip=None) -> Path:
    """Publish the finished folder src as dest, atomically (see the module doc). Files named *.lock, *.jnl or
    *.tmp* are left out (a closed database's journal is empty; a lock is per process). Returns dest."""
    src, dest = Path(src), Path(dest)
    if not src.is_dir():
        raise FileNotFoundError(f"nothing to publish: {src}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(str(tmp))
    _copy_tree(src, tmp, skip or _default_skip)
    if dest.exists():
        if _exchange(str(tmp), str(dest)):
            _retire(tmp, dest)                                  # tmp now holds the old copy
        else:                                                   # no renameat2: two renames (dest briefly absent,
            old = dest.parent / f".{dest.name}.tmp-swap-{os.getpid()}"   # readers fall back to the var copy)
            os.rename(str(dest), str(old))
            os.rename(str(tmp), str(dest))
            _retire(old, dest)
    else:
        os.rename(str(tmp), str(dest))
    _fsync_path(dest.parent, directory=True)
    return dest


def publish_file(src, dest) -> Path:
    """Publish one finished file: a copy to <dest>.tmp-<pid>, fsync, os.replace. Returns dest."""
    src, dest = Path(src), Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp-{os.getpid()}"
    shutil.copy2(str(src), str(tmp))
    _fsync_path(tmp)
    os.replace(str(tmp), str(dest))
    _fsync_path(dest.parent, directory=True)
    return dest


def write_text_atomic(dest, text: str) -> Path:
    """Write a whole file into db/ (or anywhere) the same way: tmp, fsync, os.replace."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp-{os.getpid()}"
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(str(tmp), str(dest))
    return dest
