// SPDX-License-Identifier: GPL-3.0-or-later
// sip_gather.cpp: the SIP run inputs (see sip_gather.h)
#include "sip_gather.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <regex>
#include <set>
#include <sstream>
#include <thread>
#include <chrono>
#include <ctime>

#include "calendar.h"
#include "json_io.h"
#include "news_store.h"
#include "sip_io.h"
#include "sip_py_json.h"
#include "sip_run.h"
#include "sip_select.h"
#include "market_screener.h"
#include "sources/sources.h"

namespace fs = std::filesystem;

namespace osa::market::gather {

namespace {
std::string pystrip(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace(static_cast<unsigned char>(s[a]))) a++;
  while(b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) b--;
  return s.substr(a, b - a);
}
std::string upper(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
bool exists(const std::string &p) {
  std::error_code ec;
  return !p.empty() && fs::exists(p, ec);
}
bool read_oj(const std::string &path, OJ &out) {
  std::string text;
  if(path.empty() || !read_text(path, text)) return false;
  out = OJ::parse(text, nullptr, false);
  return !out.is_discarded();
}
std::string sval(const OJ &j, const char *k, const std::string &d = "") {
  return j.is_object() && j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : d;
}
double nval(const OJ &j, const char *k, double d) { return j.is_object() && j.contains(k) && j[k].is_number() ? j[k].get<double>() : d; }
bool has(const OJ &list, const std::string &t) {
  if(!list.is_array()) return false;
  for(auto &x : list)
    if(x.is_string() && x.get<std::string>() == t) return true;
  return false;
}
bool write(const std::string &path, const std::string &text, std::string &err) {
  std::string why;
  if(!atomic_write(path, text, &why)) {
    err = "cannot write " + path + ": " + why;
    return false;
  }
  return true;
}
const OJ &sip_params(const OJ &st) {
  static const OJ none = OJ::object();
  if(st.contains("model_params") && st["model_params"].is_object() && st["model_params"].contains("sip") &&
     st["model_params"]["sip"].is_object())
    return st["model_params"]["sip"];
  return none;
}
bool effective_fresh(const OJ &rec, double max_age) {
  return rec.is_object() && !rec.empty() && sval(rec, "error").empty() && rec.contains("age_hours") && rec["age_hours"].is_number() &&
         rec["age_hours"].get<double>() <= max_age;
}
std::vector<std::string> fresh_list(const OJ &rec, double max_age, const OJ &allow, const OJ &deny, const OJ *seeds) {
  std::vector<std::string> src, out;
  if(effective_fresh(rec, max_age)) {
    for(auto &t : rec["selected"])
      if(t.is_string()) src.push_back(t.get<std::string>());
  } else if(seeds && seeds->is_array())
    for(auto &t : *seeds)
      if(t.is_string()) src.push_back(t.get<std::string>());
  if(allow.is_array())
    for(auto &t : allow)
      if(t.is_string()) src.push_back(t.get<std::string>());
  for(auto &t : src)
    if(std::find(out.begin(), out.end(), t) == out.end() && !has(deny, t)) out.push_back(t);
  return out;
}
// the news store's items of the last `days` days naming the symbol, newest first (news_db.news_for). An item first
// seen (fetched) after `now` is left out: a gather run again for a past time (a replay from the archive) sees only
// what had arrived by then. Live, the store holds nothing fetched after now, so the live answer is unchanged.
struct NewsIndex {
  std::map<std::string, std::vector<OJ>> by_symbol;
  void load(const std::string &prod_data, Ts now, int days) {
    news::Store store(prod_data);
    std::vector<news::Item> all;
    for(int d = days + 1; d >= 0; d--) {
      Ts t = now - static_cast<Ts>(d) * 86400;
      for(auto &i : store.day_items(cal::et_iso(t).substr(0, 10))) all.push_back(i);
    }
    Ts start = static_cast<Ts>(std::floor(static_cast<double>(now) - days * 86400.0));
    std::set<std::string> seen;
    for(auto &i : all) {
      if(i.time < start || !news_seen_by(i.fetched, now) || !seen.insert(i.id + "|" + std::to_string(i.time)).second) continue;
      OJ o = OJ::object();
      o["ts"] = i.time;
      o["title"] = i.title;
      o["tags"] = i.tags;
      o["apis"] = i.apis;
      o["rating"] = i.rating;
      if(i.subjects.is_array()) o["subjects"] = i.subjects;
      // A257: osa_prod's store writes "subjects": [] on every item (the old OSA's subject tagging is not ported), which
      // about_symbol read as "a mention only" of every symbol: news_symbols 0 in every live gather from 12/21 on
      // (Score_Catalyst, DT_Catalyst and Latest_News empty for every candidate). An item with no subjects gets them
      // from its symbols and title (news::about_by_text).
      if(i.subjects.is_array() && i.subjects.empty()) {
        OJ subj = OJ::array();
        for(auto &s : i.symbols)
          if(news::about_by_text(i.symbols, i.title, s)) subj.push_back(s);
        o["subjects"] = subj;
      }
      std::set<std::string> syms(i.symbols.begin(), i.symbols.end());
      for(auto &s : syms) by_symbol[upper(s)].push_back(o);
    }
    for(auto &kv : by_symbol)
      std::stable_sort(kv.second.begin(), kv.second.end(), [](const OJ &a, const OJ &b) { return a["ts"].get<Ts>() > b["ts"].get<Ts>(); });
  }
};
// news_source.about: 1 about the symbol, 0 a mention only, -1 no subjects
int about_symbol(const OJ &item, const std::string &sym) {
  if(!item.contains("subjects") || !item["subjects"].is_array()) return -1;
  std::string u = upper(sym);
  for(auto &x : item["subjects"])
    if(upper(x.is_string() ? x.get<std::string>() : x.dump()) == u) return 1;
  return 0;
}
// a symbol's items about it (or with no subjects: none), the mentions counted in ctx (the gather's loop and news_about)
std::vector<OJ> about_items(const NewsIndex &news, const std::string &sym, int &ctx, int &about, int &none) {
  std::vector<OJ> items;
  auto it = news.by_symbol.find(upper(sym));
  if(it == news.by_symbol.end()) return items;
  for(auto &i : it->second) {
    int a = about_symbol(i, sym);
    if(a == 0) {
      ctx++;
      continue;
    }
    (a == 1 ? about : none)++;
    items.push_back(i);
  }
  return items;
}
bool is_halt_notice(const std::string &title, const std::string &apis) {
  static const std::regex re(
      "trading (?:halt|pause)|\\b(?:trading|shares|stock) (?:was |were |is |are )?halted\\b|circuit[- ]breaker|"
      "volatility (?:pause|halt)|\\bLULD\\b|\\bLUDP\\b|"
      "\\bresum(?:e|es|ed|ing)\\b[^.;]{0,20}\\btrad(?:e|es|ed|ing)\\b|resumption of trading",
      std::regex::ECMAScript | std::regex::icase);
  std::stringstream ss(apis);
  std::string a;
  while(std::getline(ss, a, ','))
    if(pystrip(a) == "nasdaq_halts") return true;
  return std::regex_search(title, re);
}
// read_hot: the hot list's entries fresh at now (max_age_min < 0: all)
std::vector<OJ> read_hot(const std::string &file, double max_age_min, Ts now) {
  OJ doc;
  std::vector<OJ> out;
  if(!read_oj(file, doc) || !doc.is_object() || !doc.contains("items") || !doc["items"].is_array()) return out;
  for(auto &e : doc["items"]) {
    std::string pub = sval(e, "published"), fa = sval(e, "fresh_at"), fresh = std::max(pub, fa);
    if(max_age_min >= 0) {
      Ts ts;
      if(!cal::parse_time(fresh, ts)) continue;   // "...Z" (UTC), as the hot list writes its times
      double age = static_cast<double>(now - ts);
      if(age > max_age_min * 60 || (age < 0 && fa == fresh)) continue;
    }
    out.push_back(e);
  }
  return out;
}
}  // namespace

OJ news_about(const std::string &prod_data, Ts now, const std::vector<std::string> &symbols, int news_days) {
  NewsIndex news;
  news.load(prod_data, now, 7);
  int about = 0, context = 0, none = 0, news_symbols = 0;
  OJ per = OJ::object();
  long long now_ns = static_cast<long long>(now) * 1000000000LL;
  for(auto &sym : symbols) {
    int ctx = 0;
    std::vector<OJ> items = about_items(news, sym, ctx, about, none);
    context += ctx;
    if(!items.empty()) news_symbols++;
    OJ nf = news_fields(items, now_ns, news_days, false);
    nf["news_context_count"] = ctx;
    per[sym] = nf;
  }
  return OJ{{"news_symbols", news_symbols}, {"about", about}, {"context", context}, {"no_subjects", none}, {"symbols", per}};
}

std::string Roots::first(const std::string &rel) const {
  for(auto *r : {&out_root, &osa_data})
    if(!r->empty() && exists(*r + "/" + rel)) return *r + "/" + rel;
  return "";
}

RunClock run_clock(Ts now) {
  RunClock c;
  c.now = now;
  c.now_iso = cal::et_iso(now);
  std::string d = c.now_iso;
  c.stamp = d.substr(0, 4) + d.substr(5, 2) + d.substr(8, 2) + "_" + d.substr(11, 2) + d.substr(14, 2) + d.substr(17, 2);
  c.phase = sip::session_phase(c.now_iso);
  return c;
}

OJ effective_record(const std::string &path, Ts now) {
  OJ rec = OJ::object();
  rec["file"] = path;
  rec["generated"] = "";
  rec["age_hours"] = nullptr;
  rec["selected"] = OJ::array();
  rec["error"] = "";
  std::string text;
  if(path.empty() || !read_text(path, text)) {
    rec["error"] = exists(path) ? "unreadable: cannot read " + path : std::string("missing");
    return rec;
  }
  OJ doc = OJ::parse(text, nullptr, false);
  if(doc.is_discarded()) {
    rec["error"] = "unreadable: not JSON";
    return rec;
  }
  if(!doc.is_object() || !doc.contains("selected") || !doc["selected"].is_array()) {
    rec["error"] = "bad file";
    return rec;
  }
  double ep = 0;
  bool ok = false;
  if(doc.contains("generated_epoch")) {
    const OJ &g = doc["generated_epoch"];
    if(g.is_number()) {
      ep = g.get<double>();
      ok = std::isfinite(ep);
    } else if(g.is_string()) {
      char *end = nullptr;
      std::string s = pystrip(g.get<std::string>());
      ep = std::strtod(s.c_str(), &end);
      ok = !s.empty() && !*end && std::isfinite(ep);
    }
  }
  if(!ok) {
    rec["error"] = "bad file";
    return rec;
  }
  OJ sel = OJ::array();
  for(auto &t : doc["selected"])
    if(t.is_string() && !pystrip(t.get<std::string>()).empty()) sel.push_back(upper(pystrip(t.get<std::string>())));
  rec["selected"] = sel;
  rec["generated"] = doc.contains("generated") ? (doc["generated"].is_string() ? doc["generated"].get<std::string>() : doc["generated"].dump()) : "";
  rec["age_hours"] = std::nearbyint((static_cast<double>(now) - ep) / 3600.0 * 1000.0) / 1000.0;   // round(x, 3)
  return rec;
}

std::vector<std::string> run_tickers(const OJ &st) {
  std::vector<std::string> out;
  auto add = [&](const std::vector<std::string> &v) {
    for(auto &t : v)
      if(std::find(out.begin(), out.end(), t) == out.end()) out.push_back(t);
  };
  const OJ &sip = sip_params(st);
  static const OJ empty = OJ::array();
  auto list = [&](const char *k) -> const OJ & { return sip.contains(k) ? sip[k] : empty; };
  OJ etf = st.contains("etf_effective") ? st["etf_effective"] : OJ::object();
  if(!sip.contains("etf_add_to_run") || !sip["etf_add_to_run"].is_boolean() || sip["etf_add_to_run"].get<bool>())
    add(fresh_list(etf, nval(sip, "etf_max_age_hours", 30), list("etf_allowlist"), list("etf_denylist"), nullptr));
  OJ prem = st.contains("premium_effective") ? st["premium_effective"] : OJ::object();
  double spots = nval(sip, "premium_spots", 3.0), reserved = nval(sip, "premium_spots_reserved", 0.0);
  bool add_prem = !sip.contains("premium_add_to_run") || !sip["premium_add_to_run"].is_boolean() || sip["premium_add_to_run"].get<bool>();
  if(add_prem && (spots > 0 || reserved > 0))
    add(fresh_list(prem, nval(sip, "premium_max_age_hours", 30), list("premium_allowlist"), list("premium_denylist"), nullptr));
  return out;
}

namespace {
const char *kAfterHoursColumns = "1,2,3,4,5,6,61,63,64,65,66,67,71,72,141";
}  // namespace

screens::Exporter finviz_exporter(news::Fetcher &f, ExportTally &tally, ExportRetry retry) {
  return [&f, &tally, retry](const std::string &table, const std::string &, const std::string &filters, const std::string &sort,
                             screens::RawTable &t, std::string &why) {
    news::Request r = sources::export_request(sources::view_code(table), filters, table == "afterhours" ? kAfterHoursColumns : "", sort);
    auto now = retry.clock ? retry.clock : [] { return static_cast<double>(std::time(nullptr)); };
    double wait = retry.wait_sec;
    for(int attempt = 0;; attempt++) {
      news::Response resp = f.get(r);
      if(resp.rate_limited) {   // the gate held it back or gave up after its own retries: no second retry here
        tally.rate_limited++;
        tally.last_limited = resp.error;
        why = resp.error;
        return false;
      }
      if(resp.status == 429) {   // a 429 the gate passed on (no gate entry): not retried here either
        why = "HTTP 429";
        return false;
      }
      if(resp.status == 200) return screens::raw_from_text(resp.body, t, why);   // an answer (an empty export is not retried)
      why = resp.status ? "HTTP " + std::to_string(resp.status) : (resp.error.empty() ? "no answer" : resp.error);
      if(attempt >= retry.retries) return false;
      if(retry.deadline > 0 && now() + wait > retry.deadline) {
        why += " (no retry: the " + std::to_string(static_cast<int>(wait)) + " s wait would pass the job's deadline)";
        return false;
      }
      if(retry.sleep) retry.sleep(wait);
      else std::this_thread::sleep_for(std::chrono::milliseconds(static_cast<long>(wait * 1000)));
      wait *= 2;
      tally.retried++;
    }
  };
}

bool screens_usable(const Screens &s) { return s.failed == 0 || (s.failed < s.asked && !s.universe.rows.empty()); }

std::string exports_error(const Screens &s, const ExportTally &tally) {
  std::string e = std::to_string(s.failed) + " of " + std::to_string(s.asked) + " exports failed";
  if(tally.rate_limited) e += " (" + std::to_string(tally.rate_limited) + " rate limited: " + tally.last_limited + ")";
  return e;
}

Screens compose_screens(const screens::Settings &S, const std::string &phase, const screens::Exporter *ex,
                        const std::vector<OJ> *yahoo_quotes, const std::string &table_dir, const std::string &out_root, Ts now,
                        const OJ &scan) {
  using namespace screens;
  Screens r;
  std::string ph = phase.empty() ? "regular" : phase;
  DFrame shared_mv, shared_g;
  bool shared = ex && ph != "post" && !S.flag("separate_finviz_exports", false) &&
                movers_and_gainers(S, *ex, r.log, shared_mv, shared_g, r.failed, r.asked);
  // universe.build_universe: the Finviz tables (+ the movers screen's new tickers), else the screener chain's file
  r.universe.cols = {"Ticker", "Pre_Score"};
  std::string source = S.text("source", "auto");
  if(source != "none") {
    DFrame fr;
    bool got = false;
    try {
      fr = finviz_universe(S, table_dir, now, r.log);
      DFrame mv = shared ? shared_mv : ex ? finviz_movers(S, *ex, r.log, r.failed, r.asked) : DFrame();
      if(!mv.rows.empty()) {
        std::set<std::string> have;
        for(auto &x : fr.rows) have.insert(cstr(x, "Ticker"));
        for(auto &c : mv.cols) fr.add_col(c);
        size_t before = have.size();
        for(auto &x : mv.rows)
          if(have.insert(cstr(x, "Ticker")).second) fr.rows.push_back(x);
        r.log.push_back("movers screen added " + std::to_string(have.size() - before) + " new ticker(s) to the Finviz universe");
      }
      r.log.push_back("Finviz list: " + std::to_string(fr.rows.size()) + " stocks");
      got = true;
    } catch(const std::exception &e) {
      r.log.push_back(std::string("WARNING ") + e.what() + ", trying the screener chain's universe");
      try {
        fr = chain_universe(out_root, S.num("finviz_max_age", 4) > 4 ? S.num("finviz_max_age", 4) : 4, now, r.log);
        got = true;
      } catch(const std::exception &e2) {
        r.log.push_back(std::string("ERROR ") + e2.what());
      }
    }
    if(got) r.universe = prescreen(fr, S);
  }
  // the gainers: the shared export, the after-hours export or the gainers screen; Yahoo's day_gainers when Finviz
  // does not answer
  if(ex) r.gainers = shared ? shared_g : ph == "post" ? afterhours_gainers(S, *ex, r.log, r.failed, r.asked) : finviz_gainers(S, *ex, r.log, r.failed, r.asked);
  else if(yahoo_quotes) {
    r.gainers = yahoo_gainers(*yahoo_quotes, S);
    r.log.push_back("Yahoo day_gainers (the backup): " + std::to_string(r.gainers.rows.size()) + " gainers");
  }
  r.finviz = ex && r.failed == 0;
  if(S.flag("alpaca_gainers", false) && scan.is_object()) {
    DFrame al = alpaca_rows(scan, S);
    r.gainers = merge_alpaca(r.gainers, al);
    r.log.push_back("alpaca gainers: " + std::to_string(al.rows.size()) + " rows from the gainers scan");
  }
  return r;
}

// ---- the pieces ----
std::string bar_line(const RawBar &b, const std::string &sym, const std::string &period, const std::string &interval, bool minute,
                     bool yahoo) {
  OJ l = OJ::object();
  l["k"] = minute ? "m" : "d";
  l["s"] = sym;
  if(minute) l["ts"] = static_cast<long long>(b.t);
  else l["d"] = day_iso(b.day);
  auto f = [](double v) { return std::isnan(v) ? OJ(nullptr) : OJ(v); };
  l["o"] = f(b.o);
  l["h"] = f(b.h);
  l["l"] = f(b.l);
  l["c"] = f(b.c);
  // osa_fetch's lines: int(x['v']) as a float; Yahoo's backup lines: the volume as given
  l["v"] = std::isnan(b.v) ? OJ(nullptr) : yahoo ? OJ(b.v) : OJ(static_cast<double>(static_cast<long long>(b.v)));
  l["f"] = 1;
  l["p"] = period;
  l["i"] = interval;
  return sip::py_dumps(l);
}

bool earnings_epoch(const std::string &text_in, long long &out) {
  std::string t = pystrip(text_in);
  if(t.empty() || t == "-" || t == "nan") return false;
  static const std::regex full(R"(^(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{1,2}):(\d{1,2})\s+([AaPp][Mm])$)");
  static const std::regex date(R"(^(\d{1,2})/(\d{1,2})/(\d{4})$)");
  std::smatch m;
  int mo, d, y, h = 0, mi = 0, s = 0;
  if(std::regex_match(t, m, full)) {
    mo = std::stoi(m[1]);
    d = std::stoi(m[2]);
    y = std::stoi(m[3]);
    int h12 = std::stoi(m[4]);
    mi = std::stoi(m[5]);
    s = std::stoi(m[6]);
    if(h12 < 1 || h12 > 12 || mi > 59 || s > 61) return false;
    bool pm = m[7].str()[0] == 'P' || m[7].str()[0] == 'p';
    h = h12 % 12 + (pm ? 12 : 0);
  } else if(std::regex_match(t, m, date)) {
    mo = std::stoi(m[1]);
    d = std::stoi(m[2]);
    y = std::stoi(m[3]);
  } else return false;
  if(mo < 1 || mo > 12 || d < 1 || d > 31) return false;
  cal::Date dt{y, mo, d};
  out = static_cast<long long>(cal::from_et(dt, h * 60 + mi, s));
  return true;
}

OJ info_row(const std::map<std::string, std::string> &row) {
  auto get = [&](const char *k) -> std::string {
    auto it = row.find(k);
    return it == row.end() ? "" : it->second;
  };
  OJ out = OJ::object();
  std::string company = pystrip(get("Company"));
  if(!company.empty()) {
    out["longName"] = company;
    out["shortName"] = company;
  }
  for(auto kc : std::vector<std::pair<const char *, const char *>>{{"sector", "Sector"}, {"industry", "Industry"}}) {
    std::string v = pystrip(get(kc.second));
    if(!v.empty()) out[kc.first] = v;
  }
  for(auto kc : std::vector<std::pair<const char *, const char *>>{
           {"marketCap", "Market Cap"}, {"floatShares", "Shares Float"}, {"shortPercentOfFloat", "Short Float"}, {"shortRatio", "Short Ratio"}}) {
    auto it = row.find(kc.second);
    if(it == row.end() || it->second.empty()) continue;
    double v = screens::parse_number(it->second);
    if(!std::isnan(v)) out[kc.first] = v;
  }
  long long e;
  if(earnings_epoch(get("Earnings Date"), e)) out["earningsTimestamp"] = e;
  if(!out.empty()) out["profileSource"] = "finviz";
  return out;
}

std::map<std::string, OJ> load_profile(const std::string &file, std::string &why) {
  std::map<std::string, OJ> info;
  std::string text;
  if(!read_text(file, text)) {
    why = "cannot read " + file;
    return info;
  }
  if(text.size() >= 3 && static_cast<unsigned char>(text[0]) == 0xef && static_cast<unsigned char>(text[1]) == 0xbb &&
     static_cast<unsigned char>(text[2]) == 0xbf)
    text.erase(0, 3);
  auto rows = screens::csv_rows(text);
  if(rows.empty()) {
    why = "empty table";
    return info;
  }
  const auto &head = rows[0];
  long tick = -1;
  for(size_t i = 0; i < head.size(); i++)
    if(head[i] == "Ticker") tick = static_cast<long>(i);
  if(tick < 0) {
    why = "no Ticker column";
    return info;
  }
  for(size_t r = 1; r < rows.size(); r++) {
    const auto &rec = rows[r];
    std::string sym = upper(pystrip(static_cast<size_t>(tick) < rec.size() ? rec[static_cast<size_t>(tick)] : ""));
    if(sym.empty() || info.count(sym)) continue;   // the first row of a ticker wins
    std::map<std::string, std::string> row;
    for(size_t i = 0; i < head.size(); i++)
      if(!row.count(head[i])) row[head[i]] = i < rec.size() ? rec[i] : "";
    info[sym] = info_row(row);
  }
  return info;
}

std::string tag_headline(const std::string &title) {
  static const std::vector<std::pair<std::string, std::regex>> tags = [] {
    auto r = [](const char *p) { return std::regex(p, std::regex::ECMAScript | std::regex::icase); };
    return std::vector<std::pair<std::string, std::regex>>{
        {"Earnings", r("earnings|quarter|q[1-4]\\b|revenue|eps|results|profit")},
        {"Guidance", r("guidance|outlook|forecast|raises|lowers|cuts")},
        {"Analyst", r("upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating")},
        {"M&A", r("acqui|merger|buyout|takeover|deal to buy|to be bought")},
        {"Regulatory", r("fda|sec\\b|approval|antitrust|regulator|probe|investigation|ftc|doj")},
        {"Legal", r("lawsuit|sues|settle|court|verdict")},
        {"Capital", r("offering|buyback|repurchase|dividend|split|debt|notes due")},
        {"Product", r("launch|unveil|release|partnership|contract|order")},
        {"Management", r("\\bceo\\b|\\bcfo\\b|resign|appoint|steps down|executive")},
        {"Short squeeze", r("short squeeze|short sellers?|short interest|squeez")}};
  }();
  std::string out;
  for(auto &t : tags)
    if(std::regex_search(title, t.second)) out += (out.empty() ? "" : ", ") + t.first;
  return out.empty() ? "General" : out;
}

bool news_seen_by(Ts fetched, Ts now) { return fetched <= 0 || fetched <= now; }

std::vector<std::string> prune_driver_runs(const std::string &driver_dir, size_t keep, const std::string &archive_root) {
  std::vector<std::string> runs, gone;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(driver_dir, ec))
    if(e.is_directory(ec) && e.path().filename().string().size() == 15) runs.push_back(e.path().string());
  std::sort(runs.begin(), runs.end());
  bool archive_on = !archive_root.empty() && fs::is_directory(archive_root + "/replay", ec);
  for(size_t i = 0; i + keep < runs.size(); i++) {
    if(archive_on && !fs::exists(runs[i] + "/.archived", ec)) continue;   // not copied into the replay archive yet
    fs::remove_all(runs[i], ec);
    if(!ec) gone.push_back(runs[i]);
  }
  return gone;
}

std::string replay_archive_root() {
  if(const char *a = std::getenv("OSA_ARCHIVE")) return a;
  const char *h = std::getenv("HOME");
  return h && *h ? std::string(h) + "/osa_data_archive" : std::string();
}

OJ news_fields(const std::vector<OJ> &items, long long now_ns, int news_days, bool naive) {
  struct Row {
    long long t, k;
    std::string tags, detail, apis, rating;
  };
  static const std::map<std::string, int> scores = {{"explode", 3}, {"up_lot", 2}, {"up_little", 1}, {"down_little", -1}, {"down_lot", -2}, {"dumped", -3}};
  std::vector<Row> rows;
  long long now_s = static_cast<long long>(std::floor(static_cast<double>(now_ns) / 1e9));
  for(auto &i : items) {
    if(!i.contains("ts") || !i["ts"].is_number()) continue;
    long long t = i["ts"].get<long long>();
    std::string title = pystrip(sval(i, "title"));
    if(title.empty()) continue;
    long long now_w = now_ns, t_w = t * 1000000000LL;
    if(naive) {
      now_w += static_cast<long long>(cal::et_offset(now_s)) * 1000000000LL;
      t_w += static_cast<long long>(cal::et_offset(t)) * 1000000000LL;
    }
    long long diff = now_w - t_w, day = 86400000000000LL;
    long long dd = diff >= 0 ? diff / day : -((-diff + day - 1) / day);
    if(dd > news_days) continue;
    Row r;
    r.t = t;
    r.k = naive ? t + cal::et_offset(t) : t;
    std::vector<std::string> tg;
    if(i.contains("tags") && i["tags"].is_array())
      for(auto &x : i["tags"]) tg.push_back(x.is_string() ? x.get<std::string>() : x.dump());
    if(!tg.empty())
      for(size_t k = 0; k < tg.size(); k++) r.tags += (k ? ", " : "") + tg[k];
    else r.tags = tag_headline(title);
    r.detail = title;
    if(i.contains("apis") && i["apis"].is_array()) {
      size_t k = 0;
      for(auto &x : i["apis"]) r.apis += (k++ ? ", " : "") + (x.is_string() ? x.get<std::string>() : x.dump());
    }
    r.rating = sval(i, "rating");
    rows.push_back(r);
  }
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.k < b.k; });
  OJ out = OJ::object();
  if(rows.empty()) {
    out["news_count"] = 0;
    out["tagged_news_count"] = 0;
    out["latest_news"] = "";
    out["news_tags"] = "";
    out["news_newest_ns"] = nullptr;
    out["news_naive"] = false;
    out["news_sources"] = "";
    out["news_rating"] = "";
    out["tie"] = false;
    return out;
  }
  bool tie = false;
  int tagged = 0;
  std::set<std::string> tagset, apiset;
  for(auto &r : rows) {
    if(r.tags != "General") tagged++;
    std::stringstream ss(r.tags);
    std::string t;
    while(std::getline(ss, t, ',')) tagset.insert(pystrip(t));
    if(!r.tags.empty() && r.tags.back() == ',') tagset.insert("");
    std::stringstream sa(r.apis);
    std::string a;
    while(std::getline(sa, a, ',')) {
      a = pystrip(a);
      if(!a.empty()) apiset.insert(a);
    }
  }
  out["news_count"] = static_cast<int>(rows.size());
  out["tagged_news_count"] = tagged;
  out["latest_news"] = rows.back().detail;
  for(auto &r : rows)
    if(r.k == rows.back().k && r.detail != rows.back().detail) tie = true;
  std::string tags;
  for(auto &t : tagset) tags += (tags.empty() ? "" : ", ") + t;
  out["news_tags"] = tags;
  long long tmax = rows.back().t;
  out["news_newest_ns"] = naive ? (tmax + cal::et_offset(tmax)) * 1000000000LL : tmax * 1000000000LL;
  out["news_naive"] = naive;
  std::string src;
  for(auto &a : apiset) src += (src.empty() ? "" : ", ") + a;
  out["news_sources"] = src;
  std::string best;
  int besta = -1;
  long long bestt = 0;
  for(auto &r : rows) {
    auto it = scores.find(r.rating);
    if(it == scores.end()) continue;
    if(it->second > 0 && is_halt_notice(r.detail, r.apis)) continue;
    int a = std::abs(it->second);
    if(a > besta) {
      besta = a;
      best = r.rating;
      bestt = r.k;
    } else if(a == besta && r.k == bestt && r.rating != best) tie = true;
  }
  out["news_rating"] = best;
  out["tie"] = tie;
  return out;
}

// ---- the gather ----
Result gather(const Options &o, const BarsFn &bars) {
  Result g;
  OJ &sum = g.summary;
  g.inputs = o.dir + "/inputs";
  std::error_code ec;
  fs::create_directories(g.inputs, ec);
  if(ec) {
    g.error = "cannot create " + g.inputs + ": " + ec.message();
    return g;
  }
  const OJ &st = o.settings;
  auto sflag = [&](const char *k, bool d) { return st.contains(k) && st[k].is_boolean() ? st[k].get<bool>() : d; };
  const RunClock &c = o.clock;
  long long now_ns = static_cast<long long>(c.now) * 1000000000LL;

  OJ settings = st;
  settings.erase("finviz_auth");
  OJ meta = OJ::object();
  meta["stamp"] = c.stamp;
  meta["now"] = c.now_iso;
  meta["now_ns"] = now_ns;
  meta["now_wall_ns"] = now_ns + static_cast<long long>(cal::et_offset(c.now)) * 1000000000LL;
  meta["phase"] = c.phase;
  meta["tickers"] = o.tickers;
  meta["settings"] = settings;
  if(settings.contains("market_regime") && settings["market_regime"].is_object() && !settings["market_regime"].empty())
    meta["market_regime"] = settings["market_regime"];
  else if(!o.regime_file.empty()) {   // A445: the old OSA's record had it, osa_prod's was always empty, so the page showed no badge
    std::string text;
    OJ rg;
    if(read_text(o.regime_file, text)) rg = OJ::parse(text, nullptr, false);
    if(rg.is_object() && rg.value("schema", "") == "regime/1")
      meta["market_regime"] = OJ{{"state", rg.value("regime", "")}, {"drawdown_pct", rg.value("drawdown_pct", 0.0)}, {"last_date", rg.value("asof", "")}};
  }

  std::string err;
  if(!write(g.inputs + "/universe.csv", o.universe_csv, err) || !write(g.inputs + "/universe_dtypes.json", o.universe_dtypes, err) ||
     !write(g.inputs + "/gainers.csv", o.gainers_csv, err) || !write(g.inputs + "/gainers_dtypes.json", o.gainers_dtypes, err)) {
    g.error = err;
    return g;
  }

  // the news hot list and the hot picks
  OJ hot = OJ::array();
  std::string hot_file = o.hot_file.empty() ? o.roots.first("news/hot/hot_list.json") : o.hot_file;
  if(sflag("news_hot", true) && !hot_file.empty()) {
    if(!o.hot_file.empty() && hot_file.size() > 5 && hot_file.substr(hot_file.size() - 5) == ".json") {
      OJ h;
      if(read_oj(hot_file, h) && h.is_array()) hot = h;   // a recorded entries list
      else
        for(auto &e : read_hot(hot_file, nval(st, "news_hot_max_age_min", 240), c.now)) hot.push_back(e);
    } else
      for(auto &e : read_hot(hot_file, nval(st, "news_hot_max_age_min", 240), c.now)) hot.push_back(e);
  }
  sum["hot"] = hot.size();
  sum["hot_from"] = hot_file;
  OJ picks = OJ::array();
  {
    std::string pf = o.picks_file.empty() ? o.roots.first("picks/active.json") : o.picks_file;
    OJ doc;
    if(read_oj(pf, doc)) {
      if(doc.is_array()) picks = doc;   // recorded entries
      else if(doc.is_object() && doc.contains("picks") && doc["picks"].is_array()) {
        std::vector<OJ> act;
        for(auto &p : doc["picks"])
          if(p.is_object() && sval(p, "expires_at") > c.now_iso) act.push_back(p);
        std::stable_sort(act.begin(), act.end(), sip::pick_before);
        for(auto &p : act) picks.push_back(p);
      }
    }
  }
  sum["picks"] = picks.size();

  // select
  sip::RunInputs in;
  in.meta = meta;
  in.settings = meta["settings"];
  in.now = c.now_iso;
  in.stamp = c.stamp;
  in.phase = c.phase;
  if(!sip::read_csv(g.inputs + "/universe.csv", in.universe, err) || !sip::read_csv(g.inputs + "/gainers.csv", in.gainers, err)) {
    g.error = err;
    return g;
  }
  in.news_hot = hot;
  in.picks = picks;
  sip::Selection sel = sip::select(in);
  // the hourly volume picks' stocks (a core with sel_universe hourly_volume lists from them): their bars with the rest;
  // no other core's list changes (its selection is made again from the tables in the run)
  int hv_added = 0;
  if(o.hv_picks.is_object() && o.hv_picks.contains("picks") && o.hv_picks["picks"].is_array()) {
    std::set<std::string> have(sel.symbols.begin(), sel.symbols.end());
    for(auto &p : o.hv_picks["picks"]) {
      std::string t = sval(p, "symbol", "");
      if(t.empty() || have.count(t)) continue;
      have.insert(t);
      sel.symbols.push_back(t);
      hv_added++;
    }
    if(!write(g.inputs + "/hv_picks.json", o.hv_picks.dump() + "\n", err)) {
      g.error = err;
      return g;
    }
    sum["hv_picks"] = OJ{{"at", sval(o.hv_picks, "at", "")}, {"picks", o.hv_picks["picks"].size()}, {"added", hv_added}};
  }
  sum["symbols"] = sel.symbols.size();

  // the daily bars: the quotes chain (alpaca_sip, then Yahoo for the ones it lacks), osa_fetch's lines first
  std::string history = sval(st, "history", "1y");
  BarsQuery q;
  q.symbols = sel.symbols;
  q.timeframe = "1Day";
  q.frame = Frame::Daily;
  q.now = c.now;
  long first = period_first_day(history, c.now);
  q.start = first < 0 ? c.now - 366 * 86400 : cal::from_et(cal::civil_from_days(first), 0);
  BarsResult br = bars(q);
  std::string lines, ylines;
  OJ sources = OJ::object(), naive = OJ::object(), errors = OJ::object();
  std::map<std::string, long> daily;
  std::vector<std::string> ysyms;
  for(auto &s : sel.symbols) {
    auto it = br.bars.find(s);
    std::string key = s + "|" + history + "|1d";
    if(it == br.bars.end() || it->second.empty()) {
      errors[s] = OJ::object();
      errors[s][history + "|1d|0"] = "no daily bars (Alpaca SIP and Yahoo)";
      continue;
    }
    bool yahoo = !it->second.front().rec.is_object() || !it->second.front().rec.contains("vw");
    std::string &dst = yahoo ? ylines : lines;
    for(auto &b : it->second) dst += bar_line(b, s, history, "1d", false, yahoo) + "\n";
    daily[s] = static_cast<long>(it->second.size());
    if(yahoo) ysyms.push_back(s);
    else {
      sources[key] = "alpaca_sip";
      naive[key] = true;   // Alpaca daily frames are naive
    }
  }
  for(auto &s : ysyms) {   // the Yahoo backup's lines go after Alpaca's (the driver's yahoo_fill)
    sources[s + "|" + history + "|1d"] = "yahoo";
    naive[s + "|" + history + "|1d"] = false;
  }
  lines += ylines;
  sum["bar_lines"] = static_cast<long>(std::count(lines.begin(), lines.end(), '\n'));
  sum["bars_by_source"] = br.by_source;
  if(!br.error.empty()) sum["bars_error"] = br.error;

  // the profile table (profile_source finviz: the paid table the market_screener job saves)
  // A259 (H9): a table up to finviz_max_age hours old is fresh; when there is none, the newest up to finviz_stale_ok
  // hours (default 1.5) is used with a WARN (profile_status "stale"); none at all: "missing" (WARN, alerted by the
  // command). The market_fundamentals job (every 30 minutes) downloads again past 20 minutes, so a fresh one is there.
  std::string ptable = o.profile_table, pstatus = "ok";
  if(ptable.empty()) {
    std::string dir = !o.table_dir.empty() ? o.table_dir : o.roots.first("var/stock_market_data");
    double fresh_h = nval(st, "finviz_max_age", 0.5), stale_h = std::max(fresh_h, nval(st, "finviz_stale_ok", 1.5));
    ptable = dir.empty() ? "" : latest_table(dir, "profile", fresh_h, c.now);
    if(ptable.empty() && !dir.empty()) {
      ptable = latest_table(dir, "profile", stale_h, c.now);
      pstatus = ptable.empty() ? "missing" : "stale";
    } else if(ptable.empty()) pstatus = "missing";
  }
  std::string pwhy;
  std::map<std::string, OJ> prof;
  if(!ptable.empty()) prof = load_profile(ptable, pwhy);
  else pwhy = "no profile table in the last " + std::to_string(static_cast<int>(nval(st, "finviz_stale_ok", 1.5) * 60)) + " minutes";
  if(!pwhy.empty() && pstatus == "ok") pstatus = "missing";   // unreadable
  sum["profile_table"] = ptable;
  sum["profile_status"] = pstatus;
  {
    static const std::regex re("_(\\d+)\\.csv$");
    std::smatch m;
    std::string base = fs::path(ptable).filename().string();
    if(std::regex_search(base, m, re)) sum["profile_age_min"] = static_cast<long>((c.now - std::atoll(m[1].str().c_str())) / 60);
  }
  if(!pwhy.empty()) sum["profile_why"] = pwhy;

  // the news store's items
  int news_days = static_cast<int>(nval(st, "news_days", 3));
  NewsIndex news;
  news.load(o.roots.prod_data, c.now, 7);
  long min_bars = static_cast<long>(nval(st, "min_bars", 60));
  static const char *INFO_FIELDS[] = {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap", "longName", "shortName", "sector", "industry"};
  OJ inputs = OJ::object(), no_profile = OJ::array(), no_bars = OJ::array(), short_bars = OJ::array();
  int news_symbols = 0, ties = 0, about = 0, context = 0, none = 0;
  std::string all_stocks = o.roots.first("all_stocks");
  for(auto &sym : sel.symbols) {
    std::string key = sym + "|" + history + "|1d";
    if(!sources.contains(key)) {
      no_bars.push_back(sym);
      continue;
    }
    bool failed = daily[sym] < min_bars;
    if(failed) short_bars.push_back(sym);
    OJ info = OJ::object();
    if(!failed) {
      auto it = prof.find(upper(sym));
      if(it != prof.end()) info = it->second;
      bool any = false;
      for(const char *k : INFO_FIELDS)
        if(info.contains(k) && !info[k].is_null()) any = true;
      if(!any) no_profile.push_back(sym);
    }
    OJ e = OJ::object();
    for(const char *k : INFO_FIELDS)
      if(info.contains(k) && !info[k].is_null()) e[k] = info[k];
    std::vector<OJ> items;
    int ctx = 0;
    if(!failed) items = about_items(news, sym, ctx, about, none);
    context += ctx;
    bool nv = naive.contains(key) && naive[key].is_boolean() ? naive[key].get<bool>() : true;
    OJ nf = news_fields(items, now_ns, news_days, nv);
    if(!items.empty()) news_symbols++;
    if(nf.value("tie", false)) ties++;
    for(const char *k : {"news_count", "tagged_news_count", "latest_news", "news_tags", "news_newest_ns", "news_naive", "news_sources", "news_rating"})
      e[k] = nf[k];
    e["news_context_count"] = ctx;
    e["earnings_ts"] = info.contains("earningsTimestamp") && !info["earningsTimestamp"].is_null() && info["earningsTimestamp"] != 0
                           ? info["earningsTimestamp"]
                       : info.contains("earningsTimestampStart") ? info["earningsTimestampStart"]
                                                                 : OJ(nullptr);
    std::string name = sym;
    for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
    e["tam_report"] = !all_stocks.empty() && exists(all_stocks + "/" + name + "/" + name + ".html") ? "all_stocks/" + name + "/" + name + ".html" : "";
    inputs[sym] = e;
  }
  sum["entries"] = inputs.size();
  sum["no_profile"] = no_profile;
  {   // A259: the profile's coverage of the symbols with enough daily bars
    long checked = static_cast<long>(sel.symbols.size() - no_bars.size() - short_bars.size());
    long without = static_cast<long>(no_profile.size());
    sum["profile_coverage"] = OJ{{"checked", checked}, {"with", checked - without}, {"without", without},
                                 {"pct", checked > 0 ? std::round(1000.0 * static_cast<double>(checked - without) / static_cast<double>(checked)) / 10.0 : 0.0}};
  }
  sum["no_daily_bars"] = no_bars;
  sum["short_daily_bars"] = short_bars;
  sum["news_symbols"] = news_symbols;
  sum["news_ties"] = ties;
  sum["news_subjects"] = OJ{{"about", about}, {"context", context}, {"no_subjects", none}};
  sum["corrections"] = "none (osa_prod applies no regression corrections)";

  if(!write(g.inputs + "/inputs.json", sip::py_dumps(inputs) + "\n", err) || !write(g.inputs + "/meta.json", sip::py_dumps(meta, 1) + "\n", err) ||
     !write(g.inputs + "/news_hot.json", sip::py_dumps(hot) + "\n", err) || !write(g.inputs + "/picks.json", sip::py_dumps(picks) + "\n", err) ||
     !write(g.inputs + "/corrections.json", "{}\n", err) || !write(g.inputs + "/bar_sources.json", sip::py_dumps(sources) + "\n", err) ||
     !write(g.inputs + "/bar_naive.json", sip::py_dumps(naive) + "\n", err) || !write(g.inputs + "/bars.jsonl", lines, err) ||
     !write(g.inputs + "/bar_errors.json", sip::py_dumps(errors, 1) + "\n", err) || !write(g.inputs + "/needs_profile.json", "[]\n", err)) {
    g.error = err;
    return g;
  }
  sum["stamp"] = c.stamp;
  sum["phase"] = c.phase;
  g.ok = true;
  return g;
}

bool pool(const Options &o, const BarsFn &bars, Result &r) {
  sip::RunOptions ro;
  ro.inputs = r.inputs;
  ro.data_root = o.dir + "/pool";
  ro.archive = false;
  ro.now_utc = o.clock.now;
  std::vector<std::string> req;
  ro.pool_requests = &req;
  sip::RunResult pr = sip::run_plan(ro);
  if(pr.rc != 0) {
    r.error = "the pool stage failed: " + pr.error;
    return false;
  }
  // the hourly volume picks' 5 minute bars (the inputs' hv_picks.json; a core with sel_universe hourly_volume reads them)
  {
    OJ hv;
    if(read_oj(r.inputs + "/hv_picks.json", hv) && hv.is_object() && hv.contains("picks") && hv["picks"].is_array()) {
      std::set<std::string> have(req.begin(), req.end());
      for(auto &p : hv["picks"]) {
        std::string t = sval(p, "symbol", "");
        if(!t.empty() && have.insert(t).second) req.push_back(t);
      }
    }
  }
  r.pool = req;
  r.summary["pool_requested"] = req.size();
  if(req.empty()) return true;
  const OJ &st = o.settings;
  std::string period = sval(st, "intraday_period", "5d"), interval = sval(st, "intraday_interval", "5m");
  BarsQuery q;
  q.symbols = req;
  q.timeframe = "5Min";
  q.frame = Frame::Minute;
  q.lo = 240;
  q.hi = 1200;
  q.now = o.clock.now;
  long first = period_first_day(period, o.clock.now);
  q.start = first < 0 ? o.clock.now - 7 * 86400 : cal::from_et(cal::civil_from_days(first), 0);
  BarsResult br = bars(q);
  std::string lines, ylines, err;
  if(!read_text(r.inputs + "/bars.jsonl", lines)) lines.clear();
  OJ srcs;
  if(!read_oj(r.inputs + "/bar_sources.json", srcs) || !srcs.is_object()) srcs = OJ::object();
  std::vector<std::string> ysyms;
  int answered = 0;
  for(auto &s : req) {
    auto it = br.bars.find(s);
    if(it == br.bars.end() || it->second.empty()) continue;
    bool yahoo = !it->second.front().rec.is_object() || !it->second.front().rec.contains("vw");
    std::string &dst = yahoo ? ylines : lines;
    for(auto &b : it->second) dst += bar_line(b, s, period, interval, true, yahoo) + "\n";
    std::string key = s + "|" + period + "|" + interval;
    if(yahoo) ysyms.push_back(key);
    else if(!srcs.contains(key)) srcs[key] = "alpaca_sip";
    answered++;
  }
  for(auto &k : ysyms)
    if(!srcs.contains(k)) srcs[k] = "yahoo";
  lines += ylines;
  r.summary["pool_answered"] = answered;
  if(!write(r.inputs + "/bars.jsonl", lines, err) || !write(r.inputs + "/bar_sources.json", sip::py_dumps(srcs) + "\n", err)) {
    r.error = err;
    return false;
  }
  return true;
}

}  // namespace osa::market::gather
