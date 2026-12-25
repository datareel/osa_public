// SPDX-License-Identifier: GPL-3.0-or-later
#include "regime_guard.h"

#include <filesystem>

namespace fs = std::filesystem;

namespace osa {

bool regime_matches(const CoreConfig &cfg, const Regime &current, std::string &why) {
  std::string cur = regime_name(current.label);
  if(cfg.regime == "any") {
    why = cfg.name + " declares regime any (trades in every regime)";
    return true;
  }
  if(current.label == RegimeLabel::Unknown) {
    why = "the regime is unknown (" + (current.why.empty() ? std::string("no regime") : current.why) +
          "): not enforced (a missing input is not a refusal)";
    return true;
  }
  if(cfg.regime == cur) {
    why = cfg.name + " declares " + cfg.regime + " and the market is " + cur;
    return true;
  }
  why = cfg.name + " declares " + cfg.regime + " but the market is " + cur + (current.why.empty() ? "" : " (" + current.why + ")");
  return false;
}

std::vector<EntryGuard> entry_guards_for(const CoreConfig &cfg, bool production, const Regime &current, const GateStatus *gate,
                                         const AutoPauseState *pause) {
  std::vector<EntryGuard> g;
  std::string why;
  bool match = regime_matches(cfg, current, why);
  if(production) {
    if(!match) {   // A285: a warning (shadow) unless prod_regime_filter is enforce
      bool enf = cfg.prod_regime_filter == "enforce";
      g.push_back(EntryGuard{"prod_regime_guard", enf, why + (enf ? ": the PROD core opens no new entries" : ": a warning only (prod_regime_filter shadow)")});
    }
    std::string pw;
    PauseMode pm = auto_pause_mode(cfg, true, gate, pause, pw);
    if(pm != PauseMode::None) g.push_back(EntryGuard{"auto_pause", pm == PauseMode::Enforce, pw});
  } else if(!match) {
    g.push_back(EntryGuard{"regime_guard", cfg.regime_filter == "enforce", why});
  }
  return g;
}

Regime read_regime(const std::string &osa_data, const std::string &prod_data, const std::string &day) {
  cal::Date d;
  Regime r;
  if(!cal::parse_date(day, d)) return r;
  J j;
  if(!prod_data.empty() && read_json((fs::path(prod_data) / "regime" / (day + ".json")).string(), j) && j.value("schema", "") == "regime/1")
    return Regime::from_json(j);
  return market_regime(osa_data, "", d);
}

}  // namespace osa
