# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""DEV's own object databases (the owner, 11/20/2026: "DEV will be maintaining it's own DB as needed", "yes DEV can be a
primary DB"): one DataReel 7.5 beta 2 gxObjRepl PRIMARY per database, written from Python, in DEV's own data root.

    python3 -m osa_oodb dev-sync NAME [--days N | --day DAY]   copy production's objects of those days into DEV's node
    python3 -m osa_oodb dev-status [NAME ...]                   each DEV node: role, epoch, seq, databases, objects

How a DEV node is filled ("a pull"): production's node is only READ (osa_oodb.node, small datareel.Reader calls), and
the same objects, with the same ids and bytes, are put into DEV's own primary in transactions of BATCH objects. Nothing
on production changes: no copy is added to production's node, no setting, no file. DEV's node then is DEV's to change:
experiments add, change or remove objects with datareel.Primary, and nothing ever goes back to production.

    where       $OSA_DEV_DATA (~/osa_public_data)/db/objrepl/NAME, refused inside production's db/ (osa_devdb)
    databases   the same classes as production's (objects, story_market, records, days, cones, ...), the same index
                spec (production's hub names without the NAME_ / NAME- prefixes), so osa_oodb reads a DEV node and a
                production node the same way (open_db(NAME, root=dev_root(NAME)))
    which days  the day-indexed classes: the days asked for (default the last 5 days production holds); the small
                classes (days marks, the learning / forecast day objects): all of them
    again       a sync puts every object of the days again (an unchanged object is the same bytes); objects DEV
                removed or changed in those days are overwritten from production: sync only the days you want fresh
    TLS         a gxObjRepl primary needs certificates even with no copy; DEV's own come from DataReel's
                objrepl_certs.sh in $OSA_DEV_DATA/pki (made once by `dev-certs`, keys mode 600, never in git), and the
                node's copy is 127.0.0.1:1 (nobody), so pump() never reaches anything

Needs datareel 7.5 or later (Primary, new in 7.5 beta 2; 7.5.2 is current). NOTICE: data analysis only, not financial advice.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import glob
import os
import subprocess
from pathlib import Path

from . import layouts, node

BATCH = 2000
DEFAULT_DAYS = 5
SMALL = ('days', 'cones')               # classes copied whole (cones are by day too, but small: whole is simpler)


def dev_root(name: str) -> Path:
    return node.osa_devdb.dev_root() / 'db' / 'objrepl' / name


def production_root(name: str) -> Path | None:
    """Where production's NAME is read from by dev-sync: None = node.open_db's own choice (the hub). For a name listed
    standalone in flags/dev_databases node.objrepl_root(name) IS dev_root(name) (review dev.md 7), so production is
    named explicitly: the main root's hub when it holds NAME's databases, else the main root's db/objrepl/NAME."""
    if not node.osa_devdb.is_standalone(name):
        return None
    main = node.osa_devdb.main_root() / 'db' / 'objrepl'
    hub = main / 'hub'
    if (hub / 'objrepl.conf').exists() and glob.glob(os.path.join(str(hub), name + '-*.gxd')):
        return hub
    return main / name


class NodeBusy(RuntimeError):
    """Another dev-sync or dev-copy-test holds DEV's node NAME."""


@contextlib.contextmanager
def node_lock(name: str, wait: bool = True):
    """The lock of DEV's node NAME ($OSA_DEV_DATA/db/objrepl/.NAME.lock): dev-sync writes the node under it, and
    dev-copy-test file-copies the node under it, so a copy never sees a node half written (review dev.md 8).
    wait=False raises NodeBusy when it is held."""
    path = dev_root(name).parent / '.{}.lock'.format(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR | getattr(os, 'O_CLOEXEC', 0), 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise NodeBusy(f'DEV node {name} is in use (a dev-sync is writing it): try again when it is done')
        yield
    finally:
        os.close(fd)


def pki_dir() -> Path:
    return node.osa_devdb.dev_root() / 'pki'


def dev_certs(datareel_repo: str | None = None, apply: bool = False) -> int:
    """DEV's certificates (DataReel utils/objrepl/objrepl_certs.sh, dry run unless apply)."""
    repo = Path(datareel_repo or os.environ.get('DATAREEL_DIR') or '~/git/datareel').expanduser()
    script = repo / 'utils' / 'objrepl' / 'objrepl_certs.sh'
    if not script.exists():
        raise FileNotFoundError(f'{script}: DataReel 7.5 utils/objrepl/objrepl_certs.sh is needed for DEV certificates')
    pki = pki_dir()
    pki.parent.mkdir(parents=True, exist_ok=True)
    argv = ['bash', str(script), str(pki), '--copy-host', '127.0.0.1', '--copy-cn', 'osa-dev-copy',
            '--primary-cn', 'osa-dev-primary', '--ca-cn', 'osa-dev-ca'] + (['--apply'] if apply else [])
    return subprocess.run(argv).returncode


def _settings(spec: str) -> dict:
    pki = pki_dir()
    for f in ('ca.pem', 'primary.pem', 'primary.key'):
        if not (pki / f).exists():
            raise FileNotFoundError(f'{pki / f}: no DEV certificates (python3 -m osa_oodb dev-certs --apply makes them)')
    out = {'copy': '127.0.0.1:1', 'ca': str(pki / 'ca.pem'), 'cert': str(pki / 'primary.pem'),
           'key': str(pki / 'primary.key')}
    if spec:
        out['index'] = spec
    return out


def dev_spec(prod: node.Db) -> str:
    """Production's index spec with the hub's prefixes taken off (IX:DB:KIND -> the per-database names)."""
    if not prod.spec:
        return ''
    out = []
    for item in prod.spec.split(','):
        ix, db, kind = item.split(':', 2)
        if prod.hub:
            ix = ix[len(prod.name) + 1:] if ix.startswith(prod.name + '_') else ix
            db = db[len(prod.name) + 1:] if db.startswith(prod.name + '-') else db
        out.append(f'{ix}:{db}:{kind}')
    return ','.join(out)


def _days_wanted(prod: node.Db, days: int | None, day: str | None) -> list:
    if day:
        return [day]
    have = set()
    if 'days' in prod.databases():
        for oid in prod.small_ids('days'):
            if 19000101 <= oid <= 29991231:
                have.add(layouts.day_text(oid))
            else:                                   # a mark whose id is not a day (realtime / patterns): its bytes say
                b = prod.get('days', oid)
                try:
                    m = layouts.decode_day_mark(b) if b is not None else None
                except layouts.LayoutError:
                    m = None
                if m is not None and m.day:
                    have.add(m.day)
    if not have:                                    # no marks: the last n calendar days
        today = datetime.date.today()
        have = {(today - datetime.timedelta(days=i)).isoformat() for i in range(days or DEFAULT_DAYS)}
    return sorted(have)[-(days or DEFAULT_DAYS):]


def sync(name: str, days: int | None = None, day: str | None = None, log=print) -> dict:
    """Copy production's objects of the days (and every small class) into DEV's node NAME. Returns counts."""
    import datareel
    root = dev_root(name)
    node.osa_devdb.check_write(root)                 # never production's db/ (osa_devdb raises ReadOnlyDatabase)
    prod_root = production_root(name)
    if prod_root is not None and os.path.realpath(str(prod_root)) == os.path.realpath(str(root)):
        raise ValueError(f'dev-sync {name}: production and DEV are the same node {root}: nothing to copy')
    counts = {}
    with node_lock(name), node.open_db(name, root=prod_root) as prod:
        spec = dev_spec(prod)
        classes = prod.databases()
        wanted = _days_wanted(prod, days, day)
        root.mkdir(parents=True, exist_ok=True)
        with datareel.Primary(str(root), settings=_settings(spec), quiet=True) as p:
            for cls in classes:
                p.open_database(cls)
            for cls in classes:
                if cls in SMALL or (prod._db(cls), 'B') not in prod._ix:
                    if cls not in SMALL:
                        log(f'{name}/{cls}: no day index, skipped (only day-indexed and small classes are synced)')
                        continue
                    ids = list(prod.small_ids(cls))
                else:
                    ids = []
                    for d in wanted:
                        ids += prod.day_ids(cls, d)
                n = 0
                for i in range(0, len(ids), BATCH):
                    with p.transaction():
                        for oid in ids[i:i + BATCH]:
                            b = prod.get(cls, oid)
                            if b is not None:            # removed in production between the index read and get()
                                p.put(cls, oid, bytes(b))
                                n += 1
                counts[cls] = n
                log(f'{name}/{cls}: {n} objects')
            counts['_seq'] = p.last_seq
    counts['_days'] = wanted
    return counts


def status(names) -> list:
    """[(name, root, status line or why not)]"""
    import datareel
    out = []
    for name in names:
        root = dev_root(name)
        if not (root / 'objrepl.conf').exists() and not (root / 'node.jnl').exists():
            out.append((name, str(root), 'none'))
            continue
        try:
            out.append((name, str(root), str(datareel.status(str(root)))))
        except Exception as e:                       # noqa: BLE001 - one node that cannot be read does not hide the rest
            out.append((name, str(root), f'ERROR {e}'))
    return out
