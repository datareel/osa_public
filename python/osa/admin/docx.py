# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A small Word file (the twin of the engine's admin/docx): headings, paragraphs and tables, landscape. Five stored
(not compressed) zip members; no library."""
import struct
import zlib

_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def xml(s):
    """escaped; control characters dropped (a space)"""
    o = []
    for c in s:
        if c == "&":
            o.append("&amp;")
        elif c == "<":
            o.append("&lt;")
        elif c == ">":
            o.append("&gt;")
        elif c == '"':
            o.append("&quot;")
        elif ord(c) < 32:
            o.append(" ")
        else:
            o.append(c)
    return "".join(o)


def _run(text, color, bold, half_points):
    p = ""
    if bold:
        p += "<w:b/>"
    if color:
        p += '<w:color w:val="' + xml(color) + '"/>'
    if half_points:
        p += '<w:sz w:val="%d"/>' % half_points
    return ("<w:r>" + ("<w:rPr>" + p + "</w:rPr>" if p else "") + '<w:t xml:space="preserve">' + xml(text) +
            "</w:t></w:r>")


class Docx:
    def __init__(self):
        self.body = ""

    def heading(self, text, level):   # 1 or 2
        self.body += ('<w:p><w:pPr><w:pStyle w:val="Heading%d"/><w:keepNext/></w:pPr>' % (1 if level == 1 else 2) +
                      _run(text, "", False, 0) + "</w:p>")

    def paragraph(self, text):
        self.body += "<w:p>" + _run(text, "", False, 0) + "</w:p>"

    def table(self, head, rows, widths):
        """rows: lists of (text, color) cells; widths: relative; the head row is repeated on each page."""
        page, total = 14400, max(1, sum(widths))   # twips

        def width(i):
            return str(page * (widths[i] if i < len(widths) else 1) // total)
        t = '<w:tbl><w:tblPr><w:tblW w:w="%d" w:type="dxa"/><w:tblBorders>' % page
        for b in ("top", "left", "bottom", "right", "insideH", "insideV"):
            t += '<w:' + b + ' w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
        t += '</w:tblBorders><w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>'
        for i in range(len(head)):
            t += '<w:gridCol w:w="' + width(i) + '"/>'
        t += "</w:tblGrid>"

        def cell(i, c, bold):
            return ('<w:tc><w:tcPr><w:tcW w:w="' + width(i) + '" w:type="dxa"/>' +
                    ('<w:shd w:val="clear" w:color="auto" w:fill="E7ECF3"/>' if bold else "") + "</w:tcPr><w:p>" +
                    _run(c[0], c[1], bold, 17) + "</w:p></w:tc>")
        t += "<w:tr><w:trPr><w:tblHeader/></w:trPr>"
        for i, h in enumerate(head):
            t += cell(i, (h, ""), True)
        t += "</w:tr>"
        for r in rows:
            t += "<w:tr>"
            for i in range(len(head)):
                t += cell(i, r[i] if i < len(r) else ("", ""), False)
            t += "</w:tr>"
        self.body += t + "</w:tbl><w:p/>"   # Word needs a paragraph after a table

    def bytes(self):
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        pkg = "http://schemas.openxmlformats.org/package/2006/"
        wml = "application/vnd.openxmlformats-officedocument.wordprocessingml."

        def style(sid, name, size):
            return ('<w:style w:type="paragraph" w:styleId="' + sid + '"><w:name w:val="' + name +
                    '"/><w:pPr><w:spacing w:before="200" w:after="80"/></w:pPr><w:rPr><w:b/><w:color w:val="1F3864"/>'
                    '<w:sz w:val="%d"/></w:rPr></w:style>' % size)
        return zip_stored([
            ("[Content_Types].xml", _HEAD + '<Types xmlns="' + pkg + 'content-types"><Default Extension="rels" '
             'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
             'ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="' + wml +
             'document.main+xml"/><Override PartName="/word/styles.xml" ContentType="' + wml + 'styles+xml"/></Types>'),
            ("_rels/.rels", _HEAD + '<Relationships xmlns="' + pkg + 'relationships"><Relationship Id="rId1" Type="' +
             rel + '/officeDocument" Target="word/document.xml"/></Relationships>'),
            ("word/_rels/document.xml.rels", _HEAD + '<Relationships xmlns="' + pkg + 'relationships"><Relationship '
             'Id="rId1" Type="' + rel + '/styles" Target="styles.xml"/></Relationships>'),
            ("word/styles.xml", _HEAD + "<w:styles " + _NS + '><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts '
             'w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="20"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
             '<w:spacing w:after="60"/></w:pPr></w:pPrDefault></w:docDefaults>' + style("Heading1", "heading 1", 32) +
             style("Heading2", "heading 2", 24) + "</w:styles>"),
            ("word/document.xml", _HEAD + "<w:document " + _NS + "><w:body>" + self.body +
             '<w:sectPr><w:pgSz w:w="15840" w:h="12240" w:orient="landscape"/><w:pgMar w:top="720" w:right="720" '
             'w:bottom="720" w:left="720" w:header="400" w:footer="400" w:gutter="0"/></w:sectPr></w:body>'
             "</w:document>"),
        ])


def zip_stored(files):
    """A stored zip: [(name, text)] in order -> bytes (UTF-8 names, 1980-01-01)."""
    out, d = bytearray(), bytearray()
    for name, content in files:
        nb = name.encode("utf-8")
        cb = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        at, size, crc = len(out), len(cb), zlib.crc32(cb) & 0xffffffff
        common = struct.pack("<HHHHHIIIHH", 20, 0x0800, 0, 0, 0x21, crc, size, size, len(nb), 0)
        out += struct.pack("<I", 0x04034b50) + common + nb + cb
        d += struct.pack("<IH", 0x02014b50, 20) + common + struct.pack("<HHHII", 0, 0, 0, 0, at) + nb
    at, n = len(out), len(files)
    out += d
    out += struct.pack("<IHHHHIIH", 0x06054b50, 0, 0, n, n, len(d), at, 0)
    return bytes(out)
