# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""item: one news item of the news service and its line format. The line is the stock project's store line, byte
for byte (the options and trading-tool projects read these lines): the same id, the same keys in the same order,
compact JSON with UTF-8 kept (json.dumps(separators=(',', ':'), ensure_ascii=False)):
  id, symbols, time, title, summary, url, publisher, publishers, api, apis, kind, tags, fetched, [extra],
  rating, rating_rule, rating_conf, subjects, [symbol_ratings]
The id is the first 8 bytes (hex) of SHA-1("<normalized title>|<US Eastern day of the time>"), so the same headline
from two sources on one day is one item."""
import hashlib
import json
import math
import re

from osa.calendar import market as cal

# ---------------------------------------------------------------------------------------------------------------
# When: what a source gives as a time
# ---------------------------------------------------------------------------------------------------------------
NONE, TEXT, NUMBER, TIME = "none", "text", "number", "time"


class When:
    __slots__ = ("kind", "text", "value")

    def __init__(self, kind=NONE, text="", value=0.0):
        self.kind, self.text, self.value = kind, text, value

    @staticmethod
    def of_text(t):
        return When(TEXT, t, 0.0)

    @staticmethod
    def of_number(v):
        return When(NUMBER, "", float(v))

    @staticmethod
    def at(t):
        return When(TIME, "", t)

    @staticmethod
    def from_json(v):
        if isinstance(v, str):
            return When.of_text(v)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return When.of_number(v)
        return When()


class Item:
    def __init__(self):
        self.id = ""
        self.symbols = []
        self.time = 0
        self.title = self.summary = self.url = self.publisher = ""
        self.publishers = []
        self.api = ""
        self.apis = []
        self.kind = "news"
        self.tags = []
        self.fetched = 0
        self.extra = None            # None: no "extra" key
        self.rating = self.rating_rule = ""
        self.rating_conf = 0.0
        self.subjects = []
        self.symbol_ratings = None   # None: no "symbol_ratings" key
        self.time_text = ""          # the time texts as read from a line (kept when written again)
        self.fetched_text = ""
        self.source_id = ""          # the source's own article id (kept in the day's .sid file, not in the line)

    def copy(self):
        c = Item()
        for k in ("id", "time", "title", "summary", "url", "publisher", "api", "kind", "fetched", "rating", "rating_rule",
                  "rating_conf", "time_text", "fetched_text", "source_id"):
            setattr(c, k, getattr(self, k))
        for k in ("symbols", "publishers", "apis", "tags"):
            setattr(c, k, list(getattr(self, k)))
        c.extra = json.loads(json.dumps(self.extra)) if self.extra is not None else None
        c.subjects = json.loads(json.dumps(self.subjects))
        c.symbol_ratings = json.loads(json.dumps(self.symbol_ratings)) if self.symbol_ratings is not None else None
        return c


# ---------------------------------------------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------------------------------------------
def upper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def strip(s):
    return s.strip()


_ENT = {
    "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": "\xa0", "copy": "\xa9", "reg": "\xae",
    "trade": "™", "hellip": "…", "mdash": "—", "ndash": "–", "lsquo": "‘", "rsquo": "’",
    "sbquo": "‚", "ldquo": "“", "rdquo": "”", "bdquo": "„", "laquo": "\xab", "raquo": "\xbb",
    "bull": "•", "middot": "\xb7", "deg": "\xb0", "euro": "€", "pound": "\xa3", "yen": "\xa5", "cent": "\xa2",
    "sect": "\xa7", "para": "\xb6", "times": "\xd7", "divide": "\xf7", "plusmn": "\xb1", "frac12": "\xbd",
    "frac14": "\xbc", "frac34": "\xbe", "eacute": "\xe9", "Eacute": "\xc9", "egrave": "\xe8", "aacute": "\xe1",
    "agrave": "\xe0", "acirc": "\xe2", "auml": "\xe4", "ouml": "\xf6", "uuml": "\xfc", "Auml": "\xc4", "Ouml": "\xd6",
    "Uuml": "\xdc", "szlig": "\xdf", "ccedil": "\xe7", "ntilde": "\xf1", "oacute": "\xf3", "iacute": "\xed",
    "uacute": "\xfa", "ocirc": "\xf4", "ecirc": "\xea", "thinsp": " ", "ensp": " ", "emsp": " ",
    "zwnj": "‌", "zwj": "‍", "shy": "\xad", "iexcl": "\xa1", "iquest": "\xbf", "dagger": "†",
    "permil": "‰", "prime": "′", "larr": "←", "rarr": "→", "uarr": "↑", "darr": "↓"}
_BARE = ("amp", "lt", "gt", "quot", "nbsp", "copy", "reg")


def _alnum_ascii(c):
    return "a" <= c <= "z" or "A" <= c <= "Z" or "0" <= c <= "9"


def html_unescape(s):
    """Numeric references and the named entities news text uses; an unknown name is left as it is."""
    if "&" not in s:
        return s
    o = []
    i, n = 0, len(s)
    while i < n:
        if s[i] != "&":
            o.append(s[i])
            i += 1
            continue
        j = i + 1
        if j < n and s[j] == "#":
            k = j + 1
            hexa = k < n and s[k] in "xX"
            if hexa:
                k += 1
            d0 = k
            v = 0
            while k < n and k - d0 < 8 and ("0" <= s[k] <= "9" or (hexa and (s[k] in "abcdefABCDEF"))):
                v = v * (16 if hexa else 10) + int(s[k], 16)
                k += 1
            if k == d0:
                o.append(s[i])
                i += 1
                continue
            if k < n and s[k] == ";":
                k += 1
            if v == 0 or v > 0x10FFFF or 0xD800 <= v <= 0xDFFF:
                v = 0xFFFD
            o.append(chr(v))
            i = k
            continue
        k = j
        while k < n and k - j < 32 and _alnum_ascii(s[k]):
            k += 1
        name = s[j:k]
        semi = k < n and s[k] == ";"
        if name in _ENT and (semi or name in _BARE):
            o.append(_ENT[name])
            i = k + 1 if semi else k
            continue
        o.append(s[i])
        i += 1
    return "".join(o)


_TAG = re.compile(r"<[^>]+>")


def clean_text(text, limit=0):
    """Tags out, entities decoded, white space joined, at most limit characters ("..." at the end when cut)."""
    t = _TAG.sub(" ", text)
    u = " ".join(html_unescape(t).split())
    if limit and len(u) > limit:
        u = u[:limit - 3 if limit >= 3 else 0].rstrip() + "..."
    return u


_PUB = re.compile(r"\s+-\s+[^-]{2,60}$")
_NOT_AZ = re.compile(r"[^a-z0-9]+")


def normalize_title(title):
    t = html_unescape(title).lower()
    t = _PUB.sub("", t)
    return " ".join(_NOT_AZ.sub(" ", t).split())


def sha1_hex(data):
    return hashlib.sha1(data.encode("utf-8", "surrogateescape")).hexdigest()


def et_day(t):
    """the US Eastern day YYYY-MM-DD"""
    return cal.iso(cal.to_et(t).date)


def iso_utc(t):
    """YYYY-MM-DDTHH:MM:SSZ"""
    days = t // 86400
    sec = t - days * 86400
    d = cal.civil_from_days(days)
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (d.y, d.m, d.d, sec // 3600, (sec // 60) % 60, sec % 60)


def item_id(title, t):
    return sha1_hex(normalize_title(title) + "|" + et_day(t))[:16]


_SYM = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def clean_symbols(symbols):
    out = []
    for raw in symbols:
        s = upper(raw.strip()).replace("/", ".")
        if _SYM.match(s) and "\n" not in s and s not in out:
            out.append(s)
    return out


# ---------------------------------------------------------------------------------------------------------------
# times
# ---------------------------------------------------------------------------------------------------------------
def _digits(s, a, n):
    """the int of s[a:a+n] when all digits (n 0 gives 0); None otherwise"""
    if a + n > len(s):
        return None
    v = 0
    for c in s[a:a + n]:
        if not "0" <= c <= "9":
            return None
        v = v * 10 + ord(c) - 48
    return v


def _valid_ymd(y, m, d):
    if m < 1 or m > 12 or d < 1 or d > 31:
        return False
    dt = cal.Date(y, m, d)
    return cal.iso(cal.civil_from_days(cal.days_from_civil(dt))) == cal.iso(dt)


def _to_utc(y, mo, d, h, mi, s, has_off, off):
    dt = cal.Date(y, mo, d)
    if not has_off:
        return cal.from_et(dt, h * 60 + mi, s)
    return cal.days_from_civil(dt) * 86400 + h * 3600 + mi * 60 + s - off


def parse_iso(t):
    """datetime.fromisoformat after the rewrite ("Z" -> "+00:00", the first space -> "T"); a time with no offset is
    US Eastern. None when not a time."""
    y, mo, d = _digits(t, 0, 4), _digits(t, 5, 2), _digits(t, 8, 2)
    if y is None or len(t) < 10 or t[4] != "-" or mo is None or t[7] != "-" or d is None:
        return None
    if not _valid_ymd(y, mo, d):
        return None
    h = mi = s = 0
    p = 10
    has_off = False
    off = 0
    if p < len(t):
        if t[p] not in "T ":
            return None
        p += 1
        h = _digits(t, p, 2)
        if h is None:
            return None
        p += 2
        if p < len(t) and t[p] == ":":
            mi = _digits(t, p + 1, 2)
            if mi is None:
                return None
            p += 3
            if p < len(t) and t[p] == ":":
                s = _digits(t, p + 1, 2)
                if s is None:
                    return None
                p += 3
                if p < len(t) and t[p] in ".,":
                    p += 1
                    f = p
                    while p < len(t) and "0" <= t[p] <= "9":
                        p += 1
                    if p == f:
                        return None
        if p < len(t):
            if t[p] == "Z":
                has_off = True
                p += 1
            elif t[p] in "+-":
                oh = _digits(t, p + 1, 2)
                if oh is None:
                    return None
                om = 0
                q = p + 3
                if q < len(t) and t[q] == ":":
                    q += 1
                if q < len(t):
                    om = _digits(t, q, 2)
                    if om is None:
                        return None
                    q += 2
                off = (-1 if t[p] == "-" else 1) * (oh * 3600 + om * 60)
                has_off = True
                p = q
            else:
                return None
        if p != len(t) or h > 23 or mi > 59 or s > 59:
            return None
    return _to_utc(y, mo, d, h, mi, s, has_off, off)


_MON = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")


def month_of(m):
    m = lower(m)
    for i in range(12):
        if m == _MON[i] or m == _MONTH[i] or (len(m) == 4 and m == _MON[i] + "t"):
            return i + 1
    return 0


def _words(s):
    w, cur = [], ""
    for c in s:
        if c in " \t,":
            if cur:
                w.append(cur)
            cur = ""
        else:
            cur += c
    if cur:
        w.append(cur)
    return w


_ZONES = {"UT": 0, "UTC": 0, "GMT": 0, "Z": 0, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6,
          "PST": -8, "PDT": -7}


def _whole(s):
    return _digits(s, 0, len(s))


def parse_rfc822(text):
    """email.utils.parsedate_tz: "[Thu,] 11 Dec 2026 13:05[:00] [GMT|EST|-0500]" (also "Dec 11 2026" order)"""
    w = _words(text)
    if w and len(w[0]) >= 3 and not w[0][0].isdigit() and month_of(w[0]) == 0:
        w = w[1:]
    if len(w) < 3:
        return None
    mo = month_of(w[1])
    if mo:
        d = _whole(w[0])
    else:
        mo = month_of(w[0])
        if not mo:
            return None
        d = _whole(w[1])
    if d is None:
        return None
    y = _whole(w[2])
    if y is None:
        return None
    if y < 100:
        y += 1900 if y > 68 else 2000
    h = mi = s = 0
    k = 3
    if k < len(w) and ":" in w[k]:
        t = w[k]
        c1 = t.find(":")
        c2 = t.find(":", c1 + 1)
        h = _digits(t, 0, c1)
        mi = _digits(t, c1 + 1, (len(t) if c2 < 0 else c2) - c1 - 1)
        if h is None or mi is None:
            return None
        if c2 >= 0:
            s = _digits(t, c2 + 1, len(t) - c2 - 1)
            if s is None:
                return None
        k += 1
    has_off = False
    off = 0
    if k < len(w):
        z = upper(w[k])
        if z in _ZONES:
            has_off, off = True, _ZONES[z] * 3600
        elif z[0] in "+-" and len(z) == 5:
            hh, mm = _digits(z, 1, 2), _digits(z, 3, 2)
            if hh is not None and mm is not None:
                has_off, off = True, (-1 if z[0] == "-" else 1) * (hh * 3600 + mm * 60)
    if not _valid_ymd(y, mo, d) or h > 23 or mi > 59 or s > 61:
        return None
    return _to_utc(y, mo, d, h, mi, min(s, 59), has_off, off)


def _scan(t, fmt):
    """a small sscanf: fmt is a list of "d" (an int: white space, a sign, digits), a literal character, " " (any
    white space, also none) or "s" (one non-space character). Returns the list of the values read before the first
    failure (an "s" adds True)."""
    vals, i = [], 0
    for f in fmt:
        if f == "d":
            while i < len(t) and t[i].isspace():
                i += 1
            j = i
            if j < len(t) and t[j] in "+-":
                j += 1
            k = j
            while k < len(t) and "0" <= t[k] <= "9":
                k += 1
            if k == j:
                return vals
            vals.append(int(t[i:k]))
            i = k
        elif f == " ":
            while i < len(t) and t[i].isspace():
                i += 1
        elif f == "s":
            while i < len(t) and t[i].isspace():
                i += 1
            if i >= len(t):
                return vals
            vals.append(True)
            i += 1
        else:
            if i >= len(t) or t[i] != f:
                return vals
            i += 1
    return vals


def parse_strptime(t):
    """%m/%d/%Y %H:%M:%S, %m/%d/%Y, %b %d, %Y, %B %d, %Y (naive: US Eastern)"""
    a = _scan(t, ["d", "/", "d", "/", "d", " ", "d", ":", "d", ":", "d", "s"])
    b = None if len(a) == 6 else _scan(t, ["d", "/", "d", "/", "d", "s"])
    if len(a) == 6 or (b is not None and len(b) == 3):
        mo, d, y = (a if len(a) == 6 else b)[:3]
        h, mi, s = (a[3], a[4], a[5]) if len(a) == 6 else (0, 0, 0)
        if y >= 1000 and _valid_ymd(y, mo, d) and h <= 23 and mi <= 59 and s <= 59:
            return _to_utc(y, mo, d, h, mi, s, False, 0)
        return None
    w = _words(t)
    if len(w) == 3:
        mo = month_of(w[0])
        d, y = _whole(w[1]), _whole(w[2])
        if mo and d is not None and y is not None and len(w[2]) == 4 and "," in t and _valid_ymd(y, mo, d):
            return _to_utc(y, mo, d, 0, 0, 0, False, 0)
    return None


def parse_when(w):
    """The UTC time of a When (a time with no zone is US Eastern); None when not a time"""
    if w.kind == NONE:
        return None
    if w.kind == TIME:
        return int(w.value)
    if w.kind == NUMBER:
        v = w.value / 1000.0 if w.value > 1e11 else w.value
        if math.isnan(v) or math.isinf(v):
            return None
        return int(math.floor(v))
    t = w.text.strip()
    if not t:
        return None
    if len(t) >= 10 and t[0].isdigit() and t[0] < "\x80" and t[4] == "-":
        r = t.replace(" ", "T", 1)
        v = parse_iso(r)
        if v is not None:
            return v
    v = parse_rfc822(t)
    if v is not None:
        return v
    return parse_strptime(t)


# ---------------------------------------------------------------------------------------------------------------
# items
# ---------------------------------------------------------------------------------------------------------------
_KIND_RANK = {"halt": 0, "filing": 1, "press_release": 2, "analyst": 3, "news": 4}


def kind_rank(k):
    return _KIND_RANK.get(k, 9)


def make_item(api, title_in, when, symbols_in, url, summary_in, publisher, kind_in, tags, fetched, extra=None):
    """The title cleaned (400 characters at most), the summary (600), the symbols cleaned (upper case, "/" -> ".",
    ^[A-Z][A-Z0-9.-]{0,9}$, no repeats), the kind one of news|filing|press_release|analyst|halt, the tags (None:
    found in the title and summary), then rated. None when there is no title, no readable time or no symbol."""
    from osa.data.news.rating import rate, tag_text
    i = Item()
    i.title = clean_text(title_in, 400)
    t = parse_when(when)
    i.symbols = clean_symbols(symbols_in)
    if not i.title or t is None or not i.symbols:
        return None
    i.time = t
    i.kind = kind_in if kind_rank(kind_in) < 9 else "news"
    i.summary = clean_text(summary_in, 600)
    i.tags = list(tags) if tags is not None else tag_text(i.title + " " + i.summary)
    if i.kind == "halt" and "Halt" not in i.tags:
        i.tags.append("Halt")
    i.id = item_id(i.title, i.time)
    i.url = url
    i.publisher = publisher
    if publisher:
        i.publishers = [publisher]
    i.api = api
    i.apis = [api]
    i.fetched = fetched
    if isinstance(extra, dict) and extra:
        i.extra = extra
    rate(i)
    return i


def _dump(o):
    return json.dumps(o, separators=(",", ":"), ensure_ascii=False)


def to_line(i):
    """The store line (no newline)"""
    o = {"id": i.id, "symbols": i.symbols, "time": i.time_text or iso_utc(i.time), "title": i.title,
         "summary": i.summary, "url": i.url, "publisher": i.publisher, "publishers": i.publishers, "api": i.api,
         "apis": i.apis, "kind": i.kind, "tags": i.tags, "fetched": i.fetched_text or iso_utc(i.fetched)}
    if i.extra is not None:
        o["extra"] = i.extra
    o["rating"] = i.rating
    o["rating_rule"] = i.rating_rule
    o["rating_conf"] = float(i.rating_conf)
    o["subjects"] = i.subjects
    if i.symbol_ratings is not None:
        o["symbol_ratings"] = i.symbol_ratings
    return _dump(o)


def _strs(v):
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _float_hook(s):
    return float(s)


def from_line(line):
    """The Item of a store line; None when the text is not an item (no id / title / time)"""
    if any("\udc80" <= c <= "\udcff" for c in line):
        return None   # not UTF-8
    try:
        j = json.loads(line)
    except ValueError:
        return None
    if not isinstance(j, dict) or not isinstance(j.get("id"), str) or not isinstance(j.get("time"), str):
        return None
    i = Item()
    s = lambda k: j[k] if isinstance(j.get(k), str) else ""
    i.id = s("id")
    i.symbols = _strs(j.get("symbols", []))
    i.time_text = s("time")
    t = parse_iso(i.time_text)
    if t is None:
        return None
    i.time = t
    i.title = s("title")
    i.summary = s("summary")
    i.url = s("url")
    i.publisher = s("publisher")
    i.publishers = _strs(j.get("publishers", []))
    i.api = s("api")
    i.apis = _strs(j.get("apis", []))
    i.kind = s("kind")
    i.tags = _strs(j.get("tags", []))
    i.fetched_text = s("fetched")
    f = parse_iso(i.fetched_text)
    if f is not None:
        i.fetched = f
    if "extra" in j:
        i.extra = j["extra"]
    i.rating = s("rating")
    i.rating_rule = s("rating_rule")
    rc = j.get("rating_conf")
    i.rating_conf = float(rc) if isinstance(rc, (int, float)) and not isinstance(rc, bool) else 0.0
    if "subjects" in j:
        i.subjects = j["subjects"]
    if "symbol_ratings" in j:
        i.symbol_ratings = j["symbol_ratings"]
    return i


def first_hand_api(api):
    """A251: the sources that report a story's own time (the wire, the alert, the vendor's own feed). The re-listers
    (finnhub, google, nasdaq, massive, marketaux) re-list other publishers' stories, at times hours off."""
    return bool(api) and api not in ("finnhub", "google", "nasdaq", "massive", "marketaux")


def _first_hand(i):
    return any(first_hand_api(a) for a in i.apis) if i.apis else first_hand_api(i.api)


def merge(old, nw):
    """symbols / publishers / apis / tags joined, the earlier time, an empty summary / url / publisher filled, the
    stronger kind (halt > filing > press_release > analyst > news). True when old changed. A251: a re-lister's time
    never moves a first-hand time, and a first-hand time replaces a re-lister's. A280: the per-symbol ratings follow
    the joined symbols, summary and kind (the item's own rating stays)."""
    changed = False
    old_fh, new_fh = _first_hand(old), _first_hand(nw)
    for a, b in ((old.symbols, nw.symbols), (old.publishers, nw.publishers), (old.apis, nw.apis), (old.tags, nw.tags)):
        for x in b:
            if x not in a:
                a.append(x)
                changed = True
    ot = old.time_text or iso_utc(old.time)
    nt = nw.time_text or iso_utc(nw.time)
    if (nt < ot and (new_fh or not old_fh)) or (nt != ot and new_fh and not old_fh):
        old.time = nw.time
        old.time_text = nw.time_text
        changed = True
    for k in ("summary", "url", "publisher"):
        if not getattr(old, k) and getattr(nw, k):
            setattr(old, k, getattr(nw, k))
            changed = True
    if kind_rank(nw.kind) < kind_rank(old.kind):
        old.kind = nw.kind
        changed = True
    if changed and old.rating:
        from osa.data.news.rating import set_symbol_ratings
        set_symbol_ratings(old)
    return changed


_COMMON_WORDS = {"A", "AI", "ALL", "AN", "ARE", "AS", "AT", "BE", "BIG", "BY", "CAN", "CEO", "DO", "FOR", "GO", "HAS",
                 "HE", "IT", "NEW", "NOW", "OF", "ON", "ONE", "OR", "OUT", "SEE", "SO", "THE", "TO", "TWO", "UP", "US",
                 "USA", "WAS", "WE", "YOU", "ETF", "IPO", "EV", "FDA", "SEC", "Q", "U"}
_EXCHANGES = {"NASDAQ", "NYSE", "AMEX", "OTC", "NYSEAMERICAN", "CBOE", "TSX", "OTCQB", "OTCQX"}


def _alnum(c):
    return c.isascii() and c.isalnum()


def about_by_text(symbols, title, sym):
    """A257: whether an item with no subjects is about sym rather than a passing mention: its only symbol, or the
    ticker written in the title as a word ($SYM, (NASDAQ: SYM) or SYM between non-letters). A ticker that is also a
    common word (AI, ON, NOW, CAN, ...) counts in the title only as $SYM or after an exchange name."""
    if not sym or sym not in symbols:
        return False
    if len(symbols) == 1:
        return True
    word = sym in _COMMON_WORDS
    p = title.find(sym)
    while p >= 0:
        e = p + len(sym)
        if not ((p > 0 and _alnum(title[p - 1])) or (e < len(title) and _alnum(title[e]))):
            if p > 0 and title[p - 1] == "$":
                return True
            q = p
            while q > 0 and title[q - 1] == " ":
                q -= 1
            if q > 0 and title[q - 1] == ":":
                k = b = q - 1
                while b > 0 and title[b - 1].isascii() and title[b - 1].isalpha():
                    b -= 1
                if title[b:k].upper() in _EXCHANGES:
                    return True
            if not word:
                return True
        p = title.find(sym, p + 1)
    return False


# ---------------------------------------------------------------------------------------------------------------
# Python's json.dumps defaults (the bus lines)
# ---------------------------------------------------------------------------------------------------------------
def py_float(v):
    return json.dumps(float(v))


def py_dumps(v):
    """JSON the way Python's json.dumps(v) writes it (", " and ": ", non-ASCII as \\uXXXX)"""
    return json.dumps(v)
