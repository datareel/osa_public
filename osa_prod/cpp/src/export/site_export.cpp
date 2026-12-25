// SPDX-License-Identifier: GPL-3.0-or-later
#include "site_export.h"

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <filesystem>

#include "calendar.h"
#include "cash_flows.h"
#include "hold_book.h"
#include "output_root.h"
#include "repo_dir.h"
#include "settings.h"
#include "audit_chain.h"
#include <map>
#include <set>
#include "trader_page_script.h"

namespace fs = std::filesystem;

namespace osa {

// ---------------- the site config ----------------

bool load_site_config(const J &j, SiteConfig &out, std::vector<std::string> &errors) {
  errors.clear();
  if(!j.is_object()) {
    errors.push_back("the site config must be a JSON object");
    return false;
  }
  static const std::set<std::string> keys = {"description", "show_ai", "ai_core", "code_names", "private_words"};
  SiteConfig c;
  for(auto it = j.begin(); it != j.end(); ++it)
    if(!keys.count(it.key())) errors.push_back("unknown key: " + it.key());
  if(j.contains("description") && !j["description"].is_string()) errors.push_back("description must be text");
  if(j.contains("show_ai")) {
    if(j["show_ai"].is_boolean()) c.show_ai = j["show_ai"].get<bool>();
    else errors.push_back("show_ai must be true or false");
  }
  if(j.contains("ai_core")) {
    if(j["ai_core"].is_string()) c.ai_core = j["ai_core"].get<std::string>();
    else errors.push_back("ai_core must be text");
  }
  if(j.contains("code_names")) {
    if(!j["code_names"].is_object()) errors.push_back("code_names must be an object {core: code name}");
    else
      for(auto it = j["code_names"].begin(); it != j["code_names"].end(); ++it) {
        if(it.value().is_string()) c.code_names[it.key()] = it.value().get<std::string>();
        else errors.push_back("code_names." + it.key() + " must be text");
      }
  }
  if(j.contains("private_words")) {
    if(!j["private_words"].is_array()) errors.push_back("private_words must be a list of words");
    else
      for(const J &w : j["private_words"]) {
        if(w.is_string() && !w.get<std::string>().empty()) c.private_words.push_back(w.get<std::string>());
        else errors.push_back("private_words: every entry must be a word");
      }
  }
  if(!errors.empty()) return false;
  out = c;
  return true;
}

// ---------------- the name guard ----------------

static std::string lower(std::string s) {
  for(char &ch : s) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  return s;
}

const std::map<size_t, std::set<std::string>> &ai_word_hashes() {
  // the AI model and vendor names never published (the same list as the site's scrubber), as the SHA-256 of each
  // lower-case word, by length; matched anywhere in a lower-cased string (osa/export/site_export.py holds the same set)
  static const std::map<size_t, std::set<std::string>> m = {
      {4, {"3360ada3f393965cbab00e7a603b39b890543462a99bd623a236dc2e9d8e9e28",
           "6a0adb4b6acf50826838f3853ddd0930d2048e7d8cea775d11fd7ee3c08362e3",
           "add92b9cde2bdbf3daaf65a0db79e9b1a7fa428b71b4d6ce38c742eb6dca0c1c",
           "e12ce8285efc67c6d93d3a122e2589ed95089bcbb775ba5634d94e2b8385db07",
           "e408ee3d83092ec7f7418c8430df349d62d43b57195888fb7609daf4ff22b368"}},
      {5, {"09cf980b5ff304ac11b7f6d2c5c263da2a867425798ef5cc5d2ebcf55c4fcd23",
           "5a5110ebe1544b31e6d4207a419bc1deb148735f89ae984ff0a2ab809b51f1df",
           "fc5a1047f5919892fcdf8aa79ea5d6bb6531b5c176939ef0110906cb225941c1"}},
      {6, {"5d72436256ada53828b51895a94bb8489e9f1ac4fe937a8024ef1594e7045ff6",
           "7d3194f79e645c42e4396dda38be04766810ec6a00d00aced3ffc2a0a1f1a9ef",
           "c857d09db23e6822e3600bc06ad8d58f92ed62bc8efd81c753f77048662cb97d",
           "c9ad8f2cc1294afa0ef22fc2c019ff7243cdd272b2147ddca3f34c5036b05768"}},
      {7, {"60965168ce762e949600281ba6d01fee136e5b6e8257b1f216f9025ed324474c",
           "920510199770f4d65cb8aaa2cd12bdb2b8c37f5b3907c50a734a0e3409da2823"}},
      {8, {"6f7ac1823da81d2e52d1a1549ee69c85bbf8bb56d06682849e7c09da2785ce3b",
           "ea198c98bbb82c6d3163194fac6132c3f41a95e1be9235cab986980f5ba04253"}},
      {9, {"bbf9aece05291ea4b6d21476d559652ba11f99303435ec6a63629ac30f6439fa",
           "c70eca6b0f88f44d81a41311647e50fda1ac454ec04ffd442b0eb4743a993131"}},
  };
  return m;
}

static bool word_char(char ch) { return std::isalnum(static_cast<unsigned char>(ch)) || ch == '_'; }
// low holds w as a whole word ("public" is in "the public core", not in "public_names")
static bool has_word(const std::string &low, const std::string &w) {
  if(w.empty()) return false;
  for(size_t i = low.find(w); i != std::string::npos; i = low.find(w, i + 1)) {
    bool a = i == 0 || !word_char(low[i - 1]);
    bool b = i + w.size() >= low.size() || !word_char(low[i + w.size()]);
    if(a && b) return true;
  }
  return false;
}
bool has_ai_word(const std::string &low) {
  for(const auto &[n, hashes] : ai_word_hashes())
    for(size_t i = 0; i + n <= low.size(); i++)
      if(hashes.count(audit::sha256_hex(low.substr(i, n)))) return true;
  return false;
}
static bool private_hit(const std::string &low, const std::set<std::string> &names) {
  for(const std::string &n : names)
    if(has_word(low, n)) return true;
  return false;
}

std::string valid_code_name(const std::string &v, const std::set<std::string> &private_names) {
  if(v.empty() || v.size() > 24 || !std::isalnum(static_cast<unsigned char>(v[0]))) return "";
  for(char ch : v)
    if(!std::isalnum(static_cast<unsigned char>(ch)) && ch != ' ' && ch != '_' && ch != '-') return "";
  std::string low = lower(v);
  if(has_ai_word(low) || private_names.count(low)) return "";
  return v;
}

// ---------------- A220: stock data is not our traders' text ----------------

bool ticker_like(const std::string &s) {
  if(s.empty() || s.size() > 10) return false;
  for(char ch : s)
    if(!(std::isupper(static_cast<unsigned char>(ch)) || std::isdigit(static_cast<unsigned char>(ch)) || ch == '.' || ch == '-' ||
         ch == '/' || ch == '^'))
      return false;
  return true;
}

static std::string upper_s(std::string s) {
  for(char &ch : s) ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
  return s;
}
static std::string trim_s(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n");
  if(a == std::string::npos) return "";
  return s.substr(a, s.find_last_not_of(" \t\r\n") - a + 1);
}
// a company name worth matching: 3 or more characters, not "nan" (the screens' empty cell)
static void add_name(std::set<std::string> &to, const std::string &name) {
  std::string n = lower(trim_s(name));
  if(n.size() >= 3 && n != "nan" && n != "none") to.insert(n);
}

// one SEC company_tickers.json: an object of rows or an array of rows {cik_str, ticker, title}
static void read_sec_titles(const std::string &path, std::map<std::string, std::set<std::string>> &out) {
  J j;
  if(!read_json(path, j)) return;
  auto row = [&](const J &r) {
    if(!r.is_object() || !r.contains("ticker") || !r["ticker"].is_string() || !r.contains("title") || !r["title"].is_string()) return;
    std::string t = upper_s(trim_s(r["ticker"].get<std::string>()));
    if(!t.empty()) add_name(out[t], r["title"].get<std::string>());
  };
  if(j.is_object())
    for(auto it = j.begin(); it != j.end(); ++it) row(it.value());
  else if(j.is_array())
    for(const J &r : j) row(r);
}

CompanyNames load_company_names(const std::string &prod_data) {
  CompanyNames c;
  if(prod_data.empty()) return c;
  read_sec_titles((fs::path(prod_data) / "news/sec/company_tickers.json").string(), c.by_symbol);
  read_sec_titles((fs::path(prod_data) / "var/sec_edgar/company_tickers.json").string(), c.by_symbol);
  c.fund_dir = read_output_root(prod_data).root + "/var/osa_fam/fundamentals";
  return c;
}

const std::set<std::string> &CompanyNames::of(const std::string &symbol) const {
  std::string s = upper_s(symbol);
  auto hit = cache_.find(s);
  if(hit != cache_.end()) return hit->second;
  std::set<std::string> v;
  auto b = by_symbol.find(s);
  if(b != by_symbol.end()) v = b->second;
  // the FAM fundamentals entry (fam_fund.cpp cache_name: '^' -> IDX_); only a ticker names a file
  if(!fund_dir.empty() && ticker_like(s) && s.find('/') == std::string::npos) {
    std::string f = s;
    if(!f.empty() && f[0] == '^') f = "IDX_" + f.substr(1);
    J e;
    if(read_json(fund_dir + "/" + f + ".json", e) && e.is_object() && e.contains("row") && e["row"].is_object() &&
       e["row"].contains("Company") && e["row"]["Company"].is_string())
      add_name(v, e["row"]["Company"].get<std::string>());
  }
  return cache_.emplace(s, std::move(v)).first->second;
}

std::string without_company_names(const std::string &low, const std::set<std::string> &names) {
  std::string o = low;
  // the longest names first ("acme ai holdings inc." before "acme ai holdings")
  std::vector<std::string> v(names.begin(), names.end());
  std::sort(v.begin(), v.end(), [](const std::string &a, const std::string &b) { return a.size() > b.size(); });
  for(const std::string &n : v) {
    if(n.empty()) continue;
    for(size_t i = o.find(n); i != std::string::npos; i = o.find(n, i + 1)) {
      bool a = i == 0 || !word_char(o[i - 1]) || !word_char(n.front());
      bool b = i + n.size() >= o.size() || !word_char(o[i + n.size()]) || !word_char(n.back());
      if(a && b) o.replace(i, n.size(), std::string(n.size(), ' '));
    }
  }
  return o;
}

namespace {
struct Guard {
  const std::set<std::string> &names;
  const CompanyNames &companies;
  std::vector<std::string> &hits;
  void check(const std::string &s, const std::string &at, const std::set<std::string> *company = nullptr) {
    std::string low = lower(s);
    if(company) low = without_company_names(low, *company);
    if(has_ai_word(low) || private_hit(low, names)) hits.push_back(at + ": " + s);
  }
};
}  // namespace

static bool ticker_key(const std::string &k) { return k == "symbol" || k == "ticker"; }

static void scan(const J &v, const std::string &where, Guard &g);

// a stock row (.cores[i].positions[j], .cores[i].trades[j]): its ticker and company fields are the stock's own
// data; its other text is checked less the row's own company names
static void scan_row(const J &row, const std::string &where, Guard &g) {
  std::string sym;
  for(const char *k : {"symbol", "ticker"})
    if(sym.empty() && row.contains(k) && row[k].is_string() && ticker_like(row[k].get<std::string>())) sym = row[k].get<std::string>();
  static const std::set<std::string> empty;
  const std::set<std::string> &co = sym.empty() ? empty : g.companies.of(sym);
  for(auto it = row.begin(); it != row.end(); ++it) {
    const std::string &k = it.key();
    std::string at = where + "." + k;
    g.check(k, at + " (key)");
    const J &x = it.value();
    if(ticker_key(k) && x.is_string() && ticker_like(x.get<std::string>())) continue;   // a ticker, not text
    if((k == "company" || k == "company_name" || k == "name") && x.is_string()) continue;   // the stock's company
    if(x.is_string()) g.check(x.get<std::string>(), at, &co);
    else scan(x, at, g);
  }
}

static void scan(const J &v, const std::string &where, Guard &g) {
  if(v.is_string()) g.check(v.get<std::string>(), where);
  else if(v.is_array())
    for(size_t i = 0; i < v.size(); i++) scan(v[i], where + "[" + std::to_string(i) + "]", g);
  else if(v.is_object())
    for(auto it = v.begin(); it != v.end(); ++it) {
      const std::string &k = it.key();
      std::string at = where + "." + k;
      g.check(k, at + " (key)");
      const J &x = it.value();
      if(ticker_key(k) && x.is_string() && ticker_like(x.get<std::string>())) continue;   // a ticker, not text
      // the stock rows of a core: .cores[i].positions / .cores[i].trades
      bool core = where.rfind(".cores[", 0) == 0 && where.find('.', 1) == std::string::npos && where.back() == ']';
      if(core && (k == "positions" || k == "trades") && x.is_array()) {
        for(size_t i = 0; i < x.size(); i++) {
          std::string ai = at + "[" + std::to_string(i) + "]";
          if(x[i].is_object()) scan_row(x[i], ai, g);
          else scan(x[i], ai, g);
        }
        continue;
      }
      scan(x, at, g);
    }
}

std::vector<std::string> forbidden_text(const J &doc, const std::set<std::string> &private_names, const CompanyNames &companies) {
  std::vector<std::string> hits;
  Guard g{private_names, companies, hits};
  scan(doc, "", g);
  return hits;
}

// ---------------- reading a core's days ----------------

static double r2(double v) { return std::round(v * 100.0) / 100.0; }
static double r1(double v) { return std::round(v * 10.0) / 10.0; }
// a price: 4 decimals under $10, else 2 (as the old OSA's exporter)
static double rpx(double v) { return std::fabs(v) < 10 ? std::round(v * 10000.0) / 10000.0 : r2(v); }
static double money(Money m) { return r2(dollars(m)); }

struct Trip {
  std::string symbol, opened, closed, reason;
  std::vector<std::string> exits;
  Qty in_qty = 0, out_qty = 0;
  Money in_val = 0, out_val = 0, pnl = 0;
  // the entry risk: each entry fill's price less its order's risk_stop, times its shares (the trader page's R);
  // risk_known false when an entry fill has no entry order with a risk_stop below the fill price
  Money risk = 0;
  bool risk_known = true;
  // an open position
  Qty qty = 0;
  Money cost = 0;
  Px stop = 0, mark = 0;
  std::vector<Px> targets;
  bool is_short = false;  // A404: sold first (in: the sale), covered later (out)
  bool carried_out = false;   // a carry_out record of the day has it (carried into the next session)
  bool carried = false;   // A132: carried in from an earlier session (the trip was counted as an entry on its first day)
};

struct DayRead {
  std::string date;
  Money realized = 0;
  std::vector<Trip> closed, open;
  double ai_cost = 0;
  int orders = 0;                 // order records (the trader page's day table)
  std::string last_time;          // the journal's last record time
  std::vector<J> working;         // the orders still working at the end of the journal
  // A132: the positions the day carried out (journal carry_out, D47): their shares at the carry's last price less
  // their cost (the day's equity holds them, as the trader's summary.json "carried")
  Money carried_unrealized = 0;
  int carried_out = 0;
};

// via: A214, "quote_stop" / "quote_target" when the exit filled on the quote of a minute without a bar
static std::string exit_kind(const std::string &purpose, const std::string &tag, const std::string &via = "") {
  if(!via.empty()) return exit_kind(purpose, tag) + " (on the quote)";
  if(purpose == "stop") return "stop";
  if(purpose == "target") {
    if(tag.size() == 2 && tag[0] == 't' && std::isdigit(static_cast<unsigned char>(tag[1]))) return std::string("target ") + tag[1];
    return "target";
  }
  if(purpose == "flatten") return "flatten";
  return "exit";
}
static std::string exits_text(const std::vector<std::string> &v) {
  std::vector<std::string> u;
  for(const std::string &k : v)
    if(u.empty() || u.back() != k) u.push_back(k);
  std::string o;
  for(size_t i = 0; i < u.size(); i++) o += (i ? ", then " : "") + u[i];
  return o.empty() ? "exit" : o;
}

// A404: the trips still open when a day ended, by symbol: when each really opened and why. The next day's carry_in
// records have neither, so a reader of several days hands them on (from: the day before's, to: this day's)
struct Opened {
  std::string when, reason;
};
using OpenedMap = std::map<std::string, Opened>;

// the stop and the targets a carried position's plan holds (a carry_in / carry_out record's "plan")
static void plan_levels(const J &rec, Trip &t) {
  if(!rec.is_object() || !rec.contains("plan") || !rec["plan"].is_object()) return;
  const J &pl = rec["plan"];
  auto level = [&](const char *k) { return pl.contains(k) && pl[k].is_number_integer() ? pl[k].get<Px>() : Px(0); };
  if(t.stop <= 0) t.stop = level("stop");
  if(t.targets.empty())
    for(const char *k : {"t1", "t2"})
      if(level(k) > 0 && std::find(t.targets.begin(), t.targets.end(), level(k)) == t.targets.end()) t.targets.push_back(level(k));
}

static DayRead read_day(const std::string &folder, const std::string &date, bool ai, const OpenedMap *from = nullptr, OpenedMap *to = nullptr) {
  DayRead d;
  d.date = date;
  // the books by symbol and side, as the Session keeps them (longs in positions, shorts in shorts)
  auto key_of = [](const std::string &sym, bool is_short) { return sym + (is_short ? "|short" : "|long"); };
  std::map<std::string, J> carry_plan;     // a carried position's last carry record (its plan has the levels)
  struct Pos {
    Qty qty = 0;
    Money cost = 0;
  };
  std::map<std::string, Pos> pos;
  std::map<std::string, Trip> cur;
  std::map<std::uint64_t, J> orders;   // working orders
  std::map<std::uint64_t, Px> risk_stop;   // entry order id -> its risk_stop
  std::map<std::string, Px> carry_last;    // A132: a carried position's last price (carry_out's over carry_in's)
  std::set<std::string> carry_out_syms;
  for(const J &r : read_jsonl(folder + "/journal.jsonl")) {
    std::string type = r.value("type", "");
    if(r.contains("time") && r["time"].is_string()) d.last_time = r["time"].get<std::string>();
    // A132: the day starts with the positions carried in from the last session (as Session::carry_in: the shares,
    // their cost and the round trip's realized P&L so far), so a sell of them is scored against the carried cost
    if(type == "carry_in" || type == "carry_out") {
      std::string sym = r.value("symbol", "");
      Qty q = r.contains("qty") && r["qty"].is_number_integer() ? r["qty"].get<Qty>() : 0;
      Money cost = r.contains("cost") && r["cost"].is_number_integer() ? r["cost"].get<Money>() : 0;
      Px lastp = r.contains("last") && r["last"].is_number_integer() ? r["last"].get<Px>() : 0;
      if(sym.empty() || q <= 0 || cost <= 0) continue;
      const bool sh = r.value("side", "") == "short";
      std::string key = key_of(sym, sh);
      if(lastp > 0 && (type == "carry_out" || !carry_out_syms.count(key))) carry_last[key] = lastp;
      carry_plan[key] = r;
      if(type == "carry_out") {
        carry_out_syms.insert(key);
        const Money worth = lastp > 0 ? lastp * q : cost;
        d.carried_unrealized += sh ? cost - worth : worth - cost;
        d.carried_out++;
        continue;
      }
      Pos &p = pos[key];
      Trip &t = cur[key];
      if(p.qty == 0) {
        t = Trip();
        t.symbol = sym;
        t.opened = r.value("time", "");
        t.carried = true;
        t.is_short = sh;
        auto was = from ? from->find(sym) : OpenedMap::const_iterator();
        if(from && was != from->end()) t.opened = was->second.when, t.reason = was->second.reason;
        // the first entry's time, when the model's plan kept it (plan.memory.record.entered)
        const J &pl = r.contains("plan") ? r["plan"] : J();
        if(pl.is_object() && pl.contains("memory") && pl["memory"].is_object() && pl["memory"].contains("record") &&
           pl["memory"]["record"].is_object() && pl["memory"]["record"].contains("entered") && pl["memory"]["record"]["entered"].is_number_integer() &&
           pl["memory"]["record"]["entered"].get<Ts>() > 0)
          t.opened = cal::et_iso(pl["memory"]["record"]["entered"].get<Ts>());
        if(r.contains("realized") && r["realized"].is_number_integer()) t.pnl = r["realized"].get<Money>();
      }
      p.qty += q;
      p.cost += cost;
      t.in_qty += q;
      t.in_val += cost;
      Px risk = r.contains("plan") && r["plan"].is_object() && r["plan"].contains("risk") && r["plan"]["risk"].is_number_integer()
                    ? r["plan"]["risk"].get<Px>() : 0;
      if(risk > 0) t.risk += risk * q;
      else t.risk_known = false;
      continue;
    }
    if(type == "order") d.orders++;
    if(type == "order" && (r.value("side", "") == "BUY" || r.value("side", "") == "SHORT") && r.contains("risk_stop") && r["risk_stop"].is_number_integer())
      risk_stop[r.value("id", std::uint64_t(0))] = r["risk_stop"].get<Px>();
    if(type == "order") orders[r.value("id", std::uint64_t(0))] = r;
    else if(type == "cancel") orders.erase(r.value("id", std::uint64_t(0)));
    else if(type == "fill") {
      std::uint64_t id = r.value("id", std::uint64_t(0));
      if(id) orders.erase(id);
      std::string sym = r.value("symbol", "");
      Qty q = r.value("qty", Qty(0));
      Px price = r.value("price", Px(0));
      std::string when = r.value("time", "");
      std::string side = r.value("side", "");
      bool is_short = side == "SHORT" || side == "COVER";
      std::string key = key_of(sym, is_short);
      Pos &p = pos[key];
      if(side == "BUY" || side == "SHORT") {
        Trip &t = cur[key];
        if(p.qty == 0) {   // a new round trip
          t = Trip();
          t.symbol = sym;
          t.opened = when;
          t.is_short = is_short;
        }
        p.qty += q;
        p.cost += price * q;
        t.in_qty += q;
        t.in_val += price * q;
        auto rs = risk_stop.find(id);
        Px per_share = rs == risk_stop.end() || rs->second <= 0 ? 0 : is_short ? rs->second - price : price - rs->second;
        if(per_share > 0) t.risk += per_share * q;
        else t.risk_known = false;
        continue;
      }
      q = std::min(q, p.qty);
      if(q <= 0) continue;
      // the session's own arithmetic (trading/session.cpp apply_fill): the cost of the shares sold, pro rata
      Money basis = p.cost * q / p.qty;
      Money pnl = is_short ? basis - price * q : price * q - basis;
      p.qty -= q;
      p.cost -= basis;
      d.realized += pnl;
      Trip &t = cur[key];
      t.out_qty += q;
      t.out_val += price * q;
      t.pnl += pnl;
      t.exits.push_back(exit_kind(r.value("purpose", ""), r.value("tag", ""), r.value("exit_via", "")));
      if(p.qty == 0) {
        t.closed = when;
        d.closed.push_back(t);
        cur.erase(key);
        p.cost = 0;
      }
    }
  }
  // the marks (the last bar close seen) and the AI spend, from inputs.jsonl
  std::map<std::string, Px> last;
  for(const J &r : read_jsonl(folder + "/inputs.jsonl")) {
    std::string type = r.value("type", "");
    if(type == "minute" && r.contains("bars") && r["bars"].is_array()) {
      for(const J &b : r["bars"])
        if(b.is_array() && b.size() >= 6 && b[0].is_string() && b[5].is_number_integer()) last[b[0].get<std::string>()] = b[5].get<Px>();
    } else if(type == "ai" && r.contains("cost_usd") && r["cost_usd"].is_number()) {
      d.ai_cost += r["cost_usd"].get<double>();
    }
  }
  // why each trade was entered: the AI plan's reason (the latest "placed" decision before the entry)
  std::vector<J> decisions = ai ? read_jsonl(folder + "/decisions.jsonl") : std::vector<J>();
  auto reason_for = [&](Trip &t) {
    if(!t.reason.empty()) return;   // carried in with the reason of the day it was bought
    if(!ai) {
      t.reason = "SIP plan entry";
      return;
    }
    for(const J &x : decisions)
      if(x.value("symbol", "") == t.symbol && x.value("result", "") == "placed" && x.value("time", "") <= t.opened &&
         x.contains("reason") && x["reason"].is_string() && !x["reason"].get<std::string>().empty())
        t.reason = x["reason"].get<std::string>();
    if(t.reason.empty()) t.reason = "AI trade plan";
  };
  for(Trip &t : d.closed) reason_for(t);
  for(const auto &o : orders) d.working.push_back(o.second);
  for(auto &kv : cur) {
    Trip t = kv.second;
    const Pos &p = pos[kv.first];
    t.qty = p.qty;
    t.cost = p.cost;
    auto it = last.find(t.symbol);
    auto co = carry_last.find(kv.first);
    // A132: the day's carry_out price first (the book's last at the day's end), then the last bar seen, then the
    // carry_in price, then the cost
    if(co != carry_last.end() && carry_out_syms.count(kv.first)) t.mark = co->second;
    else if(it != last.end()) t.mark = it->second;
    else if(co != carry_last.end()) t.mark = co->second;
    else t.mark = p.qty ? p.cost / p.qty : 0;
    for(const auto &o : orders) {
      const J &r = o.second;
      if(r.value("symbol", "") != t.symbol || r.value("side", "") != (t.is_short ? "COVER" : "SELL")) continue;
      if(r.value("purpose", "") == "stop") t.stop = r.value("stop", Px(0));
      else if(r.value("purpose", "") == "target") t.targets.push_back(r.value("limit", Px(0)));
    }
    // A405: a carried position whose exit orders are not in the journal (the day ended: they were cancelled) keeps the
    // levels its plan carries, never a stop of 0
    auto cp = carry_plan.find(kv.first);
    if(cp != carry_plan.end()) plan_levels(cp->second, t);
    std::sort(t.targets.begin(), t.targets.end());
    if(t.is_short) std::reverse(t.targets.begin(), t.targets.end());   // the nearest first
    reason_for(t);
    t.carried_out = carry_out_syms.count(kv.first) > 0;
    if(to) (*to)[t.symbol] = Opened{t.opened, t.reason};
    d.open.push_back(t);
  }
  return d;
}

// The owner 12/15: "replay data should not be used as the data was already published". A day folder whose
// journal.jsonl or decisions.jsonl holds any record with an "origin" (Session::set_origin: "replay" from `osa replay`
// / run_day and a recorded-day manager run; any other origin too, fail closed) is not a real recorded day: its origin,
// else "" (the manager's live day writes no origin)
std::string day_origin(const std::string &folder) {
  for(const char *f : {"journal.jsonl", "decisions.jsonl"})
    for(const J &r : read_jsonl(folder + "/" + f))
      if(r.is_object() && r.contains("origin")) {
        std::string o = r["origin"].is_string() ? r["origin"].get<std::string>() : r["origin"].dump();
        return o.empty() ? std::string("unknown") : o;
      }
  return "";
}

// the published days of a core: the dated folders with a journal (to `last` when set), oldest first; a day with a
// non-live origin (day_origin) is left out with a note
static std::vector<std::string> published_days(const fs::path &dir, const std::string &last, const std::string &core,
                                               std::vector<std::string> *notes) {
  std::vector<std::string> dates;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    cal::Date dd;
    if(!e.is_directory() || n.size() != 10 || !cal::parse_date(n, dd) || (!last.empty() && n > last) ||
       !fs::exists(e.path() / "journal.jsonl"))
      continue;
    std::string o = day_origin(e.path().string());
    if(!o.empty()) {
      if(notes) notes->push_back(core + " " + n + ": " + o + " records (origin \"" + o + "\"), not a recorded day: never published (left out)");
      continue;
    }
    dates.push_back(n);
  }
  std::sort(dates.begin(), dates.end());
  return dates;
}

// ---- A425: the prompts, the presets and the settings are private (the old OSA's rule for the public file) ----
static std::vector<std::string> words_of(const std::string &s) {
  std::vector<std::string> w(1);
  for(char ch : s) {
    if(std::isalnum(static_cast<unsigned char>(ch))) w.back() += static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    else if(!w.back().empty()) w.emplace_back();
  }
  if(w.back().empty()) w.pop_back();
  return w;
}
void PrivateText::add_text(const std::string &text) {
  std::vector<std::string> w = words_of(text);
  for(size_t i = 0; i + kRun <= w.size(); i++) {
    std::string r;
    for(size_t k = 0; k < kRun; k++) r += w[i + k] + ' ';
    runs.insert(r);
  }
}
void PrivateText::add_json(const J &j) {
  if(j.is_array())
    for(const J &x : j) add_json(x);
  if(j.is_string()) add_text(j.get<std::string>());
  if(!j.is_object()) return;
  for(auto it = j.begin(); it != j.end(); ++it) {
    if(it.key().find('_') != std::string::npos) keys.insert(lower(it.key()));   // a plain word like "stop" is no secret
    add_json(it.value());
  }
}
bool PrivateText::quoted(const std::string &s) const {
  std::vector<std::string> w = words_of(s);
  for(size_t i = 0; i + kRun <= w.size(); i++) {
    std::string r;
    for(size_t k = 0; k < kRun; k++) r += w[i + k] + ' ';
    if(runs.count(r)) return true;
  }
  return false;
}
std::string PrivateText::without_keys(const std::string &s) const {
  std::string o;
  for(size_t i = 0; i < s.size();) {
    size_t e = i;
    while(e < s.size() && word_char(s[e])) e++;
    if(e == i) o += s[i++];
    else {
      std::string w = s.substr(i, e - i);
      o += keys.count(lower(w)) ? "its limit" : w;
      i = e;
    }
  }
  return o;
}
PrivateText load_private_text(const std::string &prod_data, const std::string &prompts) {
  PrivateText p;
  std::error_code ec;
  std::string text;
  for(const auto &e : fs::directory_iterator(prompts, ec))
    if(e.is_regular_file() && read_text(e.path().string(), text)) p.add_text(text);
  J j;
  for(const auto &e : fs::directory_iterator(fs::path(prod_data) / "cores", ec))
    if(e.is_directory() && read_json((e.path() / "core.json").string(), j)) p.add_json(j);
  for(const auto &e : fs::directory_iterator(fs::path(prod_data) / "etc/core_presets", ec))
    if(e.path().extension() == ".json" && read_json(e.path().string(), j)) p.add_json(j);
  return p;
}

// a trade's reason, safe for the public file: one that names an AI model or a private name is replaced; A220: the
// exact company names of the trade's own stock (company) are not read as names
static std::string public_reason(const std::string &raw, bool ai, const std::set<std::string> &names,
                                 const std::set<std::string> &company, const PrivateText &priv) {
  std::string low = without_company_names(lower(raw), company);
  if(has_ai_word(low) || private_hit(low, names) || priv.quoted(raw)) return ai ? "AI trade plan" : "Rule based entry";
  const std::string s = priv.without_keys(raw);
  std::string o;
  for(char ch : s) o += (ch == '\n' || ch == '\r' || ch == '\t') ? ' ' : ch;
  if(o.size() > 300) {
    size_t cut = 297;
    while(cut > 0 && (static_cast<unsigned char>(o[cut]) & 0xC0) == 0x80) cut--;   // not inside a UTF-8 character
    o = o.substr(0, cut) + "...";
  }
  return o;
}

struct Published {
  std::string key, label, link, description, kind, name, code;
};

// file: var/manager_status.json (the rules or the all manager) or, A210, var/manager_ai_status.json (the ai group's)
static bool manager_fresh(const std::string &prod_data, Ts now, J &status, const char *file = "var/manager_status.json") {
  if(!read_json((fs::path(prod_data) / file).string(), status) || !status.is_object()) return false;
  Ts t = 0;
  if(!status.contains("time") || !status["time"].is_string() || !cal::parse_time(status["time"].get<std::string>(), t)) return false;
  return t <= now + 60 && now - t <= 600;
}

static J core_json(const std::string &prod_data, const Published &p, const CoreConfig &cfg, Ts now, bool running,
                   const std::set<std::string> &names, const CompanyNames &companies, const PrivateText &priv, std::vector<std::string> &notes) {
  bool ai = p.kind == "ai";
  std::string today = cal::iso(cal::to_et(now).date);
  fs::path dir = fs::path(prod_data) / "cores" / p.name;
  std::vector<std::string> dates = published_days(dir, today, p.name, &notes);
  // A442: a deposit is no profit. cash_flows.json (A288) says what the account held on each day; without it the core's
  // cash of today was every past day's start, and a deposit rewrote the whole history. Everything measured (each day's
  // P&L, today's, the peak and the drawdown) is measured on the P&L, which a deposit does not move
  CashFlows flows;
  std::string flows_why;
  if(!read_cash_flows(prod_data, p.name, flows, &flows_why) && !flows_why.empty())
    notes.push_back(p.name + ": cash_flows.json not used: " + flows_why);
  auto start_on = [&](const std::string &day) { return px(starting_cash_on(flows, day, cfg.trade.virtual_cash)); };
  Money start = start_on(today), realized = 0, unrealized = 0;
  double growth = 1;         // the return with the deposits left out: each day's P&L over what the account held that day
  double ai_cost = 0;
  J days = J::array(), trades = J::array(), positions = J::array();
  std::vector<Trip> closed;
  std::vector<Money> pnl_points;   // the P&L since the start at each day's close, and now
  int entries = 0;
  Money last_carried = 0;   // A132: the last past day's carried-out positions (held until today's session takes them in)
  bool have_today = false;
  Money prev_pnl = 0;        // A406: the P&L at the last close: today's P&L, and each day's, is the change from it
  auto grow = [&](Money before, Money base) {
    if(base > 0) growth *= 1 + static_cast<double>(before) / static_cast<double>(base);
  };
  std::vector<Trip> held;    // what is held now: today's open trips, or before today's session the last day's carried ones
  OpenedMap opened;
  for(const std::string &date : dates) {
    std::string folder = (dir / date).string();
    OpenedMap next;
    DayRead d = read_day(folder, date, ai, &opened, &next);
    opened = std::move(next);
    realized += d.realized;
    ai_cost += d.ai_cost;
    for(const auto *v : {&d.closed, &d.open})   // A132: a carried trip was an entry on its first day only
      for(const Trip &t : *v) entries += !t.carried;
    for(const Trip &t : d.closed) closed.push_back(t);
    // a finished day's summary.json must agree with its journal
    J sum;
    if(read_json(folder + "/summary.json", sum) && sum.contains("realized") && sum["realized"].is_number() &&
       px(sum["realized"].get<double>()) != d.realized)
      notes.push_back(p.name + " " + date + ": summary.json realized " + sum["realized"].dump() + " differs from the journal's " +
                      J(dollars(d.realized)).dump() + " (the journal is used)");
    if(date == today) {
      have_today = true;
      held = d.open;
    } else {
      // A132: the positions a past day carried out count in its equity at the carry's last price (summary.json
      // "carried"); shares held otherwise are left out
      if(static_cast<int>(d.open.size()) > d.carried_out)
        notes.push_back(p.name + " " + date + ": shares still held in the journal of a past day (left out)");
      Money pnl = realized + d.carried_unrealized, eq = start_on(date) + pnl;
      last_carried = d.carried_unrealized;
      held.clear();
      if(d.carried_out > 0)
        for(const Trip &t : d.open)
          if(!t.is_short || t.carried_out) held.push_back(t);   // a PROD core's short is at its broker: left out, as before
      pnl_points.push_back(pnl);
      days.push_back(J{{"date", date}, {"equity", money(eq)}, {"pnl", money(pnl - prev_pnl)}, {"realized", money(d.realized)},
                       {"trades", static_cast<int>(d.closed.size())}});
      grow(pnl - prev_pnl, start_on(date) + prev_pnl);
      prev_pnl = pnl;
    }
  }
  for(const Trip &t : held) {
    Money value = t.mark * t.qty, u = t.is_short ? t.cost - value : value - t.cost;
    unrealized += u;
    J tg = J::array();
    for(Px x : t.targets) tg.push_back(rpx(dollars(x)));
    J pj{{"symbol", t.symbol}, {"side", t.is_short ? "short" : "long"}, {"qty", t.qty},
         {"entry", rpx(dollars(t.qty ? t.cost / t.qty : 0))}, {"mark", rpx(dollars(t.mark))},
         {"targets", tg}, {"unrealized", money(u)},
         {"unrealized_pct", t.cost > 0 ? r2(100.0 * static_cast<double>(u) / static_cast<double>(t.cost)) : 0.0},
         {"opened", t.opened}};
    if(t.stop > 0) pj["stop"] = rpx(dollars(t.stop));   // no stop known: no stop shown (0 reads as a price)
    positions.push_back(pj);
  }
  // closed round trips, oldest first, the last 50 (the counts are over all of them)
  std::stable_sort(closed.begin(), closed.end(), [](const Trip &a, const Trip &b) { return a.closed < b.closed; });
  // A133: the scorecard's rule (report/scorecard.cpp, the runner's summary.json): a win above $0, a loss below, a
  // $0.00 trade neither
  int wins = 0, losses = 0;
  for(const Trip &t : closed) {
    if(t.pnl > 0) wins++;
    if(t.pnl < 0) losses++;
  }
  for(size_t i = closed.size() > 50 ? closed.size() - 50 : 0; i < closed.size(); i++) {
    const Trip &t = closed[i];
    double entry = t.in_qty ? dollars(t.in_val) / static_cast<double>(t.in_qty) : 0;
    double exitp = t.out_qty ? dollars(t.out_val) / static_cast<double>(t.out_qty) : 0;
    trades.push_back(J{{"symbol", t.symbol}, {"side", t.is_short ? "short" : "long"}, {"qty", t.in_qty}, {"entry", rpx(entry)}, {"exit", rpx(exitp)},
                       {"opened", t.opened}, {"closed", t.closed}, {"pnl", money(t.pnl)},
                       {"pnl_pct", entry > 0 ? r2(100.0 * dollars(t.pnl) / (entry * static_cast<double>(t.out_qty))) : 0.0},
                       {"reason", public_reason(t.reason, ai, names, companies.of(t.symbol), priv)}, {"exit_reason", exits_text(t.exits)}});
  }
  // before today's session starts (no folder yet) the last day's carried positions are still held at the carry's price
  // (last_carried is the same sum from the carry records themselves: a difference is a journal that does not add up)
  if(!have_today && unrealized != last_carried)
    notes.push_back(p.name + ": the carried positions are worth " + J(money(unrealized)).dump() + " open, their carry records say " +
                    J(money(last_carried)).dump());
  Money pnl_now = realized + unrealized, equity = start + pnl_now;
  if(have_today) grow(pnl_now - prev_pnl, start + prev_pnl);
  // the largest drop from a peak, over the start, each day's close and now
  Money peak = 0, dd = 0;
  pnl_points.push_back(pnl_now);
  for(Money e : pnl_points) {
    peak = std::max(peak, e);
    dd = std::max(dd, peak - e);
  }
  int closes = wins + losses;
  J score{{"equity", money(equity)},
          {"pnl", money(equity - start)},
          {"realized", money(realized)},
          {"unrealized", money(unrealized)},
          {"today_pnl", money(have_today ? pnl_now - prev_pnl : 0)},
          {"win_rate", closes ? J(r1(100.0 * wins / closes)) : J(nullptr)},
          {"wins", wins},
          {"losses", losses},
          {"closes", closes},
          {"entries", entries},
          {"max_drawdown", money(dd)},
          {"fees", 0}};
  if(flows.present) score["return_pct"] = r2(100 * (growth - 1));
  if(ai) {
    score["ai_cost"] = r2(ai_cost);
    score["net_after_ai"] = r2(dollars(equity - start) - ai_cost);
  }
  J out{{"key", p.key},
        {"label", p.label},
        {"code_name", p.code},
        {"model", "SIP"},
        {"kind", p.kind},
        {"mode", run_mode_name(cfg.run_mode)},
        {"status", cfg.enabled ? "active" : "stopped"},
        {"running", running},
        {"description", p.description},
        {"currency", "USD"},
        {"starting_cash", flows.present ? money(px(flows.starting_cash)) : money(start)},
        {"started", dates.empty() ? std::string() : dates.front() + "T04:00:00"},
        {"link", p.link},
        {"score", score},
        {"days", days},
        {"positions", positions},
        {"trades", trades}};
  if(flows.present && !flows.flows.empty()) {   // the money put in since (its note is not published)
    J dep = J::array();
    for(const CashFlow &f : flows.flows)
      if(f.day <= today) dep.push_back(J{{"date", f.day}, {"amount", f.amount}});
    out["deposits"] = dep;
  }
  return out;
}

// ---------------- a TAM / FAM hold core (A208) ----------------

// the old OSA's hold_exit_reason (osa_ocacore_export.cpp) on osa_prod's close reasons (hold_model.cpp on_close / retire): the
// model's own words follow "the model ended the plan: "; "time stop ..." and "max hold ..." are time exits (the old OSA
// read "time stop" as a stop, its own close reasons never said it)
static std::string clip_text(std::string s, size_t n) {
  for(char &ch : s)
    if(ch == '\n' || ch == '\r' || ch == '\t') ch = ' ';
  size_t a = s.find_first_not_of(' ');
  if(a == std::string::npos) return "";
  s = s.substr(a, s.find_last_not_of(' ') - a + 1);
  if(s.size() <= n) return s;
  size_t cut = n - 3;
  while(cut > 0 && (static_cast<unsigned char>(s[cut]) & 0xC0) == 0x80) cut--;   // not inside a UTF-8 character
  return s.substr(0, cut) + "...";
}
std::string hold_exit_reason(const std::string &why) {
  std::string w = why;
  for(const char *pre : {"the model ended the plan: "})
    if(w.rfind(pre, 0) == 0) w = w.substr(std::string(pre).size());
  std::string l = lower(w);
  if(l.rfind("time stop", 0) == 0 || l.find("max hold") != std::string::npos || l.find("expired") != std::string::npos) return "time exit";
  if(l.find("stop") != std::string::npos) return "stop";
  if(l.find("target 2") != std::string::npos || l.find("target2") != std::string::npos) return "target 2";
  if(l.find("target 1") != std::string::npos || l.find("target1") != std::string::npos) return "target 1";
  if(l.find("target") != std::string::npos) return "target";
  if(l.find("manual") != std::string::npos) return "manual";
  return w.empty() ? "exit" : clip_text(w, 80);
}

std::string hold_core_for(const std::string &production, const std::string &model) {
  return production.empty() ? std::string() : model + "_" + production;
}

// One hold row from cores/<name>/hold/ (book.json, journal.jsonl): the old OSA's tam_rules / fam_rules row, its fields
// and wording. Empty (with a note) when the core has no good book yet.
static J hold_core_json(const std::string &prod_data, const Published &p, const std::string &model, const CoreConfig &cfg,
                        Ts now, bool running, std::vector<std::string> &notes) {
  std::string folder = (fs::path(prod_data) / "cores" / p.name / "hold").string();
  J bj;
  std::string why;
  if(!read_json(folder + "/book.json", bj, &why)) {
    notes.push_back(p.key + ": core " + p.name + " has no hold book yet (left out)");
    return J();
  }
  HoldBook book(cfg.hold);
  if(!book.from_json(bj, &why)) {
    notes.push_back(p.key + ": core " + p.name + " hold book refused: " + why + " (left out)");
    return J();
  }
  std::string o = day_origin(folder);
  if(!o.empty()) {
    notes.push_back(p.key + ": core " + p.name + " hold records with origin \"" + o + "\": never published (left out)");
    return J();
  }
  const HoldState &st = book.state();
  std::string today = cal::iso(cal::to_et(now).date);
  // the journal: each plan's fills (the first buy's and the last sell's time, the shares) and the evening equity
  struct PlanFills {
    std::string first_buy, last_sell;
    Qty bought = 0, sold = 0;
  };
  std::map<std::string, PlanFills> fills;
  std::map<std::string, J> day_points;
  std::string started;
  for(const J &r : read_jsonl(folder + "/journal.jsonl")) {
    if(!r.is_object()) continue;
    std::string type = r.value("type", ""), t = r.value("time", "");
    if(started.empty() && t.size() >= 19) started = t.substr(0, 19);
    if(type == "fill") {
      PlanFills &f = fills[r.value("plan_id", "")];
      Qty q = r.contains("qty") && r["qty"].is_number() ? r["qty"].get<Qty>() : 0;
      if(r.value("side", "") == "BUY" || r.value("side", "") == "SHORT") {
        if(f.first_buy.empty()) f.first_buy = t.substr(0, std::min<size_t>(19, t.size()));
        f.bought += q;
      } else {
        f.last_sell = t.substr(0, std::min<size_t>(19, t.size()));
        f.sold += q;
      }
    } else if(type == "equity") {
      std::string d = r.value("day", "");
      cal::Date dd;
      if(d.size() != 10 || !cal::parse_date(d, dd) || d >= today) continue;   // today: the site adds score.equity
      auto num = [&](const char *k) { return r.contains(k) && r[k].is_number() ? r2(r[k].get<double>()) : 0.0; };
      day_points[d] = J{{"date", d}, {"equity", num("equity")}, {"realized", num("realized")}, {"unrealized", num("unrealized")}};
    }
  }
  auto day_time = [](const std::string &d) { return d.size() == 10 ? d + "T00:00:00" : d; };   // the old OSA's et_iso
  Money start = px(book.settings().virtual_cash);   // the book's own cash at its start
  // the open positions: the book's shares at their last close (at cost with no close yet)
  J positions = J::array();
  Money held_cost = 0, held_value = 0;
  int open_n = 0;
  for(const auto &kv : st.positions) {
    const HoldPosition &h = kv.second;
    if(h.shares <= 0) continue;
    open_n++;
    Px mk = book.mark_of(h.plan.symbol);
    Money value = mk > 0 ? h.value_at(mk) : h.cost;
    Money un = value - h.cost;
    held_cost += h.cost;
    held_value += value;
    std::vector<Px> tg;
    for(const HoldTarget &x : h.plan.targets)
      if(x.price > 0) tg.push_back(x.price);
    std::sort(tg.begin(), tg.end());
    J tj = J::array();
    for(Px x : tg)
      if(tj.size() < 5) tj.push_back(rpx(dollars(x)));
    J pj{{"symbol", h.plan.symbol}, {"side", h.is_short() ? "short" : "long"}, {"qty", h.shares}, {"entry", rpx(dollars(h.avg()))},
         {"mark", rpx(dollars(mk > 0 ? mk : h.avg()))}, {"unrealized", money(un)},
         {"unrealized_pct", h.cost > 0 ? r2(100.0 * static_cast<double>(un) / static_cast<double>(h.cost)) : 0.0}};
    if(h.stop > 0) pj["stop"] = rpx(dollars(h.stop));
    pj["targets"] = tj;
    auto f = fills.find(kv.first);
    std::string opened = f != fills.end() && !f->second.first_buy.empty() ? f->second.first_buy
                         : !h.entered.empty()                               ? day_time(h.entered)
                                                                            : day_time(h.adopted);
    if(!opened.empty()) pj["opened"] = opened;
    positions.push_back(pj);
  }
  // the closed holds that bought shares (a plan retired before its entry has none), oldest first, the last 50
  struct Closed {
    J row;
    std::string closed;
    Money pnl = 0;
  };
  std::vector<Closed> closed;
  for(const ClosedHold &c : st.closed) {
    if(c.invested <= 0) continue;
    auto f = fills.find(c.plan_id);
    Qty in_q = c.bought > 0 ? c.bought : (f != fills.end() ? f->second.bought : 0);
    Qty out_q = f != fills.end() && f->second.sold > 0 ? f->second.sold : in_q;
    double entry = in_q > 0 ? dollars(c.invested) / static_cast<double>(in_q) : 0;
    double exitp = out_q > 0 ? dollars(c.is_short ? c.invested - c.realized : c.invested + c.realized) / static_cast<double>(out_q) : 0;
    std::string opened = f != fills.end() && !f->second.first_buy.empty() ? f->second.first_buy : day_time(c.entered.empty() ? c.adopted : c.entered);
    std::string closed_at = f != fills.end() && !f->second.last_sell.empty() ? f->second.last_sell : day_time(c.closed);
    J row{{"symbol", c.symbol}, {"side", c.is_short ? "short" : "long"}, {"qty", in_q}, {"entry", rpx(entry)}, {"exit", rpx(exitp)}, {"opened", opened},
          {"closed", closed_at}, {"pnl", money(c.realized)},
          {"pnl_pct", entry > 0 && out_q > 0 ? r2(100.0 * dollars(c.realized) / (entry * static_cast<double>(out_q))) : 0.0},
          {"exit_reason", hold_exit_reason(c.reason)}};
    closed.push_back(Closed{row, closed_at, c.realized});
  }
  std::stable_sort(closed.begin(), closed.end(), [](const Closed &a, const Closed &b) { return a.closed < b.closed; });
  int wins = 0, losses = 0;   // A133: a win above $0, a loss below, a $0.00 trade neither
  for(const Closed &c : closed) {
    if(c.pnl > 0) wins++;
    if(c.pnl < 0) losses++;
  }
  J trades = J::array();
  for(size_t i = closed.size() > 50 ? closed.size() - 50 : 0; i < closed.size(); i++) trades.push_back(closed[i].row);
  J days = J::array();
  for(auto &kv : day_points) days.push_back(kv.second);
  while(days.size() > 400) days.erase(days.begin());
  Money equity = st.cash + held_value;   // HoldBook::equity
  double eq = money(equity);
  double prev = days.empty() ? money(start) : days.back()["equity"].get<double>();
  double peak = money(start), dd = 0;
  for(const J &d : days) {
    peak = std::max(peak, d["equity"].get<double>());
    dd = std::max(dd, peak - d["equity"].get<double>());
  }
  peak = std::max(peak, eq);
  dd = std::max(dd, peak - eq);
  int closes = wins + losses;
  J score{{"equity", eq},
          {"pnl", money(equity - start)},
          {"realized", money(book.realized())},
          {"unrealized", money(held_value - held_cost)},
          {"today_pnl", r2(eq - prev)},
          {"win_rate", closes ? J(r1(100.0 * wins / closes)) : J(nullptr)},
          {"wins", wins},
          {"losses", losses},
          {"closes", closes},
          {"entries", open_n + static_cast<int>(closed.size())},
          {"max_drawdown", r2(dd)},
          {"fees", 0}};
  if(started.empty()) started = days.empty() ? std::string() : days[0]["date"].get<std::string>() + "T09:30:00";
  return J{{"key", p.key},
           {"label", p.label},
           {"code_name", p.code},
           {"model", model},
           {"kind", p.kind},
           {"mode", run_mode_name(cfg.run_mode)},
           {"status", cfg.enabled ? "active" : "stopped"},
           {"running", running},
           {"description", p.description},
           {"currency", "USD"},
           {"starting_cash", money(start)},
           {"started", started},
           {"link", p.link},
           {"score", score},
           {"days", days},
           {"positions", positions},
           {"trades", trades}};
}

static std::string utc_iso(Ts t) {
  long day = static_cast<long>(t >= 0 ? t / 86400 : (t - 86399) / 86400);
  long s = static_cast<long>(t - static_cast<Ts>(day) * 86400);
  char b[32];
  std::snprintf(b, sizeof b, "%sT%02ld:%02ld:%02ldZ", cal::iso(cal::civil_from_days(day)).c_str(), s / 3600, (s / 60) % 60, s % 60);
  return b;
}

SiteExport build_site_export(const std::string &prod_data, Ts now) {
  SiteExport out;
  J sj;
  std::string why;
  std::string cfg_path = (fs::path(prod_data) / "etc/ocacore_site.json").string();
  if(!read_json(cfg_path, sj, &why)) {
    out.error = "no site config (" + cfg_path + "): nothing is published";
    return out;
  }
  SiteConfig sc;
  std::vector<std::string> errs;
  if(!load_site_config(sj, sc, errs)) {
    out.error = "site config refused:";
    for(const std::string &e : errs) out.error += " " + e + ";";
    return out;
  }
  // the names never published: the owner's, every core folder, the registry's production core
  std::set<std::string> names = {"private_rules", "personal"};
  for(const std::string &w : sc.private_words) names.insert(lower(w));
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(prod_data) / "cores", ec))
    if(e.is_directory()) names.insert(lower(e.path().filename().string()));
  J reg;
  std::string production;
  if(read_json((fs::path(prod_data) / "cores/registry.json").string(), reg) && reg.is_object() && reg.contains("production") &&
     reg["production"].is_string())
    production = reg["production"].get<std::string>();
  if(!production.empty()) names.insert(lower(production));
  // the site's own row keys are not private names (A223: the AI hold cores' folders tam_ai / fam_ai are also the
  // keys of their rows; a core named like a key says nothing a row key does not)
  for(const char *k : {"sip_rules", "tam_rules", "fam_rules", "sip_ai", "tam_ai", "fam_ai"}) names.erase(k);
  // A220: the stocks' own company names (a ticker's company is stock data, not one of our traders' names)
  const CompanyNames companies = load_company_names(prod_data);
  const PrivateText priv = load_private_text(prod_data, (fs::path(repo_dir()) / "osa_prod/cpp/prompts").string());
  if(priv.runs.empty()) out.notes.push_back("no prompt file read: a reason that quotes one would not be seen");

  J status, ai_status;
  bool fresh = manager_fresh(prod_data, now, status);
  bool ai_fresh = manager_fresh(prod_data, now, ai_status, "var/manager_ai_status.json");   // A210: each file its own age
  auto in_status = [](bool ok, const J &st, const std::string &name) {
    return ok && st.contains("cores") && st["cores"].is_object() && st["cores"].contains(name);
  };
  std::vector<Published> pubs;
  auto add = [&](Published p, ModelType want) {
    if(p.name.empty()) {
      out.notes.push_back(p.key + ": no core named (left out)");
      return;
    }
    CoreConfig cfg;
    std::vector<std::string> e;
    if(!load_core_file((fs::path(prod_data) / "cores" / p.name / "core.json").string(), cfg, e)) {
      out.notes.push_back(p.key + ": core " + p.name + " has no good core.json (left out)");
      return;
    }
    if(is_sip_rules_model(cfg.model) != is_sip_rules_model(want)) {
      out.notes.push_back(p.key + ": core " + p.name + (want == ModelType::SipRules ? " is an AI core: never published as the rule based trader"
                                                                                  : " is a rules core: never published as the AI trader"));
      return;
    }
    auto cn = sc.code_names.find(p.name);
    p.code = cn == sc.code_names.end() ? "" : valid_code_name(cn->second, names);
    if(p.code.empty()) {
      out.notes.push_back(p.key + ": core " + p.name + " has no valid code name (left out, never shown under its name)");
      return;
    }
    bool running = cfg.enabled && (in_status(fresh, status, p.name) || in_status(ai_fresh, ai_status, p.name));
    out.doc["cores"].push_back(core_json(prod_data, p, cfg, now, running, names, companies, priv, out.notes));
  };
  out.doc = J{{"schema", "ocacore-site/1"}, {"project", "osa"},  {"generated_utc", utc_iso(now)},
              {"generated_epoch", now},     {"public_names", true}, {"show_ai", sc.show_ai}, {"cores", J::array()}};
  add(Published{"sip_rules", "SIP Rule Based Trader", "/stocks/sip/trader.php",
                "Fixed rules, no AI: trades the SIP day trade top 10 on a virtual account with an entry, a stop and targets on every trade, flat by the end of the day.",
                "rules", production, ""},
      ModelType::SipRules);
  // A208: the production core's TAM / FAM hold books (the old OSA's tam_rules / fam_rules rows): the hold core named
  // <model>_<production> (tam_public, fam_public), under the production core's code name
  auto add_hold = [&](Published p, const std::string &model, ModelType want) {
    std::string base = p.name;
    p.name = hold_core_for(production, model == "TAM" ? "tam" : "fam");
    if(p.name.empty()) {
      out.notes.push_back(p.key + ": no production core (left out)");
      return;
    }
    CoreConfig cfg;
    std::vector<std::string> e;
    if(!load_core_file((fs::path(prod_data) / "cores" / p.name / "core.json").string(), cfg, e)) {
      out.notes.push_back(p.key + ": core " + p.name + " has no good core.json (left out)");
      return;
    }
    if(cfg.model != want) {
      out.notes.push_back(p.key + ": core " + p.name + " is not a " + model_name(want) + " core (left out)");
      return;
    }
    if(cfg.run_mode != RunMode::Virtual) {   // the old OSA: the hold traders trade virtual only
      out.notes.push_back(p.key + ": core " + p.name + " is not virtual (left out)");
      return;
    }
    auto cn = sc.code_names.find(base);
    p.code = cn == sc.code_names.end() ? "" : valid_code_name(cn->second, names);
    if(p.code.empty()) {
      out.notes.push_back(p.key + ": core " + base + " has no valid code name (left out, never shown under its name)");
      return;
    }
    bool running = fresh && cfg.enabled && status.contains("hold") && status["hold"].is_object() && status["hold"].contains(p.name);
    J row = hold_core_json(prod_data, p, model, cfg, now, running, out.notes);
    if(!row.is_null()) out.doc["cores"].push_back(row);
  };
  {
    // the production core must be a rules core (as for sip_rules): an AI production core shows no rule based row
    CoreConfig pc;
    std::vector<std::string> e;
    bool rules = !production.empty() && load_core_file((fs::path(prod_data) / "cores" / production / "core.json").string(), pc, e) &&
                 is_sip_rules_model(pc.model);
    if(!rules) out.notes.push_back("tam_rules, fam_rules: the production core is not a good rules core (left out)");
    else {
      add_hold(Published{"tam_rules", "TAM Rule Based Trader", "/stocks/tam/",
                         "Fixed rules, no AI: holds stocks from the TAM swing top 10 for days to weeks, with an entry, average-down levels, sell points and a stop. Virtual account.",
                         "rules", production, ""},
               "TAM", ModelType::TamRules);
      add_hold(Published{"fam_rules", "FAM Rule Based Trader", "/stocks/fam/",
                         "Fixed rules, no AI: holds stocks from the FAM long-hold top 10 for weeks to months, with an entry, average-down levels, sell points and a stop. Virtual account.",
                         "rules", production, ""},
               "FAM", ModelType::FamRules);
    }
  }
  if(sc.show_ai) {
    if(sc.ai_core == production) out.notes.push_back("sip_ai: the AI core is the production core (left out)");
    else
      add(Published{"sip_ai", "SIP AI Trader", "/stocks/",
                    "Fully AI, no fixed rules: plans its own day trades from the SIP stocks in play list, each with an entry, a stop and targets. Virtual account.",
                    "ai", sc.ai_core, ""},
          ModelType::AiTrader);
    // A223: the AI hold traders (the old OSA's tam_ai / fam_ai rows): the hold_ai cores tam_ai and fam_ai, virtual, on
    // their own book, under the AI core's code name (the old OSA: "the same AI core's hold books, same code name").
    // Fail closed as every row: a core that is missing, not hold_ai, not virtual, on the other book, or has no book
    // yet is left out with a note; the AI core being the production core leaves them out too
    auto add_ai_hold = [&](Published p, const std::string &model, const std::string &book) {
      if(sc.ai_core.empty() || sc.ai_core == production) {
        out.notes.push_back(p.key + ": no AI core, or the AI core is the production core (left out)");
        return;
      }
      CoreConfig cfg;
      std::vector<std::string> e;
      if(!load_core_file((fs::path(prod_data) / "cores" / p.name / "core.json").string(), cfg, e)) {
        out.notes.push_back(p.key + ": core " + p.name + " has no good core.json (left out)");
        return;
      }
      if(cfg.model != ModelType::HoldAi) {
        out.notes.push_back(p.key + ": core " + p.name + " is not a hold_ai core (left out)");
        return;
      }
      if(cfg.run_mode != RunMode::Virtual) {
        out.notes.push_back(p.key + ": core " + p.name + " is not virtual (left out)");
        return;
      }
      if((cfg.hold.book.empty() ? std::string("tam") : cfg.hold.book) != book) {   // "" = hold_ai's own, tam
        out.notes.push_back(p.key + ": core " + p.name + " does not trade the " + book + " book (left out)");
        return;
      }
      auto cn = sc.code_names.find(sc.ai_core);
      p.code = cn == sc.code_names.end() ? "" : valid_code_name(cn->second, names);
      if(p.code.empty()) {
        out.notes.push_back(p.key + ": the AI core has no valid code name (left out, never shown under its name)");
        return;
      }
      auto held = [&](bool ok, const J &st) { return ok && st.contains("hold") && st["hold"].is_object() && st["hold"].contains(p.name); };
      bool running = cfg.enabled && (held(fresh, status) || held(ai_fresh, ai_status));
      J row = hold_core_json(prod_data, p, model, cfg, now, running, out.notes);
      if(!row.is_null()) out.doc["cores"].push_back(row);
    };
    add_ai_hold(Published{"tam_ai", "TAM AI Trader", "/stocks/tam/",
                          "Fully AI, no fixed rules: holds stocks from the TAM model for days to weeks, each with its own entry, stop and targets. Virtual account.",
                          "ai", "tam_ai", ""},
                "TAM", "tam");
    add_ai_hold(Published{"fam_ai", "FAM AI Trader", "/stocks/fam/",
                          "Fully AI, no fixed rules: holds stocks from the FAM model for weeks, each with its own entry, stop and targets. Virtual account.",
                          "ai", "fam_ai", ""},
                "FAM", "fam");
  }
  // the last check: no AI model name, no owner or core name anywhere in the file
  std::vector<std::string> hits = forbidden_text(out.doc, names, companies);
  if(!hits.empty()) {
    out.error = "private text in the export, nothing written: " + hits.front();
    return out;
  }
  out.ok = true;
  return out;
}

std::string site_export_path(const std::string &prod_data) {
  return (fs::path(prod_data) / "website/staging/ocacore/osa_cores.json").string();
}

std::string site_config_copy_path(const std::string &prod_data) { return read_output_root(prod_data).root + "/etc/ocacore_site.json"; }

bool copy_site_config(const std::string &prod_data, std::string *why) {
  std::string src = (fs::path(prod_data) / "etc/ocacore_site.json").string(), text, old;
  J j;
  if(!read_text(src, text) || !read_json(src, j, why)) {
    if(why && why->empty()) *why = "no site config " + src;
    return false;
  }
  SiteConfig sc;
  std::vector<std::string> errs;
  if(!load_site_config(j, sc, errs)) {
    if(why) *why = "site config refused, not copied: " + (errs.empty() ? std::string() : errs.front());
    return false;
  }
  std::string dst = site_config_copy_path(prod_data);
  if(read_text(dst, old) && old == text) return true;
  return atomic_write(dst, text, why);
}

bool write_site_export(const std::string &prod_data, Ts now, const std::string &kill, SiteExport &out, std::string *why) {
  std::string cwhy;
  bool copied = copy_site_config(prod_data, &cwhy);
  out = build_site_export(prod_data, now);
  if(!copied) out.notes.push_back("site config copy: " + cwhy);
  TraderPage page;
  std::string pwhy;
  if(!write_trader_page(prod_data, now, kill, page, &pwhy)) out.notes.push_back("trader page: " + pwhy);
  for(const std::string &n : page.notes) out.notes.push_back("trader page: " + n);
  if(!out.ok) {
    if(why) *why = out.error;
    return false;
  }
  return atomic_write(site_export_path(prod_data), out.doc.dump(1) + "\n", why);
}

const std::vector<std::string> &site_export_files() {
  static const std::vector<std::string> f = {"osa_cores.json"};
  return f;
}

bool site_export_valid(const J &doc, std::string &why) {
  if(!doc.is_object()) return (why = "not a JSON object"), false;
  if(doc.value("schema", "") != "ocacore-site/1") return (why = "schema is not ocacore-site/1"), false;
  if(!doc.contains("generated_epoch") || !doc["generated_epoch"].is_number()) return (why = "no generated_epoch"), false;
  if(!doc.contains("cores") || !doc["cores"].is_array()) return (why = "no cores list"), false;
  why.clear();
  return true;
}

}  // namespace osa

// ---------------------------------------------------------------- the production trader page (file contract 40)

namespace osa {
namespace tp {

// the old OSA's htmlkit (cpp/osa_sip_run/sip_run_html.h): html.escape, f"{v:,.Nf}", the badges, the table cells
std::string esc(const std::string &s) {
  std::string o;
  for(char c : s) {
    switch(c) {
      case '&': o += "&amp;"; break;
      case '<': o += "&lt;"; break;
      case '>': o += "&gt;"; break;
      case '"': o += "&quot;"; break;
      case '\'': o += "&#x27;"; break;
      default: o += c;
    }
  }
  return o;
}
std::string fmtf(double v, int dec) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", dec, v);
  return b;
}
std::string commas(const std::string &fixed) {
  size_t start = fixed[0] == '-' ? 1 : 0, dot = fixed.find('.');
  if(dot == std::string::npos) dot = fixed.size();
  std::string ip = fixed.substr(start, dot - start), o;
  int k = 0;
  for(int i = static_cast<int>(ip.size()) - 1; i >= 0; i--) {
    o.insert(o.begin(), ip[static_cast<size_t>(i)]);
    if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ',');
  }
  return fixed.substr(0, start) + o + fixed.substr(dot);
}
const char *const NA = "&ndash;";
bool isnum(const J &v) { return v.is_number(); }
std::string money(const J &v) { return isnum(v) ? commas(fmtf(v.get<double>(), 2)) : NA; }
std::string whole(const J &v) { return isnum(v) ? commas(fmtf(v.get<double>(), 0)) : NA; }
std::string pct(double x, int d, bool plus) { return (plus && x >= 0 ? "+" : "") + fmtf(x * 100, d) + "%"; }
std::string hpct(const J &v, int d = 1, bool sign = false) {
  if(!isnum(v)) return NA;
  double x = v.get<double>();
  std::string t = pct(x, d, sign);
  if(sign && x != 0) return std::string("<span class=\"") + (x > 0 ? "osa-up" : "osa-down") + "\">" + t + "</span>";
  return t;
}
std::string badge(const std::string &text, const std::string &cls) {
  if(text.empty()) return "";
  return "<span class=\"osa-badge" + (cls.empty() ? std::string() : " " + cls) + "\">" + esc(text) + "</span>";
}
std::string pyrepr(double x) {   // Python repr of a float (the data-v sort keys)
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof buf, x, std::chars_format::scientific);
  std::string sci(buf, r.ptr);
  bool neg = sci[0] == '-';
  if(neg) sci.erase(0, 1);
  size_t e = sci.find('e');
  std::string mant = sci.substr(0, e), dig;
  int exp = std::atoi(sci.c_str() + e + 1);
  for(char c : mant)
    if(c != '.') dig.push_back(c);
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if(static_cast<int>(dig.size()) <= exp + 1) out = dig + std::string(static_cast<size_t>(exp + 1) - dig.size(), '0') + ".0";
      else out = dig.substr(0, static_cast<size_t>(exp + 1)) + "." + dig.substr(static_cast<size_t>(exp + 1));
    } else out = "0." + std::string(static_cast<size_t>(-exp - 1), '0') + dig;
  } else out = dig.substr(0, 1) + (dig.size() > 1 ? "." + dig.substr(1) : "") + "e" + (exp < 0 ? "-" : "+") + (std::abs(exp) < 10 ? "0" : "") + std::to_string(std::abs(exp));
  return neg ? "-" + out : out;
}
std::string text_of(const J &v) {
  if(v.is_null()) return "";
  if(v.is_string()) return v.get<std::string>();
  if(v.is_number_integer()) return std::to_string(v.get<long long>());
  if(v.is_number()) return pyrepr(v.get<double>());
  return v.dump();
}

struct Col {
  std::string key, label, type;
};
bool numeric(const std::string &t) { return t == "money" || t == "pct" || t == "spct" || t == "int" || t == "dec2"; }
std::string cell(const Col &c, const J &r) {
  const J &v = r.contains(c.key) ? r[c.key] : J();
  std::string sv = numeric(c.type) ? (isnum(v) ? pyrepr(v.get<double>()) : "") : esc(text_of(v));
  std::string attr = " data-v=\"" + sv + "\"";
  if(c.type == "ticker") return "<td class=\"osa-tick\"" + attr + ">" + esc(text_of(v)) + "</td>";
  if(c.type == "badge") return "<td" + attr + ">" + badge(text_of(v), "") + "</td>";
  std::string t;
  if(c.type == "money") t = money(v);
  else if(c.type == "int") t = whole(v);
  else if(c.type == "pct") t = hpct(v);
  else if(c.type == "spct") t = hpct(v, 1, true);
  else if(c.type == "dec2") t = isnum(v) ? fmtf(v.get<double>(), 2) : NA;
  if(!t.empty()) return "<td class=\"osa-num\"" + attr + ">" + t + "</td>";
  std::string text = text_of(v);
  if(c.type == "date") text = text.substr(0, 16);
  return "<td" + attr + ">" + esc(text) + "</td>";
}
// row_cls: a class for each row ("" none; the day window's osa-old)
std::string table(const std::string &id, const std::vector<Col> &cols, const std::vector<J> &rows, const std::string &sort_key, bool desc,
                  bool search, const std::string &empty, const std::vector<std::string> *row_cls = nullptr) {
  std::string head, body;
  for(const Col &c : cols)
    head += "<th data-k=\"" + esc(c.key) + "\"" + (numeric(c.type) ? " class=\"osa-num\"" : "") + " aria-sort=\"" +
            (c.key == sort_key ? (desc ? "descending" : "ascending") : "none") + "\"><button type=\"button\">" + esc(c.label) + "</button></th>";
  for(size_t i = 0; i < rows.size(); i++) {
    const J &r = rows[i];
    std::string rc = row_cls && i < row_cls->size() ? (*row_cls)[i] : "";
    body += rc.empty() ? "<tr>" : "<tr class=\"" + esc(rc) + "\">";
    for(const Col &c : cols) body += cell(c, r);
    body += "</tr>";
  }
  if(rows.empty()) body = "<tr><td colspan=\"" + std::to_string(cols.size()) + "\" class=\"osa-muted\">" + esc(empty) + "</td></tr>";
  std::string tools;
  if(search && !rows.empty())
    tools = "<div class=\"osa-toolbar\"><input type=\"search\" data-osa-filter=\"" + esc(id) + "\" placeholder=\"Search...\" "
            "aria-label=\"Search the table\"><span class=\"osa-muted\" data-osa-count=\"" + esc(id) + "\">" + std::to_string(rows.size()) +
            " tickers</span></div>";
  return tools + "<div class=\"osa-table-wrap\"><table class=\"osa-sum osa-sortable\" id=\"" + esc(id) + "\"><thead><tr>" + head +
         "</tr></thead><tbody>" + body + "</tbody></table></div>";
}

const std::vector<Col> TRADES = {{"Day", "Day", "date"},       {"Ticker", "Ticker", "ticker"},  {"Session", "Session", "text"},
                                 {"Entry", "Entry", "text"},   {"Exit_Mode", "Exit plan", "text"}, {"Result", "Result", "badge"},
                                 {"Net", "Net $", "money"},    {"Net_Pct", "Net %", "spct"},    {"Shares", "Shares", "int"},
                                 {"Cost", "Bought $", "money"}, {"Avg_Buy", "Avg buy", "dec2"}, {"Avg_Sell", "Avg sell", "dec2"},
                                 {"Exits", "Exits", "text"}};
const std::vector<Col> DAYS = {{"Day", "Day", "date"},        {"Trades", "Trades", "int"},  {"Wins", "Wins", "int"},
                               {"Win_Rate", "Win rate", "pct"}, {"Net", "Net $", "money"},   {"Goal", "Goal $", "money"},
                               {"Goal_Pct", "Of goal", "pct"},  {"Cumulative", "Cumulative $", "money"}, {"Orders", "Orders", "int"},
                               {"Note", "Note", "text"}};
const std::vector<Col> WEEKS = {{"Week", "Week of", "date"}, {"Days", "Days", "int"},  {"Trades", "Trades", "int"}, {"Wins", "Wins", "int"},
                                {"Net", "Net $", "money"},   {"Goal", "Goal $", "money"}, {"Goal_Pct", "Of goal", "pct"}};
const std::vector<Col> OPEN = {{"Ticker", "Ticker", "ticker"}, {"What", "Order", "text"}, {"Shares", "Shares", "int"},
                               {"Limit", "Limit", "dec2"},     {"Stop", "Stop", "dec2"},  {"Status", "Status", "text"}};
const std::vector<Col> HELD = {{"Ticker", "Ticker", "ticker"}, {"Shares", "Shares", "int"}, {"Avg_Buy", "Avg buy", "dec2"},
                               {"Cost", "Cost $", "money"},     {"Stop", "Stop", "dec2"}};

// the old OSA's PUBLIC_TRADE_TABLE: the trades table less shares, cost, prices, entry and exits
const std::vector<Col> &public_trades() {
  static const std::vector<Col> v = [] {
    std::vector<Col> o;
    for(const Col &c : TRADES)
      if(c.key != "Shares" && c.key != "Cost" && c.key != "Avg_Buy" && c.key != "Avg_Sell" && c.key != "Exits" && c.key != "Entry") o.push_back(c);
    return o;
  }();
  return v;
}

std::string session_of(const std::string &et_time) {
  int m = et_time.size() >= 16 ? std::atoi(et_time.substr(11, 2).c_str()) * 60 + std::atoi(et_time.substr(14, 2).c_str()) : 0;
  cal::Date d;
  int close = et_time.size() >= 10 && cal::parse_date(et_time.substr(0, 10), d) ? cal::close_minute(d) : 960;   // A492
  return m < 9 * 60 + 30 ? "Pre-market" : m < close ? "Day" : "After hours";
}
std::string monday_of(const std::string &day) {
  cal::Date d;
  if(!cal::parse_date(day, d)) return day;
  long z = cal::days_from_civil(d);
  return cal::iso(cal::civil_from_days(z - (cal::weekday(d) + 6) % 7));
}
std::string pnl_svg(const std::vector<J> &days) {
  if(days.empty()) return "";
  std::vector<double> values = {0.0};
  std::vector<std::string> labels = {"start"};
  for(const J &d : days) values.push_back(d["Cumulative"].get<double>()), labels.push_back(d["Day"].get<std::string>().substr(5));
  double w = 760, h = 220, left = 64, right = 12, top = 12, bottom = 28;
  double lo = *std::min_element(values.begin(), values.end()), hi = *std::max_element(values.begin(), values.end());
  double pad = std::max((hi - lo) * 0.1, 10.0);
  lo -= pad;
  hi += pad;
  auto x = [&](size_t i) { return left + (w - left - right) * double(i) / double(std::max<size_t>(values.size() - 1, 1)); };
  auto y = [&](double v) { return top + (h - top - bottom) * (hi - v) / (hi - lo); };
  std::string line, dots, ticks, grid;
  for(size_t i = 0; i < values.size(); i++) {
    line += (i ? " " : "") + fmtf(x(i), 1) + "," + fmtf(y(values[i]), 1);
    dots += "<circle class=\"osa-eq-dot\" cx=\"" + fmtf(x(i), 1) + "\" cy=\"" + fmtf(y(values[i]), 1) + "\" r=\"3\"/>";
  }
  size_t step = std::max<size_t>(1, labels.size() / 8);
  for(size_t i = 0; i < labels.size(); i++)
    if(i % step == 0 || i == labels.size() - 1)
      ticks += "<text class=\"osa-eq-label\" x=\"" + fmtf(x(i), 1) + "\" y=\"212\" text-anchor=\"" +
               (i == 0 ? "start" : i == labels.size() - 1 ? "end" : "middle") + "\">" + esc(labels[i]) + "</text>";
  for(int k = 0; k < 4; k++) {
    double v = lo + (hi - lo) * k / 3;
    grid += "<line class=\"osa-eq-grid\" x1=\"64\" x2=\"748\" y1=\"" + fmtf(y(v), 1) + "\" y2=\"" + fmtf(y(v), 1) + "\"/>"
            "<text class=\"osa-eq-label\" x=\"58\" y=\"" + fmtf(y(v) + 4, 1) + "\" text-anchor=\"end\">" + commas(fmtf(v, 0)) + "</text>";
  }
  std::string zero = "<line class=\"osa-eq-zero\" x1=\"64\" x2=\"748\" y1=\"" + fmtf(y(0), 1) + "\" y2=\"" + fmtf(y(0), 1) + "\"/>";
  return "<svg class=\"osa-eq\" viewBox=\"0 0 760 220\" role=\"img\" aria-label=\"Cumulative net P&amp;L by day against the goal pace\">" +
         grid + zero + "<polyline class=\"osa-eq-pnl\" points=\"" + line + "\"/>" + dots + ticks + "</svg>";
}

}  // namespace tp

TraderPage build_trader_page(const std::string &prod_data, Ts now, const TraderPageOptions &o) {
  using namespace tp;
  TraderPage out;
  J reg;
  if(!o.core.empty()) reg = J{{"production", o.core}};
  else if(!read_json((fs::path(prod_data) / "cores/registry.json").string(), reg) || !reg.contains("production") || !reg["production"].is_string() ||
     reg["production"].get<std::string>().empty()) {
    out.error = "no production core in cores/registry.json: no trader page";
    return out;
  }
  out.core = reg["production"].get<std::string>();
  CoreConfig cfg;
  std::vector<std::string> e;
  if(!load_core_file((fs::path(prod_data) / "cores" / out.core / "core.json").string(), cfg, e)) {
    out.error = "the production core " + out.core + " has no good core.json: no trader page";
    return out;
  }
  TraderPageWindow win;
  if(o.days <= 0 || o.shown <= 0) {
    std::string wwhy;
    if(!load_trader_page_window(prod_data, win, &wwhy)) out.notes.push_back("etc/trader_page.json: " + wwhy);
  }
  if(o.days > 0) win.days = o.days;
  if(o.shown > 0) win.shown = o.shown;
  win.shown = std::min(win.shown, win.days);
  out.window_days = win.days;
  out.window_shown = win.shown;
  // every day folder of the production core, oldest first
  std::vector<std::string> dates = published_days(fs::path(prod_data) / "cores" / out.core, "", out.core, &out.notes);
  std::vector<J> trades, days, weeks;
  std::vector<J> trade_r;                // each trade's R (closed, entry risk known), beside trades
  std::vector<std::string> week_last;    // each week's last trading day, beside weeks
  double cum = 0;
  DayRead last;
  OpenedMap opened;
  for(const std::string &date : dates) {
    OpenedMap next;
    DayRead d = read_day((fs::path(prod_data) / "cores" / out.core / date).string(), date, !is_sip_rules_model(cfg.model), &opened, &next);
    opened = std::move(next);
    int wins = 0, n = 0, decided = 0;   // A133: decided: the wins and losses ($0.00 trades are neither)
    double net = 0;
    auto add = [&](const Trip &t, bool open) {
      double cost = dollars(t.in_val), pnl = dollars(t.pnl);
      J r{{"Day", date}, {"Ticker", t.symbol}, {"Session", session_of(t.opened)}, {"Entry", t.reason}, {"Exit_Mode", nullptr},
          {"Result", open ? "Open" : t.pnl > 0 ? "Win" : t.pnl < 0 ? "Loss" : "Flat"}, {"Net", r2(pnl)}, {"Net_Pct", cost > 0 ? J(pnl / cost) : J()},
          {"Shares", t.in_qty}, {"Cost", r2(cost)}, {"Avg_Buy", t.in_qty ? J(rpx(cost / double(t.in_qty))) : J()},
          {"Avg_Sell", t.out_qty ? J(rpx(dollars(t.out_val) / double(t.out_qty))) : J()}, {"Exits", open ? "" : exits_text(t.exits)}};
      if(t.is_short) std::swap(r["Avg_Buy"], r["Avg_Sell"]);   // sold first, bought back
      trades.push_back(r);
      trade_r.push_back(!open && t.risk_known && t.risk > 0 ? J(double(t.pnl) / double(t.risk)) : J());
    };
    for(const Trip &t : d.closed) {
      add(t, false);
      n++;
      wins += t.pnl > 0;
      decided += t.pnl != 0;
      net += dollars(t.pnl);
    }
    for(const Trip &t : d.open) add(t, true);
    if(n == 0 && d.open.empty() && d.orders == 0) {
      last = d;
      continue;   // a day the core placed nothing is not a trading day
    }
    cum += r2(net);
    days.push_back(J{{"Day", date}, {"Trades", n}, {"Wins", wins}, {"Win_Rate", decided ? J(double(wins) / decided) : J()}, {"Net", r2(net)},
                     {"Goal", nullptr}, {"Goal_Pct", nullptr}, {"Cumulative", r2(cum)}, {"Orders", d.orders}, {"Note", ""}});
    std::string wk = monday_of(date);
    if(weeks.empty() || weeks.back()["Week"] != wk)
      weeks.push_back(J{{"Week", wk}, {"Days", 0}, {"Trades", 0}, {"Wins", 0}, {"Net", 0.0}, {"Goal", nullptr}, {"Goal_Pct", nullptr}});
    if(week_last.size() < weeks.size()) week_last.push_back(date);
    week_last.back() = date;
    J &w = weeks.back();
    w["Days"] = w["Days"].get<int>() + 1;
    w["Trades"] = w["Trades"].get<int>() + n;
    w["Wins"] = w["Wins"].get<int>() + wins;
    w["Net"] = r2(w["Net"].get<double>() + net);
    last = d;
  }
  // today's live tables: what the last day still holds and still has working
  std::string today = cal::iso(cal::to_et(now).date);
  std::vector<J> held, open;
  if(last.date == today) {
    for(const Trip &t : last.open)
      held.push_back(J{{"Ticker", t.symbol}, {"Shares", t.qty}, {"Avg_Buy", t.qty ? J(rpx(dollars(t.cost) / double(t.qty))) : J()},
                       {"Cost", money(t.cost)}, {"Stop", t.stop ? J(rpx(dollars(t.stop))) : J()}});
    for(const J &o : last.working)
      open.push_back(J{{"Ticker", o.value("symbol", "")}, {"What", o.value("side", "") + " " + o.value("purpose", "")},
                       {"Shares", o.value("qty", Qty(0))}, {"Limit", o.value("limit", Px(0)) ? J(rpx(dollars(o.value("limit", Px(0))))) : J()},
                       {"Stop", o.value("stop", Px(0)) ? J(rpx(dollars(o.value("stop", Px(0))))) : J()}, {"Status", "working"}});
  }
  long closed = 0, wins = 0, losses = 0;
  for(const J &t : trades)
    if(t["Result"] != "Open") closed++, wins += t["Result"] == "Win", losses += t["Result"] == "Loss";
  double net = days.empty() ? 0 : days.back()["Cumulative"].get<double>();
  bool is_today = !days.empty() && days.back()["Day"] == today;
  J day_net = is_today ? days.back()["Net"] : J(0.0);
  J week_net = (!weeks.empty() && weeks.back()["Week"] == monday_of(today)) ? weeks.back()["Net"] : J(0.0);
  std::string best = NA, worst = NA;
  if(!days.empty()) {
    const J *b = &days[0], *w = &days[0];
    for(const J &d : days) {
      if(d["Net"].get<double>() > (*b)["Net"].get<double>()) b = &d;
      if(d["Net"].get<double>() < (*w)["Net"].get<double>()) w = &d;
    }
    best = money((*b)["Net"]);
    worst = money((*w)["Net"]);
  }
  std::string holding;
  for(size_t i = 0; i < held.size(); i++) holding += (i ? ", " : "") + held[i]["Ticker"].get<std::string>();
  std::string generated = cal::et_iso(now).substr(0, 16);
  std::replace(generated.begin(), generated.end(), 'T', ' ');
  std::string last_cycle = last.last_time.empty() ? std::string(NA) : esc(last.last_time);
  std::replace(last_cycle.begin(), last_cycle.end(), 'T', ' ');
  std::string cls = net > 0 ? "osa-up" : net < 0 ? "osa-down" : "";
  // A134: the core's own run mode and the kill switch's real state (osa broker halt), not fixed text
  const std::string title = "SIP trader";
  const std::string mode = cfg.run_mode == RunMode::Live ? "Live (real money)" : cfg.run_mode == RunMode::Paper ? "Paper (broker paper account)"
                                                                                                                : "Virtual (simulated account)";
  const std::string mode_text = cfg.run_mode == RunMode::Live    ? "Live trading: real money at the broker."
                                : cfg.run_mode == RunMode::Paper ? "Paper trading: the broker's paper account; no real money."
                                                                 : "Virtual trading: a simulated account; no real money.";
  std::string stats = badge(mode, "osa-hold") + (!o.kill ? badge("Kill switch not checked", "osa-hold")
                                                 : o.kill->empty() ? badge("Kill switch clear", "osa-buy") : badge("Kill switch on", "osa-sell"));
  // the day window: the per-day sections carry the last win.days trading days, newest first; the ones older than
  // the last win.shown carry class osa-old (hidden by osa_sip.css until the reader picks the longer window)
  size_t nd = days.size();
  std::string cut_days = nd > size_t(win.days) ? days[nd - size_t(win.days)]["Day"].get<std::string>() : std::string();
  bool toggle = win.shown < win.days && nd > size_t(win.shown);
  std::string cut_shown = toggle ? days[nd - size_t(win.shown)]["Day"].get<std::string>() : std::string();
  auto old_cls = [&](const std::string &day) { return toggle && day < cut_shown ? std::string("osa-old") : std::string(); };
  std::vector<J> wr, dr;
  std::vector<std::string> wcls, dcls;
  for(size_t i = weeks.size(); i-- > 0;)
    if(week_last[i] >= cut_days) wr.push_back(weeks[i]), wcls.push_back(old_cls(week_last[i]));
  for(size_t i = nd; i-- > 0;) {
    std::string day = days[i]["Day"].get<std::string>();
    if(day >= cut_days) dr.push_back(days[i]), dcls.push_back(old_cls(day));
  }
  // Every trade: one collapsible block per trading day with trades, newest first; every section and day starts
  // collapsed (owner, 12/15: only the summary lines show until the reader opens one)
  const std::vector<Col> &tcols = o.public_copy ? public_trades() : TRADES;
  std::string day_blocks;
  size_t shown_trades = 0;
  {
    std::map<std::string, const J *> day_row;
    for(const J &d : days) day_row[d["Day"].get<std::string>()] = &d;
    static const char *const WD[] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
    size_t i = trades.size();
    while(i > 0) {
      std::string day = trades[i - 1]["Day"].get<std::string>();
      std::vector<J> rows;
      int closed_n = 0, open_n = 0, w = 0, l = 0, r_n = 0;
      double r_sum = 0;
      for(; i > 0 && trades[i - 1]["Day"] == day; i--) {
        const J &t = trades[i - 1];
        rows.push_back(t);
        if(t["Result"] == "Open") open_n++;
        else {
          closed_n++;
          if(t["Result"] == "Win") w++;
          if(t["Result"] == "Loss") l++;
          if(trade_r[i - 1].is_number()) r_n++, r_sum += trade_r[i - 1].get<double>();
        }
      }
      if(day < cut_days) continue;   // outside the window (older days follow: nothing more is shown)
      shown_trades += rows.size();
      cal::Date dd;
      std::string wd = cal::parse_date(day, dd) ? std::string(WD[cal::weekday(dd)]) + " " : std::string();
      auto it = day_row.find(day);
      J dnet = it != day_row.end() ? (*it->second)["Net"] : J(0.0);
      double dn = dnet.is_number() ? dnet.get<double>() : 0;
      std::string counts = std::to_string(rows.size()) + (rows.size() == 1 ? " trade" : " trades");
      if(open_n) counts += " (" + std::to_string(open_n) + " open)";
      counts += ", " + std::to_string(w) + (w == 1 ? " win" : " wins") + " / " + std::to_string(l) + (l == 1 ? " loss" : " losses");
      std::string rtext;
      if(r_n) {
        rtext = "<span class=\"osa-trader-day-r\">Net " + std::string(r_sum >= 0 ? "+" : "") + fmtf(r_sum, 2) + " R" +
                (r_n < closed_n ? " (" + std::to_string(r_n) + " of " + std::to_string(closed_n) + " trades)" : std::string()) + "</span>";
      }
      std::string oc = old_cls(day);
      day_blocks += "<details class=\"osa-wl osa-trader-day" + (oc.empty() ? std::string() : " " + oc) + "\" data-day=\"" + esc(day) + "\"" +
                    "><summary><span class=\"osa-wl-name\">" + esc(wd + day) + "</span><span class=\"osa-wl-count\">" +
                    counts + "</span><span class=\"osa-trader-day-net" + (dn > 0 ? " osa-up" : dn < 0 ? " osa-down" : "") + "\">Net " +
                    money(dnet) + "</span>" + rtext + "</summary><div class=\"osa-wl-body\">" +
                    table("osa-trader-trades-" + day, tcols, rows, "Day", true, false, "No trades.") + "</div></details>\n";
    }
  }
  std::string window_note = "<p class=\"osa-note osa-trader-window-note\">Tables show the last " + std::to_string(win.days) +
                            " trading days; totals since the start.</p>\n";
  std::string window_pick;
  if(toggle)   // two radios before the sections they filter (osa_sip.css: .osa-win-short:checked ~ * .osa-old)
    window_pick = "<input type=\"radio\" class=\"osa-win osa-win-short\" name=\"osa-trader-window\" id=\"osa-trader-win-short\" checked>"
                  "<input type=\"radio\" class=\"osa-win osa-win-long\" name=\"osa-trader-window\" id=\"osa-trader-win-long\">\n"
                  "<div class=\"osa-wl-tools osa-trader-window\"><span class=\"osa-muted\">Trading days shown:</span>"
                  "<label for=\"osa-trader-win-short\">Last " + std::to_string(win.shown) + " days</label>"
                  "<label for=\"osa-trader-win-long\">Last " + std::to_string(win.days) + " days</label></div>\n";
  auto section = [](const std::string &title, const std::string &inner) {
    return "<details class=\"osa-wl osa-trader-sec\"><summary><h2>" + title + "</h2></summary>\n" + inner + "\n</details>\n";
  };
  std::string trade_tools = shown_trades ?
      "<div class=\"osa-toolbar osa-trader-daytools\" hidden><input type=\"search\" data-osa-day-filter placeholder=\"Search...\" "
      "aria-label=\"Search the trades\"><button type=\"button\" data-osa-days=\"open\">Open all days</button>"
      "<button type=\"button\" data-osa-days=\"close\">Close all days</button><span class=\"osa-muted\" data-osa-day-count></span></div>\n" :
      std::string();
  std::string trade_list = shown_trades ? "<div class=\"osa-trader-daylist\">\n" + day_blocks + "</div>" :
      "<p class=\"osa-muted\">No trades yet.</p>";
  std::string sep = "<span aria-hidden=\"true\">/</span>";
  std::string chart = days.empty() ? "" :
      "<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Net P&amp;L against the goal</h2>" + pnl_svg(days) +
      "<p class=\"osa-small\"><span class=\"osa-eq-key osa-eq-key-pnl\"></span> cumulative net <span class=\"osa-eq-key osa-eq-key-goal\"></span> goal pace (" +
      money(J()) + " a day)</p></section>";
  std::string body =
      "<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"https://ocacore.com/stocks/\">OSA</a>" + sep +   // public-endpoint: ocacore (the project site)
      "<a href=\"../reports/sip_report.inc.html\">Stocks in play</a>" + sep + "<span>" + title + "</span></nav>" +
      "\n<section class=\"osa-hero\">\n<div>\n<h1>" + title + ": " + lower(mode) + "</h1>\n<div class=\"osa-badges\">" + stats +
      "</div>\n<p class=\"osa-why\">The trader takes the SIP day trade top 10 of each session (pre-market, day, after\n"
      "hours) with the SIP risk rules: limit buys at the plan's levels, exits at the targets with a stop,\n"
      "everything sold by the day's flatten time. AGBRF goals are off.\n"
      + mode_text + "</p>\n</div>\n<div class=\"osa-hero-side\">\n"
      "<span class=\"osa-dt-total " + cls + "\">Net " + money(J(net)) + "</span>\n<span class=\"osa-muted\">Updated " + esc(generated) +
      " ET</span>\n</div></section>\n<div class=\"osa-grid\" style=\"margin-top:16px\">\n<section class=\"osa-card\"><h2>Goal</h2>\n"
      "<dt>Today</dt><dd>" + money(day_net) + "</dd>\n<dt>This week</dt><dd>" + money(week_net) + "</dd>\n<p class=\"osa-small\"></p></section>\n"
      "<section class=\"osa-card\"><h2>Today</h2><dl class=\"osa-kv\">\n<dt>Day P&amp;L</dt><dd>" + money(day_net) +
      "</dd>\n<dt>Holding</dt><dd>" + esc(holding.empty() ? "nothing" : holding) + "</dd>\n<dt>Open orders</dt><dd>" +
      std::to_string(open.size()) + "</dd>\n<dt>Orders placed</dt><dd>" + std::to_string(last.date == today ? last.orders : 0) +
      "</dd>\n\n<dt>Last trader cycle</dt><dd>" + last_cycle + "</dd>\n</dl></section>\n"
      "<section class=\"osa-card\"><h2>Since the start</h2><dl class=\"osa-kv\">\n<dt>Net</dt><dd>" + money(J(net)) +
      "</dd>\n<dt>Trades</dt><dd>" + std::to_string(trades.size()) + " (" + std::to_string(closed) + " closed)</dd>\n<dt>Win rate</dt><dd>" +
      (wins + losses ? hpct(J(double(wins) / double(wins + losses)), 0) : std::string(NA)) + "</dd>\n<dt>Trading days</dt><dd>" + std::to_string(days.size()) +
      "</dd>\n<dt>Days at the goal</dt><dd>0 of " + std::to_string(days.size()) + "</dd>\n<dt>Best day</dt><dd>" + best +
      "</dd>\n<dt>Worst day</dt><dd>" + worst + "</dd>\n</dl></section>\n</div>\n" + chart + "\n" +
      (o.public_copy ? std::string("\n") :   // the public copy: no held positions or open orders (the old OSA's live_tables)
       "<h2 style=\"margin-top:22px\">Holding now</h2>\n" + table("osa-trader-held", HELD, held, "Ticker", false, false, "Nothing held.") +
       "\n<h2 style=\"margin-top:22px\">Open orders</h2>\n" + table("osa-trader-open", OPEN, open, "Ticker", false, false, "No open orders.") + "\n") +
      window_note + window_pick +
      section("Week by week", table("osa-trader-weeks", WEEKS, wr, "Week", true, false, "No trading weeks yet.", &wcls)) +
      section("Day by day", table("osa-trader-days", DAYS, dr, "Day", true, false, "No trading days yet.", &dcls)) +
      section("Every trade", trade_tools + trade_list) +
      "<p class=\"osa-note\">One row per round trip: the buys and sells of a ticker from flat to flat. Net is realized\n"
      "(no commissions); shares still held count at their cost until they are sold. The session is\n"
      "the one of the first entry buy that filled. The page is rebuilt from the trader's own\n"
      "journal. Net R is the net P&amp;L over the entry risk (the entry price less the planned stop, times the shares) of\n"
      "the closed trades with a planned stop. Rules based automation from public market data, not financial advice.</p>\n" +
      TRADER_TABLE_SCRIPT + TRADER_DAYS_SCRIPT;
  out.html = "<!-- OSA SIP report (trader), Datareel Software Development. Include file: style with osa_sip.css; see https://ocacore.com/stocks/ -->\n"   // public-endpoint: ocacore (the project site)
             "<div class=\"osa osa-trader\">\n" + body +
             "\n<p class=\"osa-footer\"><a href=\"https://ocacore.com/stocks/\">OSA SIP</a> (Open Stock Analysis Stocks In Play Model) by "   // public-endpoint: ocacore (the project site)
             "Datareel Software Development. " + esc("Rules based estimate from public market data. It is not financial advice and it cannot foresee events that move a stock. Do your own research.") +
             "</p>\n</div>\n";
  out.days = static_cast<int>(days.size());
  out.trades = static_cast<int>(trades.size());
  out.trade_rows = trades;
  out.day_rows = days;
  out.closed = closed;
  out.wins = wins;
  out.net = net;
  out.generated = generated;
  out.run_mode = run_mode_name(cfg.run_mode);
  out.ok = true;
  return out;
}

bool load_trader_page_window(const std::string &prod_data, TraderPageWindow &w, std::string *why) {
  w = TraderPageWindow();
  std::string path = (fs::path(prod_data) / "etc/trader_page.json").string();
  if(!fs::exists(path)) return true;
  J j;
  auto refuse = [&](const std::string &m) {
    w = TraderPageWindow();
    if(why) *why = m + ": the defaults (60 / 30) are used";
    return false;
  };
  if(!read_json(path, j) || !j.is_object()) return refuse("not a JSON object");
  TraderPageWindow t;
  for(auto it = j.begin(); it != j.end(); ++it) {
    if(it.key() != "days" && it.key() != "shown") return refuse("unknown key " + it.key());
    if(!it.value().is_number_integer()) return refuse(it.key() + " is not a whole number");
    (it.key() == "days" ? t.days : t.shown) = it.value().get<int>();
  }
  if(t.days < 1 || t.days > 400) return refuse("days must be 1-400");
  if(t.shown < 1 || t.shown > t.days) return refuse("shown must be 1-days");
  w = t;
  return true;
}

std::string trader_page_path(const std::string &prod_data) { return read_output_root(prod_data).root + "/screeners/sip/trader/sip_trader.inc.html"; }

bool write_trader_page(const std::string &prod_data, Ts now, const std::string &kill, TraderPage &out, std::string *why) {
  TraderPageOptions o;
  o.kill = kill;
  out = build_trader_page(prod_data, now, o);
  if(!out.ok || out.html.empty()) {
    if(why) *why = out.error.empty() ? "empty trader page" : out.error;
    return false;
  }
  std::string old;
  if(read_text(trader_page_path(prod_data), old) && old == out.html) return true;
  return atomic_write(trader_page_path(prod_data), out.html, why);
}

}  // namespace osa
