# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes python/osa/charts/font_metrics.py: the DejaVu Sans advance widths (Book, Bold, Oblique) the SVG charts measure
text with, read from the font files given on the command line (standard library only: cmap, hmtx, glyf, head).

    python3 tools/charts/make_font_metrics.py DejaVuSans.ttf DejaVuSans-Bold.ttf DejaVuSans-Oblique.ttf

Only numbers are kept (the glyph advance widths of the characters the charts use and the "lp" ink box), no outline."""
import struct
import sys

CHARS = [chr(c) for c in range(32, 127)] + list("→←↑↓·−éÉ°…–— ")


class TTF:
    def __init__(self, path):
        with open(path, "rb") as f:
            self.b = f.read()
        n = struct.unpack(">H", self.b[4:6])[0]
        self.t = {}
        for i in range(n):
            tag, _cs, off, ln = struct.unpack(">4sIII", self.b[12 + 16 * i:28 + 16 * i])
            self.t[tag.decode()] = (off, ln)

    def u16(self, o):
        return struct.unpack(">H", self.b[o:o + 2])[0]

    def i16(self, o):
        return struct.unpack(">h", self.b[o:o + 2])[0]

    def u32(self, o):
        return struct.unpack(">I", self.b[o:o + 4])[0]

    def upem(self):
        return self.u16(self.t["head"][0] + 18)

    def cmap(self):
        base = self.t["cmap"][0]
        n = self.u16(base + 2)
        for i in range(n):
            pid, eid, off = self.u16(base + 4 + 8 * i), self.u16(base + 6 + 8 * i), self.u32(base + 8 + 8 * i)
            if pid == 3 and eid in (1, 10) and self.u16(base + off) == 4:
                return self._fmt4(base + off)
        raise SystemExit("no format 4 cmap")

    def _fmt4(self, o):
        segx2 = self.u16(o + 6)
        ends, starts, deltas, ros = o + 14, o + 16 + segx2, o + 16 + 2 * segx2, o + 16 + 3 * segx2
        m = {}
        for s in range(segx2 // 2):
            end, start = self.u16(ends + 2 * s), self.u16(starts + 2 * s)
            delta, ro = self.i16(deltas + 2 * s), self.u16(ros + 2 * s)
            for c in range(start, end + 1):
                if c == 0xFFFF:
                    continue
                if ro == 0:
                    g = (c + delta) & 0xFFFF
                else:
                    g = self.u16(ros + 2 * s + ro + 2 * (c - start))
                    if g:
                        g = (g + delta) & 0xFFFF
                m[c] = g
        return m

    def advances(self):
        nh = self.u16(self.t["hhea"][0] + 34)
        o = self.t["hmtx"][0]
        adv = [self.u16(o + 4 * i) for i in range(nh)]
        return lambda g: adv[g] if g < nh else adv[-1]

    def bbox(self, g):
        head = self.t["head"][0]
        long_loca = self.i16(head + 50) == 1
        lo = self.t["loca"][0]
        start = self.u32(lo + 4 * g) if long_loca else 2 * self.u16(lo + 2 * g)
        end = self.u32(lo + 4 * g + 4) if long_loca else 2 * self.u16(lo + 2 * g + 2)
        if end == start:
            return None
        o = self.t["glyf"][0] + start
        return self.i16(o + 2), self.i16(o + 4), self.i16(o + 6), self.i16(o + 8)


def metrics(path):
    f = TTF(path)
    cm, adv = f.cmap(), f.advances()
    w = {}
    for ch in CHARS:
        g = cm.get(ord(ch))
        if g is not None:
            w[ch] = adv(g)
    l_box, p_box = f.bbox(cm[ord("l")]), f.bbox(cm[ord("p")])
    return {"upem": f.upem(), "widths": w, "lp_top": l_box[3], "lp_bottom": p_box[1], "missing": adv(0)}


def main(argv):
    if len(argv) != 4:
        sys.stderr.write(__doc__)
        return 64
    out = ['# Copyright (c) 2026 DataReel Software Development',
           '# SPDX-License-Identifier: GPL-3.0-or-later',
           '# Licensed under the GNU GPL v3 or later with the additional terms in',
           '# NOTICE. Not financial advice: for data analysis only.',
           '"""font_metrics: DejaVu Sans advance widths (font units) for the SVG charts\' text measuring, written by',
           'tools/charts/make_font_metrics.py from the font files (numbers only). STYLES[style] = (units per em, "lp" ink top,',
           '"lp" ink bottom, the missing glyph\'s width, {char: width}).',
           '',
           'Font metrics: the widths are derived from the DejaVu Sans fonts (DejaVu changes are in the public domain;',
           'the Bitstream Vera glyphs they extend are Copyright (c) 2003 by Bitstream, Inc., Bitstream Vera is a trademark',
           'of Bitstream, Inc.), used under the Bitstream Vera Fonts license. No font file or glyph outline is included."""', "", "STYLES = {"]
    for name, path in zip(("regular", "bold", "oblique"), argv[1:]):
        m = metrics(path)
        items = ", ".join("%r: %d" % (k, v) for k, v in sorted(m["widths"].items()))
        out.append("    %r: (%d, %d, %d, %d, {%s})," % (name, m["upem"], m["lp_top"], m["lp_bottom"], m["missing"], items))
    out.append("}")
    sys.stdout.write("\n".join(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
