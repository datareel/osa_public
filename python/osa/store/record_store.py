# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The record store behind the "oodb" memory backend.

The engine keeps it in DataReel's object database (a binary data file, two B-tree indexes and a journal). Which
format this twin keeps is not decided yet, so this module is the small interface the memories use, with a JSON
Lines stand-in behind it: one folder per database, records.jsonl holding {"seq", "key", "body"} lines in commit
order. A binary reader and writer can replace JsonlRecordStore later without touching its users.

The same contract as the engine's: a put of a stored key is a no-op ("exists"); a reader stops at the first sign of
damage (a seq that goes backwards or skips, a bad line) and reports it; the ONE writer holds writer.lock for its
life (a second writer is refused).
"""
import fcntl
import json
import os
from dataclasses import dataclass

from osa.core.json_io import WriteRefused, append_jsonl, write_allowed


@dataclass
class DbRecord:
    seq: int = 0
    key: str = ""
    body: str = ""


class RecordStore:
    """The interface: put / read_all / get / count."""

    def put(self, key, body):
        """("added" | "exists" | "failed", why)."""
        raise NotImplementedError

    def read_all(self):
        """(records in seq order, why): why is "" when the walk was clean, else the damage (records = what was read
        before it)."""
        raise NotImplementedError

    def get(self, key):
        """(record or None, why)."""
        recs, why = self.read_all()
        if why:
            return None, why
        for r in recs:
            if r.key == key:
                return r, ""
        return None, ""

    def recover(self):
        """Replays what a crash left (nothing to do for the stand-in). (ok, why)."""
        return True, ""


class JsonlRecordStore(RecordStore):
    def __init__(self, folder):
        self.dir = folder
        self.path = os.path.join(folder, "records.jsonl")

    def _read_lines(self):
        """(lines, why): the file's lines under a shared flock (the writer appends under an exclusive one). A last
        line with no newline is damage here: a put writes its whole line under the lock, so only a crash or a cut
        file leaves one."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC)
        except FileNotFoundError:
            return [], ""
        except OSError as e:
            return [], "cannot read %s: %s" % (self.path, e.strerror)
        chunks = []
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            while True:
                b = os.read(fd, 65536)
                if not b:
                    break
                chunks.append(b)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        data = b"".join(chunks)
        lines = data.split(b"\n")[:-1]
        if data and not data.endswith(b"\n"):
            return lines, "damage: a torn last record in " + self.path
        return lines, ""

    def read_all(self):
        lines, torn = self._read_lines()
        out = []
        for i, line in enumerate(lines):
            try:
                j = json.loads(line.decode("utf-8"))
            except ValueError:
                return out, "damage: line %d of %s is not JSON" % (i + 1, self.path)
            if (not isinstance(j, dict) or not isinstance(j.get("seq"), int) or not isinstance(j.get("key"), str)
                    or not isinstance(j.get("body"), str)):
                return out, "damage: record %d is not a store record" % (i + 1)
            if j["seq"] != len(out) + 1:
                return out, "damage: seq %d where %d was due" % (j["seq"], len(out) + 1)
            out.append(DbRecord(j["seq"], j["key"], j["body"]))
        return out, torn

    def put(self, key, body):
        recs, why = self.read_all()
        if why:
            return "failed", why
        if any(r.key == key for r in recs):
            return "exists", ""
        ok, why = append_jsonl(self.path, {"seq": len(recs) + 1, "key": key, "body": body})
        return ("added", "") if ok else ("failed", why)


class WriterClaim:
    """The ONE writer of a database: writer.lock held (flock, non-blocking) for the life of this object."""

    def __init__(self):
        self.fd = -1

    def claim(self, folder):
        """(ok, why)."""
        path = os.path.join(folder, "writer.lock")
        if not write_allowed(path):
            return False, str(WriteRefused("refused: %s is outside the twin's data folder" % path))
        try:
            os.makedirs(folder, exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
        except OSError as e:
            return False, "cannot open %s: %s" % (path, e.strerror)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False, "another process is the writer of " + folder
        self.fd = fd
        return True, ""

    def held(self):
        return self.fd >= 0

    def release(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __del__(self):
        self.release()


def open_record_store(folder):
    """The store of a database folder (the stand-in for now)."""
    return JsonlRecordStore(folder)

