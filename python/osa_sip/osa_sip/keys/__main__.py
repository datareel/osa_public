# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

"""`python3 -m osa_sip.keys ...`: the twin of `osa_keystore` (osa_prod cpp/osa_keys/keys_cmd), the same commands,
options and messages.

    init | list | set NAME | rm NAME | check [NAME...] | info | path | source [VAR...] | exec [--vars A,B] -- CMD
    token status RECORD... | token import RECORD FILE [--dry-run] | token verify RECORD FILE | token rm RECORD [--yes]
    kms setup --provider aws|gcp|azure|vault|command ... | kms status | test | remove | providers
    smartcard add [--smartcard-cert-id ID] [--smartcard-slot N] [--smartcard-provider MODULE]
    --keys-db FILE, --key-file FILE | --rsa-key [--rsa-passphrase-file FILE] |
    --smartcard [...] | --unlock-command "PROGRAM ARGS", --no-kms, --epdb-auth-tool PATH, --yes
"""
import getpass
import json
import os
import sys

from . import key_source, unlock
from .keystore import FIELDS, Auth, KeyStore, find_program, valid_name

NO_VALUE = {'smartcard', 'rsa-key', 'no-kms', 'yes', 'dry-run'}


def parse(argv):
    pos, opt, i = [], {}, 0
    while i < len(argv):
        s = argv[i]
        if s.startswith('--') and len(s) > 2:
            k, v = s[2:], '1'
            if '=' in k:
                k, v = k.split('=', 1)
            elif k not in NO_VALUE and i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                i += 1
                v = argv[i]
            opt[k] = v
        else:
            pos.append(s)
        i += 1
    return pos, opt


def fail(why):
    print('osa_keystore: ' + why, file=sys.stderr)
    return 1


def tty():
    return sys.stdin.isatty()


def stdin_line():
    l = sys.stdin.readline()
    if not l:
        return None
    return l.rstrip('\n').rstrip('\r')


def hidden(prompt):
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


def confirmed(opt, question):
    if 'yes' in opt:
        return True
    if not tty():
        print('osa_keystore: not confirmed (no terminal: add --yes)', file=sys.stderr)
        return False
    return input(question + ' [y/N] ') in ('y', 'Y', 'yes')


def external_unlock(opt, auth, use_saved, folder):
    """(1 auth set | 0 none | -1 error, error)"""
    if 'smartcard' in opt:
        pin = hidden('smart card PIN: ') if tty() else stdin_line()
        if not pin:
            return -1, 'no smart card PIN (with no terminal the PIN is the first line of standard input)'
        auth.method, auth.password = 'smartcard', pin
        auth.smartcard_slot = opt.get('smartcard-slot', '')
        auth.smartcard_cert_id = opt.get('smartcard-cert-id', '')
        auth.smartcard_provider = opt.get('smartcard-provider', '')
        return 1, ''
    c = None
    if 'unlock-command' in opt:
        c = unlock.new_config()
        c['provider'], c['command'] = 'command', unlock.split_command(opt['unlock-command'])
    elif use_saved and 'no-kms' not in opt:
        c, err = unlock.load(folder)
        if err:
            return -1, err
    if not c:
        return 0, ''
    pw, err = unlock.fetch(c, folder)
    if not pw:
        return -1, c['provider'] + ' unlock: ' + err + ('' if 'unlock-command' in opt else
                                                        ' (--no-kms asks for the password instead)')
    auth.method, auth.password = 'password', pw
    return 1, ''


def keys_exec(opt, cmd):
    """keys exec [--vars A,B] -- PROGRAM ARGS: PROGRAM with the named keys in its environment only (never printed)."""
    if not cmd:
        return fail('keys exec [--vars A,B] -- PROGRAM ARGS')
    if 'keys-db' in opt:
        os.environ['OSA_KEYS_DB'] = opt['keys-db']
    key_source.allow_password_prompt(True)
    for n in [x for x in opt.get('vars', 'APCA_API_KEY_ID,APCA_API_SECRET_KEY').split(',') if x]:
        v, why = key_source.secret(n)
        if not v:
            print('osa_keystore exec: ' + why, file=sys.stderr)
            continue
        os.environ[n] = v
    try:
        os.execvp(cmd[0], cmd)
    except OSError:
        return fail('keys exec: cannot run ' + cmd[0])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if '--' in argv:
        i = argv.index('--')
        pos, opt = parse(argv[:i])
        if not pos or pos[0] != 'exec':
            return fail("'--' is only for: osa_keystore exec [--vars A,B] -- PROGRAM ARGS")
        return keys_exec(opt, argv[i + 1:])
    pos, opt = parse(argv)
    what = pos[0] if pos else 'list'
    if what == 'exec':
        return fail('keys exec [--vars A,B] -- PROGRAM ARGS')
    db = opt.get('keys-db') or key_source.default_keys_db()
    if what == 'path':
        print(db)
        return 0
    if what == 'source':
        if 'keys-db' in opt:
            os.environ['OSA_KEYS_DB'] = db
        names = pos[1:] or ['APCA_API_KEY_ID', 'APCA_API_SECRET_KEY', 'ANTHROPIC_API_KEY']
        key_source.allow_password_prompt(True)
        missing = 0
        for n in names:
            in_env = bool(os.environ.get(n))
            v, why = key_source.secret(n)
            if not v:
                print('%s  missing: %s' % (n, why))
                missing += 1
            elif in_env:
                print(n + '  set (the environment)')
            else:
                r, f = key_source.record_for(n)
                print('%s  set (the keys database: %s %s)' % (n, r, f))
        return 3 if missing else 0
    auth = Auth()
    methods = 0
    if 'key-file' in opt:
        auth.method, auth.file = 'key_file', opt['key-file']
        methods += 1
    if 'password-file' in opt:
        return fail('--password-file is not supported: no password file (OSA keeps no password in a plain file; '
                    'use --key-file, --rsa-key, --smartcard, --unlock-command, `osa_keystore kms setup` or the password)')
    if 'rsa-key' in opt:
        auth.method, auth.rsa_passphrase_file = 'rsa', opt.get('rsa-passphrase-file', '')
        methods += 1
    methods += ('smartcard' in opt) + ('unlock-command' in opt)
    if methods > 1:
        return fail('give one of --key-file, --rsa-key, --smartcard, --unlock-command (or none: the password)')
    kms_sub = (pos[1] if len(pos) > 1 else 'status') if what == 'kms' else ''
    folder = os.path.dirname(db)
    tool = opt.get('epdb-auth-tool', '')
    if what == 'kms' and kms_sub in ('status', 'remove', 'providers'):
        return cmd_kms(pos, opt, KeyStore(db, Auth(), tool), db, '')
    ks = KeyStore(db, auth, tool)
    if not ks.tool_found():
        return fail('epdb_auth_tool not found (%s): install EPDB, or give --epdb-auth-tool PATH' % ks.tool)
    creating = what == 'init'
    if not creating and not os.path.exists(db):
        return fail('no keys database at %s (make one with: osa_keystore init)' % db)
    external, typed = False, ''
    if creating and ('smartcard' in opt or 'unlock-command' in opt):
        return fail('a new keys database is made with a password or --key-file; add a smart card after: osa_keystore smartcard add')
    if not creating and not (what == 'kms' and kms_sub == 'setup'):
        x, err = external_unlock(opt, auth, methods == 0, folder)
        if x < 0:
            return fail(err)
        if x > 0:
            ks = KeyStore(db, auth, tool)
            external = True
    # OSA_KEYS_DB_PASSWORD (from the encrypted secrets database: osa_keys.sh osa-keys; never for kms setup)
    envpw = os.environ.pop('OSA_KEYS_DB_PASSWORD', '').rstrip('\r\n') if (not external and methods == 0 and what != 'kms') else ''
    if not external and auth.method == 'password' and envpw:
        if creating and len(envpw) < 8:
            return fail('OSA_KEYS_DB_PASSWORD must be at least 8 characters (EPDB\'s rule)')
        auth.password = envpw
        ks = KeyStore(db, auth, tool)
        external = True
    if not external and auth.method == 'password':
        if tty():
            pw = hidden("the new keys database's password: " if creating else 'keys database password: ')
            if not pw:
                return fail('no password')
            if creating and hidden('the same password again: ') != pw:
                return fail('the passwords differ: nothing made')
        else:
            pw = stdin_line()
            if pw is None:
                return fail('no password (with no terminal the password is the first line of standard input)')
        if creating and len(pw) < 8:
            return fail("the password must be at least 8 characters (EPDB's rule)")
        if not pw:
            return fail('an empty password')
        auth.password = pw
        if what == 'kms':
            typed = pw
        ks = KeyStore(db, auth, tool)

    def bad(r):
        return fail(r.error + (' (the database stays locked)' if r.code == 2 else ''))

    if what == 'kms':
        return cmd_kms(pos, opt, ks, db, typed)
    if what == 'smartcard':
        if len(pos) < 2 or pos[1] != 'add':
            return fail('keys smartcard add [--smartcard-cert-id ID] [--smartcard-slot N] [--smartcard-provider MODULE]')
        r = ks.add_smartcard(opt.get('smartcard-cert-id', ''), opt.get('smartcard-slot', ''), opt.get('smartcard-provider', ''))
        if not r.ok:
            return bad(r)
        print('the smart card has access to %s (unlock with: osa_keystore --smartcard list)' % db)
        return 0
    if what == 'init':
        r = ks.create()
        if not r.ok:
            return bad(r)
        print('made the keys database ' + db + (' (unlocked by the key file %s)' % auth.file if auth.method == 'key_file' else ''))
        return 0
    return cmd_records(pos, opt, what, ks)


def _sha256(v):
    import hashlib
    return hashlib.sha256(v.encode()).digest()


def _token_summary(record, v):
    """A Webull 2FA token's expiry and status (never the token)."""
    if not record.endswith('/token'):
        return ''
    lines = v.split('\n')
    exp = lines[1].strip() if len(lines) > 1 else ''
    status = lines[2].strip() if len(lines) > 2 else ''
    out = ''
    e = float(exp) if exp.isdigit() else 0.0
    if e > 1e11:
        e /= 1000.0
    if e > 0:
        import time
        out += ', expires %.0f (%.1f h left)' % (e, (e - time.time()) / 3600.0)
    if status:
        out += ', status ' + status
    return out


def cmd_token(pos, opt, ks):
    sub = pos[1] if len(pos) > 1 else ''

    def bad(r):
        return fail(r.error + (' (the database stays locked)' if r.code == 2 else ''))
    if sub == 'status':
        if len(pos) < 3:
            return fail('token status RECORD... (webull/paper/token, webull/live/token, schwab/live/oauth ...)')
        missing = 0
        for rec in pos[2:]:
            r, v = ks.get(rec, 'notes')
            if not r.ok and r.code != 3:
                return bad(r)
            v = v.rstrip() if r.ok else ''
            if not v:
                print(rec + '  missing')
                missing += 1
            else:
                print(rec + '  set' + _token_summary(rec, v))
        return 3 if missing else 0
    if sub in ('import', 'verify'):
        if len(pos) != 4:
            return fail('token %s RECORD FILE' % sub)
        rec, path = pos[2], pos[3]
        if not valid_name(rec):
            return fail("a record name is 1 to 64 letters, digits, '_', '-', '.' or '/'")
        if os.path.islink(path) or not os.path.isfile(path):
            return fail(path + ' is not a regular file')
        if os.path.getsize(path) > 65536:
            return fail(path + ' is larger than 64 KiB: not a token file')
        with open(path, encoding='utf-8', errors='replace') as handle:
            want = handle.read().rstrip()
        if not want:
            return fail(path + ' is empty: nothing to import')
        want_sum = _sha256(want)
        if sub == 'import' and 'dry-run' in opt:
            r, names = ks.list()
            if not r.ok:
                return bad(r)
            print('DRY RUN  would import %s into %s%s' % (path, rec, ' (replacing the saved one)' if rec in names else ''))
            return 0
        if sub == 'import':
            r = ks.set(rec, [('notes', want)])
            if not r.ok:
                return bad(r)
        want = ''
        r, got = ks.get(rec, 'notes')
        if not r.ok and r.code != 3:
            return bad(r)
        have = got.rstrip() if r.ok else ''
        same = bool(have) and _sha256(have) == want_sum
        have = got = ''
        if not same:
            print(('FAIL  read back of ' if sub == 'import' else 'DIFFERENT  ') + rec + ' does not match ' + path)
            return 4
        print(('imported %s from %s' if sub == 'import' else 'same %s as %s') % (rec, path) + ' (read back, SHA-256 equal)')
        return 0
    if sub == 'rm':
        if len(pos) != 3:
            return fail('token rm RECORD')
        if not confirmed(opt, 'remove the token %s from %s?' % (pos[2], ks.db)):
            return 3
        r = ks.remove(pos[2])
        if not r.ok and r.code != 3:
            return bad(r)
        print('removed ' + pos[2])
        return 0
    return fail('token status RECORD... | import RECORD FILE [--dry-run] | verify RECORD FILE | rm RECORD [--yes]')


def cmd_kms(pos, opt, ks, db, typed):
    sub = pos[1] if len(pos) > 1 else 'status'
    folder = os.path.dirname(db)
    cfg = unlock.config_path(folder)
    if sub == 'providers':
        for p, d in unlock.PROVIDERS:
            print('  %-8s %s' % (p, d))
        return 0
    c, err = unlock.load(folder)
    if sub == 'status':
        if err:
            return fail(err)
        if not c:
            print('no KMS or vault unlock: the keys database asks for its password (the default; EPDB needs no other '
                  'service). Set one up with: osa_keystore kms setup --provider aws|gcp|azure|vault|command ...')
            return 0
        t = unlock.tool_name(c)
        print('settings:  %s\nprovider:  %s' % (cfg, c['provider']))
        for label, k in (('key:       ', 'key'), ('region:    ', 'region'), ('profile:   ', 'profile')):
            if c[k]:
                print(label + c[k])
        if c['vault_name']:
            print('vault:     %s, secret %s' % (c['vault_name'], c['secret']))
        if c['path']:
            print('path:      %s, field %s' % (c['path'], c['field'] or 'password'))
        if c['command']:
            print('command:   ' + ' '.join(c['command']))
        print('tool:      %s%s' % (t, ' (NOT FOUND)' if not find_program(t) else ' (found)'))
        return 0
    if sub == 'remove':
        if not c:
            return fail(err or 'no KMS or vault unlock to remove')
        if not confirmed(opt, 'remove the %s unlock settings (%s)?' % (c['provider'], cfg)):
            return 3
        try:
            os.remove(cfg)
        except OSError:
            return fail('cannot remove ' + cfg)
        extra = (' (the password is still in the %s secret: remove it there if you want)' % c['provider']
                 if c['provider'] in ('azure', 'vault') else '')
        print('removed %s: the keys database asks for its password again%s' % (cfg, extra))
        return 0
    if sub == 'test':
        if not c:
            return fail(err or 'no KMS or vault unlock set up (osa_keystore kms setup)')
        r, names = ks.list()
        if not r.ok:
            return fail(r.error)
        print('%s unlocked %s (%d keys)' % (c['provider'], db, len(names)))
        return 0
    if sub != 'setup':
        return fail('keys kms setup|status|test|remove|providers (setup: --provider aws|gcp|azure|vault|command ...)')
    if not typed:
        return fail('kms setup stores the database password: type it (not a key file, RSA key or smart card)')
    n = unlock.new_config()
    n.update(provider=opt.get('provider', ''), key=opt.get('key-id') or opt.get('key', ''), region=opt.get('region', ''),
             profile=opt.get('profile', ''), vault_name=opt.get('vault', ''), secret=opt.get('secret', ''),
             path=opt.get('kv-path', ''), field=opt.get('field', ''), tool=opt.get('tool', ''))
    if 'unlock-command' in opt:
        n['command'] = unlock.split_command(opt['unlock-command'])
    err = unlock.check(n)
    if err:
        return fail(err)
    if not find_program(unlock.tool_name(n)):
        return fail(unlock.tool_name(n) + ' not found: install it and sign in first (or give --tool PATH)')
    r, names = ks.list()
    if not r.ok:
        return fail(r.error + ' (nothing stored)')
    err = unlock.store(n, folder, typed)
    if err:
        return fail('%s: %s (nothing saved)' % (n['provider'], err))
    back, err = unlock.fetch(n, folder)
    if not back:
        return fail('%s stored it but reading it back failed: %s (nothing saved)' % (n['provider'], err))
    if back != typed:
        return fail(n['provider'] + ("'s output is not the database password" if n['provider'] == 'command' else
                                     ' gave back another value') + ' (nothing saved)')
    err = unlock.save(folder, n)
    if err:
        return fail(err)
    print("the keys database's password now comes from %s (%s)" % (n['provider'], cfg))
    print('osa_keystore and every command that reads a key unlock through it; --no-kms asks for the password instead')
    return 0


def cmd_records(pos, opt, what, ks):
    db = ks.db

    def bad(r):
        return fail(r.error + (' (the database stays locked)' if r.code == 2 else ''))

    if what == 'list':
        r, names = ks.list()
        if not r.ok:
            return bad(r)
        if not names:
            print('no keys in ' + db)
        for n in names:
            print(n)
        return 0
    if what == 'info':
        r, out = ks.info()
        if not r.ok:
            return bad(r)
        try:
            j = json.loads(out)
        except ValueError:
            return fail('epdb_auth_tool --db-info gave no JSON')
        users = j.get('users') if isinstance(j.get('users'), list) else []
        print('%s: EPDB format %s, %s keys, %d RSA / smart card users, key generation %s' % (
            db, j.get('format', 0), j.get('records', 0), len(users), j.get('key_generation', 0)))
        return 0
    if what == 'set':
        if len(pos) != 2:
            return fail('keys set NAME [--fields username,password,...]')
        name = pos[1]
        if not valid_name(name):
            return fail("a key name is 1 to 64 letters, digits, '_', '-', '.' or '/'")
        fields = []
        if tty():
            for f in opt.get('fields', 'username,password').split(','):
                if f not in FIELDS:
                    return fail('no field ' + f)
                label = {'username': 'API key id (username)', 'password': 'API secret (password)'}.get(f, f)
                v = hidden('%s %s: ' % (name, label))
                if v is None:
                    return fail('no input')
                if v:
                    fields.append((f, v))
        else:
            while True:
                line = stdin_line()
                if line is None:
                    break
                if not line or line.startswith('#'):
                    continue
                if '=' not in line:
                    return fail('standard input: expected field=value lines (the value is never shown)')
                k, v = line.split('=', 1)
                fields.append((k, v))
        if not fields:
            return fail('no fields given: nothing changed')
        r = ks.set(name, fields)
        if not r.ok:
            return bad(r)
        print('saved %s (%s)' % (name, ', '.join(f for f, _ in fields)))
        return 0
    if what == 'rm':
        if len(pos) != 2:
            return fail('keys rm NAME')
        if not confirmed(opt, 'remove the key %s from %s?' % (pos[1], db)):
            return 3
        r = ks.remove(pos[1])
        if not r.ok:
            return bad(r)
        print('removed ' + pos[1])
        return 0
    if what == 'token':
        return cmd_token(pos, opt, ks)
    if what == 'check':
        r, names = ks.list()
        if not r.ok:
            return bad(r)
        missing = 0
        for n in pos[1:] or names:
            if n not in names:
                print(n + '  missing')
                missing += 1
                continue
            line = n + ' '
            for f in ('username', 'password'):
                g, v = ks.get(n, f)
                line += ' %s %s' % (f, 'set' if g.ok and v else 'empty')
            print(line)
        return 3 if missing else 0
    return fail('osa_keystore init|list|set NAME|rm NAME|check [NAME...]|info|path|source [VAR...]|exec [--vars A,B] -- CMD|'
                'token status|import|verify|rm ...|kms ...|smartcard add '
                '[--keys-db FILE] [--key-file FILE | --rsa-key [--rsa-passphrase-file FILE] | '
                '--smartcard [--smartcard-slot N] [--smartcard-cert-id ID] [--smartcard-provider MODULE] | '
                '--unlock-command "PROGRAM ARGS"] [--no-kms]')


if __name__ == '__main__':
    sys.exit(main())
