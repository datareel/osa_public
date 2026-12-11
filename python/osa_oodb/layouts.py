# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The byte layouts of production's replicated objects (osa_prod's C++ writers on the gxObjRepl roots), decoded in Python.

Every layout is little endian and comes from the C++ header named on its decoder, so a change there must change this
file (tests/test_layouts.py builds each layout byte for byte from those comments, and the live parity run,
osa_oodb.parity, compares every decoder with production's own exports).

    ONR1  news / news_learn objects      cpp/osa_news_db/news_repl.h
    ORT1  realtime and pattern records   cpp/osa_ingest/osa_realtime_repl.h (osa_pattern_ingest.cpp uses it too)
    ORTD  the realtime / pattern day mark
    ODR1  a learning / forecast day      cpp/osa_oodb/osa_dayrepl.h (the day's text export, zlib-compressed)
    OCN1  a forecast cone and its vector cpp/osa_sip_cone/cone_vector.h

Stdlib only. Nothing here opens a file: the bytes come from osa_oodb.node (datareel.Reader).
"""
from __future__ import annotations

import dataclasses
import struct
import zlib

MAGIC_NEWS = 0x31524e4f      # "ONR1"
MAGIC_RT = 0x3154524f        # "ORT1"
MAGIC_RT_MARK = 0x4454524f   # "ORTD"
MAGIC_DAY = struct.unpack('<I', b'ODR1')[0]
MAGIC_CONE = struct.unpack('<I', b'OCN1')[0]


class LayoutError(ValueError):
    """The bytes are not the layout they were read as (a short object, another magic or version)."""


def day_text(d: int) -> str:
    """yyyymmdd -> YYYY-MM-DD"""
    return '%04d-%02d-%02d' % (d // 10000, d // 100 % 100, d % 100)


def day_number(day: str) -> int:
    """YYYY-MM-DD... -> yyyymmdd (0 when it is not a day), as the C++ day_number"""
    if len(day) < 10 or day[4] != '-' or day[7] != '-':
        return 0
    try:
        return int(day[0:4] + day[5:7] + day[8:10])
    except ValueError:
        return 0


def fnv64(text: str, lower: bool = False) -> int:
    """FNV-1a 64 of the UTF-8 bytes (lower: each byte lower-cased first, as osa_pattern_ingest's by_tag hash)"""
    h = 1469598103934665603
    for c in text.encode('utf-8'):
        if lower and 65 <= c <= 90:
            c += 32
        h ^= c
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def news_repl_id(day: str, event_id: str) -> int:
    """news_repl.h repl_id: the object's id on every node (63 bits, never 0)"""
    h = fnv64(day + '/' + event_id) & 0x7FFFFFFFFFFFFFFF
    return h or 1


def rt_id(day: int, seq: int) -> int:
    """osa_realtime_repl.h rt_id: yyyymmdd << 36 | seq"""
    return (day << 36) | (seq & ((1 << 36) - 1))


def cone_object_id(cone_id: str) -> int:
    """cone_vector.h cone_object_id"""
    return (fnv64(cone_id) & 0x7FFFFFFFFFFFFFFF) | 1


# --------------------------------------------------------------------------------------------------------------
# ONR1: one news (or news learning) object: a 40-byte head, the story vector, the object's export line
# --------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass
class NewsObject:
    day: str
    cls_id: int
    time_us: int
    seq: int
    vector: tuple            # MarketStory 111 floats, WorldEvent 99; () for the others
    line: str                # CLASS \t ID \t MEMBERS \t parent=ID|- \t NARRATIVE (the replicated ids as local ids)


def decode_news(b: bytes) -> NewsObject:
    if len(b) < 40:
        raise LayoutError('a news object shorter than its 40-byte head')
    magic, ver, day, cls, time_us, seq, dim, nline = struct.unpack_from('<IIIIqQII', b, 0)
    if magic != MAGIC_NEWS or ver != 1:
        raise LayoutError('not an ONR1 version 1 news object')
    end = 40 + 4 * dim
    if end + nline != len(b):
        raise LayoutError('a news object of %d bytes, its head says %d' % (len(b), end + nline))
    vec = struct.unpack_from('<%df' % dim, b, 40) if dim else ()
    return NewsObject(day_text(day), cls, time_us, seq, vec, b[end:end + nline].decode('utf-8'))


# --------------------------------------------------------------------------------------------------------------
# ORT1: one realtime (or pattern) record: the record header (osa_record.h, 64 bytes), the payload, the keys
# --------------------------------------------------------------------------------------------------------------
RECORD_HEADER = struct.Struct('<IHHqqQQHbBBBHQII')      # osa_record.h RecordHeader, 64 bytes
assert RECORD_HEADER.size == 64


@dataclasses.dataclass
class RecordHeader:
    magic: int
    version: int
    kind: int
    event_us: int
    seen_us: int
    seq: int
    src_off: int
    src_file: int
    rating: int
    flags: int
    n_symbols: int
    node: int
    pad2: int
    id64: int
    crc32: int
    payload_len: int


@dataclasses.dataclass
class Record:
    day: str                 # '' for day 0 (osa_pattern_ingest's store records)
    header: RecordHeader
    payload: bytes           # the JSONL line (realtime, patterns), exactly as the writer read it
    tickers: list            # [(ticker, about)]
    sources: list
    vector: tuple            # version 2 (a trade, a pattern detection): the setup vector; () for version 1

    def text(self) -> str:
        return self.payload.decode('utf-8')

    def crc_ok(self) -> bool:
        return (zlib.crc32(self.payload) & 0xFFFFFFFF) == self.header.crc32


def decode_record(b: bytes) -> Record:
    if len(b) < 16 + 64:
        raise LayoutError('a record shorter than its heads')
    magic, ver, day, nt, ns = struct.unpack_from('<IIIHH', b, 0)
    if magic != MAGIC_RT or ver not in (1, 2):
        raise LayoutError('not an ORT1 version 1 / 2 record')
    at, vec = 16, ()
    if ver == 2:
        (dim,) = struct.unpack_from('<I', b, 16)
        if 20 + 4 * dim + 64 > len(b):
            raise LayoutError('a record vector past the end')
        vec = struct.unpack_from('<%df' % dim, b, 20)
        at = 20 + 4 * dim
    h = RecordHeader(*RECORD_HEADER.unpack_from(b, at))
    at += 64
    if at + h.payload_len > len(b):
        raise LayoutError('a record payload past the end')
    payload = bytes(b[at:at + h.payload_len])
    at += h.payload_len
    tickers, sources = [], []
    for _ in range(nt):
        if at >= len(b):
            raise LayoutError('a record ticker key past the end')
        n = b[at]
        at += 1
        if at + n + 1 > len(b):
            raise LayoutError('a record ticker key past the end')
        tickers.append((bytes(b[at:at + n]).decode('utf-8', 'replace'), 1 if b[at + n] else 0))
        at += n + 1
    for _ in range(ns):
        if at >= len(b):
            raise LayoutError('a record source key past the end')
        n = b[at]
        at += 1
        if at + n > len(b):
            raise LayoutError('a record source key past the end')
        sources.append(bytes(b[at:at + n]).decode('utf-8', 'replace'))
        at += n
    if at != len(b):
        raise LayoutError('%d bytes after a record' % (len(b) - at))
    return Record(day_text(day) if day else '', h, payload, tickers, sources, vec)


@dataclasses.dataclass
class DayMark:
    day: str
    last_seq: int
    records: int
    first: int               # the first record's fingerprint


def decode_day_mark(b: bytes) -> DayMark:
    """osa_realtime_repl.h ReplDayMark {u32 magic, u32 day, u64 last_seq, u64 records, u64 first}"""
    if len(b) != 32:
        raise LayoutError('a day mark of %d bytes (32)' % len(b))
    magic, day, last, recs, first = struct.unpack('<IIQQQ', b)
    if magic != MAGIC_RT_MARK:
        raise LayoutError('not an ORTD day mark')
    return DayMark(day_text(day) if day else '', last, recs, first)


# --------------------------------------------------------------------------------------------------------------
# ODR1: one day of a day-organized database (learning, forecast): the day's text export, zlib-compressed
# --------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass
class DayText:
    day: str
    text: str
    vector: tuple            # version 2 (the learning DB's learning/day/v1): the day vector; () for version 1


def decode_day(b: bytes) -> DayText:
    if len(b) < 24:
        raise LayoutError('a day object shorter than its head')
    magic, ver, day, nbytes, fnv = struct.unpack_from('<IIIIQ', b, 0)
    if magic != MAGIC_DAY or ver not in (1, 2):
        raise LayoutError('not an ODR1 version 1 / 2 day')
    at, vec = 24, ()
    if ver == 2:
        if len(b) < 28:
            raise LayoutError('a version 2 day without its dimension')
        (dim,) = struct.unpack_from('<I', b, 24)
        if 28 + 4 * dim > len(b):
            raise LayoutError('a day vector past the end')
        vec = struct.unpack_from('<%df' % dim, b, 28)
        at = 28 + 4 * dim
    try:
        raw = zlib.decompress(bytes(b[at:]))       # zlib's compress2 (osa_dayrepl.h gz), not a gzip file
    except zlib.error as e:
        raise LayoutError('a day text that does not unzip: %s' % e) from None
    if len(raw) != nbytes:
        raise LayoutError('a day text of %d bytes, its head says %d' % (len(raw), nbytes))
    text = raw.decode('utf-8')
    if fnv64(text) != fnv:
        raise LayoutError('a day text whose FNV-64 is not its head\'s')
    return DayText(day_text(day), text, vec)


# --------------------------------------------------------------------------------------------------------------
# OCN1: one forecast cone (forecast/cone/v1)
# --------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass
class Cone:
    day: str
    cone_id: str             # <stamp>|<ticker>|<phase>
    vector: tuple            # 56 floats (cone_vector.h names each slot)

    @property
    def ticker(self) -> str:
        parts = self.cone_id.split('|')
        return parts[1] if len(parts) > 1 else ''


def decode_cone(b: bytes) -> Cone:
    if len(b) < 18:
        raise LayoutError('a cone shorter than its head')
    magic, ver, day, dim = struct.unpack_from('<IIII', b, 0)
    if magic != MAGIC_CONE or ver != 1:
        raise LayoutError('not an OCN1 version 1 cone')
    at = 16 + 4 * dim
    if at + 2 > len(b):
        raise LayoutError('a cone vector past the end')
    vec = struct.unpack_from('<%df' % dim, b, 16)
    (n,) = struct.unpack_from('<H', b, at)
    if at + 2 + n != len(b):
        raise LayoutError('a cone id that is not the rest of the object')
    return Cone(day_text(day), bytes(b[at + 2:]).decode('utf-8'), vec)
