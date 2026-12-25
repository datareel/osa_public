// SPDX-License-Identifier: GPL-3.0-or-later
// sip_corrections.h: the old OSA's SIP regression corrections, read ONLY to replay a recorded the old OSA run (the
// byte-parity tests; docs/sip_plan.md). osa_prod's own runs apply no corrections and osa_prod fits none (CHANGELOG D34: no
// size / floor file, no nightly fit; sizing comes from the regime and trade_memory). Only the fields the old OSA's plan
// used are kept (sip_regress.h sip_row): per phase (pre / regular / post) score_offset, dip_factor, target_factor,
// stop_factor, features_active, features {name: {mean, sd, points_per_sd}}; and sip_caps. Every other key of the file
// (findings, inputs, counts) is information only and is dropped. A field of the wrong kind refuses the whole file:
// the replay then uses no corrections and says why (a missing file is not a refusal reason: AGENTS rule 11).
#ifndef OSA_SIP_CORRECTIONS_H
#define OSA_SIP_CORRECTIONS_H

#include <string>

#include "sip_io.h"

namespace osa::sip {

inline bool corr_num(const json &o, const char *k, std::string &why, const std::string &where) {
  if(!o.contains(k) || o[k].is_null()) return true;
  if(o[k].is_number() && !o[k].is_boolean() && std::isfinite(o[k].get<double>())) return true;
  why = where + "." + k + " is not a number";
  return false;
}

// The corrections document {"phases": {...}, "sip_caps": {...}}, or {} with why set (refused or missing)
inline json check_corrections(const json &doc, std::string &why) {
  why.clear();
  json out = json::object();
  if(!doc.is_object()) { why = "not a JSON object"; return json::object(); }
  if(!doc.contains("phases")) return out;
  if(!doc["phases"].is_object()) { why = "phases is not an object"; return json::object(); }
  json phases = json::object();
  for(const char *ph : {"pre", "regular", "post"}) {
    if(!doc["phases"].contains(ph)) continue;
    const json &f = doc["phases"][ph];
    std::string at = std::string("phases.") + ph;
    if(f.is_null()) continue;
    if(!f.is_object()) { why = at + " is not an object"; return json::object(); }
    json k = json::object();
    for(const char *n : {"score_offset", "dip_factor", "target_factor", "stop_factor"}) {
      if(!corr_num(f, n, why, at)) return json::object();
      if(f.contains(n)) k[n] = f[n];
    }
    if(f.contains("features_active")) {
      if(!f["features_active"].is_boolean()) { why = at + ".features_active is not true / false"; return json::object(); }
      k["features_active"] = f["features_active"];
    }
    if(f.contains("features") && !f["features"].is_null()) {
      if(!f["features"].is_object()) { why = at + ".features is not an object"; return json::object(); }
      json fe = json::object();
      for(auto it = f["features"].begin(); it != f["features"].end(); ++it) {
        if(!it->is_object()) { why = at + ".features." + it.key() + " is not an object"; return json::object(); }
        json x = json::object();
        for(const char *n : {"mean", "sd", "points_per_sd"}) {
          if(!corr_num(*it, n, why, at + ".features." + it.key())) return json::object();
          if(it->contains(n)) x[n] = (*it)[n];
        }
        fe[it.key()] = x;
      }
      k["features"] = fe;
    }
    phases[ph] = k;
  }
  out["phases"] = phases;
  if(doc.contains("sip_caps") && !doc["sip_caps"].is_null()) {
    const json &c = doc["sip_caps"];
    if(!c.is_object()) { why = "sip_caps is not an object"; return json::object(); }
    json caps = json::object();
    for(const char *n : {"feature_each", "feature_total", "total", "total_up"}) {
      if(!corr_num(c, n, why, "sip_caps")) return json::object();
      if(c.contains(n)) caps[n] = c[n];
    }
    for(const char *n : {"dip", "target", "stop"}) {
      if(!c.contains(n)) continue;
      const json &r = c[n];
      if(!r.is_array() || r.size() != 2 || !r[0].is_number() || !r[1].is_number() || r[0].get<double>() > r[1].get<double>()) {
        why = std::string("sip_caps.") + n + " is not a [low, high] range";
        return json::object();
      }
      caps[n] = r;
    }
    out["sip_caps"] = caps;
  }
  return out;
}

inline json load_corrections(const std::string &path, std::string &why) {
  json doc;
  if(!read_json(path, doc, why)) return json::object();
  return check_corrections(doc, why);
}

}  // namespace osa::sip

#endif
