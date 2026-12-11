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

// tox_flags_base.h: the row enrichment (tox_flags.enrich) and the session's first spike (tox_flags.first_spike), the
// parts of python/osa_sip/osa_sip/tox_flags.py the China timing core and the hard flags (tox_flags.h) share.

#ifndef OSA_TRADER_TOX_FLAGS_BASE_H
#define OSA_TRADER_TOX_FLAGS_BASE_H

#include "pandas_lite.h"
#include "trader_py.h"

namespace otr {

namespace tox_flags {

inline bool missing(const J &v) {
    if(v.is_null()) return true;
    if(v.is_string() && v.get<std::string>().empty()) return true;
    if(v.is_number_float() && std::isnan(v.get<double>())) return true;
    std::string s = lower(py_str(v));
    return s == "nan" || s == "none";
}

// The row with the fundamentals it lacks: its own fields first, then Finviz's, then Yahoo's
inline J enrich(const J &row, const J &finviz, const J &yahoo) {
    J out = py_truthy(row) ? row : J::object();
    for(const J *src : {&finviz, &yahoo}) {
        if(!py_truthy(*src)) continue;
        for(auto it = src->begin(); it != src->end(); ++it)
            if(missing(get(out, it.key()))) out[it.key()] = it.value();
    }
    if(!missing(get(out, "High_52W")) && !missing(get(out, "High52_Pct"))) out.erase("High52_Pct");
    return out;
}

// float(str(v).replace(',', '')), NaN -> none
inline Opt f(const J &v) {
    std::string s = py_str(v), t;
    for(char c : s) if(c != ',') t += c;
    double x;
    if(!reg::py_float_str(t, x) || std::isnan(x)) return Opt();
    return x;
}

// The index of the session's first spike in 1 minute bars, or -1
inline long long first_spike(const Frame &bars, const J &prev_close = J(), const J &adv = J()) {
    try {
    if(bars.empty()) return -1;
    double o = bars.o[0];
    std::vector<double> refs;
    for(Opt r : {Opt(o), f(prev_close)}) if(r && *r != 0.0 && *r > 0) refs.push_back(*r);
    if(refs.empty()) return -1;
    Opt per_min;
    if(py_truthy(adv)) per_min = fnum(adv, "adv") / 390;
    for(size_t i = 0; i < bars.size(); i++) {
        double hi = bars.h[i], v = bars.v[i];
        bool any = false;
        for(double r : refs) if(hi >= r * (1 + 25.0 / 100)) any = true;
        if(!any) continue;
        std::vector<double> prior;
        for(size_t k = i >= 30 ? i - 30 : 0; k < i; k++) if(bars.v[k] > 0) prior.push_back(bars.v[k]);
        Opt base = prior.size() >= 5 ? Opt(py_sum(prior) / double(prior.size())) : per_min;
        if(base && *base != 0.0 && v >= 5.0 * *base) return (long long)i;
    }
    return -1;
    } catch(...) {
        return -1;
    }
}

}  // namespace tox_flags

}  // namespace otr

#endif
