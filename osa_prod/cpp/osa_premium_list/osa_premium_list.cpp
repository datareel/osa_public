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
// osa_premium_list: the SIP premium list in C++, the production twin of
// premium_policy.refresh (python/osa_sip/osa_sip/premium_policy.py stays
// the development version and the reference).
//
//   osa_premium_list refresh [--data DIR] [--out DIR] [--bars FILE]
//                            [--no-fetch] [--now ISO] [--save-bars FILE]
//                            [--inputs FILE] [--osa-fetch BIN]
//
// The seeds + the allowlist + the newest SIP run's universe stocks that
// pass the premium numbers on the screen (premium_policy.candidates_for;
// not the denylist, not a 3x pool ETF), market caps from the newest Finviz
// profile table, their daily bars (one osa_fetch bars call, or --bars feed
// lines), the numbers (14 day ATR $, 20 day dollar volume: CPython 3.12's
// compensated sum), why each is in or out, the passing seeds first then by
// ATR %, up to premium_max -> <out>/var/osa_sip_run_cpp/
// premium_effective.json byte for byte as json.dumps(indent=1,
// sort_keys=True) + '\n'.
//
// --inputs FILE is required (since 11/20/2026; no Python child): the params
// and the universe rows as cpp/bin/osa_premium_inputs prints them (the
// wrapper writes it), the format of osa_public's `python3 -m
// osa_sip.premium_cpp inputs`, which osa_public's parity tests pass.
// --save-bars writes what osa_fetch answered (the live check). Keys:
// osa_fetch reads them from the environment (osa_market_keys.sh); this
// program never sees them.
//
// Exit 0 written, 1 error (nothing written), 2 a fetch refused in market
// hours (09:30-16:00 ET, as Python), 64 usage.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <climits>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "reg_py.h"

namespace {

using reg::J;
using reg::Opt;
namespace fs = std::filesystem;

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

// run argv in cwd, stdout captured, stderr passed through; false when it could not start
bool run_child(const std::vector<std::string> &argv, const std::string &cwd, std::string &out, int &status) {
  int pfd[2];
  if(pipe(pfd) != 0) return false;
  pid_t pid = fork();
  if(pid < 0) { close(pfd[0]); close(pfd[1]); return false; }
  if(pid == 0) {
    dup2(pfd[1], 1);
    close(pfd[0]); close(pfd[1]);
    if(!cwd.empty() && chdir(cwd.c_str()) != 0) _exit(127);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execvp(a[0], a.data());
    _exit(127);
  }
  close(pfd[1]);
  char buf[65536];
  ssize_t n;
  while((n = read(pfd[0], buf, sizeof(buf))) > 0 || (n < 0 && errno == EINTR)) if(n > 0) out.append(buf, (size_t)n);
  close(pfd[0]);
  int st = 0;
  while(waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
  status = WIFEXITED(st) ? WEXITSTATUS(st) : 128 + (WIFSIGNALED(st) ? WTERMSIG(st) : 0);
  return true;
}

std::string self_dir() {
  char b[PATH_MAX];
  ssize_t n = readlink("/proc/self/exe", b, sizeof(b) - 1);
  if(n <= 0) return ".";
  b[n] = 0;
  return fs::path(b).parent_path().string();
}

// ---- Python pieces
const J &get(const J &d, const char *k) { return reg::get(d, k); }

std::string str_of(const J &v, const char *what) {
  if(!v.is_string()) throw Fatal(std::string("a ") + what + " that is not text");
  return v.get<std::string>();
}

std::vector<std::string> str_list(const J &v, const char *what) {
  std::vector<std::string> out;
  if(!v.is_array()) throw Fatal(std::string(what) + " is not a list");
  for(auto &x : v) out.push_back(str_of(x, what));
  return out;
}

bool contains(const std::vector<std::string> &v, const std::string &t) { return std::find(v.begin(), v.end(), t) != v.end(); }

// a[-n:] as Python slices it
template <class T> std::vector<T> tail(const std::vector<T> &a, long long n) {
  long long len = (long long)a.size(), start = -n;
  if(start < 0) { start += len; if(start < 0) start = 0; }
  if(start > len) start = len;
  return std::vector<T>(a.begin() + start, a.end());
}

long long py_int(const J &v, const char *what) {           // int(x) of a number (truncation)
  double x = reg::to_float(v, what);
  if(!std::isfinite(x)) throw Fatal(std::string("int() of ") + what);
  return (long long)std::trunc(x);
}

std::string fmt_g(double x) { char b[64]; snprintf(b, sizeof(b), "%g", x); return b; }

// f"{x:,.0f}"
std::string comma0(double x) {
  std::string s = reg::fixed(x, 0);
  std::string sign;
  if(!s.empty() && s[0] == '-') { sign = "-"; s.erase(0, 1); }
  if(s.find_first_not_of("0123456789") != std::string::npos) return sign + s;   // inf / nan
  std::string o;
  int k = 0;
  for(size_t i = s.size(); i-- > 0;) { o.insert(o.begin(), s[i]); if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ','); }
  return sign + o;
}

std::string str_float(double x) { return reg::float_repr(x); }   // str(float)

J opt_json(const Opt &o) { return o.has ? J(o.v) : J(); }

// ---- the inputs
struct Inputs {
  J params;                                      // premium_policy.params(): premium_* / price_tier_* keys
  std::vector<std::string> pool3x, seed, allow, deny;
  std::string snapshot;
  bool has_universe = false;
  J universe;
};

Inputs read_inputs(const std::string &text) {
  J doc;
  if(!reg::loads(text, doc) || !doc.is_object()) throw Fatal("the Python inputs step printed no JSON object");
  Inputs in;
  in.params = reg::req(doc, "params");
  if(!in.params.is_object()) throw Fatal("params is not an object");
  in.pool3x = str_list(reg::req(doc, "etf_pool_3x"), "etf_pool_3x");
  in.seed = str_list(reg::req(in.params, "premium_seed"), "premium_seed");
  in.allow = str_list(reg::req(in.params, "premium_allowlist"), "premium_allowlist");
  in.deny = str_list(reg::req(in.params, "premium_denylist"), "premium_denylist");
  const J &s = get(doc, "snapshot");
  in.snapshot = s.is_string() ? s.get<std::string>() : "";
  in.universe = get(doc, "universe");
  in.has_universe = in.universe.is_array();
  return in;
}

double num_param(const J &p, const char *k) { return reg::cmp_number(reg::req(p, k), k); }

// premium_policy.universe_candidates: {TICKER: cap} in first-seen order (a repeated ticker keeps its place, its last cap)
std::vector<std::pair<std::string, Opt>> universe_candidates(const Inputs &in) {
  std::vector<std::pair<std::string, Opt>> out;
  if(!in.has_universe) return out;
  double mp = num_param(in.params, "premium_min_price"), ma = num_param(in.params, "premium_min_atr_usd"),
         md = num_param(in.params, "premium_min_dollar_volume"), mc = num_param(in.params, "premium_min_market_cap");
  for(auto &r : in.universe) {
    if(!r.is_array() || r.size() != 5) throw Fatal("a universe row that is not [Ticker, Price, ATR, Avg_Volume, Market_Cap]");
    std::string t = str_of(r[0], "ticker");
    Opt price = reg::num(r[1]), atr = reg::num(r[2]), vol = reg::num(r[3]), cap = reg::num(r[4]);
    if(t.empty() || !price.has || !atr.has || !vol.has) continue;
    if(price.v >= mp && atr.v >= ma && vol.v * price.v >= md && (!cap.has || cap.v >= mc)) {
      auto it = std::find_if(out.begin(), out.end(), [&](auto &x) { return x.first == t; });
      if(it == out.end()) out.push_back({t, cap}); else it->second = cap;
    }
  }
  return out;
}

// etf_policy.profile_table + the caps of premium_policy.refresh (csv.DictReader)
std::map<std::string, Opt> profile_caps(const std::string &data) {
  std::map<std::string, Opt> caps;
  fs::path dir = fs::path(data) / "var" / "stock_market_data";
  std::error_code ec;
  if(!fs::is_directory(dir, ec)) return caps;
  std::vector<std::string> files;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.rfind("finvizelite_profile_stock_table_", 0) == 0 && n.size() > 4 && n.compare(n.size() - 4, 4, ".csv") == 0)
      files.push_back(e.path().string());
  }
  if(files.empty()) return caps;
  std::sort(files.begin(), files.end());
  std::string text;
  if(!read_text(files.back(), text)) { logline("WARNING", "profile table unreadable: " + files.back()); return caps; }
  // the csv module: fields, quotes, any line end; DictReader skips empty rows
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> rec;
  std::string f;
  bool q = false, field = false;
  auto end_row = [&]() { if(field || !rec.empty()) { rec.push_back(f); rows.push_back(rec); } rec.clear(); f.clear(); field = false; };
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) { if(c == '"') { if(i + 1 < text.size() && text[i + 1] == '"') { f += '"'; i++; } else q = false; } else f += c; continue; }
    if(c == '"' && f.empty()) { q = true; field = true; }
    else if(c == ',') { rec.push_back(f); f.clear(); field = true; }
    else if(c == '\n' || c == '\r') { if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++; end_row(); }
    else { f += c; field = true; }
  }
  end_row();
  if(rows.empty()) return caps;
  const auto &hdr = rows[0];
  int tc = -1, mc = -1;
  for(size_t i = 0; i < hdr.size(); i++) { if(hdr[i] == "Ticker") tc = (int)i; if(hdr[i] == "Market Cap") mc = (int)i; }
  for(size_t r = 1; r < rows.size(); r++) {
    if(tc < 0) {                                         // r['Ticker'] after r.get('Ticker'): no column = no row passes
      continue;
    }
    if((size_t)tc >= rows[r].size() || rows[r][(size_t)tc].empty()) continue;
    std::string t = rows[r][(size_t)tc];
    for(unsigned char ch : t) if(ch >= 0x80) throw Fatal("a profile ticker outside ASCII (str.strip / upper are Unicode)");
    t = reg::upper(reg::strip(t));
    Opt cap;
    if(mc >= 0 && (size_t)mc < rows[r].size()) cap = reg::num(J(rows[r][(size_t)mc]));
    caps[t] = cap;
  }
  return caps;
}

// premium_policy.candidates_for
std::vector<std::pair<std::string, Opt>> candidates_for(const Inputs &in, const std::map<std::string, Opt> &caps) {
  auto found = universe_candidates(in);
  std::vector<std::pair<std::string, Opt>> out;
  std::vector<std::string> order = in.seed;
  order.insert(order.end(), in.allow.begin(), in.allow.end());
  for(auto &x : found) order.push_back(x.first);
  for(auto &t : order) {
    if(std::any_of(out.begin(), out.end(), [&](auto &x) { return x.first == t; }) || contains(in.deny, t) || contains(in.pool3x, t)) continue;
    auto fi = std::find_if(found.begin(), found.end(), [&](auto &x) { return x.first == t; });
    if(fi != found.end()) out.push_back({t, fi->second});
    else { auto ci = caps.find(t); out.push_back({t, ci == caps.end() ? Opt() : ci->second}); }
  }
  return out;
}

// etf_policy.bars_from_lines
std::map<std::string, std::vector<J>> bars_from_lines(const std::string &text) {
  std::map<std::string, std::vector<J>> out;
  for(auto &raw : reg::splitlines(text)) {
    std::string line = reg::strip(raw);
    if(line.empty()) continue;
    J j;
    if(!reg::loads(line, j)) continue;
    if(!j.is_object()) throw Fatal("a feed line that is not an object (Python's j.get raises)");
    const J &k = get(j, "k"), &s = get(j, "s");
    if(!(k.is_string() && k.get<std::string>() == "d") || !reg::truthy(s)) continue;
    if(!s.is_string()) continue;                         // a non-text symbol never matches a ticker
    out[s.get<std::string>()].push_back(j);
  }
  for(auto &kv : out) {
    for(auto &b : kv.second) if(b.contains("d") && !b["d"].is_string()) throw Fatal("a bar day that is not text");
    std::stable_sort(kv.second.begin(), kv.second.end(), [](const J &a, const J &b) {
      return (a.contains("d") ? a["d"].get<std::string>() : std::string()) < (b.contains("d") ? b["d"].get<std::string>() : std::string());
    });
  }
  return out;
}

// premium_policy.metrics
struct Metrics { long long sessions = 0; Opt last_close; std::string last_day; Opt atr_usd, atr_pct, dollar_volume; };

Metrics metrics(const std::vector<J> &all, long long atr_days, long long volume_days) {
  std::vector<const J *> bars;
  for(auto &b : all) {
    bool ok = true;
    for(const char *k : {"o", "h", "l", "c", "v"}) if(!reg::num(get(b, k)).has) { ok = false; break; }
    if(ok) bars.push_back(&b);
  }
  Metrics m;
  if(bars.size() < 2) return m;
  std::vector<double> tr;
  for(size_t i = 1; i < bars.size(); i++) {
    double h = reg::to_float((*bars[i])["h"], "h"), l = reg::to_float((*bars[i])["l"], "l"), pc = reg::to_float((*bars[i - 1])["c"], "c");
    tr.push_back(reg::py_max(h, pc) - reg::py_min(l, pc));
  }
  m.sessions = (long long)tr.size();
  m.last_close = Opt(reg::to_float((*bars.back())["c"], "c"));
  m.last_day = reg::py_str(bars.back()->contains("d") ? (*bars.back())["d"] : J(""));
  auto recent = tail(tr, atr_days);
  if(recent.empty()) throw Fatal("ZeroDivisionError: no true ranges in the ATR window");
  m.atr_usd = Opt(reg::py_sum(recent) / double(recent.size()));
  if(m.last_close.v > 0) m.atr_pct = Opt(m.atr_usd.v / m.last_close.v * 100);
  auto vb = tail(bars, volume_days);
  if(vb.empty()) throw Fatal("ZeroDivisionError: no bars in the volume window");
  std::vector<double> dv;
  for(auto *b : vb) dv.push_back(reg::to_float((*b)["c"], "c") * reg::to_float((*b)["v"], "v"));
  m.dollar_volume = Opt(reg::py_sum(dv) / double(vb.size()));
  return m;
}

// premium_policy.misses
std::vector<std::string> misses(const Metrics &m, const J &p, const Opt &cap) {
  const J &ad = reg::req(p, "premium_atr_days");
  if((double)m.sessions < reg::cmp_number(ad, "premium_atr_days"))
    return {std::to_string(m.sessions) + " sessions of bars (needs " + reg::py_str(ad) + ")"};
  std::vector<std::string> why;
  struct K { const Opt *v; const char *floor, *label; };
  for(const K &k : {K{&m.last_close, "premium_min_price", "price"}, K{&m.atr_usd, "premium_min_atr_usd", "ATR $"},
                    K{&m.dollar_volume, "premium_min_dollar_volume", "dollar volume"}}) {
    double floor = num_param(p, k.floor);
    if(!k.v->has || k.v->v < floor)
      why.push_back(std::string(k.label) + " " + (k.v->has ? str_float(reg::py_round(k.v->v, 2)) : std::string("None")) +
                    " under " + fmt_g(floor));
  }
  double mc = num_param(p, "premium_min_market_cap");
  if(cap.has && cap.v < mc) why.push_back("market cap " + reg::fixed(cap.v / 1e9, 1) + "B under " + fmt_g(mc / 1e9) + "B");
  return why;
}

std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
  return o;
}

// premium_policy.rank + build_file
J build_file(const std::map<std::string, std::vector<J>> &bars, const Inputs &in,
             const std::vector<std::pair<std::string, Opt>> &cands, const std::string &generated, double epoch,
             const std::string &source) {
  const J &p = in.params;
  long long atr_days = py_int(reg::req(p, "premium_atr_days"), "premium_atr_days");
  long long vol_days = py_int(reg::req(p, "premium_volume_days"), "premium_volume_days");
  struct Row { std::string t; Metrics m; bool seed; Opt cap; bool in_ = false; long long rank = 0; std::string why; };
  std::vector<Row> rows;
  std::vector<size_t> passing;
  static const std::vector<J> none;
  for(auto &c : cands) {
    auto bi = bars.find(c.first);
    Row r{c.first, metrics(bi == bars.end() ? none : bi->second, atr_days, vol_days), contains(in.seed, c.first), c.second};
    auto w = misses(r.m, p, r.cap);
    r.why = join(w, "; ");
    if(w.empty()) passing.push_back(rows.size());
    rows.push_back(r);
  }
  std::stable_sort(passing.begin(), passing.end(), [&](size_t a, size_t b) {
    const Row &x = rows[a], &y = rows[b];
    double ax = -(x.m.atr_pct.has && x.m.atr_pct.v != 0 ? x.m.atr_pct.v : 0.0), ay = -(y.m.atr_pct.has && y.m.atr_pct.v != 0 ? y.m.atr_pct.v : 0.0);
    if(!x.seed != !y.seed) return !x.seed < !y.seed;
    if(ax != ay) return ax < ay;
    return x.t < y.t;
  });
  long long pmax = py_int(reg::req(p, "premium_max"), "premium_max");
  J selected = J::array();
  long long i = 0;
  for(size_t k : passing) {
    Row &r = rows[k];
    r.rank = ++i;
    if((long long)selected.size() >= pmax) {
      r.why = "rank " + std::to_string(i) + ": no room under premium_max " + std::to_string(pmax);
      continue;
    }
    if(!r.m.atr_pct.has) throw Fatal("TypeError: formatting a missing ATR %");
    selected.push_back(r.t);
    r.in_ = true;
    r.why = std::string(r.seed ? "seed, " : "") + "ATR $" + reg::fixed(r.m.atr_usd.v, 2) + " (" + reg::fixed(r.m.atr_pct.v, 1) +
            "%), close " + reg::fixed(r.m.last_close.v, 2) + ", $" + comma0(r.m.dollar_volume.v / 1e6) + "M a day";
  }
  J stocks = J::object();
  for(auto &r : rows) {
    J s = J::object();
    s["sessions"] = r.m.sessions;
    s["last_close"] = opt_json(r.m.last_close);
    s["last_day"] = r.m.last_day;
    s["atr_usd"] = opt_json(r.m.atr_usd);
    s["atr_pct"] = opt_json(r.m.atr_pct);
    s["dollar_volume"] = opt_json(r.m.dollar_volume);
    s["seed"] = r.seed;
    s["market_cap"] = opt_json(r.cap);
    s["in"] = r.in_;
    s["rank"] = r.rank ? J(r.rank) : J();
    s["why"] = r.why;
    stocks[r.t] = s;
  }
  J params = J::object();
  for(const char *k : {"premium_seed", "premium_allowlist", "premium_denylist", "premium_max", "premium_min_price",
                       "premium_min_atr_usd", "premium_min_dollar_volume", "premium_min_market_cap", "premium_atr_days",
                       "premium_volume_days", "premium_max_age_hours"})
    if(p.contains(k)) params[k] = p[k];
  J doc = J::object();
  doc["version"] = 1;
  doc["generated"] = generated;
  doc["generated_epoch"] = epoch;
  doc["source"] = source;
  doc["params"] = params;
  doc["selected"] = selected;
  doc["stocks"] = stocks;
  return doc;
}

bool write_atomic(const std::string &path, const std::string &body) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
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

std::string env_or(const char *k, const std::string &d) { const char *v = getenv(k); return v && *v ? v : d; }

}  // namespace

int main(int argc, char **argv) {
  if(!getenv("TZ")) setenv("TZ", "America/New_York", 1);
  tzset();
  std::string cmd, data, out, bars_file, now_s, save_bars, inputs_file, osa_fetch;
  bool no_fetch = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 >= argc) { fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } dst = argv[++i]; };
    if(a == "--data") val(data);
    else if(a == "--out") val(out);
    else if(a == "--bars") val(bars_file);
    else if(a == "--no-fetch") no_fetch = true;
    else if(a == "--now") val(now_s);
    else if(a == "--save-bars") val(save_bars);
    else if(a == "--inputs") val(inputs_file);
    else if(a == "--osa-fetch") val(osa_fetch);
    else if(a == "-h" || a == "--help") { printf("usage: osa_premium_list refresh [--data DIR] [--out DIR] [--bars FILE] [--no-fetch]\n"); return 0; }
    else if(!a.empty() && a[0] == '-') { fprintf(stderr, "unknown option %s\n", a.c_str()); return 64; }
    else if(cmd.empty()) cmd = a;
    else { fprintf(stderr, "unexpected argument %s\n", a.c_str()); return 64; }
  }
  if(cmd != "refresh") { fprintf(stderr, "only `refresh` is ported (show stays Python)\n"); return 64; }
  const std::string home = env_or("HOME", "");
  auto expand = [&](std::string p) { return !p.empty() && p[0] == '~' ? home + p.substr(1) : p; };
  data = expand(data.empty() ? env_or("OSA_DATA", home + "/osa_data") : data);
  out = out.empty() ? data : expand(out);

  if(bars_file.empty() && !no_fetch) {                     // main(): no fetch in market hours (the wall clock, ET)
    time_t t = time(nullptr);
    struct tm et;
    std::string old = env_or("TZ", "");
    setenv("TZ", "America/New_York", 1); tzset();
    localtime_r(&t, &et);
    setenv("TZ", old.c_str(), 1); tzset();
    int m = et.tm_hour * 60 + et.tm_min;
    if(et.tm_wday >= 1 && et.tm_wday <= 5 && m >= 9 * 60 + 30 && m < 16 * 60) {
      fprintf(stderr, "refusing a fetch in market hours (09:30-16:00 ET)\n");
      return 2;
    }
  }
  try {
    // now: datetime.now().astimezone() (or --now, aware)
    std::string generated;
    double epoch;
    if(!now_s.empty()) {
      reg::IsoTime t;
      if(!reg::parse_iso(now_s, t) || !t.has_tz) { fprintf(stderr, "--now: an aware ISO time\n"); return 64; }
      struct tm tmv{};
      tmv.tm_year = t.y - 1900; tmv.tm_mon = t.mo - 1; tmv.tm_mday = t.d; tmv.tm_hour = t.h; tmv.tm_min = t.mi; tmv.tm_sec = t.s;
      long long us = ((long long)timegm(&tmv) - t.offset) * 1000000LL + t.us;
      epoch = (double)us / 1e6;
      generated = reg::stamp(&t);
    } else {
      struct timeval tv;
      gettimeofday(&tv, nullptr);
      epoch = (double)((long long)tv.tv_sec * 1000000LL + tv.tv_usec) / 1e6;
      time_t tt = tv.tv_sec;
      struct tm lt;
      localtime_r(&tt, &lt);
      char b[32];
      strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S", &lt);
      generated = std::string(b) + reg::offset_text((int)lt.tm_gmtoff);
    }
    // the Python step: params + the snapshot's universe
    std::string text;
    if(!inputs_file.empty()) {
      if(!read_text(inputs_file, text)) throw Fatal("cannot read " + inputs_file);
    } else {
      // osa_prod has no Python inputs step (the owner 11/19: PROD loads no osa_public code): cpp/bin/osa_premium_inputs
      throw Fatal("--inputs FILE is required (automate/osa_sip_premium_list.sh writes it with cpp/bin/osa_premium_inputs)");
    }
    Inputs in = read_inputs(text);
    auto caps = profile_caps(data);
    auto cands = candidates_for(in, caps);
    std::string bars_text, source;
    if(!bars_file.empty()) {
      if(!read_text(bars_file, bars_text)) throw Fatal("cannot read " + bars_file);
      source = "file " + fs::path(bars_file).filename().string();
    } else if(!no_fetch) {
      long long sessions = std::max(py_int(reg::req(in.params, "premium_atr_days"), "premium_atr_days"),
                                    py_int(reg::req(in.params, "premium_volume_days"), "premium_volume_days")) + 10;
      long long months = (sessions * 7) / 5 / 30 + 1;
      std::string syms;
      for(auto &c : cands) syms += (syms.empty() ? "" : ",") + c.first;
      std::string bin = osa_fetch.empty() ? self_dir() + "/osa_fetch" : osa_fetch;
      int st = 0;
      if(!run_child({bin, "bars", "--period", std::to_string(std::max(1LL, months)) + "mo", "--interval", "1d", "--symbols", syms},
                    "", bars_text, st))
        throw Fatal("cannot start " + bin);
      if(st != 0) throw Fatal("osa_fetch bars exit " + std::to_string(st));
      if(!save_bars.empty() && !write_atomic(save_bars, bars_text)) throw Fatal("cannot write " + save_bars);
      source = "osa_fetch bars";
    } else {
      throw Fatal("no bars: give --bars FILE or allow the fetch");
    }
    auto bars = bars_from_lines(bars_text);
    J doc = build_file(bars, in, cands, generated, epoch, source + "; universe " + (in.snapshot.empty() ? "none" : in.snapshot));
    std::string path = out + "/var/osa_sip_run_cpp/premium_effective.json";
    if(!write_atomic(path, reg::dumps(doc) + "\n")) throw Fatal("cannot write " + path);
    std::vector<std::string> sel;
    for(auto &t : doc["selected"]) sel.push_back(t.get<std::string>());
    logline("INFO", "premium list: " + (sel.empty() ? std::string("none") : join(sel, ", ")) + " -> " + path);
    printf("%s\n", sel.empty() ? "(none)" : join(sel, " ").c_str());
    return 0;
  } catch(const std::exception &e) {
    logline("ERROR", std::string("premium list (C++) failed: ") + e.what());
    return 1;
  }
}
