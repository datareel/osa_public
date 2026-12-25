# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""json_io: the ONE place the twin reads and writes files: atomic replace (temp + fsync + rename), JSON object reads,
appends of JSON lines under an exclusive flock. JSON is used only at I/O boundaries; programs work on typed objects.

The twin is a development copy: it writes only inside its own data folder ($OSA_PUBLIC_DATA) or the system's
temporary folder (tests). Every write below checks that first (write_allowed) and refuses anything else, so a wrong
path can never touch the shared data the twin reads.
"""
import fcntl
import json
import os
import tempfile


class WriteRefused(OSError):
    """A write outside the twin's own data folder (or the temporary folder)."""


def data_root():
    """The twin's data root: $OSA_PUBLIC_DATA, or "" when it is not set (the twin never guesses a path)."""
    return os.environ.get("OSA_PUBLIC_DATA", "")


def _norm(p):
    return os.path.realpath(os.path.abspath(p))


def inside(target, root):
    """True when target is root or below it (both resolved)."""
    if not target or not root:
        return False
    t, r = _norm(target), _norm(root)
    return t == r or t.startswith(r.rstrip(os.sep) + os.sep)


def write_allowed(path):
    """A write may go only inside the twin's data root or the temporary folder."""
    roots = [tempfile.gettempdir()]
    if data_root():
        roots.append(data_root())
    return any(inside(path, r) for r in roots)


def _check(path):
    if not write_allowed(path):
        raise WriteRefused("refused: %s is outside the twin's data folder ($OSA_PUBLIC_DATA)" % path)


def dumps(obj):
    """A compact JSON line as the engine writes it (keys sorted, no spaces, UTF-8 kept)."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def dump1(obj):
    """The engine's dump(1): one space of indent per level, keys sorted, UTF-8 kept."""
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False)


def read_text(path):
    """The whole file as text; None when it cannot be read."""
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "surrogateescape")
    except OSError:
        return None


def read_json(path):
    """(value, why): the parsed file, or (None, why) when missing or not valid JSON."""
    text = read_text(path)
    if text is None:
        return None, "cannot read " + path
    try:
        return json.loads(text), ""
    except ValueError:
        return None, path + " is not valid JSON"


def _mkparent(path):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)


def _write_all(fd, data):
    off = 0
    while off < len(data):
        off += os.write(fd, data[off:])


def atomic_write(path, text):
    """Replace path atomically: write path.tmp.<pid>, fsync, rename over path. Creates the parent folder.
    (True, "") or (False, why)."""
    try:
        _check(path)
    except WriteRefused as e:
        return False, str(e)
    data = text.encode("utf-8", "surrogateescape") if isinstance(text, str) else text
    try:
        _mkparent(path)
    except OSError:
        pass
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_CLOEXEC, 0o644)
    except OSError as e:
        return False, "cannot create %s: %s" % (tmp, e.strerror)
    try:
        try:
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.rename(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False, "cannot write %s: %s" % (path, e.strerror)
    return True, ""


def append_jsonl(path, record):
    """Append one compact JSON line (exclusive flock on the file while writing). Creates the parent folder."""
    try:
        _check(path)
        _mkparent(path)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_CLOEXEC, 0o644)
    except WriteRefused as e:
        return False, str(e)
    except OSError as e:
        return False, "cannot open %s: %s" % (path, e.strerror)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _write_all(fd, (dumps(record) + "\n").encode("utf-8"))
        return True, ""
    except OSError:
        return False, "cannot append to " + path
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_jsonl(path):
    """(records, bad_lines): every JSON line of a file, read under a shared flock (writers append under an exclusive
    one). A last line with no newline is a write still in progress or torn by a crash: skipped, not "bad"."""
    data = b""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return [], 0
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        chunks = []
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
        data = b"".join(chunks)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    out, bad, pos = [], 0, 0
    while pos < len(data):
        nl = data.find(b"\n", pos)
        if nl < 0:
            break   # the unfinished last line
        line = data[pos:nl]
        pos = nl + 1
        if not line:
            continue
        try:
            out.append(json.loads(line.decode("utf-8")))
        except ValueError:
            bad += 1
    return out, bad


class FileMark:
    """Where a reader got to in an append-only file: its inode and the byte offset of the first byte not read yet."""

    def __init__(self, ino=0, off=0):
        self.ino = ino
        self.off = off


def locked_read_append(path, mark, decide):
    """Read-then-append under one exclusive flock (dedupe against every line, then append, with no other writer in
    between). The bytes from mark.off to the end are passed to decide(tail, reset) (reset: the file was replaced or is
    shorter than the mark, so tail is the whole file); decide returns the text to append ("" = nothing). A file that
    does not end in a newline gets one first, so a torn line is never glued to the next record. The append is
    fsync'ed before the lock is released; mark moves to the new end. (True, "") or (False, why)."""
    try:
        _check(path)
        _mkparent(path)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_CLOEXEC, 0o644)
    except WriteRefused as e:
        return False, str(e)
    except OSError as e:
        return False, "cannot open %s: %s" % (path, e.strerror)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        st = os.fstat(fd)
        size = st.st_size
        reset = False
        if mark.ino != st.st_ino or mark.off > size:
            mark.off = 0
            reset = True
        mark.ino = st.st_ino
        tail = os.pread(fd, size - mark.off, mark.off) if size > mark.off else b""
        torn = size > 0 and os.pread(fd, 1, size - 1) != b"\n"
        add = decide(tail.decode("utf-8", "surrogateescape"), reset)
        if add:
            if torn:
                add = "\n" + add
            _write_all(fd, add.encode("utf-8", "surrogateescape"))
            os.fsync(fd)
        mark.off = os.fstat(fd).st_size
        return True, ""
    except OSError as e:
        return False, "cannot append to %s: %s" % (path, e.strerror)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def with_lock(path, fn):
    """Run fn() while holding an exclusive flock on path + ".lock" (a check-then-write that must not race another
    process). (True, "") or (False, why)."""
    lp = path + ".lock"
    try:
        _check(lp)
        _mkparent(path)
        fd = os.open(lp, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    except WriteRefused as e:
        return False, str(e)
    except OSError as e:
        return False, "cannot open %s: %s" % (lp, e.strerror)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        fn()
        return True, ""
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def renamed_source(s):
    """A record's "source", or the feeds owner, as written before the rename: "v2" is this program ("osa"), "osa_prod" was the
    old one ("old_osa"). Any other value is returned as it is."""
    return "osa" if s == "v2" else "old_osa" if s in ("osa_prod", "osa_v1") else s
