# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""email: e-mail as a news source, read from message files only (this twin opens no mail server).

The parts: the RFC 5322 header, the MIME text (RFC 2045-2047), the dates, the from / subject rules, the IMAP search
criteria (as the engine sends them), the spool / seen list, and one poll over a MailBox. The only MailBox here is
RecordedMailBox: a folder of recorded messages, <dir>/<mailbox>/<n>.eml, which models the server's SEARCH, STORE
and MOVE on the folder.

Files (under the news root $OSA_PUBLIC_DATA/news/email):
  api_settings.json            the rules and the mailbox settings
  spool/<UTC day>/<sha1 of the Message-ID>.eml   each message read, written once
  seen.json                    {"seen": {message id: {"ts", "item"}}} (indent 1): a message read is never read
                               again; its item (null when it made none) is given again on later polls

The message text is handled as bytes (a str holding one character per byte, "b-text") where the engine works on
bytes, and as text where it works on text."""
import calendar as _pycal
import json
import math
import os
import re
import shutil

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.item import Item, When, from_line, html_unescape, make_item, sha1_hex, to_line, upper
from osa.data.news.sources import exchange_tickers

_WS = " \t\n\v\f\r"


def _b(s):
    """text -> b-text (UTF-8 bytes, one character each)"""
    return s.encode("utf-8", "surrogateescape").decode("latin-1")


def _u(b):
    """b-text -> text"""
    return b.encode("latin-1").decode("utf-8", "replace")


def _lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def _trim(s):
    return s.strip(_WS)


def _contains_ci(hay, needle):
    return not needle or _lower(needle) in _lower(hay)


_CP1252 = [0x20AC, 0, 0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021, 0x02C6, 0x2030, 0x0160, 0x2039, 0x0152, 0,
           0x017D, 0, 0, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2013, 0x2014, 0x02DC, 0x2122, 0x0161, 0x203A,
           0x0153, 0, 0x017E, 0x0178]


def _to_utf8(b, charset):
    cs = _lower(_trim(charset))
    if cs not in ("iso-8859-1", "iso8859-1", "latin1", "latin-1", "l1", "windows-1252", "cp1252", "x-cp1252"):
        return b
    out = []
    for c in b:
        cp = ord(c)
        if 0x80 <= cp < 0xA0 and _CP1252[cp - 0x80]:
            cp = _CP1252[cp - 0x80]
        out.append(_b(chr(cp)))
    return "".join(out)


_B64 = {c: i for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")}


def _b64(text):
    """base64 (white space skipped, a short tail padded); "" when the text is not base64"""
    clean = "".join(c for c in text if c not in _WS)
    clean += "=" * (-len(clean) % 4)
    out = []
    for i in range(0, len(clean), 4):
        v, pad = [0, 0, 0, 0], 0
        for k in range(4):
            c = clean[i + k]
            if c == "=":
                pad += 1
            else:
                if pad or c not in _B64:
                    return ""
                v[k] = _B64[c]
        n = (v[0] << 18) | (v[1] << 12) | (v[2] << 6) | v[3]
        out.append(chr((n >> 16) & 0xFF))
        if pad < 2:
            out.append(chr((n >> 8) & 0xFF))
        if pad < 1:
            out.append(chr(n & 0xFF))
    return "".join(out)


def _hexval(c):
    return int(c, 16) if c in "0123456789abcdefABCDEF" else -1


def _qp(text, header):
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if header and c == "_":
            out.append(" ")
        elif c == "=":
            if i + 2 < n and text[i + 1] == "\r" and text[i + 2] == "\n":
                i += 2
            elif i + 1 < n and text[i + 1] == "\n":
                i += 1
            elif i + 2 < n and _hexval(text[i + 1]) >= 0 and _hexval(text[i + 2]) >= 0:
                out.append(chr(_hexval(text[i + 1]) * 16 + _hexval(text[i + 2])))
                i += 2
            else:
                out.append(c)
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _content_type(value, params):
    semi = value.find(";")
    typ = _lower(_trim(value if semi < 0 else value[:semi]))
    p = semi
    while 0 <= p < len(value):
        start = p + 1
        eq = value.find("=", start)
        if eq < 0:
            break
        name = _lower(_trim(value[start:eq]))
        v = eq + 1
        while v < len(value) and value[v] in _WS:
            v += 1
        if v < len(value) and value[v] == '"':
            q = v + 1
            val = []
            while q < len(value) and value[q] != '"':
                if value[q] == "\\" and q + 1 < len(value):
                    q += 1
                val.append(value[q])
                q += 1
            val = "".join(val)
            p = value.find(";", q)
        else:
            q = value.find(";", v)
            val = _trim(value[v:] if q < 0 else value[v:q])
            p = q
        params[name] = val
    return typ


def _split_message(raw):
    a, b = raw.find("\r\n\r\n"), raw.find("\n\n")
    if a >= 0 and (b < 0 or a < b):
        return raw[:a + 2], raw[a + 4:]
    if b >= 0:
        return raw[:b + 1], raw[b + 2:]
    return raw, ""


def _header(header, name):
    want = _lower(name) + ":"
    value, on = "", False
    lines = header.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if line.endswith("\r"):
            line = line[:-1]
        if line and line[0] in " \t":
            if on:
                value += " " + _trim(line)
            continue
        if on:
            break
        if _lower(line[:len(want)]) == want:
            on = True
            value = _trim(line[len(want):])
    return value if on else ""


def mail_header(header, name):
    return _u(_header(_b(header), name))


def _decode_body(body, encoding, charset):
    e = _lower(_trim(encoding))
    if e == "base64":
        b = _b64(body)
    elif e == "quoted-printable":
        b = _qp(body, False)
    else:
        b = body
    return _to_utf8(b, charset)


def mail_decode_body(body, encoding, charset):
    return _u(_decode_body(_b(body), encoding, charset))


def _walk(header, body, depth, out):
    if depth > 8:
        return
    params = {}
    ctv = _header(header, "Content-Type")
    typ = _content_type(ctv, params) if ctv else "text/plain"
    if _lower(_header(header, "Content-Disposition")).startswith("attachment"):
        return
    encoding = _header(header, "Content-Transfer-Encoding")
    if typ.startswith("multipart/"):
        boundary = params.get("boundary", "")
        if not boundary:
            return
        delim = "--" + boundary
        pos = body.find(delim)
        while pos >= 0:
            line_end = body.find("\n", pos)
            if body[pos + len(delim):pos + len(delim) + 2] == "--" or line_end < 0:
                break
            nxt = body.find(delim, line_end + 1)
            part = body[line_end + 1:] if nxt < 0 else body[line_end + 1:nxt]
            ph, pb = _split_message(part)
            _walk(ph, pb, depth + 1, out)
            pos = nxt
        return
    if typ == "message/rfc822":
        ih, ib = _split_message(_decode_body(body, encoding, ""))
        _walk(ih, ib, depth + 1, out)
        return
    if typ == "text/plain" and not out["plain"]:
        out["plain"] = _decode_body(body, encoding, params.get("charset", ""))
    if typ == "text/html" and not out["html"]:
        out["html"] = _decode_body(body, encoding, params.get("charset", ""))


def _decode_words(text):
    out, gap = [], ""
    i, n = 0, len(text)
    last_word = False
    while i < n:
        if text.startswith("=?", i):
            q1 = text.find("?", i + 2)
            q2 = -1 if q1 < 0 else text.find("?", q1 + 1)
            end = -1 if q2 < 0 else text.find("?=", q2 + 1)
            if end >= 0 and q2 == q1 + 2:
                charset = text[i + 2:q1]
                star = charset.find("*")
                if star >= 0:
                    charset = charset[:star]
                enc = text[q1 + 1].upper()
                payload = text[q2 + 1:end]
                ok = True
                if enc == "B":
                    b = _b64(payload)
                elif enc == "Q":
                    b = _qp(payload, True)
                else:
                    ok = False
                if ok:
                    if not last_word:
                        out.append(gap)
                    gap = ""
                    out.append(_to_utf8(b, charset))
                    last_word = True
                    i = end + 2
                    continue
        c = text[i]
        i += 1
        if c in " \t\r\n":
            gap += " " if c in "\r\n" else c
            continue
        out.append(gap)
        gap = ""
        out.append(c)
        last_word = False
    out.append(gap)
    return "".join(out)


def mail_decode_words(text):
    return _u(_decode_words(_b(text)))


_IA = re.I | re.A
_DROP = re.compile(r"<(script|style|head|title)\b[^>]*>.*?</\1\s*>", _IA)
_COMMENTS = re.compile(r"<!--.*?-->", re.A)
_BLOCKS = re.compile(r"<\s*(br|/p|/div|/tr|/li|/h[1-6]|/table|p|div|tr|li|h[1-6])\b[^>]*>", _IA)
_CELLS = re.compile(r"<\s*/?t[dh]\b[^>]*>", _IA)
_TAGS = re.compile(r"<[^>]*>", re.A)


def _html_text(html):
    flat = html.replace("\n", " ").replace("\r", " ")
    flat = _COMMENTS.sub(" ", flat)
    flat = _DROP.sub(" ", flat)
    flat = _BLOCKS.sub("\n", flat)
    flat = _CELLS.sub(" ", flat)
    flat = _TAGS.sub("", flat)
    flat = _b(html_unescape(flat.encode("latin-1").decode("utf-8", "replace")))
    out = []
    lines = flat.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        t, sp = [], False
        for c in line:
            if c in " \t\xa0":
                sp = bool(t)
            else:
                if sp:
                    t.append(" ")
                sp = False
                t.append(c)
        u = []
        for k, c in enumerate(t):
            if c == "\xc2" and (k + 1 == len(t) or t[k + 1] == " "):
                continue
            u.append(c)
        s = _trim("".join(u))
        if s:
            out.append(s + "\n")
    return "".join(out)


def mail_html_text(html):
    return _u(_html_text(_b(html)))


_MON3 = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _month(m):
    l = _lower(m[:3])
    return _MON3.index(l) if l in _MON3 else -1


def _atoi(s):
    m = re.match(r"[ \t\n\v\f\r]*([+-]?\d+)", s)
    return int(m.group(1)) if m else 0


_MAIL_ZONES = {"ut": 0, "utc": 0, "gmt": 0, "z": 0, "est": -300, "edt": -240, "cst": -360, "cdt": -300, "mst": -420,
               "mdt": -360, "pst": -480, "pdt": -420}


def mail_parse_date(text):
    """A Date header -> UTC seconds (a float), None when not a date"""
    paren = text.find("(")
    if paren >= 0:
        text = text[:paren]
    w = text.replace(",", " ").split()
    if not w:
        return None
    i = 0
    if "-" in w[0] and len(w[0]) >= 9 and w[0][0].isdigit() and w[0][0] < "\x80":
        m = re.match(r"\s*([+-]?\d+)-([A-Za-z]{1,3})-\s*([+-]?\d+)", w[0])
        if not m:
            return None
        day, mon, year = int(m.group(1)), _month(m.group(2)), int(m.group(3))
        i = 1
    else:
        if not ("0" <= w[0][0] <= "9"):
            i = 1
        if i + 2 >= len(w):
            return None
        day, mon, year = _atoi(w[i]), _month(w[i + 1]), _atoi(w[i + 2])
        if year < 50:
            year += 2000
        elif year < 1000:
            year += 1900
        i += 3
    if mon < 0 or day < 1 or day > 31 or year < 1970 or i >= len(w):
        return None
    m = re.match(r"\s*([+-]?\d+):\s*([+-]?\d+)(?::\s*([+-]?\d+))?", w[i])
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    ss = int(m.group(3)) if m.group(3) is not None else 0
    zone = w[i + 1] if i + 1 < len(w) else ""
    offset = 0
    if zone and zone[0] in "+-" and len(zone) >= 5:
        v = _atoi(zone[1:5])
        offset = (v // 100) * 60 + v % 100
        if zone[0] == "-":
            offset = -offset
    elif zone:
        offset = _MAIL_ZONES.get(_lower(zone), 0)
    try:
        t = _pycal.timegm((year, mon + 1, 1, hh, mm, ss, 0, 0, 0)) + (day - 1) * 86400
    except (ValueError, OverflowError):
        return None
    return float(t) - offset * 60.0


class MailMessage:
    def __init__(self):
        self.message_id = ""
        self.from_ = self.from_name = self.from_addr = ""
        self.subject = self.date = ""
        self.ts = None
        self.text = ""
        self.list_id = ""


def parse_mail(raw):
    """raw: the message's bytes (or text); the fields as text"""
    rb = raw.decode("latin-1") if isinstance(raw, bytes) else _b(raw)
    header, body = _split_message(rb)
    m = MailMessage()
    mid = _trim(_header(header, "Message-ID"))
    if mid.startswith("<"):
        mid = mid[1:]
    if mid.endswith(">"):
        mid = mid[:-1]
    frm = _trim(_decode_words(_header(header, "From")))
    lt, gt = frm.rfind("<"), frm.rfind(">")
    if lt >= 0 and gt > lt:
        addr = _lower(_trim(frm[lt + 1:gt]))
        name = _trim(frm[:lt])
        if len(name) >= 2 and name[0] == '"' and name[-1] == '"':
            name = name[1:-1]
    else:
        addr, name = _lower(frm), ""
    subject = _trim(_decode_words(_header(header, "Subject")))
    date = _header(header, "Date")
    t = {"plain": "", "html": ""}
    _walk(header, body, 0, t)
    if _trim(t["plain"]):
        text = t["plain"].replace("\r", "")
    elif t["html"]:
        text = _html_text(t["html"])
    else:
        text = ""
    m.message_id, m.from_, m.from_addr, m.from_name = _u(mid), _u(frm), _u(addr), _u(name)
    m.subject, m.date = _u(subject), _u(date)
    m.ts = mail_parse_date(m.date)
    m.list_id = _u(_trim(_header(header, "List-Id")))
    m.text = _u(text)
    return m


# ---------------- rules ----------------
class MailRule:
    def __init__(self):
        self.name = self.from_ = self.subject = self.subject_regex = self.list_id = ""
        self.senders = []          # a From name / address substring, or "list-id:<text>"
        self.kind = "news"
        self.publisher = ""
        self.symbols = []
        self.cashtags = self.exchange_tickers = self.body_tickers = self.enabled = True
        self.subject_tickers = False
        self.format = ""
        self.mailbox = self.gmail_raw = ""


def _flag(o, k, d):
    v = o.get(k)
    if k not in o or v is None:
        return d
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return d


def mail_rules(settings):
    out = []
    if not isinstance(settings, dict) or not isinstance(settings.get("rules"), list):
        return out
    s = lambda o, k: o[k] if isinstance(o.get(k), str) else ""
    for n, r in enumerate(settings["rules"], 1):
        if not isinstance(r, dict):
            continue
        m = MailRule()
        m.name = s(r, "name") or "rule %d" % n
        m.from_ = s(r, "from")
        m.subject = s(r, "subject")
        m.subject_regex = s(r, "subject_regex")
        m.list_id = s(r, "list_id")
        m.gmail_raw = s(r, "gmail_raw")
        m.mailbox = s(r, "mailbox")
        m.format = s(r, "format")
        if s(r, "kind"):
            m.kind = s(r, "kind")
        m.publisher = s(r, "publisher")
        if isinstance(r.get("senders"), list):
            m.senders = [_trim(x) for x in r["senders"] if isinstance(x, str) and _trim(x)]
        if isinstance(r.get("symbols"), list):
            m.symbols = [x for x in r["symbols"] if isinstance(x, str)]
        m.cashtags = _flag(r, "cashtags", True)
        m.exchange_tickers = _flag(r, "exchange_tickers", True)
        m.subject_tickers = _flag(r, "subject_tickers", False)
        m.body_tickers = _flag(r, "body_tickers", True)
        m.enabled = _flag(r, "enabled", True)
        if not m.enabled:
            continue
        if not (m.from_ or m.subject or m.subject_regex or m.list_id or m.gmail_raw or m.senders):
            continue
        out.append(m)
    return out


def mail_rule_matches(rule, m):
    if rule.from_ and not _contains_ci(m.from_, rule.from_) and not _contains_ci(m.from_addr, rule.from_):
        return False
    if rule.subject and not _contains_ci(m.subject, rule.subject):
        return False
    if rule.list_id and not _contains_ci(m.list_id, rule.list_id):
        return False
    if rule.senders:
        hit = False
        for x in rule.senders:
            if _lower(x).startswith("list-id:"):
                hit = hit or _contains_ci(m.list_id, _trim(x[8:]))
            else:
                hit = hit or _contains_ci(m.from_, x) or _contains_ci(m.from_addr, x)
        if not hit:
            return False
    if rule.subject_regex:
        try:
            if not re.search(rule.subject_regex, m.subject, re.I):
                return False
        except re.error:
            return False
    return True


def _list_ok(s):
    return all(0x20 <= ord(c) < 0x7F and c not in '"\\' for c in _b(s))


_MON_CAP = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def mail_search_criteria(rule, since):
    t = int(since)
    d = cal.civil_from_days(t // 86400)
    c = "SINCE %d-%s-%d" % (d.d, _MON_CAP[d.m - 1], d.y)
    if rule.gmail_raw:
        if not _list_ok(rule.gmail_raw):
            return ""
        return c + ' X-GM-RAW "' + rule.gmail_raw + '"'
    for key, v in (("FROM", rule.from_), ("SUBJECT", rule.subject)):
        if not v:
            continue
        if not _list_ok(v):
            return ""
        c += " " + key + ' "' + v + '"'
    if rule.senders:
        keys = []
        for x in rule.senders:
            lid = _lower(x).startswith("list-id:")
            v = _trim(x[8:]) if lid else x
            if not _list_ok(v):
                return ""
            keys.append('HEADER List-Id "' + v + '"' if lid else 'FROM "' + v + '"')
        tree = keys[-1]
        for i in range(len(keys) - 2, -1, -1):
            tree = "OR " + keys[i] + " " + (tree if i + 2 == len(keys) else "(" + tree + ")")
        c += " " + ("(" + tree + ")" if len(keys) > 1 else tree)
    return c


_CASHTAG = re.compile(r"(?<![A-Za-z0-9$])\$([A-Z]{1,5}(?:\.[A-Z])?)(?![A-Za-z0-9])")


def mail_cashtags(text):
    out = []
    for m in _CASHTAG.finditer(text):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


# ---------------- the spool ----------------
def _day_of(ts):
    return cal.iso(cal.civil_from_days(int(ts) // 86400))


class MailSpool:
    def __init__(self, email_dir, keep_days=30):
        self.dir = email_dir
        self.keep_days = keep_days
        self._seen = {}
        self._dirty = False
        text = json_io.read_text(email_dir + "/seen.json")
        if text is None:
            return
        try:
            doc = json.loads(text)
        except ValueError:
            return
        if isinstance(doc, dict) and isinstance(doc.get("seen"), dict):
            for k, v in doc["seen"].items():
                if isinstance(v, dict) and isinstance(v.get("ts"), (int, float)) and not isinstance(v.get("ts"), bool):
                    self._seen[k] = (float(v["ts"]), v.get("item"))

    def seen(self, key):
        return key in self._seen

    def item(self, key):
        return self._seen[key][1] if key in self._seen else None

    def mark(self, key, ts, item):
        self._seen[key] = (float(ts), item)
        self._dirty = True

    def save(self, now):
        cut = now - self.keep_days * 86400.0
        for k in [k for k, v in self._seen.items() if v[0] < cut]:
            del self._seen[k]
            self._dirty = True
        if not self._dirty:
            return True
        doc = {"seen": {k: {"ts": self._seen[k][0], "item": self._seen[k][1]} for k in sorted(self._seen)}}
        if not json_io.atomic_write(self.dir + "/seen.json", json.dumps(doc, indent=1, ensure_ascii=False))[0]:
            return False
        self._dirty = False
        return True

    def spool(self, key, raw, ts):
        path = self.dir + "/spool/" + _day_of(ts) + "/" + sha1_hex(key) + ".eml"
        if os.path.exists(path):
            return path   # written once
        if not json_io.atomic_write(path, raw)[0]:
            return ""
        try:
            os.chmod(path, 0o640)
        except OSError:
            pass
        return path

    def prune(self, now):
        sd, cut = self.dir + "/spool", _day_of(now - self.keep_days * 86400.0)
        old = []
        try:
            for e in os.scandir(sd):
                if len(e.name) == 10 and e.name[4] == "-" and e.name < cut:
                    old.append(e.path)
        except OSError:
            pass
        for p in old:
            shutil.rmtree(p, ignore_errors=True)
        return len(old)

    @staticmethod
    def key_of(m, raw):
        if m.message_id:
            return m.message_id
        return "sha1:" + sha1_hex(raw.decode("utf-8", "surrogateescape") if isinstance(raw, bytes) else raw)


# ---------------- the mailbox ----------------
class MailBox:
    def open(self, box, change):
        """(ok, err): SELECT (change) or EXAMINE"""
        raise NotImplementedError

    def search(self, criteria):
        """(ok, numbers, err)"""
        raise NotImplementedError

    def message_ids(self, nums):
        raise NotImplementedError

    def fetch(self, nums):
        raise NotImplementedError

    def message(self, n):
        """(ok, raw bytes, err)"""
        raise NotImplementedError

    def internal_date(self, n):
        return None

    def mark_seen(self, nums):
        raise NotImplementedError

    def ensure_mailbox(self, name):
        raise NotImplementedError

    def move(self, nums, to):
        raise NotImplementedError

    def close(self):
        pass


def _read_bytes(p):
    try:
        with open(p, "rb") as f:
            return f.read()
    except OSError:
        return None


def _set_text(nums):
    return ",".join(str(n) for n in nums)


class RecordedMailBox(MailBox):
    """Recorded messages: <dir>/<mailbox>/<n>.eml (n = the message number). SEARCH is modelled as the server does it
    for the criteria sent: SINCE the day (the Date header), any of the FROM / HEADER List-Id strings, every SUBJECT
    string (case-insensitive substrings). Every command is logged in ops(); STORE and MOVE change the folder the way
    the server does (a moved message leaves the mailbox)."""

    def __init__(self, d):
        self._dir = d
        self._box = ""
        self._change = False
        self._ops = []
        self._seen = {}

    def ops(self):
        return self._ops

    def seen_flags(self, box):
        return list(self._seen.get(box, []))

    def _path(self, n):
        return os.path.join(self._dir, self._box, "%d.eml" % n)

    def open(self, box, change):
        self._ops.append(("SELECT " if change else "EXAMINE ") + box)
        if not os.path.isdir(os.path.join(self._dir, box)):
            return False, "NO no such mailbox"
        self._box = box
        self._change = change
        return True, ""

    def search(self, criteria):
        self._ops.append("SEARCH " + criteria)
        frm, lid, subj = [], [], []
        since_day = ""
        p = 0
        while p < len(criteria):
            took = False
            for key, into in (('FROM "', frm), ('HEADER List-Id "', lid), ('SUBJECT "', subj)):
                if criteria.startswith(key, p):
                    q = p + len(key)
                    e = criteria.find('"', q)
                    if e >= 0:
                        into.append(criteria[q:e])
                        p = e + 1
                        took = True
                        break
            if took:
                continue
            if criteria.startswith("SINCE ", p):
                e = criteria.find(" ", p + 6)
                since_day = criteria[p + 6:] if e < 0 else criteria[p + 6:e]
                p = len(criteria) if e < 0 else e
                continue
            p += 1
        since = mail_parse_date(since_day + " 00:00:00 +0000" if since_day else "")
        nums = []
        try:
            names = os.listdir(os.path.join(self._dir, self._box))
        except OSError:
            names = []
        for n in names:
            if len(n) < 5 or not n.endswith(".eml"):
                continue
            raw = _read_bytes(os.path.join(self._dir, self._box, n))
            if raw is None:
                continue
            m = parse_mail(raw)
            if since is not None and m.ts is not None and m.ts < since:
                continue
            has = lambda hay, w: _lower(w) in _lower(hay)
            hit = not frm and not lid
            for f in frm:
                hit = hit or has(m.from_, f)
            for l in lid:
                hit = hit or has(m.list_id, l)
            for s in subj:
                hit = hit and has(m.subject, s)
            if hit:
                nums.append(int(n[:-4]))
        return True, sorted(nums), ""

    def message_ids(self, nums):
        self._ops.append("FETCH " + _set_text(nums) + " (BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        out = {}
        for n in nums:
            raw = _read_bytes(self._path(n))
            if raw is not None:
                out[n] = parse_mail(raw).message_id
        return out

    def fetch(self, nums):
        self._ops.append("FETCH " + _set_text(nums) + " (BODY.PEEK[])")
        out = {}
        for n in nums:
            raw = _read_bytes(self._path(n))
            if raw is not None:
                out[n] = raw
        return out

    def message(self, n):
        self._ops.append("FETCH %d BODY.PEEK[]" % n)
        raw = _read_bytes(self._path(n))
        return (True, raw, "") if raw is not None else (False, b"", "NO no such message")

    def mark_seen(self, nums):
        self._ops.append("STORE " + _set_text(nums) + " +FLAGS.SILENT (\\Seen)")
        if not self._change:
            return False, "NO the mailbox is read only (EXAMINE)"
        self._seen.setdefault(self._box, []).extend(nums)
        return True, ""

    def ensure_mailbox(self, name):
        d = os.path.join(self._dir, name)
        if os.path.isdir(d):
            self._ops.append('LIST "" ' + name)
            return True, ""
        self._ops.append("CREATE " + name)
        try:
            json_io._check(d)
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            return False, str(e)
        return True, ""

    def move(self, nums, to):
        self._ops.append("MOVE " + _set_text(nums) + " " + to)
        if not self._change:
            return False, "NO the mailbox is read only (EXAMINE)"
        dest = os.path.join(self._dir, to)
        nxt = 1
        try:
            for n in os.listdir(dest):
                if len(n) > 4 and n.endswith(".eml"):
                    nxt = max(nxt, int(re.match(r"\d*", n).group(0) or 0) + 1)
        except OSError:
            pass
        for n in nums:
            try:
                json_io._check(dest)
                os.rename(self._path(n), os.path.join(dest, "%d.eml" % nxt))
            except OSError as e:
                return False, "NO " + str(e)
            nxt += 1
        return True, ""


# ---------------- the poll ----------------
class EmailPoll:
    def __init__(self):
        self.ok = True
        self.error = ""
        self.items = []
        self.errors = []
        self.requests = self.new_messages = self.no_symbol = 0


def email_settings(file):
    """The email source's defaults merged under the settings file's keys (no mail server: this twin reads files)"""
    s = {"enabled": False, "poll_sec": 120, "slow_poll_sec": 900, "mailbox": "INBOX", "timeout_sec": 30,
         "lookback_hours": 48, "max_messages": 2000, "keep_days": 30, "screen_inbox": True, "mark_seen": False,
         "processed_mailbox": "", "rules": []}
    if isinstance(file, dict):
        s.update(file)
    return s


def _num(s, k, d):
    v = s.get(k)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else d


def _text(s, k, d):
    return s[k] if isinstance(s.get(k), str) else d


_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw)\s*:\s*)+", re.I | re.A)


def _strip_prefixes(s):
    return _PREFIX.sub("", s, count=1).strip(_WS)


def _listed(prod_news):
    out = set()
    text = json_io.read_text(prod_news + "/sec/company_tickers.json")
    if text is None:
        return out
    try:
        doc = json.loads(text)
    except ValueError:
        return out
    rows = doc.values() if isinstance(doc, dict) else doc if isinstance(doc, list) else []
    for r in rows:
        if isinstance(r, dict) and isinstance(r.get("ticker"), str):
            out.add(upper(r["ticker"]))
    return out


_COMMON = {"A", "I", "AI", "AM", "AN", "ARE", "AT", "BE", "BIG", "CEO", "CFO", "EPS", "ETF", "FDA", "FED", "FOR", "GDP",
           "IPO", "IT", "NEW", "NOW", "ON", "ONE", "OR", "PM", "SEC", "SO", "THE", "TOP", "UK", "UP", "US", "USA",
           "ALL", "CAN", "HAS", "OUT", "TV", "EU", "CPI", "PPI"}
_WORD = re.compile(r"(?<![A-Za-z0-9$.])([A-Z]{1,5})(?![A-Za-z0-9])")


def _symbols_of(r, m, listed_set):
    out = []

    def add(s):
        u = upper(s)
        if u not in out:
            out.append(u)
    for s in r.symbols:
        add(s)
    subject = _strip_prefixes(m.subject)
    texts = [subject] + ([m.text] if r.body_tickers else [])
    for t in texts:
        if r.exchange_tickers:
            for s in exchange_tickers(t):
                add(s)
        if r.cashtags:
            for s in mail_cashtags(t):
                add(s)
    if r.subject_tickers and listed_set:
        for g in _WORD.finditer(subject):
            if g.group(1) not in _COMMON and g.group(1) in listed_set:
                add(g.group(1))
    return out


# the watch list alert format: "TSLA +1: headline", the quote links' tickers, the first article link, no summary
ALERT_FORMAT = "benzinga"   # no-feeds-ok: the alert format's name in api_settings.json, not an address
_HEAD = re.compile(r"^([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)(?:\s*[+-]\d+)?:\s*(.+)$")
_QUOTE = re.compile(r"benzinga\.com/quote/([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)\b", re.A)   # no-feeds-ok: a link in a message, never fetched
_LINK = re.compile(r"(https://(?:www\.)?benzinga\.com/(?!quote/)[^\s)>\]\"]+)", re.A)   # no-feeds-ok: a link in a message, never fetched


def poll_email(settings, c, email_dir, now, read_only):
    """One poll over the mailbox c with the settings (api_settings.json) at now; read_only: never mark or move"""
    res = EmailPoll()
    rules = mail_rules(settings)
    if not rules:
        res.ok = False
        res.error = 'no rules in its api_settings.json (rules: [{"name", "from", "subject" ...}])'
        return res
    since = float(now) - _num(settings, "lookback_hours", 48) * 3600.0
    spool = MailSpool(email_dir, int(_num(settings, "keep_days", 30)))
    mailbox = _text(settings, "mailbox", "INBOX")
    processed = _text(settings, "processed_mailbox", "")
    changes = not read_only and (_flag(settings, "mark_seen", False) or bool(processed))
    if read_only:
        processed = ""
    created = False
    listed_set, listed_loaded = set(), False
    max_messages = int(max(1.0, _num(settings, "max_messages", 2000)))
    done = 0
    boxes = []
    for r in rules:
        b = r.mailbox or mailbox
        if b not in boxes:
            boxes.append(b)
    screen = _flag(settings, "screen_inbox", True)
    if screen and "INBOX" not in boxes:
        boxes.append("INBOX")

    def give_seen(item):
        if isinstance(item, dict):
            i = from_line(json.dumps(item, separators=(",", ":"), ensure_ascii=False))
            if i is not None:
                res.items.append(i)
    for box in boxes:
        change = changes and box != processed
        res.requests += 1
        ok, err = c.open(box, change)
        if not ok:
            res.errors.append((box, ("select: " if change else "examine: ") + err))
            continue
        found = {}
        for i, r in enumerate(rules):
            if (r.mailbox or mailbox) != box and not (screen and box == "INBOX"):
                continue
            criteria = mail_search_criteria(r, since) or mail_search_criteria(MailRule(), since)
            res.requests += 1
            ok, numbers, err = c.search(criteria)
            if not ok:
                res.errors.append((r.name, "search: " + err))
                continue
            for n in numbers:
                found.setdefault(n, []).append(i)
        order = sorted(found, reverse=True)   # newest first
        ids = c.message_ids(order) if order else {}
        want = []
        n_new = done
        for n in order:
            mid = ids.get(n, "")
            if mid and spool.seen(mid):
                continue
            if n_new >= max_messages:
                break
            n_new += 1
            want.append(n)
        bodies = c.fetch(want) if want else {}
        handled = []
        for n in order:
            mid = ids.get(n, "")
            if mid and spool.seen(mid):
                give_seen(spool.item(mid))
                handled.append(n)
                continue
            if done >= max_messages:
                continue
            done += 1
            if n in bodies:
                raw = bodies[n]
            else:
                res.requests += 1
                ok, raw, err = c.message(n)
                if not ok:
                    res.errors.append(("message %d" % n, "fetch: " + err))
                    continue
            m = parse_mail(raw)
            key = MailSpool.key_of(m, raw)
            if spool.seen(key):
                give_seen(spool.item(key))
                handled.append(n)
                continue
            rule = None
            for i in found[n]:
                if rules[i].gmail_raw or mail_rule_matches(rules[i], m):
                    rule = rules[i]
                    break
            if rule is None:
                continue   # the server's search is wider than the rule
            ts = m.ts or 0.0
            if not ts:
                idate = c.internal_date(n)
                if idate:
                    ts = mail_parse_date(idate) or 0.0
            if not ts:
                ts = float(now)
            res.new_messages += 1
            spool.spool(key, raw, ts)
            if rule.subject_tickers and not listed_loaded:
                listed_set = _listed(os.path.dirname(email_dir.rstrip("/")))
                listed_loaded = True
            symbols = _symbols_of(rule, m, listed_set)
            em = {"from": m.from_addr, "rule": rule.name}
            if m.message_id:
                em["message_id"] = m.message_id
            extra = {"email": em}
            title, summary, url = _strip_prefixes(m.subject), m.text, ""
            if rule.format == ALERT_FORMAT:
                g = _HEAD.search(title)
                symbols = []
                if g:
                    symbols.append(g.group(1))
                    title = g.group(2).strip(_WS)
                    for q in _QUOTE.finditer(m.text):
                        if q.group(1) not in symbols:
                            symbols.append(q.group(1))
                    l = _LINK.search(m.text)
                    if l:
                        url = l.group(1)
                summary = ""
            publisher = rule.publisher or m.from_name or m.from_addr
            item = make_item("email", title, When.at(int(math.floor(ts))), symbols, url, summary, publisher, rule.kind,
                             None, now, extra)
            if item:
                res.items.append(item)
            else:
                res.no_symbol += 1
            spool.mark(key, ts, json.loads(to_line(item)) if item else None)
            handled.append(n)
        if change and handled:
            spool.save(float(now))   # the items first: a message moved away is never read again
            res.requests += 1
            if _flag(settings, "mark_seen", False):
                ok, err = c.mark_seen(handled)
                if not ok:
                    res.errors.append((box, "mark read: " + err))
            if processed:
                ok = created
                if not created:
                    res.requests += 1
                    ok, err = c.ensure_mailbox(processed)
                    if not ok:
                        res.errors.append((box, "create " + processed + ": " + err))
                    created = ok
                if ok:
                    res.requests += 1
                    ok, err = c.move(handled, processed)
                    if not ok:
                        res.errors.append((box, "move to " + processed + ": " + err))
    c.close()
    spool.save(float(now))
    spool.prune(float(now))
    return res


def open_imap(settings, keys):
    """(None, why): this twin opens no mail server"""
    return None, "email: no user / app_password in the key store (record alerts/gmail): no connection"


def store_email_items(store, email_dir, items, now):
    """the items of one e-mail poll into the store, with the ones a failed store left in <email_dir>/pending.jsonl
    first; pending.jsonl is removed once they are stored and rewritten when the store fails (the AddStats)"""
    pending = email_dir + "/pending.jsonl"
    allv = []
    text = json_io.read_text(pending)
    if text is not None:
        for line in text.split("\n"):
            it = from_line(line) if line else None
            if it is not None:
                allv.append(it)
    allv += list(items)
    a = store.add(allv, now)
    if a.ok:
        try:
            if os.path.exists(pending) and json_io.write_allowed(pending):
                os.remove(pending)
        except OSError:
            pass
        return a
    ok, why = json_io.atomic_write(pending, "".join(to_line(i) + "\n" for i in allv))
    if not ok:
        a.error += "; pending items not kept: " + str(why)
    return a
