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

// ----------------------------------------------------------- //
// news_export.h: the nightly text export of one day's object
// database, its import and the round trip (FORMAT.md), shared by the
// news object database (osa_news_db) and news learning
// (osa_news_learn_db): the export allow-list (only the database's
// export folder; never a folder the website uploads), write once (a
// changed day gets .vN), the checksum, import in tree order with
// forward references fixed in place. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_EXPORT_H
#define OSA_NEWS_EXPORT_H

#include <algorithm>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

#ifdef OSA_NEWS_GZIP
#include <zlib.h>
#endif

#include "osa_platform.h"
#include "news_objects.h"
#include "news_sha256.h"
#include "news_store.h"

namespace newsdb {

namespace fs = std::filesystem;

const std::string NEWS_EXPORT_TAG = "osa-news-export";
const std::string LEARN_EXPORT_TAG = "osa-news-learn-export";

// ---- the export file: gzipped text (DD.txt.gz); the checksum line is over the text, the file is its gzip ----
#ifdef OSA_NEWS_GZIP
const bool EXPORT_GZIP = true;
#else
const bool EXPORT_GZIP = false;            // no zlib on this build: plain DD.txt
#endif

// gzip of text, deterministic (no file name, time 0 in the header): the same day gives the same bytes
inline bool gzip_text(const std::string &text, std::string &out) {
#ifdef OSA_NEWS_GZIP
  z_stream z;
  memset(&z, 0, sizeof(z));
  if(deflateInit2(&z, 6, Z_DEFLATED, 15 + 16, 8, Z_DEFAULT_STRATEGY) != Z_OK) return false;
  out.resize(deflateBound(&z, (uLong)text.size()) + 64);
  z.next_in = (Bytef *)text.data(); z.avail_in = (uInt)text.size();
  z.next_out = (Bytef *)&out[0]; z.avail_out = (uInt)out.size();
  int rc = deflate(&z, Z_FINISH);
  out.resize(z.total_out);
  deflateEnd(&z);
  return rc == Z_STREAM_END;
#else
  out = text;
  return true;
#endif
}

// The text of an export file, gzipped or plain (by its first two bytes)
inline bool read_export_file(const std::string &path, std::string &text, std::string *why = nullptr) {
  std::ifstream in(path, std::ios::binary);
  if(!in) { if(why) *why = path + ": cannot be read"; return false; }
  std::string raw((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  if(raw.size() < 2 || (unsigned char)raw[0] != 0x1f || (unsigned char)raw[1] != 0x8b) { text = raw; return true; }
#ifdef OSA_NEWS_GZIP
  z_stream z;
  memset(&z, 0, sizeof(z));
  if(inflateInit2(&z, 15 + 32) != Z_OK) { if(why) *why = "zlib"; return false; }
  z.next_in = (Bytef *)raw.data(); z.avail_in = (uInt)raw.size();
  text.clear();
  char buf[1 << 16];
  int rc = Z_OK;
  while(rc != Z_STREAM_END) {
    z.next_out = (Bytef *)buf; z.avail_out = sizeof(buf);
    rc = inflate(&z, Z_NO_FLUSH);
    if(rc != Z_OK && rc != Z_STREAM_END) { inflateEnd(&z); if(why) *why = path + ": not a whole gzip file"; return false; }
    text.append(buf, sizeof(buf) - z.avail_out);
  }
  inflateEnd(&z);
  return true;
#else
  if(why) *why = path + " is gzipped and this build has no zlib";
  return false;
#endif
}

// The file an export goes to: <...>.txt.gz (gzipped), or the path as given when it names .gz / no zlib
inline std::string export_file_name(const std::string &path) {
  if(!EXPORT_GZIP) return path;
  if(path.size() > 3 && path.compare(path.size() - 3, 3, ".gz") == 0) return path;
  return path + ".gz";
}

// The existing export of a day (DD.txt.gz, else a plain DD.txt), '' when there is none
inline std::string existing_export(const std::string &path) {
  std::error_code ec;
  if(fs::exists(export_file_name(path), ec)) return export_file_name(path);
  if(fs::exists(path, ec)) return path;
  return "";
}

// A path is never an export target when it is anything the website uploads
inline bool public_path(const std::string &p);

// The export allow-list: an export is written only under <db>/news/export, or under OSA_NEWS_DB_TEST_EXPORTS (the
// tests' scratch folder; never set in production). Symbolic links are resolved first, so a link out of the
// allowed folder is refused too.
inline bool inside(const std::string &p, const std::string &dir) {
  std::error_code ec;
  fs::path abs = fs::absolute(p).lexically_normal(), pre;
  for(auto &part : abs) {                   // a link that points nowhere (yet) can't be resolved: refused
    pre /= part;
    if(fs::is_symlink(fs::symlink_status(pre, ec)) && !fs::exists(pre, ec)) return false;
  }
  fs::path a = fs::weakly_canonical(abs, ec);
  if(ec) return false;
  fs::path d = fs::weakly_canonical(fs::absolute(dir), ec);
  if(ec || d.empty()) return false;
  auto m = std::mismatch(d.begin(), d.end(), a.begin(), a.end());
  return m.first == d.end() && a != d;
}

// root: the database's export folder (<db>/news/export, <db>/news_learn/export)
inline bool export_allowed(const std::string &path, const std::string &root, std::string &why) {
  if(public_path(path)) { why = path + " is under a folder the website uploads"; return false; }
  const char *t = getenv("OSA_NEWS_DB_TEST_EXPORTS");
  if(inside(path, root) || (t && *t && inside(path, t))) return true;
  why = path + " is not under " + root + " (the only place exports are written)";
  return false;
}

inline std::string export_path(const std::string &root, const std::string &day) {
  return root + "/" + day.substr(0, 4) + "/" + day.substr(5, 2) + "/" + day.substr(8, 2) + ".txt";
}

inline bool public_path(const std::string &p) {
  fs::path path = fs::absolute(p).lexically_normal();
  std::vector<std::string> parts;
  for(auto &x : path) parts.push_back(x.string());
  for(size_t i = 0; i < parts.size(); i++) {
    if(parts[i] == "screeners" || parts[i] == "profiles") return true;
    if(parts[i] == "data" && i + 1 < parts.size() && parts[i + 1] == "fam") return true;
  }
  return false;
}


inline std::string esc_field(const std::string &s) {
  std::string o;
  for(char c : s) {
    switch(c) { case '\\': o += "\\\\"; break; case '\t': o += "\\t"; break; case '\n': o += "\\n"; break;
                case '\r': o += "\\r"; break; default: o += c; }
  }
  return o;
}

inline std::string unesc_field(const std::string &s) {
  std::string o;
  for(size_t i = 0; i < s.size(); i++) {
    if(s[i] != '\\' || i + 1 >= s.size()) { o += s[i]; continue; }
    char n = s[++i];
    o += n == 't' ? '\t' : n == 'n' ? '\n' : n == 'r' ? '\r' : n;
  }
  return o;
}

// The day's text: header, one object per line in tree order (preorder), the checksum line
inline bool export_day(DayStore &st, std::string &text, std::string *why = nullptr,
                       const std::string &tag = NEWS_EXPORT_TAG) {
  std::vector<std::unique_ptr<Object>> objs;
  std::vector<int> depths;
  bool bad = false;
  bool ok = st.consistent([&]() {           // every body read inside one consistent view (the seqlock)
    objs.clear(); bad = false;
    std::vector<int64_t> addrs;
    depths.clear();
    st.walk([&](Object &o, int d) { addrs.push_back(o.addr); depths.push_back(d); });
    for(int64_t a : addrs) {
      std::unique_ptr<Object> x = st.read(a);
      if(!x) { bad = true; return; }
      objs.push_back(std::move(x));
    }
  });
  if(!ok) { if(why) *why = "the writer kept the day busy"; return false; }
  if(bad) { if(why) *why = "unreadable object"; return false; }
  LocalIds lids;
  for(size_t i = 0; i < objs.size(); i++) lids[objs[i]->addr] = (int64_t)i + 1;
  std::string body, section;
  for(size_t i = 0; i < objs.size(); i++) {
    Object &o = *objs[i];
    // a section line per branch of the news day (docs/design/osa_news_branches.md): "#section market" before the
    // sessions and their stories, "#section world" before the world day; import skips '#' lines, the checksum
    // covers them
    if(i < depths.size() && depths[i] == 1) {
      std::string sec = o.cls == CLS_SESSION ? "market" : o.cls == CLS_WORLD_DAY ? "world" :
                        o.cls == CLS_CALENDAR_DAY ? "calendar" : "";
      if(!sec.empty() && sec != section) { body += "#section " + sec + "\n"; section = sec; }
    }
    TextWriter w(lids);
    w.body_ver = o.version();               // body version 2 members (Reaction / MarketReaction fill) are written
    o.common(w);
    o.members(w);
    o.prefix(w);                            // the story roots' vector member (first in the binary body, last here)
    auto p = lids.find(o.parent);
    std::string refs = "parent=" + (p != lids.end() ? std::to_string(p->second) : std::string("-"));
    body += std::string(class_name(o.cls)) + "\t" + std::to_string(i + 1) + "\t" + w.out + "\t" + refs + "\t" +
            esc_field(o.narrative) + "\n";
  }
  std::string head = "#" + tag + " 1 day=" + st.day + " objects=" + std::to_string(objs.size()) + "\n";
  Sha256 sha;
  sha.update(head); sha.update(body);
  text = head + body + "#checksum sha256=" + sha.hex() + " objects=" + std::to_string(objs.size()) + "\n";
  return true;
}

inline bool write_export(const std::string &text, const std::string &path, const std::string &root,
                         std::string &written) {
  std::string why;
  if(!export_allowed(path, root, why)) {
    std::cerr << "osa_news_db: refused: " << why << "\n";
    return false;
  }
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  // a finished day is written once; a changed day gets .vN (DD.txt.gz, DD.v2.txt.gz, ...; a plain DD.txt of before
  // counts as the first)
  std::string base = path;
  if(base.size() > 3 && base.compare(base.size() - 3, 3, ".gz") == 0) base = base.substr(0, base.size() - 3);
  std::string stem = base.size() > 4 && base.compare(base.size() - 4, 4, ".txt") == 0 ? base.substr(0, base.size() - 4) : base;
  std::string plain = base, target = export_file_name(base);
  for(int v = 2; fs::exists(target, ec) || fs::exists(plain, ec); v++) {
    std::string have, old;
    have = fs::exists(target, ec) ? target : plain;
    if(read_export_file(have, old) && old == text) { written = have; return true; }
    plain = stem + ".v" + std::to_string(v) + ".txt";
    target = export_file_name(plain);
  }
  std::string bytes;
  if(!gzip_text(text, bytes)) { std::cerr << "osa_news_db: gzip failed\n"; return false; }
  std::string tmp = target + ".tmp";
  { std::ofstream o(tmp, std::ios::binary); o << bytes; }
  if(!osaplat::durable_replace(tmp, target, fs::path(target).parent_path().string())) return false;
  written = target;
  return true;
}

// Builds a day's database from its export text (checksum checked); 0 = done
inline int import_day(const std::string &text, const std::string &day, const std::string &into, std::string &why,
                      const std::string &tag = NEWS_EXPORT_TAG) {
  std::istringstream in(text);
  std::string line, head;
  Sha256 sha;
  std::vector<std::string> lines;
  std::string checksum;
  while(std::getline(in, line)) {
    if(line.rfind("#checksum ", 0) == 0) { checksum = line; break; }
    if(line.rfind("#" + tag + " ", 0) == 0) head = line;
    sha.update(line + "\n");
    if(!line.empty() && line[0] != '#') lines.push_back(line);
  }
  if(head.find("day=" + day + " ") == std::string::npos) { why = "the export is not for " + day; return 2; }
  std::string want = sha.hex();
  if(checksum.find("sha256=" + want + " ") == std::string::npos) { why = "checksum mismatch: the export was changed"; return 2; }
  std::error_code ec;
  if(fs::exists(into + "/objects.gxd")) { why = into + " already holds a database"; return 2; }
  DayStore st;
  if(!st.open(into, day, true)) { why = "cannot create " + into; return 2; }
  // pass 1: every object's event id by local id; pass 2: the objects in order (a forward reference is fixed after)
  std::map<int64_t, std::string> ids;
  std::map<int64_t, int64_t> addrs;
  struct Row { std::string cls, members, refs, narrative; int64_t lid; };
  std::vector<Row> rows;
  for(auto &l : lines) {
    std::vector<std::string> f;
    size_t s = 0;
    for(int i = 0; i < 4; i++) { size_t t = l.find('\t', s); if(t == std::string::npos) break; f.push_back(l.substr(s, t - s)); s = t + 1; }
    f.push_back(l.substr(s));
    if(f.size() != 5) { why = "a line without 5 fields"; return 2; }
    int64_t lid = 0;
    try { lid = std::stoll(f[1]); } catch(const std::exception &) { why = "a line whose id is not a number: " + f[1].substr(0, 40); return 2; }
    Row r{f[0], f[2], f[3], unesc_field(f[4]), lid};
    auto m = parse_members(r.members);
    ids[r.lid] = unquote(m["event_id"]);
    rows.push_back(r);
  }
  std::vector<std::pair<int64_t, size_t>> fixups;   // (address, row) of objects whose references pointed forward
  int64_t root = 0, sessions[5] = {0, 0, 0, 0, 0};
  for(size_t i = 0; i < rows.size(); i++) {
    Row &r = rows[i];
    std::unique_ptr<Object> o = make_object(class_id(r.cls));
    if(!o) { why = "unknown class " + r.cls; return 2; }
    bool forward = false;
    try {
      TextReader tr(r.members, addrs, ids);
      o->common(tr); o->members(tr); o->prefix(tr);
      forward = tr.forward;
      // 11/19/2026: the body version the line shows (a version 1 root of an older day stays version 1, so its export
      // is the same line again; found by the replication rehearsal on 11/17's real day)
      if(o->latest_version() > 1) o->body_ver = (uint16_t)tr.seen;
    } catch(const std::exception &e) { why = std::string("line ") + std::to_string(r.lid) + ": " + e.what(); return 2; }
    o->narrative = r.narrative;
    int64_t parent = 0;
    if(r.refs.rfind("parent=", 0) == 0 && r.refs.substr(7) != "-") {
      int64_t pl = 0;
      try { pl = std::stoll(r.refs.substr(7)); } catch(const std::exception &) { why = "a parent that is not a number at line " + std::to_string(r.lid); return 2; }
      auto p = addrs.find(pl);
      if(p == addrs.end()) { why = "parent after child at line " + std::to_string(r.lid); return 2; }
      parent = p->second;
    }
    int64_t a = st.append(*o, parent);
    if(!a) { why = "write failed"; return 2; }
    addrs[r.lid] = a;
    if(forward) fixups.push_back({a, i});
    if(!parent && !root) root = a;                 // the day's root object (NewsDay, LearnDay)
    if(o->cls == CLS_SESSION) { int si = session_index(((NewsSession *)o.get())->kind); if(si >= 0) sessions[si] = a; }
  }
  // pass 3: every reference by local id now resolves to its address (the bodies keep their size)
  for(auto &fx : fixups) {
    Row &r = rows[fx.second];
    std::unique_ptr<Object> o = make_object(class_id(r.cls));
    TextReader tr(r.members, addrs, ids);
    o->common(tr); o->members(tr); o->prefix(tr);
    if(o->latest_version() > 1) o->body_ver = (uint16_t)tr.seen;
    o->narrative = r.narrative;
    std::unique_ptr<Object> cur = st.read(fx.first);
    o->addr = fx.first;
    if(encode(*o) != encode(*cur)) st.rewrite(*o);
  }
  st.set_root(root, sessions);
  st.commit_batch();
  st.close();
  return 0;
}


// Export, import into a scratch folder, export again: the two texts must be the same. text = the first export.
inline bool round_trip(const std::string &dir, const std::string &day, const std::string &var, std::string &text,
                       std::string &why, const std::string &tag = NEWS_EXPORT_TAG) {
  DayStore st;
  if(!st.open(dir, day, false)) { why = "no database for " + day; return false; }
  std::string b;
  if(!export_day(st, text, &why, tag)) return false;
  st.close();
  std::string scratch = var + "/osa_news_db/roundtrip/" + tag + "." + day + "." + std::to_string(osaplat::pid());
  std::error_code ec;
  fs::remove_all(scratch, ec);
  if(import_day(text, day, scratch, why, tag)) { why = "import failed: " + why; fs::remove_all(scratch, ec); return false; }
  DayStore st2;
  bool ok = st2.open(scratch, day, false) && export_day(st2, b, &why, tag);
  st2.close();
  fs::remove_all(scratch, ec);
  if(!ok) return false;
  if(text != b) { why = "the round trip is different"; return false; }
  return true;
}


} // namespace newsdb

#endif
