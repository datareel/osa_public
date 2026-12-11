// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

osa_settings model: see settings_model.h
*/
// ----------------------------------------------------------- //
#include "settings_model.h"

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fstream>
#include <sstream>

namespace osaset {

// ----------------------------------------------------------- //
// Text helpers
// ----------------------------------------------------------- //
std::string Lower(std::string s)
{
  for(char &c : s) c = (char)tolower((unsigned char)c);
  return s;
}

std::string Trim(const std::string &s)
{
  size_t a = s.find_first_not_of(" \t\r\n\f\v");
  if(a == std::string::npos) return "";
  size_t b = s.find_last_not_of(" \t\r\n\f\v");
  return s.substr(a, b - a + 1);
}

static std::string Str(const ojson &j, const char *key)
{
  auto it = j.find(key);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

static bool ReadText(const std::string &path, std::string &out)
{
  std::ifstream in(path, std::ios::binary);
  if(!in) return false;
  std::ostringstream ss;
  ss << in.rdbuf();
  out = ss.str();
  return true;
}

// ----------------------------------------------------------- //
// SHA-256 (settings_store.sha: the first 16 hex digits)
// ----------------------------------------------------------- //
namespace {
const uint32_t K[64] = {
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2 };

inline uint32_t Rot(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

std::string Sha256Hex(const std::string &msg)
{
  uint32_t h[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
  std::string m = msg;
  uint64_t bits = (uint64_t)msg.size() * 8;
  m.push_back((char)0x80);
  while(m.size() % 64 != 56) m.push_back(0);
  for(int i = 7; i >= 0; i--) m.push_back((char)((bits >> (i * 8)) & 0xff));
  uint32_t w[64];
  for(size_t off = 0; off < m.size(); off += 64) {
    for(int i = 0; i < 16; i++) {
      const unsigned char *p = (const unsigned char *)m.data() + off + i * 4;
      w[i] = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
    }
    for(int i = 16; i < 64; i++) {
      uint32_t s0 = Rot(w[i - 15], 7) ^ Rot(w[i - 15], 18) ^ (w[i - 15] >> 3);
      uint32_t s1 = Rot(w[i - 2], 17) ^ Rot(w[i - 2], 19) ^ (w[i - 2] >> 10);
      w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
    for(int i = 0; i < 64; i++) {
      uint32_t S1 = Rot(e, 6) ^ Rot(e, 11) ^ Rot(e, 25);
      uint32_t ch = (e & f) ^ (~e & g);
      uint32_t t1 = hh + S1 + ch + K[i] + w[i];
      uint32_t S0 = Rot(a, 2) ^ Rot(a, 13) ^ Rot(a, 22);
      uint32_t mj = (a & b) ^ (a & c) ^ (b & c);
      uint32_t t2 = S0 + mj;
      hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
  }
  char out[65];
  for(int i = 0; i < 8; i++) snprintf(out + i * 8, 9, "%08x", h[i]);
  return std::string(out, 64);
}
} // namespace

// Python's read_text(): universal newlines (\r\n and \r read as \n)
static std::string Universal(const std::string &raw)
{
  if(raw.find('\r') == std::string::npos) return raw;
  std::string out;
  out.reserve(raw.size());
  for(size_t i = 0; i < raw.size(); i++) {
    if(raw[i] == '\r') { out.push_back('\n'); if(i + 1 < raw.size() && raw[i + 1] == '\n') i++; }
    else out.push_back(raw[i]);
  }
  return out;
}

std::string Sha16(const std::string &text) { return Sha256Hex(text).substr(0, 16); }

std::string FileSha(const std::string &path)
{
  std::string raw;
  if(!ReadText(path, raw)) return "";
  return Sha16(Universal(raw));
}

// ----------------------------------------------------------- //
// The description of the tabs
// ----------------------------------------------------------- //
bool Describe::Parse(const ojson &j, std::string &error)
{
  try {
    raw = j;
    window = Str(j, "window");
    wm_class = Str(j, "wm_class");
    title = Str(j, "title");
    data_dir = Str(j, "data_dir");
    manager_dir = Str(j, "manager_dir");
    split = j.value("split", false);
    live_paths = j.value("live_paths", false);
    const ojson &st = j.at("store");
    store_root = Str(st, "root"); store_log = Str(st, "log"); store_backups = Str(st, "backups");
    has_history_targets = j.contains("history_targets") && j["history_targets"].is_array();
    history_targets.clear();
    if(has_history_targets) for(const auto &n : j["history_targets"]) history_targets.push_back(n.get<std::string>());
    groups.clear();
    for(auto it = j.at("groups").begin(); it != j.at("groups").end(); ++it) {
      Group g;
      g.id = it.key();
      g.name = Str(*it, "name");
      g.about = Str(*it, "about");
      for(const auto &s : (*it).at("settings")) {
        Spec p;
        p.key = Str(s, "key"); p.label = Str(s, "label"); p.kind = Str(s, "kind"); p.help = Str(s, "help");
        p.impact = Str(s, "impact"); p.unit = Str(s, "unit"); p.caution = Str(s, "caution"); p.live = Str(s, "live");
        if(s.contains("min") && s["min"].is_number()) { p.has_min = true; p.min = s["min"].get<double>(); }
        if(s.contains("max") && s["max"].is_number()) { p.has_max = true; p.max = s["max"].get<double>(); }
        if(s.contains("choices")) for(const auto &c : s["choices"]) p.choices.push_back(c.get<std::string>());
        g.settings.push_back(p);
      }
      groups[g.id] = g;
    }
    targets.clear();
    for(const auto &t : j.at("targets")) {
      Target x;
      x.name = Str(t, "name"); x.title = Str(t, "title"); x.path = Str(t, "path"); x.section = Str(t, "section");
      x.tab = Str(t, "tab"); x.kind = Str(t, "kind"); x.mode = Str(t, "mode"); x.api = Str(t, "api");
      x.apply_note = Str(t, "apply_note");
      x.shared = t.value("shared", false);
      x.implemented = t.value("implemented", true);
      for(const auto &g : t.at("groups")) x.group_ids.push_back(g.get<std::string>());
      x.defaults = t.at("defaults");
      targets.push_back(x);
    }
    api_titles.clear(); accounts.clear();
    if(j.contains("api_titles")) for(auto it = j["api_titles"].begin(); it != j["api_titles"].end(); ++it)
      api_titles[it.key()] = it.value().get<std::string>();
    if(j.contains("accounts")) for(auto it = j["accounts"].begin(); it != j["accounts"].end(); ++it)
      accounts[it.key()] = it.value().get<std::string>();
    analyzer_options = j.value("analyzer_options", ojson::object());
    ratings.clear(); kind_lists.clear();
    if(j.contains("kinds") && j["kinds"].is_object())
      for(auto it = j["kinds"].begin(); it != j["kinds"].end(); ++it)
        for(const auto &r : it.value()) kind_lists[it.key()].push_back(r.get<std::string>());
    if(kind_lists.count("ratings")) ratings = kind_lists["ratings"];
    const ojson &c = j.at("core");
    core_name = Str(c, "name"); core_note = Str(c, "note"); core_root = Str(c, "root"); core_main = Str(c, "main");
    core_error = Str(c, "error");
    core_production = c.value("production", true);
    cores.clear();
    if(c.contains("cores")) for(const auto &k : c["cores"]) {
      CoreChoiceInfo ci;
      ci.name = Str(k, "name"); ci.label = Str(k, "label"); ci.root = Str(k, "root");
      ci.production = k.value("production", false);
      cores.push_back(ci);
    }
    switch_unset.clear(); switch_set.clear();
    if(c.contains("switch_unset")) for(const auto &v : c["switch_unset"]) switch_unset.push_back(v.get<std::string>());
    if(c.contains("switch_set")) for(auto it = c["switch_set"].begin(); it != c["switch_set"].end(); ++it)
      switch_set[it.key()] = it.value().get<std::string>();
    fingerprint_files.clear();
    if(j.contains("fingerprint_files")) for(const auto &f : j["fingerprint_files"]) fingerprint_files.push_back(f.get<std::string>());
  }
  catch(const std::exception &e) {
    error = std::string("bad settings description: ") + e.what();
    return false;
  }
  return true;
}

const Target *Describe::FindTarget(const std::string &name) const
{
  for(const Target &t : targets) if(t.name == name) return &t;
  return nullptr;
}

std::vector<const Group *> Describe::Groups(const Target &t) const
{
  std::vector<const Group *> out;
  for(const std::string &id : t.group_ids) {
    auto it = groups.find(id);
    if(it != groups.end()) out.push_back(&it->second);
  }
  return out;
}

std::vector<const Spec *> Describe::Specs(const Target &t) const
{
  std::vector<const Spec *> out;
  for(const Group *g : Groups(t)) for(const Spec &s : g->settings) out.push_back(&s);
  return out;
}

const Spec *Describe::FindSpec(const Target &t, const std::string &key) const
{
  for(const Group *g : Groups(t)) for(const Spec &s : g->settings) if(s.key == key) return &s;
  return nullptr;
}

// ----------------------------------------------------------- //
// The description cache
// ----------------------------------------------------------- //
std::string CachePath(const std::vector<std::string> &args)
{
  std::string key;
  for(const std::string &a : args) key += a + '\x1f';
  for(const char *v : { "HOME", "OSA_DATA", "OSAdata", "OSAvar", "OSA_CORE", "OSA_CORE_MAIN_DATA", "OSA_SIP_MANAGER_DIR",
                        "OSA_SETTINGS_DIR", "OPEN_STOCK_REPO", "OSA_SETTINGS_TEST", "OSA_SETTINGS_PYTHON", "USER" }) {
    const char *e = getenv(v);
    key += std::string(v) + "=" + (e ? e : "") + '\x1f';
  }
  const char *xdg = getenv("XDG_CACHE_HOME");
  const char *home = getenv("HOME");
  std::string dir = xdg && *xdg ? std::string(xdg) : std::string(home ? home : "/tmp") + "/.cache";
  return dir + "/osa_settings/describe_" + Sha16(key) + ".json";
}

ojson Fingerprint(const std::vector<std::string> &files)
{
  ojson out = ojson::array();
  for(const std::string &f : files) {
    struct stat st;
    if(stat(f.c_str(), &st) == 0)
      out.push_back({ f, (int64_t)st.st_mtim.tv_sec * 1000000000LL + st.st_mtim.tv_nsec, (int64_t)st.st_size });
    else out.push_back({ f, -1, -1 });
  }
  return out;
}

bool LoadCachedDescribe(const std::string &path, ojson &out)
{
  std::string text;
  if(!ReadText(path, text)) return false;
  ojson j = ojson::parse(text, nullptr, false);
  if(!j.is_object() || !j.contains("describe") || !j.contains("fingerprint")) return false;
  std::vector<std::string> files;
  for(const auto &row : j["fingerprint"]) files.push_back(row.at(0).get<std::string>());
  if(files.empty() || Fingerprint(files) != j["fingerprint"]) return false;   // a file changed: describe again
  out = j["describe"];
  return true;
}

void SaveCachedDescribe(const std::string &path, const ojson &describe)
{
  std::vector<std::string> files;
  if(describe.contains("fingerprint_files")) for(const auto &f : describe["fingerprint_files"]) files.push_back(f.get<std::string>());
  if(files.empty()) return;
  ojson j = { { "fingerprint", Fingerprint(files) }, { "describe", describe } };
  std::string dir = path.substr(0, path.rfind('/'));
  std::string parent = dir.substr(0, dir.rfind('/'));
  mkdir(parent.c_str(), 0700);
  mkdir(dir.c_str(), 0700);
  std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
  {
    std::ofstream out(tmp, std::ios::binary);
    if(!out) return;
    out << j.dump();
    if(!out) { unlink(tmp.c_str()); return; }
  }
  if(rename(tmp.c_str(), path.c_str()) != 0) unlink(tmp.c_str());
}

// ----------------------------------------------------------- //
// Files and values
// ----------------------------------------------------------- //
Loaded ReadSettingsFile(const std::string &path, bool trader)
{
  Loaded l;
  std::string raw;
  if(!ReadText(path, raw)) return l;
  std::string text = Universal(raw);
  l.exists = true;
  l.sha = Sha16(text);
  ojson j = ojson::parse(text, nullptr, false);
  if(j.is_discarded() || !j.is_object()) {
    l.error = path + " is not valid JSON" + (j.is_discarded() ? "" : ": not a JSON object");
    return l;
  }
  for(auto it = j.begin(); it != j.end(); ++it) {
    if(!it.key().empty() && it.key()[0] == '_') l.comments[it.key()] = it.value();
    else l.overrides[it.key()] = it.value();
  }
  if(trader && !l.comments.empty()) {
    std::string keys;
    for(auto it = l.comments.begin(); it != l.comments.end(); ++it) keys += (keys.empty() ? "" : ", ") + it.key();
    l.error = path + " has keys the trader refuses: " + keys;
  }
  return l;
}

ojson Effective(const Target &t, const ojson &overrides)
{
  ojson out = t.defaults;
  for(auto it = overrides.begin(); it != overrides.end(); ++it) {
    // the manager's load_config: a dict setting (but profiles) takes the file's keys over its defaults
    if(t.kind == "manager" && it.value().is_object() && it.key() != "profiles" && out.contains(it.key())
       && out[it.key()].is_object()) {
      ojson merged = out[it.key()];
      for(auto m = it.value().begin(); m != it.value().end(); ++m)
        if(m.key().empty() || m.key()[0] != '_') merged[m.key()] = m.value();
      out[it.key()] = merged;
    }
    else out[it.key()] = it.value();
  }
  return out;
}

bool Same(const ojson &a, const ojson &b)
{
  if(a.is_number() && b.is_number()) {
    if(a.is_number_float() || b.is_number_float()) return a.get<double>() == b.get<double>();
    if(a.is_number_unsigned() && b.is_number_unsigned()) return a.get<uint64_t>() == b.get<uint64_t>();
    return a.get<int64_t>() == b.get<int64_t>();
  }
  if(a.is_boolean() && b.is_number()) return (a.get<bool>() ? 1.0 : 0.0) == b.get<double>();   // Python True == 1
  if(a.is_number() && b.is_boolean()) return Same(b, a);
  if(a.type() != b.type()) return false;
  if(a.is_object()) {
    if(a.size() != b.size()) return false;
    for(auto it = a.begin(); it != a.end(); ++it) {
      auto f = b.find(it.key());
      if(f == b.end() || !Same(it.value(), *f)) return false;
    }
    return true;
  }
  if(a.is_array()) {
    if(a.size() != b.size()) return false;
    for(size_t i = 0; i < a.size(); i++) if(!Same(a[i], b[i])) return false;
    return true;
  }
  return a == b;
}

std::vector<Change> Diff(const ojson &before, const ojson &after)
{
  std::vector<Change> out;
  auto get = [](const ojson &o, const std::string &k) { auto it = o.find(k); return it == o.end() ? ojson() : *it; };
  for(auto it = before.begin(); it != before.end(); ++it) {
    ojson n = get(after, it.key());
    if(!Same(it.value(), n)) out.push_back({ it.key(), it.value(), n });
  }
  for(auto it = after.begin(); it != after.end(); ++it)
    if(!before.contains(it.key()) && !it.value().is_null()) out.push_back({ it.key(), ojson(), it.value() });
  return out;
}

// ----------------------------------------------------------- //
// Values as text
// ----------------------------------------------------------- //
std::string FormatG(double v)
{
  char buf[64];
  snprintf(buf, sizeof(buf), "%g", v);
  std::string s = buf;
  if(s == "inf") return "inf";
  if(s == "-inf") return "-inf";
  return s;
}

int HhmmMinutes(const std::string &text)
{
  if(text.size() != 5 || text[2] != ':') return -1;
  for(int i : { 0, 1, 3, 4 }) if(!isdigit((unsigned char)text[i])) return -1;
  int h = (text[0] - '0') * 10 + (text[1] - '0'), m = (text[3] - '0') * 10 + (text[4] - '0');
  return h <= 23 && m <= 59 ? h * 60 + m : -1;
}

bool IsDate(const std::string &text)
{
  if(text.size() != 10 || text[4] != '-' || text[7] != '-') return false;
  for(int i : { 0, 1, 2, 3, 5, 6, 8, 9 }) if(!isdigit((unsigned char)text[i])) return false;
  int y = atoi(text.substr(0, 4).c_str()), m = atoi(text.substr(5, 2).c_str()), d = atoi(text.substr(8, 2).c_str());
  if(y < 1 || m < 1 || m > 12 || d < 1) return false;
  static const int days[] = { 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31 };
  int dim = days[m - 1] + (m == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0) ? 1 : 0);
  return d <= dim;
}

static std::string PyRepr(const ojson &v);

// Python str(): text as is, True / False / None, floats as repr, containers as repr
std::string PyStr(const ojson &v)
{
  if(v.is_string()) return v.get<std::string>();
  return PyRepr(v);
}

static std::string PyRepr(const ojson &v)
{
  if(v.is_null()) return "None";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number_float()) return PyFloat(v.get<double>());
  if(v.is_number()) return v.dump();
  if(v.is_string()) {
    const std::string &t = v.get_ref<const std::string &>();
    char q = (t.find('\'') != std::string::npos && t.find('"') == std::string::npos) ? '"' : '\'';
    std::string out(1, q);
    for(char c : t) {
      if(c == '\\') out += "\\\\";
      else if(c == q) { out += '\\'; out += c; }
      else if(c == '\n') out += "\\n";
      else if(c == '\t') out += "\\t";
      else if(c == '\r') out += "\\r";
      else out += c;
    }
    return out + q;
  }
  std::string out;
  if(v.is_array()) {
    for(const auto &x : v) out += (out.empty() ? "" : ", ") + PyRepr(x);
    return "[" + out + "]";
  }
  for(auto it = v.begin(); it != v.end(); ++it)
    out += (out.empty() ? "" : ", ") + PyRepr(ojson(it.key())) + ": " + PyRepr(it.value());
  return "{" + out + "}";
}

std::string ToText(const std::string &kind, const ojson &v)
{
  if(v.is_null()) return "";
  if(kind == "symbols" && v.is_array()) {
    std::string out;
    for(const auto &s : v) out += (out.empty() ? "" : ", ") + (s.is_string() ? s.get<std::string>() : PyDumps(s));
    return out;
  }
  if((kind == "ints" || kind == "sessions") && v.is_array()) {      // ', '.join(str(v) for v in value)
    std::string out;
    for(const auto &x : v) out += (out.empty() ? "" : ", ") + PyStr(x);
    return out;
  }
  if(v.is_string()) return v.get<std::string>();
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(kind == "float" && v.is_number()) return FormatG(v.get<double>());
  if(v.is_number_float()) return PyFloat(v.get<double>());
  return PyDumps(v);
}

static bool ParseDouble(const std::string &t, double &out)
{
  if(t.empty()) return false;
  char *end = nullptr;
  out = strtod(t.c_str(), &end);
  return end && *end == '\0' && std::isfinite(out);
}

static std::string Quote(const std::string &s) { return "'" + s + "'"; }   // Python's repr of the text

bool FromText(const std::string &kind, const std::string &raw, ojson &out, std::string &error)
{
  std::string text = Trim(raw);
  if(kind == "float") {
    double d;
    if(!ParseDouble(text, d)) { error = Quote(text) + " is not a number"; return false; }
    out = d;
    return true;
  }
  if(kind == "int") {
    double d;
    if(!ParseDouble(text, d) || d != std::floor(d) || std::fabs(d) > 9e15) { error = Quote(text) + " is not a whole number"; return false; }
    out = (int64_t)d;
    return true;
  }
  if(kind == "time") {
    if(HhmmMinutes(text) < 0) { error = Quote(text) + " is not a time HH:MM (24 hour, US Eastern)"; return false; }
    out = text;
    return true;
  }
  if(kind == "date") {
    if(!text.empty() && !IsDate(text)) { error = Quote(text) + " is not a date YYYY-MM-DD"; return false; }
    out = text;
    return true;
  }
  if(kind == "symbols") {
    std::string t = text;
    std::replace(t.begin(), t.end(), ',', ' ');
    std::istringstream in(t);
    out = ojson::array();
    std::string w;
    while(in >> w) {
      for(char &c : w) c = (char)toupper((unsigned char)c);
      out.push_back(w);
    }
    return true;
  }
  if(kind == "sessions" || kind == "ints") {
    std::string t = text;
    std::replace(t.begin(), t.end(), ',', ' ');
    std::istringstream in(t);
    out = ojson::array();
    std::string w, bad;
    while(in >> w) {
      if(kind == "sessions") {
        for(char &c : w) c = (char)tolower((unsigned char)c);
        if(w != "pre" && w != "regular" && w != "post") bad += (bad.empty() ? "" : ", ") + w;
        out.push_back(w);
      }
      else {
        // Python int(): optional sign, digits (underscores between digits)
        size_t i = (w[0] == '+' || w[0] == '-') ? 1 : 0;
        std::string digits;
        bool ok = i < w.size();
        for(size_t k = i; ok && k < w.size(); k++) {
          if(isdigit((unsigned char)w[k])) digits += w[k];
          else if(w[k] == '_' && k > i && k + 1 < w.size() && isdigit((unsigned char)w[k - 1]) && isdigit((unsigned char)w[k + 1])) continue;
          else ok = false;
        }
        if(!ok || digits.size() > 18) { error = Quote(text) + " is not a list of whole numbers"; return false; }
        int64_t n = std::stoll(digits);
        out.push_back(w[0] == '-' ? -n : n);
      }
    }
    if(!bad.empty()) { error = bad + ": sessions are pre, regular, post"; return false; }
    return true;
  }
  if(kind == "text" && text.empty()) { error = "must not be empty"; return false; }
  out = text;
  return true;
}

std::string RangeError(const Spec &s, const ojson &v)
{
  std::string name = s.key + " (" + s.label + ")";
  if(s.kind == "float" || s.kind == "int") {
    if(!v.is_number() || v.is_boolean()) return name + ": not a number";
    double d = v.get<double>();
    if(s.has_min && d < s.min) return "under the lowest allowed " + FormatG(s.min);
    if(s.has_max && d > s.max) return "over the highest allowed " + FormatG(s.max);
  }
  else if(s.kind == "choice") {
    if(!v.is_string() || std::find(s.choices.begin(), s.choices.end(), v.get<std::string>()) == s.choices.end())
      return "not one of the choices";
  }
  return "";
}

static const char *WEEKDAYS[] = { "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun" };

static std::string Join(const ojson &arr, const std::string &sep)
{
  std::string out;
  bool first = true;
  for(const auto &x : arr) {
    out += (first ? "" : sep) + (x.is_string() ? x.get<std::string>() : PyDumps(x));
    first = false;
  }
  return out;
}

std::string Summary(const std::string &kind, const ojson &v, bool full)
{
  if(v.is_null()) return "(none)";
  if(kind == "bool") {
    bool on = v.is_boolean() ? v.get<bool>() : (v.is_number() ? v.get<double>() != 0 : !v.empty());
    return on ? "on" : "off";
  }
  if(kind == "weekdays" && v.is_array()) {
    std::string out;
    for(const auto &d : v)
      if(d.is_number_integer() && d.get<int64_t>() >= 0 && d.get<int64_t>() < 7)
        out += (out.empty() ? "" : ", ") + std::string(WEEKDAYS[d.get<int64_t>()]);
    return out.empty() ? "(none)" : out;
  }
  if(kind == "symbols" && v.is_array()) { std::string s = Join(v, ", "); return s.empty() ? "(none)" : s; }
  if(kind == "date" && v.is_string() && v.get<std::string>().empty()) return "(not set)";
  if(kind == "dates" && v.is_array()) {
    if(v.empty()) return "(none)";
    return full ? Join(v, ", ") : std::to_string(v.size()) + " date(s)";
  }
  if(kind == "windows" && v.is_array()) {
    if(!full) return std::to_string(v.size()) + " window(s)";
    std::string out;
    for(const auto &w : v) {
      if(!w.is_array() || w.size() < 3) continue;
      out += (out.empty() ? "" : "; ") + ToText("", w[0]) + "-" + ToText("", w[1]) + " every " + ToText("", w[2]);
    }
    return out;
  }
  if(kind == "anchors" && v.is_array()) {
    std::string out;
    for(const auto &a : v) {
      if(!a.is_object()) continue;
      std::string at = a.contains("at") ? ToText("", a["at"]) : "";
      out += (out.empty() ? "" : (full ? "; " : ", ")) + (full ? (a.contains("name") ? ToText("", a["name"]) : "") + " " + at : at);
    }
    return out;
  }
  if((kind == "profiles" || kind == "profile_minutes") && v.is_object()) {
    if(full) return PyDumps(v);
    std::string out;
    for(auto it = v.begin(); it != v.end(); ++it) out += (out.empty() ? "" : ", ") + it.key();
    return out;
  }
  if(kind == "profile_order" && v.is_array()) return Join(v, " > ");
  if(kind == "args" && v.is_array()) { std::string s = Join(v, " "); return s.empty() ? "(none)" : s; }
  if(v.is_number_float()) return FormatG(v.get<double>());
  if(v.is_array() || v.is_object()) return PyStr(v);
  if(v.is_string()) return v.get<std::string>();
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number()) return v.dump();
  return PyDumps(v);
}

std::string Show(const ojson &v)
{
  if(v.is_null()) return "(default)";
  if(v.is_boolean()) return v.get<bool>() ? "on" : "off";
  if(v.is_number_float()) return FormatG(v.get<double>());
  if(v.is_array() || v.is_object()) return PyDumps(v);
  if(v.is_string()) return v.get<std::string>();
  return v.dump();
}

double StepFor(const ojson &value)
{
  if(!value.is_number()) return 1;
  double v = std::fabs(value.get<double>());
  if(v == 0 || v >= 100) return v >= 1000 ? 10 : 1;
  if(v >= 10) return 1;
  if(v >= 1) return 0.5;
  return 0.05;
}

// ----------------------------------------------------------- //
// Python's json.dumps
// ----------------------------------------------------------- //
std::string PyFloat(double v)
{
  if(std::isnan(v)) return "NaN";
  if(std::isinf(v)) return v > 0 ? "Infinity" : "-Infinity";
  if(v == 0) return std::signbit(v) ? "-0.0" : "0.0";
  // the shortest digits that read back as the same double (Python's repr)
  char buf[64];
  int prec = 1;
  for(; prec <= 17; prec++) {
    snprintf(buf, sizeof(buf), "%.*e", prec - 1, v);
    if(strtod(buf, nullptr) == v) break;
  }
  std::string s = buf;
  size_t e = s.find('e');
  int exp10 = atoi(s.c_str() + e + 1);
  std::string mant = s.substr(0, e);
  bool neg = mant[0] == '-';
  if(neg) mant.erase(0, 1);
  std::string digits;
  for(char c : mant) if(isdigit((unsigned char)c)) digits.push_back(c);
  while(digits.size() > 1 && digits.back() == '0') digits.pop_back();
  std::string out;
  if(exp10 < -4 || exp10 >= 16) {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    snprintf(eb, sizeof(eb), "e%c%02d", exp10 < 0 ? '-' : '+', std::abs(exp10));
    out += eb;
  }
  else if(exp10 < 0) {
    out = "0." + std::string(-exp10 - 1, '0') + digits;
  }
  else {
    int point = exp10 + 1;
    if((int)digits.size() <= point) out = digits + std::string(point - digits.size(), '0') + ".0";
    else out = digits.substr(0, point) + "." + digits.substr(point);
  }
  return (neg ? "-" : "") + out;
}

static void PyString(const std::string &s, std::string &out)
{
  out.push_back('"');
  for(size_t i = 0; i < s.size();) {
    unsigned char c = (unsigned char)s[i];
    uint32_t cp = c;
    size_t n = 1;
    if(c >= 0x80) {             // UTF-8 to a code point (ensure_ascii: \uXXXX)
      if((c & 0xe0) == 0xc0 && i + 1 < s.size()) { cp = ((c & 0x1f) << 6) | (s[i + 1] & 0x3f); n = 2; }
      else if((c & 0xf0) == 0xe0 && i + 2 < s.size()) { cp = ((c & 0x0f) << 12) | ((s[i + 1] & 0x3f) << 6) | (s[i + 2] & 0x3f); n = 3; }
      else if((c & 0xf8) == 0xf0 && i + 3 < s.size()) {
        cp = ((c & 0x07) << 18) | ((s[i + 1] & 0x3f) << 12) | ((s[i + 2] & 0x3f) << 6) | (s[i + 3] & 0x3f); n = 4;
      }
    }
    i += n;
    char buf[16];
    switch(cp) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      default:
        if(cp < 0x20 || (cp >= 0x7f && cp < 0x10000)) {
          if(cp == 0x7f) { out.push_back((char)cp); break; }
          snprintf(buf, sizeof(buf), "\\u%04x", cp);
          out += buf;
        }
        else if(cp >= 0x10000) {
          uint32_t v = cp - 0x10000;
          snprintf(buf, sizeof(buf), "\\u%04x\\u%04x", 0xd800 + (v >> 10), 0xdc00 + (v & 0x3ff));
          out += buf;
        }
        else out.push_back((char)cp);
    }
  }
  out.push_back('"');
}

static void Dump(const ojson &v, int indent, int level, std::string &out)
{
  auto newline = [&](int l) { out.push_back('\n'); out.append((size_t)(indent * l), ' '); };
  switch(v.type()) {
    case ojson::value_t::null: out += "null"; break;
    case ojson::value_t::boolean: out += v.get<bool>() ? "true" : "false"; break;
    case ojson::value_t::number_integer: out += std::to_string(v.get<int64_t>()); break;
    case ojson::value_t::number_unsigned: out += std::to_string(v.get<uint64_t>()); break;
    case ojson::value_t::number_float: out += PyFloat(v.get<double>()); break;
    case ojson::value_t::string: PyString(v.get<std::string>(), out); break;
    case ojson::value_t::array:
      if(v.empty()) { out += "[]"; break; }
      out.push_back('[');
      for(size_t i = 0; i < v.size(); i++) {
        if(indent >= 0) newline(level + 1);
        Dump(v[i], indent, level + 1, out);
        if(i + 1 < v.size()) out += indent >= 0 ? "," : ", ";
      }
      if(indent >= 0) newline(level);
      out.push_back(']');
      break;
    case ojson::value_t::object: {
      if(v.empty()) { out += "{}"; break; }
      out.push_back('{');
      size_t i = 0;
      for(auto it = v.begin(); it != v.end(); ++it, ++i) {
        if(indent >= 0) newline(level + 1);
        PyString(it.key(), out);
        out += ": ";
        Dump(it.value(), indent, level + 1, out);
        if(i + 1 < v.size()) out += indent >= 0 ? "," : ", ";
      }
      if(indent >= 0) newline(level);
      out.push_back('}');
      break;
    }
    default: out += "null";
  }
}

std::string PyDumps(const ojson &v, int indent)
{
  std::string out;
  Dump(v, indent, 0, out);
  return out;
}

std::string Render(const Target &t, const ojson &overrides, const ojson &comments)
{
  ojson data = ojson::object();
  if(t.kind != "trader" && t.kind != "account")   // the trader's file never has comment keys
    for(auto it = comments.begin(); it != comments.end(); ++it) data[it.key()] = it.value();
  std::vector<std::string> keys;
  for(auto it = overrides.begin(); it != overrides.end(); ++it) keys.push_back(it.key());
  std::vector<std::string> order;
  for(auto it = t.defaults.begin(); it != t.defaults.end(); ++it) order.push_back(it.key());
  auto pos = [&](const std::string &k) {
    auto f = std::find(order.begin(), order.end(), k);
    return f == order.end() ? order.size() : (size_t)(f - order.begin());
  };
  std::stable_sort(keys.begin(), keys.end(), [&](const std::string &a, const std::string &b) { return pos(a) < pos(b); });
  for(const std::string &k : keys) data[k] = overrides[k];
  return PyDumps(data, 2) + "\n";
}

// ----------------------------------------------------------- //
// Analyzer options
// ----------------------------------------------------------- //
static bool TakesValue(const ojson &known, const std::string &opt)
{
  auto it = known.find(opt);
  return it != known.end() && it->value("takes_value", false);
}

std::vector<std::pair<std::string, std::string>> ArgsToPairs(const ojson &args, const ojson &known)
{
  std::vector<std::string> a;
  if(args.is_array()) for(const auto &x : args) a.push_back(x.is_string() ? x.get<std::string>() : PyDumps(x));
  std::vector<std::pair<std::string, std::string>> out;
  for(size_t i = 0; i < a.size();) {
    const std::string &s = a[i];
    size_t eq = s.find('=');
    if(eq != std::string::npos && s.compare(0, 2, "--") == 0) { out.push_back({ s.substr(0, eq), s.substr(eq + 1) }); i++; }
    else if(known.contains(s) && TakesValue(known, s) && i + 1 < a.size()) { out.push_back({ s, a[i + 1] }); i += 2; }
    else { out.push_back({ s, "" }); i++; }
  }
  return out;
}

ojson PairsToArgs(const std::vector<std::pair<std::string, std::string>> &pairs)
{
  ojson out = ojson::array();
  for(const auto &p : pairs) {
    out.push_back(p.first);
    if(!p.second.empty()) out.push_back(p.second);
  }
  return out;
}

// ----------------------------------------------------------- //
// The change history
// ----------------------------------------------------------- //
std::vector<ojson> ReadHistory(const std::string &log, size_t limit)
{
  std::vector<ojson> out;
  std::ifstream in(log, std::ios::binary);
  if(!in) return out;
  std::string line;
  while(std::getline(in, line)) {
    if(line.empty()) continue;
    ojson j = ojson::parse(line, nullptr, false);
    if(j.is_object()) out.push_back(std::move(j));
  }
  std::reverse(out.begin(), out.end());
  if(out.size() > limit) out.resize(limit);
  return out;
}

} // namespace osaset
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
