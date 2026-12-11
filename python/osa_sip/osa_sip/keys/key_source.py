# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

"""Where OSA's keys and broker session tokens come from (the twin of osa_prod cpp/osa_keys/key_source), in order:

    1. the environment (a secrets loader the node runs, or a person's `read -rs`);
    2. OSA's encrypted key store (keystore.py), opened once a process and unlocked by OSA_KEYS_DB_PASSWORD (the
       store's password from the encrypted secrets database, automate/osa_keys.sh osa-keys: read once, then removed
       from the environment), OSA_KEYS_KEY_FILE, OSA_KEYS_RSA=1
       (OSA_KEYS_RSA_PASSPHRASE_FILE), OSA_KEYS_SMARTCARD=1 (the PIN at a terminal), else the saved KMS / vault /
       command settings, else the password asked at a terminal. No password file: OSA_KEYS_PASSWORD_FILE (and
       `osa_keystore --password-file`) are refused with a message; OSA keeps no password in a plain file.

Broker session tokens (Webull's 2FA token, the OAuth tokens) live in the same store: session_token_get / _put,
records webull/<mode>/token and <api>/<mode>/oauth, field notes. A library that needs one as a file (the Webull SDK)
gets it only under runtime_dir() (/dev/shm/osa-<uid>, mode 700, the file 600), only while it runs, wiped after.

Never a plain text key file; never a live trading key (is_live_key_name). Records: APCA_API_KEY_ID /
APCA_API_SECRET_KEY = alpaca username / password; any other NAME = NAME in lower case without _API_KEY / _KEY /
_TOKEN (ANTHROPIC_API_KEY -> anthropic), its password field.
"""
import getpass
import os
import sys
import threading

from . import unlock
from .keystore import Auth, KeyStore, valid_name

_LIVE_WORDS = ('LIVE', 'TRADE', 'TRADING', 'SCHWAB', 'TRADESTATION', 'WEBULL', 'BROKER')

_lock = threading.Lock()
_state = {'tried': False, 'prompt': False, 'error': '', 'ks': None, 'values': {}}


def is_live_key_name(env_name):
    """True when an environment variable name marks a live or trading account's key: secret() never returns one."""
    u = (env_name or '').upper()
    return any(w in u for w in _LIVE_WORDS)


def default_keys_db():
    return os.environ.get('OSA_KEYS_DB') or os.path.join(os.path.expanduser('~'), '.config', 'osa', 'keys', 'osa_keys.ehd')


def record_for(env_name):
    """(record, field) or None"""
    if env_name == 'APCA_API_KEY_ID':
        return 'alpaca', 'username'
    if env_name == 'APCA_API_SECRET_KEY':
        return 'alpaca', 'password'
    r = env_name.lower()
    for end in ('_api_key', '_key', '_token'):
        if len(r) > len(end) and r.endswith(end):
            r = r[:-len(end)]
            break
    return (r, 'password') if valid_name(r) else None


def _ask(prompt):
    if not _state['prompt'] or not sys.stdin.isatty():
        return ''
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        return ''


def _open():
    s = _state
    if s['tried']:
        return s['ks'] is not None
    s['tried'] = True
    db = default_keys_db()
    if not os.path.exists(db):
        s['error'] = 'no keys database at %s (make one with: osa_keystore init)' % db
        return False
    folder = os.path.dirname(db)
    auth = Auth()
    e = os.environ
    if e.get('OSA_KEYS_PASSWORD_FILE'):   # no password file: refused, never read
        s['error'] = ('OSA_KEYS_PASSWORD_FILE is not supported: no password file (OSA keeps no password in a plain file; '
                      'use OSA_KEYS_DB_PASSWORD from the encrypted secrets store, a KMS / vault / command unlock, '
                      'a key file, RSA or a smart card)')
        return False
    dbpw = e.pop('OSA_KEYS_DB_PASSWORD', '').rstrip('\r\n')
    if dbpw:
        auth.password = dbpw
    elif e.get('OSA_KEYS_KEY_FILE'):
        auth.method, auth.file = 'key_file', e['OSA_KEYS_KEY_FILE']
    elif e.get('OSA_KEYS_RSA') == '1':
        auth.method, auth.rsa_passphrase_file = 'rsa', e.get('OSA_KEYS_RSA_PASSPHRASE_FILE', '')
    elif e.get('OSA_KEYS_SMARTCARD') == '1':
        pin = _ask('smart card PIN: ')
        if not pin:
            s['error'] = 'OSA_KEYS_SMARTCARD=1 needs a person at a terminal for the PIN'
            return False
        auth = Auth(method='smartcard', smartcard_slot=e.get('OSA_KEYS_SMARTCARD_SLOT', ''),
                    smartcard_cert_id=e.get('OSA_KEYS_SMARTCARD_CERT_ID', ''),
                    smartcard_provider=e.get('OSA_KEYS_SMARTCARD_PROVIDER', ''), password=pin)
    else:
        c, err = unlock.load(folder)
        if c:
            pw, err = unlock.fetch(c, folder)
            if not pw:
                s['error'] = c['provider'] + ' unlock: ' + err
                return False
            auth.password = pw
        elif err:
            s['error'] = err
            return False
        else:
            pw = _ask('OSA keys database password: ')
            if not pw:
                s['error'] = ('the keys database %s is locked: no unlock method (OSA_KEYS_DB_PASSWORD from '
                              '`osa_keys.sh osa-keys`, OSA_KEYS_KEY_FILE, OSA_KEYS_RSA=1, '
                              '`osa_keystore kms setup`, or a person at a terminal)' % db)
                return False
            auth.password = pw
    ks = KeyStore(db, auth)
    if not ks.tool_found():
        s['error'] = 'epdb_auth_tool not found (%s): install EPDB' % ks.tool
        return False
    s['ks'] = ks
    return True


def secret(env_name):
    """(key, why): in memory only; why never holds a value."""
    if not env_name:
        return '', 'no key variable named'
    if is_live_key_name(env_name):
        return '', env_name + ' names a live trading key: secret() never returns one (only the broker code reads a live key, through live_key())'
    return _lookup(env_name)


def _lookup(env_name):
    """(key, why): the environment, then the encrypted keys database; why never holds a value."""
    k = os.environ.get(env_name, '').rstrip()
    if k:
        return k, ''
    rf = record_for(env_name)
    if not rf:
        return '', 'no key: ' + env_name + ' is not set'
    record, field = rf
    with _lock:
        s = _state
        if env_name not in s['values']:
            v = ''
            if _open():
                r, v = s['ks'].get(record, field)
                if not r.ok and r.code != 3:
                    return '', 'no key: ' + env_name + ' is not set, and the keys database: ' + r.error
            s['values'][env_name] = v.rstrip()
        v = s['values'][env_name]
        if v:
            return v, ''
        where = ('no %s %s there; osa_keystore set %s' % (record, field, record)) if s['ks'] else s['error']
        return '', ('no key: ' + env_name + ' is not set (keys come only from the environment or OSA\'s encrypted keys '
                    'database: ' + where + ')')


# Live broker keys (12/10/2026, the same setup as OCA and OOA: no source switch, no owner's exception record): a live
# trade key for the user's own account comes from the environment or the encrypted keys database (never a plain file),
# on the primary node only (automate/osa_keys.sh refuses the backup node). Live trading stays OFF by default: the
# per-broker live switch (broker/live_switch.py, off until a person turns it on with a typed confirm) decides whether a
# key is loaded and whether anything is sent to a live host. AI agents never read a key value.


def live_key(env_name):
    """(key, why): a live key from the environment, then the encrypted keys database (the broker code only)."""
    if not env_name:
        return '', 'no key variable named'
    return _lookup(env_name)


# ---- broker session tokens

def session_token_record(api, mode, kind='token'):
    """webull/paper/token, schwab/live/oauth, ..."""
    return '%s/%s/%s' % (api, mode, kind)


def session_token_get(record):
    """(ok, value, why): ok and '' = no token saved yet; not ok = the store cannot be read (why, never a value)."""
    with _lock:
        if not _open():
            return False, '', 'the encrypted keys database: ' + _state['error']
        r, v = _state['ks'].get(record, 'notes')
    if not r.ok:
        if r.code == 3:
            return True, '', ''
        return False, '', 'the encrypted keys database (%s): %s' % (record, r.error)
    return True, v.rstrip(), ''


def session_token_put(record, value):
    """(ok, why): a refreshed token saved (the record is made when missing)."""
    with _lock:
        if not _open():
            return False, 'the encrypted keys database: ' + _state['error']
        r = _state['ks'].set(record, [('notes', value)])
    return (True, '') if r.ok else (False, 'the encrypted keys database (%s): %s' % (record, r.error))


def session_token_remove(record):
    with _lock:
        if not _open():
            return False, 'the encrypted keys database: ' + _state['error']
        r = _state['ks'].remove(record)
    return (True, '') if r.ok or r.code == 3 else (False, 'the encrypted keys database (%s): %s' % (record, r.error))


TMPFS_MAGIC = 0x01021994


def runtime_dir(sub=''):
    """(path, why): /dev/shm/osa-<uid>[/sub] ($OSA_RUNTIME_DIR instead, tests), each level mode 700; refused unless the
    parent is a tmpfs (memory, never a disk) and the base folder is a real folder of this user with mode 700."""
    import stat as _stat
    base = os.environ.get('OSA_RUNTIME_DIR') or '/dev/shm/osa-%d' % os.getuid()
    parent = os.path.dirname(base.rstrip('/')) or '/'
    if not _is_tmpfs(parent):
        return '', parent + ' is not a tmpfs (memory): refusing to write a session token there'
    try:
        os.mkdir(base, 0o700)
    except FileExistsError:
        pass
    except OSError as error:
        return '', 'cannot create %s: %s' % (base, error)
    st = os.lstat(base)
    if not _stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o777) != 0o700:
        return '', base + ' must be a folder owned by you with mode 700'
    d = base
    for part in [p for p in sub.split('/') if p]:
        d = os.path.join(d, part)
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    return d, ''


def _is_tmpfs(path):
    try:
        import ctypes
        import ctypes.util

        class _StatFs(ctypes.Structure):
            _fields_ = [('f_type', ctypes.c_long), ('f_bsize', ctypes.c_long), ('rest', ctypes.c_byte * 256)]
        libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
        buf = _StatFs()
        if libc.statfs(path.encode(), ctypes.byref(buf)) != 0:
            return False
        return (buf.f_type & 0xffffffff) == TMPFS_MAGIC
    except (OSError, AttributeError):
        return False


def wipe_file(path):
    """Overwrite with zeros, sync, remove; True when it is gone."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return True
    try:
        if st.st_size and not os.path.islink(path):
            fd = os.open(path, os.O_WRONLY | os.O_CLOEXEC | getattr(os, 'O_NOFOLLOW', 0))
            try:
                os.write(fd, b'\0' * st.st_size)
                os.fsync(fd)
            finally:
                os.close(fd)
        os.unlink(path)
    except FileNotFoundError:
        pass
    return not os.path.lexists(path)


def allow_password_prompt(allow):
    with _lock:
        _state['prompt'] = bool(allow)


def reset_key_source():
    with _lock:
        _state.update(tried=False, error='', ks=None, values={})
