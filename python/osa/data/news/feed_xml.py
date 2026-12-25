# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""feed_xml: RSS 2.0 / Atom entries (expat): each <item> or <entry> as a flat record of its children by local name
(ndaq:IssueSymbol -> "IssueSymbol"; the first of a name wins), plus "link" (Atom href or the text), "categories",
"source", "title", "summary" (description, summary or content) and "time" (pubDate, published, updated or date).
Raises ValueError on XML that does not parse, or a page that is not a feed."""
from xml.parsers import expat


class _Node:
    __slots__ = ("name", "attrs", "text", "has_child", "children")

    def __init__(self, name, attrs):
        self.name = name
        self.attrs = attrs
        self.text = []
        self.has_child = False
        self.children = []


def _local(n):
    p = n.rfind("}")
    return n if p < 0 else n[p + 1:]


def _attr_key(n):
    return n if "}" not in n else "{" + n


def fget(rec, k):
    v = rec.get(k)
    return v if isinstance(v, str) else ""


def _collect(n, out):
    if n.name in ("item", "entry"):
        out.append(n)
    for c in n.children:
        _collect(c, out)


def parse_feed(body_in):
    data = body_in.encode("utf-8", "surrogateescape") if isinstance(body_in, str) else body_in
    a = 0
    while a < len(data) and data[a] in (0xEF, 0xBB, 0xBF):
        a += 1
    ws = b" \t\n\r\x0b\x0c"
    while a < len(data) and data[a] in ws:
        a += 1
    e = len(data)
    while e > a and data[e - 1] in ws:
        e -= 1
    body = data[a:e]
    state = {"root": None, "stack": []}

    def start(name, atts):
        n = _Node(_local(name), [(_attr_key(k), v) for k, v in atts])
        st = state["stack"]
        if not st:
            state["root"] = n
        else:
            st[-1].has_child = True
            st[-1].children.append(n)
        st.append(n)

    def end(name):
        if state["stack"]:
            state["stack"].pop()

    def text(s):
        st = state["stack"]
        if st and not st[-1].has_child:
            st[-1].text.append(s)

    p = expat.ParserCreate(namespace_separator="}")
    p.ordered_attributes = True
    p.StartElementHandler = lambda name, atts: start(name, list(zip(atts[0::2], atts[1::2])))
    p.EndElementHandler = end
    p.CharacterDataHandler = text
    try:
        p.Parse(body, True)
    except expat.ExpatError as ex:
        raise ValueError("not a feed (%s, line %d)" % (expat.ErrorString(ex.code), ex.lineno))
    root = state["root"]
    out = []
    if root is None:
        return out
    if root.name not in ("rss", "feed", "RDF"):
        raise ValueError("not a feed (root element <" + root.name + ">)")
    entries = []
    _collect(root, entries)
    for en in entries:
        rec = {"categories": []}
        for child in en.children:
            name = child.name
            t = "".join(child.text).strip()
            attrs = dict(reversed(child.attrs))   # the first of a name
            if name == "link":
                href, rel = attrs.get("href"), attrs.get("rel")
                if href and (rel is None or rel == "alternate" or "link" not in rec):
                    rec["link"] = href
                elif t:
                    rec["link"] = t
            elif name == "category":
                term = attrs.get("term")
                rec["categories"].append(term if term else t)
            elif name == "source":
                url = attrs.get("url")
                rec["source"] = t if t else (url if url is not None else "")
            elif name not in rec:
                rec[name] = t
        if "title" not in rec:
            rec["title"] = ""
        rec["summary"] = fget(rec, "description") or fget(rec, "summary") or fget(rec, "content")
        rec["time"] = fget(rec, "pubDate") or fget(rec, "published") or fget(rec, "updated") or fget(rec, "date")
        out.append(rec)
    return out
