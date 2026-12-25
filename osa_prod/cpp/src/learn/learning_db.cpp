// SPDX-License-Identifier: GPL-3.0-or-later
#include "learning_db.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <set>
#include <sstream>

#include "ai_learning.h"
#include "json_get.h"
#include "market_source.h"
#include "record_db.h"
#include "trade_memory.h"
#include "types.h"

namespace fs = std::filesystem;

namespace osa {

namespace {

bool fail(std::string *why, const std::string &s) {
  if(why) *why = s;
  return false;
}

std::string str(const J &o, const char *k) {
  auto it = o.find(k);
  return it != o.end() && it->is_string() ? it->get<std::string>() : "";
}

double number(const J &o, const char *k) {
  auto it = o.find(k);
  return it != o.end() && it->is_number() ? it->get<double>() : NAN;
}

std::string hex(uint64_t v) {
  char b[24];
  std::snprintf(b, sizeof(b), "%016llx", static_cast<unsigned long long>(v));
  return b;
}

std::string csv(const std::string &s) {
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string out = "\"";
  for(char c : s) {
    if(c == '\r' || c == '\n') c = ' ';
    if(c == '"') out += '"';
    out += c;
  }
  return out + "\"";
}

std::string cell(double v, int places) {
  if(!std::isfinite(v)) return "";
  char b[64];
  std::snprintf(b, sizeof(b), "%.*f", places, v);
  return b;
}

// one run of the store: what it holds, and the adding
struct Store {
  RecordDb db;
  std::set<std::string> keys;
  std::map<std::string, std::map<std::string, std::string>> rules;   // name -> "<ET time>|<hash>" -> key
  std::string error;
  explicit Store(const std::string &dir) : db(dir) {}

  void index(const std::string &key) {
    keys.insert(key);
    if(key.rfind("rules|", 0) != 0) return;
    const size_t a = key.find('|', 6);
    if(a != std::string::npos) rules[key.substr(6, a - 6)][key.substr(a + 1)] = key;
  }
  bool load() {
    std::vector<DbRecord> all;
    DbState st;
    if(!db.state(st, &error)) return false;
    if(st.exists && !db.read_all(all, &error)) return false;
    for(const DbRecord &r : all) index(r.key);
    return true;
  }
  // true: stored now
  bool add(const std::string &key, const J &body) {
    if(!error.empty() || keys.count(key)) return false;
    std::string why;
    const RecordDb::Put p = db.put(key, body.dump(), &why);
    if(p == RecordDb::Put::Failed) {
      error = why.empty() ? "the store refused " + key : why;
      return false;
    }
    index(key);
    return p == RecordDb::Put::Added;
  }
  // the rules `name` had at that time ("": none known)
  std::string rules_at(const std::string &name, Ts t) const {
    auto n = rules.find(name);
    if(n == rules.end()) return "";
    auto it = n->second.upper_bound(cal::et_iso(t) + "|~");
    return it == n->second.begin() ? "" : std::prev(it)->second;
  }
  bool add_rules(const std::string &name, Ts from, J what) {
    what.erase("description");
    const std::string hash = hex(fnv64(what.dump())), before = rules_at(name, from);
    if(!before.empty() && before.size() > hash.size() && before.compare(before.size() - hash.size(), hash.size(), hash) == 0) return false;
    return add("rules|" + name + "|" + cal::et_iso(from) + "|" + hash,
               J{{"type", "rules"}, {"name", name}, {"from", cal::et_iso(from)}, {"hash", hash}, {"settings", std::move(what)}, {"source", "osa"}});
  }
};

struct Seen {
  double score = NAN;
  std::string state;
};

struct Pick {
  Ts time = 0;
  std::string screener, symbol, side;
  J row;
};

// A list row of a core's inputs (dollars, not price units)
J pick_row(const J &x) {
  J o = J::object();
  for(const char *k : {"buy", "stop", "t1", "t2"}) {
    const double v = number(x, k);
    if(std::isfinite(v) && v > 0) o[k] = dollars(static_cast<Px>(v));
  }
  for(const char *k : {"score", "change", "rvol", "atr_pct", "rr", "catalyst", "reference_price"}) {
    const double v = number(x, k);
    if(std::isfinite(v)) o[k] = v;
  }
  for(const char *k : {"entry_state", "entry_style", "direction"})
    if(!str(x, k).empty()) o[k] = str(x, k);
  return o;
}

// The screener whose list a core trades: named in its settings when they name one, else the rules screener
std::string screener_of(const J &core) {
  const std::string s = str(core, "screener");
  return s.empty() ? "rules" : s;
}

std::vector<std::string> folders(const fs::path &dir) {
  std::vector<std::string> v;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec))
    if(e.is_directory(ec)) v.push_back(e.path().filename().string());
  std::sort(v.begin(), v.end());
  return v;
}

struct Lines {
  LearnCount &n;
  std::vector<J> read(const fs::path &p) {
    std::error_code ec;
    if(!fs::exists(p, ec)) return {};
    int bad = 0;
    std::vector<J> v = read_jsonl(p.string(), &bad);
    n.bad_lines += bad;
    return v;
  }
};

// The day's 1 minute bars of each stock, read once
struct DayBars {
  fs::path dir;   // empty: no outcomes
  std::map<std::string, std::vector<Bar>> have;
  std::set<std::string> missing;   // stocks asked for with no bar from that moment on
  const std::vector<Bar> &of(const std::string &symbol) {
    auto it = have.find(symbol);
    if(it != have.end()) return it->second;
    J j;
    return have[symbol] = !dir.empty() && read_json((dir / (symbol + ".json")).string(), j) ? parse_bars(j) : std::vector<Bar>();
  }
};

// Entries a core refused, to look at when the day is over
struct Refusal {
  std::string core, symbol, why;
  Ts at = 0;
  J levels;
  double max_risk = NAN;   // the core's max_risk_per_trade then (x short_size_factor for a short), NAN: not in its settings
  bool waited = false;     // a stock that waited on this reason and was never placed that day
};

// The kind of reason of a refusal: a wait never placed is marked, apart from the refusals of the same filter
std::string refused_kind(const std::string &why, bool waited) { return waited ? "waiting: " + reason_kind(why) : reason_kind(why); }

// The dollars a core risks on one trade, from its settings (core.json "settings"): NAN when they do not name it
double risk_of(const J &core, bool is_short) {
  if(!core.is_object() || !core.contains("settings") || !core["settings"].is_object()) return NAN;
  const double risk = number(core["settings"], "max_risk_per_trade"), f = number(core["settings"], "short_size_factor");
  if(!std::isfinite(risk) || risk <= 0) return NAN;
  return is_short && std::isfinite(f) && f > 0 ? risk * f : risk;
}

void add_decision(Store &s, LearnCount &n, const std::string &core, const std::string &day, const std::string &symbol, const std::string &result,
                  const std::string &why, Ts at, const J &more) {
  if(symbol.empty() || result.empty()) return;
  J b{{"type", "decision"}, {"core", core}, {"day", day}, {"symbol", symbol}, {"result", result}, {"time", cal::et_iso(at)}, {"source", "osa"}};
  if(!why.empty()) b["why"] = cut_text(why, 400);
  const std::string r = s.rules_at(core, at);
  if(!r.empty()) b["rules"] = r;
  for(auto it = more.begin(); it != more.end(); ++it) b[it.key()] = it.value();
  if(s.add("decision|" + core + "|" + day + "|" + symbol + "|" + result + "|" + reason_kind(why), b)) n.decisions++;
}

void day_core(Store &s, LearnCount &n, const fs::path &dir, const std::string &core, const cal::Date &day, std::vector<Pick> &picks, std::vector<Refusal> &refused) {
  const std::string d = cal::iso(day);
  Lines in{n};
  std::string screener = "rules";
  std::map<std::string, std::map<Ts, J>> rows;   // the core's list rows by stock, for the levels a decision was made on
  std::map<Ts, J> configs;                         // the core's settings from each time they were set
  for(const J &r : in.read(dir / "inputs.jsonl")) {
    if(!r.is_object()) continue;
    const std::string type = str(r, "type");
    if((type == "config_start" || type == "config") && r.contains("core") && r["core"].is_object()) {
      const double m = number(r, "m");
      const Ts from = cal::from_et(day, type == "config" && std::isfinite(m) ? static_cast<int>(m) : 0);
      if(s.add_rules(core, from, r["core"])) n.rules++;
      configs[from] = r["core"];
      screener = screener_of(r["core"]);
    }
    if(!r.contains("rows") || !r["rows"].is_array()) continue;
    for(const J &x : r["rows"]) {
      if(!x.is_object() || str(x, "ticker").empty() || !x.contains("time") || !x["time"].is_number()) continue;
      Pick p;
      p.time = x["time"].get<Ts>();
      p.symbol = str(x, "ticker");
      p.side = str(x, "side") == "short" ? "short" : "long";
      p.screener = screener;
      p.row = pick_row(x);
      rows[p.symbol][p.time] = p.row;
      rows[p.symbol][p.time]["side"] = p.side;
      picks.push_back(std::move(p));
    }
  }
  struct Wait {
    std::string last;   // the stock's last result of the day
    bool placed = false, have = false;
    Refusal first;      // its first wait with levels
  };
  std::map<std::string, Wait> waits;
  for(const J &r : in.read(dir / "decisions.jsonl")) {
    if(!r.is_object()) continue;
    Ts at = 0;
    std::string result = str(r, "result"), type = str(r, "type");
    if(str(r, "action") == "entry_expired") result = "expired";
    if(type == "manual") result = "manual";
    else if(!type.empty()) continue;   // checks and shadow notes: the result line of the same stock says what was done
    if(result.empty() || !cal::parse_time(str(r, "time"), at)) continue;
    J more = J::object();
    auto l = rows.find(str(r, "symbol"));
    if(l != rows.end()) {
      auto it = l->second.upper_bound(at);
      if(it != l->second.begin()) more["levels"] = std::prev(it)->second;
    }
    const std::string why = str(r, "why").empty() ? str(r, "reason") : str(r, "why");
    add_decision(s, n, core, d, str(r, "symbol"), result, why, at, more);
    if(str(r, "symbol").empty()) continue;
    auto risk = [&] {
      auto c = configs.upper_bound(at);
      return c == configs.begin() ? NAN : risk_of(std::prev(c)->second, str(more["levels"], "side") == "short");
    };
    if(result == "refused" && more.contains("levels")) refused.push_back({core, str(r, "symbol"), why, at, more["levels"], risk()});
    Wait &w = waits[str(r, "symbol")];
    w.last = result;
    w.placed = w.placed || result == "placed";
    if(result == "waiting" && !w.have && more.contains("levels")) {
      w.first = Refusal{core, str(r, "symbol"), why, at, more["levels"], risk(), true};
      w.have = true;
    }
  }
  // a stock that waited and was never placed was in effect refused by the reason of its first wait, however its day ended
  // (still waiting, expired, dropped, none); not when it ended refused (scored as that refusal) or manual
  for(const auto &w : waits)
    if(w.second.have && !w.second.placed && w.second.last != "refused" && w.second.last != "manual") refused.push_back(w.second.first);
}

void hold_core(Store &s, LearnCount &n, const fs::path &dir, const std::string &core, const cal::Date &day, Ts now) {
  J c;
  if(read_json((dir / "core.json").string(), c) && c.is_object() && s.add_rules(core, now, c)) n.rules++;
  const std::string d = cal::iso(day);
  Lines in{n};
  for(const J &r : in.read(dir / "hold" / "journal.jsonl")) {
    Ts at = 0;
    if(!r.is_object() || str(r, "time").rfind(d, 0) != 0 || !cal::parse_time(str(r, "time"), at)) continue;
    const std::string type = str(r, "type"), leg = str(r, "leg");
    if(type != "refused" && !(type == "order" && leg == "e")) continue;
    J more = J::object();
    for(const char *k : {"plan_id", "side", "limit", "qty"})
      if(r.contains(k)) more[k] = r[k];
    const std::string why = str(r, "why").empty() ? str(r, "reason") : str(r, "why");
    add_decision(s, n, core, d, str(r, "symbol"), type == "order" ? "placed" : "refused", why, at, more);
  }
}

void add_picks(Store &s, LearnCount &n, std::vector<Pick> &picks, const std::string &day, DayBars &bars, bool over) {
  std::stable_sort(picks.begin(), picks.end(), [](const Pick &a, const Pick &b) { return a.time < b.time; });
  std::map<std::string, Seen> seen;
  for(const Pick &p : picks) {
    const std::string id = p.screener + "|" + day + "|" + p.side + "|" + p.symbol;
    const double score = number(p.row, "score");
    const std::string state = str(p.row, "entry_state");
    auto it = seen.find(id);
    if(it == seen.end() && over && !bars.dir.empty() && !s.keys.count("outcome|" + id)) {
      auto level = [&](const char *k) { const double v = number(p.row, k); return std::isfinite(v) ? v : 0.0; };
      J o = pick_outcome(bars.of(p.symbol), p.time, p.side == "short", level("stop"), level("t1"));
      if(o.empty()) bars.missing.insert(p.symbol);
      else {
        o["type"] = "outcome", o["screener"] = p.screener, o["day"] = day, o["symbol"] = p.symbol, o["side"] = p.side;
        o["picked"] = cal::et_iso(p.time), o["source"] = "osa";
        const std::string r = s.rules_at("screener:" + p.screener, p.time);
        if(!r.empty()) o["rules"] = r;
        if(s.add("outcome|" + id, o)) n.outcomes++;
      }
    }
    if(it != seen.end()) {
      const bool moved = std::isfinite(score) && (!std::isfinite(it->second.score) || std::fabs(score - it->second.score) >= kScoreMove);
      if(!moved && state == it->second.state) continue;
    }
    seen[id] = Seen{score, state};
    J b{{"type", "pick"}, {"screener", p.screener}, {"day", day}, {"symbol", p.symbol}, {"side", p.side}, {"time", cal::et_iso(p.time)}, {"source", "osa"}};
    const std::string r = s.rules_at("screener:" + p.screener, p.time);
    if(!r.empty()) b["rules"] = r;
    for(auto k = p.row.begin(); k != p.row.end(); ++k) b[k.key()] = k.value();
    if(s.add("pick|" + id + "|" + std::to_string(p.time), b)) n.picks++;
  }
}

// What a stock did after a core refused to enter it, once per core, stock and kind of reason
void add_refused(Store &s, LearnCount &n, const std::vector<Refusal> &refused, const std::string &day, DayBars &bars) {
  std::set<std::string> seen;
  for(const Refusal &r : refused) {
    const std::string key = "refused|" + r.core + "|" + day + "|" + r.symbol + "|" + refused_kind(r.why, r.waited);
    if(!seen.insert(key).second || s.keys.count(key)) continue;
    const double stop = number(r.levels, "stop"), target = number(r.levels, "t1");
    J o = pick_outcome(bars.of(r.symbol), r.at, str(r.levels, "side") == "short", std::isfinite(stop) ? stop : 0, std::isfinite(target) ? target : 0);
    if(o.empty()) {
      bars.missing.insert(r.symbol);
      continue;
    }
    o["type"] = "refused", o["core"] = r.core, o["day"] = day, o["symbol"] = r.symbol, o["side"] = str(r.levels, "side"), o["refused"] = cal::et_iso(r.at);
    o["why"] = cut_text(r.why, 400), o["source"] = "osa";
    for(const char *k : {"buy", "stop", "t1"})   // the plan's levels it was refused on, for the would-be result in R
      if(std::isfinite(number(r.levels, k))) o[k] = number(r.levels, k);
    if(std::isfinite(r.max_risk)) o["max_risk"] = r.max_risk;
    if(r.waited) o["waited"] = true;
    if(s.add(key, o)) n.refused++;
  }
}

// What a stock did after strong news about it (the news bus: a story rated up_lot, explode or down_lot), checked after 5,
// 15, 30 and 60 minutes and at the end; the first story of each direction a day. A story that names many stocks says little of one
void add_news(Store &s, LearnCount &n, const std::string &bus, const std::string &day, DayBars &bars) {
  Lines in{n};
  std::set<std::string> seen;
  for(const J &e : in.read(bus)) {
    if(!e.is_object() || str(e, "kind") != "news" || !e.contains("symbols") || !e["symbols"].is_array() || e["symbols"].size() > 5) continue;
    const std::string rating = str(e, "rating");
    const bool down = rating.rfind("down", 0) == 0;
    if(rating != "up_lot" && rating != "explode" && rating != "down_lot") continue;
    const double ts = number(e, "ts");
    if(!std::isfinite(ts) || cal::iso(cal::to_et(static_cast<Ts>(ts)).date) != day) continue;
    for(const J &x : e["symbols"]) {
      if(!x.is_string()) continue;
      const std::string symbol = x.get<std::string>(), key = "news|" + day + "|" + symbol + "|" + (down ? "down" : "up");
      if(!seen.insert(key).second || s.keys.count(key)) continue;
      J o = pick_outcome(bars.of(symbol), static_cast<Ts>(ts), down, 0, 0);
      if(o.empty()) {
        bars.missing.insert(symbol);
        continue;
      }
      o.erase("first");
      o["type"] = "news", o["day"] = day, o["symbol"] = symbol, o["rating"] = rating, o["published"] = cal::et_iso(static_cast<Ts>(ts));
      o["title"] = cut_text(str(e, "title"), 200), o["source"] = "osa";
      if(s.add(key, o)) n.news++;
    }
  }
}

// screeners/<name>/<day>.jsonl: an AI core's own list (screen/1, A469)
void ai_screens(LearnCount &n, const std::string &prod_data, const std::string &day, std::vector<Pick> &picks) {
  Lines in{n};
  const fs::path root = fs::path(prod_data) / "screeners";
  for(const std::string &name : folders(root))
    for(const J &r : in.read(root / name / (day + ".jsonl"))) {
      Ts at = 0;
      if(!r.is_object() || !cal::parse_time(str(r, "time"), at) || !r.contains("picks") || !r["picks"].is_array()) continue;
      for(const J &x : r["picks"]) {
        if(!x.is_object() || str(x, "symbol").empty()) continue;
        Pick p;
        p.time = at;
        p.screener = name;
        p.symbol = str(x, "symbol");
        p.side = str(x, "side") == "short" ? "short" : "long";
        p.row = J::object();
        if(std::isfinite(number(x, "score"))) p.row["score"] = number(x, "score");
        if(!str(x, "reason").empty()) p.row["reason"] = cut_text(str(x, "reason"), 400);
        picks.push_back(std::move(p));
      }
    }
}

// A core's suggested settings of that day (cores/<core>/suggestions.jsonl): what an AI core would change, never applied
void add_suggestions(Store &s, LearnCount &n, const std::string &prod_data, const std::string &core, const std::string &day) {
  Lines in{n};
  for(J r : in.read(suggestions_path(prod_data, core))) {
    if(!r.is_object() || str(r, "time").rfind(day, 0) != 0) continue;
    const std::string key = "suggestion|" + core + "|" + str(r, "time") + "|" + hex(fnv64(r.dump()));
    Ts at = 0;
    const std::string rules = cal::parse_time(str(r, "time"), at) ? s.rules_at(core, at) : "";
    r["type"] = "suggestion", r["source"] = "osa";
    if(!rules.empty()) r["rules"] = rules;
    if(s.add(key, r)) n.suggestions++;
  }
}

void add_trades(Store &s, LearnCount &n, const std::string &prod_data, const std::string &start) {
  const fs::path mem = fs::path(prod_data) / "memory";
  std::vector<fs::path> dbs{mem / "trades.oodb"};
  for(const std::string &f : folders(mem))
    if(f.rfind("ai_", 0) == 0 && f.size() > 8 && f.substr(f.size() - 5) == ".oodb") dbs.push_back(mem / f);
  for(const fs::path &p : dbs) {
    std::vector<DbRecord> all;
    std::string why;
    DbState st;
    RecordDb db(p.string());
    if(!db.state(st, &why) || (st.exists && !db.read_all(all, &why))) {
      n.notes.push_back(p.filename().string() + ": " + why);
      if(all.empty()) continue;
    }
    for(const DbRecord &r : all) {
      const bool own = p.filename() != "trades.oodb";
      if(own && r.key.rfind("trade|", 0) != 0) continue;   // its notes, versions and reviews are the core's own
      const J j = J::parse(r.body, nullptr, false);
      TradeRecord t;
      if(j.is_discarded() || !TradeRecord::from_json(j, t)) continue;
      // the clean start: a trade entered or closed before it stays out, and the old OSA's seed comes with import_old_trades
      if(t.source != "osa" || t.day < start || (t.entered && cal::iso(cal::to_et(t.entered).date) < start)) continue;
      const std::string key = "trade|" + t.id();
      if(s.keys.count(key)) continue;
      J b = t.to_json();
      b["type"] = "trade";
      const std::string rules = t.entered ? s.rules_at(t.core, t.entered) : "";
      if(!rules.empty()) b["rules"] = rules;
      if(s.add(key, b)) n.trades++;
    }
  }
}

struct Sum {
  int trades = 0, wins = 0, with_r = 0;
  double pnl = 0, r = 0, best = -INFINITY, worst = INFINITY;
  void add(const TradeRecord &t) {
    trades++;
    wins += t.pnl > 0;
    pnl += t.pnl;
    best = std::max(best, t.pnl);
    worst = std::min(worst, t.pnl);
    if(t.r_mult != 0) with_r++, r += t.r_mult;
  }
  std::string cells() const {
    return std::to_string(trades) + "," + std::to_string(wins) + "," + cell(100.0 * wins / trades, 1) + "," + cell(with_r ? r / with_r : NAN, 3) + "," +
           cell(pnl, 2) + "," + cell(pnl / trades, 2) + "," + cell(best, 2) + "," + cell(worst, 2);
  }
};
// the outcomes of one screener's picks
struct Moves {
  int n = 0, up = 0, target = 0, stop = 0;
  double m5 = 0, m15 = 0, m30 = 0, m60 = 0, end = 0, best = 0, worst = 0;
  void add(const J &j) {
    n++;
    up += number(j, "move_end") > 0;
    target += str(j, "first") == "target";
    stop += str(j, "first") == "stop";
    m5 += number(j, "move_5m"), m15 += number(j, "move_15m"), m30 += number(j, "move_30m"), m60 += number(j, "move_60m"), end += number(j, "move_end"), best += number(j, "best"), worst += number(j, "worst");
  }
  std::string cells() const {
    std::string o = std::to_string(n) + "," + cell(100.0 * up / n, 1) + "," + cell(100.0 * target / n, 1) + "," + cell(100.0 * stop / n, 1);
    for(double v : {m30, m60, end, best, worst}) o += "," + cell(v / n, 2);
    return o;
  }
};
const char *const kSumHead = "trades,wins,win_pct,avg_r,pnl,avg_pnl,best,worst";

// What the refusals of one core and kind of reason would have made or lost
struct Value {
  int n = 0, scored = 0, with_dollars = 0;
  double r = 0, dollars = 0;
  void add(const J &j) {
    n++;
    const double x = refused_r(j), d = number(j, "max_risk");
    if(!std::isfinite(x)) return;
    scored++, r += x;
    if(std::isfinite(d)) with_dollars++, dollars += x * d;
  }
  // saved: the refusals avoided a loss; cost: they missed a gain (the sum as written, to 0.001 R)
  std::string verdict() const {
    const double sum = std::round(r * 1000);
    return !scored ? "unscored" : sum < 0 ? "saved" : sum > 0 ? "cost" : "even";
  }
  std::string sum_r() const { return cell(scored ? r : NAN, 3); }
  std::string sum_dollars() const { return cell(with_dollars ? dollars : NAN, 2); }
  std::string cells() const {
    return std::to_string(n) + "," + std::to_string(scored) + "," + sum_r() + "," + cell(scored ? r / scored : NAN, 3) + "," + sum_dollars() + "," + verdict();
  }
};

}  // namespace

std::string learning_db_path(const std::string &prod_data) { return (fs::path(prod_data) / "memory" / "learning.oodb").string(); }
std::string learning_dir(const std::string &prod_data) { return (fs::path(prod_data) / "learning").string(); }

std::string reason_kind(const std::string &why) {
  std::string out;
  for(char c : why) {
    if(c == ':' || c == ';' || c == '(' || c == '|' || c == '\n' || std::isdigit(static_cast<unsigned char>(c)) || out.size() >= 60) break;
    out += c;
  }
  while(!out.empty() && (out.back() == ' ' || out.back() == '$')) out.pop_back();
  return out;
}

bool learning_start(const std::string &prod_data, cal::Date &start, std::string *why) {
  J j;
  const std::string f = (fs::path(prod_data) / "etc" / "learning.json").string();
  if(!read_json(f, j) || !j.is_object()) return fail(why, "no clean start day is set (" + f + ")");
  if(!cal::parse_date(str(j, "start"), start) || cal::iso(start) != str(j, "start")) return fail(why, f + ": start must be a day, YYYY-MM-DD");
  return true;
}

double refused_r(const J &o) {
  const bool is_short = str(o, "side") == "short";
  const double s = is_short ? -1 : 1, buy = number(o, "buy"), stop = number(o, "stop"), t1 = number(o, "t1"), price = number(o, "price"), end = number(o, "move_end");
  const double risk = s * (buy - stop), reward = s * (t1 - buy);
  if(!std::isfinite(risk) || !std::isfinite(reward) || buy <= 0 || stop <= 0 || t1 <= 0 || risk <= 0 || reward <= 0) return NAN;
  const std::string first = str(o, "first");
  if(first == "target") return reward / risk;
  if(first == "stop") return -1;
  if(first != "none" || !std::isfinite(price) || price <= 0 || !std::isfinite(end)) return NAN;
  const double last = price * (1 + s * end / 100);   // move_end is in percent of the first price, in the entry's favour
  return s * (last - buy) / risk;
}

J pick_outcome(const std::vector<Bar> &bars, Ts t, bool is_short, double stop, double target) {
  J o = J::object();
  double from = 0, best = -INFINITY, worst = INFINITY, last = 0;
  std::map<int, double> checks{{5, NAN}, {15, NAN}, {30, NAN}, {60, NAN}};   // minutes after the start -> the move then
  std::string first = "none";
  Ts when = 0, begin = 0;
  auto gain = [&](double p) { return (is_short ? from - p : p - from) / from * 100; };
  for(const Bar &b : bars) {
    if(b.t < t || b.o <= 0) continue;   // only bars that began at the pick or later: nothing it could not have traded
    if(from == 0) from = dollars(b.o), begin = b.t;
    const double hi = dollars(b.h), lo = dollars(b.l);
    best = std::max(best, gain(is_short ? lo : hi));
    worst = std::min(worst, gain(is_short ? hi : lo));
    last = dollars(b.c);
    for(auto &c : checks)
      if(b.t < begin + c.first * 60) c.second = gain(last);
    if(first == "none") {
      if(stop > 0 && (is_short ? hi >= stop : lo <= stop)) first = "stop", when = b.t;
      else if(target > 0 && (is_short ? lo <= target : hi >= target)) first = "target", when = b.t;
    }
  }
  if(from == 0) return o;
  auto two = [](double v) { return std::round(v * 100) / 100; };
  o["time"] = cal::et_iso(begin);
  o["price"] = from;
  for(const auto &c : checks) o["move_" + std::to_string(c.first) + "m"] = two(c.second);
  o["move_end"] = two(gain(last));
  o["best"] = two(best);
  o["worst"] = two(worst);
  o["first"] = first;
  if(when) o["first_time"] = cal::et_iso(when);
  return o;
}

bool before_clean_start(const std::string &prod_data, const cal::Date &day, std::string *note) {
  cal::Date start;
  if(!learning_start(prod_data, start, nullptr) || cal::iso(day) >= cal::iso(start)) return false;
  if(note) *note = cal::iso(day) + " is before the clean start " + cal::iso(start) + ": nothing to do";
  return true;
}

bool learn_day(const LearnPaths &p, const cal::Date &day, Ts now, LearnCount &n, std::string *why) {
  const std::string &prod_data = p.prod_data, &repo = p.repo;
  if(prod_data.empty()) return fail(why, "no data folder");
  cal::Date start;
  if(!learning_start(prod_data, start, why)) return false;
  if(cal::iso(day) < cal::iso(start)) return fail(why, cal::iso(day) + " is before the clean start " + cal::iso(start));
  const std::string dir = learning_db_path(prod_data), d = cal::iso(day);
  WriterClaim claim;
  std::error_code ec;
  fs::create_directories(dir, ec);
  if(!claim.claim(dir, why)) return false;
  Store s(dir);
  if(!s.db.recover(why)) return false;
  if(!s.load()) return fail(why, s.error);

  // the rules screener's own settings, as they are now (a day read later says nothing about the ones it had)
  if(cal::to_et(now).date == day) {
    J set = J::object();
    for(const char *f : {"sip_plan.json", "sip_core_lists.json", "market.json"}) {
      J j;
      if((read_json((fs::path(prod_data) / "etc" / f).string(), j) || (!repo.empty() && read_json((fs::path(repo) / "etc" / f).string(), j))) && j.is_object()) {
        j.erase("comment");
        set[f] = j;
      }
    }
    if(!set.empty() && s.add_rules("screener:rules", now, set)) n.rules++;
  }

  std::vector<Pick> picks;
  std::vector<Refusal> refused;
  const fs::path cores = fs::path(prod_data) / "cores";
  for(const std::string &core : folders(cores)) {
    if(fs::exists(cores / core / d / "inputs.jsonl", ec)) day_core(s, n, cores / core / d, core, day, picks, refused);
    if(cal::to_et(now).date == day && fs::is_directory(cores / core / "hold", ec)) hold_core(s, n, cores / core, core, day, now);
    add_suggestions(s, n, prod_data, core, d);
  }
  ai_screens(n, prod_data, d, picks);
  DayBars bars;
  if(!p.bars.empty()) bars.dir = fs::path(p.bars) / d;
  const bool over = now >= cal::from_et(day, 1200);
  add_picks(s, n, picks, d, bars, over);
  if(over && !bars.dir.empty()) {
    add_refused(s, n, refused, d, bars);
    if(!p.bus.empty()) add_news(s, n, p.bus, d, bars);
  }
  n.no_bars = static_cast<int>(bars.missing.size());
  add_trades(s, n, prod_data, cal::iso(start));
  if(!s.error.empty()) return fail(why, s.error);
  return true;
}

bool import_old_trades(const std::string &prod_data, const std::string &old_osa_data, LearnCount &n, std::string *why) {
  std::error_code ec;
  if(!fs::is_directory(old_osa_data, ec)) return fail(why, "no folder " + old_osa_data);
  const std::string dir = learning_db_path(prod_data);
  WriterClaim claim;
  fs::create_directories(dir, ec);
  if(!claim.claim(dir, why)) return false;
  Store s(dir);
  if(!s.db.recover(why)) return false;
  if(!s.load()) return fail(why, s.error);
  // the readers of the old OSA's ledgers fill a trade memory: one in a file of its own, removed at the end
  const std::string tmp = (fs::path(prod_data) / "learning" / "import_v1.tmp.jsonl").string();
  fs::create_directories(fs::path(tmp).parent_path(), ec);
  fs::remove(tmp, ec);
  {
    TradeMemory mem(tmp);
    const SeedResult day = seed_from_old_osa(mem, old_osa_data), hold = seed_holds_from_old_osa(mem, old_osa_data);
    for(const SeedResult *r : {&day, &hold}) n.notes.insert(n.notes.end(), r->notes.begin(), r->notes.end());
    for(const TradeRecord &t : mem.records()) {
      J b = t.to_json();
      b["type"] = "trade";
      b["source"] = "v1";
      if(s.add("trade|v1|" + t.id(), b)) n.trades++;
    }
  }
  fs::remove(tmp, ec);
  return s.error.empty() ? true : fail(why, s.error);
}

bool write_learning_tables(const std::string &prod_data, Ts now, std::string *why) {
  std::vector<DbRecord> all;
  if(!RecordDb(learning_db_path(prod_data)).read_all(all, why)) return false;
  std::map<std::string, TradeRecord> trades;   // core, stock, side and entry: a day built again after a restart counts once
  std::map<std::string, std::string> trade_rules, sources;
  std::map<std::string, int> count, picks, decisions;
  std::string rules = "name,from,hash\n", pick_rows = "day,time,screener,side,symbol,score,change,rvol,entry_state,direction,buy,stop,t1,reason\n";
  std::map<std::string, Moves> moves, refusals, news;
  std::map<std::string, Value> values, day_values;   // "<core>,<reason>", "<day>,<core>,<reason>"
  std::string refused_rows = "day,refused,core,side,symbol,why,price,move_30m,move_60m,move_end,best,worst,first,buy,stop,t1,r,dollars\n";
  std::string news_rows = "day,published,symbol,rating,title,price,move_5m,move_15m,move_30m,move_60m,move_end,best,worst\n";
  std::string outcome_rows = "day,picked,screener,side,symbol,price,move_30m,move_60m,move_end,best,worst,first,first_time\n";
  std::string decision_rows = "day,time,core,symbol,result,why\n", suggestion_rows = "time,core,setting,value,why\n";
  for(const DbRecord &r : all) {
    const J j = J::parse(r.body, nullptr, false);
    if(!j.is_object()) continue;
    const std::string type = str(j, "type");
    count[type]++;
    if(type == "trade") {
      TradeRecord t;
      if(!TradeRecord::from_json(j, t)) continue;
      const std::string id = t.core + "|" + t.symbol + "|" + t.side + "|" + (t.entered ? std::to_string(t.entered) : t.id()) + "|" + t.plan_id + "|" + t.source;
      trades[id] = t;
      trade_rules[id] = str(j, "rules");
    } else if(type == "rules") {
      rules += csv(str(j, "name")) + "," + str(j, "from") + "," + str(j, "hash") + "\n";
    } else if(type == "pick") {
      picks[str(j, "screener") + "," + str(j, "day") + "," + str(j, "side")]++;
      pick_rows += str(j, "day") + "," + str(j, "time") + "," + csv(str(j, "screener")) + "," + str(j, "side") + "," + csv(str(j, "symbol")) + "," + cell(number(j, "score"), 1) + "," +
                   cell(number(j, "change"), 4) + "," + cell(number(j, "rvol"), 2) + "," + csv(str(j, "entry_state")) + "," + csv(str(j, "direction")) + "," +
                   cell(number(j, "buy"), 4) + "," + cell(number(j, "stop"), 4) + "," + cell(number(j, "t1"), 4) + "," + csv(str(j, "reason")) + "\n";
    } else if(type == "outcome") {
      moves[csv(str(j, "screener")) + "," + str(j, "side")].add(j);
      outcome_rows += str(j, "day") + "," + str(j, "picked") + "," + csv(str(j, "screener")) + "," + str(j, "side") + "," + csv(str(j, "symbol")) + "," + cell(number(j, "price"), 4);
      for(const char *k : {"move_30m", "move_60m", "move_end", "best", "worst"}) outcome_rows += "," + cell(number(j, k), 2);
      outcome_rows += "," + str(j, "first") + "," + str(j, "first_time") + "\n";
    } else if(type == "refused") {
      const std::string kind = csv(refused_kind(str(j, "why"), j.contains("waited") && j["waited"].is_boolean() && j["waited"].get<bool>()));
      refusals[str(j, "core") + "," + kind + "," + str(j, "side")].add(j);
      values[str(j, "core") + "," + kind].add(j);
      day_values[str(j, "day") + "," + str(j, "core") + "," + kind].add(j);
      refused_rows += str(j, "day") + "," + str(j, "refused") + "," + str(j, "core") + "," + str(j, "side") + "," + csv(str(j, "symbol")) + "," + csv(str(j, "why")) + "," + cell(number(j, "price"), 4);
      for(const char *k : {"move_30m", "move_60m", "move_end", "best", "worst"}) refused_rows += "," + cell(number(j, k), 2);
      const double r_of = refused_r(j);
      refused_rows += "," + str(j, "first") + "," + cell(number(j, "buy"), 4) + "," + cell(number(j, "stop"), 4) + "," + cell(number(j, "t1"), 4) + "," + cell(r_of, 3) + "," +
                      cell(r_of * number(j, "max_risk"), 2) + "\n";
    } else if(type == "news") {
      news[str(j, "rating")].add(j);
      news_rows += str(j, "day") + "," + str(j, "published") + "," + csv(str(j, "symbol")) + "," + str(j, "rating") + "," + csv(str(j, "title")) + "," + cell(number(j, "price"), 4);
      for(const char *k : {"move_5m", "move_15m", "move_30m", "move_60m", "move_end", "best", "worst"}) news_rows += "," + cell(number(j, k), 2);
      news_rows += "\n";
    } else if(type == "suggestion") {
      suggestion_rows += str(j, "time") + "," + csv(str(j, "core")) + "," + csv(str(j, "setting")) + "," + csv(j.contains("value") ? j["value"].dump() : "") + "," + csv(str(j, "why")) + "\n";
    } else if(type == "decision") {
      decisions[str(j, "core") + "," + str(j, "result") + "," + csv(reason_kind(str(j, "why")))]++;
      decision_rows += str(j, "day") + "," + str(j, "time") + "," + str(j, "core") + "," + csv(str(j, "symbol")) + "," + str(j, "result") + "," + csv(str(j, "why")) + "\n";
    }
  }

  const fs::path dir = learning_dir(prod_data);
  bool ok = true;
  auto write = [&](const std::string &name, const std::string &text) { ok = ok && atomic_write((dir / name).string(), text, why); };
  const std::vector<std::pair<std::string, std::string (*)(const TradeRecord &)>> by{
      {"core", [](const TradeRecord &t) { return t.core; }},
      {"model", [](const TradeRecord &t) { return t.model; }},
      {"setup", [](const TradeRecord &t) { return t.setup; }},
      {"side", [](const TradeRecord &t) { return t.side; }},
      {"time_of_day", [](const TradeRecord &t) { return t.entry_bucket; }},
      {"price", [](const TradeRecord &t) { return t.price_band; }},
      {"gap", [](const TradeRecord &t) { return t.gap_bucket; }},
      {"rel_volume", [](const TradeRecord &t) { return t.rvol_bucket; }},
      {"news", [](const TradeRecord &t) { return t.news; }},
      {"regime", [](const TradeRecord &t) { return t.regime; }}};
  Sum total;
  std::map<std::string, Sum> cores;   // "<core>" of osa_prod | "<core> (old)"
  std::string rows = "core,model,day,symbol,side,kind,setup,entered,closed,time_of_day,price,gap,rel_volume,news,regime,r,pnl,source,rules\n";
  for(const auto &kv : trades) {
    const TradeRecord &t = kv.second;
    total.add(t);
    cores[t.source == "v1" ? t.core + " (old)" : t.core].add(t);
    rows += csv(t.core) + "," + csv(t.model) + "," + t.day + "," + csv(t.symbol) + "," + t.side + "," + (t.is_hold() ? "hold" : "day") + "," + csv(t.setup) + "," +
            (t.entered ? cal::et_iso(t.entered) : "") + "," + cal::et_iso(t.closed) + "," + t.entry_bucket + "," + t.price_band + "," + t.gap_bucket + "," + t.rvol_bucket + "," + t.news +
            "," + t.regime + "," + cell(t.r_mult, 3) + "," + cell(t.pnl, 2) + "," + t.source + "," + csv(trade_rules[kv.first]) + "\n";
  }
  write("trades.csv", rows);
  for(const auto &b : by) {
    std::map<std::string, Sum> m;
    for(const auto &kv : trades) m[kv.second.source + "," + (kv.second.is_hold() ? "hold" : "day") + "," + csv(b.second(kv.second))].add(kv.second);
    std::string text = "source,kind," + b.first + "," + kSumHead + "\n";
    for(const auto &x : m) text += x.first + "," + x.second.cells() + "\n";
    write("by_" + b.first + ".csv", text);
  }
  write("rules.csv", rules);
  write("picks.csv", pick_rows);
  write("outcomes.csv", outcome_rows);
  std::string screeners = "screener,side,picks,win_pct,target_first_pct,stop_first_pct,avg_30m,avg_60m,avg_end,avg_best,avg_worst\n";
  for(const auto &x : moves) screeners += x.first + "," + x.second.cells() + "\n";
  write("screeners.csv", screeners);
  write("refused.csv", refused_rows);
  std::string reasons = "core,reason,side,refused,win_pct,target_first_pct,stop_first_pct,avg_30m,avg_60m,avg_end,avg_best,avg_worst\n";
  for(const auto &x : refusals) reasons += x.first + "," + x.second.cells() + "\n";
  write("refused_by_reason.csv", reasons);
  std::string value = "core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n";
  for(const auto &x : values) value += x.first + "," + x.second.cells() + "\n";
  write("refused_value.csv", value);
  value = "day,core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n";
  for(const auto &x : day_values) value += x.first + "," + x.second.cells() + "\n";
  write("refused_value_by_day.csv", value);
  write("news.csv", news_rows);
  std::string ratings = "rating,stories,right_pct,avg_5m,avg_15m,avg_30m,avg_60m,avg_end,avg_best,avg_worst\n";
  for(const auto &x : news) {
    const Moves &v = x.second;
    ratings += x.first + "," + std::to_string(v.n) + "," + cell(100.0 * v.up / v.n, 1);
    for(double t : {v.m5, v.m15, v.m30, v.m60, v.end, v.best, v.worst}) ratings += "," + cell(t / v.n, 2);
    ratings += "\n";
  }
  write("news_by_rating.csv", ratings);
  write("decisions.csv", decision_rows);
  write("suggestions.csv", suggestion_rows);
  std::string sums = "core,result,reason,stocks\n";
  for(const auto &x : decisions) sums += x.first + "," + std::to_string(x.second) + "\n";
  write("decision_counts.csv", sums);

  std::ostringstream m;
  m << "# Learning database\n\nWritten " << cal::et_iso(now) << " ET. " << trades.size() << " closed trades, " << count["pick"] << " picks, " << count["decision"] << " decisions, "
    << count["rules"] << " sets of rules.\n\nThis is a record of what happened. It sets no rule and gives no advice. Trades marked v1 were made by "
       "the old program under its own rules.\n\n"
    << "| File | What it holds |\n| --- | --- |\n"
    << "| trades.csv | every closed trade, with the rules its core had at the entry |\n"
    << "| by_*.csv | the trades summed by core, model, setup, side, time of day, price, gap, relative volume, news and regime |\n"
    << "| picks.csv | the stocks each screener listed, with the time, score and levels |\n"
    << "| outcomes.csv | what each stock did after a screener's first pick of it that day, in percent in the pick's favour |\n"
    << "| screeners.csv | the same, averaged by screener |\n"
    << "| decisions.csv, decision_counts.csv | what each core did with a stock and why |\n"
    << "| refused.csv, refused_by_reason.csv | what a stock did after a core refused to enter it, and the average by reason |\n"
    << "| refused_value.csv, refused_value_by_day.csv | what the refused entries (and the waits never placed, marked \"waiting: \") would have made or lost, in R and dollars, by core and reason, and by day: saved (the refusals avoided losses), cost (they missed gains) or even |\n"
    << "| news.csv, news_by_rating.csv | what a stock did after strong news about it (in percent, down news counted as a fall), and the average by rating |\n"
    << "| suggestions.csv | settings an AI core would change, with its reason; none of them is applied |\n"
    << "| rules.csv | when each core's or screener's rules changed |\n\n"
    << "| Core | Trades | Wins % | Average R | Profit or loss |\n| --- | --- | --- | --- | --- |\n";
  for(const auto &c : cores) m << "| " << c.first << " | " << c.second.trades << " | " << cell(100.0 * c.second.wins / c.second.trades, 1) << " | " << cell(c.second.with_r ? c.second.r / c.second.with_r : NAN, 3) << " | " << cell(c.second.pnl, 2) << " |\n";
  if(!values.empty()) {
    m << "\nRefused entries, had they been taken at the plan's buy, stop and target 1 (target first +reward/risk R, stop first -1 R, else the move to the end of the bars):\n\n"
      << "| Core | Reason | Refused | Scored | Sum R | Dollars | Verdict |\n| --- | --- | --- | --- | --- | --- | --- |\n";
    for(const auto &x : values) {
      const size_t c = x.first.find(',');
      const Value &v = x.second;
      m << "| " << x.first.substr(0, c) << " | " << x.first.substr(c + 1) << " | " << v.n << " | " << v.scored << " | " << v.sum_r() << " | " << v.sum_dollars() << " | "
        << v.verdict() << " |\n";
    }
  }
  write("brief.md", m.str());
  return ok;
}

}  // namespace osa
