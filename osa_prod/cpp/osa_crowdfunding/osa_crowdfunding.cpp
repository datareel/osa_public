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

// osa_crowdfunding: the nightly crowdfunded-origin cache in C++ (osa_public python/osa_sip/osa_sip/crowdfunding.py
// refresh and show; the Python is the development version and the reference). Evidence only: no list, gate, size,
// rank or exit reads it. automate/osa_news.sh facts runs the refresh (cron 02:40) with the news keys.
//
//   osa_crowdfunding refresh [--data DIR] [--symbols A,B] [--max-symbols N] [--days N] [--rate R] [--max-minutes M]
//   osa_crowdfunding show SYM [SYM ...] [--data DIR]          what the run would record (file only)
//
// crowdfunded, keyed by the company's SEC CIK: true when its EDGAR submissions history (data.sec.gov
// submissions/CIK##########.json: filings.recent and every older page listed in filings.files) has any Reg CF form
// (C, C/A, C-U, C-U/A, C-AR, C-AR/A, C-TR) or Reg A+ form (1-A, 1-A/A, 1-A POS, 1-K, 1-K/A, 1-SA, 1-SA/A, 1-U, 1-U/A,
// 1-Z, 1-Z/A, DOS, DOS/A, 253G1, 253G2); false only when every page was read and none is there; null (unknown) for
// anything else. The cache: $OSA_DATA/news/facts/crowdfunding.json {'version', 'updated', 'ciks': {CIK: entry},
// 'tickers': {SYM: CIK}} (sorted keys, as the Python writes it).
//
// The User-Agent comes ONLY from the environment (OSA_SEC_USER_AGENT; never an argument, a file or a log line). At
// most RATE requests a second, each CIK at most every 7 days (an unknown one the next night), an SEC 403 / 429 or 3
// errors in a row stop the run (what was read is kept), saved every 25 CIKs, one run at a time (crowdfunding.lock).
//
// NOTICE: Any program included in this distribution is only for data analysis. It is not financial advice.

#include <fcntl.h>
#include <glob.h>
#include <sys/file.h>
#include <unistd.h>

#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <thread>

#include "fetch_common.h"
#include "finviz.h"
#include "hold_fmt.h"

namespace fs = std::filesystem;
using hold::J;

// repr(float) (osa_sip_run/sip_run_csv.h py_repr)
static std::string repr_float(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);
  std::string s(buf, r.ptr);                       // [-]d[.ddd]e[+-]XX, shortest round trip
  bool neg = s[0] == '-';
  if(neg) s.erase(0, 1);
  size_t e = s.find('e');
  std::string mant = s.substr(0, e);
  int exp = std::stoi(s.substr(e + 1));
  std::string digits;
  for(char ch : mant) if(ch != '.') digits += ch;
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if((int)digits.size() <= exp + 1) out = digits + std::string((size_t)(exp + 1 - (int)digits.size()), '0') + ".0";
      else out = digits.substr(0, (size_t)exp + 1) + "." + digits.substr((size_t)exp + 1);
    } else out = "0." + std::string((size_t)(-exp - 1), '0') + digits;
  } else {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    snprintf(eb, sizeof(eb), "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return neg ? "-" + out : out;
}
std::string sipinputs::py_float_repr(double x) { return repr_float(x); }

namespace {

const std::set<std::string> FORMS = {"C", "C/A", "C-U", "C-U/A", "C-AR", "C-AR/A", "C-TR", "1-A", "1-A/A", "1-A POS", "1-K", "1-K/A",
                                     "1-SA", "1-SA/A", "1-U", "1-U/A", "1-Z", "1-Z/A", "DOS", "DOS/A", "253G1", "253G2"};
const double RATE = 4.0, FRESH_DAYS = 7, RETRY_HOURS = 20, TICKERS_MAX_AGE = 86400;
const int SAVE_EVERY = 25, STOP_AFTER = 3;

double mono() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
double wall() { struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts); return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9; }
std::string env(const char *k) { const char *v = std::getenv(k); return v ? v : ""; }

fs::path cache_path(const fs::path &data) { return data / "news" / "facts" / "crowdfunding.json"; }
// news_paths.news_tree_of_data(data, 'sec'): db/news/sec when it exists, else news/sec when that exists, else db/news/sec
fs::path sec_dir(const fs::path &data) {
  fs::path nd = fs::absolute(data / "news"), nw = nd.parent_path() / "db" / "news" / "sec", old = nd / "sec";
  std::error_code ec;
  if(fs::exists(nw, ec)) return nw;
  if(fs::exists(old, ec)) return old;
  return nw;
}

bool is_dict(const J &v) { return v.is_object(); }
J get(const J &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : J(); }
bool truthy(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.empty();
}
std::string str(const J &v) { return hold::py_str(v); }

// json.dump(..., sort_keys=True)
J sorted_keys(const J &v) {
  if(v.is_object()) {
    std::vector<std::string> keys;
    for(auto it = v.begin(); it != v.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    J o = J::object();
    for(auto &k : keys) o[k] = sorted_keys(v[k]);
    return o;
  }
  if(v.is_array()) { J a = J::array(); for(auto &x : v) a.push_back(sorted_keys(x)); return a; }
  return v;
}

J load_cache(const fs::path &data) {
  J doc;
  std::string text;
  if(hold::read_file(cache_path(data).string(), text)) { try { doc = hold::loads(text); } catch(...) { doc = J(); } }
  if(!doc.is_object()) doc = J::object();
  J out = J::object();
  out["version"] = 1;
  out["updated"] = truthy(get(doc, "updated")) ? doc["updated"] : J("");
  out["ciks"] = get(doc, "ciks").is_object() ? doc["ciks"] : J::object();
  out["tickers"] = get(doc, "tickers").is_object() ? doc["tickers"] : J::object();
  return out;
}

std::string iso_now_seconds() {
  time_t t = time(nullptr); struct tm tm; localtime_r(&t, &tm);
  char b[32]; strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &tm); return b;
}

void save_cache(const fs::path &data, J &cache) {
  fs::path p = cache_path(data);
  std::error_code ec;
  fs::create_directories(p.parent_path(), ec);
  cache["updated"] = iso_now_seconds();
  hold::atomic_write(p, hold::dumps(sorted_keys(cache)));
}

std::string cik_key(long long cik) { char b[32]; snprintf(b, sizeof b, "%010lld", cik); return b; }

// ---- the rule (submissions JSON)
struct Scan { std::vector<std::string> forms; std::string first, last; };
Scan scan(const std::vector<J> &blocks) {
  std::set<std::string> found;
  std::vector<std::string> days;
  for(auto &b : blocks) {
    if(!b.is_object()) continue;
    J forms = get(b, "form").is_array() ? b["form"] : J::array(), dates = get(b, "filingDate").is_array() ? b["filingDate"] : J::array();
    for(size_t i = 0; i < forms.size(); i++) {
      std::string f = truthy(forms[i]) ? osafetch::trim(str(forms[i])) : "";
      for(auto &c : f) c = (char)std::toupper((unsigned char)c);
      if(!FORMS.count(f)) continue;
      found.insert(f);
      std::string d = i < dates.size() && truthy(dates[i]) ? str(dates[i]) : "";
      if(d.size() >= 10) days.push_back(d.substr(0, 10));
    }
  }
  Scan s;
  s.forms.assign(found.begin(), found.end());
  if(!days.empty()) { s.first = *std::min_element(days.begin(), days.end()); s.last = *std::max_element(days.begin(), days.end()); }
  return s;
}

std::vector<std::string> older_pages(const J &main_doc) {
  std::vector<std::string> out;
  J files = main_doc.is_object() && get(main_doc, "filings").is_object() ? get(main_doc["filings"], "files") : J();
  if(!files.is_array()) return out;
  for(auto &f : files) {
    J name = f.is_object() ? get(f, "name") : J();
    if(!name.is_string()) continue;
    std::string n = name.get<std::string>();
    if(n.size() >= 5 && n.compare(n.size() - 5, 5, ".json") == 0 && n.find('/') == std::string::npos && n.find("..") == std::string::npos) out.push_back(n);
  }
  return out;
}

J evaluate(const J &main_doc, const std::map<std::string, J> &pages, const std::string &today) {
  if(!main_doc.is_object() || !get(get(main_doc, "filings"), "recent").is_object())
    return J{{"crowdfunded", nullptr}, {"forms", J::array()}, {"first", ""}, {"last", ""}, {"as_of", today}, {"error", "no filings.recent"}};
  auto names = older_pages(main_doc);
  std::vector<J> blocks = {main_doc["filings"]["recent"]};
  std::vector<std::string> missing;
  for(auto &n : names) { auto it = pages.find(n); if(it != pages.end() && it->second.is_object()) blocks.push_back(it->second); else missing.push_back(n); }
  Scan s = scan(blocks);
  J flag = !s.forms.empty() ? J(true) : (!missing.empty() ? J() : J(false));
  return J{{"crowdfunded", flag}, {"forms", s.forms}, {"first", s.first}, {"last", s.last}, {"as_of", today},
           {"error", !missing.empty() && s.forms.empty() ? std::to_string(missing.size()) + " older page(s) not read" : std::string()}};
}

// ---- the requests
struct SecStop : std::runtime_error { using std::runtime_error::runtime_error; };
struct SecError : std::runtime_error { std::string type; SecError(std::string t, const std::string &m) : std::runtime_error(m), type(std::move(t)) {} };

struct SecGet {
  std::string ua;
  double gap = 0.25, last = -1;
  int requests = 0, fails = 0;
  J json(const std::string &url) {
    if(last >= 0) { double w = last + gap - mono(); if(w > 0) std::this_thread::sleep_for(std::chrono::duration<double>(w)); }
    last = mono();
    requests++;
    long status = 0;
    std::string type;
    try {
      std::string body = osafetch::http_get(url, {"User-Agent: " + ua, "Accept-Encoding: gzip"}, 20.0, {ua}, &status);
      try { J doc = hold::loads(body); fails = 0; return doc; }
      catch(const std::exception &) { type = "JSONDecodeError"; }
    } catch(const osafetch::FetchError &e) {
      std::string w = e.what();
      type = status >= 400 ? "HTTPError" : w.rfind("timeout", 0) == 0 ? "TimeoutError" : "URLError";
    }
    fails++;
    if(status == 403 || status == 429) throw SecStop("SEC HTTP " + std::to_string(status));
    if(fails >= STOP_AFTER)
      throw SecStop(std::to_string(fails) + " errors in a row (last " + type + (status >= 400 ? " HTTP " + std::to_string(status) : std::string()) + ")");
    throw SecError(type, type);
  }
};

// {TICKER: cik} from the sec API's company_tickers.json cache, downloaded again after a day
std::vector<std::pair<std::string, long long>> ticker_ciks(const fs::path &data, SecGet *g, double now, std::map<std::string, long long> &by) {
  fs::path p = sec_dir(data) / "company_tickers.json";
  J doc;
  bool have = false;
  std::error_code ec;
  auto mt = fs::last_write_time(p, ec);
  if(!ec) {
    double mtime = (double)std::chrono::duration_cast<std::chrono::seconds>(mt.time_since_epoch() - (fs::file_time_type::clock::now().time_since_epoch() -
                   std::chrono::system_clock::now().time_since_epoch())).count();
    if(now - mtime < TICKERS_MAX_AGE) { std::string t; if(hold::read_file(p.string(), t)) { try { doc = hold::loads(t); have = true; } catch(...) {} } }
  }
  if(!have && g) {
    try {
      doc = g->json("https://www.sec.gov/files/company_tickers.json");
      fs::create_directories(p.parent_path(), ec);
      hold::atomic_write(p, hold::dumps(doc));
      have = true;
    } catch(const SecStop &) { throw; }
    catch(const SecError &e) { std::cerr << "WARNING crowdfunding: company_tickers.json not downloaded (" << e.type << ")\n"; }
  }
  if(!have) { std::string t; if(!hold::read_file(p.string(), t)) return {}; try { doc = hold::loads(t); } catch(...) { return {}; } }
  std::vector<std::pair<std::string, long long>> out;
  auto take = [&](const J &row) {
    if(!row.is_object() || !row.contains("ticker") || !row.contains("cik_str")) return;
    std::string t = str(row["ticker"]);
    for(auto &c : t) c = (char)std::toupper((unsigned char)c);
    long long cik;
    const J &c = row["cik_str"];
    if(c.is_number_integer()) cik = c.get<long long>();
    else if(c.is_string()) { try { size_t pos; cik = std::stoll(osafetch::trim(c.get<std::string>()), &pos); } catch(...) { return; } }
    else if(c.is_number_float() && std::isfinite(c.get<double>())) cik = (long long)c.get<double>();
    else return;
    if(!by.count(t)) { by[t] = cik; out.push_back({t, cik}); }
  };
  if(doc.is_object()) for(auto it = doc.begin(); it != doc.end(); ++it) take(it.value());
  else if(doc.is_array()) for(auto &r : doc) take(r);
  return out;
}

// the symbols of the SIP runs of the last `days` days: candidates (newest first), the day trade top 10, the universe
std::vector<std::string> recent_symbols(const fs::path &data, int days) {
  time_t t = time(nullptr) - (time_t)days * 86400;
  struct tm tm; localtime_r(&t, &tm);
  char cut[16]; strftime(cut, sizeof cut, "%Y%m%d", &tm);
  fs::path base = data / "screeners" / "sip" / "reports";
  std::vector<fs::path> dirs = {base / "archive", base / "archive" / "history"};
  auto files = [&](const std::string &prefix) {
    std::vector<std::pair<std::string, std::string>> got;
    for(auto &d : dirs) {
      glob_t g{};
      std::string pat = (d / (prefix + "_*.csv")).string();
      if(glob(pat.c_str(), 0, nullptr, &g) == 0)
        for(size_t i = 0; i < g.gl_pathc; i++) {
          std::string fn = g.gl_pathv[i], stem = fs::path(fn).stem().string();
          std::string stamp = stem.substr(std::min(stem.size(), prefix.size() + 1)).substr(0, 8);
          bool digits = !stamp.empty() && std::all_of(stamp.begin(), stamp.end(), ::isdigit);
          if(digits && stamp >= cut) got.push_back({stamp + stem.substr(stem.size() >= 6 ? stem.size() - 6 : 0), fn});
        }
      globfree(&g);
    }
    std::sort(got.begin(), got.end(), std::greater<>());
    std::vector<std::string> out;
    for(auto &x : got) out.push_back(x.second);
    return out;
  };
  std::vector<std::string> all = {(base / "sip_candidates.csv").string()};
  for(auto prefix : {"sip_candidates", "sip_daytrade_top10", "sip_universe"}) for(auto &f : files(prefix)) all.push_back(f);
  std::vector<std::string> out;
  std::set<std::string> seen;
  for(auto &fn : all) {
    std::string text;
    if(!hold::read_file(fn, text)) continue;
    auto rows = osafetch::csv_rows(text);
    if(rows.empty()) continue;
    int ti = -1;
    for(size_t i = 0; i < rows[0].size(); i++) if(rows[0][i] == "Ticker") ti = (int)i;     // DictReader: the last one wins
    for(size_t r = 1; r < rows.size(); r++) {
      std::string tk = ti >= 0 && (size_t)ti < rows[r].size() ? osafetch::trim(rows[r][(size_t)ti]) : "";
      for(auto &c : tk) c = (char)std::toupper((unsigned char)c);
      if(!tk.empty() && tk[0] != '^' && seen.insert(tk).second) out.push_back(tk);
    }
  }
  return out;
}

double fnum(const J &v, bool &ok) {
  ok = true;
  if(v.is_null()) return 0;
  if(v.is_number() && !v.is_boolean()) return v.get<double>();
  if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
  if(v.is_string()) { try { size_t p; double x = std::stod(v.get<std::string>(), &p); return x; } catch(...) { ok = false; return 0; } }
  ok = false;
  return 0;
}

bool due(const J &entry, double now) {
  if(!entry.is_object()) return true;
  bool ok1, ok2;
  double checked = fnum(truthy(get(entry, "checked")) ? entry["checked"] : J(0), ok1);
  double tried = fnum(truthy(get(entry, "last_try")) ? entry["last_try"] : J(0), ok2);
  if(!ok1 || !ok2) return true;
  if(now - tried < RETRY_HOURS * 3600) return false;
  double age = now - checked;
  return age >= (get(entry, "crowdfunded").is_boolean() ? FRESH_DAYS * 86400 : RETRY_HOURS * 3600);
}

J check_cik(SecGet &g, long long cik, const std::string &today, double deadline) {
  J main_doc;
  char url[128];
  snprintf(url, sizeof url, "https://data.sec.gov/submissions/CIK%010lld.json", cik);
  try { main_doc = g.json(url); }
  catch(const SecStop &) { throw; }
  catch(const SecError &e) {
    return J{{"crowdfunded", nullptr}, {"forms", J::array()}, {"first", ""}, {"last", ""}, {"as_of", today}, {"error", "submissions: " + e.type}};
  }
  std::map<std::string, J> pages;
  if(evaluate(main_doc, {}, today)["forms"].empty()) {
    for(auto &name : older_pages(main_doc)) {
      if(deadline > 0 && mono() >= deadline) break;
      try { pages[name] = g.json("https://data.sec.gov/submissions/" + name); }
      catch(const SecStop &) { throw; }
      catch(const SecError &) { pages[name] = J(); }
    }
  }
  return evaluate(main_doc, pages, today);
}

std::string gtext(double v) { return hold::gfmt(v, 6); }

int refresh(const fs::path &data, std::vector<std::string> symbols, bool given, int max_symbols, int days, double rate, double max_minutes) {
  auto say = [](const std::string &t) { std::cout << t << std::endl; };
  std::string ua = osafetch::trim(env("OSA_SEC_USER_AGENT"));
  if(ua.empty()) { say("crowdfunding: OSA_SEC_USER_AGENT not set (the cache is unchanged)"); return 0; }
  fs::path lockp = cache_path(data).parent_path() / "crowdfunding.lock";
  std::error_code ec;
  fs::create_directories(lockp.parent_path(), ec);
  int lk = ::open(lockp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if(lk < 0) { say("crowdfunding: no cache folder (OSError; the cache is unchanged)"); return 0; }
  if(flock(lk, LOCK_EX | LOCK_NB) != 0) { ::close(lk); say("crowdfunding: another refresh is running (crowdfunding.lock)"); return 0; }
  SecGet g;
  g.ua = ua;
  double r = rate > 0 ? std::min(rate, 5.0) : RATE;
  g.gap = r > 0 ? 1.0 / r : 0.25;
  double now = wall();
  char today[16];
  { time_t t = (time_t)now; struct tm tm; localtime_r(&t, &tm); strftime(today, sizeof today, "%Y-%m-%d", &tm); }
  double deadline = max_minutes > 0 ? mono() + max_minutes * 60 : 0;
  std::vector<std::string> syms;
  {
    std::vector<std::string> src = given ? symbols : recent_symbols(data, days);
    std::set<std::string> seen;
    for(auto s : src) {
      s = osafetch::trim(s);
      for(auto &c : s) c = (char)std::toupper((unsigned char)c);
      if(!s.empty() && seen.insert(s).second) syms.push_back(s);
    }
    if((int)syms.size() > max_symbols) syms.resize((size_t)std::max(max_symbols, 0));
  }
  J cache = load_cache(data);
  std::map<std::string, long long> by;
  try { ticker_ciks(data, &g, now, by); }
  catch(const SecStop &stop) { say(std::string("crowdfunding: stopped (") + stop.what() + "); the cache is unchanged, the next night tries again"); ::close(lk); return 0; }
  if(by.empty()) { say("crowdfunding: no SEC ticker list (company_tickers.json); the cache is unchanged"); ::close(lk); return 0; }
  int no_cik = 0, fresh = 0, checked = 0, ntrue = 0, nfalse = 0, unknown = 0;
  std::vector<std::string> todo;
  std::set<std::string> todo_seen;
  for(auto &s : syms) {
    long long cik = 0;
    auto it = by.find(s);
    if(it != by.end() && it->second) cik = it->second;
    else { std::string d = s; std::replace(d.begin(), d.end(), '.', '-'); auto i2 = by.find(d); if(i2 != by.end()) cik = i2->second; }
    if(!cik) { no_cik++; cache["tickers"].erase(s); continue; }
    std::string key = cik_key(cik);
    cache["tickers"][s] = key;
    if(due(get(cache["ciks"], key.c_str()), now)) { if(todo_seen.insert(key).second) todo.push_back(key); }
    else fresh++;
  }
  say("crowdfunding: " + std::to_string(syms.size()) + " symbols, " + std::to_string(no_cik) + " without a CIK, " + std::to_string(fresh) +
      " fresh, " + std::to_string(todo.size()) + " CIKs to read (at most " + gtext(rate) + " requests a second)");
  try {
    for(size_t i = 1; i <= todo.size(); i++) {
      const std::string &key = todo[i - 1];
      if(deadline > 0 && mono() >= deadline) {
        say("crowdfunding: stopped after " + gtext(max_minutes) + " min, " + std::to_string(todo.size() - i + 1) + " CIKs left for the next run");
        break;
      }
      J entry;
      try { entry = check_cik(g, std::stoll(key), today, deadline); }
      catch(const SecStop &stop) { say(std::string("crowdfunding: stopped (") + stop.what() + "); " + std::to_string(todo.size() - i + 1) + " CIKs left for the next night"); break; }
      J old = get(cache["ciks"], key.c_str());
      if(entry["crowdfunded"].is_null() && old.is_object() && get(old, "crowdfunded").is_boolean()) {
        J kept = old;
        kept["last_try"] = now;
        kept["last_error"] = truthy(entry["error"]) ? entry["error"] : J("unknown");
        cache["ciks"][key] = kept;
        checked++;
        continue;
      }
      if(entry["crowdfunded"].is_null()) {
        entry["last_try"] = now;
        entry["last_error"] = truthy(entry["error"]) ? entry["error"] : J("unknown");
        entry["checked"] = old.is_object() && old.contains("checked") ? old["checked"] : J(0);
      } else entry["checked"] = now;
      cache["ciks"][key] = entry;
      checked++;
      if(entry["crowdfunded"] == true) ntrue++; else if(entry["crowdfunded"] == false) nfalse++; else unknown++;
      if(i % SAVE_EVERY == 0) save_cache(data, cache);
    }
  } catch(const std::exception &e) {
    save_cache(data, cache);
    say("crowdfunding: stopped (Exception); what was read so far is saved");
    ::close(lk);
    return 0;
  }
  save_cache(data, cache);
  say("crowdfunding: done, " + std::to_string(checked) + " read (" + std::to_string(ntrue) + " crowdfunded, " + std::to_string(nfalse) + " not, " +
      std::to_string(unknown) + " unknown), " + std::to_string(g.requests) + " requests");
  ::close(lk);
  return 0;
}

int show(const fs::path &data, const std::vector<std::string> &symbols) {
  J cache = load_cache(data);
  for(auto s : symbols) {
    for(auto &c : s) c = (char)std::toupper((unsigned char)c);
    J key = get(cache["tickers"], s.c_str());
    J e = key.is_null() ? J() : get(cache["ciks"], str(key).c_str());
    J flag = e.is_object() ? get(e, "crowdfunded") : J();
    std::string forms, first, last, as_of;
    if(e.is_object()) {
      if(get(e, "forms").is_array()) for(auto &f : e["forms"]) forms += (forms.empty() ? "" : ",") + str(f);
      first = truthy(get(e, "first")) ? str(e["first"]) : ""; last = truthy(get(e, "last")) ? str(e["last"]) : "";
      as_of = truthy(get(e, "as_of")) ? str(e["as_of"]) : "";
    }
    std::cout << s << ": crowdfunded_origin " << (flag.is_boolean() ? (flag.get<bool>() ? "True" : "False") : "unknown") << " ("
              << (forms.empty() ? "-" : forms) << " " << first << " " << last << "; as of " << (as_of.empty() ? "-" : as_of) << ")\n";
  }
  return 0;
}

int usage(const char *why) {
  std::cerr << "usage: osa_crowdfunding refresh [--data DIR] [--symbols A,B] [--max-symbols N] [--days N] [--rate R] [--max-minutes M]\n"
               "       osa_crowdfunding show SYM [SYM ...] [--data DIR]\n";
  if(why) std::cerr << "error: " << why << "\n";
  return 64;
}

}  // namespace

int main(int argc, char **argv) {
  if(argc < 2) return usage(nullptr);
  std::string cmd = argv[1];
  std::string d = env("OSA_DATA");
  if(d.empty()) d = env("OSAdata");
  if(d.empty()) d = env("HOME") + "/osa_data";
  fs::path data = d;
  std::vector<std::string> symbols, words;
  bool given = false;
  int max_symbols = 1500, days = 3;
  double rate = RATE, max_minutes = 25;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { usage(("argument " + a + ": expected one argument").c_str()); std::exit(64); } return argv[++i]; };
    try {
      if(a == "--data") data = val();
      else if(a == "--symbols") { std::stringstream ss(val()); std::string s; while(std::getline(ss, s, ',')) if(!osafetch::trim(s).empty()) symbols.push_back(s); given = !symbols.empty(); }
      else if(a == "--max-symbols") max_symbols = std::stoi(val());
      else if(a == "--days") days = std::stoi(val());
      else if(a == "--rate") rate = std::stod(val());
      else if(a == "--max-minutes") max_minutes = std::stod(val());
      else if(!a.empty() && a[0] != '-') words.push_back(a);
      else return usage(("unrecognized argument " + a).c_str());
    } catch(const std::exception &) { return usage(("bad value for " + a).c_str()); }
  }
  if(cmd == "refresh") return refresh(data, symbols, given, max_symbols, days, std::min(std::max(rate, 0.1), 5.0), max_minutes);
  if(cmd == "show") { if(words.empty()) return usage("show needs a symbol"); return show(data, words); }
  return usage(("unknown command " + cmd).c_str());
}
