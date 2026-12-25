// SPDX-License-Identifier: GPL-3.0-or-later
// A small Word file: headings, paragraphs and tables, landscape. Five stored (not compressed) zip members; no library.
#pragma once
#include <string>
#include <vector>

namespace osa::admin {

struct DocxCell {
  std::string text;
  std::string color;   // "00803C", "" = the default
};
class Docx {
public:
  void heading(const std::string &text, int level);   // 1 or 2
  void paragraph(const std::string &text);
  // widths: relative; the head row is repeated on each page
  void table(const std::vector<std::string> &head, const std::vector<std::vector<DocxCell>> &rows, const std::vector<int> &widths);
  std::string bytes() const;                          // the .docx file
  static std::string xml(const std::string &s);       // escaped; control characters dropped

private:
  std::string body_;
};
// Stored zip: name -> content, in order
std::string zip_stored(const std::vector<std::pair<std::string, std::string>> &files);

}  // namespace osa::admin
