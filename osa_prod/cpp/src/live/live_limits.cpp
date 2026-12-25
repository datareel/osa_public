// SPDX-License-Identifier: GPL-3.0-or-later
#include "live_limits.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <filesystem>

#include "audit.h"
#include "calendar.h"

namespace fs = std::filesystem;

namespace osa {

const std::vector<std::string> &live_limit_keys() {
  static const std::vector<std::string> k = {
      "max_position_dollars", "max_total_exposure",   "max_risk_per_trade", "max_daily_loss",
      "max_drawdown_from_peak", "min_price",          "max_price",          "max_shares",
      "max_open_positions",   "max_orders_per_minute", "max_orders_per_day"};
  return k;
}

std::string live_limits_path(const std::string &root) { return (fs::path(root) / "etc" / "live_limits.json").string(); }
std::string live_switch_path(const std::string &root) { return (fs::path(root) / "etc" / "live_switch.json").string(); }

namespace {
bool secret_like(const std::string &k) {
  std::string s = k;
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  for(const char *w : {"secret", "token", "password", "key", "account", "credential"})
    if(s.find(w) != std::string::npos) return true;
  return false;
}
}  // namespace

bool load_live_limits(const std::string &path, LiveLimits &out, std::vector<std::string> &errors) {
  errors.clear();
  J j;
  std::string why;
  if(!read_json(path, j, &why)) {
    errors.push_back("live_limits: " + (fs::exists(path) ? why : path + " is missing (the owner writes it by hand)"));
    return false;
  }
  if(!j.is_object()) {
    errors.push_back("live_limits: " + path + " must be a JSON object");
    return false;
  }
  const auto &keys = live_limit_keys();
  for(auto it = j.begin(); it != j.end(); ++it) {
    if(it.key() == "comment" || it.key() == "updated") continue;   // the owner's own notes
    if(secret_like(it.key())) errors.push_back("live_limits." + it.key() + ": no key or account detail goes in this file");
    else if(std::find(keys.begin(), keys.end(), it.key()) == keys.end()) errors.push_back("live_limits." + it.key() + ": unknown ceiling");
  }
  LiveLimits l;
  auto get = [&](const std::string &k) -> double {
    if(!j.contains(k)) {
      errors.push_back("live_limits." + k + ": missing (every ceiling is required)");
      return 0;
    }
    if(!j[k].is_number() || !std::isfinite(j[k].get<double>()) || j[k].get<double>() <= 0) {
      errors.push_back("live_limits." + k + ": must be a number above 0");
      return 0;
    }
    return j[k].get<double>();
  };
  auto whole = [&](const std::string &k) -> long long {
    double d = get(k);
    if(d > 0 && (!j[k].is_number_integer())) {
      errors.push_back("live_limits." + k + ": must be a whole number");
      return 0;
    }
    return static_cast<long long>(d);
  };
  l.max_position_dollars = get("max_position_dollars");
  l.max_total_exposure = get("max_total_exposure");
  l.max_risk_per_trade = get("max_risk_per_trade");
  l.max_daily_loss = get("max_daily_loss");
  l.max_drawdown_from_peak = get("max_drawdown_from_peak");
  l.min_price = get("min_price");
  l.max_price = get("max_price");
  l.max_shares = whole("max_shares");
  l.max_open_positions = static_cast<int>(whole("max_open_positions"));
  l.max_orders_per_minute = static_cast<int>(whole("max_orders_per_minute"));
  l.max_orders_per_day = static_cast<int>(whole("max_orders_per_day"));
  if(l.min_price > 0 && l.max_price > 0 && l.min_price >= l.max_price) errors.push_back("live_limits: min_price must be under max_price");
  if(!errors.empty()) return false;
  out = l;
  return true;
}

ProdLimits effective_limits(const CoreConfig &cfg, const LiveLimits &l) {
  ProdLimits p;
  p.trade = cfg.trade;
  LiveCeilings c;
  c.max_position_dollars = l.max_position_dollars;
  c.max_risk_per_trade = l.max_risk_per_trade;
  c.max_daily_loss = l.max_daily_loss;
  c.max_open_positions = l.max_open_positions;
  c.max_total_exposure = l.max_total_exposure;
  c.max_shares = l.max_shares;
  c.min_price = l.min_price;
  c.max_price = l.max_price;
  apply_live_ceilings(p.trade, c);
  auto stricter = [](double own, double ceiling) { return own > 0 ? std::min(own, ceiling) : ceiling; };
  p.max_drawdown_from_peak = stricter(cfg.live.max_drawdown_from_peak, l.max_drawdown_from_peak);
  p.max_orders_per_minute = static_cast<int>(stricter(cfg.live.max_orders_per_minute, l.max_orders_per_minute));
  p.max_orders_per_day = static_cast<int>(stricter(cfg.live.max_orders_per_day, l.max_orders_per_day));
  return p;
}

std::vector<std::string> over_ceiling(const CoreConfig &cfg, const LiveLimits &l) {
  std::vector<std::string> out;
  auto over = [&](const char *k, double own, double ceiling) {
    if(own > ceiling) out.push_back(std::string(k) + ": the core asks " + J(own).dump() + ", the ceiling is " + J(ceiling).dump());
  };
  const TradeSettings &t = cfg.trade;
  over("max_position_dollars", t.max_position_dollars, l.max_position_dollars);
  over("max_total_exposure", t.max_total_exposure, l.max_total_exposure);
  over("max_risk_per_trade", t.max_risk_per_trade, l.max_risk_per_trade);
  over("max_daily_loss", t.max_daily_loss, l.max_daily_loss);
  if(t.max_price <= 0 && l.max_price > 0)   // 0: no ceiling asked, over any ceiling
    out.push_back("max_price: the core asks none, the ceiling is " + J(l.max_price).dump());
  else over("max_price", t.max_price, l.max_price);
  over("max_shares", static_cast<double>(t.max_shares), static_cast<double>(l.max_shares));
  over("max_open_positions", t.max_open_positions, l.max_open_positions);
  if(t.min_price < l.min_price)
    out.push_back("min_price: the core asks " + J(t.min_price).dump() + ", the floor is " + J(l.min_price).dump());
  over("live.max_drawdown_from_peak", cfg.live.max_drawdown_from_peak, l.max_drawdown_from_peak);
  over("live.max_orders_per_minute", cfg.live.max_orders_per_minute, l.max_orders_per_minute);
  over("live.max_orders_per_day", cfg.live.max_orders_per_day, l.max_orders_per_day);
  return out;
}

const char *switch_name(SwitchState s) {
  switch(s) {
    case SwitchState::Live: return "live";
    case SwitchState::Paper: return "paper";
    default: return "off";
  }
}

SwitchState live_switch(const std::string &root, const std::string &core, std::string *why) {
  J j;
  std::string err;
  std::string path = live_switch_path(root);
  auto off = [&](const std::string &w) {
    if(why) *why = w;
    return SwitchState::Off;
  };
  if(!read_json(path, j, &err)) return off(fs::exists(path) ? "the live switch file can't be read: off" : "no live switch file: off");
  if(!j.is_object() || !j.contains(core)) return off("no switch for " + core + ": off");
  if(!j[core].is_string()) return off("the switch for " + core + " is not text: off");
  std::string v = j[core].get<std::string>();
  if(v == "live") return why ? (*why = "switch live", SwitchState::Live) : SwitchState::Live;
  if(v == "paper") return why ? (*why = "switch paper", SwitchState::Paper) : SwitchState::Paper;
  return off(v == "off" ? "switch off" : "the switch for " + core + " is '" + v + "' (not live, paper or off): off");
}

std::string promotions_dir(const std::string &root, const std::string &core) {
  return (fs::path(root) / "cores" / core / "promotions").string();
}

std::string latest_promotion(const std::string &root, const std::string &core) {
  std::string best;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(promotions_dir(root, core), ec)) {
    std::string n = e.path().filename().string();
    cal::Date d;
    if(n.size() == 15 && n.substr(10) == ".json" && cal::parse_date(n.substr(0, 10), d)) {
      J j;
      if(read_json(e.path().string(), j) && j.is_object() && j.value("core", "") == core && j.value("ok", false))
        best = std::max(best, n.substr(0, 10));
    }
  }
  return best;
}

namespace {
ProdDecision gate_of(const CoreConfig &cfg, const std::string &root, bool seen) {
  ProdDecision d;
  d.limits.trade = cfg.trade;
  if(cfg.run_mode == RunMode::Virtual) {
    d.reason = "virtual";
    return d;
  }
  d.prod = true;
  if(root.empty()) {
    d.refuse = true;
    d.reason = "PROD refused: no data root ($OSA_PROD_DATA) for etc/live_limits.json";
    return d;
  }
  LiveLimits l;
  std::vector<std::string> errs;
  if(!load_live_limits(live_limits_path(root), l, errs)) {
    d.refuse = true;
    d.reason = "PROD refused: ";
    for(size_t i = 0; i < errs.size(); i++) d.reason += (i ? "; " : "") + errs[i];
    return d;
  }
  d.limits = effective_limits(cfg, l);
  std::string promo = latest_promotion(root, cfg.name);
  std::string sw_why;
  SwitchState sw = live_switch(root, cfg.name, &sw_why);
  if(seen) audit::live_switch_seen(cfg.name, switch_name(sw), sw_why);
  if(promo.empty()) {
    d.reason = "not promoted (osa core promote " + cfg.name + "): the virtual broker";
    return d;
  }
  if(sw == SwitchState::Off) {
    d.reason = sw_why + " (promoted " + promo + "): the virtual broker";
    return d;
  }
  d.use_broker = true;
  d.mode = (sw == SwitchState::Paper || cfg.run_mode == RunMode::Paper) ? RunMode::Paper : RunMode::Live;
  d.reason = std::string("PROD ") + run_mode_name(d.mode) + " on " + broker_name(cfg.broker) + " (promoted " + promo + ", " + sw_why + ")";
  return d;
}
}  // namespace

ProdDecision prod_gate(const CoreConfig &cfg, const std::string &root) { return gate_of(cfg, root, true); }

std::string prod_net_check(const CoreConfig &cfg, const std::string &root, RunMode want) {
  if(want == RunMode::Virtual) return "a virtual core makes no broker call";
  ProdDecision d = gate_of(cfg, root, false);   // the files as they are now (no audit line per call)
  if(d.refuse) return d.reason;
  if(!d.use_broker) return d.reason;
  if(d.mode != want)
    return std::string("the core runs ") + run_mode_name(d.mode) + " now (" + d.reason + "), not " + run_mode_name(want);
  return "";
}

J PromoteResult::to_json() const {
  J c = J::array();
  for(const auto &x : checks) {
    J one{{"check", x.name}, {"ok", x.ok}, {"detail", x.detail}};
    if(x.warn) one["warn"] = true;
    c.push_back(one);
  }
  return J{{"ok", ok}, {"checks", c}, {"record", record}};
}

bool promote_regime_matches(const std::string &declared, const std::string &market, std::string &detail) {
  std::string d = declared.empty() ? "any" : declared;
  if(d != "any" && d != "bull" && d != "bear" && d != "neutral") {
    detail = "regime \"" + d + "\" is not bull, bear, neutral or any";
    return false;
  }
  std::string m = market.empty() ? "unknown" : market;
  bool ok = d == "any" || d == m;
  detail = "the core trades " + d + ", the market is " + m;
  return ok;
}

int promote_gate_state(const std::string &root, const std::string &core, std::string &detail) {
  std::string path = (fs::path(root) / "cores" / core / "var" / "gate.json").string();
  if(!fs::exists(path)) {
    detail = "no go-live gate record yet (cores/" + core + "/var/gate.json)";
    return 0;
  }
  J j;
  if(!read_json(path, j) || !j.is_object()) {
    detail = "cores/" + core + "/var/gate.json is not a JSON object";
    return -1;
  }
  auto lower = [](std::string v) {
    for(char &c : v) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return v;
  };
  bool fails = false;
  for(const char *k : {"pass", "passes", "passed", "ok"})
    if(j.contains(k) && j[k].is_boolean() && !j[k].get<bool>()) fails = true;
  for(const char *k : {"status", "result", "gate"})
    if(j.contains(k) && j[k].is_string()) {
      std::string v = lower(j[k].get<std::string>());
      if(v == "fail" || v == "failed" || v == "red" || v == "blocked") fails = true;
    }
  std::string why = j.value("reason", j.value("why", ""));
  detail = fails ? "the go-live gate fails" + (why.empty() ? std::string(" (two red weeks in a row)") : ": " + why)
                 : "the go-live gate passes";
  return fails ? -1 : 1;
}

PromoteResult promote_core(const std::string &repo, const std::string &root, const std::string &core, const std::string &day,
                           const std::string &now_iso, const PromoteOptions &opt) {
  PromoteResult r;
  auto check = [&](const std::string &n, bool ok, const std::string &detail) { r.checks.push_back({n, ok, detail}); };
  std::string regime_note;
  std::string file = (fs::path(root) / "cores" / core / "core.json").string();
  CoreConfig cfg;
  std::vector<std::string> errs;
  bool cfg_ok = load_core_file(file, cfg, errs);
  std::string why;
  for(size_t i = 0; i < errs.size(); i++) why += (i ? "; " : "") + errs[i];
  check("core.json valid", cfg_ok, cfg_ok ? file : why);
  if(cfg_ok) {
    check("core name matches", cfg.name == core, cfg.name);
    bool prod = cfg.run_mode != RunMode::Virtual;
    check("run_mode paper or live", prod, std::string("run_mode ") + run_mode_name(cfg.run_mode) +
                                              (prod ? "" : " (set run_mode paper or live and its broker first)"));
    check("broker named", cfg.broker != BrokerName::Virtual, broker_name(cfg.broker));
  }
  LiveLimits l;
  bool lim_ok = load_live_limits(live_limits_path(root), l, errs);
  why.clear();
  for(size_t i = 0; i < errs.size(); i++) why += (i ? "; " : "") + errs[i];
  check("live_limits present and complete", lim_ok, lim_ok ? live_limits_path(root) : why);
  if(cfg_ok && lim_ok) {
    std::vector<std::string> over = over_ceiling(cfg, l);
    std::string d;
    for(size_t i = 0; i < over.size(); i++) d += (i ? "; " : "") + over[i];
    check("core settings within live_limits", over.empty(), over.empty() ? "every setting at or under its ceiling" : d);
  }
  if(cfg_ok) {
    // the model's tests: a CTest source that exercises this model type, and (a note) a frozen replay of the core
    std::string model = model_name(cfg.model);
    bool tested = false;
    std::error_code ec;
    for(const auto &e : fs::directory_iterator(fs::path(repo) / "osa_prod" / "cpp" / "tests", ec)) {
      if(e.path().extension() != ".cpp") continue;
      std::string text;
      if(read_text(e.path().string(), text) && text.find("\"" + model + "\"") != std::string::npos) {
        tested = true;
        break;
      }
    }
    std::string fixture;
    for(const auto &e : fs::directory_iterator(fs::path(repo) / "osa_prod" / "cpp" / "tests" / "fixtures", ec))
      if(e.path().filename().string().rfind(core + "_", 0) == 0 && fs::exists(e.path() / "expected.json")) fixture = e.path().filename().string();
    check("tests of the model exist", tested,
          tested ? model + " is exercised in cpp/tests" + (fixture.empty() ? " (no frozen replay of this core)" : "; frozen replay " + fixture)
                 : "no CTest source names the model " + model);
  }
  if(cfg_ok && opt.regime_known) {
    J raw;
    read_json(file, raw);
    std::string declared = raw.is_object() && raw.contains("regime") && raw["regime"].is_string() ? raw["regime"].get<std::string>() : "any";
    std::string d;
    bool match = promote_regime_matches(declared, opt.market_regime, d);
    if(!match && !opt.override_reason.empty()) {
      r.checks.push_back({"regime matches the market", true, d + "; overridden: " + opt.override_reason, true});
      regime_note = opt.override_reason;
    } else {
      check("regime matches the market", match, match ? d : d + " (--override \"REASON\" to promote anyway)");
    }
  }
  {
    std::string d;
    int g = promote_gate_state(root, core, d);
    if(g == 0) r.checks.push_back({"go-live gate", true, d, true});
    else check("go-live gate", g > 0, d);
  }
  r.ok = std::all_of(r.checks.begin(), r.checks.end(), [](const PromoteCheck &c) { return c.ok; });
  if(!r.ok) return r;
  std::string path = (fs::path(promotions_dir(root, core)) / (day + ".json")).string();
  J rec{{"core", core},
        {"day", day},
        {"time", now_iso},
        {"ok", true},
        {"run_mode", run_mode_name(cfg.run_mode)},
        {"broker", broker_name(cfg.broker)},
        {"model", model_name(cfg.model)},
        {"checks", r.to_json()["checks"]},
        {"market_regime", opt.regime_known ? J(opt.market_regime.empty() ? "unknown" : opt.market_regime) : J()},
        {"override", regime_note.empty() ? J() : J(regime_note)},
        {"note", "a promotion record only: the owner's etc/live_switch.json decides whether the core trades"}};
  std::string err;
  if(!atomic_write(path, rec.dump(1) + "\n", &err)) {
    r.ok = false;
    r.checks.push_back({"record written", false, err});
    return r;
  }
  r.record = path;
  audit::promote(core, rec);
  return r;
}

}  // namespace osa
