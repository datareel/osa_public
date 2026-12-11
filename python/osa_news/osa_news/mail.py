# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
E-mail as a news source, the message side (DEV twin of osa_prod cpp/osa_managers/news_email.{h,cpp}, 12/02/2026): the
parts of the `email` API that need no network - the RFC 5322 header, the MIME text (RFC 2045-2047), the dates, the
rules, their IMAP SEARCH criteria and the spool / seen list. The IMAP session and the item are in
apis/email_imap.py (prod: news_apis.cpp Email).

The parsing works the way the C++ does, on the message's bytes: a "byte string" here is a str holding one character
per byte (bytes.decode('latin-1')), so a header's 8-bit bytes and an encoded word's UTF-8 go through the same steps as
in prod; parse_mail() hands back real text (UTF-8 decoded).

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import base64
import binascii
import calendar
import datetime
import hashlib
import html
import json
import os
import re

# ---- small helpers (news_email.cpp's anonymous namespace) ----

_WS = ' \t\r\n\v\f'


def _lower(s: str) -> str:
    return s.lower()


def _contains_ci(hay: str, needle: str) -> bool:
    return not needle or needle.lower() in (hay or '').lower()


# Windows-1252's 0x80-0x9F (0 = not defined there: kept as the Latin-1 control)
_CP1252 = (0x20AC, 0, 0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021, 0x02C6, 0x2030, 0x0160, 0x2039, 0x0152, 0,
           0x017D, 0, 0, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2013, 0x2014, 0x02DC, 0x2122, 0x0161, 0x203A,
           0x0153, 0, 0x017E, 0x0178)


def _b(s: str) -> bytes:
    return s.encode('latin-1', errors='replace')


def _s(b: bytes) -> str:
    return b.decode('latin-1')


def _text(bstr: str) -> str:
    """A byte string of UTF-8 to text."""
    return _b(bstr).decode('utf-8', errors='replace')


def to_utf8(bstr: str, charset: str) -> str:
    """Bytes in a charset to UTF-8 bytes (ISO-8859-1 and Windows-1252 converted; UTF-8, US-ASCII and a charset this
    does not know kept as they are), as the C++ to_utf8."""
    cs = (charset or '').strip(_WS).lower()
    latin1 = cs in ('iso-8859-1', 'iso8859-1', 'latin1', 'latin-1', 'l1')
    cp1252 = cs in ('windows-1252', 'cp1252', 'x-cp1252')
    if not latin1 and not cp1252:
        return bstr
    out = []
    for ch in bstr:
        cp = ord(ch)
        if 0x80 <= cp < 0xA0 and _CP1252[cp - 0x80]:
            cp = _CP1252[cp - 0x80]
        out.append(chr(cp))
    return _s(''.join(out).encode('utf-8'))


def _b64_decode(bstr: str) -> str:
    clean = ''.join(c for c in bstr if c not in _WS)
    while len(clean) % 4:
        clean += '='          # a body cut short: pad it, so the whole groups decode
    try:
        return _s(base64.b64decode(_b(clean)))
    except (binascii.Error, ValueError):
        return ''


def _hexval(c: str) -> int:
    return int(c, 16) if c and c in '0123456789abcdefABCDEF' else -1


def _qp_decode(bstr: str, header: bool) -> str:
    out = []
    i, n = 0, len(bstr)
    while i < n:
        c = bstr[i]
        if header and c == '_':
            out.append(' ')
        elif c == '=':
            if i + 2 < n and bstr[i + 1] == '\r' and bstr[i + 2] == '\n':
                i += 2                      # soft line break (CR LF)
            elif i + 1 < n and bstr[i + 1] == '\n':
                i += 1                      # soft line break (LF)
            elif i + 2 < n and _hexval(bstr[i + 1]) >= 0 and _hexval(bstr[i + 2]) >= 0:
                out.append(chr(_hexval(bstr[i + 1]) * 16 + _hexval(bstr[i + 2])))
                i += 2
            else:
                out.append(c)
        else:
            out.append(c)
        i += 1
    return ''.join(out)


def _content_type(value: str) -> tuple:
    """"type/subtype; a=b; c="d"" -> (the lower case type, the parameters with lower case names)."""
    params = {}
    semi = value.find(';')
    ctype = (value if semi < 0 else value[:semi]).strip(_WS).lower()
    p = semi
    while 0 <= p < len(value):
        start = p + 1
        eq = value.find('=', start)
        if eq < 0:
            break
        name = value[start:eq].strip(_WS).lower()
        v = eq + 1
        while v < len(value) and value[v] in _WS:
            v += 1
        if v < len(value) and value[v] == '"':
            q = v + 1
            val = []
            while q < len(value) and value[q] != '"':
                if value[q] == '\\' and q + 1 < len(value):
                    q += 1
                val.append(value[q])
                q += 1
            val = ''.join(val)
            p = value.find(';', q)
        else:
            q = value.find(';', v)
            val = (value[v:] if q < 0 else value[v:q]).strip(_WS)
            p = q
        params[name] = val
    return ctype, params


def _split_message(raw: str) -> tuple:
    a, b = raw.find('\r\n\r\n'), raw.find('\n\n')
    if a >= 0 and (b < 0 or a < b):
        return raw[:a + 2], raw[a + 4:]
    if b >= 0:
        return raw[:b + 1], raw[b + 2:]
    return raw, ''


def _walk(header: str, body: str, depth: int, out: dict) -> None:
    if depth > 8:
        return
    ctv = mail_header(header, 'Content-Type')
    ctype, params = ('text/plain', {}) if not ctv else _content_type(ctv)
    if mail_header(header, 'Content-Disposition').lower().startswith('attachment'):
        return
    encoding = mail_header(header, 'Content-Transfer-Encoding')
    if ctype.startswith('multipart/'):
        boundary = params.get('boundary', '')
        if not boundary:
            return
        delim = '--' + boundary
        pos = body.find(delim)
        while pos >= 0:
            line_end = body.find('\n', pos)
            if body[pos + len(delim):pos + len(delim) + 2] == '--' or line_end < 0:
                break
            nxt = body.find(delim, line_end + 1)
            part = body[line_end + 1:] if nxt < 0 else body[line_end + 1:nxt - 1]
            ph, pb = _split_message(part)
            _walk(ph, pb, depth + 1, out)
            pos = nxt
        return
    if ctype == 'message/rfc822':
        ih, ib = _split_message(mail_decode_body(body, encoding, ''))
        _walk(ih, ib, depth + 1, out)
        return
    if ctype == 'text/plain' and not out['plain']:
        out['plain'] = mail_decode_body(body, encoding, params.get('charset', ''))
    if ctype == 'text/html' and not out['html']:
        out['html'] = mail_decode_body(body, encoding, params.get('charset', ''))


_MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')
_MON_TITLE = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def _month_of(m: str) -> int:
    m = m[:3].lower()
    return _MONTHS.index(m) if m in _MONTHS else -1


def sha1_hex(data) -> str:
    """sha1 of bytes, or of a text's UTF-8 (a Message-ID key, as the C++ hashes its bytes)."""
    return hashlib.sha1(data if isinstance(data, bytes) else data.encode('utf-8')).hexdigest()


def _day_of(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%d')


def _is_list_ok(s: str) -> bool:
    return all(0x20 <= ord(c) < 0x7F and c not in '"\\' for c in s)


def _write_atomic(path: str, data: bytes) -> bool:
    """data to path, mode 0600 from the start (a mail can hold private text): a new temp file (O_EXCL, never one
    someone made first), then rename (follow-up review W3)."""
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    except FileExistsError:
        try:                                # a leftover of this pid's earlier crash: ours, remove it once
            os.unlink(tmp)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        except OSError:
            return False
    except OSError:
        return False
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


# ---- the header ----

def mail_header(header: str, name: str) -> str:
    """The first field of `name` (compared without case), unfolded."""
    want = name.lower() + ':'
    on, value = False, ''
    for line in header.split('\n'):
        if line.endswith('\r'):
            line = line[:-1]
        if line and line[0] in ' \t':
            if on:
                value += ' ' + line.strip(_WS)
            continue
        if on:
            break                           # the first field of the name, whole
        if line[:len(want)].lower() == want:
            on, value = True, line[len(want):].strip(_WS)
    return value if on else ''


def mail_decode_words(text: str) -> str:
    """RFC 2047 encoded words (=?charset?B|Q?...?=) to UTF-8 bytes (a byte string in and out)."""
    out, gap = [], ''
    i, n = 0, len(text)
    last_was_word = False
    while i < n:
        if text.startswith('=?', i):
            q1 = text.find('?', i + 2)
            q2 = -1 if q1 < 0 else text.find('?', q1 + 1)
            end = -1 if q2 < 0 else text.find('?=', q2 + 1)
            if end >= 0 and q2 == q1 + 2:
                charset = text[i + 2:q1].split('*', 1)[0]      # RFC 2231 language
                enc = text[q1 + 1].upper()
                payload = text[q2 + 1:end]
                data = None
                if enc == 'B':
                    data = _b64_decode(payload)
                elif enc == 'Q':
                    data = _qp_decode(payload, True)
                if data is not None:
                    if not last_was_word:
                        out.append(gap)
                    gap = ''
                    out.append(to_utf8(data, charset))
                    last_was_word = True
                    i = end + 2
                    continue
        c = text[i]
        i += 1
        if c in ' \t\r\n':
            gap += ' ' if c in '\r\n' else c
            continue
        out.append(gap)
        gap = ''
        out.append(c)
        last_was_word = False
    out.append(gap)
    return ''.join(out)


def mail_decode_body(body: str, encoding: str, charset: str) -> str:
    """A body in its transfer encoding to bytes, then the charset to UTF-8 (byte strings)."""
    e = (encoding or '').strip(_WS).lower()
    if e == 'base64':
        data = _b64_decode(body)
    elif e == 'quoted-printable':
        data = _qp_decode(body, False)
    else:
        data = body
    return to_utf8(data, charset)


_DROP = re.compile(r'<(script|style|head|title)\b[^>]*>.*?</\1\s*>', re.IGNORECASE)
_COMMENTS = re.compile(r'<!--.*?-->')
_BLOCKS = re.compile(r'<\s*(br|/p|/div|/tr|/li|/h[1-6]|/table|p|div|tr|li|h[1-6])\b[^>]*>', re.IGNORECASE)
_CELLS = re.compile(r'<\s*/?t[dh]\b[^>]*>', re.IGNORECASE)
_TAGS = re.compile(r'<[^>]*>')


def mail_html_text(html_text: str) -> str:
    """HTML (text) to plain text: no script / style, block tags to new lines, entities decoded, blank runs to one
    space, blank lines dropped."""
    flat = html_text.replace('\r', ' ').replace('\n', ' ')
    flat = _COMMENTS.sub(' ', flat)
    flat = _DROP.sub(' ', flat)
    flat = _BLOCKS.sub('\n', flat)
    flat = _CELLS.sub(' ', flat)
    flat = _TAGS.sub('', flat)
    flat = html.unescape(flat)
    out = []
    for line in flat.split('\n'):
        t = re.sub(r'[ \t\xa0]+', ' ', line).strip(_WS)
        if t:
            out.append(t + '\n')
    return ''.join(out)


_ZONES = {'ut': 0, 'utc': 0, 'gmt': 0, 'z': 0, 'est': -300, 'edt': -240, 'cst': -360, 'cdt': -300, 'mst': -420,
          'mdt': -360, 'pst': -480, 'pdt': -420}


def _leading_int(s: str) -> int:
    m = re.match(r'\s*([+-]?\d+)', s)
    return int(m.group(1)) if m else 0


def mail_parse_date(text: str):
    """RFC 5322 Date ("Tue, 2 Dec 2026 08:15:00 -0500", obsolete zones too) or IMAP INTERNALDATE
    ("02-Dec-2026 13:15:00 +0000") as Unix seconds, None when it does not parse."""
    text = (text or '').split('(', 1)[0].replace(',', ' ')
    w = text.split()
    if not w:
        return None
    if '-' in w[0] and len(w[0]) >= 9 and w[0][0].isdigit():
        m = re.match(r'(\d+)-([A-Za-z]{1,3})-(\d+)', w[0])          # INTERNALDATE: dd-Mon-yyyy hh:mm:ss +zzzz
        if not m:
            return None
        day, mon, year = int(m.group(1)), _month_of(m.group(2)), int(m.group(3))
        i = 1
    else:
        i = 0 if w[0][0].isdigit() else 1                           # the day name
        if i + 2 >= len(w):
            return None
        day, mon, year = _leading_int(w[i]), _month_of(w[i + 1]), _leading_int(w[i + 2])
        if year < 50:
            year += 2000
        elif year < 1000:
            year += 1900
        i += 3
    if mon < 0 or day < 1 or day > 31 or year < 1970 or i >= len(w):
        return None
    m = re.match(r'(\d+):(\d+)(?::(\d+))?', w[i])
    if not m:
        return None
    hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    zone = w[i + 1] if i + 1 < len(w) else ''
    offset = 0                                                      # minutes east of UTC
    if zone and zone[0] in '+-' and len(zone) >= 5:
        v = _leading_int(zone[1:5])
        offset = (v // 100) * 60 + v % 100
        if zone[0] == '-':
            offset = -offset
    elif zone:
        offset = _ZONES.get(zone.lower(), 0)
    try:
        t = calendar.timegm((year, mon + 1, day, hh, mm, ss, 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    return float(t - offset * 60)


class MailMessage:
    """One message, parsed (text fields, UTF-8 decoded)."""

    __slots__ = ('message_id', 'from_', 'from_name', 'from_addr', 'subject', 'date', 'ts', 'text', 'list_id')

    def __init__(self):
        self.message_id = ''        # Message-ID without < > ('' when none)
        self.from_ = ''             # the From: header, encoded words decoded
        self.from_name = ''         # its display name ('' when none)
        self.from_addr = ''         # its address, lower case
        self.subject = ''           # encoded words decoded
        self.date = ''              # the Date: header as sent
        self.ts = None              # Date: as Unix seconds (None when it does not parse)
        self.text = ''              # the first text/plain part, else the first text/html part as text
        self.list_id = ''           # List-Id ('' when none)

    def as_dict(self) -> dict:
        return {'message_id': self.message_id, 'from': self.from_, 'from_name': self.from_name,
                'from_addr': self.from_addr, 'subject': self.subject, 'date': self.date, 'ts': self.ts,
                'list_id': self.list_id, 'text': self.text}


def parse_mail(raw) -> MailMessage:
    """The whole message (header, blank line, body; CR LF or LF), as bytes or a byte string."""
    if isinstance(raw, (bytes, bytearray)):
        raw = _s(bytes(raw))
    m = MailMessage()
    header, body = _split_message(raw)
    mid = mail_header(header, 'Message-ID').strip(_WS)
    if mid.startswith('<'):
        mid = mid[1:]
    if mid.endswith('>'):
        mid = mid[:-1]
    m.message_id = _text(mid)
    m.from_ = _text(mail_decode_words(mail_header(header, 'From'))).strip(_WS)
    lt, gt = m.from_.rfind('<'), m.from_.rfind('>')
    if lt >= 0 and gt > lt:
        m.from_addr = m.from_[lt + 1:gt].strip(_WS).lower()
        m.from_name = m.from_[:lt].strip(_WS)
        if len(m.from_name) >= 2 and m.from_name[0] == '"' and m.from_name[-1] == '"':
            m.from_name = m.from_name[1:-1]
    else:
        m.from_addr = m.from_.lower()
    m.subject = _text(mail_decode_words(mail_header(header, 'Subject'))).strip(_WS)
    m.date = _text(mail_header(header, 'Date'))
    m.ts = mail_parse_date(m.date)
    m.list_id = _text(mail_header(header, 'List-Id')).strip(_WS)
    texts = {'plain': '', 'html': ''}
    _walk(header, body, 0, texts)
    if texts['plain'].strip(_WS):
        m.text = _text(texts['plain'].replace('\r', ''))
    elif texts['html']:
        m.text = mail_html_text(_text(texts['html']))
    return m


# ---- rules ----

class MailRule:
    """A rule of the email API's settings ("rules": a list of these objects). A message matches when every test the
    rule sets matches (case is ignored): from (a substring of the From name or address), subject (a substring),
    subject_regex, list_id, senders (any one of: a From name or address substring, or "list-id:<text>"). The other
    fields say what the item is."""

    def __init__(self, **kw):
        self.name = ''
        self.from_ = self.subject = self.subject_regex = self.list_id = ''
        self.senders = []
        self.kind = 'news'
        self.publisher = ''
        self.symbols = []
        self.cashtags = True
        self.exchange_tickers = True
        self.subject_tickers = False
        self.body_tickers = True
        self.enabled = True
        self.format = ''              # "benzinga": Benzinga's watch list alerts
        self.mailbox = ''             # the folder / Gmail label to search ('' = the API's "mailbox")
        self.gmail_raw = ''           # Gmail only: the X-GM-RAW search instead of FROM / SUBJECT
        for k, v in kw.items():
            setattr(self, k, v)


def mail_rules(settings) -> list:
    """settings["rules"] as MailRule; a disabled rule and a rule with no test are skipped."""
    out = []
    if not isinstance(settings, dict) or not isinstance(settings.get('rules'), list):
        return out

    def text(o, k):
        v = o.get(k)
        return v if isinstance(v, str) else ''

    def flag(o, k, d):
        v = o.get(k)
        if v is None:
            return d
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return v != 0
        return d

    for n, r in enumerate(settings['rules'], 1):
        if not isinstance(r, dict):
            continue
        m = MailRule()
        m.name = text(r, 'name') or f"rule {n}"
        m.from_ = text(r, 'from')
        m.subject = text(r, 'subject')
        m.subject_regex = text(r, 'subject_regex')
        m.list_id = text(r, 'list_id')
        m.gmail_raw = text(r, 'gmail_raw')
        m.mailbox = text(r, 'mailbox')
        m.format = text(r, 'format')
        if text(r, 'kind'):
            m.kind = text(r, 'kind')
        m.publisher = text(r, 'publisher')
        if isinstance(r.get('senders'), list):
            m.senders = [x.strip(_WS) for x in r['senders'] if isinstance(x, str) and x.strip(_WS)]
        if isinstance(r.get('symbols'), list):
            m.symbols = [s for s in r['symbols'] if isinstance(s, str)]
        m.cashtags = flag(r, 'cashtags', True)
        m.exchange_tickers = flag(r, 'exchange_tickers', True)
        m.subject_tickers = flag(r, 'subject_tickers', False)
        m.body_tickers = flag(r, 'body_tickers', True)
        m.enabled = flag(r, 'enabled', True)
        if not m.enabled:
            continue
        if not (m.from_ or m.subject or m.subject_regex or m.list_id or m.gmail_raw or m.senders):
            continue                        # a rule with no test would take every message
        out.append(m)
    return out


def mail_rule_matches(rule: MailRule, m: MailMessage) -> bool:
    if rule.from_ and not _contains_ci(m.from_, rule.from_) and not _contains_ci(m.from_addr, rule.from_):
        return False
    if rule.subject and not _contains_ci(m.subject, rule.subject):
        return False
    if rule.list_id and not _contains_ci(m.list_id, rule.list_id):
        return False
    if rule.senders:
        hit = False
        for x in rule.senders:
            if x.lower().startswith('list-id:'):
                hit = hit or _contains_ci(m.list_id, x[8:].strip(_WS))
            else:
                hit = hit or _contains_ci(m.from_, x) or _contains_ci(m.from_addr, x)
        if not hit:
            return False
    if rule.subject_regex:
        try:
            if not re.search(rule.subject_regex, m.subject, re.IGNORECASE):
                return False
        except re.error:
            return False
    return True


def mail_search_criteria(rule: MailRule, since: float) -> str:
    """The IMAP SEARCH criteria of a rule (since: Unix seconds; the server compares the day only). '' = a value
    cannot be sent as a quoted string (8-bit or control characters): the rule then searches SINCE only and matches
    locally."""
    d = datetime.datetime.fromtimestamp(since, datetime.timezone.utc)
    c = f"SINCE {d.day}-{_MON_TITLE[d.month - 1]}-{d.year}"
    if rule.gmail_raw:
        if not _is_list_ok(rule.gmail_raw):
            return ''
        return f'{c} X-GM-RAW "{rule.gmail_raw}"'
    for key, value in (('FROM', rule.from_), ('SUBJECT', rule.subject)):
        if not value:
            continue
        if not _is_list_ok(value):
            return ''
        c += f' {key} "{value}"'
    if rule.senders:
        keys = []                           # OR a (OR b (OR c d)): IMAP's OR takes two keys
        for x in rule.senders:
            lid = x.lower().startswith('list-id:')
            v = x[8:].strip(_WS) if lid else x
            if not _is_list_ok(v):
                return ''
            keys.append(f'HEADER List-Id "{v}"' if lid else f'FROM "{v}"')
        tree = keys[-1]
        for i in range(len(keys) - 2, -1, -1):
            tree = f"OR {keys[i]} " + (tree if i + 2 == len(keys) else f"({tree})")
        c += ' ' + (f"({tree})" if len(keys) > 1 else tree)
    return c


_CASHTAG = re.compile(r'(?<![A-Za-z0-9$])\$([A-Z]{1,5}(?:\.[A-Z])?)(?![A-Za-z0-9])')


def mail_cashtags(text: str) -> list:
    """$XYZ cash tags (1 to 5 letters, an optional .A class), in order, no repeats."""
    out = []
    for g in _CASHTAG.finditer(text or ''):
        if g.group(1) not in out:
            out.append(g.group(1))
    return out


# ---- the spool ----

class MailSpool:
    """The spool and the seen list of a folder (prod: <news>/email): spool/YYYY-MM-DD/<sha1 of the key>.eml (the raw
    message, written once) and seen.json ({"seen": {key: {"ts", "item"}}}: each message read, its time and its item,
    null when it made none; kept keep_days). The file format is prod's."""

    def __init__(self, folder: str, keep_days: int = 30, clock=None):
        self.dir = folder
        self.keep_days = keep_days
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self._seen = {}
        self._dirty = False
        try:
            with open(os.path.join(folder, 'seen.json'), 'rb') as handle:
                doc = json.loads(handle.read().decode('utf-8'))
        except (OSError, ValueError):
            return
        if isinstance(doc, dict) and isinstance(doc.get('seen'), dict):
            for k, v in doc['seen'].items():
                if isinstance(v, dict) and isinstance(v.get('ts'), (int, float)) and not isinstance(v['ts'], bool):
                    self._seen[k] = (float(v['ts']), v.get('item'))

    def _now(self) -> float:
        return self.clock().timestamp()

    def seen(self, key: str) -> bool:
        return key in self._seen

    def item(self, key: str):
        """The item it made (None: none)."""
        return self._seen.get(key, (0, None))[1]

    def mark(self, key: str, ts: float, item) -> None:
        self._seen[key] = (ts, item)
        self._dirty = True

    def save(self) -> None:
        """seen.json (atomic replace); drops keys older than keep_days."""
        cut = self._now() - self.keep_days * 86400.0
        old = [k for k, (ts, _) in self._seen.items() if ts < cut]
        for k in old:
            del self._seen[k]
            self._dirty = True
        if not self._dirty:
            return
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        doc = {'seen': {k: {'ts': ts, 'item': item} for k, (ts, item) in sorted(self._seen.items())}}
        if _write_atomic(os.path.join(self.dir, 'seen.json'),
                         json.dumps(doc, indent=1, ensure_ascii=False).encode('utf-8')):
            self._dirty = False

    def spool(self, key: str, raw: bytes, ts: float) -> str:
        """The raw message to spool/<day>/<sha1>.eml, once; its path ('' = failed)."""
        d = os.path.join(self.dir, 'spool', _day_of(ts))
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, sha1_hex(key) + '.eml')
        if os.path.exists(path):
            return path                     # written once
        if not _write_atomic(path, raw):    # 0600 (follow-up review W3; was 0640 after a default-umask write)
            return ''
        return path

    def prune(self) -> int:
        """Spool days older than keep_days removed; returns the days removed."""
        sd = os.path.join(self.dir, 'spool')
        cut = _day_of(self._now() - self.keep_days * 86400.0)
        try:
            names = os.listdir(sd)
        except OSError:
            return 0
        old = [n for n in names if len(n) == 10 and n[4] == '-' and n < cut]
        for n in old:
            p = os.path.join(sd, n)
            try:
                for f in os.listdir(p):
                    os.unlink(os.path.join(p, f))
                os.rmdir(p)
            except OSError:
                pass
        return len(old)

    @staticmethod
    def key_of(m: MailMessage, raw: bytes) -> str:
        """The Message-ID, else sha1: of the bytes."""
        return m.message_id or 'sha1:' + hashlib.sha1(raw).hexdigest()
