// SPDX-License-Identifier: GPL-3.0-or-later
// news_facts.cpp: the nightly facts cache (see news_facts.h). The port of the old OSA's facts build (facts_cache.h
// build_cache, float_fill, recent_gainers, fam_fundamentals; the market reader's info_of for the Finviz Elite row).
#include "news_facts.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <map>
#include <set>
#include <sstream>

#include "alerts.h"
#include "cal_json.h"
#include "calendar.h"
#include "news_service.h"
#include "output_root.h"
#include "provider_chain.h"

namespace osa::news {

namespace {

namespace fs = std::filesystem;
using OJ = nlohmann::ordered_json;

std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? std::string(v) : std::string();
}
double mtime_of(const std::string &p) {
  struct stat st;
  return ::stat(p.c_str(), &st) == 0 ? static_cast<double>(st.st_mtime) : -1;
}
// the first of <out>/rel, <in>/rel that exists ("" none): the output root first, then the old OSA's data (read only)
std::string pick(const FactsOptions &o, const std::string &rel) {
  for(const std::string &r : {o.out, o.in}) {
    if(r.empty()) continue;
    std::string p = r + "/" + rel;
    std::error_code ec;
    if(fs::exists(p, ec)) return p;
  }
  return "";
}
std::string f_upper(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string f_strip(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
bool truthy(const OJ &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.empty();
}
OJ get(const OJ &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : OJ(); }
double fnum(const OJ &v) { return v.is_number() ? v.get<double>() : 0.0; }
bool read_oj(const std::string &p, OJ &out) {
  std::string t;
  if(p.empty() || !read_text(p, t)) return false;
  try {
    out = OJ::parse(t);
    return true;
  } catch(...) {
    return false;
  }
}

// ---- CSV (quoted fields, "" inside quotes) ----
std::vector<std::string> split_csv(const std::string &l) {
  std::vector<std::string> out;
  std::string cur;
  bool q = false;
  for(size_t i = 0; i < l.size(); i++) {
    char c = l[i];
    if(q) {
      if(c == '"') {
        if(i + 1 < l.size() && l[i + 1] == '"') {
          cur += '"';
          i++;
        } else q = false;
      } else cur += c;
    } else if(c == '"') q = true;
    else if(c == ',') {
      out.push_back(cur);
      cur.clear();
    } else if(c != '\r') cur += c;
  }
  out.push_back(cur);
  return out;
}
std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> rows;
  std::stringstream ss(text);
  std::string l;
  bool first = true;
  while(std::getline(ss, l)) {
    if(first && l.size() >= 3 && static_cast<unsigned char>(l[0]) == 0xef) l = l.substr(3);   // a BOM
    first = false;
    if(f_strip(l).empty()) continue;
    rows.push_back(split_csv(l));
  }
  return rows;
}

// Finviz's number text: '1,234' '12.5%' (0.125) '1.2M' '-' (none)
double parse_number(std::string t) {
  t = f_strip(t);
  std::string o;
  for(char c : t)
    if(c != ',' && c != '$') o += c;
  if(o.empty() || o == "-" || o == "--" || o == "N/A" || o == "NA" || o == "nan" || o == "NaN" || o == "None") return NAN;
  double scale = 1.0;
  if(o.back() == '%') {
    o.pop_back();
    scale = 0.01;
  } else if(o.back() == 'K' || o.back() == 'M' || o.back() == 'B' || o.back() == 'T') {
    scale = o.back() == 'K' ? 1e3 : o.back() == 'M' ? 1e6 : o.back() == 'B' ? 1e9 : 1e12;
    o.pop_back();
  }
  char *end = nullptr;
  double v = std::strtod(o.c_str(), &end);
  if(end == o.c_str() || *end) return NAN;
  return v * scale;
}
double round_n(double v, int nd) {
  double m = std::pow(10.0, nd);
  return std::round(v * m) / m;
}

// facts.runway: months of cash at the yearly operating cash burn (null when the company makes cash or unknown)
OJ runway(const OJ &total_cash, const OJ &ocf) {
  if(!truthy(total_cash) || ocf.is_null() || fnum(ocf) >= 0) return OJ();
  return newscal::py_round(fnum(total_cash) / (-fnum(ocf) / 12.0), 1);
}
// facts.INFO_KEYS: the info key -> the record key, in the record's order
const std::vector<std::pair<const char *, const char *>> &info_keys() {
  static const std::vector<std::pair<const char *, const char *>> v = {
      {"totalCash", "total_cash"},        {"operatingCashflow", "operating_cash_flow"}, {"floatShares", "float_shares"},
      {"shortPercentOfFloat", "short_float"}, {"marketCap", "market_cap"},           {"averageVolume", "avg_volume"},
      {"sharesOutstanding", "shares_outstanding"}, {"sector", "sector"},             {"industry", "industry"},
      {"fullTimeEmployees", "employees"}, {"currentPrice", "price"},                {"fiftyTwoWeekHigh", "high_52w"}};
  return v;
}
OJ record_of_info(const J &info) {   // facts.yahoo_info
  OJ out = OJ::object();
  if(!info.is_object()) return out;
  for(auto &kv : info_keys())
    if(info.contains(kv.first) && !info[kv.first].is_null()) out[kv.second] = OJ::parse(info[kv.first].dump());
  if(!out.empty()) out["runway_months"] = runway(get(out, "total_cash"), get(out, "operating_cash_flow"));
  return out;
}
void employees_dated(OJ &rec, const std::string &source, double now) {
  if(!get(rec, "employees").is_null()) {
    rec["employees_as_of"] = now;
    rec["employees_from"] = source;
  }
}
bool float_fill_source(const OJ &rec) {
  OJ f = get(rec, "float_from");
  return f.is_string() && (f.get<std::string>() == "finviz_profile" || f.get<std::string>() == "shares_outstanding");
}
bool fill_only(const OJ &rec) { return rec.is_object() && !rec.contains("_from") && rec.contains("float_from"); }
void merge_into(OJ &nrec, const OJ &d) {
  for(auto it = d.begin(); it != d.end(); ++it) nrec[it.key()] = it.value();
}

// check.fam_fundamentals: the FAM cache row's facts (renamed), {} when there is none
OJ fam_fundamentals(const std::string &path) {
  OJ doc, out = OJ::object();
  if(!read_oj(path, doc) || !doc.is_object()) return out;
  OJ row = get(doc, "row");
  if(!row.is_object()) return out;
  static const std::vector<std::pair<const char *, const char *>> KEYS = {
      {"Cash_Runway_Months", "runway_months"}, {"Total_Cash", "total_cash"}, {"Operating_Cash_Flow", "operating_cash_flow"},
      {"Float_Shares", "float_shares"},        {"Short_Percent_Of_Float", "short_float"}, {"Market_Cap", "market_cap"},
      {"Employees", "employees"}};
  for(auto &kv : KEYS) {
    OJ v = get(row, kv.first);
    if(!v.is_null()) out[kv.second] = v;
  }
  return out;
}

std::string local_day(Ts t) {
  time_t tt = static_cast<time_t>(t);
  struct tm tmv;
  localtime_r(&tt, &tmv);
  char b[16];
  std::strftime(b, sizeof b, "%Y-%m-%d", &tmv);
  return b;
}
// the SIP gainers of the last `days` sessions (screeners/sip/gainers/history/<day>/*.json rows' Ticker), newest first
std::vector<std::string> recent_gainers(const FactsOptions &o, int days) {
  std::vector<std::string> out;
  if(days <= 0) return out;
  std::string root = pick(o, "screeners/sip/gainers/history"), today = local_day(o.now);
  if(root.empty()) return out;
  std::vector<std::string> dirs;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(root, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() == 10 && n[4] == '-' && n[7] == '-' && n <= today && e.is_directory(ec)) dirs.push_back(n);
  }
  std::sort(dirs.rbegin(), dirs.rend());
  if(dirs.size() > static_cast<size_t>(days)) dirs.resize(static_cast<size_t>(days));
  std::set<std::string> seen;
  for(auto &d : dirs) {
    std::vector<std::string> names;
    for(auto &e : fs::directory_iterator(root + "/" + d, ec)) {
      std::string n = e.path().filename().string();
      if(n.size() > 5 && n.compare(n.size() - 5, 5, ".json") == 0 && n[0] != '.') names.push_back(n);
    }
    std::sort(names.begin(), names.end());
    for(auto &n : names) {
      OJ doc;
      if(!read_oj(root + "/" + d + "/" + n, doc) || !doc.is_object()) continue;
      OJ rows = get(doc, "rows");
      if(!rows.is_array()) continue;
      for(auto &r : rows) {
        OJ t = get(r, "Ticker");
        if(!t.is_string()) continue;
        std::string s = f_upper(f_strip(t.get<std::string>()));
        if(!s.empty() && seen.insert(s).second) out.push_back(s);
      }
    }
  }
  return out;
}

std::string newest_in(const std::string &dir, const std::string &prefix, const std::string &suffix) {
  std::string best;
  double bt = -1;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() < prefix.size() + suffix.size() || n.rfind(prefix, 0) != 0 || n.compare(n.size() - suffix.size(), suffix.size(), suffix) != 0 ||
       n[0] == '.')
      continue;
    double t = mtime_of(e.path().string());
    if(t > bt) {
      bt = t;
      best = e.path().string();
    }
  }
  return best;
}

// the float fill: float_shares from the newest profile table for every listing with no float from a read, then a
// record's shares_outstanding where there is still none
J float_fill(const FactsOptions &o, OJ &cache, double now) {
  J st = {{"profile", ""}, {"profile_rows", 0}, {"finviz_new", 0}, {"finviz_updated", 0}, {"outstanding", 0}};
  std::string dir = pick(o, "var/stock_market_data");
  std::string path = dir.empty() ? "" : newest_in(dir, "finvizelite_profile_stock_table_", ".csv");
  double pt = path.empty() ? 0 : mtime_of(path);
  std::string text;
  if(!path.empty() && (o.profile_max_age_h <= 0 || now - pt < o.profile_max_age_h * 3600) && read_text(path, text)) {
    st["profile"] = fs::path(path).filename().string();
    auto rows = csv_rows(text);
    std::map<std::string, size_t> col;
    if(!rows.empty())
      for(size_t c = 0; c < rows[0].size(); c++) col[rows[0][c]] = c;
    if(col.count("Ticker") && col.count("Shares Float")) {
      size_t ct = col["Ticker"], cf = col["Shares Float"];
      for(size_t r = 1; r < rows.size(); r++) {
        const auto &row = rows[r];
        if(ct >= row.size() || cf >= row.size()) continue;
        std::string sym = f_upper(f_strip(row[ct]));
        if(sym.empty() || sym[0] == '^') continue;
        double v = parse_number(row[cf]);
        if(std::isnan(v) || !(v > 0)) continue;
        st["profile_rows"] = st["profile_rows"].get<int>() + 1;
        if(!cache.contains(sym) || !cache[sym].is_object()) cache[sym] = OJ::object();
        OJ &rec = cache[sym];
        OJ cur = get(rec, "float_shares");
        if(truthy(cur) && !float_fill_source(rec)) continue;   // a read's float stays
        bool fresh = !truthy(cur);
        rec["float_shares"] = v;
        rec["float_from"] = "finviz_profile";
        rec["float_as_of"] = pt;
        const char *k = fresh ? "finviz_new" : "finviz_updated";
        st[k] = st[k].get<int>() + 1;
      }
    }
  }
  for(auto it = cache.begin(); it != cache.end(); ++it) {
    OJ &rec = it.value();
    if(!rec.is_object()) continue;
    if(truthy(get(rec, "float_shares"))) {
      if(!rec.contains("float_from") && get(rec, "_from").is_string()) rec["float_from"] = rec["_from"];
      continue;
    }
    OJ so = get(rec, "shares_outstanding");
    if(!truthy(so) || !(fnum(so) > 0)) continue;
    rec["float_shares"] = fnum(so);   // an upper bound of the float, marked as such
    rec["float_from"] = "shares_outstanding";
    rec["float_as_of"] = truthy(get(rec, "_as_of")) ? rec["_as_of"] : OJ(now);
    st["outstanding"] = st["outstanding"].get<int>() + 1;
  }
  return st;
}

// the Finviz Elite table (var/osa_market_reader/finviz_info.csv): symbol -> its row
struct Table {
  std::vector<std::string> header;
  std::map<std::string, std::vector<std::string>> rows;
};
bool load_table(const FactsOptions &o, Table &t, std::string &why) {
  std::string p = pick(o, "var/osa_market_reader/finviz_info.csv");
  if(p.empty()) {
    why = "no Finviz Elite table (var/osa_market_reader/finviz_info.csv)";
    return false;
  }
  double age = static_cast<double>(o.now) - mtime_of(p);
  if(age > o.table_max_age_h * 3600) {
    why = "the Finviz Elite table is " + std::to_string(static_cast<long>(age / 3600)) + " h old (over " +
          std::to_string(static_cast<long>(o.table_max_age_h)) + " h)";
    return false;
  }
  std::string text;
  if(!read_text(p, text)) {
    why = "cannot read " + p;
    return false;
  }
  auto rows = csv_rows(text);
  if(rows.empty() || rows[0].empty() || rows[0][0] != "Ticker") {
    why = "no table in " + p + " (its first line is not the Ticker header)";
    return false;
  }
  t.header = rows[0];
  for(size_t i = 1; i < rows.size(); i++)
    if(!rows[i].empty()) t.rows[f_upper(f_strip(rows[i][0]))] = rows[i];
  return true;
}

}  // namespace

J finviz_info(const std::vector<std::string> &header, const std::vector<std::string> &row) {
  std::map<std::string, std::string> r;
  for(size_t i = 0; i < header.size() && i < row.size(); i++) r[header[i]] = row[i];
  J o = J::object();
  auto text = [&](const char *k, const char *col) {
    auto it = r.find(col);
    std::string v = it == r.end() ? "" : f_strip(it->second);
    if(!v.empty() && v != "-") o[k] = v;
  };
  auto num = [&](const char *col, double scale, double &out) {
    auto it = r.find(col);
    if(it == r.end()) return false;
    double v = parse_number(it->second);
    if(std::isnan(v)) return false;
    out = v * scale;
    return true;
  };
  auto count = [&](const char *k, const char *col, double scale) {
    double v;
    if(num(col, scale, v)) o[k] = static_cast<long long>(std::llround(v));
  };
  auto real = [&](const char *k, const char *col) {
    double v;
    if(num(col, 1.0, v)) o[k] = round_n(v, 6);
  };
  text("sector", "Sector");
  text("industry", "Industry");
  count("marketCap", "Market Cap", 1e6);
  count("sharesOutstanding", "Shares Outstanding", 1e6);
  count("floatShares", "Shares Float", 1e6);
  real("shortPercentOfFloat", "Short Float");
  count("averageVolume", "Average Volume", 1e3);
  count("fullTimeEmployees", "Employees", 1);
  // osa_prod: the last price and the 52-week high (the range's upper end), for the news hot list's price check and the
  // readers that want the distance to the high; the table is the market reader's, minutes old when it is read
  real("currentPrice", "Price");
  {
    auto it = r.find("52-Week Range");
    if(it != r.end()) {
      std::string v = f_strip(it->second);
      size_t dash = v.find(" - ");
      if(dash != std::string::npos) {
        double hi = parse_number(v.substr(dash + 3));
        if(!std::isnan(hi)) o["fiftyTwoWeekHigh"] = round_n(hi, 6);
      }
    }
  }
  double cash, sh;
  if(num("Cash/sh", 1.0, cash) && num("Shares Outstanding", 1e6, sh)) o["totalCash"] = static_cast<long long>(std::llround(cash * sh));
  return o;
}

OJ table_facts(const std::string &out, const std::string &in, const std::vector<std::string> &symbols, Ts now,
               double max_age_h, std::string *why) {
  FactsOptions o;
  o.out = out;
  o.in = in;
  o.now = now;
  o.table_max_age_h = max_age_h;
  Table t;
  std::string w;
  OJ res = OJ::object();
  if(!load_table(o, t, w)) {
    if(why) *why = w;
    return res;
  }
  for(const std::string &s0 : symbols) {
    std::string s = f_upper(f_strip(s0));
    auto it = t.rows.find(s);
    if(it == t.rows.end()) continue;
    OJ rec = record_of_info(finviz_info(t.header, it->second));
    if(rec.empty()) continue;
    rec["_from"] = "finviz_table";
    rec["_as_of"] = static_cast<double>(now);
    res[s] = rec;
  }
  return res;
}

FactsStats build_facts(const std::string &prod_data, const std::string &repo_dir, const FactsOptions &o) {
  FactsStats st;
  double now = static_cast<double>(o.now);
  // the chain first: the feeds-owner guard decides before anything is read or written
  data::ProvidersConfig pcfg;
  std::vector<std::string> perrs;
  if(!data::load_providers_file(data::providers_path(prod_data, repo_dir), pcfg, perrs)) {
    st.error = "etc/providers.json refused: " + (perrs.empty() ? "?" : perrs.front());
    return st;
  }
  data::ChainConfig cfg = pcfg.services["fundamentals"];
  cfg.service = "fundamentals_facts";   // its own status (services/fundamentals_facts)
  data::ProviderChain chain(cfg, prod_data);
  if(!data::read_feeds_owner(prod_data).osa()) {
    data::CycleReport r = chain.run(o.now, [](const data::ProviderSpec &) { return data::Attempt{false, "not asked"}; });
    st.held = true;
    st.level = data::level_name(r.level);
    st.error = data::kFeedsHeld;
    return st;
  }
  std::string fdir = o.out + "/news/facts", path = fdir + "/facts.json";
  std::error_code ec;
  fs::create_directories(fdir, ec);
  int lock = ::open((fdir + "/facts.lock").c_str(), O_WRONLY | O_CREAT | O_CLOEXEC, 0666);
  if(lock < 0 || ::flock(lock, LOCK_EX | LOCK_NB) != 0) {
    if(lock >= 0) ::close(lock);
    st.error = "another facts run is running (news/facts/facts.lock)";
    return st;
  }
  struct Closer {
    int fd;
    ~Closer() { ::close(fd); }
  } closer{lock};

  // the cache so far: the output root's, else the old OSA's (the first run after the hand-over starts from it)
  OJ cache = OJ::object();
  {
    OJ doc;
    if(read_oj(pick(o, "news/facts/facts.json"), doc) && doc.is_object() && get(doc, "symbols").is_object()) cache = doc["symbols"];
  }
  std::vector<std::string> symbols, gainers;
  bool have_symbols = !o.symbols.empty();
  if(!have_symbols) {
    gainers = recent_gainers(o, o.gainer_days);
    symbols = gainers;
    for(auto it = cache.begin(); it != cache.end(); ++it)
      if(!fill_only(it.value())) symbols.push_back(it.key());
    OJ w;
    if(read_oj(pick(o, "news/watch.json"), w) && w.is_object() && get(w, "symbols").is_object())
      for(auto it = w["symbols"].begin(); it != w["symbols"].end(); ++it) symbols.push_back(it.key());
  } else symbols = o.symbols;
  st.gainers = static_cast<int>(gainers.size());
  Table table;
  std::string table_why;
  bool table_ok = load_table(o, table, table_why);
  std::vector<std::string> syms;
  std::set<std::string> seen;
  for(auto &s0 : symbols) {
    if(s0.empty() || s0[0] == '^') continue;
    std::string s = f_upper(s0);
    if(seen.insert(s).second) syms.push_back(s);
  }
  if(o.runway_max_cap != 0) {   // large companies are left out (their market cap from the cache or the table)
    std::vector<std::string> small;
    for(auto &s : syms) {
      OJ cap = get(get(cache, s.c_str()), "market_cap");
      if(cap.is_null() && table_ok && table.rows.count(s)) {
        J info = finviz_info(table.header, table.rows[s]);
        if(info.contains("marketCap")) cap = info["marketCap"].get<double>();
      }
      if(!cap.is_null() && fnum(cap) >= o.runway_max_cap) st.large++;
      else small.push_back(s);
    }
    syms = small;
  }
  if(o.max_symbols >= 0 && static_cast<size_t>(o.max_symbols) < syms.size()) syms.resize(static_cast<size_t>(o.max_symbols));
  st.symbols = static_cast<int>(syms.size());
  std::vector<std::string> stale;
  for(auto &s : syms) {
    OJ asof = get(get(cache, s.c_str()), "_as_of");
    double a = truthy(asof) ? fnum(asof) : 0.0;
    if(o.fresh_hours == 0 || now - a >= o.fresh_hours * 3600) stale.push_back(s);
  }
  st.fresh = static_cast<int>(syms.size() - stale.size());
  std::vector<std::string> to_read;
  std::string famd = pick(o, "var/osa_fam/fundamentals");
  for(auto &s : stale) {
    std::string fam = famd.empty() ? "" : famd + "/" + s + ".json";
    double mt = fam.empty() ? -1 : mtime_of(fam);
    if(mt >= 0 && now - mt < o.fam_max_age_h * 3600) {
      OJ rec = fam_fundamentals(fam);
      if(!rec.empty()) {
        OJ nrec = cache.contains(s) && cache[s].is_object() ? cache[s] : OJ::object();
        employees_dated(rec, "fam", now);
        merge_into(nrec, rec);
        if(!get(rec, "float_shares").is_null()) {
          nrec["float_from"] = "fam";
          nrec["float_as_of"] = now;
        }
        nrec["_from"] = "fam";
        nrec["_as_of"] = now;
        cache[s] = nrec;
        st.fam++;
        continue;
      }
    }
    to_read.push_back(s);
  }
  // the reads through the provider chain (one cycle: the paid table first)
  if(!to_read.empty()) {
    data::CycleReport r = chain.run(o.now, [&](const data::ProviderSpec &p) {
      if(p.name != "finviz_elite") return data::Attempt{false, "no reader for provider " + p.name + " in this build"};
      if(!table_ok) return data::Attempt{false, table_why};
      for(auto &s : to_read) {
        auto it = table.rows.find(s);
        OJ rec = it == table.rows.end() ? OJ::object() : record_of_info(finviz_info(table.header, it->second));
        if(rec.empty()) {
          st.failed++;
          continue;
        }
        OJ nrec = cache.contains(s) && cache[s].is_object() ? cache[s] : OJ::object();
        employees_dated(rec, "yahoo", now);
        merge_into(nrec, rec);
        if(!get(rec, "float_shares").is_null()) {
          nrec["float_from"] = "yahoo";   // the old OSA's name for its info read (Finviz Elite first), kept for its readers
          nrec["float_as_of"] = now;
        }
        nrec["_from"] = "yahoo";
        nrec["_as_of"] = now;
        nrec["source"] = p.name;          // osa_prod: every record names the provider that answered
        cache[s] = nrec;
        st.read++;
      }
      return data::Attempt{true, ""};
    });
    st.provider = r.provider;
    st.level = data::level_name(r.level);
    if(!r.ok) st.failed = static_cast<int>(to_read.size());
  } else st.level = "PASS";
  if(o.float_fill) {
    st.float_fill = float_fill(o, cache, now);
    for(auto it = cache.begin(); it != cache.end(); ++it)
      if(truthy(get(it.value(), "float_shares"))) st.with_float++;
    st.cached = static_cast<int>(cache.size());
  }
  OJ doc = OJ::object();
  doc["updated"] = now;
  doc["symbols"] = cache;
  std::string why;
  if(!atomic_write(path, newscal::py_dumps(doc, false), &why)) {
    st.error = "cannot write " + path + ": " + why;
    return st;
  }
  st.written = true;
  return st;
}

int facts_main(int argc, char **argv, const char *repo_dir) {
  const char *USAGE =
      "usage: osa_services news facts [--live] [--now T] [--symbols A,B] [--max N] [--fresh-hours H] [--gainer-days N]\n"
      "                            [--runway-max-cap C] [--fam-max-age-hours H] [--table-max-age-hours H]\n"
      "                            [--profile-max-age-hours H] [--float-fill 0|1] [--out DIR] [--in DIR]\n";
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services news facts: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  FactsOptions o;
  o.now = static_cast<Ts>(std::time(nullptr));
  o.in = env("OSA_DATA");
  bool live = false, out_given = false;
  auto number = [&](const std::string &s, double &d) {
    char *e = nullptr;
    d = std::strtod(s.c_str(), &e);
    return !s.empty() && !*e;
  };
  for(int i = 0; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> const char * { return i + 1 < argc ? argv[++i] : nullptr; };
    double d = 0;
    if(a == "--live") live = true;
    else if(a == "--now" || a == "--symbols" || a == "--max" || a == "--fresh-hours" || a == "--gainer-days" || a == "--runway-max-cap" ||
            a == "--fam-max-age-hours" || a == "--table-max-age-hours" || a == "--profile-max-age-hours" || a == "--float-fill" ||
            a == "--out" || a == "--in") {
      const char *v = val();
      if(!v) {
        std::cerr << USAGE;
        return 64;
      }
      std::string s = v;
      if(a == "--symbols") {
        std::stringstream ss(s);
        std::string w;
        while(std::getline(ss, w, ','))
          if(!f_strip(w).empty()) o.symbols.push_back(f_strip(w));
        continue;
      }
      if(a == "--out") {
        o.out = s;
        out_given = true;
        continue;
      }
      if(a == "--in") {
        o.in = s;
        continue;
      }
      if(a == "--now") {
        Ts t;
        if(number(s, d)) o.now = static_cast<Ts>(d);
        else if(cal::parse_time(s, t)) o.now = t;
        else {
          std::cerr << USAGE;
          return 64;
        }
        continue;
      }
      if(!number(s, d) || d < 0) {
        std::cerr << USAGE;
        return 64;
      }
      if(a == "--max") o.max_symbols = static_cast<int>(d);
      else if(a == "--fresh-hours") o.fresh_hours = d;
      else if(a == "--gainer-days") o.gainer_days = static_cast<int>(d);
      else if(a == "--runway-max-cap") o.runway_max_cap = d;
      else if(a == "--fam-max-age-hours") o.fam_max_age_h = d;
      else if(a == "--table-max-age-hours") o.table_max_age_h = d;
      else if(a == "--profile-max-age-hours") o.profile_max_age_h = d;
      else if(a == "--float-fill") o.float_fill = d != 0;
    } else {
      std::cerr << USAGE;
      return 64;
    }
  }
  std::string jobs = prod_root + "/etc/jobs.json";
  J probe;
  if(!read_json(jobs, probe)) jobs = std::string(repo_dir) + "/etc/jobs.json";
  if(!out_given && (!live || !job_enabled(jobs, "news_facts"))) {
    std::cerr << "news facts is disabled: it needs --live and the job news_facts enabled in " << jobs
              << " (the job stays disabled until the owner's takeover), or --out DIR for a test\n";
    return 2;
  }
  OutputRoot root = read_output_root(prod_root);
  if(o.out.empty()) o.out = root.root;
  std::string home = env("HOME");
  if(!output_allowed(prod_root, o.out, o.in) || !output_allowed(prod_root, o.out, env("OSA_DATA")) ||
     (!home.empty() && !output_allowed(prod_root, o.out, home + "/osa_data"))) {
    std::cerr << "osa_services news facts: refused: " << o.out << " is the old OSA's data and the takeover has not handed it over\n";
    return 2;
  }
  FactsStats st = build_facts(prod_root, repo_dir, o);
  if(st.held) {
    std::cerr << "news facts refused: " << data::kFeedsHeld << " (status " << st.level << ")\n";
    return 2;
  }
  J ff = st.float_fill.is_null() ? J() : st.float_fill;
  std::cout << J{{"symbols", st.symbols}, {"gainers", st.gainers}, {"large", st.large}, {"fresh", st.fresh}, {"fam", st.fam},
                 {"read", st.read}, {"failed", st.failed}, {"provider", st.provider}, {"level", st.level},
                 {"with_float", st.with_float}, {"cached", st.cached}, {"float_fill", ff}, {"written", st.written},
                 {"error", st.error}}
                   .dump()
            << "\n";
  if(!st.error.empty() && st.error.find("another facts run") != std::string::npos) return 3;
  return st.written ? 0 : 1;
}

}  // namespace osa::news
