// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_feed_xml.h"

#include <expat.h>

#include <memory>
#include <stdexcept>

namespace osa::news {

namespace {
struct Node {
  std::string name;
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
std::string attr_key(const char *n) {
  std::string s(n);
  return s.find('}') == std::string::npos ? s : "{" + s;
}
void XMLCALL on_start(void *ud, const char *name, const char **atts) {
  auto *b = static_cast<Builder *>(ud);
  auto n = std::make_unique<Node>();
  n->name = local(name);
  for(int i = 0; atts[i]; i += 2) n->attrs.emplace_back(attr_key(atts[i]), atts[i + 1]);
  Node *raw = n.get();
  if(b->stack.empty()) b->root = std::move(n);
  else {
    b->stack.back()->has_child = true;
    b->stack.back()->children.push_back(std::move(n));
  }
  b->stack.push_back(raw);
}
void XMLCALL on_end(void *ud, const char *) {
  auto *b = static_cast<Builder *>(ud);
  if(!b->stack.empty()) b->stack.pop_back();
}
void XMLCALL on_text(void *ud, const char *s, int len) {
  auto *b = static_cast<Builder *>(ud);
  if(!b->stack.empty() && !b->stack.back()->has_child) b->stack.back()->text.append(s, static_cast<size_t>(len));
}
const std::string *attr(const Node &n, const char *k) {
  for(auto &a : n.attrs)
    if(a.first == k) return &a.second;
  return nullptr;
}
void collect(Node *n, std::vector<Node *> &out) {
  if(n->name == "item" || n->name == "entry") out.push_back(n);
  for(auto &c : n->children) collect(c.get(), out);
}
}  // namespace

std::string fget(const OJ &rec, const char *k) {
  auto it = rec.find(k);
  return it != rec.end() && it->is_string() ? it->get<std::string>() : std::string();
}

std::vector<OJ> parse_feed(const std::string &body_in) {
  size_t a = 0;
  while(a < body_in.size() && (static_cast<unsigned char>(body_in[a]) == 0xef || static_cast<unsigned char>(body_in[a]) == 0xbb ||
                               static_cast<unsigned char>(body_in[a]) == 0xbf))
    ++a;
  auto ws = [](char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\x0b' || c == '\x0c'; };
  while(a < body_in.size() && ws(body_in[a])) ++a;
  size_t e = body_in.size();
  while(e > a && ws(body_in[e - 1])) --e;
  std::string body = body_in.substr(a, e - a);
  Builder b;
  XML_Parser p = XML_ParserCreateNS(nullptr, '}');
  XML_SetUserData(p, &b);
  XML_SetElementHandler(p, on_start, on_end);
  XML_SetCharacterDataHandler(p, on_text);
  if(XML_Parse(p, body.data(), static_cast<int>(body.size()), 1) == XML_STATUS_ERROR) {
    std::string msg = XML_ErrorString(XML_GetErrorCode(p));
    long line = static_cast<long>(XML_GetCurrentLineNumber(p));
    XML_ParserFree(p);
    throw std::runtime_error("not a feed (" + msg + ", line " + std::to_string(line) + ")");
  }
  XML_ParserFree(p);
  std::vector<OJ> out;
  if(!b.root) return out;
  // osa_prod: a well-formed page that is not a feed (a login or error page in XHTML) is a failure, not "no news"
  if(b.root->name != "rss" && b.root->name != "feed" && b.root->name != "RDF")
    throw std::runtime_error("not a feed (root element <" + b.root->name + ">)");
  std::vector<Node *> entries;
  collect(b.root.get(), entries);
  for(Node *en : entries) {
    OJ rec = OJ::object();
    rec["categories"] = OJ::array();
    for(auto &cp : en->children) {
      Node &child = *cp;
      const std::string &name = child.name;
      std::string text = strip(child.text);
      if(name == "link") {
        const std::string *href = attr(child, "href");
        const std::string *rel = attr(child, "rel");
        if(href && !href->empty() && (rel == nullptr || *rel == "alternate" || !rec.contains("link"))) rec["link"] = *href;
        else if(!text.empty()) rec["link"] = text;
      } else if(name == "category") {
        const std::string *term = attr(child, "term");
        rec["categories"].push_back(term && !term->empty() ? *term : text);
      } else if(name == "source") {
        const std::string *url = attr(child, "url");
        rec["source"] = !text.empty() ? text : (url ? *url : std::string());
      } else if(!rec.contains(name)) {
        rec[name] = text;
      }
    }
    if(!rec.contains("title")) rec["title"] = "";
    std::string summary = fget(rec, "description");
    if(summary.empty()) summary = fget(rec, "summary");
    if(summary.empty()) summary = fget(rec, "content");
    rec["summary"] = summary;
    std::string t = fget(rec, "pubDate");
    if(t.empty()) t = fget(rec, "published");
    if(t.empty()) t = fget(rec, "updated");
    if(t.empty()) t = fget(rec, "date");
    rec["time"] = t;
    out.push_back(rec);
  }
  return out;
}

}  // namespace osa::news
