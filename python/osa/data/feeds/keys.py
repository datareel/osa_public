# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""keys: the developer's own provider keys for the twin's own feed (gate 3 of python/osa/data/feeds).

Keys come from two places only, both named by the developer:
  - environment variables OSA_PUBLIC_KEY_<RECORD>_<FIELD>: the key record and field of a request's {key:<field>}
    placeholder, upper case, every character other than A-Z and 0-9 made "_" (record news/fred, field api_key:
    OSA_PUBLIC_KEY_NEWS_FRED_API_KEY);
  - a key file named by OSA_PUBLIC_KEYS_FILE: a JSON object {"<record>": {"<field>": "<value>"}}. It must be a
    regular file owned by the user running the twin, mode 600 (or 400: no group or other bit), and outside the source
    tree and the twin's data folder (a key never ships and is never copied with the data). An environment variable
    wins over the file.
A key record whose feeds (its "feeds" list in etc/key_map.json) are all disabled in the feeds registry
(etc/feeds.json) is not loaded: get() answers "" and off_why() says why.
No key store is read, no key ships with the twin, and nothing here writes a key anywhere. A value is never logged: the
Keys object prints as a count, and redact() replaces every value in a text by <key> before an error is shown."""
import json
import os
import re
import stat

ENV_PREFIX = "OSA_PUBLIC_KEY_"
FILE_ENV = "OSA_PUBLIC_KEYS_FILE"
_BAD_VALUE = re.compile(r"[\x00-\x1f\x7f]")


def env_name(record, field):
    return ENV_PREFIX + re.sub(r"[^A-Z0-9]", "_", (record + "/" + field).upper())


def record_feeds(repo):
    """{record: [stack/provider, ...]} from the repo's etc/key_map.json (records without a "feeds" list left out)"""
    try:
        with open(os.path.join(repo, "etc", "key_map.json"), "rb") as fh:
            doc = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    recs = doc.get("records") if isinstance(doc, dict) else None
    out = {}
    if isinstance(recs, dict):
        for k, r in recs.items():
            f = r.get("feeds") if isinstance(r, dict) else None
            if isinstance(f, list) and f and all(isinstance(x, str) and "/" in x for x in f):
                out[k] = list(f)
    return out


class Keys:
    def __init__(self, values=None, source=""):
        self._v = dict(values or {})     # (record, field) -> value
        self.source = source             # where the keys came from (names only)
        self.feed_on = None              # fn(stack, provider) -> (on, why): the feeds registry, when set
        self.feeds_of = {}               # record -> its feeds (etc/key_map.json)

    def off_why(self, record):
        """"" when the record is in use; else why not: every feed it serves is disabled in etc/feeds.json"""
        feeds = self.feeds_of.get(record)
        if not feeds or self.feed_on is None:
            return ""
        off = []
        for f in feeds:
            st, _, name = f.partition("/")
            on, why = self.feed_on(st, name)
            if on:
                return ""
            off.append(f + " " + why)
        return "; ".join(off)

    def _raw(self, record, field):
        return self._v.get((record, field), "")

    def get(self, record, field):
        return "" if self.off_why(record) else self._raw(record, field)

    def has(self, record, field):
        return bool(self.get(record, field))

    def count(self):
        return len(self._v)

    def redact(self, text):
        if not isinstance(text, str):
            text = str(text)
        from osa.data.news.source import url_encode
        for v in sorted({x for x in self._v.values() if x}, key=len, reverse=True):
            text = text.replace(v, "<key>")
            enc = url_encode(v)
            if enc != v:
                text = text.replace(enc, "<key>")
        return text

    def __repr__(self):
        return "Keys(%d values from %s)" % (len(self._v), self.source or "nowhere")

    __str__ = __repr__


def _inside(path, root):
    if not root:
        return False
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def _value_ok(v):
    return isinstance(v, str) and 0 < len(v) <= 4096 and not _BAD_VALUE.search(v)


def load(environ, repo, prod_data):
    """(Keys, "") or (None, why): why names the variable or file at fault, never a value"""
    vals, where = {}, []
    path = environ.get(FILE_ENV, "")
    if path:
        if not os.path.isabs(path):
            return None, FILE_ENV + " must be an absolute path"
        if _inside(path, repo):
            return None, FILE_ENV + " is inside the source tree: keep the key file outside it (keys never ship)"
        if prod_data and _inside(path, prod_data):
            return None, FILE_ENV + " is inside the twin's data folder: keep the key file outside it"
        try:
            st = os.stat(path)
        except OSError as e:
            return None, "cannot read the key file named by %s: %s" % (FILE_ENV, e.strerror)
        if not stat.S_ISREG(st.st_mode):
            return None, "the key file named by %s is not a regular file" % FILE_ENV
        if st.st_mode & 0o077:
            return None, ("the key file named by %s has mode %03o: it must be 600 (chmod 600, no group or other access)"
                          % (FILE_ENV, stat.S_IMODE(st.st_mode)))
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return None, "the key file named by %s is not owned by the user running the twin" % FILE_ENV
        try:
            with open(path, "rb") as fh:
                doc = json.loads(fh.read().decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None, "the key file named by %s is not a JSON object of key records" % FILE_ENV
        if not isinstance(doc, dict):
            return None, "the key file named by %s is not a JSON object of key records" % FILE_ENV
        for rec, fields in doc.items():
            if not isinstance(fields, dict):
                return None, "the key file: record %s must be an object of fields" % rec
            for f, v in fields.items():
                if not _value_ok(v):
                    return None, "the key file: %s field %s must be a one-line text" % (rec, f)
                vals[(rec, f)] = v
        where.append("the key file")
    n_env = 0
    for name, v in environ.items():
        if not name.startswith(ENV_PREFIX):
            continue
        if not _value_ok(v):
            return None, name + " must be a one-line text"
        n_env += 1
    if n_env:
        where.append("%d environment variable%s" % (n_env, "" if n_env == 1 else "s"))
    k = EnvKeys(vals, environ, " and ".join(where))
    k.feeds_of = record_feeds(repo)
    if prod_data:
        from osa.data import feeds_registry
        k.feed_on = lambda st, name: feeds_registry.feed_enabled(prod_data, st, name, repo)
    return k, ""


class EnvKeys(Keys):
    """the key file's values, each overridden by its environment variable (looked up by the request's record and
    field: no list of key names is kept here)"""

    def __init__(self, values, environ, source):
        Keys.__init__(self, values, source)
        self._env = {k: v for k, v in environ.items() if k.startswith(ENV_PREFIX)}
        for k, v in self._env.items():   # every value known, so redact() covers them all
            self._v[("$" + k, "")] = v

    def _raw(self, record, field):
        v = self._env.get(env_name(record, field))
        return v if v else Keys._raw(self, record, field)

    def count(self):
        return len(self._v)
