// SPDX-License-Identifier: GPL-3.0-or-later
#include "gate.h"

#include <filesystem>

#include "audit.h"
#include "calendar.h"

namespace fs = std::filesystem;

namespace osa {

J ScoreAlert::to_json() const { return J{{"core", core}, {"key", key}, {"level", level}, {"text", text}, {"push", push}}; }

std::vector<ScoreAlert> score_alerts(const Scorecard &c, bool production) {
  std::vector<ScoreAlert> out;
  if(!c.have_today || !c.today.finished) return out;   // only a finished day is judged
  std::string who = (production ? "PROD core " : "core ") + c.core;
  auto add = [&](const std::string &kind, const std::string &key_tail, const std::string &level, const std::string &text) {
    out.push_back(ScoreAlert{c.core, kind + ":" + c.core + ":" + key_tail, level, text, production});
  };
  if(c.today.color() == "red") {
    add("red_day", c.asof, "info", who + ": red day " + c.asof + " (net " + fmt_dollars(c.today.net) + ")");
    if(c.red_streak >= 3)
      add("red_days_3", c.asof, "warn", who + ": " + std::to_string(c.red_streak) + " red days in a row (to " + c.asof + ")");
  }
  std::string wk = week_of(c.asof);
  for(const WeekResult &w : c.weeks) {
    if(w.week != wk || !w.complete || w.color() != "red" || week_last_trading_day(wk) != c.asof) continue;
    add("red_week", wk, "warn", who + ": red week of " + wk + " (net " + fmt_dollars(w.net) + ")");
    if(c.red_weeks_in_row >= kGateFailRedWeeks)
      add("review_core", wk, "error",
          who + ": review this core: " + std::to_string(c.red_weeks_in_row) + " red weeks in a row; it fails the go-live gate");
  }
  return out;
}

J GateStatus::to_json() const {
  return J{{"schema", "gate/1"},
           {"core", core},
           {"day", day},
           {"updated", updated},
           {"production", production},
           {"status", status},
           {"reasons", reasons},
           {"red_weeks_in_row", red_weeks_in_row},
           {"red_streak", red_streak},
           {"regime", regime},
           {"auto_pause", J{{"after_red_weeks", auto_pause_after}, {"paused", auto_pause}, {"applies", production}}},
           {"scorecard", scorecard}};
}

bool GateStatus::from_json(const J &j, GateStatus &g) {
  if(!j.is_object() || j.value("schema", "") != "gate/1") return false;
  GateStatus x;
  try {
    x.core = j.value("core", "");
    x.day = j.value("day", "");
    x.updated = j.value("updated", "");
    x.production = j.value("production", false);
    x.status = j.value("status", "no_data");
    if(j.contains("reasons") && j["reasons"].is_array())
      for(const J &r : j["reasons"])
        if(r.is_string()) x.reasons.push_back(r.get<std::string>());
    x.red_weeks_in_row = j.value("red_weeks_in_row", 0);
    x.red_streak = j.value("red_streak", 0);
    x.regime = j.value("regime", "any");
    if(j.contains("auto_pause") && j["auto_pause"].is_object()) {
      x.auto_pause_after = j["auto_pause"].value("after_red_weeks", 0);
      x.auto_pause = j["auto_pause"].value("paused", false);
    }
    if(j.contains("scorecard")) x.scorecard = j["scorecard"];
  } catch(...) {
    return false;
  }
  if(x.status != "pass" && x.status != "fail" && x.status != "no_data") return false;
  g = x;
  return true;
}

GateStatus gate_from_scorecard(const Scorecard &c, const CoreConfig &cfg, bool production, Ts now) {
  GateStatus g;
  g.core = c.core;
  g.day = c.asof;
  g.updated = cal::et_iso(now);
  g.production = production;
  g.red_weeks_in_row = c.red_weeks_in_row;
  g.red_streak = c.red_streak;
  g.regime = cfg.regime;
  g.auto_pause_after = auto_pause_rule(cfg).weeks;
  J sc = c.to_json();
  sc.erase("weeks");
  g.scorecard = sc;
  if(c.red_weeks_in_row >= kGateFailRedWeeks) {
    g.status = "fail";
    g.reasons.push_back(std::to_string(c.red_weeks_in_row) + " red weeks in a row (review this core)");
  } else if(c.traded == 0) {
    g.status = "no_data";
    g.reasons.push_back("no traded day yet");
  } else {
    g.status = "pass";
  }
  std::string why;
  g.auto_pause = auto_pause_due(cfg, production, &g, why);
  if(g.auto_pause) g.reasons.push_back(why);
  return g;
}

std::string gate_path(const std::string &prod_data, const std::string &core) {
  return (fs::path(prod_data) / "cores" / core / "var" / "gate.json").string();
}

bool read_gate(const std::string &prod_data, const std::string &core, GateStatus &g, std::string *why) {
  J j;
  std::string p = gate_path(prod_data, core);
  if(!read_json(p, j, why)) return false;
  if(!GateStatus::from_json(j, g)) {
    if(why) *why = p + ": not a gate/1 file";
    return false;
  }
  return true;
}

bool write_gate(const std::string &prod_data, const GateStatus &g, std::string *why) {
  std::string p = gate_path(prod_data, g.core);
  std::error_code ec;
  fs::create_directories(fs::path(p).parent_path(), ec);
  return atomic_write(p, g.to_json().dump(1) + "\n", why);
}

bool gate_allows_promote(const std::string &prod_data, const std::string &core, std::string &why) {
  GateStatus g;
  std::string err;
  if(!read_gate(prod_data, core, g, &err)) {
    why = "no gate status for " + core + " (never scored): allowed";
    return true;
  }
  if(g.status == "fail") {
    why = core + " fails the go-live gate (" + (g.reasons.empty() ? std::string("red weeks") : g.reasons.front()) + ", " + g.day + ")";
    return false;
  }
  why = core + " gate " + g.status + " (" + g.day + ")";
  return true;
}

AutoPauseRule auto_pause_rule(const CoreConfig &cfg) {
  AutoPauseRule r;
  if(cfg.auto_pause_after_red_weeks >= 0) {   // set in core.json: it wins
    r.weeks = cfg.auto_pause_after_red_weeks;
    r.enforce = r.weeks > 0;
    return r;
  }
  r.weeks = kGateFailRedWeeks;   // the default (owner may change): flag in virtual, pause in paper / live
  r.enforce = cfg.run_mode != RunMode::Virtual;
  return r;
}

static std::string pause_words(const CoreConfig &cfg, const AutoPauseRule &r, int red) {
  std::string setting = cfg.auto_pause_after_red_weeks >= 0
                            ? "auto_pause_after_red_weeks " + std::to_string(cfg.auto_pause_after_red_weeks)
                            : std::string("auto_pause_after_red_weeks not set: ") +
                                  (r.enforce ? "on in paper / live" : "flag only in virtual") + " at " + std::to_string(r.weeks);
  return std::to_string(red) + " red weeks in a row (" + setting + ")";
}

bool auto_pause_due(const CoreConfig &cfg, bool production, const GateStatus *gate, std::string &why) {
  why.clear();
  AutoPauseRule r = auto_pause_rule(cfg);
  if(!production || !r.enforce || r.weeks <= 0 || !gate) return false;
  if(gate->red_weeks_in_row < r.weeks) return false;
  why = "auto pause: " + pause_words(cfg, r, gate->red_weeks_in_row) +
        "; new entries paused, open positions managed to their exits";
  return true;
}

std::string auto_pause_path(const std::string &prod_data, const std::string &core) {
  return (fs::path(prod_data) / "cores" / core / "var" / "auto_pause.json").string();
}

bool read_auto_pause(const std::string &prod_data, const std::string &core, AutoPauseState &st) {
  J j;
  st = AutoPauseState();
  if(!read_json(auto_pause_path(prod_data, core), j) || !j.is_object() || j.value("schema", "") != "auto_pause/1") return false;
  st.paused = j.value("paused", false);
  st.cleared = !st.paused && j.contains("cleared");
  st.red_weeks = st.paused ? j.value("red_weeks", 0) : j.value("cleared_red_weeks", 0);
  st.since = j.value("since", "");
  st.why = j.value("why", "");
  return true;
}

bool write_auto_pause(const std::string &prod_data, const std::string &core, const AutoPauseState &st, std::string *why) {
  J j{{"schema", "auto_pause/1"}, {"core", core}, {"paused", st.paused}};
  if(st.paused) {
    j["since"] = st.since;
    j["why"] = st.why;
    j["red_weeks"] = st.red_weeks;
  } else {
    j["cleared"] = st.since;
    j["cleared_red_weeks"] = st.red_weeks;
  }
  std::string p = auto_pause_path(prod_data, core);
  std::error_code ec;
  fs::create_directories(fs::path(p).parent_path(), ec);
  return atomic_write(p, j.dump(1) + "\n", why);
}

PauseMode auto_pause_mode(const CoreConfig &cfg, bool production, const GateStatus *gate, const AutoPauseState *st,
                          std::string &why) {
  why.clear();
  AutoPauseRule r = auto_pause_rule(cfg);
  if(!production || r.weeks <= 0) return PauseMode::None;
  if(st && st->paused && r.enforce) {   // held until the owner clears it
    why = "auto pause since " + st->since + ": " + st->why + " (held until `osa core clear-pause " + cfg.name + "`)";
    return PauseMode::Enforce;
  }
  if(!gate || gate->red_weeks_in_row < r.weeks) return PauseMode::None;
  if(st && st->cleared && gate->red_weeks_in_row <= st->red_weeks) return PauseMode::None;   // cleared, no new red week
  if(!r.enforce) {
    why = "auto pause flag: " + pause_words(cfg, r, gate->red_weeks_in_row) + "; virtual: entries go ahead (review this core)";
    return PauseMode::Flag;
  }
  why = "auto pause: " + pause_words(cfg, r, gate->red_weeks_in_row) +
        "; new entries paused until the owner clears it, open positions managed to their exits";
  return PauseMode::Enforce;
}

bool clear_auto_pause(const std::string &prod_data, const std::string &core, Ts now, std::string &why) {
  AutoPauseState st;
  GateStatus g;
  bool have_gate = read_gate(prod_data, core, g);
  if(!read_auto_pause(prod_data, core, st) || !st.paused) {
    why = core + " is not paused";
    return false;
  }
  AutoPauseState c;
  c.paused = false;
  c.cleared = true;
  c.since = cal::et_iso(now);
  c.red_weeks = have_gate ? g.red_weeks_in_row : st.red_weeks;
  if(!write_auto_pause(prod_data, core, c, &why)) return false;
  audit::auto_pause_cleared(core, J{{"paused_since", st.since}, {"paused_why", st.why}, {"red_weeks", c.red_weeks}}, now);
  why = core + ": auto pause cleared (paused since " + st.since + "); paused again only after a new red week";
  return true;
}

bool raise_once(AlertLog &log, const std::string &key, const std::string &level, const std::string &text, Ts now) {
  for(const J &r : read_jsonl(log.path()))
    if(r.value("key", "") == key) return false;
  return log.raise(key, level, text, now);
}

}  // namespace osa
