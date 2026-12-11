# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_oodb: every replicated object layout built byte for byte from the C++ headers' comments, decoded back; the text
export parser on a small export with its checksum; the index spec read from a folder's *.def files.

    cd python && python3 -m unittest discover -s osa_oodb/tests

Offline and stdlib only (the datareel package is not needed: no node is opened here; osa_oodb.parity -
`python3 -m osa_oodb parity` - checks the decoders against production's own exports).
"""
import hashlib
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from osa_oodb import export, layouts, node  # noqa: E402


def record_header(**kw):
    f = dict(magic=0x4352534f, version=1, kind=1, event_us=1795100000000000, seen_us=1795100000500000, seq=7,
             src_off=1234, src_file=2, rating=-2, flags=1, n_symbols=1, node=115, pad2=0, id64=0xabcdef,
             crc32=0, payload_len=0)
    f.update(kw)
    return f, layouts.RECORD_HEADER.pack(*f.values())


class Layouts(unittest.TestCase):
    def test_news(self):
        line = 'NewsItem\t42\tevent_id="news:2026-11-19:item:1" time_us=1 node=115 src="s" src_off=3\tparent=7\tAn item'
        vec = [0.5, -1.25, 3.0]
        b = struct.pack('<IIIIqQII', 0x31524e4f, 1, 20261119, 3, 1795100000000000, 9, len(vec), len(line.encode()))
        b += struct.pack('<3f', *vec) + line.encode()
        o = layouts.decode_news(b)
        self.assertEqual((o.day, o.cls_id, o.seq, o.vector, o.line), ('2026-11-19', 3, 9, tuple(vec), line))
        with self.assertRaises(layouts.LayoutError):
            layouts.decode_news(b[:-1])
        with self.assertRaises(layouts.LayoutError):
            layouts.decode_news(b'ONR2' + b[4:])

    def test_record_v1_v2(self):
        payload = b'{"id":"x","ticker":"ABC"}'
        f, h = record_header(crc32=zlib.crc32(payload), payload_len=len(payload))
        keys = bytes([3]) + b'ABC' + bytes([1]) + bytes([6]) + b'finviz'
        b1 = struct.pack('<IIIHH', 0x3154524f, 1, 20261120, 1, 1) + h + payload + keys
        r = layouts.decode_record(b1)
        self.assertEqual((r.day, r.header.kind, r.header.seq, r.header.rating, r.header.node), ('2026-11-20', 1, 7, -2, 115))
        self.assertEqual((r.payload, r.tickers, r.sources, r.vector), (payload, [('ABC', 1)], ['finviz'], ()))
        self.assertTrue(r.crc_ok())
        vec = [1.0, 2.0]
        b2 = struct.pack('<IIIHHI', 0x3154524f, 2, 0, 0, 0, 2) + struct.pack('<2f', *vec) + h + payload
        r2 = layouts.decode_record(b2)
        self.assertEqual((r2.day, r2.vector, r2.tickers), ('', (1.0, 2.0), []))
        with self.assertRaises(layouts.LayoutError):
            layouts.decode_record(b1 + b'x')                       # bytes after the keys

    def test_day_mark(self):
        m = layouts.decode_day_mark(struct.pack('<IIQQQ', 0x4454524f, 20261120, 60184, 60184, 99))
        self.assertEqual((m.day, m.last_seq, m.records, m.first), ('2026-11-20', 60184, 60184, 99))

    def test_day_text_v1_v2(self):
        text = '#osa-learn-export 1 day=2026-11-18 objects=0\n#checksum sha256=x objects=0\n'
        z = zlib.compress(text.encode(), 6)
        head = struct.pack('<IIIIQ', 0x3152444f, 1, 20261118, len(text), layouts.fnv64(text))
        d = layouts.decode_day(head + z)
        self.assertEqual((d.day, d.text, d.vector), ('2026-11-18', text, ()))
        head2 = struct.pack('<IIIIQ', 0x3152444f, 2, 20261118, len(text), layouts.fnv64(text))
        d2 = layouts.decode_day(head2 + struct.pack('<I2f', 2, 0.25, 0.5) + z)
        self.assertEqual(d2.vector, (0.25, 0.5))
        bad = struct.pack('<IIIIQ', 0x3152444f, 1, 20261118, len(text), layouts.fnv64(text) ^ 1)
        with self.assertRaises(layouts.LayoutError):
            layouts.decode_day(bad + z)

    def test_cone(self):
        cid = '20261120T093500|ABC|regular'
        v = [float(i) for i in range(56)]
        b = struct.pack('<IIII', 0x314e434f, 1, 20261120, 56) + struct.pack('<56f', *v) + struct.pack('<H', len(cid)) + cid.encode()
        c = layouts.decode_cone(b)
        self.assertEqual((c.day, c.cone_id, c.ticker, len(c.vector)), ('2026-11-20', cid, 'ABC', 56))

    def test_ids(self):
        self.assertEqual(layouts.rt_id(20261120, 5), (20261120 << 36) | 5)
        self.assertEqual(layouts.day_number('2026-11-20T09:30'), 20261120)
        self.assertEqual(layouts.day_number('nope'), 0)
        self.assertEqual(layouts.fnv64(''), 1469598103934665603)
        self.assertTrue(0 < layouts.news_repl_id('2026-11-19', 'news:x') < 2 ** 63)
        self.assertEqual(layouts.cone_object_id('a') & 1, 1)


class Export(unittest.TestCase):
    def _export(self, lines):
        body = ''.join(line + '\n' for line in lines)
        sha = hashlib.sha256(body.encode()).hexdigest()
        n = sum(1 for line in lines if line and not line.startswith('#'))
        return body + '#checksum sha256=%s objects=%d\n' % (sha, n)

    def test_parse(self):
        text = self._export([
            '#osa-news-export 1 day=2026-11-19 objects=2',
            '#section market',
            'NewsDay\t1\tevent_id="d" time_us=5 tags=["a","b \\"q\\""] x=[1.5,nan] r=-\tparent=-\tThe day',
            'NewsItem\t2\tevent_id="i" raw="shadow" cls="no" day=@other\tparent=1\tline\\twith tab',
        ])
        d = export.ExportDay.parse(text)
        self.assertEqual((d.kind, d.day, d.sections), ('news', '2026-11-19', ['market']))
        day, item = d.objects
        self.assertEqual(day.tags, ['a', 'b "q"'])
        self.assertEqual(day.x[0], 1.5)
        self.assertTrue(day.x[1] != day.x[1])                   # nan
        self.assertIsNone(day.ref('r'))
        self.assertEqual(item.parent, day)
        self.assertEqual(day.children, [item])
        self.assertEqual(item.narrative, 'line\twith tab')
        self.assertEqual((item.cls, item.members['cls'], item.members['raw']), ('NewsItem', 'no', 'shadow'))
        self.assertEqual(item.ref('day'), ('@', 'other'))
        self.assertEqual(d.by_id['i'], item)
        with self.assertRaises(export.ExportError):
            export.ExportDay.parse(text.replace('The day', 'Changed'))

    def test_count_checked(self):
        text = self._export(['#osa-learn-export 1 day=2026-11-18 objects=5', 'TradingDay\t1\tevent_id="t"\tparent=-\tx'])
        with self.assertRaises(export.ExportError):
            export.ExportDay.parse(text)
        self.assertEqual(len(export.ExportDay.parse(text, verify=False).objects), 1)


class IndexSpec(unittest.TestCase):
    def test_from_def_files(self):
        with tempfile.TemporaryDirectory() as t:
            for name, body in [('news-objects.news_day_objects.ix.btx.def', 'B:8:4\n'),
                               ('news-story_market.news_vec_market.vix.def', 'V:40:111'),
                               ('realtime-records.realtime_rt_day.ix.btx.def', 'B:8:4'),
                               ('junk.def', 'B:8:4'), ('bad.x.ix.btx.def', 'Q:1:2')]:
                Path(t, name).write_text(body)
            self.assertEqual(node.index_spec(t, 'news'),
                             'news_day_objects:news-objects:B:8:4,news_vec_market:news-story_market:V:40:111')
            self.assertEqual(len(node.index_spec(t).split(',')), 3)


if __name__ == '__main__':
    unittest.main()
