# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

"""OSA's encrypted key store (the twin of osa_prod cpp/osa_keys/keystore, a port of OOA's): the keys in an EPDB database, opened only through
epdb_auth_tool. Secrets go on its standard input (the password on the first line, the record's fields after it),
never in its arguments; no field value is ever printed, logged or written.

    database   $OSA_KEYS_DB, else ~/.config/osa/keys/osa_keys.ehd (the folder mode 700)
    unlock     Auth: password | key_file | rsa | smartcard (the PIN like the password); no password file
"""
import os
import shutil
import subprocess
from dataclasses import dataclass

FIELDS = ('username', 'password', 'previous-password', 'security-questions', 'account-information', 'website-link',
          'notes')


@dataclass
class Auth:
    method: str = 'password'       # password | key_file | rsa | smartcard (no password file)
    file: str = ''
    rsa_passphrase_file: str = ''
    smartcard_slot: str = ''
    smartcard_cert_id: str = ''
    smartcard_provider: str = ''
    password: str = ''             # password: in memory only; smartcard: the PIN


@dataclass
class Result:
    ok: bool = False
    code: int = 0                  # 2 the credential did not open it, 3 not found, 4 locked, 7 I/O; -1 not run
    error: str = ''                # never a field value


def valid_name(name):
    if not name or len(name) > 64 or name[0] == '-':
        return False
    return all(c.isalnum() and c.isascii() or c in '_-./' for c in name)


def _escape(v):
    return v.replace('\\', '\\\\').replace('\n', '\\n').replace('\t', '\\t').replace('\r', '')


def _first_line(s):
    return s.split('\n', 1)[0].rstrip('\r')


def make_private_dir(d):
    os.makedirs(d, exist_ok=True)
    os.chmod(d, 0o700)


def find_program(name):
    if not name:
        return ''
    if '/' in name:
        return name if os.path.isfile(name) else ''
    return shutil.which(name) or ''


def run_program(argv, data='', timeout=None):
    """(started, rc, out, err, timed_out): argv with no shell, data on its standard input."""
    try:
        p = subprocess.run(argv, input=data.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                           start_new_session=bool(timeout))
    except subprocess.TimeoutExpired:
        return True, -1, '', '', True
    except OSError as e:
        return False, -1, '', str(e), False
    return True, p.returncode, p.stdout.decode(errors='replace'), p.stderr.decode(errors='replace'), False


class KeyStore:
    def __init__(self, db, auth, tool=''):
        self.db = db
        self.auth = auth
        self.tool = tool or os.environ.get('OSA_EPDB_AUTH_TOOL') or find_program('epdb_auth_tool') or '/usr/bin/epdb_auth_tool'

    def tool_found(self):
        return bool(find_program(self.tool))

    def _run(self, args, data=''):
        a = self.auth
        argv = [self.tool, '--non-interactive', '--quiet']
        pre = ''
        if a.method == 'password':
            argv.append('--password-fd=0')
            pre = a.password + '\n'
        elif a.method == 'key_file':
            argv.append('--key=' + a.file)
        elif a.method == 'rsa':
            argv.append('--rsa-key')
            if a.rsa_passphrase_file:
                argv.append('--rsa-key-passphrase-file=' + a.rsa_passphrase_file)
        elif a.method == 'smartcard':
            argv += ['--smartcard', '--smartcard-pin-fd=0']
            if a.smartcard_slot:
                argv.append('--smartcard-slot=' + a.smartcard_slot)
            if a.smartcard_cert_id:
                argv.append('--smartcard-cert-id=' + a.smartcard_cert_id)
            if a.smartcard_provider:
                argv.append('--smartcard-provider=' + a.smartcard_provider)
            pre = a.password + '\n'
        argv += args + [self.db]
        started, rc, out, err, _ = run_program(argv, pre + data)
        if not started:
            return Result(False, -1, err or 'cannot run ' + self.tool), ''
        r = Result(rc == 0, rc, '')
        if not r.ok:
            e = _first_line(err)
            if e.startswith('ERROR: '):
                e = e[7:]
            r.error = e or 'epdb_auth_tool exit code %d' % rc
        return r, out

    def create(self):
        d = os.path.dirname(self.db)
        try:
            if d:
                make_private_dir(d)
        except OSError as e:
            return Result(False, 7, str(e))
        if os.path.exists(self.db):
            return Result(False, 1, self.db + ' exists already')
        if self.auth.method == 'key_file' and not os.path.exists(self.auth.file):
            kd = os.path.dirname(self.auth.file)
            if kd:
                make_private_dir(kd)
            started, rc, _, err, _ = run_program([self.tool, '--non-interactive', '--quiet', '--generate-key-file=' + self.auth.file])
            if not started or rc != 0:
                return Result(False, rc if started else -1, 'could not make the key file ' + self.auth.file +
                              (': ' + _first_line(err) if err else ''))
        name = os.path.splitext(os.path.basename(self.db))[0]
        return self._run(['--create-db=' + name])[0]

    def list(self):
        """(Result, names sorted)"""
        r, out = self._run(['--db-list', '--field=1'])
        if not r.ok and r.code == 1 and 'No objects exported' in r.error:
            return Result(True, 0, ''), []
        names = sorted(l.rstrip('\r') for l in out.split('\n') if l.rstrip('\r')) if r.ok else []
        return r, names

    def set(self, name, fields):
        if not valid_name(name):
            return Result(False, 1, "a key name is 1 to 64 letters, digits, '_', '-', '.' or '/'")
        body = ''
        for k, v in fields:
            if k not in FIELDS:
                return Result(False, 1, 'no field %s (fields: username, password, account-information, website-link, '
                                        'notes, ...)' % k)
            body += k + '=' + _escape(v) + '\n'
        r, names = self.list()
        if not r.ok:
            return r
        if name in names:
            return self._run(['--update-record=' + name, '--record-fd=0'], body)[0]
        return self._run(['--add-record=' + name, '--record-fd=0'], 'title=' + name + '\n' + body)[0]

    def remove(self, name):
        if not valid_name(name):
            return Result(False, 1, 'bad key name')
        return self._run(['--delete-record=' + name, '--yes'])[0]

    def get(self, name, field):
        """(Result, value): in memory only"""
        if not valid_name(name) or field not in FIELDS:
            return Result(False, 1, 'bad key name or field'), ''
        r, out = self._run(['--get-field=' + name + ':' + field])
        return r, out if r.ok else ''

    def info(self):
        return self._run(['--db-info', '--json'])

    def add_smartcard(self, cert_id='', slot='', provider=''):
        args = ['--add-smartcard-cert']
        if cert_id:
            args.append('--smartcard-cert-id=' + cert_id)
        if slot:
            args.append('--smartcard-slot=' + slot)
        if provider:
            args.append('--smartcard-provider=' + provider)
        return self._run(args)[0]
