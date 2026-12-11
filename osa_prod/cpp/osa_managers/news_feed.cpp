/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// news_feed.cpp - RSS 2.0 / Atom entries (port of parse_feed in python/osa_news/osa_news/apis/framework.py) with
// expat, the parser ElementTree uses: the same tree (an element's text = the character data before its first
// child), the same entry order (root.iter(): document order, nested entries too) and the same error text.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_apis.h"

#include <expat.h>

#include <memory>

namespace osan {

namespace {

struct Node {
  std::string name;                                   // the local name
  std::vector<std::pair<std::string, std::string>> attrs;
  std::string text;
  bool has_child = false;
  std::vector<std::unique_ptr<Node>> children;
};

struct Builder {
  std::unique_ptr<Node> root;
  std::vector<Node *> stack;
};

std::string local(const char *n) {
  std::string s(n);
  size_t p = s.rfind('}');
  return p == std::string::npos ? s : s.substr(p + 1);
}

// ElementTree keeps a namespaced attribute as '{uri}name': get('href') sees only the plain ones
std::string attr_key(const char *n) {
  std::string s(n);
  size_t p = s.find('}');
  return p == std::string::npos ? s : "{" + s;
}

void XMLCALL on_start(void *ud, const char *name, const char **atts) {
  Builder *b = (Builder *)ud;
  auto n = std::make_unique<Node>();
  n->name = local(name);
  for (int i = 0; atts[i]; i += 2) n->attrs.emplace_back(attr_key(atts[i]), atts[i + 1]);
  Node *raw = n.get();
  if (b->stack.empty()) {
    b->root = std::move(n);
  } else {
    b->stack.back()->has_child = true;
    b->stack.back()->children.push_back(std::move(n));
  }
  b->stack.push_back(raw);
}

void XMLCALL on_end(void *ud, const char *) {
  Builder *b = (Builder *)ud;
  if (!b->stack.empty()) b->stack.pop_back();
}

void XMLCALL on_text(void *ud, const char *s, int len) {
  Builder *b = (Builder *)ud;
  if (!b->stack.empty() && !b->stack.back()->has_child) b->stack.back()->text.append(s, len);
}

// Python's str.strip() for the text (Unicode white space)
std::string strip(const std::string &s) { return py_strip(s); }

const std::string *attr(const Node &n, const char *k) {
  for (auto &a : n.attrs)
    if (a.first == k) return &a.second;
  return nullptr;
}

void collect(Node *n, std::vector<Node *> &out) {
  if (n->name == "item" || n->name == "entry") out.push_back(n);
  for (auto &c : n->children) collect(c.get(), out);
}

bool has(const ojson &rec, const char *k) { return rec.contains(k); }

std::string sget(const ojson &rec, const char *k) {
  auto it = rec.find(k);
  return it != rec.end() && it->is_string() ? it->get<std::string>() : std::string();
}

}  // namespace

std::vector<ojson> parse_feed(const std::string &body_in) {
  // body.lstrip(b'\xef\xbb\xbf').strip()
  size_t a = 0;
  while (a < body_in.size() && ((unsigned char)body_in[a] == 0xef || (unsigned char)body_in[a] == 0xbb ||
                                (unsigned char)body_in[a] == 0xbf))
    ++a;
  auto ws = [](char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\x0b' || c == '\x0c'; };
  while (a < body_in.size() && ws(body_in[a])) ++a;
  size_t e = body_in.size();
  while (e > a && ws(body_in[e - 1])) --e;
  std::string body = body_in.substr(a, e - a);

  Builder b;
  XML_Parser p = XML_ParserCreateNS(nullptr, '}');
  XML_SetUserData(p, &b);
  XML_SetElementHandler(p, on_start, on_end);
  XML_SetCharacterDataHandler(p, on_text);
  if (XML_Parse(p, body.data(), (int)body.size(), 1) == XML_STATUS_ERROR) {
    XML_Error code = XML_GetErrorCode(p);
    std::string msg = XML_ErrorString(code);
    long line = (long)XML_GetCurrentLineNumber(p), col = (long)XML_GetCurrentColumnNumber(p);
    XML_ParserFree(p);
    throw PyError("ParseError", msg + ": line " + std::to_string(line) + ", column " + std::to_string(col));
  }
  XML_ParserFree(p);
  std::vector<ojson> out;
  if (!b.root) return out;
  std::vector<Node *> entries;
  collect(b.root.get(), entries);
  for (Node *en : entries) {
    ojson rec = ojson::object();
    rec["categories"] = ojson::array();
    for (auto &cp : en->children) {
      Node &child = *cp;
      const std::string &name = child.name;
      std::string text = strip(child.text);
      if (name == "link") {
        const std::string *href = attr(child, "href");
        const std::string *rel = attr(child, "rel");
        if (href && !href->empty() && (rel == nullptr || *rel == "alternate" || !has(rec, "link")))
          rec["link"] = *href;
        else if (!text.empty())
          rec["link"] = text;
      } else if (name == "category") {
        const std::string *term = attr(child, "term");
        rec["categories"].push_back(term && !term->empty() ? *term : text);
      } else if (name == "source") {
        const std::string *url = attr(child, "url");
        rec["source"] = !text.empty() ? text : (url ? *url : std::string());
      } else if (!has(rec, name.c_str())) {
        rec[name] = text;
      }
    }
    rec["title"] = has(rec, "title") ? rec["title"] : ojson("");
    std::string summary = sget(rec, "description");
    if (summary.empty()) summary = sget(rec, "summary");
    if (summary.empty()) summary = sget(rec, "content");
    rec["summary"] = summary;
    std::string t = sget(rec, "pubDate");
    if (t.empty()) t = sget(rec, "published");
    if (t.empty()) t = sget(rec, "updated");
    if (t.empty()) t = sget(rec, "date");
    rec["time"] = t;
    out.push_back(rec);
  }
  return out;
}

}  // namespace osan
