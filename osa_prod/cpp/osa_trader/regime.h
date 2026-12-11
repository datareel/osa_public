/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// regime.h: the shared market regime the trader records (bull / correction / bear from the S&P 500's drawdown
// under its rolling high): var/market_regime/config.json + regime.json, the owner's override applied.
//
// The C++ production version of python/osa_sip/osa_sip/market_regime.py load_config / read_config / state_of /
// apply_override / read / describe (the Python file stays the development version and the reference; tests:
// python/osa_sip/tests/test_trader_regime_cpp.py).

#ifndef OSA_TRADER_REGIME_H
#define OSA_TRADER_REGIME_H

#include <filesystem>

#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace regime {

namespace fs = std::filesystem;

inline J DEFAULTS() {
    return J{{"correction_drawdown_pct", 10.0}, {"bear_drawdown_pct", 20.0}, {"high_sessions", 504}, {"override", "auto"},
             {"symbol", "SPY"}, {"sip_mode", "record"}, {"trader_mode", "record"}};
}

inline std::string folder(const std::string &data_root) { return (fs::path(data_root) / "var" / "market_regime").string(); }

// raises RuleError('ValueError: ...') on a bad value
inline J load_config(const J &doc) {
    J out = DEFAULTS();
    if(doc.is_null()) return out;
    if(!doc.is_object()) throw RuleError("ValueError: the regime config is not a JSON object");
    for(const char *k : {"correction_drawdown_pct", "bear_drawdown_pct"})
        if(doc.contains(k)) {
            const J &v = doc.at(k);
            if(!v.is_number() || v.is_boolean() || !(v.get<double>() > 0 && v.get<double>() < 100))
                throw RuleError(std::string("ValueError: ") + k + " must be a number between 0 and 100");
            out[k] = v.get<double>();
        }
    if(out["correction_drawdown_pct"].get<double>() > out["bear_drawdown_pct"].get<double>())
        throw RuleError("ValueError: correction_drawdown_pct must not be over bear_drawdown_pct");
    if(doc.contains("high_sessions")) {
        const J &v = doc.at("high_sessions");
        if(!v.is_number_integer() || !(v.get<long long>() >= 20 && v.get<long long>() <= 10000))
            throw RuleError("ValueError: high_sessions must be a whole number 20-10000");
        out["high_sessions"] = v;
    }
    if(doc.contains("override")) {
        const J &v = doc.at("override");
        if(!(v == J("auto") || v == J("bull") || v == J("correction") || v == J("bear")))
            throw RuleError("ValueError: override must be one of auto, bull, correction, bear");
        out["override"] = v;
    }
    for(const char *k : {"sip_mode", "trader_mode"})
        if(doc.contains(k)) {
            const J &v = doc.at(k);
            if(!(v == J("record") || v == J("off"))) throw RuleError(std::string("ValueError: ") + k + " must be one of record, off");
            out[k] = v;
        }
    if(doc.contains("symbol")) {
        const J &v = doc.at("symbol");
        if(!v.is_string() || strip(v.get<std::string>()).empty()) throw RuleError("ValueError: symbol must be a ticker");
        out["symbol"] = pyjson::py_upper(strip(v.get<std::string>()));
    }
    return out;
}

inline J read_config(const std::string &data_root) {
    fs::path path = fs::path(folder(data_root)) / "config.json";
    std::error_code ec;
    if(!fs::exists(path, ec)) return DEFAULTS();
    J doc;
    try { doc = pyjson::read_json(path.string()); } catch(const std::exception &) { return DEFAULTS(); }
    try { return load_config(doc); } catch(const RuleError &) { return DEFAULTS(); }
}

inline std::string state_of(double dd, const J &cfg) {
    if(dd >= cfg.at("bear_drawdown_pct").get<double>()) return "bear";
    if(dd >= cfg.at("correction_drawdown_pct").get<double>()) return "correction";
    return "bull";
}

inline J apply_override(J rec, const J &cfg) {
    rec["override"] = cfg.contains("override") ? cfg.at("override") : J("auto");
    rec["state"] = rec["override"] == J("auto") ? rec.at("computed_state") : rec["override"];
    return rec;
}

// the regime file with today's config applied, or null
inline J read(const std::string &data_root) {
    J rec;
    try { rec = pyjson::read_json((fs::path(folder(data_root)) / "regime.json").string()); } catch(const std::exception &) { return J(); }
    if(!rec.is_object() || !rec.contains("drawdown_pct")) return J();
    J cfg = read_config(data_root);
    rec["computed_state"] = state_of(reg::to_float(rec.at("drawdown_pct"), "float"), cfg);
    return apply_override(rec, cfg);
}

// market_regime.trend_state: the market state the trade settings' regime_overlays key on (bull / pullback /
// correction / bear, 'unknown' without a record), from the drawdown, the close and the 50 / 200 day averages; an
// override (not auto) is the state itself
inline std::string trend_state(const J &rec) {
    if(!rec.is_object() || !rec.contains("drawdown_pct") || rec.at("drawdown_pct").is_null()) return "unknown";
    const J &ov = rec.contains("override") ? rec.at("override") : J();
    if(ov.is_string() && ov != J("auto") && (ov == J("bull") || ov == J("correction") || ov == J("bear"))) return ov.get<std::string>();
    auto f = [&](const char *k) -> Opt {
        if(!rec.contains(k) || !rec.at(k).is_number()) return Opt();
        double v = rec.at(k).get<double>();
        return std::isnan(v) ? Opt() : Opt(v);
    };
    Opt dd = f("drawdown_pct"), c = f("last_close"), s50 = f("sma50"), s200 = f("sma200");
    if(!dd) return "unknown";
    bool under200 = c && s200 && *c < *s200, under50 = c && s50 && *c < *s50, cross = s50 && s200 && *s50 < *s200;
    if(*dd >= 20 || (under200 && cross && *dd >= 10)) return "bear";
    if(*dd >= 10 || under200) return "correction";
    if(*dd >= 5 || under50) return "pullback";
    return "bull";
}

}  // namespace regime
}  // namespace otr

#endif
