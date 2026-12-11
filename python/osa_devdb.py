# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_devdb: development reads production's databases READ ONLY (design rule 2026-11-18: "DEV read only to on PROD databases
unless we want a standalone database for testing", "DEV will never be replicated", and "The only exception is the
database part since DEV might need to add or remove parts for development and testing").

The rule is in the main data root's flags, $OSA_CORE_MAIN_DATA or $OSAdata (~/osa_data), in flags/dev_databases:

    readonly                 the default: osa_public reads production's databases (db/<NAME>) and never writes them
    standalone NAME          osa_public gets its own copy of db/NAME in its own data root, $OSA_DEV_DATA
                             (~/osa_public_data/db/NAME). It may add or remove parts of that copy freely. The copy is
                             never replicated, and production never reads it.

Lines that start with # are comments. A missing file means readonly.

    python3 osa_devdb.py status                 the policy, and each database: production (read only) or standalone
    python3 osa_devdb.py init NAME [--force]    make (or remake) the standalone copy of db/NAME from production's
                                                (production's copy is only read)

In the code:
    osa_devdb.db_dir('news', default)    where the database is for this process: the standalone copy when NAME is
                                         standalone, else the default (production's path, read only)
    osa_devdb.check_write(path)          raises ReadOnlyDatabase when osa_public would write into production's db/
                                         (call it before every write into a database)
    osa_devdb.dev_core_root(root, main)  a core's DEV root: $OSA_DEV_DATA/cores/<name> for a dev core (a hold core:
                                         $OSA_DEV_DATA/cores/hold/<model>/<name>), $OSA_DEV_DATA for the main root, the
                                         root itself when it is already under $OSA_DEV_DATA
    osa_devdb.check_dev_write(path)      raises DevWriteRefused for a path outside $OSA_DEV_DATA (the DEV AI cores and
                                         the twins of their inputs call it before every write: never production's
                                         data root, never OOA's folders)

The AI cores (12/04/2026): every DEV core lives under $OSA_DEV_DATA, never in production's cores/ folder: the SIP cores'
registry and roots in $OSA_DEV_DATA/cores (cores/registry.py), the hold cores in $OSA_DEV_DATA/cores/hold/<model>,
the agent files of the production core in $OSA_DEV_DATA/agent. They read production's data where they did before.

Only the repo named osa_public is held to the database rule ($OSA_DATA_UPDATER overrides the name, as in
automate/osa_data_flags.sh). The dev cores' own roots (cores/<name>/db) are theirs, so they are not held to it.

NOTICE: Any program included in this distribution is only for data analysis. It is not financial advice.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

DEV_REPO = 'osa_public'


class ReadOnlyDatabase(PermissionError):
    """A write into production's databases from the development repo."""


class DevWriteRefused(PermissionError):
    """A DEV-only writer asked to write outside the DEV data root ($OSA_DEV_DATA)."""


def repo_name() -> str:
    if os.environ.get('OSA_DATA_UPDATER'):
        return os.environ['OSA_DATA_UPDATER']
    name = Path(__file__).resolve().parent.parent.name
    for known in ('osa_prod', 'osa_public', 'open_stock'):
        if name.startswith(known):
            return known
    return name


def is_dev() -> bool:
    return repo_name() == DEV_REPO


def main_root(env=None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get('OSA_CORE_MAIN_DATA') or env.get('OSAdata') or env.get('OSA_DATA')
                or '~/osa_data').expanduser()


def flags_dir() -> Path:
    return Path(os.environ.get('OSA_FLAGS_DIR') or main_root() / 'flags').expanduser()


def dev_root(env=None) -> Path:
    """DEV's data root: $OSA_DEV_DATA (from env, else this process's environment), else ~/osa_public_data."""
    value = (env or {}).get('OSA_DEV_DATA') or os.environ.get('OSA_DEV_DATA') or '~/osa_public_data'
    return Path(value).expanduser()


def dev_core_root(root, main=None, env=None) -> Path:
    """The DEV root of a core (12/04/2026, the DEV twins of the AI cores' options / today list / inputs, and every DEV
    AI core): the core's own switches (etc/*.on, etc/*.json) and every file it writes live here, never in production's
    data root.
      a root already under $OSA_DEV_DATA       the root itself (a DEV core's root since 12/04)
      the main root (main)                     $OSA_DEV_DATA (DEV's own main root)
      .../cores/<...> (in a 'cores' folder)    $OSA_DEV_DATA/cores/<...>: a SIP core cores/<name>, a hold core
                                               cores/hold/<model>/<name>
      anything else (production's main root)   $OSA_DEV_DATA"""
    root = Path(root).expanduser()
    dev = dev_root(env)
    if _inside(root, dev):
        return root
    if main is not None:
        m = os.path.realpath(Path(main).expanduser())
        if os.path.realpath(root) == m:
            return dev
        if _inside(root, Path(m)):
            rel = Path(os.path.realpath(root)).relative_to(m)
            if rel.parts and rel.parts[0] == 'cores':
                return dev.joinpath(*rel.parts)
    parts = root.parts
    if 'cores' in parts[:-1]:
        i = len(parts) - 1 - parts[::-1].index('cores')
        return dev.joinpath(*parts[i:])
    return dev


def engine_dir(var=None, env=None) -> Path:
    """DEV's core engine folder (automate/osa_core_engine.sh, 12/04/2026): its cores.txt, engine.off, run/*.pid,
    sip_engine_mode and the evaluators' <core>/ (params.json, rows.jsonl, status.json, heartbeat, engine.lock).
      $OSA_CORE_ENGINE_DIR                     when set (the engine script exports its own)
      var/osa_core_engine                      when var is already under $OSA_DEV_DATA (a dev core's root)
      $OSA_DEV_DATA/var/osa_core_engine        else: production's var (the main root's) is only read: its bar store"""
    e = env if env is not None else os.environ
    if e.get('OSA_CORE_ENGINE_DIR'):
        return Path(e['OSA_CORE_ENGINE_DIR']).expanduser()
    dev = dev_root(env)
    if var and _inside(Path(var).expanduser(), dev):
        return Path(var).expanduser() / 'osa_core_engine'
    return dev / 'var' / 'osa_core_engine'


def check_dev_write(path, env=None) -> Path:
    """The path, when it is inside the DEV data root; else DevWriteRefused (production's data, OOA's feed, ...)."""
    p = Path(path).expanduser()
    if not _inside(p, dev_root(env)):
        raise DevWriteRefused(f"{p}: a DEV twin writes only under {dev_root(env)} ($OSA_DEV_DATA)")
    return p


def policy() -> tuple[str, set]:
    """('readonly', {standalone names}) from flags/dev_databases (no file: readonly, none)."""
    standalone = set()
    try:
        lines = (flags_dir() / 'dev_databases').read_text(encoding='utf-8').splitlines()
    except OSError:
        lines = []
    for line in lines:
        words = line.split('#', 1)[0].split()
        if len(words) >= 2 and words[0] == 'standalone':
            standalone.update(w.strip(',') for w in words[1:] if w.strip(','))
    return 'readonly', standalone


def is_standalone(name: str) -> bool:
    return is_dev() and name in policy()[1]


def db_dir(name: str, default) -> Path:
    """The folder of database NAME for this process: the dev copy when NAME is standalone, else the default."""
    if is_standalone(name):
        return dev_root() / 'db' / name
    return Path(default)


def _inside(path: Path, root: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(root))
        return True
    except ValueError:
        return False


def check_write(path) -> None:
    """Refuse a write into production's databases (main root db/) from osa_public."""
    if not is_dev():
        return
    p = Path(path).expanduser()
    if _inside(p, main_root() / 'db'):
        raise ReadOnlyDatabase(f"{p}: osa_public reads production's databases read only "
                               f"({flags_dir() / 'dev_databases'}: add 'standalone NAME' for a test copy)")


def init(name: str, force: bool = False) -> Path:
    """Copy production's db/NAME into the dev root (production's copy is only read)."""
    if '/' in name or name in ('', '.', '..'):
        raise ValueError(f'bad database name {name!r}')
    src, dest = main_root() / 'db' / name, dev_root() / 'db' / name
    if not src.is_dir():
        raise FileNotFoundError(f'no production database {src}')
    if dest.exists():
        if not force:
            raise FileExistsError(f'{dest} exists (--force remakes it)')
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest, symlinks=True)
    return dest


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ('status', 'init'):
        print(__doc__.split('In the code:')[0].strip())
        return 64
    if argv[0] == 'status':
        mode, standalone = policy()
        print(f'repo {repo_name()} ({"held to the dev rule" if is_dev() else "not dev"}), '
              f'policy {mode}, flags {flags_dir() / "dev_databases"}')
        db = main_root() / 'db'
        names = sorted(set(p.name for p in db.iterdir() if p.is_dir()) | standalone) if db.is_dir() else sorted(standalone)
        for n in names:
            where = f'standalone {dev_root() / "db" / n}' if n in standalone else f'production {db / n} (read only)'
            print(f'  {n:14s} {where}')
        return 0
    if len(argv) < 2:
        print('usage: osa_devdb.py init NAME [--force]', file=sys.stderr)
        return 64
    try:
        print(f'standalone copy: {init(argv[1], "--force" in argv[2:])}')
    except (OSError, ValueError) as e:
        print(f'ERROR - {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
