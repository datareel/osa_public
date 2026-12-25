// SPDX-License-Identifier: GPL-3.0-or-later
#include "docx.h"

#include <zlib.h>

#include <cstdint>
#include <numeric>

namespace osa::admin {

namespace {
const char *kNs = "xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"";   // public-endpoint: XML namespace
const char *kHead = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\n";
void le(std::string &o, std::uint32_t v, int bytes) {
  for(int i = 0; i < bytes; i++) o += static_cast<char>((v >> (8 * i)) & 0xff);
}
std::string run(const std::string &text, const std::string &color, bool bold, int half_points) {
  std::string p;
  if(bold) p += "<w:b/>";
  if(!color.empty()) p += "<w:color w:val=\"" + Docx::xml(color) + "\"/>";
  if(half_points) p += "<w:sz w:val=\"" + std::to_string(half_points) + "\"/>";
  return "<w:r>" + (p.empty() ? "" : "<w:rPr>" + p + "</w:rPr>") + "<w:t xml:space=\"preserve\">" + Docx::xml(text) + "</w:t></w:r>";
}
}  // namespace

std::string Docx::xml(const std::string &s) {
  std::string o;
  for(char c : s) {
    if(c == '&') o += "&amp;";
    else if(c == '<') o += "&lt;";
    else if(c == '>') o += "&gt;";
    else if(c == '"') o += "&quot;";
    else if(static_cast<unsigned char>(c) < 32) o += ' ';
    else o += c;
  }
  return o;
}

void Docx::heading(const std::string &text, int level) {
  body_ += "<w:p><w:pPr><w:pStyle w:val=\"Heading" + std::to_string(level == 1 ? 1 : 2) + "\"/><w:keepNext/></w:pPr>" + run(text, "", false, 0) + "</w:p>";
}
void Docx::paragraph(const std::string &text) { body_ += "<w:p>" + run(text, "", false, 0) + "</w:p>"; }

void Docx::table(const std::vector<std::string> &head, const std::vector<std::vector<DocxCell>> &rows, const std::vector<int> &widths) {
  const int page = 14400, sum = std::max(1, std::accumulate(widths.begin(), widths.end(), 0));   // twips
  auto width = [&](size_t i) { return std::to_string(page * (i < widths.size() ? widths[i] : 1) / sum); };
  std::string t = "<w:tbl><w:tblPr><w:tblW w:w=\"" + std::to_string(page) + "\" w:type=\"dxa\"/><w:tblBorders>";
  for(const char *b : {"top", "left", "bottom", "right", "insideH", "insideV"})
    t += std::string("<w:") + b + " w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"BFBFBF\"/>";
  t += "</w:tblBorders><w:tblLayout w:type=\"fixed\"/></w:tblPr><w:tblGrid>";
  for(size_t i = 0; i < head.size(); i++) t += "<w:gridCol w:w=\"" + width(i) + "\"/>";
  t += "</w:tblGrid>";
  auto cell = [&](size_t i, const DocxCell &c, bool bold) {
    return "<w:tc><w:tcPr><w:tcW w:w=\"" + width(i) + "\" w:type=\"dxa\"/>" + (bold ? "<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"E7ECF3\"/>" : "") +
           "</w:tcPr><w:p>" + run(c.text, c.color, bold, 17) + "</w:p></w:tc>";
  };
  t += "<w:tr><w:trPr><w:tblHeader/></w:trPr>";
  for(size_t i = 0; i < head.size(); i++) t += cell(i, {head[i], ""}, true);
  t += "</w:tr>";
  for(const auto &r : rows) {
    t += "<w:tr>";
    for(size_t i = 0; i < head.size(); i++) t += cell(i, i < r.size() ? r[i] : DocxCell{}, false);
    t += "</w:tr>";
  }
  body_ += t + "</w:tbl><w:p/>";   // Word needs a paragraph after a table
}

std::string Docx::bytes() const {
  const std::string rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships", pkg = "http://schemas.openxmlformats.org/package/2006/";   // public-endpoint: XML namespace
  const std::string wml = "application/vnd.openxmlformats-officedocument.wordprocessingml.";
  auto style = [](const char *id, const char *name, int size) {
    return std::string("<w:style w:type=\"paragraph\" w:styleId=\"") + id + "\"><w:name w:val=\"" + name +
           "\"/><w:pPr><w:spacing w:before=\"200\" w:after=\"80\"/></w:pPr><w:rPr><w:b/><w:color w:val=\"1F3864\"/><w:sz w:val=\"" + std::to_string(size) +
           "\"/></w:rPr></w:style>";
  };
  return zip_stored({
      {"[Content_Types].xml", std::string(kHead) + "<Types xmlns=\"" + pkg + "content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/word/document.xml\" ContentType=\"" + wml + "document.main+xml\"/><Override PartName=\"/word/styles.xml\" ContentType=\"" + wml + "styles+xml\"/></Types>"},
      {"_rels/.rels", std::string(kHead) + "<Relationships xmlns=\"" + pkg + "relationships\"><Relationship Id=\"rId1\" Type=\"" + rel + "/officeDocument\" Target=\"word/document.xml\"/></Relationships>"},
      {"word/_rels/document.xml.rels", std::string(kHead) + "<Relationships xmlns=\"" + pkg + "relationships\"><Relationship Id=\"rId1\" Type=\"" + rel + "/styles\" Target=\"styles.xml\"/></Relationships>"},
      {"word/styles.xml", std::string(kHead) + "<w:styles " + kNs + "><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii=\"Calibri\" w:hAnsi=\"Calibri\"/><w:sz w:val=\"20\"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after=\"60\"/></w:pPr></w:pPrDefault></w:docDefaults>" + style("Heading1", "heading 1", 32) + style("Heading2", "heading 2", 24) + "</w:styles>"},
      {"word/document.xml", std::string(kHead) + "<w:document " + kNs + "><w:body>" + body_ + "<w:sectPr><w:pgSz w:w=\"15840\" w:h=\"12240\" w:orient=\"landscape\"/><w:pgMar w:top=\"720\" w:right=\"720\" w:bottom=\"720\" w:left=\"720\" w:header=\"400\" w:footer=\"400\" w:gutter=\"0\"/></w:sectPr></w:body></w:document>"},
  });
}

std::string zip_stored(const std::vector<std::pair<std::string, std::string>> &files) {
  std::string out, dir;
  for(const auto &f : files) {
    const std::uint32_t at = static_cast<std::uint32_t>(out.size()), size = static_cast<std::uint32_t>(f.second.size());
    const std::uint32_t crc = static_cast<std::uint32_t>(::crc32(0, reinterpret_cast<const Bytef *>(f.second.data()), size));
    auto common = [&](std::string &o) {   // version needed .. extra length: the same in both headers
      le(o, 20, 2), le(o, 0x0800, 2), le(o, 0, 2), le(o, 0, 2), le(o, 0x21, 2);   // UTF-8 names, stored, 1980-01-01
      le(o, crc, 4), le(o, size, 4), le(o, size, 4), le(o, static_cast<std::uint32_t>(f.first.size()), 2), le(o, 0, 2);
    };
    le(out, 0x04034b50, 4), common(out);
    out += f.first + f.second;
    le(dir, 0x02014b50, 4), le(dir, 20, 2), common(dir);
    le(dir, 0, 2), le(dir, 0, 2), le(dir, 0, 2), le(dir, 0, 4), le(dir, at, 4);
    dir += f.first;
  }
  const std::uint32_t at = static_cast<std::uint32_t>(out.size()), n = static_cast<std::uint32_t>(files.size());
  out += dir;
  le(out, 0x06054b50, 4), le(out, 0, 2), le(out, 0, 2), le(out, n, 2), le(out, n, 2);
  le(out, static_cast<std::uint32_t>(dir.size()), 4), le(out, at, 4), le(out, 0, 2);
  return out;
}

}  // namespace osa::admin
