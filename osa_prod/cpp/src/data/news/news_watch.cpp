// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_watch.h"

#include <sys/stat.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <tuple>

#include "calendar.h"
#include "json_io.h"
#include "news_alert.h"
#include "news_hot.h"
#include "news_source.h"
#include "settings.h"

namespace osa::news {

namespace fs = std::filesystem;

namespace {

// the old OSA watch::ok: a ticker as the lists write it, upper case, ^[A-Z][A-Z0-9.-]{0,9}$; "" when not one
std::string ok(const std::string &raw) {
  static const std::regex sym(R"(^[A-Z][A-Z0-9.\-]{0,9}$)");
  std::string s = upper(strip(raw));
  return !s.empty() && std::regex_match(s, sym) ? s : std::string();
}

// One CSV record per line, quoted fields (pandas writes a quote only around a field with a comma, quote or newline)
std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> row;
  std::string cell;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    any = true;
    if(q) {
      if(c == '"' && i + 1 < text.size() && text[i + 1] == '"') cell += text[++i];
      else if(c == '"') q = false;
      else cell += c;
    } else if(c == '"') q = true;
    else if(c == ',') {
      row.push_back(cell);
      cell.clear();
    } else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      row.push_back(cell);
      rows.push_back(row);
      row.clear();
      cell.clear();
      any = false;
    } else cell += c;
  }
  if(any) {
    row.push_back(cell);
    rows.push_back(row);
  }
  return rows;
}

// the Ticker (else Symbol) column of a CSV list, in file order; limit 0 = all
std::vector<std::string> csv_tickers(const std::string &path, size_t limit = 0) {
  std::string text;
  std::vector<std::string> out;
  if(!read_text(path, text)) return out;
  auto rows = csv_rows(text);
  if(rows.empty()) return out;
  int col = -1, alt = -1;
  for(size_t c = 0; c < rows[0].size(); c++) {
    if(rows[0][c] == "Ticker") col = static_cast<int>(c);
    if(rows[0][c] == "Symbol") alt = static_cast<int>(c);
  }
  for(size_t r = 1; r < rows.size(); r++) {
    std::string t = col >= 0 && static_cast<size_t>(col) < rows[r].size() ? rows[r][col] : "";
    if(t.empty() && alt >= 0 && static_cast<size_t>(alt) < rows[r].size()) t = rows[r][alt];
    std::string s = ok(t);
    if(!s.empty()) out.push_back(s);
  }
  if(limit && out.size() > limit) out.resize(limit);
  return out;
}

std::vector<std::string> dir_names(const std::string &dir) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(!n.empty() && n[0] != '.') out.push_back(n);
  }
  std::sort(out.begin(), out.end());
  return out;
}

void add_unique(std::vector<std::string> &v, const std::string &s) {
  if(!s.empty() && std::find(v.begin(), v.end(), s) == v.end()) v.push_back(s);
}

// A236: the staleness guard. A watch-list source is a file osa_prod's jobs rewrite every trading day; one whose last write is
// more than kWatchMaxTradingDays trading days before now (osa calendar) is skipped and listed in "skipped", and a
// required one that is missing is too (write_watch_input raises the alerts). Never used silently.
struct Guard {
  std::string root;
  Ts now;
  int max_days;
  OJ skipped = OJ::array();
  OJ used = OJ::array();

  // true when the file may be read; rel is its path under the root (the alert key's source)
  bool ok(const std::string &rel, bool required) {
    std::string path = root + "/" + rel;
    struct stat st;
    if(::stat(path.c_str(), &st) != 0) {
      if(required) skipped.push_back(OJ{{"source", rel}, {"why", "missing"}});
      return false;
    }
    cal::Date from = cal::to_et(static_cast<Ts>(st.st_mtime)).date, to = cal::to_et(now).date;
    int age = watch_trading_days(from, to);
    if(age > max_days) {
      skipped.push_back(OJ{{"source", rel}, {"why", "stale"}, {"modified", cal::iso(from)}, {"trading_days", age}});
      return false;
    }
    used.push_back(rel);
    return true;
  }
  std::vector<std::string> csv(const std::string &rel, bool required, size_t limit = 0) {
    return ok(rel, required) ? csv_tickers(root + "/" + rel, limit) : std::vector<std::string>();
  }
};

// the osa_core of each enabled osa_prod SIP core ($OSA_PROD_DATA/cores/*/core.json: enabled, not a hold model, osa_core set:
// the cores whose own lists sip_core_lists writes); known false when osa_prod has no core.json at all
std::set<std::string> enabled_sip_osa_cores(const std::string &prod_data, bool &known) {
  std::set<std::string> out;
  known = false;
  for(const auto &n : dir_names(prod_data + "/cores")) {
    std::string p = prod_data + "/cores/" + n + "/core.json";
    std::error_code ec;
    if(!fs::is_regular_file(p, ec)) continue;
    known = true;
    J j;
    if(!read_json(p, j)) continue;
    CoreConfig cfg;
    std::vector<std::string> errs;
    if(!load_core_config(j, cfg, errs) || !cfg.enabled || is_hold_model(cfg.model) || cfg.osa_core.empty()) continue;
    out.insert(cfg.osa_core);
  }
  return out;
}

// the tickers of one ledger folder's day files (<day>.jsonl and <day>_short.jsonl)
void ledger_dir(const std::string &trading, const std::string &day, std::vector<std::string> &out) {
  for(const auto &api : dir_names(trading))
    for(const auto &mode : dir_names(trading + "/" + api))
      for(const char *suffix : {".jsonl", "_short.jsonl"}) {
        std::ifstream in(trading + "/" + api + "/" + mode + "/" + day + suffix);
        std::string line;
        while(in && std::getline(in, line)) {
          if(line.find("\"ticker\"") == std::string::npos) continue;
          J j = J::parse(line, nullptr, false);
          if(j.is_discarded() || !j.is_object()) continue;
          const J *t = j.contains("ticker") ? &j["ticker"] : nullptr;
          if(!t && j.contains("intent") && j["intent"].is_object() && j["intent"].contains("ticker")) t = &j["intent"]["ticker"];
          if(t && t->is_string()) add_unique(out, ok(t->get<std::string>()));
        }
      }
}

std::vector<std::string> ledger_tickers(const std::string &root, const std::string &day) {
  std::vector<std::string> out;
  ledger_dir(root + "/trading", day, out);
  for(const auto &core : dir_names(root + "/cores")) ledger_dir(root + "/cores/" + core + "/trading", day, out);
  return out;
}

std::vector<std::string> mover_tickers(const std::string &root, const std::string &day, Guard &g) {
  std::vector<std::string> out;
  for(const auto &kv : hot::fired_from(root + "/news/hot/pm_triggers.jsonl", day)) add_unique(out, ok(kv.first));   // today's lines only
  J r;
  if(g.ok("news/hot/runners.json", false) && read_json(root + "/news/hot/runners.json", r) && r.is_object() && r.contains("runners") && r["runners"].is_array()) {
    for(const auto &x : r["runners"])
      if(x.is_object() && x.contains("Ticker") && x["Ticker"].is_string()) add_unique(out, ok(x["Ticker"].get<std::string>()));
  }
  return out;
}

std::vector<std::string> watchlist_file(const std::string &path) {
  std::vector<std::string> out;
  std::ifstream in(path);
  std::string line;
  static const std::regex split(R"([\s,]+)");
  while(in && std::getline(in, line)) {
    line = line.substr(0, line.find('#'));
    for(std::sregex_token_iterator it(line.begin(), line.end(), split, -1), end; it != end; ++it) add_unique(out, ok(*it));
  }
  return out;
}

std::vector<std::string> hold_tickers(const std::string &root, Guard &g) {
  std::vector<std::string> out;
  for(const std::string m : {"tam", "fam"}) {
    std::string rel = "screeners/" + m + "/reports/", reports = root + "/" + rel;
    J doc;
    if(g.ok(rel + m + "_summary.json", true) && read_json(reports + m + "_summary.json", doc) && doc.is_object() && doc.contains("top10") && doc["top10"].is_array())
      for(const auto &t : doc["top10"])
        if(t.is_string()) add_unique(out, ok(t.get<std::string>()));
    if(g.ok(rel + m + "_plans.json", true) && read_json(reports + m + "_plans.json", doc) && doc.is_object() && doc.contains("active")) {
      const J &act = doc["active"];
      if(act.is_object())
        for(auto it = act.begin(); it != act.end(); ++it) add_unique(out, ok(it.key()));
      else if(act.is_array())
        for(const auto &t : act)
          if(t.is_string()) add_unique(out, ok(t.get<std::string>()));
    }
  }
  for(const auto &p : dir_names(root + "/profiles"))
    for(const auto &f : dir_names(root + "/profiles/" + p + "/watchlists"))
      if(f.size() > 4 && f.compare(f.size() - 4, 4, ".txt") == 0)
        for(const auto &s : watchlist_file(root + "/profiles/" + p + "/watchlists/" + f)) add_unique(out, s);
  return out;
}

// the symbols the market wide sources named since `since`, newest first
std::vector<std::string> named_tickers(const std::string &prod_data, Ts now, Ts since) {
  std::set<std::string> wide;
  for(const auto &n : source_names()) {
    auto src = make_source(n);
    if(src && src->kind() == SourceKind::MarketWide) wide.insert(n);
  }
  std::map<std::string, Ts> when;
  std::set<std::string> days = {et_day(since), et_day(now)};
  for(const auto &day : days) {
    std::ifstream in(prod_data + "/news/items/" + day + ".jsonl");
    std::string line;
    while(in && std::getline(in, line)) {
      size_t a = line.find("\"api\":\"");
      if(a == std::string::npos) continue;
      size_t b = line.find('"', a + 7);
      if(b == std::string::npos || !wide.count(line.substr(a + 7, b - a - 7))) continue;
      Item it;
      if(!from_line(line, it) || it.time < since) continue;
      Ts t = std::max(it.time, it.fetched);
      for(const auto &s : it.symbols) {
        std::string x = ok(s);
        if(!x.empty() && t > when[x]) when[x] = t;
      }
    }
  }
  std::vector<std::pair<Ts, std::string>> v;
  for(const auto &kv : when) v.push_back({kv.second, kv.first});
  std::stable_sort(v.begin(), v.end(), [](const auto &x, const auto &y) { return x.first > y.first; });
  std::vector<std::string> out;
  for(const auto &p : v) out.push_back(p.second);
  return out;
}

}  // namespace

int watch_trading_days(const cal::Date &from, const cal::Date &to) {
  int n = 0;
  long a = cal::days_from_civil(from), b = cal::days_from_civil(to);
  for(long z = a + 1; z <= b && n <= 1000; z++)
    if(cal::is_trading_day(cal::civil_from_days(z))) n++;
  return n;
}

OJ build_watch(const std::string &out_root, const std::string &prod_data, Ts now, const WatchSettings &s) {
  std::string day = et_day(now);
  const std::string sip = "screeners/sip/reports/";
  Guard g{out_root, now, s.max_trading_days};
  std::vector<std::tuple<int, std::string, std::vector<std::string>>> groups;
  groups.emplace_back(0, "trader", ledger_tickers(out_root, day));
  groups.emplace_back(0, "1-min movers", mover_tickers(out_root, day, g));
  // the SIP lists osa_prod's SIP run writes now (A236: the old OSA's sip_top10.csv, last written 2026-10-16, is no longer read;
  // the *_derived copies of A226 are not read: the full files are)
  std::vector<std::string> lists, movers;
  for(const char *f : {"sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv", "sip_daytrade_top10_post.csv", "sip_daytrade_top10.csv"})
    for(const auto &t : g.csv(sip + f, true)) add_unique(lists, t);
  // each core's own day list: the enabled osa_prod SIP cores' (a list a core osa_prod does not run is not a source; with no
  // core.json under $OSA_PROD_DATA/cores every core folder of the output root, none required)
  bool known = false;
  std::set<std::string> enabled = enabled_sip_osa_cores(prod_data, known);
  std::vector<std::string> core_names;
  if(known) core_names.assign(enabled.begin(), enabled.end());
  else core_names = dir_names(out_root + "/cores");
  for(const auto &core : core_names)
    for(const auto &t : g.csv("cores/" + core + "/" + sip + "sip_daytrade_top10.csv", known)) add_unique(lists, t);
  groups.emplace_back(1, "SIP lists", lists);
  for(const char *f : {"sip_movers_pre.csv", "sip_movers_regular.csv", "sip_movers_post.csv"})
    for(const auto &t : g.csv(sip + f, true, static_cast<size_t>(std::max(0, s.movers_per_file)))) add_unique(movers, t);
  groups.emplace_back(2, "SIP movers", movers);
  groups.emplace_back(3, "TAM/FAM", hold_tickers(out_root, g));
  groups.emplace_back(4, "SIP candidates", g.csv(sip + "sip_candidates.csv", true));

  OJ syms = OJ::object();
  OJ counts = OJ::object();
  auto add = [&](int tier, const std::string &name, const std::string &sym) {
    if(!syms.contains(sym)) syms[sym] = OJ{{"tier", tier}, {"sources", OJ::array()}};
    OJ &rec = syms[sym];
    rec["tier"] = std::min(rec["tier"].get<int>(), tier);
    if(std::find(rec["sources"].begin(), rec["sources"].end(), OJ(name)) == rec["sources"].end()) rec["sources"].push_back(name);
  };
  for(const auto &g : groups) {
    counts[std::get<1>(g)] = std::get<2>(g).size();
    for(const auto &sym : std::get<2>(g)) add(std::get<0>(g), std::get<1>(g), sym);
  }
  // named by feeds: only symbols no group above has (the old OSA's named_ kept those), newest first, max_named
  int named = 0;
  for(const auto &sym : named_tickers(prod_data, now, now - static_cast<Ts>(s.named_keep_hours) * 3600)) {
    if(syms.contains(sym)) {
      add(5, "named by feeds", sym);
      continue;
    }
    if(named >= s.max_named) continue;
    named++;
    add(5, "named by feeds", sym);
  }
  counts["named by feeds"] = named;
  return OJ{{"schema", "news_watch_input/1"}, {"updated", static_cast<double>(now)}, {"root", out_root},
            {"symbols", syms}, {"counts", counts}, {"sources_used", g.used}, {"skipped", g.skipped}};
}

std::string watch_input_path(const std::string &prod_data) { return prod_data + "/news/watch_input.json"; }

int raise_watch_alerts(const std::string &prod_data, const OJ &doc, Ts now) {
  int n = 0;
  if(!doc.is_object() || !doc.contains("skipped") || !doc["skipped"].is_array()) return 0;
  std::string day = et_day(now);
  for(const auto &k : doc["skipped"]) {
    std::string src = k.value("source", ""), why = k.value("why", "");
    if(src.empty()) continue;
    bool stale = why == "stale";
    std::string text = "news watch list: " + src + (stale ? " last written " + k.value("modified", "?") + ", " +
                                                                std::to_string(k.value("trading_days", 0)) + " trading days ago (more than " +
                                                                std::to_string(WatchSettings{}.max_trading_days) + "): skipped"
                                                          : " is missing: skipped");
    if(raise_alert(prod_data, now, std::string(stale ? "watch_source_stale:" : "watch_source_missing:") + src + ":" + day, "warn", text, 1)) n++;
  }
  return n;
}

bool write_watch_input(const std::string &out_root, const std::string &prod_data, Ts now, std::string *why, size_t *symbols) {
  OJ doc = build_watch(out_root, prod_data, now);
  if(symbols) *symbols = doc["symbols"].size();
  raise_watch_alerts(prod_data, doc, now);
  std::error_code ec;
  fs::create_directories(prod_data + "/news", ec);
  return atomic_write(watch_input_path(prod_data), doc.dump(-1, ' ', true, OJ::error_handler_t::replace) + "\n", why);
}

std::string ensure_watch_input(const std::string &out_root, const std::string &prod_data, Ts now, int max_age_sec) {
  std::string path = watch_input_path(prod_data);
  struct stat st;
  bool fresh = ::stat(path.c_str(), &st) == 0 && now - static_cast<Ts>(st.st_mtime) < max_age_sec;
  if(!fresh) write_watch_input(out_root, prod_data, now);
  return path;
}

}  // namespace osa::news
