# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""DEV's replication test on DataReel 7.5 beta 2, both nodes in Python, on scratch copies of a DEV node (never production's,
never DEV's own folder: the DEV node is file-copied while closed, as the user's manual 5a says):

    python3 -m osa_oodb dev-copy-test NAME [--port 27413] [--keep]

  1. A = a file copy of DEV's node NAME (a primary), B = a new Python copy serving on 127.0.0.1:PORT (DEV's pki)
  2. A drains to B (a full send): the digests equal, B's index check good
  3. takeover(B) (A is "gone"), one object written on B, rejoin(A) as B's copy, B drains to A: digests equal again,
     A's role copy and B's primary at a later epoch
  4. the emergency path in small: A (the old primary, now B's copy) has every object B wrote after the split

Nothing on production is read or written; the scratch folders are removed unless --keep.
"""
from __future__ import annotations

import os
import shutil
import struct
import tempfile
import threading
import time

from . import devnode

DEFAULT_PORT = 27413          # a scratch port (never 2073, the live nodes' port)


def _settings(spec, port, role, schema=''):
    pki = devnode.pki_dir()
    k = lambda f: str(pki / f)  # noqa: E731
    if role == 'primary':
        s = {'copy': '127.0.0.1:%d' % port, 'ca': k('ca.pem'), 'cert': k('primary.pem'), 'key': k('primary.key')}
    else:
        s = {'listen': '127.0.0.1:%d' % port, 'ca': k('ca.pem'), 'cert': k('copy.pem'), 'key': k('copy.key'),
             'allow-cn': 'osa-dev-primary'}
    if spec:
        s['index'] = spec
    if schema:
        s['schema'] = schema
    return s


def _status_file(root):
    out = {}
    try:
        for line in open(os.path.join(root, 'objrepl.status'), encoding='utf-8'):
            k, _, v = line.strip().partition(' ')
            out[k] = v
    except OSError:
        pass
    return out


def _serve(datareel, root, settings):
    c = datareel.Copy(root, settings=settings, quiet=True)
    t = threading.Thread(target=c.serve, daemon=True)
    t.start()
    time.sleep(0.5)
    return c, t


def _spec_of(root):
    from . import node
    return node.index_spec(root)


def run(name: str, port: int = DEFAULT_PORT, keep: bool = False, log=print) -> int:
    import datareel
    src = devnode.dev_root(name)
    if not (src / 'node.jnl').exists() and not (src / 'objrepl.conf').exists():
        log(f'FAIL no DEV node {src}: python3 -m osa_oodb dev-sync {name} first')
        return 1
    work = tempfile.mkdtemp(prefix=f'osa_dev_copy_{name}_', dir=str(devnode.node.osa_devdb.dev_root()))
    a, b = os.path.join(work, 'node_a'), os.path.join(work, 'node_b')
    bad = 0

    def check(what, ok):
        nonlocal bad
        log(('ok   ' if ok else 'FAIL ') + what)
        bad += 0 if ok else 1

    try:
        try:
            # the file copy under the node's lock: a dev-sync writing the node holds it (devnode.node_lock)
            with devnode.node_lock(name, wait=False):
                shutil.copytree(str(src), a)
        except devnode.NodeBusy as e:
            check(f'copy of DEV node {name}: {e}', False)
            return 1
        spec = _spec_of(a)
        dbs = []
        with datareel.Reader(a, spec) as r:
            dbs = [d for d in r.databases() if not d.startswith('_')]
            n_a = {d: len(r.ids(d)) for d in dbs}
        if not dbs:
            check(f'DEV node {name} has databases (none: python3 -m osa_oodb dev-sync {name} first)', False)
            return 1
        log(f'A: {sum(n_a.values())} objects in {", ".join(dbs)}')
        c, t = _serve(datareel, b, _settings(spec, port, 'copy'))
        with datareel.Primary(a, settings=_settings(spec, port, 'primary'), quiet=True) as p:
            for d in dbs:
                p.open_database(d)
            with p.transaction():                     # one commit so the copy has something to apply past the send
                p.put(dbs[0], p.new_id(), struct.pack('<Q', 1))
            check('A drained to B (a full send to a new copy)', p.drain(120) == 0)
        n_b = {d: len(c.ids(d)) for d in dbs}
        c.stop(); t.join(10); c.close()
        check('B holds every object of A (%d)' % sum(n_b.values()), all(n_b[d] >= n_a[d] for d in dbs))
        check('A and B digests equal', datareel.digest(a)[0] == datareel.digest(b)[0])
        for item in [x for x in spec.split(',') if x]:
            ix = item.split(':', 1)[0]
            try:
                consistent, report = datareel.index_check(b, item)      # the full spec item, IX:DB:KIND:OFF:N
                check(f'B index {ix}: {report.strip()}', bool(consistent))
            except Exception as e:                   # noqa: BLE001
                check(f'B index {ix} ({e})', False)
        # the failover and the way back (the emergency path: A takes B's changes as its copy)
        log('takeover B: %s' % (datareel.takeover(b),))
        log('rejoin A:   %s' % (datareel.rejoin(a),))
        c, t = _serve(datareel, a, _settings(spec, port, 'copy'))
        with datareel.Primary(b, settings=_settings(spec, port, 'primary'), quiet=True) as p:
            for d in dbs:
                p.open_database(d)
            with p.transaction():
                oid = p.new_id()
                p.put(dbs[0], oid, struct.pack('<Q', 2))
            ep = p.epoch
            check('B (the new primary) drained to A', p.drain(120) == 0)
        got = c.get(dbs[0], oid)
        c.stop(); t.join(10); c.close()
        check('A has the object B wrote after the split', got is not None and bytes(got) == struct.pack('<Q', 2))
        sa, sb = datareel.status(a), datareel.status(b)
        check(f'roles: A {sa["role"]}, B {sb["role"]} at epoch {ep}', sa['role'] == 'copy' and sb['role'] == 'primary')
        check('A and B digests equal after the rejoin', datareel.digest(a)[0] == datareel.digest(b)[0])
        if not hasattr(datareel, 'swap'):
            log('datareel %s: no incremental rejoin / schema check (beta 3): those steps skipped' % datareel.__version__)
        else:
            # beta 3, the emergency path: BOTH nodes write after a split (DEV detaches A and changes it while B, the
            # primary, keeps writing), then B rejoins as A's copy with only the changed objects sent
            log('takeover A: %s' % (datareel.takeover(a),))
            with datareel.Primary(a, settings=_settings(spec, port, 'primary'), quiet=True) as p:
                for d in dbs:
                    p.open_database(d)
                with p.transaction():
                    xa = p.new_id()
                    p.put(dbs[0], xa, struct.pack('<Q', 3))           # A's emergency change
            with datareel.Primary(b, settings=_settings(spec, port + 1, 'primary'), quiet=True) as p:   # nobody there
                for d in dbs:
                    p.open_database(d)
                with p.transaction():
                    xb = p.new_id()
                    p.put(dbs[0], xb, struct.pack('<Q', 4))           # B kept writing, unacknowledged
            log('rejoin B:   %s' % (datareel.rejoin(b),))
            c, t = _serve(datareel, b, _settings(spec, port, 'copy'))
            with datareel.Primary(a, settings=_settings(spec, port, 'primary'), quiet=True) as p:
                for d in dbs:
                    p.open_database(d)
                check('A (new primary) drained to B after both wrote', p.drain(120) == 0)
            got_a = c.get(dbs[0], xa)
            c.stop(); t.join(10); c.close()
            st = _status_file(a)
            check('B has A\'s emergency change', got_a is not None and bytes(got_a) == struct.pack('<Q', 3))
            check('the rejoin was incremental (%s, %s objects)' % (st.get('last_rejoin', '?'), st.get('last_rejoin_objects', '?')),
                  st.get('last_rejoin', '').startswith('incremental'))
            check('A and B digests equal after both wrote', datareel.digest(a)[0] == datareel.digest(b)[0])
            # beta 3, the schema check: a node of another record layout version is refused, then rebuilt + swapped
            # (the check is on an incremental rejoin: A writes after the split too, so its rejoin is one)
            log('takeover B: %s' % (datareel.takeover(b),))
            with datareel.Primary(a, settings=_settings(spec, port + 1, 'primary'), quiet=True) as p:
                for d in dbs:
                    p.open_database(d)
                with p.transaction():
                    p.put(dbs[0], p.new_id(), struct.pack('<Q', 5))
            log('rejoin A:   %s' % (datareel.rejoin(a),))
            c, t = _serve(datareel, a, _settings(spec, port, 'copy', schema='osa-dev-v2'))
            with datareel.Primary(b, settings=_settings(spec, port, 'primary', schema='osa-dev-v1'), quiet=True) as p:
                for d in dbs:
                    p.open_database(d)
                refused = p.drain(15) != 0
            c.stop(); t.join(10); c.close()
            why = ''
            for root in (a, b):                       # the refusal is in each node's objrepl.alarm
                try:
                    why += open(os.path.join(root, 'objrepl.alarm'), encoding='utf-8').read().strip().splitlines()[-1] + ' '
                except (OSError, IndexError):
                    pass
            log('after the refusal: %s' % (why or 'no alarm text'))
            check('a rejoin across schema versions is refused (A keeps its data)', refused and 'schema' in why.lower())
            new = a + '.rebuild'
            c, t = _serve(datareel, new, _settings(spec, port, 'copy', schema='osa-dev-v1'))
            with datareel.Primary(b, settings=_settings(spec, port, 'primary', schema='osa-dev-v1'), quiet=True) as p:
                for d in dbs:
                    p.open_database(d)
                check('the rebuild took a full send', p.drain(120) == 0)
            c.stop(); t.join(10); c.close()
            log('swap: %s' % (datareel.swap(a, new, spec),))
            check('the rebuilt node is in place and equal to B', datareel.digest(a)[0] == datareel.digest(b)[0])
    finally:
        if keep:
            log(f'kept {work}')
        else:
            shutil.rmtree(work, ignore_errors=True)
    log(f'dev-copy-test {name}: {"PASS" if not bad else "FAIL"} ({bad} failed)')
    return 1 if bad else 0
