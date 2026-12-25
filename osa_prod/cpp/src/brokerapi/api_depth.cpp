// SPDX-License-Identifier: GPL-3.0-or-later
// api_depth.cpp: the Webull Level 2 shadow read (api_depth.h). Compiled into osa_lib_live: it asks the HALT file and the
// broker network switch, which live there.
#include "api_depth.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <limits>
#include <memory>
#include <optional>
#include <ostream>
#include <thread>

#include "api_bridge.h"
#include "api_https.h"
#include "broker_switches.h"
#include "calendar.h"
#include "json_io.h"
#include "level2_book.h"
#include "output_root.h"

namespace fs = std::filesystem;

namespace osa {
namespace brokerapi {

namespace {

const char *kUnknown = "unknown";
// the old OSA depth.h's constants (the bucket thresholds; never written)
constexpr double kSpreadTightPct = 0.2, kSpreadWidePct = 1.0, kNearPct = 0.02, kImbalanceStrong = 2.0, kWallPct = 0.02, kWallX = 3.0;

std::string upper(std::string s) {
  for(char &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string lower(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

// depth._num: a number, or a numeric string; nullopt otherwise
std::optional<double> num(const Json &v) {
  if(v.is_number()) {
    double f = v.get<double>();
    return std::isfinite(f) ? std::optional<double>(f) : std::nullopt;
  }
  if(v.is_string()) {
    std::string s = v.get<std::string>();
    if(s.empty()) return std::nullopt;
    char *end = nullptr;
    double f = std::strtod(s.c_str(), &end);
    if(!end || *end || !std::isfinite(f)) return std::nullopt;
    return f;
  }
  return std::nullopt;
}

double side_shares(const std::vector<Level> &lv, double lo, double hi) {
  double s = 0;
  for(const auto &l : lv)
    if(lo - 1e-9 <= l.price && l.price <= hi + 1e-9) s += l.size;
  return s;
}

// the old OSA's wall_near: the largest level within [lo, hi] at or over WALL_X x the side's average level
std::string wall_near(const std::vector<Level> &lv, double lo, double hi) {
  if(lv.empty()) return kUnknown;
  double sum = 0;
  for(const auto &l : lv) sum += l.size;
  double avg = sum / lv.size(), mx = -1;
  bool any = false;
  for(const auto &l : lv)
    if(lo - 1e-9 <= l.price && l.price <= hi + 1e-9) {
      mx = any ? std::max(mx, l.size) : l.size;
      any = true;
    }
  return any && avg > 0 && mx >= kWallX * avg ? "yes" : "no";
}

bool valid_symbol(const std::string &s) {
  if(s.empty() || s.size() > 10) return false;
  for(char c : s)
    if(!(std::isalnum(static_cast<unsigned char>(c)) || c == '.' || c == '-')) return false;
  return true;
}

}  // namespace

// ---- settings

std::string depth_options_path(const std::string &repo, const std::string &prod_data) {
  std::error_code ec;
  if(!prod_data.empty() && fs::exists(fs::path(prod_data) / "etc" / "webull_depth.json", ec)) return (fs::path(prod_data) / "etc" / "webull_depth.json").string();
  if(!repo.empty() && fs::exists(fs::path(repo) / "etc" / "webull_depth.json", ec)) return (fs::path(repo) / "etc" / "webull_depth.json").string();
  return "";
}

bool parse_depth_options(const Json &j, DepthOptions &out, std::vector<std::string> &errors) {
  DepthOptions o;
  size_t before = errors.size();
  if(!j.is_object()) {
    errors.push_back("webull_depth.json must hold a JSON object");
    return false;
  }
  struct Lim {
    int *field;
    int lo, hi;
  };
  const std::vector<std::pair<std::string, Lim>> ints = {{"depth_levels", {&o.depth_levels, 1, kDepthLevelsMax}},
                                                         {"rate_calls", {&o.rate_calls, 1, 60}},
                                                         {"rate_window_sec", {&o.rate_window_sec, 60, 600}},
                                                         {"max_symbols", {&o.max_symbols, 1, 50}}};
  for(auto it = j.begin(); it != j.end(); ++it) {
    const std::string &k = it.key();
    std::string lk = lower(k);
    bool secret = false;
    for(const char *w : {"key", "secret", "token", "password", "account"})
      if(lk.find(w) != std::string::npos) secret = true;
    if(secret) {
      errors.push_back("webull_depth.json must not hold credentials (" + k + ")");
      continue;
    }
    if(k == "schema") {
      if(it.value() != "webull_depth/1") errors.push_back("schema is not webull_depth/1");
      continue;
    }
    if(k == "description" || (!k.empty() && k[0] == '_')) continue;
    if(k == "depth_shadow" || k == "wanted_list") {
      if(!it.value().is_boolean()) errors.push_back(k + " must be true or false");
      else (k == "depth_shadow" ? o.depth_shadow : o.wanted_list) = it.value().get<bool>();
      continue;
    }
    auto f = std::find_if(ints.begin(), ints.end(), [&](const auto &p) { return p.first == k; });
    if(f == ints.end()) {
      errors.push_back("unknown setting in webull_depth.json: " + k);
      continue;
    }
    const Json &v = it.value();
    if(!v.is_number() || v.is_boolean() || v.get<double>() != std::floor(v.get<double>())) {
      errors.push_back(k + " must be a whole number");
      continue;
    }
    double x = v.get<double>();
    if(x < f->second.lo || x > f->second.hi) {
      errors.push_back(k + " is outside its range " + std::to_string(f->second.lo) + "-" + std::to_string(f->second.hi));
      continue;
    }
    *f->second.field = static_cast<int>(x);
  }
  if(errors.size() != before) return false;
  out = o;
  return true;
}

bool load_depth_options(const std::string &repo, const std::string &prod_data, DepthOptions &out, std::vector<std::string> &errors) {
  std::string p = depth_options_path(repo, prod_data);
  if(p.empty()) {
    out = DepthOptions();
    return true;   // the defaults (the gate's other switches are off as shipped)
  }
  J j;
  std::string why;
  if(!read_json(p, j, &why)) {
    errors.push_back(p + " can't be read" + (why.empty() ? "" : " (" + why + ")"));
    return false;
  }
  return parse_depth_options(j, out, errors);
}

// ---- the switch

const char *level_name(SwitchLevel l) { return l == SwitchLevel::On ? "on" : l == SwitchLevel::View ? "view" : "off"; }

std::string broker_switches_path(const std::string &prod_data) { return (fs::path(prod_data) / "etc" / "broker_switches.json").string(); }

SwitchLevel webull_live_level(const std::string &prod_data, std::string *why) {
  auto off = [&](const std::string &w) {
    if(why) *why = w;
    return SwitchLevel::Off;
  };
  if(prod_data.empty()) return off("no data folder");
  std::string p = broker_switches_path(prod_data);
  std::error_code ec;
  if(!fs::exists(p, ec)) return off("no " + p + " (the Webull live switch is off)");
  J j;
  if(!read_json(p, j) || !j.is_object()) return off(p + " can't be read (counts as off)");
  const J *v = &j;
  for(const char *k : {"switches", "webull", "live"}) {
    if(!v->is_object() || !v->contains(k)) return off("the Webull live switch is not set in " + p + " (off)");
    v = &(*v)[k];
  }
  std::string s = v->is_string() ? v->get<std::string>() : "";
  if(s == "view" || s == "on") {
    if(why) *why = "the Webull live switch is " + s;
    return s == "on" ? SwitchLevel::On : SwitchLevel::View;
  }
  return off("the Webull live switch is " + (s.empty() ? std::string("not a level") : s) + " in " + p);
}

// ---- request, answer, buckets, line

Json depth_request(const std::string &symbol, int levels) {
  return Json{{"symbol", upper(symbol)}, {"category", "US_STOCK"}, {"depth", levels}, {"overnight_required", false}};
}

Book parse_depth(const Json &body, int levels) {
  Book b;
  const Json *item = &body;
  if(item->is_object() && item->contains("data") && ((*item)["data"].is_array() || (*item)["data"].is_object())) item = &(*item)["data"];
  static const Json empty = Json::object();
  if(item->is_array()) item = item->empty() ? &empty : &(*item)[0];
  if(!item->is_object()) return b;
  auto side = [&](const char *key) {
    std::vector<Level> out;
    if(!item->contains(key) || !(*item)[key].is_array()) return out;
    for(const auto &lv : (*item)[key]) {
      if(!lv.is_object()) continue;
      auto p = num(lv.contains("price") ? lv["price"] : Json()), s = num(lv.contains("size") ? lv["size"] : Json());
      if(p && *p > 0 && s && *s >= 0) out.push_back({*p, *s});
    }
    return out;
  };
  b.bids = side("bids");
  b.asks = side("asks");
  auto lt = [](const Level &a, const Level &c) { return a.price < c.price || (a.price == c.price && a.size < c.size); };
  std::sort(b.bids.begin(), b.bids.end(), [&](const Level &a, const Level &c) { return lt(c, a); });
  std::sort(b.asks.begin(), b.asks.end(), lt);
  size_t n = static_cast<size_t>(std::max(1, std::min(levels, kDepthLevelsMax)));
  if(b.bids.size() > n) b.bids.resize(n);
  if(b.asks.size() > n) b.asks.resize(n);
  return b;
}

Json depth_buckets(const Book &b) {
  Json out = Json::object();
  for(const char *k : {"book", "spread", "spread_trend", "imbalance", "full_book", "wall_above_within_pct", "wall_below_within_pct",
                       "sell_wall_price_up", "buy_wall_price_down", "turnover_vs_spread", "spoof_seen", "tape_side"})
    out[k] = kUnknown;
  out["book"] = "none";
  const auto &bids = b.bids, &asks = b.asks;
  if(bids.empty() && asks.empty()) return out;
  bool deep = std::max(bids.size(), asks.size()) > 1;
  out["book"] = deep ? "level2" : "level1";
  double ref = 0;
  if(!bids.empty() && !asks.empty() && asks[0].price >= bids[0].price) {
    double mid = (bids[0].price + asks[0].price) / 2;
    ref = mid;
    if(mid > 0) {
      double sp = 100 * (asks[0].price - bids[0].price) / mid;
      out["spread"] = sp <= kSpreadTightPct ? "tight" : sp > kSpreadWidePct ? "wide" : "normal";
    }
    double bs = side_shares(bids, bids[0].price * (1 - kNearPct), bids[0].price);
    double as = side_shares(asks, asks[0].price, asks[0].price * (1 + kNearPct));
    if(as > 0 || bs > 0) {
      double r = as > 0 ? bs / as : std::numeric_limits<double>::infinity();
      out["imbalance"] = r >= kImbalanceStrong ? "strong_bid" : r <= 1 / kImbalanceStrong ? "strong_ask" : "balanced";
    }
  }
  // full_book: all the bid shares of the book read against all the ask shares (the old OSA owner_reads)
  double tb = 0, ta = 0;
  for(const auto &l : bids) tb += l.size;
  for(const auto &l : asks) ta += l.size;
  if(ta > 0 && tb > 0 && std::min(bids.size(), asks.size()) > 1) {
    double r = tb / ta;
    out["full_book"] = r >= 2.0 ? "buyers_strong" : r >= 1.25 ? "buyers_lead" : r <= 0.5 ? "sellers_strong" : r <= 0.8 ? "sellers_lead" : "balanced";
  }
  if(deep && ref > 0) {
    out["wall_above_within_pct"] = wall_near(asks, ref, ref * (1 + kWallPct));
    out["wall_below_within_pct"] = wall_near(bids, ref * (1 - kWallPct), ref);
  }
  return out;
}

Json depth_metrics(const Book &b) {
  Json out = depth_buckets(b);
  Json m = Json{{"book", out["book"]}, {"full_book", out["full_book"]}, {"imbalance", out["imbalance"]}, {"spread", out["spread"]},
                {"wall_above", out["wall_above_within_pct"] == "yes"}, {"wall_below", out["wall_below_within_pct"] == "yes"}};
  auto r4 = [](double v) { return std::round(v * 10000) / 10000; };
  const auto &bids = b.bids, &asks = b.asks;
  double tb = 0, ta = 0;
  for(const auto &l : bids) tb += l.size;
  for(const auto &l : asks) ta += l.size;
  if(ta > 0 && tb > 0 && std::min(bids.size(), asks.size()) > 1) m["ratio"] = r4(tb / ta);
  if(!bids.empty() && !asks.empty() && asks[0].price >= bids[0].price) {
    double mid = (bids[0].price + asks[0].price) / 2;
    if(mid > 0) m["spread_pct"] = r4(100 * (asks[0].price - bids[0].price) / mid);
    double bs = side_shares(bids, bids[0].price * (1 - kNearPct), bids[0].price);
    double as = side_shares(asks, asks[0].price, asks[0].price * (1 + kNearPct));
    if(as > 0 && bs > 0) m["near_ratio"] = r4(bs / as);
  }
  return m;
}

std::string level2_metrics_path(const std::string &prod_data, const std::string &day) {
  return (fs::path(prod_data) / "var" / "level2" / (day + ".jsonl")).string();
}

std::string level2_backoff_path(const std::string &prod_data) {
  return (fs::path(prod_data) / "var" / "level2" / "backoff.json").string();
}

Json shadow_line(const std::string &ticker, const Json &buckets, Ts now, const std::string &source, const std::string &core) {
  Json line = Json{{"time", cal::et_iso(now).substr(0, 19)}, {"ticker", upper(ticker)}, {"source", source}, {"core", core}};
  for(const char *k : {"full_book", "imbalance", "spread", "spread_trend", "sell_wall_price_up", "buy_wall_price_down", "turnover_vs_spread",
                       "wall_above_within_pct", "wall_below_within_pct", "spoof_seen", "tape_side"})
    line[k] = buckets.is_object() && buckets.contains(k) ? buckets[k] : Json(kUnknown);
  return line;
}

std::string shadow_path(const std::string &out_root, const std::string &day) {
  return (fs::path(out_root) / "proc" / "osa_forecast" / day / "level2.jsonl").string();
}

std::string level2_not_symbols_path(const std::string &prod_data, const std::string &day) {
  return (fs::path(prod_data) / "var" / "level2" / ("not_symbols_" + day + ".json")).string();
}

bool depth_not_a_symbol(const std::string &error_class, const std::string &error) {
  return error_class == "reject" && error.find("INVALID_SYMBOL") != std::string::npos;
}

std::string depth_calls_path(const std::string &prod_data) {
  return (fs::path(prod_data) / "brokers" / "webull" / "live" / "depth_calls.jsonl").string();
}

// ---- the gate and the read

DepthGate depth_gate(const std::string &repo, const std::string &prod_data, const DepthOptions &o) {
  DepthGate g;
  if(!o.depth_shadow) {
    g.why = "depth_shadow is off";
    return g;
  }
  std::string why;
  if(halt_on(prod_data, &why)) {
    g.why = "HALT: " + why;
    return g;
  }
  g.level = webull_live_level(prod_data, &why);
  if(g.level == SwitchLevel::Off) {
    g.why = why;
    return g;
  }
  NetworkSwitch net = load_broker_network(repo, prod_data);
  if(!net.enabled) {
    g.why = net.why;
    return g;
  }
  g.go = true;
  g.why = std::string("the Webull live switch is ") + level_name(g.level) + ", " + net.why;
  return g;
}

DepthRun run_depth_shadow(const DepthRunOptions &ro, const DepthOptions &o, const EnvFn &env, const DepthTransport &transport) {
  DepthRun run;
  run.gate = depth_gate(ro.repo, ro.prod_data, o);
  if(!run.gate.go) return run;   // off: no key read, no call, nothing written
  std::vector<std::string> syms;
  for(const auto &s : ro.symbols) {
    std::string u = upper(s);
    if(valid_symbol(u) && std::find(syms.begin(), syms.end(), u) == syms.end()) syms.push_back(u);
    if(static_cast<int>(syms.size()) >= o.max_symbols) break;
  }
  if(syms.empty()) {
    run.error = "no symbols to read";
    return run;
  }
  // the keys: only now, after every switch said yes
  run.keys_read = true;
  std::vector<std::pair<std::string, std::string>> keys;
  for(const char *k : {"WEBULL_LIVE_APP_KEY", "WEBULL_LIVE_APP_SECRET"}) {
    std::string v = env ? env(k) : std::string();
    if(v.empty()) {
      run.error = std::string(k) + " is not in this process's environment (nothing sent)";
      return run;
    }
    keys.push_back({k, v});
  }
  Redactor redact;
  for(const auto &kv : keys) redact.add(kv.second);
  std::string calls = depth_calls_path(ro.prod_data);
  cal::Date day = cal::to_et(ro.now).date;
  std::string line_path = ro.out_root.empty() ? "" : shadow_path(ro.out_root, cal::iso(day));
  if(!line_path.empty() && !ro.protected_root.empty() && !output_allowed(ro.prod_data, line_path, ro.protected_root)) {
    run.error = "the output root is inside the old OSA's data root and was not handed over: nothing read";
    return run;
  }
  // Level 2 trading (docs/level2.md): after a rate refusal no call until the back-off ends
  std::string backoff = level2_backoff_path(ro.prod_data);
  {
    J bo;
    if(read_json(backoff, bo) && bo.value("until", Ts(0)) > ro.now) {
      run.error = "backing off after a rate refusal until " + cal::et_iso(bo.value("until", Ts(0))) + ": nothing read";
      return run;
    }
  }
  auto clock_now = [&ro]() { return ro.clock ? std::max(ro.clock(), ro.now) : ro.now; };
  std::vector<Ts> window;   // the calls of the rate window (the file read once a run), by each call's own time
  for(const J &r : read_jsonl(calls)) {
    Ts t = r.value("ts", Ts(0));
    if(t >= ro.now - o.rate_window_sec && t <= ro.now) window.push_back(t);
  }
  // the calls still in the window at t: a call of second S counts through S + rate_window_sec (whole seconds, so never
  // over rate_calls in any real rate_window_sec)
  auto in_window = [&](Ts t) {
    window.erase(std::remove_if(window.begin(), window.end(), [&](Ts c) { return c < t - o.rate_window_sec; }), window.end());
    return static_cast<int>(window.size());
  };
  std::string metrics_path = level2_metrics_path(ro.prod_data, cal::iso(day));
  // A501: the symbols Webull refused today as not its symbols (BRK-B on 12/24): no call, no failure
  const std::string not_path = level2_not_symbols_path(ro.prod_data, cal::iso(day));
  std::vector<std::string> not_syms;
  {
    J ns;
    if(read_json(not_path, ns) && ns.is_object() && ns.contains("symbols") && ns["symbols"].is_array())
      for(const auto &x : ns["symbols"])
        if(x.is_string()) not_syms.push_back(x.get<std::string>());
  }
  for(const auto &sym : syms) {
    if(std::find(not_syms.begin(), not_syms.end(), sym) != not_syms.end()) continue;
    Ts at = clock_now();
    int used = in_window(at);
    while(used >= o.rate_calls && ro.sleep_sec && ro.deadline > 0 && !window.empty()) {   // pace: wait for room
      Ts free_at = *std::min_element(window.begin(), window.end()) + o.rate_window_sec + 1;
      if(free_at > ro.deadline) break;
      ro.sleep_sec(static_cast<int>(std::max<Ts>(1, free_at - at)));
      Ts again = clock_now();
      at = again > at ? again : free_at;   // a clock that did not move (a test's): the time waited for
      used = in_window(at);
    }
    if(used >= o.rate_calls) {
      run.error = "the depth rate window is full (" + std::to_string(o.rate_calls) + " a " + std::to_string(o.rate_window_sec) + " s): the rest skipped";
      run.window_full = true;
      break;
    }
    DepthRead d;
    d.symbol = sym;
    J log = J{{"time", cal::et_iso(at)}, {"ts", at}, {"symbol", sym}, {"levels", o.depth_levels}};
    d.called = true;
    try {
      Json body = transport(depth_request(sym, o.depth_levels), keys);
      Book b = parse_depth(body, o.depth_levels);
      d.ok = true;
      d.bids = static_cast<int>(b.bids.size());
      d.asks = static_cast<int>(b.asks.size());
      d.buckets = depth_buckets(b);
      d.metrics = depth_metrics(b);
      log["result"] = "ok";
      log["book"] = d.buckets["book"];
    } catch(const BrokerError &e) {
      d.error = redact(e.what());
      d.error_class = e.error_class;
      log["result"] = e.error_class.empty() ? "error" : e.error_class;
    } catch(const std::exception &e) {
      d.error = redact(e.what());
      d.error_class = "bridge";
      log["result"] = "bridge";
    }
    if(!d.error.empty()) log["error"] = d.error;
    if(!d.ok && depth_not_a_symbol(d.error_class, d.error)) {
      d.not_a_symbol = true;
      not_syms.push_back(sym);
      J ns = J{{"symbols", J::array()}, {"why", "Webull's depth read answered INVALID_SYMBOL (A501)"}};
      for(const auto &x : not_syms) ns["symbols"].push_back(x);
      std::error_code mk;
      fs::create_directories(fs::path(not_path).parent_path(), mk);
      atomic_write(not_path, ns.dump() + "\n");
    }
    append_jsonl(calls, log);
    window.push_back(at);
    if(d.ok && d.metrics.is_object() && d.metrics.value("book", "") == "level2") {   // derived numbers only
      Json m = d.metrics;
      m["t"] = at;
      m["time"] = cal::et_iso(at).substr(0, 19);
      m["symbol"] = sym;
      append_jsonl(metrics_path, m);
    }
    if(d.error_class == "rate") {   // Webull said too many: back off, skip the rest of this run
      append_jsonl(calls, J{{"time", cal::et_iso(at)}, {"ts", at}, {"symbol", sym}, {"result", "backoff"},
                            {"until", at + kRateBackoffSec}});
      atomic_write(backoff, J{{"until", at + kRateBackoffSec}, {"since", cal::et_iso(at)}, {"symbol", sym}}.dump() + "\n");
      run.error = "rate refusal on " + sym + ": backing off " + std::to_string(kRateBackoffSec) + " s, the rest skipped";
      run.reads.push_back(std::move(d));
      break;
    }
    if(d.ok && !line_path.empty() && d.buckets.value("book", "") == "level2" && d.buckets.value("full_book", kUnknown) != std::string(kUnknown))
      d.written = append_jsonl(line_path, shadow_line(sym, d.buckets, at));
    run.reads.push_back(std::move(d));
  }
  return run;
}

std::vector<std::string> day_position_symbols(const std::string &prod_data) {
  std::vector<std::string> out;
  for(const char *f : {"day_symbols.json", "day_symbols_ai.json"}) {
    J j;
    if(!read_json((fs::path(prod_data) / "var" / "cores" / f).string(), j) || !j.is_object() || !j.contains("symbols") || !j["symbols"].is_array()) continue;
    for(const auto &s : j["symbols"])
      if(s.is_string()) {
        std::string u = upper(s.get<std::string>());
        if(valid_symbol(u) && std::find(out.begin(), out.end(), u) == out.end()) out.push_back(u);
      }
  }
  return out;
}

std::vector<std::string> ai_candidate_symbols(const std::string &prod_data, const cal::Date &day, const std::string &model_want) {
  std::vector<std::string> out;
  std::error_code ec;
  const fs::path cores = fs::path(prod_data) / "cores";
  std::vector<std::string> names;
  for(auto it = fs::directory_iterator(cores, ec); !ec && it != fs::directory_iterator(); it.increment(ec))
    if(it->is_directory(ec)) names.push_back(it->path().filename().string());
  std::sort(names.begin(), names.end());
  const std::string d = cal::iso(day), stamp = "context_" + std::string(d).replace(4, 1, "_").replace(7, 1, "_");
  for(const auto &n : names) {
    J core;
    if(!read_json((cores / n / "core.json").string(), core) || !core.is_object()) continue;
    const std::string model = core.value("model", "");
    if((model != "ai_trader" && model != "hold_ai") || (!model_want.empty() && model != model_want)) continue;
    // the day AI writes <core>/<day>/ai/context_<Y_M_D>_<H_M_S>.json, the hold AI <core>/hold/ai/<day>/: the newest
    // of today's contexts
    fs::path dir = model == "ai_trader" ? cores / n / d / "ai" : cores / n / "hold" / "ai" / d;
    std::string newest;
    for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
      std::string f = it->path().filename().string();
      if(f.rfind(stamp, 0) == 0 && f.size() > 5 && f.substr(f.size() - 5) == ".json" && f > newest) newest = f;
    }
    ec.clear();
    J c;
    if(newest.empty() || !read_json((dir / newest).string(), c) || !c.is_object()) continue;
    for(const char *k : {"candidates", "ideas"}) {
      if(!c.contains(k) || !c[k].is_array()) continue;
      for(const auto &x : c[k]) {
        if(!x.is_object() || !x.contains("ticker") || !x["ticker"].is_string()) continue;
        std::string u = upper(x["ticker"].get<std::string>());
        if(valid_symbol(u) && std::find(out.begin(), out.end(), u) == out.end()) out.push_back(u);
      }
    }
  }
  return out;
}

std::vector<std::string> depth_symbols(const std::vector<std::string> &held, const std::vector<std::string> &ai,
                                       const std::vector<std::string> &day_list, int max_symbols, Ts now,
                                       const std::vector<std::string> &hold_ai, const std::vector<std::string> &wanted) {
  std::vector<std::string> syms;
  auto has = [&syms](const std::string &u) { return std::find(syms.begin(), syms.end(), u) != syms.end(); };
  auto add_all = [&](const std::vector<std::string> &group) {
    for(const auto &t : group) {
      std::string u = upper(t);
      if(static_cast<int>(syms.size()) < max_symbols && !has(u)) syms.push_back(u);
    }
  };
  add_all(held);
  add_all(wanted);   // 12/24: the books an entry waited for, before the candidates and the day list
  add_all(ai);
  std::vector<std::string> list;
  for(const auto &t : day_list) {
    std::string u = upper(t);
    if(!has(u) && std::find(list.begin(), list.end(), u) == list.end()) list.push_back(u);
  }
  size_t room = static_cast<size_t>(std::max(0, max_symbols - static_cast<int>(syms.size())));
  if(!list.empty() && room > 0) {   // the rest of max_symbols a run, in turn: the next ones each minute
    size_t n = list.size(), k = std::min(n, room);
    size_t start = static_cast<size_t>((now / 60) % static_cast<Ts>((n + k - 1) / k)) * k;
    for(size_t i = 0; i < k; i++) syms.push_back(list[(start + i) % n]);
  }
  add_all(hold_ai);   // last: the hold AI cores' swing ideas, with what room the day list leaves
  return syms;
}

std::vector<std::string> day_list_symbols(const std::string &out_root) {
  std::vector<std::string> out;
  std::string text;
  if(!read_text((fs::path(out_root) / "screeners" / "sip" / "reports" / "sip_daytrade_top10.csv").string(), text)) return out;
  auto fields = [](const std::string &line) {   // one CSV line (quoted fields with commas kept whole)
    std::vector<std::string> f(1);
    bool q = false;
    for(size_t i = 0; i < line.size(); i++) {
      char c = line[i];
      if(c == '"') {
        if(q && i + 1 < line.size() && line[i + 1] == '"') {
          f.back() += '"';
          i++;
        } else q = !q;
      } else if(c == ',' && !q) f.emplace_back();
      else if(c != '\r') f.back() += c;
    }
    return f;
  };
  size_t pos = 0;
  int col = -1;
  while(pos < text.size()) {
    size_t nl = text.find('\n', pos);
    std::string line = text.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos);
    pos = nl == std::string::npos ? text.size() : nl + 1;
    if(line.empty()) continue;
    std::vector<std::string> f = fields(line);
    if(col < 0) {
      for(size_t i = 0; i < f.size(); i++)
        if(f[i] == "Ticker") col = static_cast<int>(i);
      if(col < 0) return out;
      continue;
    }
    if(col < static_cast<int>(f.size())) {
      std::string u = upper(f[col]);
      if(valid_symbol(u) && std::find(out.begin(), out.end(), u) == out.end()) out.push_back(u);
    }
  }
  return out;
}

int depth_shadow_command(const std::vector<std::string> &args, const std::string &repo, const std::string &prod_data,
                         const std::string &osa_data, Ts now, std::ostream &out, std::ostream &err) {
  bool dry = false;
  std::vector<std::string> syms;
  bool given = false;
  for(size_t i = 0; i < args.size(); i++) {
    if(args[i] == "--dry-run") dry = true;
    else if(args[i] == "--symbols" && i + 1 < args.size()) {
      given = true;
      std::string s = args[++i], w;
      for(char c : s + ",") {
        if(c == ',') {
          if(!w.empty()) syms.push_back(w);
          w.clear();
        } else if(!std::isspace(static_cast<unsigned char>(c))) w += c;
      }
    } else {
      err << "osa broker depth-shadow [--symbols A,B] [--dry-run]\n";
      return 2;
    }
  }
  DepthOptions o;
  std::vector<std::string> errors;
  if(!load_depth_options(repo, prod_data, o, errors)) {
    for(const auto &e : errors) err << "osa broker depth-shadow: " << e << "\n";
    return 2;
  }
  {   // 12/24: the wanted list's one setting, told to the cores' side through its flag (level2_book.h)
    std::error_code fe;
    const std::string flag = level2_wanted_flag_path(prod_data);
    if(o.wanted_list) {
      fs::create_directories(fs::path(flag).parent_path(), fe);
      if(!fs::exists(flag, fe)) atomic_write(flag, "wanted_list is on in the depth settings\n");
    } else fs::remove(flag, fe);
  }
  DepthGate g = depth_gate(repo, prod_data, o);
  out << (g.go ? "depth shadow on: " : "depth shadow off: ") << g.why << "\n";
  OutputRoot root = read_output_root(prod_data);
  if(!given) {
    // Level 2 trading (docs/level2.md): every open day position and working order first (the managers'
    // day_symbols files), then the day AI cores' candidates (their newest context today), then the day list (in turn
    // when max_symbols is short), then the hold AI cores' ideas with the room left
    const cal::Date today = cal::to_et(now).date;
    syms = depth_symbols(day_position_symbols(prod_data), ai_candidate_symbols(prod_data, today, "ai_trader"),
                         day_list_symbols(root.root), o.max_symbols, now, ai_candidate_symbols(prod_data, today, "hold_ai"),
                         o.wanted_list ? level2_wanted(prod_data, today, now) : std::vector<std::string>{});
  }
  if(dry || !g.go) {
    out << "symbols: " << (syms.empty() ? std::string("(none)") : "") ;
    for(size_t i = 0; i < syms.size(); i++) out << (i ? "," : "") << syms[i];
    out << (dry ? " (dry run: no key read, nothing sent)" : "") << "\n";
    return 0;
  }
  DepthRunOptions ro;
  ro.repo = repo;
  ro.prod_data = prod_data;
  ro.out_root = root.root;
  ro.protected_root = osa_data;
  ro.symbols = syms;
  ro.now = now;
  // each call stamped with its real time, and paced inside the window up to the job's deadline (the manager's
  // OSA_JOB_DEADLINE, 5 s kept for the end; by hand: 45 s)
  ro.clock = []() { return static_cast<Ts>(std::time(nullptr)); };
  ro.sleep_sec = [](int s) { std::this_thread::sleep_for(std::chrono::seconds(s)); };
  {
    const char *dl = std::getenv("OSA_JOB_DEADLINE");
    Ts d = dl && *dl ? static_cast<Ts>(std::atoll(dl)) : 0;
    ro.deadline = d > now ? d - 5 : now + 45;
  }
  EnvFn env = [](const std::string &k) {
    const char *v = std::getenv(k.c_str());
    return v ? std::string(v) : std::string();
  };
  DepthRun run;
  try {
    run = run_depth_shadow(ro, o, env, bridge_depth_transport(repo));
  } catch(const std::exception &e) {   // the bridge could not be started; its text carries no key
    err << "osa broker depth-shadow: " << e.what() << "\n";
    return 1;
  }
  bool bad = !run.error.empty() && !run.window_full;   // the run's own rate window is a pause, not a failure
  for(const auto &d : run.reads) {
    if(d.not_a_symbol) {   // A501: not a failure; later runs today skip it
      out << d.symbol << ": skipped, not a Webull symbol (" + d.error_class + "): " + d.error << "\n";
      continue;
    }
    out << d.symbol << ": " << (d.ok ? std::string("read, book ") + d.buckets.value("book", std::string("none")) + (d.written ? ", recorded" : "")
                                     : "failed (" + d.error_class + "): " + d.error) << "\n";
    if(!d.ok) bad = true;
  }
  if(!run.error.empty()) err << "osa broker depth-shadow: " << run.error << "\n";
  return bad ? 1 : 0;
}

DepthTransport bridge_depth_transport(const std::string &repo, double timeout_sec) {
  auto holder = std::make_shared<std::unique_ptr<BridgeBroker>>();
  return [holder, repo, timeout_sec](const Json &request, const std::vector<std::pair<std::string, std::string>> &keys) -> Json {
    if(!*holder) {
      std::vector<std::string> argv = {"python3", "-m", "osa_broker.bridge", "--api", "webull_depth", "--mode", "live", "--read-only"};
      *holder = std::make_unique<BridgeBroker>("webull_depth", Mode::Live, true, Capabilities{true, true, false}, argv,
                                               (fs::path(repo) / "python" / "osa_broker").string(), timeout_sec, keys);
    }
    return (*holder)->request("depth_quote", request);
  };
}

}  // namespace brokerapi
}  // namespace osa
