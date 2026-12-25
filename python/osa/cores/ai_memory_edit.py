# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A286: the owner's edit of an AI core's notes (osa ai memory edit CORE --notes FILE; docs/ai_cores.md "Memory"),
the twin of cpp/src/cores/ai_memory_edit.cpp. The edit is a new memory version, source "owner": the history keeps
every older version (versions, rollback). The core's setups are kept as they are. When the manager holds the memory's
writer claim (the OODB backend while it runs), the edit is queued as a file in cores/<core>/memory/owner_edits/ and
the manager saves it on its next cycle, so the next AI decision reads the new notes without a restart."""
import os

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, dump1, read_json

from .ai_memory import ai_memory_folder


def _raw(text):
    """the text's bytes (a str read with surrogateescape gives its bad bytes back); None: not encodable"""
    if isinstance(text, (bytes, bytearray)):
        return bytes(text)
    try:
        return text.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return None


def valid_utf8(text):
    """True when text is valid UTF-8 (no overlong forms, no surrogates, nothing over U+10FFFF) and holds no NUL."""
    s = _raw(text)
    if s is None:
        return False
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == 0:
            return False
        if c < 0x80:
            i += 1
            continue
        if (c & 0xE0) == 0xC0:
            ln, cp = 2, c & 0x1F
        elif (c & 0xF0) == 0xE0:
            ln, cp = 3, c & 0x0F
        elif (c & 0xF8) == 0xF0:
            ln, cp = 4, c & 0x07
        else:
            return False
        if i + ln > n:
            return False
        for k in range(1, ln):
            d = s[i + k]
            if (d & 0xC0) != 0x80:
                return False
            cp = (cp << 6) | (d & 0x3F)
        if (ln == 2 and cp < 0x80) or (ln == 3 and cp < 0x800) or (ln == 4 and cp < 0x10000):
            return False   # overlong
        if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
            return False
        i += ln
    return True


def check_owner_notes(text, caps):
    """The owner's notes text checked: not empty, UTF-8, within the notes cap. "" when good, else why."""
    raw = _raw(text)
    if raw is None or not raw.strip(b" \t\r\n"):
        return "the notes file is empty" if raw is not None else "the notes file is not UTF-8 text"
    if not valid_utf8(raw):
        return "the notes file is not UTF-8 text"
    if len(raw) > caps.max_notes_bytes:
        return "the notes are %d bytes, over the core's cap of %d" % (len(raw), caps.max_notes_bytes)
    return ""


def owner_edits_dir(prod_data, core):
    """cores/<core>/memory/owner_edits"""
    return os.path.join(ai_memory_folder(prod_data, core), "owner_edits")


def _text(t):
    return t.decode("utf-8") if isinstance(t, (bytes, bytearray)) else t


def save_owner_notes(mem, text, now):
    """Saves the owner's notes as a new version now (source "owner", the current setups kept): (ok, id, why)."""
    bad = check_owner_notes(text, mem.caps())
    if bad:
        return False, "", bad
    setups = mem.setups()
    day = cal.iso(cal.to_et(now).date)
    return mem.write_notes_version(day, _text(text), "" if setups is None else dump1(setups), "owner", now)


def queue_owner_notes(prod_data, core, text, now):
    """Queues the edit for the manager (one file, written atomically): (ok, why)."""
    d = owner_edits_dir(prod_data, core)
    rec = {"schema": "ai_memory_edit/1", "core": core, "ts": now, "time": cal.et_iso(now), "notes": _text(text)}
    return atomic_write(os.path.join(d, "%d_%d.json" % (now, os.getpid())), dump1(rec) + "\n")


def apply_owner_edits(mem, prod_data, core, now):
    """The manager's part: every queued edit of the core, oldest first, saved as a version and moved to
    owner_edits/done/ (a refused one to owner_edits/refused/ with its reason). One note per edit."""
    out = []
    d = owner_edits_dir(prod_data, core)
    if not os.path.isdir(d):
        return out
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json") and os.path.isfile(os.path.join(d, n)))
    except OSError:
        return out
    for n in names:
        f = os.path.join(d, n)
        j, why = read_json(f)
        vid = ""
        ok = (isinstance(j, dict) and j.get("schema") == "ai_memory_edit/1" and isinstance(j.get("notes"), str))
        if not ok and not why:
            why = "not an ai_memory_edit/1 file"
        if ok:
            ok, vid, why = save_owner_notes(mem, j["notes"], now)
        to = os.path.join(d, "done" if ok else "refused")
        os.makedirs(to, exist_ok=True)
        try:
            os.replace(f, os.path.join(to, n))
        except OSError:
            pass
        if not ok:
            atomic_write(os.path.join(to, n[:-len(".json")] + ".why"), why + "\n")
        out.append(core + ": owner notes edit " + n + (" saved as version " + vid if ok else " refused: " + why))
    return out
