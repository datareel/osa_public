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

// reg_sip.h: the SIP regression fit (python/osa_sip/osa_sip/regression/sip_model.py, line for line)
//
// Inputs: validation/learning.jsonl (the day list's picks and results) and validation/sip_session_scores.json
// (the pre-market / after-hours lists' final trades). Per session: the score bias, the feature errors (a
// ridge regression of the score's miss, day list only) and the buy / target / stop distance factors, every
// error shrunk by n / (n + 20). Same caps, same order of every float operation as the Python fit.

#ifndef OSA_REG_SIP_H
#define OSA_REG_SIP_H

#include <fstream>
#include <functional>
#include <set>
#include <sstream>

#include "reg_py.h"

namespace reg {

namespace sip {

const double WIN = 0.002;
const double K = 20.0;
const size_t LOOKBACK_SESSIONS = 30;
const int64_t MIN_FEATURE_PICKS = 30;
const double SCORE_DOWN = -10.0, SCORE_UP = 5.0, FEATURE_EACH = 4.0, FEATURE_TOTAL = 8.0, TOTAL = 12.0, TOTAL_UP = 5.0;
const double DIP_LO = 0.70, DIP_HI = 1.15, TARGET_LO = 0.80, TARGET_HI = 1.15, STOP_LO = 0.90, STOP_HI = 1.20;
const double NO_ENTRY_TARGET = 0.35, T1_TARGET = 0.55, STOP_TARGET = 0.25;

inline J caps() {
    J c = J::object();
    c["score_down"] = SCORE_DOWN;
    c["score_up"] = SCORE_UP;
    c["feature_each"] = FEATURE_EACH;
    c["feature_total"] = FEATURE_TOTAL;
    c["total"] = TOTAL;
    c["total_up"] = TOTAL_UP;
    c["dip"] = J::array({DIP_LO, DIP_HI});
    c["target"] = J::array({TARGET_LO, TARGET_HI});
    c["stop"] = J::array({STOP_LO, STOP_HI});
    return c;
}

// FEATURES: (name, how to read it from a learning record's features)
struct Feature {
    const char *name;
    const char *words;
    std::function<Opt(const J &)> read;
};
inline const std::vector<Feature> &features() {
    static const std::vector<Feature> f = {
        {"RVOL", "relative volume",
         [](const J &x) {
             Opt v = num(get(x, "RVOL"));
             double a = (v.has && v.v != 0.0) ? v.v : 0.0;          // num(...) or 0.0
             return Opt(py_log1p(py_max(a, 0.0)));
         }},
        {"ATR_Pct", "daily range (ATR %)", [](const J &x) { return num(get(x, "ATR_Pct")); }},
        {"Runup_P70", "typical runup", [](const J &x) { return num(get(x, "Runup_P70")); }},
        {"Gain_To_Peak_Pct", "gain to the peak target", [](const J &x) { return num(get(x, "Gain_To_Peak_Pct")); }},
        {"Reward_Risk", "reward / risk", [](const J &x) { return num(get(x, "Reward_Risk")); }},
        {"PM_Change", "pre-market change", [](const J &x) { return num(get(x, "PM_Change")); }},
        {"AH_Change", "after-hours change", [](const J &x) { return num(get(x, "AH_Change")); }},
        {"Warning_Count", "warnings", [](const J &x) { return num(get(x, "Warning_Count")); }},
        {"High_Collapse_Risk", "high collapse risk",
         [](const J &x) {
             const J &c = get(x, "Collapse_Risk");
             return Opt(c.is_string() && c.get<std::string>() == "High" ? 1.0 : 0.0);
         }},
    };
    return f;
}
inline const char *feature_words(const std::string &name) {
    for(const auto &f : features()) if(name == f.name) return f.words;
    return "";
}
inline const char *phase_label(const std::string &p) {
    return p == "pre" ? "Pre-market" : p == "regular" ? "Day" : "After-hours";
}

// raw_score: the score before any correction (the list's score less the Regression_Adj it carried)
inline Opt raw_score(const J &feats, const J &predicted) {
    Opt score = !predicted.is_null() ? num(predicted) : num(get(feats, "Day_Trade_Score"));
    if(!score) return Opt();
    Opt adj = num(get(feats, "Regression_Adj"));
    double a = (adj.has && adj.v != 0.0) ? adj.v : 0.0;
    return Opt(score.v - a);
}

inline bool read_file(const std::string &path, std::string &out) {
    std::ifstream f(path, std::ios::binary);
    if(!f) return false;
    std::ostringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}

inline std::vector<J> load_learning(const std::string &path, size_t lookback = LOOKBACK_SESSIONS) {
    std::string text;
    if(!read_file(path, text)) return {};
    std::vector<J> out;
    for(const auto &line : splitlines(text)) {
        J r;
        if(loads(line, r)) out.push_back(std::move(r));
    }
    std::set<std::string> days_set;
    for(const auto &r : out) {
        if(!r.is_object()) throw FitError("learning record is not a dict");
        const J &d = get(r, "session_day");
        if(truthy(d)) {
            if(!d.is_string()) throw FitError("session_day is not a string");
            days_set.insert(d.get<std::string>());
        }
    }
    std::vector<std::string> days(days_set.rbegin(), days_set.rend());
    if(days.size() > lookback) days.resize(lookback);
    std::set<std::string> keep(days.begin(), days.end());
    std::vector<J> kept;
    for(auto &r : out) {
        const J &d = get(r, "session_day");
        if(d.is_string() && keep.count(d.get<std::string>())) kept.push_back(std::move(r));
    }
    return kept;
}

struct Pick {                                           // a day list pick, or a session list trade
    bool entered = false;
    J targets_hit;                                      // r.get('targets_hit') or 0 (session trades: an int)
    bool stopped = false;
    Opt net_pct;
    Opt raw;
    J features;
};

inline int64_t py_int(const J &v) {                     // int(x) of a JSON value (floats truncate)
    if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
    if(v.is_number_integer()) return v.get<int64_t>();
    if(v.is_number_unsigned()) return int64_t(v.get<uint64_t>());
    if(v.is_number_float()) {
        double d = v.get<double>();
        if(!std::isfinite(d)) throw FitError("int() of a non-finite float");
        return int64_t(std::trunc(d));
    }
    if(v.is_string()) {
        std::string s = strip(v.get<std::string>());
        char *end = nullptr;
        long long x = std::strtoll(s.c_str(), &end, 10);
        if(!s.empty() && end && *end == '\0') return x;
    }
    throw FitError("int() of a value");
}

// {phase: [trade]} of the final pre-market / after-hours sessions (newest day first)
inline void load_session_trades(const std::string &path, std::vector<Pick> &pre, std::vector<Pick> &post,
                                size_t lookback = LOOKBACK_SESSIONS) {
    std::string text;
    J doc;
    if(!read_file(path, text) || !loads(text, doc)) return;
    if(!doc.is_object()) throw FitError("sip_session_scores.json is not a dict");
    const J &days_v = or_obj(get(doc, "days"));
    if(!days_v.is_object()) throw FitError("days is not a dict");
    std::vector<std::pair<std::string, const J *>> days;
    for(auto it = days_v.begin(); it != days_v.end(); ++it) days.emplace_back(it.key(), &it.value());
    std::sort(days.begin(), days.end(), [](const auto &a, const auto &b) { return a.first > b.first; });
    if(days.size() > lookback) days.resize(lookback);
    for(const auto &dd : days) {
        for(const char *phase : {"pre", "post"}) {
            const J &s = or_obj(get(or_obj(get(*dd.second, "sessions")), phase));
            const J &st = get(s, "status");
            if(!(st.is_string() && st.get<std::string>() == "final")) continue;
            const J &trades = get(s, "trades");
            if(!truthy(trades)) continue;
            for(const auto &t : trades) {
                Pick p;
                p.entered = truthy(get(t, "Entered"));
                p.net_pct = num(get(t, "Net_Pct"));
                const J &th = get(t, "Targets_Hit");
                p.targets_hit = J(truthy(th) ? py_int(th) : int64_t(0));
                p.stopped = truthy(get(t, "Stopped"));
                (std::string(phase) == "pre" ? pre : post).push_back(std::move(p));
            }
        }
    }
}

inline J opt_json(const Opt &o) { return o.has ? J(o.v) : J(nullptr); }

// Buy, target and stop distance factors from how the picks entered and exited
inline J level_factors(const std::vector<Pick> &picks) {
    int64_t n_pick = int64_t(picks.size()), n_ent = 0, t1n = 0, stn = 0;
    for(const auto &p : picks) {
        if(!p.entered) continue;
        ++n_ent;
        const J &th = truthy(p.targets_hit) ? p.targets_hit : J(int64_t(0));
        if(cmp_number(th, "targets_hit") >= 1) ++t1n;
        if(p.stopped) ++stn;
    }
    Opt no_entry = n_pick ? Opt(1 - double(n_ent) / double(n_pick)) : Opt();
    Opt t1 = n_ent ? Opt(double(t1n) / double(n_ent)) : Opt();
    Opt stopped = n_ent ? Opt(double(stn) / double(n_ent)) : Opt();
    double wp = shrink(n_pick, K), we = shrink(n_ent, K);
    double dip = no_entry ? clamp(1 - wp * (no_entry.v - NO_ENTRY_TARGET) * 0.8, DIP_LO, DIP_HI) : 1.0;
    double target = t1 ? clamp(1 + we * (t1.v - T1_TARGET) * 0.6, TARGET_LO, TARGET_HI) : 1.0;
    double stop = stopped ? clamp(1 + we * (stopped.v - STOP_TARGET) * 0.6, STOP_LO, STOP_HI) : 1.0;
    J out = J::object();
    out["n_picks"] = n_pick;
    out["n_entered"] = n_ent;
    out["no_entry_rate"] = opt_json(no_entry);
    out["t1_rate"] = opt_json(t1);
    out["stop_rate"] = opt_json(stopped);
    out["dip_factor"] = py_round(dip, 4);
    out["target_factor"] = py_round(target, 4);
    out["stop_factor"] = py_round(stop, 4);
    return out;
}

// store.ridge: Gaussian elimination with partial pivoting, the Python loop order
inline std::vector<double> ridge(const std::vector<std::vector<double>> &rows, const std::vector<double> &y, double lam) {
    size_t k = rows.empty() ? 0 : rows[0].size();
    if(!k) return {};
    std::vector<std::vector<double>> a(k, std::vector<double>(k));
    std::vector<double> b(k);
    for(size_t i = 0; i < k; ++i) {
        for(size_t j = 0; j < k; ++j) {
            std::vector<double> terms;
            terms.reserve(rows.size());
            for(const auto &r : rows) terms.push_back(r[i] * r[j]);
            a[i][j] = py_sum(terms) + (i == j ? lam : 0.0);
        }
    }
    for(size_t i = 0; i < k; ++i) {
        std::vector<double> terms;
        for(size_t q = 0; q < rows.size() && q < y.size(); ++q) terms.push_back(rows[q][i] * y[q]);
        b[i] = py_sum(terms);
    }
    for(size_t c = 0; c < k; ++c) {
        size_t p = c;
        for(size_t i = c + 1; i < k; ++i) if(std::fabs(a[i][c]) > std::fabs(a[p][c])) p = i;
        if(std::fabs(a[p][c]) < 1e-12) return std::vector<double>(k, 0.0);
        std::swap(a[c], a[p]);
        std::swap(b[c], b[p]);
        for(size_t i = c + 1; i < k; ++i) {
            double f = a[i][c] / a[c][c];
            for(size_t j = c; j < k; ++j) a[i][j] -= f * a[c][j];
            b[i] -= f * b[c];
        }
    }
    std::vector<double> x(k, 0.0);
    for(size_t ii = k; ii-- > 0;) {
        std::vector<double> terms;
        for(size_t j = ii + 1; j < k; ++j) terms.push_back(a[ii][j] * x[j]);
        double s = terms.empty() ? 0.0 : py_sum(terms);             // sum([]) is the int 0: b - 0 is b
        x[ii] = (b[ii] - s) / a[ii][ii];
    }
    return x;
}

inline J fit_regular(const std::vector<J> &records) {
    std::vector<Pick> picks;
    for(const auto &r : records) {
        Pick p;
        p.entered = truthy(get(r, "entered"));
        const J &th = get(r, "targets_hit");
        p.targets_hit = truthy(th) ? th : J(int64_t(0));
        p.stopped = truthy(get(r, "stopped"));
        p.net_pct = num(get(r, "net_pct"));
        p.features = or_obj(get(r, "features"));
        p.raw = raw_score(p.features, get(r, "predicted_score"));
        picks.push_back(std::move(p));
    }
    J out = level_factors(picks);
    std::vector<const Pick *> entered;
    for(const auto &p : picks) if(p.entered && p.net_pct.has && p.raw.has) entered.push_back(&p);
    int64_t n = int64_t(entered.size());
    std::vector<double> wins, promised_v, nets;
    for(const auto *p : entered) {
        wins.push_back(p->net_pct.v > WIN ? 1.0 : 0.0);
        promised_v.push_back(p->raw.v / 100);
        nets.push_back(p->net_pct.v);
    }
    Opt win_rate = mean(wins), promised = mean(promised_v);
    double offset = 0.0;
    if(n) offset = clamp(100 * shrink(n, K) * (win_rate.v - promised.v) * 0.5, SCORE_DOWN, SCORE_UP);
    out["win_rate"] = opt_json(win_rate);
    out["promised_win_rate"] = opt_json(promised);
    out["avg_net_pct"] = opt_json(mean(nets));
    out["score_offset"] = py_round(offset, 2);
    out["features"] = J::object();
    if(n >= 3) {
        struct Col { std::string name; std::vector<double> vals; double mu, sd; };
        std::vector<Col> cols;
        for(const auto &f : features()) {
            std::vector<Opt> vals;
            for(const auto *p : entered) vals.push_back(f.read(p->features));
            std::vector<double> known;
            for(const auto &v : vals) if(v.has) known.push_back(v.v);
            Opt m = mean(known);
            double mu = (m.has && m.v != 0.0) ? m.v : 0.0;
            double sd = 0.0;
            if(!known.empty()) {
                std::vector<double> sq;
                for(double v : known) sq.push_back(py_pow(v - mu, 2.0));
                Opt ms = mean(sq);
                sd = std::sqrt((ms.has && ms.v != 0.0) ? ms.v : 0.0);
            }
            Col c{f.name, {}, mu, sd};
            for(const auto &v : vals) c.vals.push_back(v.has ? v.v : mu);
            cols.push_back(std::move(c));
        }
        std::vector<Col> keep;
        for(auto &c : cols) if(c.sd > 1e-9) keep.push_back(std::move(c));
        if(!keep.empty()) {
            std::vector<std::vector<double>> X(static_cast<size_t>(n));
            for(size_t i = 0; i < size_t(n); ++i)
                for(const auto &c : keep) X[i].push_back((c.vals[i] - c.mu) / c.sd);
            std::vector<double> resid;
            for(size_t i = 0; i < size_t(n); ++i) resid.push_back(wins[i] - entered[i]->raw.v / 100);
            Opt rmo = mean(resid);
            double rm = (rmo.has && rmo.v != 0.0) ? rmo.v : 0.0;
            std::vector<double> y;
            for(double r : resid) y.push_back(r - rm);
            std::vector<double> beta = ridge(X, y, 20.0 + 0.5 * double(n));
            bool use = n >= MIN_FEATURE_PICKS;
            for(size_t q = 0; q < keep.size() && q < beta.size(); ++q) {
                double b = beta[q];
                double pts = use ? clamp(100 * 0.5 * b, -FEATURE_EACH, FEATURE_EACH) : 0.0;
                J f = J::object();
                f["mean"] = py_round(keep[q].mu, 6);
                f["sd"] = py_round(keep[q].sd, 6);
                f["coef"] = py_round(b, 5);
                f["points_per_sd"] = py_round(pts, 3);
                out["features"][keep[q].name] = f;
            }
            out["features_active"] = use;
        }
    }
    return out;
}

inline J fit_session(const std::vector<Pick> &trades) {
    J out = level_factors(trades);
    std::vector<double> nets, wins;
    for(const auto &t : trades) {
        if(!(t.entered && t.net_pct.has)) continue;
        nets.push_back(t.net_pct.v);
        wins.push_back(t.net_pct.v > WIN ? 1.0 : 0.0);
    }
    int64_t n = int64_t(nets.size());
    Opt avg = mean(nets);
    double offset = n ? clamp(shrink(n, K) * avg.v * 250, SCORE_DOWN, SCORE_UP) : 0.0;
    out["win_rate"] = opt_json(mean(wins));
    out["avg_net_pct"] = opt_json(avg);
    out["score_offset"] = py_round(offset, 2);
    out["features"] = J::object();
    return out;
}

inline J finding(const std::string &severity, const std::string &area, const std::string &text) {
    J f = J::object();
    f["severity"] = severity;
    f["area"] = area;
    f["text"] = text;
    return f;
}

inline Opt jopt(const J &v) {                            // a fit's own number (or None)
    if(v.is_number()) return Opt(v.get<double>());
    return Opt();
}
inline double jnum(const J &v) { return v.is_number() ? v.get<double>() : 0.0; }
inline std::string jint(const J &v) {
    if(v.is_number_integer()) return std::to_string(v.get<int64_t>());
    return py_str(v);
}

inline J findings(const J &phases) {
    J out = J::array();
    for(const char *phase : {"pre", "regular", "post"}) {
        const J &p = or_obj(get(phases, phase));
        std::string label = phase_label(phase), lab = lower(label), area = "SIP " + label;
        if(!truthy(get(p, "n_picks"))) {
            out.push_back(finding("info", area, "No " + lab + " results yet: no corrections."));
            continue;
        }
        Opt wr = jopt(get(p, "win_rate")), pr = jopt(get(p, "promised_win_rate")), avg = jopt(get(p, "avg_net_pct"));
        double off = jnum(get(p, "score_offset"));
        std::string n_ent = jint(get(p, "n_entered"));
        if(wr && pr) {
            double gap = wr.v - pr.v;
            std::string sev = gap < -0.15 ? "high" : gap < -0.05 ? "medium" : "low";
            J f = finding(sev, area, label + " picks won " + pct(wr.v, 0) + " against the " + pct(pr.v, 0) +
                                         " their scores promise (" + n_ent + " entered): scores " +
                                         (off < 0 ? "lowered" : "raised") + " " + fixed(std::fabs(off), 1) + " points.");
            f["gap"] = py_round(gap, 4);
            out.push_back(f);
        } else if(avg) {
            std::string sev = avg.v < -0.01 ? "high" : avg.v < 0 ? "medium" : "low";
            out.push_back(finding(sev, area, label + " picks averaged " + pct(avg.v, 1, true) + " a trade (" + n_ent +
                                                 " entered): session scores moved " + fixed(off, 1, true) + " points."));
        }
        Opt ne = jopt(get(p, "no_entry_rate")), t1 = jopt(get(p, "t1_rate")), sr = jopt(get(p, "stop_rate"));
        if(ne && ne.v > NO_ENTRY_TARGET + 0.1)
            out.push_back(finding("medium", area, pct(ne.v, 0) + " of " + lab + " picks never dipped to the buy: buys moved " +
                                                      pct(1 - jnum(get(p, "dip_factor")), 0) + " closer to the price."));
        if(t1 && std::fabs(t1.v - T1_TARGET) > 0.15)
            out.push_back(finding("medium", area, "Target 1 was hit on " + pct(t1.v, 0) + " of entered " + lab +
                                                      " picks: targets x" + fixed(jnum(get(p, "target_factor")), 2) +
                                                      " of their distance."));
        if(sr && sr.v > STOP_TARGET + 0.15)
            out.push_back(finding("medium", area, "The stop was hit on " + pct(sr.v, 0) + " of entered " + lab +
                                                      " picks: stops x" + fixed(jnum(get(p, "stop_factor")), 2) +
                                                      " of their distance."));
        std::vector<std::pair<std::string, double>> feats;
        const J &fs = or_obj(get(p, "features"));
        for(auto it = fs.begin(); it != fs.end(); ++it) {
            const J &v = get(it.value(), "points_per_sd");
            if(truthy(v)) feats.emplace_back(it.key(), jnum(v));
        }
        std::stable_sort(feats.begin(), feats.end(), [](const auto &a, const auto &b) { return a.second < b.second; });
        for(size_t q = 0; q < feats.size() && q < 2; ++q) {
            if(feats[q].second < -1)
                out.push_back(finding("medium", area, std::string("Picks with more ") + feature_words(feats[q].first) +
                                                          " did worse than their scores: " + fixed(feats[q].second, 1) +
                                                          " points per standard deviation."));
        }
        if(!feats.empty() && feats.back().second > 1)
            out.push_back(finding("low", area, std::string("Picks with more ") + feature_words(feats.back().first) +
                                                   " did better than their scores: +" + fixed(feats.back().second, 1) +
                                                   " points per standard deviation."));
        if(truthy(get(p, "features")) && !truthy(get(p, "features_active")))
            out.push_back(finding("info", area, "Feature corrections wait for " + std::to_string(MIN_FEATURE_PICKS) +
                                                    " entered picks (" + n_ent + " so far)."));
    }
    return out;
}

inline J fit(const std::string &data_dir, const std::string &generated) {
    std::string v = data_dir + "/screeners/sip/validation";
    std::vector<J> records = load_learning(v + "/learning.jsonl");
    std::vector<Pick> pre, post;
    load_session_trades(v + "/sip_session_scores.json", pre, post);
    J phases = J::object();
    phases["regular"] = fit_regular(records);
    phases["pre"] = fit_session(pre);
    phases["post"] = fit_session(post);
    std::set<std::string> days;
    for(const auto &r : records) days.insert(get(r, "session_day").get<std::string>());
    J doc = J::object();
    doc["generated"] = generated;
    doc["caps"] = caps();
    J in = J::object();
    in["learning_records"] = int64_t(records.size());
    in["learning_sessions"] = int64_t(days.size());
    in["pre_trades"] = int64_t(pre.size());
    in["post_trades"] = int64_t(post.size());
    doc["inputs"] = in;
    doc["phases"] = phases;
    doc["findings"] = findings(phases);
    return doc;
}

// The files a refit depends on (sip_model.inputs)
inline std::vector<std::string> inputs() {
    return {"screeners/sip/validation/learning.jsonl", "screeners/sip/validation/sip_session_scores.json"};
}

}  // namespace sip
}  // namespace reg

#endif
