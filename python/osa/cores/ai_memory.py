# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""An AI core's own learning store. Each AI core keeps
  (a) its own trade records (the TradeRecord shape of trade_memory.py, this core's only);
  (b) notes: lessons the AI writes itself (markdown text);
  (c) setups: an optional JSON document the AI keeps (setups it likes / avoids, its own fields).
Notes and setups change only through the daily review (the AI writes them to a staging area, the code checks them and
saves them as a new version). Every version is kept (id "<YYYY-MM-DD>_<n>"), one is current; a rollback saves an old
version again as the newest. A version over a size cap (or setups that are not JSON) is refused; the current one stays.

Two backends, the same calls: FilesAiMemory (the default) and OodbAiMemory (on the record store, a JSON Lines stand-in
until its format is decided). cores/<core>/memory/store.json chooses ({"backend": "files" | "oodb"}).
Files layout, $OSA_PUBLIC_DATA/cores/<core>/memory/:
  trades.jsonl  notes.md  setups.json  notes/<id>.md  setups/<id>.json  versions.jsonl  current.json  reviews.jsonl
  staging/ (the review run's notes.md and setups.json, cleared before each run)
The record store keeps ONE database per core, $OSA_PUBLIC_DATA/memory/ai_<core>.oodb, keys in commit order:
trade|<id>, version|<id> ({"version", "notes", "setups"}: one put, all or nothing), review|<n>. The writer keeps a
read view of it in the core's folder (never read back).
The engine's seed from the stock project's agent files and its backend migration command are not ported."""
import json
import os
import shutil
import sys
import threading
import weakref
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.cnum import cround, jvalue
from osa.core.json_io import (append_jsonl, atomic_write, dump1, dumps, read_json, read_jsonl, read_text,
                               write_allowed)
from osa.store.record_store import WriterClaim, open_record_store
from osa.trading import audit_hooks as audit

from .trade_memory import TradeMemory, TradeRecord, register_replay_store, replay_records_held

READ_ONLY = "read-only memory (another core's)"


def nbytes(s):
    return len(s.encode("utf-8", "surrogateescape"))


def strict_loads(text):
    """JSON as the engine's parser takes it (no NaN / Infinity)."""
    def bad(c):
        raise ValueError("invalid literal " + c)
    return json.loads(text, parse_constant=bad)


@dataclass
class MemoryVersion:
    id: str = ""
    day: str = ""
    source: str = ""     # review | rollback | manual
    saved: str = ""      # US Eastern time it was saved
    notes_bytes: int = 0
    setups_bytes: int = 0
    note: str = ""

    def to_json(self):
        return {"id": self.id, "day": self.day, "source": self.source, "saved": self.saved,
                "notes_bytes": self.notes_bytes, "setups_bytes": self.setups_bytes, "note": self.note}

    @staticmethod
    def from_json(j):
        if not isinstance(j, dict) or not isinstance(j.get("id"), str):
            return None
        try:
            v = MemoryVersion(j["id"], jvalue(j, "day", ""), jvalue(j, "source", ""), jvalue(j, "saved", ""),
                              jvalue(j, "notes_bytes", 0), jvalue(j, "setups_bytes", 0), jvalue(j, "note", ""))
        except TypeError:
            return None
        return v if v.id else None


@dataclass
class MemoryCaps:
    max_notes_bytes: int = 16 * 1024
    max_setups_bytes: int = 16 * 1024


def memory_caps(ai):
    return MemoryCaps(ai.max_notes_kb * 1024, ai.max_setups_kb * 1024)


def _all_blank(s):
    return all(c in " \t\n\v\f\r" for c in s)


def check_version(caps, day, notes, setups_text):
    """A new version's checks, the same on every backend: (st, has_setups, why). st: the setups text as stored
    ("null\\n" when there are none); why "" when it passes."""
    if cal.parse_date(day) is None:
        return "", False, "bad day " + day
    if _all_blank(notes):
        return "", False, "empty notes"
    if nbytes(notes) > caps.max_notes_bytes:
        return "", False, ("notes are %d bytes, over max_notes_kb (%d bytes): summarize them"
                           % (nbytes(notes), caps.max_notes_bytes))
    try:
        notes.encode("utf-8")
    except UnicodeEncodeError:
        return "", False, "notes are not UTF-8 text"
    has = not _all_blank(setups_text)
    setups = None
    if has:
        if nbytes(setups_text) > caps.max_setups_bytes:
            return "", False, ("setups.json is %d bytes, over max_setups_kb (%d bytes): summarize it"
                               % (nbytes(setups_text), caps.max_setups_bytes))
        try:
            setups = strict_loads(setups_text)
        except ValueError as e:
            return "", False, "setups.json is not valid JSON: %s" % e
        if setups is None:
            has = False
        elif not isinstance(setups, (dict, list)):
            return "", False, "setups.json must be a JSON object or list"
    try:
        st = dump1(setups) + "\n" if has else "null\n"
        st.encode("utf-8")
    except UnicodeEncodeError:
        return "", False, "setups.json is not UTF-8 text"
    return st, has, ""


def next_version_id(vs, day):
    return "%s_%d" % (day, 1 + sum(1 for v in vs if v.day == day))


def _rmtree(path):
    if write_allowed(path) and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


def stage_in(folder, notes, setups):
    """(path, why): <folder>/staging with the current notes.md (and setups.json)."""
    st = os.path.join(folder, "staging")
    if not write_allowed(st):
        return "", "refused: %s is outside the twin's data folder" % st
    _rmtree(st)
    try:
        os.makedirs(st, exist_ok=True)
    except OSError as e:
        return "", "cannot make %s: %s" % (st, e.strerror)
    ok, w = atomic_write(os.path.join(st, "notes.md"), notes)
    if not ok:
        return "", w
    if setups is not None:
        atomic_write(os.path.join(st, "setups.json"), dump1(setups) + "\n")
    return st, ""


def read_stage_in(folder):
    """(ok, notes, setups_text, why)."""
    st = os.path.join(folder, "staging")
    notes = read_text(os.path.join(st, "notes.md"))
    if notes is None:
        return False, "", "", "no staged notes.md"
    return True, notes, read_text(os.path.join(st, "setups.json")) or "", ""


class AiMemory:
    """The interface (both backends)."""

    def read_context(self, max_trades):
        """What a decision reads: the current notes and setups, their sizes against the caps, the newest max_trades
        own trades and the results by setup over all of them."""
        n = self.notes()
        s = self.setups()
        sb = 0 if s is None else nbytes(dump1(s))
        tr = self.trades()
        by = {}
        for t in tr:
            a = by.setdefault(t.setup or "unknown", [0, 0, 0.0, 0.0, 0])
            a[0] += 1
            if t.pnl > 0:
                a[1] += 1
            a[2] += t.pnl
            if t.r_mult != 0:
                a[3] += t.r_mult
                a[4] += 1
        bys = {k: {"trades": a[0], "wins": a[1], "pnl": cround(a[2] * 100) / 100,
                   "avg_r": cround(a[3] / a[4] * 100) / 100 if a[4] else 0.0} for k, a in by.items()}
        keep = min(len(tr), max_trades) if max_trades > 0 else 0
        recent = [t.to_json() for t in tr[len(tr) - keep:]]
        c = {"core": self.core(), "version": self.current_version(), "notes": n, "setups": s,
             "notes_bytes": nbytes(n), "max_notes_bytes": self.caps().max_notes_bytes, "setups_bytes": sb,
             "max_setups_bytes": self.caps().max_setups_bytes, "trades_total": len(tr), "by_setup": bys,
             "recent_trades": recent}
        f = self.folder()
        if f:
            c["folder"] = f
            c["files"] = {"notes": os.path.join(f, "notes.md"), "setups": os.path.join(f, "setups.json"),
                          "trades": os.path.join(f, "trades.jsonl"), "versions": os.path.join(f, "versions.jsonl")}
        return c


class FilesAiMemory(AiMemory):
    def __init__(self, folder, core, caps=None, read_only=False):
        self.dir = folder
        self._core = core
        self._caps = caps if caps is not None else MemoryCaps()
        self.ro = read_only
        self._trades = TradeMemory(os.path.join(folder, "trades.jsonl"))
        if not read_only and write_allowed(folder):
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError:
                pass

    def core(self):
        return self._core

    def caps(self):
        return self._caps

    def folder(self):
        return self.dir

    def path(self, rel):
        return os.path.join(self.dir, rel)

    def add_trade(self, r):
        """(ok, why)."""
        if self.ro:
            return False, READ_ONLY
        if r.core != self._core:
            return False, "a trade of core %s is not this core's (%s)" % (r.core, self._core)
        return self._trades.add(r)

    def trades(self):
        return list(self._trades.records())

    def notes(self):
        return read_text(self.path("notes.md")) or ""

    def setups(self):
        j, why = read_json(self.path("setups.json"))
        return None if why else j

    def current_version(self):
        j, _ = read_json(self.path("current.json"))
        if not isinstance(j, dict):
            return ""
        v = j.get("version", "")
        return v if isinstance(v, str) else ""

    def versions(self):
        out = []
        for j in read_jsonl(self.path("versions.jsonl"))[0]:
            v = MemoryVersion.from_json(j)
            if v is not None:
                out.append(v)
        return out

    def write_notes_version(self, day, notes, setups_text, source, now):
        """(ok, id, why)."""
        if self.ro:
            return False, "", READ_ONLY
        st, has, why = check_version(self._caps, day, notes, setups_text)
        if why:
            return False, "", why
        vid = next_version_id(self.versions(), day)
        for path, text in ((self.path("notes/" + vid + ".md"), notes), (self.path("setups/" + vid + ".json"), st),
                           (self.path("notes.md"), notes)):
            ok, w = atomic_write(path, text)
            if not ok:
                return False, "", w
        if has:
            ok, w = atomic_write(self.path("setups.json"), st)
            if not ok:
                return False, "", w
        else:
            try:
                os.remove(self.path("setups.json"))
            except OSError:
                pass
        v = MemoryVersion(vid, day, source, cal.et_iso(now), nbytes(notes), nbytes(st) if has else 0, "")
        ok, w = append_jsonl(self.path("versions.jsonl"), v.to_json())
        if not ok:
            return False, "", w
        ok, w = atomic_write(self.path("current.json"), dumps({"version": vid}) + "\n")
        if not ok:
            return False, "", w
        if source != "rollback":
            audit.ai_memory_version(self._core, vid, source, "", now)
        return True, vid, ""

    def read_version(self, vid):
        """(ok, notes, setups_text)."""
        if not any(v.id == vid for v in self.versions()):
            return False, "", ""
        n = read_text(self.path("notes/" + vid + ".md"))
        if n is None:
            return False, "", ""
        return True, n, read_text(self.path("setups/" + vid + ".json")) or ""

    def rollback(self, vid, now):
        """(ok, why)."""
        if not any(v.id == vid for v in self.versions()):
            return False, "no version " + vid
        ok, n, s = self.read_version(vid)
        if not ok:
            return False, "version %s: notes file missing" % vid
        if s in ("null\n", "null"):
            s = ""
        ok, nid, w = self.write_notes_version(cal.iso(cal.to_et(now).date), n, s, "rollback", now)
        if not ok:
            return False, w
        recs = read_jsonl(self.path("versions.jsonl"))[0]
        if recs and isinstance(recs[-1], dict) and recs[-1].get("id") == nid:
            recs[-1]["note"] = "rollback of " + vid
            atomic_write(self.path("versions.jsonl"), "".join(dumps(r) + "\n" for r in recs))
        audit.ai_memory_version(self._core, nid, "rollback", vid, now)
        return True, ""

    def log_review(self, rec):
        if self.ro:
            return False
        return append_jsonl(self.path("reviews.jsonl"), rec)[0]

    def reviews(self):
        return read_jsonl(self.path("reviews.jsonl"))[0]

    def stage(self):
        """(path, why)."""
        if self.ro:
            return "", READ_ONLY
        return stage_in(self.dir, self.notes(), self.setups())

    def read_stage(self):
        return read_stage_in(self.dir)


# ---------------- the record store backend ----------------

_claims_mu = threading.Lock()
_claims = weakref.WeakValueDictionary()


def shared_claim(folder):
    """(claim or None, why): the writer claim of a database, shared by every open in this process."""
    key = os.path.realpath(folder)
    with _claims_mu:
        c = _claims.get(key)
        if c is not None:
            return c, ""
        c = WriterClaim()
        ok, why = c.claim(folder)
        if not ok:
            return None, why
        _claims[key] = c
        return c, ""


VIEW_MARKER = "oodb_view.json"


class _Cache:
    def __init__(self):
        self.damage = ""
        self.trades = []
        self.trade_ids = set()
        self.versions = []
        self.texts = {}
        self.reviews = []


class OodbAiMemory(AiMemory):
    def __init__(self, db_dir, folder, core, caps=None, read_only=False):
        self.db = db_dir
        self.dir = folder
        self._core = core
        self._caps = caps if caps is not None else MemoryCaps()
        self.ro = read_only
        self.claim_error = ""
        self.claim = None
        self.held = []   # a restart's replay of this core: its trades held, then written or dropped
        register_replay_store(self)
        if read_only:
            return
        self.claim, why = shared_claim(db_dir)
        if self.claim is None:
            self.claim_error = "read-only: " + why
            return
        ok, why = open_record_store(db_dir).recover()
        if not ok:
            self.claim = None
            self.claim_error = "read-only: " + why
            return
        if write_allowed(folder):
            os.makedirs(folder, exist_ok=True)
        if not self._load().damage:
            self.write_view()

    def core(self):
        return self._core

    def caps(self):
        return self._caps

    def folder(self):
        return self.dir

    def writer(self):
        return self.claim is not None

    def _load(self):
        c = _Cache()
        recs, why = open_record_store(self.db).read_all()

        def damage(w):
            d = _Cache()   # a damaged store reads as empty (never a partial set) until it is repaired
            d.damage = w
            return d
        if why:
            return damage(why)
        for d in recs:
            kind, _, rest = d.key.partition("|")
            at = "damage: %s seq %d (%s): " % (self.db, d.seq, d.key)
            try:
                j = strict_loads(d.body)
            except ValueError:
                j = None
            if not isinstance(j, dict):
                return damage(at + "the body is not a JSON object")
            if kind == "trade":
                r = TradeRecord.from_json(j)
                # a record stored before 12/23 has the close-time id (TradeRecord.legacy_id)
                if r is None or (r.id() != rest and r.legacy_id() != rest):
                    return damage(at + "not a trade record of that id")
                if r.core != self._core:
                    return damage(at + "a trade of core %s in the memory of %s" % (r.core, self._core))
                if r.id() in c.trade_ids:
                    continue
                c.trade_ids.add(r.id())
                c.trades.append(r)
            elif kind == "version":
                v = MemoryVersion.from_json(j.get("version"))
                if (v is None or v.id != rest or not isinstance(j.get("notes"), str)
                        or not isinstance(j.get("setups"), str)):
                    return damage(at + "not a version record of that id")
                c.texts[v.id] = (j["notes"], j["setups"])
                c.versions.append(v)
            elif kind == "review":
                c.reviews.append(j)
            else:
                return damage(at + "a key this store does not write")
        return c

    def error(self):
        return self.claim_error or self._load().damage

    def _can_write(self):
        if self.ro:
            return None, READ_ONLY
        if self.claim is None:
            return None, "the store is open read-only here: " + self.claim_error
        c = self._load()
        if c.damage:
            return None, ("the store is damaged, nothing is written until it is repaired: " + c.damage)
        return c, ""

    def add_trade(self, r):
        if self.ro:
            return False, READ_ONLY
        if r.core != self._core:
            return False, "a trade of core %s is not this core's (%s)" % (r.core, self._core)
        c, why = self._can_write()
        if c is None:
            return False, why
        if r.id() in c.trade_ids or any(h.id() == r.id() for h in self.held):   # a second close: no change
            sys.stderr.write("ai_memory %s: %s: duplicate close ignored (closed %d)\n" % (self._core, r.id(), r.closed))
            return True, ""
        if replay_records_held(r.core):   # a restart's replay: written only if the replay stands
            self.held.append(r)
            return True, ""
        got, why = open_record_store(self.db).put("trade|" + r.id(), dumps(r.to_json()))
        if got == "failed":
            return False, why
        self.write_view()
        return True, ""

    def replay_commit(self, core):
        if core != self._core or not self.held:
            return
        h, self.held = self.held, []
        for r in h:
            ok, why = self.add_trade(r)
            if not ok:
                sys.stderr.write("ai_memory %s: %s: not stored after the replay: %s\n" % (self._core, r.id(), why))

    def replay_drop(self, core):
        if core == self._core:
            self.held = []

    def trades(self):
        return list(self._load().trades) + list(self.held)

    def current_version(self):
        c = self._load()
        return c.versions[-1].id if c.versions else ""

    def notes(self):
        c = self._load()
        return c.texts[c.versions[-1].id][0] if c.versions else ""

    def setups(self):
        c = self._load()
        if not c.versions:
            return None
        try:
            return strict_loads(c.texts[c.versions[-1].id][1])
        except ValueError:
            return None

    def versions(self):
        return self._load().versions

    def read_version(self, vid):
        t = self._load().texts.get(vid)
        return (False, "", "") if t is None else (True, t[0], t[1])

    def _put_version(self, day, notes, setups_text, source, note, now):
        c, why = self._can_write()
        if c is None:
            return False, "", why
        st, has, why = check_version(self._caps, day, notes, setups_text)
        if why:
            return False, "", why
        vid = next_version_id(c.versions, day)
        v = MemoryVersion(vid, day, source, cal.et_iso(now), nbytes(notes), nbytes(st) if has else 0, note)
        got, why = open_record_store(self.db).put("version|" + vid,
                                                  dumps({"version": v.to_json(), "notes": notes, "setups": st}))
        if got == "failed":
            return False, "", why
        if got == "exists":
            return False, "", "version %s is stored already" % vid
        self.write_view()
        return True, vid, ""

    def write_notes_version(self, day, notes, setups_text, source, now):
        ok, vid, why = self._put_version(day, notes, setups_text, source, "", now)
        if ok and source != "rollback":
            audit.ai_memory_version(self._core, vid, source, "", now)
        return ok, vid, why

    def rollback(self, vid, now):
        ok, n, s = self.read_version(vid)
        if not ok:
            return False, "no version " + vid
        if s in ("null\n", "null"):
            s = ""
        ok, nid, why = self._put_version(cal.iso(cal.to_et(now).date), n, s, "rollback", "rollback of " + vid, now)
        if not ok:
            return False, why
        audit.ai_memory_version(self._core, nid, "rollback", vid, now)
        return True, ""

    def log_review(self, rec):
        c, _ = self._can_write()
        if c is None:
            return False
        try:
            body = dumps(rec)
        except (TypeError, ValueError):
            return False
        return open_record_store(self.db).put("review|%d" % (len(c.reviews) + 1), body)[0] == "added"

    def reviews(self):
        return self._load().reviews

    def stage(self):
        if self.ro:
            return "", READ_ONLY
        return stage_in(self.dir, self.notes(), self.setups())

    def read_stage(self):
        return read_stage_in(self.dir)

    def write_view(self):
        """(ok, why): rewrites the read view in the folder from the database (the writer only)."""
        if self.claim is None:
            return False, "only the writer writes the read view"
        c = self._load()
        if c.damage:
            return False, c.damage
        ok, w = atomic_write(os.path.join(self.dir, VIEW_MARKER), dump1({
            "view_of": self.db, "note": "notes.md, setups.json, trades.jsonl, versions.jsonl and current.json here "
                                        "are a read view of the database (the store); they are rewritten from it and "
                                        "never read back"}) + "\n")
        cur = bool(c.versions)
        txt = c.texts[c.versions[-1].id] if cur else ("", "")
        tr = "".join(dumps(t.to_json()) + "\n" for t in c.trades)
        vr = "".join(dumps(v.to_json()) + "\n" for v in c.versions)
        for rel, text, keep in (("notes.md", txt[0], cur), ("setups.json", txt[1], cur and txt[1] != "null\n"),
                                ("trades.jsonl", tr, bool(tr)), ("versions.jsonl", vr, bool(vr)),
                                ("current.json", dumps({"version": c.versions[-1].id}) + "\n" if cur else "", cur)):
            p = os.path.join(self.dir, rel)
            if not keep:
                try:
                    os.remove(p)
                except OSError:
                    pass
                continue
            good, why = atomic_write(p, text)
            if not good:
                ok, w = False, why
        return ok, ("" if ok else w)


# ---------------- choosing the backend ----------------

def ai_memory_folder(prod_data, core):
    return os.path.join(prod_data, "cores", core, "memory")


def ai_memory_store_json(prod_data, core):
    return os.path.join(ai_memory_folder(prod_data, core), "store.json")


def ai_memory_db_name(core):
    return "ai_" + core


def ai_memory_db_path(prod_data, core):
    return os.path.join(prod_data, "memory", ai_memory_db_name(core) + ".oodb")


def load_ai_memory_backend(prod_data, core):
    """(backend, why): files | oodb. No file is files; a bad file is files with the reason."""
    p = ai_memory_store_json(prod_data, core)
    if not os.path.exists(p):
        return "files", ""

    def bad(m):
        return "files", "%s: %s (the memory stays on files)" % (p, m)
    j, why = read_json(p)
    if why:
        return bad(why)
    if not isinstance(j, dict):
        return bad("not a JSON object")
    for k in sorted(j):
        if k not in ("backend", "description"):
            return bad('unknown key "%s"' % k)
    if j.get("backend") not in ("files", "oodb") or not isinstance(j.get("backend"), str):
        return bad('"backend" must be "files" or "oodb"')
    return j["backend"], ""


def ai_memory_files_data(folder):
    """True when the folder holds the files backend's own data (an oodb store.json is then not followed)."""
    e = lambda n: os.path.exists(os.path.join(folder, n))   # noqa: E731
    if e(VIEW_MARKER):
        return e("notes") or e("setups") or e("reviews.jsonl")
    return any(e(n) for n in ("trades.jsonl", "notes.md", "setups.json", "notes", "setups", "versions.jsonl",
                              "current.json", "reviews.jsonl"))


def open_ai_memory(prod_data, core, caps=None, read_only=False, notes=None):
    """The core's memory on the backend store.json names (notes: a refused store.json, the record store backend, a
    read error)."""
    folder = ai_memory_folder(prod_data, core)
    b, why = load_ai_memory_backend(prod_data, core)
    if why and notes is not None:
        notes.append(core + ": AI memory: " + why)
    if b == "oodb" and ai_memory_files_data(folder):
        if notes is not None:
            notes.append("%s: AI memory: store.json says oodb but %s holds files data not in the database: the files "
                         "are kept" % (core, folder))
        b = "files"
    if b == "files":
        return FilesAiMemory(folder, core, caps, read_only)
    m = OodbAiMemory(ai_memory_db_path(prod_data, core), folder, core, caps, read_only)
    if notes is not None:
        notes.append("%s: AI memory: oodb %s%s" % (core, m.db, " (read only)" if read_only else
                                                   " (writer)" if m.writer() else ""))
        if m.error():
            notes.append(core + ": AI memory: " + m.error())
    return m


def same_ai_memory(a, b):
    """(same, why): two memories hold the same (read_context over every trade, versions, texts, reviews)."""
    big = 1 << 62
    if dumps(a.read_context(big)) != dumps(b.read_context(big)):
        return False, "read_context differs"
    va, vb = a.versions(), b.versions()
    if len(va) != len(vb):
        return False, "versions: %d vs %d" % (len(va), len(vb))
    for x, y in zip(va, vb):
        if dumps(x.to_json()) != dumps(y.to_json()):
            return False, "version record %s differs" % x.id
        oa, na, sa = a.read_version(x.id)
        ob, nb, sb = b.read_version(y.id)
        if not oa or not ob:
            return False, "version %s cannot be read" % x.id
        if na != nb:
            return False, "version %s: the notes differ" % x.id
        if sa != sb:
            return False, "version %s: the setups differ" % x.id
    ra, rb = a.reviews(), b.reviews()
    if len(ra) != len(rb):
        return False, "reviews: %d vs %d" % (len(ra), len(rb))
    for i, (x, y) in enumerate(zip(ra, rb)):
        if dumps(x) != dumps(y):
            return False, "review %d differs" % (i + 1)
    return True, ""
