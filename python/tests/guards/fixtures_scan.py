# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The fixtures scan (fixtures_private): every file under tests/fixtures (and every member of a .tar.xz / .tar.gz /
.tgz / .tar / .txz / .tar.bz2 archive, and a lone .gz / .xz file) is scanned for

  - an e-mail address whose domain is not a reserved example domain (example.com / .org / .net, *.example,
    *.invalid, localhost) and that is not on the short vendor allow-list below;
  - a base64 or url-safe base64 token (16 characters or more) that decodes to text holding such an address or a
    private name (the local terms list, scan.py). This is how a subscription link carries its reader.

Each file is scanned as it is, with quoted-printable soft line breaks and =XX escapes decoded, with %XX escapes
decoded (twice: links inside links) and with HTML entities decoded. A real alert e-mail never belongs in this tree: a
fixture e-mail is a synthetic copy. A report never prints the private part of an address or a decoded token.
"""
import base64
import binascii
import gzip
import html
import lzma
import os
import re
import tarfile
import urllib.parse

from tests.guards import scan

# Vendor sender / support addresses an e-mail parser keys on; they name the vendor, never the reader
ALLOW = {b"alerts@benzinga.com", b"support@benzinga.com", b"donotreply@wordpress.com"}
ADDR = re.compile(rb"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@((?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?\.)+[A-Za-z]{2,24})(?![A-Za-z0-9-])")
B64 = re.compile(rb"[A-Za-z0-9+/_-]{16,}={0,2}")
IMG = re.compile(rb"\.(png|jpe?g|gif|svg|webp|ico)$", re.I)   # an "icon@2x.png" file name is not an address
QP = re.compile(rb"=([0-9A-Fa-f]{2})")


def domain_ok(d):
    d = d.lower().rstrip(b".")
    return (d in (b"example.com", b"example.org", b"example.net", b"localhost") or d.endswith(b".invalid")
            or d.endswith(b".example") or d.endswith(b".localhost") or d.endswith(b".example.com")
            or d.endswith(b".example.org") or d.endswith(b".example.net"))


def bad_addrs(data):
    out = []
    for m in ADDR.finditer(data):
        a = m.group(0)
        if domain_ok(m.group(1)) or a.lower() in ALLOW or IMG.search(a):
            continue
        out.append(a)
    return out


def variants(data):
    qp = QP.sub(lambda m: bytes([int(m.group(1), 16)]), data.replace(b"=\r\n", b"").replace(b"=\n", b""))
    v = [data, qp]
    u = qp
    for _ in range(2):
        u = urllib.parse.unquote_to_bytes(u)
        v.append(u)
    v.append(html.unescape(u.decode("utf-8", "replace")).encode("utf-8", "replace"))
    return v


def b64_hits(data, terms):
    out, seen = [], set()
    for m in B64.finditer(data):
        tok = m.group(0)
        if tok in seen:
            continue
        seen.add(tok)
        core = tok.rstrip(b"=")
        found = None
        for off in range(4):   # a token glued to the text before it: try each alignment
            t = core[off:]
            if len(t) < 16:
                break
            for alt in (t, t.replace(b"-", b"+").replace(b"_", b"/")):
                try:
                    dec = base64.b64decode(alt + b"=" * (-len(alt) % 4), validate=True)
                except (binascii.Error, ValueError):
                    continue
                why = []
                if bad_addrs(dec):
                    why.append("address")
                if terms.find(dec.decode("utf-8", "replace")):
                    why.append("private name")
                if why:
                    found = why
                    break
            if found:
                break
        if found:
            out.append((tok[:24] + b"...", found))
    return out


def scan_bytes(data, terms):
    """Messages for one file's bytes ([] = clean). Never repeats the private part."""
    addrs, toks = set(), []
    for v in variants(data):
        addrs.update(bad_addrs(v))
        toks += b64_hits(v, terms)
    msgs = []
    for a in sorted(addrs):
        dom = a.partition(b"@")[2]
        msgs.append("e-mail address not on the allow-list: ***@%s" % dom.decode("ascii", "replace"))
    done = set()
    for tok, why in toks:
        if tok in done:
            continue
        done.add(tok)
        msgs.append("base64 token %s decodes to private data (%s)" % (tok.decode("ascii", "replace"), ", ".join(sorted(set(why)))))
    if terms.find(data.decode("utf-8", "replace")):
        msgs.append("private name (host, node, person or private core)")
    return msgs


def scan_dir(root, terms=None):
    """(files scanned, {label: [messages]}). A missing folder is an error."""
    terms = terms if terms is not None else scan.PrivateTerms()
    if not os.path.isdir(root):
        return 0, {root: ["no fixtures folder"]}
    bad, n = {}, 0
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(base, f)
            rel = os.path.relpath(p, root)
            low = f.lower()
            try:
                if low.endswith((".tar.xz", ".tar.gz", ".tgz", ".tar", ".txz", ".tar.bz2")):
                    with tarfile.open(p) as tf:
                        for mem in tf:
                            if mem.isfile():
                                n += 1
                                m = scan_bytes(tf.extractfile(mem).read(), terms)
                                if m:
                                    bad[rel + ":" + mem.name] = m
                    continue
                if low.endswith(".gz"):
                    data = gzip.open(p).read()
                elif low.endswith(".xz"):
                    data = lzma.open(p).read()
                else:
                    with open(p, "rb") as fh:
                        data = fh.read()
            except Exception as e:   # an unreadable fixture cannot be shown clean
                bad[rel] = ["unreadable (%s)" % e]
                continue
            n += 1
            m = scan_bytes(data, terms)
            if m:
                bad[rel] = m
    return n, bad
