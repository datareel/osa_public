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
// osa_asset_names: the trader's ETF guard name cache in C++, the
// production twin of asset_names.refresh (python/osa_sip/osa_sip/
// asset_names.py stays the development version and the reference).
//
//   osa_asset_names refresh [--data DIR] [--out DIR] [--save-answers DIR]
//                           [--trading-url URL] [--paper-url URL]
//
// Every active US equity / ETF of Alpaca's assets endpoint (GET
// /v2/assets?status=active&asset_class=us_equity: the trading API with
// APCA_API_KEY_ID / APCA_API_SECRET_KEY, else the paper API with a core's
// OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET pair, in name order) ->
// <out>/var/osa_sip_run_cpp/asset_names.json, {TICKER: name}, byte for byte
// as json.dumps(indent=0, sort_keys=True) + '\n'. An answer under 5,000 names
// never counts; no answer = the SIP gainers scan's asset day cache
// (var/osa_sip/cache/alpaca_assets.json) merged over the old file; nothing
// at all = the file is left as it is (exit 2).
//
// Keys from the environment only (osa_keys.sh), as request headers; never
// in a URL, an argv, a file or a log; redacted from every error.
// --save-answers writes each answer body that came back (trading.json,
// paper_<n>.json; no keys in them) for the live check's Python replay.
// --trading-url / --paper-url: tests only (a local server).
//
// Anything this twin can not mirror exactly (an answer that is not JSON
// Python would read, a redirect, a symbol or key outside ASCII, a name that
// is a list or an object) exits 1 before writing, and the wrapper runs the
// Python job. Exit 0 written, 1 C++ error, 2 no source answered, 64 usage.
// ----------------------------------------------------------- //
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <map>
#include <regex>
#include <sstream>
#include <string>
#include <sys/time.h>
#include <vector>

#include "fetch_common.h"
#include "nlohmann/json.hpp"
#include "sip_run_csv.h"

extern char **environ;

namespace {

using json = nlohmann::json;

struct Fatal : std::runtime_error { using std::runtime_error::runtime_error; };

void logline(const char *level, const std::string &msg) {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  time_t t = tv.tv_sec;
  struct tm lt;
  localtime_r(&t, &lt);
  char ts[32];
  strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &lt);
  fprintf(stderr, "%s,%03ld %s %s\n", ts, (long)(tv.tv_usec / 1000), level, msg.c_str());
}

bool read_text(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

// ---- Python str semantics
bool ascii_only(const std::string &s) { for(unsigned char c : s) if(c >= 0x80) return false; return true; }

// decode one UTF-8 code point at i (nlohmann validated the text); returns its length
size_t cp_at(const std::string &s, size_t i, unsigned &cp) {
  unsigned char c = (unsigned char)s[i];
  if(c < 0x80) { cp = c; return 1; }
  int n = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : 1;
  cp = c & (n == 3 ? 0x07 : n == 2 ? 0x0f : 0x1f);
  for(int k = 1; k <= n && i + k < s.size(); k++) cp = (cp << 6) | ((unsigned char)s[i + k] & 0x3f);
  return (size_t)n + 1;
}

bool py_space(unsigned cp) {                     // str.isspace
  return (cp >= 0x09 && cp <= 0x0d) || (cp >= 0x1c && cp <= 0x20) || cp == 0x85 || cp == 0xa0 || cp == 0x1680 ||
         (cp >= 0x2000 && cp <= 0x200a) || cp == 0x2028 || cp == 0x2029 || cp == 0x202f || cp == 0x205f || cp == 0x3000;
}

std::string py_strip(const std::string &s) {     // str.strip() on UTF-8
  std::vector<std::pair<size_t, unsigned>> cps;
  for(size_t i = 0; i < s.size();) { unsigned cp; size_t n = cp_at(s, i, cp); cps.push_back({i, cp}); i += n; }
  size_t a = 0, b = cps.size();
  while(a < b && py_space(cps[a].second)) a++;
  while(b > a && py_space(cps[b - 1].second)) b--;
  if(a == b) return "";
  size_t from = cps[a].first, to = b < cps.size() ? cps[b].first : s.size();
  return s.substr(from, to - from);
}

std::string ascii_upper(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }

// str(x or '') of a JSON value: a falsy value is ''; anything Python would turn into a repr we do not mirror is Fatal
std::string py_str_or_empty(const json &v, const char *what) {
  if(v.is_null()) return "";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "";
  if(v.is_number_integer() || v.is_number_unsigned()) {
    if(v.is_number_unsigned()) return v.get<uint64_t>() ? std::to_string(v.get<uint64_t>()) : "";
    return v.get<int64_t>() ? std::to_string(v.get<int64_t>()) : "";
  }
  if(v.is_number_float()) { double x = v.get<double>(); return x == 0.0 ? "" : siprun::py_repr(x); }
  if(v.is_string()) return v.get<std::string>();
  if((v.is_array() || v.is_object()) && v.empty()) return "";
  throw Fatal(std::string("a ") + what + " that is a list or an object (Python writes its repr)");
}

const std::regex &symbol_re() { static const std::regex r("[A-Z][A-Z0-9.\\-/]{0,9}"); return r; }

// asset_names.from_assets
std::map<std::string, std::string> from_assets(const json &doc, bool force_active) {
  std::map<std::string, std::string> out;
  if(!doc.is_array()) return out;
  for(auto &a : doc) {
    if(!a.is_object()) continue;
    std::string sym = py_str_or_empty(a.contains("symbol") ? a["symbol"] : json(), "symbol");
    if(!ascii_only(sym)) throw Fatal("a symbol outside ASCII (str.upper is Unicode)");
    sym = ascii_upper(py_strip(sym));
    std::string name = py_strip(py_str_or_empty(a.contains("name") ? a["name"] : json(), "name"));
    bool active = force_active || !a.contains("status") || (a["status"].is_string() && a["status"].get<std::string>() == "active");
    if(!name.empty() && std::regex_match(sym, symbol_re()) && active) out[sym] = name;
  }
  return out;
}

// json.loads of a body / file; Fatal when Python would read what nlohmann refuses (NaN / Infinity words)
bool parse_json(const std::string &text, json &out) {
  try { out = json::parse(text); return true; }
  catch(const json::parse_error &) {
    if(text.find("NaN") != std::string::npos || text.find("Infinity") != std::string::npos)
      throw Fatal("JSON with NaN / Infinity (Python reads it)");
    return false;
  }
}

// asset_names.read_file
std::map<std::string, std::string> read_file(const std::string &path) {
  std::map<std::string, std::string> out;
  std::string text;
  json doc;
  if(!read_text(path, text) || !parse_json(text, doc) || !doc.is_object()) return out;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    const std::string &k = it.key();
    if(!ascii_only(k)) throw Fatal("a key outside ASCII in the old file");
    if(!k.empty() && k[0] == '_') continue;
    if(!it.value().is_string()) continue;
    std::string v = it.value().get<std::string>();
    if(py_strip(v).empty()) continue;
    out[ascii_upper(py_strip(k))] = v;
  }
  return out;
}

// json.dumps(dict, indent=0, sort_keys=True) + '\n' (ensure_ascii: [^ -~] escaped, \u00XX lowercase hex)
void py_str(std::string &out, const std::string &s) {
  static const char *hex = "0123456789abcdef";
  auto u4 = [&](unsigned v) { out += "\\u"; out += hex[(v >> 12) & 15]; out += hex[(v >> 8) & 15]; out += hex[(v >> 4) & 15]; out += hex[v & 15]; };
  out += '"';
  for(size_t i = 0; i < s.size();) {
    unsigned cp;
    size_t n = cp_at(s, i, cp);
    i += n;
    switch(cp) {
      case '"': out += "\\\""; continue;
      case '\\': out += "\\\\"; continue;
      case '\n': out += "\\n"; continue;
      case '\r': out += "\\r"; continue;
      case '\t': out += "\\t"; continue;
      case '\b': out += "\\b"; continue;
      case '\f': out += "\\f"; continue;
    }
    if(cp >= 0x20 && cp <= 0x7e) out += (char)cp;
    else if(cp >= 0x10000) { cp -= 0x10000; u4(0xd800 + (cp >> 10)); u4(0xdc00 + (cp & 0x3ff)); }
    else u4(cp);
  }
  out += '"';
}

std::string dump(const std::map<std::string, std::string> &names) {
  if(names.empty()) return "{}\n";
  std::string o = "{";
  bool first = true;
  for(auto &kv : names) {                          // std::map: byte order = code point order (ASCII keys)
    o += first ? "\n" : ",\n";
    first = false;
    py_str(o, kv.first);
    o += ": ";
    py_str(o, kv.second);
  }
  return o + "\n}\n";
}

// write_file: a temp file beside it, then renamed over (mode 0666 less the umask, as Path.write_text)
bool write_atomic(const std::string &path, const std::string &body) {
  std::error_code ec;
  std::filesystem::path p(path);
  std::filesystem::create_directories(p.parent_path(), ec);
  std::string tmp = path + ".tmp." + std::to_string((long)getpid());
  FILE *f = fopen(tmp.c_str(), "wb");
  if(!f) return false;
  bool ok = fwrite(body.data(), 1, body.size(), f) == body.size();
  ok = fflush(f) == 0 && ok;
  ok = fsync(fileno(f)) == 0 && ok;
  ok = fclose(f) == 0 && ok;
  if(!ok || rename(tmp.c_str(), path.c_str()) != 0) { unlink(tmp.c_str()); return false; }
  return true;
}

// ---- the fetch
struct Try { std::string url, id, secret, label, save; };

std::string env_raw(const char *k) { const char *v = getenv(k); return v ? v : ""; }

std::vector<std::pair<std::string, std::string>> paper_keys() {
  std::map<std::string, std::string> env;
  for(char **e = environ; e && *e; e++) {
    std::string s = *e;
    size_t p = s.find('=');
    if(p != std::string::npos) env[s.substr(0, p)] = s.substr(p + 1);
  }
  std::vector<std::pair<std::string, std::string>> out;
  const std::string pre = "OSA_CORE_", suf = "_ALPACA_PAPER_KEY_ID";
  for(auto &kv : env) {                           // sorted(env)
    const std::string &k = kv.first;
    if(k.size() < pre.size() + suf.size() - 1 || k.rfind(pre, 0) != 0 || k.compare(k.size() - suf.size(), suf.size(), suf) != 0) continue;
    auto sec = env.find(k.substr(0, k.size() - 6) + "SECRET");
    if(!kv.second.empty() && sec != env.end() && !sec->second.empty()) out.push_back({kv.second, sec->second});
  }
  return out;
}

int refresh(const std::string &data, const std::string &out_root, const std::string &save_dir,
            const std::string &trading_url, const std::string &paper_url) {
  std::vector<Try> tries;
  std::string id = env_raw("APCA_API_KEY_ID"), sec = env_raw("APCA_API_SECRET_KEY");
  if(!id.empty() && !sec.empty()) tries.push_back({trading_url, id, sec, "Alpaca trading API", "trading.json"});
  int n = 0;
  for(auto &k : paper_keys()) tries.push_back({paper_url, k.first, k.second, "Alpaca paper trading API", "paper_" + std::to_string(n++) + ".json"});
  std::map<std::string, std::string> names;
  std::string source, errors;
  for(auto &t : tries) {
    std::vector<std::string> secrets = {t.id, t.secret};
    std::string body;
    try {
      body = osafetch::http_get(t.url + "?status=active&asset_class=us_equity",
                                {"APCA-API-KEY-ID: " + t.id, "APCA-API-SECRET-KEY: " + t.secret, "Accept: application/json"},
                                60.0, secrets);
    } catch(const osafetch::FetchError &e) {
      std::string w = osafetch::redact(e.what(), secrets);
      if(w.rfind("HTTP 3", 0) == 0) throw Fatal(t.label + ": a redirect (urllib follows it)");
      errors += (errors.empty() ? "" : "; ") + t.label + ": " + w;
      continue;
    }
    if(!save_dir.empty()) {
      std::error_code ec;
      std::filesystem::create_directories(save_dir, ec);
      osafetch::atomic_write_file(save_dir + "/" + t.save, body);
    }
    json doc;
    if(!parse_json(body, doc)) throw Fatal(t.label + ": the answer is not JSON nlohmann reads");
    auto got = from_assets(doc, false);
    if(got.size() >= 5000) {
      names = got;
      source = t.label + " /v2/assets (" + std::to_string(got.size()) + " names)";
      break;
    }
    errors += (errors.empty() ? "" : "; ") + t.label + ": only " + std::to_string(got.size()) + " names";
  }
  if(names.empty() && source.empty()) source = errors.empty() ? "no Alpaca keys in the environment" : errors;
  const std::string path = out_root + "/var/osa_sip_run_cpp/asset_names.json";
  if(names.empty()) {
    logline("WARNING", "asset names: Alpaca not reachable (" + source + "); falling back to the gainers asset cache");
    std::map<std::string, std::string> cached;
    std::string text;
    json doc;
    if(read_text(data + "/var/osa_sip/cache/alpaca_assets.json", text) && parse_json(text, doc)) {
      if(doc.is_number() || doc.is_boolean() || doc.is_null()) throw Fatal("the gainers asset cache is not iterable (Python raises)");
      cached = from_assets(doc, true);
    }
    if(cached.empty()) {
      logline("ERROR", "asset names: no source answered; " + path + " left as it is");
      return 2;
    }
    names = read_file(path);
    for(auto &kv : cached) names[kv.first] = kv.second;
    source = "fallback: var/osa_sip/cache/alpaca_assets.json (" + std::to_string(cached.size()) + ") over the old file";
  }
  if(!write_atomic(path, dump(names))) throw Fatal("cannot write " + path);
  logline("INFO", "asset names: " + std::to_string(names.size()) + " names from " + source + " -> " + path);
  printf("%zu names (%s) -> %s\n", names.size(), source.c_str(), path.c_str());
  return 0;
}

std::string expand(std::string p) {
  if(!p.empty() && p[0] == '~') p = env_raw("HOME") + p.substr(1);
  return p;
}

}  // namespace

int main(int argc, char **argv) {
  std::string cmd, data, out, save, trading = "https://api.alpaca.markets/v2/assets", paper = "https://paper-api.alpaca.markets/v2/assets";
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 >= argc) { fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } dst = argv[++i]; };
    if(a == "--data") val(data);
    else if(a == "--out") val(out);
    else if(a == "--save-answers") val(save);
    else if(a == "--trading-url") val(trading);
    else if(a == "--paper-url") val(paper);
    else if(a == "-h" || a == "--help") { printf("usage: osa_asset_names refresh [--data DIR] [--out DIR] [--save-answers DIR]\n"); return 0; }
    else if(!a.empty() && a[0] == '-') { fprintf(stderr, "unknown option %s\n", a.c_str()); return 64; }
    else if(cmd.empty()) cmd = a;
    // further words: the tickers of `show` (refresh ignores them, as Python)
  }
  if(cmd != "refresh") { fprintf(stderr, "only `refresh` is ported (show stays Python)\n"); return 64; }
  if(data.empty()) data = env_raw("OSA_DATA").empty() ? env_raw("HOME") + "/osa_data" : env_raw("OSA_DATA");
  data = expand(data);
  out = out.empty() ? data : expand(out);
  try {
    return refresh(data, out, save, trading, paper);
  } catch(const std::exception &e) {
    logline("ERROR", std::string("asset names (C++) failed: ") + e.what());
    return 1;
  }
}
