# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
A small .docx writer (no python-docx on the OSA nodes, no installs needed): headings, paragraphs, tables with a
header row, cell colours and bold text, and portrait or landscape pages. Word and Google Docs open the result.

    doc = Docx(landscape=True)
    doc.heading('Journal 2026-11-02', 1)
    doc.paragraph('text', bold=False, color='C00000')
    doc.table([['Ticker', 'P&L'], ['INO', '-294.72']], colors=[None, 'C00000'], widths=None)
    doc.save(path)

Only the parts the journal needs; the XML is escaped, so any text (news headlines) is safe.
"""
from __future__ import annotations

import zipfile
from xml.sax.saxutils import escape

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W}">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="18"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="200" w:after="80"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:before="160" w:after="60"/><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="22"/></w:rPr></w:style>
<w:style w:type="table" w:styleId="Grid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>
<w:top w:val="single" w:sz="4" w:color="BFBFBF"/><w:left w:val="single" w:sz="4" w:color="BFBFBF"/>
<w:bottom w:val="single" w:sz="4" w:color="BFBFBF"/><w:right w:val="single" w:sz="4" w:color="BFBFBF"/>
<w:insideH w:val="single" w:sz="4" w:color="BFBFBF"/><w:insideV w:val="single" w:sz="4" w:color="BFBFBF"/>
</w:tblBorders></w:tblPr></w:style>
</w:styles>"""


def _run(text, bold=False, color=None, size=None) -> str:
    props = ''.join(p for p in ('<w:b/>' if bold else '', f'<w:color w:val="{color}"/>' if color else '',
                               f'<w:sz w:val="{size}"/>' if size else ''))
    parts = str(text).split('\n')
    body = '<w:br/>'.join(f'<w:t xml:space="preserve">{escape(p)}</w:t>' for p in parts)
    return f'<w:r>{"<w:rPr>" + props + "</w:rPr>" if props else ""}{body}</w:r>'


class Docx:
    def __init__(self, landscape: bool = False):
        self.landscape = landscape
        self.body: list[str] = []

    def heading(self, text, level: int = 1) -> None:
        self.body.append(f'<w:p><w:pPr><w:pStyle w:val="Heading{level}"/></w:pPr>{_run(text)}</w:p>')

    def paragraph(self, text='', bold=False, color=None, size=None) -> None:
        self.body.append(f'<w:p>{_run(text, bold, color, size)}</w:p>')

    def table(self, rows: list, colors: list | None = None, fills: list | None = None, bold_rows: set | None = None,
              align_right: set | None = None, size: int | None = None) -> None:
        """rows[0] is the header (bold, shaded); colors / fills: per row a text colour / cell fill (hex) or None;
        bold_rows: row indexes in bold; align_right: column indexes right-aligned (money)."""
        colors = colors or [None] * len(rows)
        fills = fills or [None] * len(rows)
        bold_rows = bold_rows or set()
        align_right = align_right or set()
        out = ['<w:tbl><w:tblPr><w:tblStyle w:val="Grid"/><w:tblW w:w="0" w:type="auto"/></w:tblPr>']
        for i, row in enumerate(rows):
            header = i == 0
            out.append('<w:tr>' + ('<w:trPr><w:tblHeader/></w:trPr>' if header else ''))
            for j, cell in enumerate(row):
                fill = 'D9E2F3' if header else fills[i] if i < len(fills) else None
                shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ''
                jc = '<w:jc w:val="right"/>' if (j in align_right and not header) else ''
                out.append(f'<w:tc><w:tcPr>{shade}</w:tcPr><w:p><w:pPr>{jc}</w:pPr>'
                           f'{_run("" if cell is None else cell, header or i in bold_rows, None if header else colors[i] if i < len(colors) else None, size)}'
                           '</w:p></w:tc>')
            out.append('</w:tr>')
        out.append('</w:tbl>')
        self.body.append(''.join(out))
        self.paragraph('')

    def xml(self) -> str:
        w, h = (16838, 11906) if self.landscape else (11906, 16838)       # A4 in twentieths of a point
        orient = ' w:orient="landscape"' if self.landscape else ''
        sect = (f'<w:sectPr><w:pgSz w:w="{w}" w:h="{h}"{orient}/>'
                '<w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720" w:header="360" w:footer="360" w:gutter="0"/>'
                '</w:sectPr>')
        return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W}"><w:body>'
                + ''.join(self.body) + sect + '</w:body></w:document>')

    def save(self, path) -> None:
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('[Content_Types].xml', CONTENT_TYPES)
            z.writestr('_rels/.rels', RELS)
            z.writestr('word/_rels/document.xml.rels', DOC_RELS)
            z.writestr('word/styles.xml', STYLES)
            z.writestr('word/document.xml', self.xml())
