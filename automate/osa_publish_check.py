#!/usr/bin/env python3
#
# osa_publish_check.py - the publish leak check of a public tree (osa_public, or the osa_prod/ staging copy before it
# goes in): REFUSED when a text file holds a name of the owner's private name lists or a leak pattern. Prints the
# file and what it holds (the rule number or the pattern's kind), never the value.
#
#   osa_publish_check.py [--git] ROOT LIST [LIST...]
#     --git   the files of ROOT's git index (git ls-files), else every file under ROOT
#     LIST    an owner-only name list ("FROM<TAB>TO" a line, # comments; FROM is the private name)
#
# Leak patterns: a /homeN path or mount (a real home folder or a numbered data mount; examples use /home/user),
# also JSON-escaped (\/homeN\/) or URL-encoded (%2FhomeN%2F); a private infrastructure name (the owner's git server
# remotes, hosting providers and node names: checked even without the name lists); a public IPv4 address (loopback, private, 0.0.0.0, the TEST-NET example blocks and 1.1.1.1
# are fine; vendored cpp/3plibs/ is not IPv4 checked), a gmail.com address (the placeholders someone@, user@, you@,
# example@ are fine). Listed names match in any letter case, in file contents and in file and folder names.
#
# What is read (follow-up review 12/10, P2; narrowed 12/11 to the kinds the tree holds): UTF-8 text; any other file
# without NUL bytes as Latin-1 text; PNG and ICO images as bytes, PNG text chunks inflated; a .pdf as bytes plus its
# inflated streams; a .gz inflated; a .npz member by member (NumPy arrays as bytes); a .vix DataReel index as bytes;
# a test data file under tests/ with a few NUL bytes (95% printable) as bytes. REFUSED: any symlink,
# an executable or object file (ELF, PE, Mach-O, ar archive, .pyc), any other archive or compressed kind (tar, bzip2,
# xz, 7z, rar, zstd, ...) and any other binary file. Exit 0 clean, 1 refused, 64 usage.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import gzip
import io
import os
import re
import subprocess
import sys
import zipfile
import zlib

PATTERNS = [
    ('a /homeN path or mount', re.compile(r'/home[0-9]+(?![0-9])'), False),
    ('an escaped /homeN/ path', re.compile(r'\\/home[0-9]+\\/|%2[Ff]home[0-9]+%2[Ff]'), False),
    ('a private infrastructure name',
     # split literals: this file is in the checked tree and must not hold the names it refuses
     re.compile('|'.join(['prod' '-git', 'do' '-git', 'aws' '-git', 'dr' 'trader', 'dr' 'workstation', 'li' 'node',
                          'host' 'gator', 'digital' 'ocean']), re.IGNORECASE), False),
    ('a public IPv4 address',
     re.compile(r'(?<![0-9.])(?!(?:127|10|0|255|192\.168|192\.0\.2|198\.51\.100|203\.0\.113|1\.1\.1)\.)'
                r'(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])(?![0-9.])'), True),
    ('a gmail.com address',
     re.compile(r'(?<![A-Za-z0-9._%+-])(?!(?:someone|user|you|example)@)[A-Za-z0-9._%+-]+@(?:imap\.)?gmail\.com'), False),
]

MAX_INFLATE = 256 << 20          # an inflated gzip, zip member or PDF stream larger than this is REFUSED

EXECUTABLE = [b'\x7fELF', b'MZ', b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xce', b'\xfe\xed\xfa\xcf',
              b'\xca\xfe\xba\xbe', b'!<arch>\n']
# The binary kinds read rather than refused (12/11: only what the public tree holds; anything else is refused, so a
# new kind is a reviewed change here):
IMAGES = [b'\x89PNG\r\n\x1a\n',    # PNG: docs figures and chart test data (text chunks inflated and scanned)
          b'\x00\x00\x01\x00']      # ICO: the docs and web UI favicons
ARCHIVE = [b'BZh', b'\xfd7zXZ\x00', b"7z\xbc\xaf'\x1c", b'Rar!', b'\x28\xb5\x2f\xfd', b'\x1f\x9d', b'\x1f\xa0',
           b'LZIP', b'\x04\x22\x4d\x18', b'MSCF', b'\xed\xab\xee\xdb', b'xar!']
DATA_EXT = ('.vix',)              # DataReel index files (vendored DataReel vix_test data), read as bytes


class Refused(Exception):
    pass


def read_names(lists):
    names = []
    for nf in lists:
        for line in open(nf, encoding='utf-8'):
            line = line.rstrip('\n')
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            if '\t' not in line:
                sys.exit('ERROR - a name list line without a TAB (a line of %d characters)' % len(line))
            a = line.split('\t', 1)[0]
            if a:
                names.append(a)
    return names


def leaks(rel, text):
    """The leak pattern kinds text holds (rel: its path, for the vendored IPv4 exemption)."""
    vendored = '3plibs/' in rel
    return [what for what, rx, ip in PATTERNS if not (ip and vendored) and rx.search(text)]


def name_hits(names, text):
    t = text.casefold()
    return ['a listed name (rule %d)' % (i + 1) for i, a in enumerate(names) if a.casefold() in t]


def masked(names, rel):
    """rel with every listed name (any letter case) shown as <rule N>: a path is printed, a name never is."""
    for i, a in sorted(enumerate(names), key=lambda r: -len(r[1])):
        rel = re.sub(re.escape(a), '<rule %d>' % (i + 1), rel, flags=re.IGNORECASE)
    return rel


def is_pyc(rel, raw):
    return rel.endswith(('.pyc', '.pyo')) or (len(raw) >= 16 and raw[2:4] == b'\r\n' and raw[4:8] in
                                               (b'\x00\x00\x00\x00', b'\x01\x00\x00\x00', b'\x03\x00\x00\x00'))


def mostly_text(raw):
    """A text file with a few stray control bytes (legacy reader test data): 95% or more printable ASCII."""
    return sum(1 for x in raw if 32 <= x < 127 or x in (9, 10, 13)) >= 0.95 * len(raw)


def is_tar(raw):
    return raw[257:262] == b'ustar'


def inflate_limited(data, wbits):
    d = zlib.decompressobj(wbits)
    out = d.decompress(data, MAX_INFLATE + 1)
    if len(out) > MAX_INFLATE:
        raise Refused('a compressed part over %d MB' % (MAX_INFLATE >> 20))
    return out


def png_texts(raw):
    """The inflated zTXt/iTXt chunks of a PNG (tEXt is plain in the bytes already)."""
    out, i = [], 8
    while i + 8 <= len(raw):
        n = int.from_bytes(raw[i:i + 4], 'big')
        kind, data = raw[i + 4:i + 8], raw[i + 8:i + 8 + n]
        i += 12 + n
        try:
            if kind == b'zTXt':
                k = data.index(b'\0')
                out.append(inflate_limited(data[k + 2:], 15))
            elif kind == b'iTXt':
                k = data.index(b'\0')
                if data[k + 1:k + 2] == b'\x01':
                    rest = data[k + 3:]
                    rest = rest[rest.index(b'\0') + 1:]
                    rest = rest[rest.index(b'\0') + 1:]
                    out.append(inflate_limited(rest, 15))
        except (ValueError, zlib.error):
            pass
    return out


def pdf_streams(raw):
    out = []
    for m in re.finditer(rb'stream\r?\n', raw):
        end = raw.find(b'endstream', m.end())
        if end < 0:
            break
        try:
            out.append(inflate_limited(raw[m.end():end], 15))
        except zlib.error:
            pass
    return out


def scan_bytes(rel, raw, names, depth=0):
    """The findings of one file's bytes (contents of archives walked); raises Refused for a kind never published."""
    for magic in EXECUTABLE:
        if raw.startswith(magic) and (magic != b'MZ' or b'\0' in raw[:64]):
            raise Refused('an executable or object file')
    if is_pyc(rel, raw):
        raise Refused('a compiled Python file')
    try:
        text = raw.decode('utf-8')
        return name_hits(names, text) + leaks(rel, text)
    except UnicodeDecodeError:
        pass
    parts = [raw]
    if raw.startswith(b'\x1f\x8b'):
        if not rel.endswith('.gz') and '(gunzip)' not in rel:   # the analog test corpora (.txt.gz, .csv.gz)
            raise Refused('a gzip file without a .gz name')
        try:
            parts = [inflate_limited(raw, 31)]
        except zlib.error:
            raise Refused('a gzip file that does not inflate')
        if depth >= 2:
            raise Refused('archives nested too deep')
        return scan_bytes(rel + '(gunzip)', parts[0], names, depth + 1)
    if raw.startswith(b'PK\x03\x04') or raw.startswith(b'PK\x05\x06'):
        if not rel.endswith('.npz'):                     # only NumPy .npz test arrays; any other zip is refused
            raise Refused('a zip file other than a .npz')
        if depth >= 2:
            raise Refused('archives nested too deep')
        found = []
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                for info in z.infolist():
                    if info.file_size > MAX_INFLATE:
                        raise Refused('a zip member over %d MB' % (MAX_INFLATE >> 20))
                    found += name_hits(names, info.filename) + leaks(rel, info.filename)
                    found += scan_bytes(rel + ':' + info.filename, z.read(info), names, depth + 1)
        except zipfile.BadZipFile:
            raise Refused('a zip file that does not open')
        return found
    if any(raw.startswith(m) for m in ARCHIVE) or is_tar(raw):
        raise Refused('an archive or compressed file of a kind never published')
    if raw.startswith(b'%PDF') and rel.lower().endswith('.pdf'):   # the docs PDFs (streams inflated and scanned)
        parts += pdf_streams(raw)
    elif raw.startswith(b'\x89PNG'):
        parts += png_texts(raw)
    elif any(raw.startswith(m) for m in IMAGES):
        pass
    elif b'\0' not in raw:
        pass                                            # Latin-1 (or other 8-bit) text: legacy reader golden output
    elif raw.startswith(b'\x93NUMPY') and '.npz:' in rel:
        pass                                            # a NumPy array inside a .npz (analog test expectations)
    elif mostly_text(raw) and '/tests/' in '/' + rel:
        pass                                            # legacy reader test data with a few stray control bytes
    elif not rel.lower().endswith(DATA_EXT):
        raise Refused('a binary file of an unknown kind')
    found = []
    for part in parts:
        text = part.decode('latin-1')
        found += name_hits(names, text) + leaks(rel, text)
        for i, a in enumerate(names):                   # UTF-16 forms in binary data
            if a.encode('utf-16-le') in part or a.encode('utf-16-be') in part:
                found.append('a listed name (rule %d)' % (i + 1))
    return sorted(set(found), key=found.index)


def main(argv):
    git = bool(argv) and argv[0] == '--git'
    if git:
        argv = argv[1:]
    if len(argv) < 2:
        print('usage: osa_publish_check.py [--git] ROOT LIST [LIST...]', file=sys.stderr)
        return 64
    root, lists = argv[0], argv[1:]
    names = read_names(lists)
    links = []
    if git:
        out = subprocess.run(['git', '-C', root, 'ls-files', '-z'], capture_output=True, check=True).stdout
        files = [f for f in out.decode('utf-8', 'surrogateescape').split('\0') if f]
    else:
        files = []
        for d, dirs, fs in os.walk(root):
            for x in dirs:
                if os.path.islink(os.path.join(d, x)):
                    links.append(os.path.relpath(os.path.join(d, x), root))
            files += [os.path.relpath(os.path.join(d, f), root) for f in fs]
    bad = 0
    for rel in sorted(links):
        print('REFUSED %s is a symlink' % masked(names, rel))
        bad += 1
    seen_dirs = set()
    for rel in sorted(files):
        p = os.path.join(root, rel)
        found = []
        parts = rel.split('/')
        for k in range(1, len(parts)):                  # folder names, once each
            d = '/'.join(parts[:k])
            if d not in seen_dirs:
                seen_dirs.add(d)
                for what in name_hits(names, parts[k - 1]) + leaks(d, parts[k - 1]):
                    print('REFUSED folder %s/ name holds %s' % (masked(names, d), what))
                    bad += 1
        found += ['its name holds ' + w for w in name_hits(names, parts[-1]) + leaks(rel, parts[-1])]
        show = masked(names, rel)
        if os.path.islink(p):
            print('REFUSED %s is a symlink' % show)
            bad += 1
            continue
        if not os.path.isfile(p):
            continue
        try:
            with open(p, 'rb') as h:
                raw = h.read()
            found += scan_bytes(rel, raw, names)
        except Refused as e:
            found.append('%s (never published)' % e)
        except OSError as e:
            found.append('an unreadable file (%s)' % e.strerror)
        for what in found:
            print('REFUSED %s holds %s' % (show, what) if not what.startswith('its name') else 'REFUSED %s: %s' % (show, what))
            bad += 1
    print('publish check: %d files, %d listed names, %d findings' % (len(files), len(names), bad))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
