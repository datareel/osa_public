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

// runner.h: runner mode (each session's biggest gainers with real volume: the first pullback after a spike, or a
// held break of the session high), the pre-market VWAP hold, the share ladder and the candidates' merge.
//
// The C++ production version of python/osa_sip/osa_sip/broker/runner.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_runner_cpp.py). Bars are a naive US Eastern
// Frame; plan_rows takes the candidates' bars as a map instead of a callback.

#ifndef OSA_TRADER_RUNNER_H
#define OSA_TRADER_RUNNER_H

#include <map>

#include "plan_rules.h"

namespace otr {
namespace runner {

using strategy::px;

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline double sod(const std::string &t) { double s = iso_secs(t); return s - std::floor(s / 86400.0) * 86400.0; }

// The session's % gain at the last closed bar
inline Opt session_gain(const Frame &bars, const std::string &now, const std::string &phase) {
    Frame df = plan_rules::bars_to(bars, now);
    if(df.empty()) return Opt();
    std::string today = now.substr(0, 10);
    long long ref = -1;
    for(size_t i = 0; i < df.size(); i++) {
        double t = sod(df.t[i]);
        if(t < 9.5 * 3600 || t >= 16 * 3600) continue;
        bool want = phase == "post" ? df.date(i) == today : df.date(i) < today;
        if(want) ref = (long long)i;
    }
    if(ref < 0) return Opt();
    double base = df.c[(size_t)ref];
    return base > 0 ? Opt((df.c.back() / base - 1) * 100) : Opt();
}

inline Frame phase_bars(const Frame &day, const std::string &phase) {
    Frame f;
    f.has_volume = day.has_volume;
    for(size_t i = 0; i < day.size(); i++) {
        double t = sod(day.t[i]);
        bool in = phase == "pre" ? t < 9.5 * 3600 : phase == "post" ? t >= 16 * 3600 : (t >= 9.5 * 3600 && t < 16 * 3600);
        if(in) f.push(day.t[i], day.o[i], day.h[i], day.l[i], day.c[i], day.v[i]);
    }
    return f;
}
inline Frame today_of(const Frame &full, const std::string &now) {
    Frame f;
    f.has_volume = full.has_volume;
    std::string d = now.substr(0, 10);
    for(size_t i = 0; i < full.size(); i++) if(full.date(i) == d) f.push(full.t[i], full.o[i], full.h[i], full.l[i], full.c[i], full.v[i]);
    return f;
}
inline Col vol0(const Frame &b) {
    Col v(b.size(), 0.0);
    if(b.has_volume) for(size_t i = 0; i < b.size(); i++) v[i] = b.v[i] == b.v[i] ? b.v[i] : 0.0;
    return v;
}

// '' when the pick has real volume, else why not
inline std::string volume_ok(const Frame &sess, const std::string &phase, const J &row, const J &s) {
    Col vol = sess.has_volume ? vol0(sess) : Col();
    if(phase == "regular" && vol.size() >= 3 && nansum(vol) > 0) {
        double avg = nanmean(Col(vol.end() - 3, vol.end()));
        double mn = sf(s, "runner_min_bar_volume");
        if(avg < mn) return "runner: " + fmt_commas_0f(avg) + " shares a 5 minute bar, under " + fmt_commas_0f(mn);
        return "";
    }
    Opt listed = num(get(row, "Volume"));
    if(listed && *listed >= sf(s, "runner_min_session_volume")) return "";
    if(num(get(row, "Gainer_Change"))) return "";
    return "runner: no volume to confirm the move";
}

// (the entry read, '') when the last closed bar is a buyable pullback after a spike, else (null, why)
inline std::pair<J, std::string> pullback(const Frame &sess, const Frame &full, const J &s) {
    size_t n = sess.size();
    if(n < 4) return {J(), "runner: not enough bars this session"};
    size_t k = n - 1;
    if(!(sess.c[k] < sess.o[k])) return {J(), "runner: waiting for a red candle (the pullback)"};
    size_t rs = n >= 7 ? n - 7 : 0;
    double spike = sf(s, "runner_spike_pct");
    double mx = NaN;
    size_t at = rs;
    bool any = false;
    for(size_t i = rs; i < k; i++) {
        double m = (sess.c[i] / sess.o[i] - 1) * 100;
        if(m == m && (!any || m > mx)) { mx = m; at = i; any = true; }
    }
    if(k == rs || (any && mx < spike))
        return {J(), "runner: no spike of " + fmt_g(spike) + "% or more in the last bars"};
    if(!any) throw RuleError("ValueError: idxmax of an all-NaN series");
    // before = bars stamped before the spike bar
    Col before;
    for(size_t i = 0; i < n; i++) if(sess.t[i] < sess.t[at]) before.push_back(sess.h[i]);
    Opt breakout;
    if(!before.empty()) {
        double m = NaN;
        for(double x : before) if(x == x && (m != m || x > m)) m = x;
        breakout = m;
    }
    double ema9 = ewm_span(sess.c, 9).back();
    bool holds = sess.l[k] >= ema9 || (breakout && sess.l[k] >= *breakout);
    if(!holds)
        return {J(), "runner: the pullback low " + fmt("%.2f", sess.l[k]) + " broke the 9 EMA " + fmt("%.2f", ema9) +
                         " and the breakout level"};
    Col vol = vol0(sess);
    if(nansum(vol) > 0 && sess.v[k] < nanmean(vol)) return {J(), "runner: the pullback bar volume is under the session average"};
    double high = NaN;
    for(double x : sess.h) if(x == x && (high != high || x > high)) high = x;
    double last = sess.c[k];
    double nc = sf(s, "runner_no_chase_pct");
    if(last > high * (1 - nc / 100))
        return {J(), "runner: " + fmt("%.2f", last) + " is within " + fmt_g(nc) + "% of the session high " + fmt("%.2f", high)};
    Col closes;
    for(double x : full.c) if(x == x) closes.push_back(x);
    Col r = plan_rules::rsi(closes);
    if(r.size() >= 2) {
        double now_rsi = r[r.size() - 1], prev = r[r.size() - 2];
        double rmax = sf(s, "runner_rsi_max");
        if(now_rsi >= rmax) return {J(), "runner: RSI " + fmt_0f(now_rsi) + " not under " + fmt_g(rmax)};
        if(now_rsi > prev) return {J(), "runner: RSI " + fmt_0f(now_rsi) + " rising"};
    }
    return {{{"last", last}, {"low", sess.l[k]}, {"ema9", ema9}, {"breakout", opt_json(breakout)}, {"high", high}}, ""};
}

// (the entry read, '') when the last closed bar broke the session high of the bars before it and held it
inline std::pair<J, std::string> hod_break(const Frame &sess, const J &s) {
    size_t n = sess.size();
    if(n < 3) return {J(), "runner: not enough bars this session"};
    double prior = NaN;
    for(size_t i = 0; i + 1 < n; i++) if(sess.h[i] == sess.h[i] && (prior != prior || sess.h[i] > prior)) prior = sess.h[i];
    size_t k = n - 1;
    if(!(sess.h[k] > prior)) return {J(), "runner: no break of the session high " + fmt("%.4g", prior)};
    if(sess.c[k] < prior)
        return {J(), "runner: the break of " + fmt("%.4g", prior) + " did not hold (close " + fmt("%.4g", sess.c[k]) + ")"};
    if(attr_or(s, "hod_break_volume", J("off")) == J("on") && sess.has_volume) {       // a trap filter (11/24)
        Col vol = vol0(sess);
        double sum = 0;
        for(size_t i = 0; i < k; i++) sum += vol[i];
        if(vol[k] < sum / double(k)) return {J(), "runner: the break of " + fmt("%.4g", prior) + " came on under the average volume"};
    }
    return {{{"last", sess.c[k]}, {"level", prior}, {"high", sess.h[k]}}, ""};
}

inline Opt session_vwap(const Frame &sess) {
    if(sess.empty() || !sess.has_volume) return Opt();
    Col v = vol0(sess), tv(sess.size());
    if(nansum(v) <= 0) return Opt();
    for(size_t i = 0; i < sess.size(); i++) tv[i] = (sess.h[i] + sess.l[i] + sess.c[i]) / 3 * v[i];
    return nansum(tv) / nansum(v);
}

// The pre-market runner VWAP hold: (the entry read, '') or (null, why)
inline std::pair<J, std::string> vwap_hold(const Frame &sess, const J &s) {
    size_t n = sess.size();
    if(n < 4) return {J(), "vwap hold: not enough bars this session"};
    Col vol = vol0(sess), dv(n);
    for(size_t i = 0; i < n; i++) dv[i] = sess.c[i] * vol[i];
    double dollars = nansum(dv);
    double mdv = sf(s, "list_runner_vwap_min_dollar_volume");
    if(dollars < mdv) return {J(), "vwap hold: $" + fmt_commas_0f(dollars) + " traded this session, under $" + fmt_commas_0f(mdv)};
    Opt vw = session_vwap(sess);
    if(!vw) return {J(), "vwap hold: no volume for a VWAP"};
    size_t k = n - 1;
    double last = sess.c[k];
    if(!(sess.c[k] > sess.o[k] && last > *vw)) return {J(), "vwap hold: waiting for a green close over the VWAP " + fmt("%.4g", *vw)};
    long long tb = std::max(1LL, (long long)sf(s, "list_runner_vwap_test_bars"));
    size_t ts = (size_t)tb >= n ? 0 : n - (size_t)tb;
    double tlow = nanmin(Col(sess.l.begin() + ts, sess.l.end()));
    if(tlow > *vw * (1 + sf(s, "list_runner_vwap_band_pct") / 100))
        return {J(), "vwap hold: no pullback to the VWAP " + fmt("%.4g", *vw) + " in the last bars"};
    double high = NaN;
    for(double x : sess.h) if(x == x && (high != high || x > high)) high = x;
    double nc = sf(s, "list_runner_vwap_no_chase_pct");
    if(last > high * (1 - nc / 100))
        return {J(), "vwap hold: " + fmt("%.4g", last) + " is within " + fmt_g(nc) + "% of the session high"};
    return {{{"last", last}, {"vwap", *vw}, {"low", tlow}, {"high", high}, {"dollars", dollars}}, ""};
}

// ---- runner_first_pullback (12/08, the premarket runs study section 9 item 5): a runner entry that does not need a new
// session high. A stock that gapped at 04:00 or spiked early, peaked, and never makes a new session high is refused by
// hod_break all morning; this reads its first pullback instead: the session high is at least runner_fp_min_run_pct over
// the reference close, the price pulled back runner_fp_min_pullback_pct..runner_fp_max_pullback_pct of that run, the
// pullback low held (no new low for runner_fp_hold_bars bars), and the last closed bar turns up (green and over the
// bar before's high) or reclaims the session VWAP (green, closes over it after the pullback traded at or under it).
// The stop goes under the pullback low (it can be far wider than max_stop_pct; runner_fp_max_stop_pct caps it) and
// the trader sizes it by the dollar risk, so the risk stays a normal trade's.

inline double fp_num(const J &s, const char *k, double d) {
    J v = attr_or(s, k, J(d));
    return v.is_null() ? d : fnum(v, k);
}
inline std::string fp_str(const J &s, const char *k, const char *d) {
    J v = attr_or(s, k, J(d));
    std::string t = v.is_string() ? lower(strip(v.get<std::string>())) : std::string(d);
    return t.empty() ? std::string(d) : t;
}
inline std::string first_pullback_mode(const J &s) {
    J v = attr_or(s, "runner_first_pullback", J("off"));
    if(v.is_boolean()) return v.get<bool>() ? "on" : "off";
    std::string t = v.is_string() ? lower(strip(v.get<std::string>())) : "off";
    return (t == "shadow" || t == "on") ? t : "off";
}

// (the entry read, '') or (null, why); sess = the session's closed bars, ref = the reference (previous) close
inline std::pair<J, std::string> first_pullback(const Frame &sess, double ref, const J &s) {
    size_t n = sess.size();
    if(n < 3) return {J(), "first pullback: not enough bars this session"};
    if(!(ref > 0)) return {J(), "first pullback: no reference close"};
    size_t hi = 0;
    for(size_t i = 1; i < n; i++) if(sess.h[i] == sess.h[i] && !(sess.h[i] <= sess.h[hi])) hi = i;       // the first bar at the high
    double high = sess.h[hi];
    double run = high - ref, run_pct = (high / ref - 1) * 100;
    double need = fp_num(s, "runner_fp_min_run_pct", 30.0);
    if(!(run_pct >= need)) return {J(), "first pullback: the run to the high " + fmt("%.4g", high) + " is +" + fmt("%.0f", run_pct) + "%, under " + fmt_g(need) + "%"};
    size_t k = n - 1;
    if(hi >= k) return {J(), "first pullback: the last bar made the session high (no pullback yet)"};
    long long since = (long long)(k - hi);
    double mx_since = fp_num(s, "runner_fp_max_bars_since_high", 24);
    if(mx_since > 0 && double(since) > mx_since)
        return {J(), "first pullback: the high was " + std::to_string(since) + " bars ago (runner_fp_max_bars_since_high " + fmt_g(mx_since) + ")"};
    size_t lo = hi + 1;
    for(size_t i = hi + 1; i <= k; i++) if(sess.l[i] == sess.l[i] && !(sess.l[i] >= sess.l[lo])) lo = i;
    double low = sess.l[lo];
    double depth = (high - low) / run * 100;
    double dmin = fp_num(s, "runner_fp_min_pullback_pct", 20.0), dmax = fp_num(s, "runner_fp_max_pullback_pct", 60.0);
    if(depth < dmin) return {J(), "first pullback: pulled back " + fmt("%.0f", depth) + "% of the run, under " + fmt_g(dmin) + "%"};
    if(depth > dmax) return {J(), "first pullback: pulled back " + fmt("%.0f", depth) + "% of the run, over " + fmt_g(dmax) + "% (the run failed)"};
    long long held = (long long)(k - lo);
    double hb = std::max(1.0, fp_num(s, "runner_fp_hold_bars", 1));
    if(double(held) < hb)
        return {J(), "first pullback: the low " + fmt("%.4g", low) + " held " + std::to_string(held) + " bars, under " + fmt_g(hb)};
    Col vol = vol0(sess);
    double dollars = 0;
    for(size_t i = 0; i < n; i++) dollars += sess.c[i] == sess.c[i] ? sess.c[i] * vol[i] : 0.0;
    double mdv = fp_num(s, "runner_fp_min_dollar_volume", 250000.0);
    if(sess.has_volume && dollars < mdv)
        return {J(), "first pullback: $" + fmt_commas_0f(dollars) + " traded this session, under $" + fmt_commas_0f(mdv)};
    std::string trig = fp_str(s, "runner_fp_trigger", "either");
    double last = sess.c[k];
    bool green = sess.c[k] > sess.o[k];
    bool turn = green && sess.c[k] > sess.h[k - 1];
    Opt vw = session_vwap(sess);
    bool reclaim = false;
    if(vw && green && last > *vw) {
        double band = fp_num(s, "runner_fp_vwap_band_pct", 1.0);
        double tlow = NaN;
        for(size_t i = hi + 1; i < k; i++) if(sess.l[i] == sess.l[i] && (tlow != tlow || sess.l[i] < tlow)) tlow = sess.l[i];
        bool under = sess.c[k - 1] <= *vw;
        reclaim = under || (tlow == tlow && tlow <= *vw * (1 + band / 100));
    }
    std::string how;
    if((trig == "turn" || trig == "either") && turn) how = "turn";
    else if((trig == "vwap" || trig == "either") && reclaim) how = "vwap";
    if(how.empty()) {
        std::string w = trig == "vwap" ? "a green close over the VWAP after the pullback" : trig == "turn" ? "a green bar over the bar before's high" :
                                         "a green bar over the bar before's high or a VWAP reclaim";
        return {J(), "first pullback: waiting for " + w + " (low " + fmt("%.4g", low) + ", " + fmt("%.0f", depth) + "% of the run)"};
    }
    return {{{"last", last}, {"low", low}, {"high", high}, {"ref", ref}, {"run_pct", py_round(run_pct, 2)}, {"pullback_pct", py_round(depth, 2)},
             {"bars_since_high", since}, {"held_bars", held}, {"trigger", how}, {"vwap", vw ? J(py_round(*vw, 4)) : J()}, {"dollars", py_round(dollars, 0)},
             {"high_bar", sess.t[hi]}, {"low_bar", sess.t[lo]}, {"bar", sess.t[k]}}, ""};
}

// the levels of a first pullback read: buy runner_buy_pad_pct over the last price, the stop runner_fp_stop_buffer_pct under the
// pullback low, Target 1 (and the rest) runner_fp_target_r risks over the buy; (levels, '') or (null, why) when the stop
// is more than runner_fp_max_stop_pct under the buy. Model runner_hod: the runner exits (Target 1, runner_time_stop_min).
inline std::pair<J, std::string> first_pullback_levels(const J &read, const J &s) {
    double last = fnum(read["last"], "last");
    double buy = px(last * (1 + fp_num(s, "runner_buy_pad_pct", 0.2) / 100));
    double stop = px(fnum(read["low"], "low") * (1 - fp_num(s, "runner_fp_stop_buffer_pct", 1.0) / 100));
    double risk = buy - stop;
    if(!(risk > 0)) return {J(), "first pullback: the stop " + fmt("%.4g", stop) + " is not under the buy " + fmt("%.4g", buy)};
    double pct = risk / buy * 100, mx = fp_num(s, "runner_fp_max_stop_pct", 25.0);
    if(mx > 0 && pct > mx)
        return {J(), "first pullback: the stop " + fmt("%.4g", stop) + " is " + fmt("%.1f", pct) + "% under the buy " + fmt("%.4g", buy) + " (runner_fp_max_stop_pct " + fmt_g(mx) + ")"};
    double r = fp_num(s, "runner_fp_target_r", 2.0);
    double target = px(buy + r * risk);
    return {{{"Buy_Start", buy}, {"Add_Price", buy}, {"Stop_Exit", stop}, {"Sell_Target_1", target}, {"Sell_Target_2", target},
             {"Sell_Target_3", target}, {"Sell_Target_4", target}, {"Reward_Risk", py_round((target - buy) / risk, 2)},
             {"Entry_Style", "Full size"}, {"Direction", "Bullish"}, {"Intraday_Trend", "Bullish"}, {"Intraday_Last", read["last"]},
             {"Reference_Price", read["last"]}, {"Selloff_Type", "n/a"}, {"Peak_Broken", false}, {"Higher_Low", true},
             {"Model", "runner_hod"}, {"Runner_Break_Level", read["low"]}, {"Runner_FP_Stop_Pct", py_round(pct, 2)},
             {"Runner_FP_Trigger", read["trigger"]}}, ""};
}

inline const char *TRAP_SHORT = "trap_short";            // the Model of a failed-breakout short (short_trap, 11/24)

// runner.failed_breakout: (the read, '') when the bar before the last broke the session high of the bars before it and
// the last closed back under that high and under the bar before's close; else (null, why)
inline std::pair<J, std::string> failed_breakout(const Frame &sess) {
    size_t n = sess.size();
    if(n < 4) return {J(), "trap: not enough bars this session"};
    double prior = NaN;
    for(size_t i = 0; i + 2 < n; i++) if(sess.h[i] == sess.h[i] && (prior != prior || sess.h[i] > prior)) prior = sess.h[i];
    size_t p = n - 2, k = n - 1;
    if(!(sess.h[p] > prior)) return {J(), "trap: no break of the session high " + fmt("%.4g", prior)};
    if(!(sess.c[k] < prior && sess.c[k] < sess.c[p])) return {J(), "trap: the break of " + fmt("%.4g", prior) + " has not failed"};
    return {{{"last", sess.c[k]}, {"level", prior}, {"high", std::max(sess.h[p], sess.h[k])}}, ""};
}

// runner.trap_short_levels
inline J trap_short_levels(const J &read, const J &s) {
    double last = fnum(read["last"], "last");
    double entry = px(last * (1 - sf(s, "runner_buy_pad_pct") / 100));
    double stop = px(fnum(read["high"], "high") * (1 + sf(s, "runner_stop_buffer_pct") / 100));
    double risk = stop - entry;
    double t1 = risk > 0 ? px(std::max(entry - sf(s, "short_trap_target_r") * risk, 0.01)) : entry;
    return {{"Short_Entry", entry}, {"Stop_Cover", stop}, {"Cover_Target_1", t1}, {"Model", TRAP_SHORT}, {"Trap_Level", read["level"]}};
}

inline const char *CONFIRM_BREAK = "confirm_break";      // the Model of a confirmation entry (confirm_entry, 11/24)

// runner.pullback_break (confirm_entry, 11/24): (the read, '') when the last closed bar broke the high of a pullback bar
// (the bar before it closed under its open) and closed over that high, over the session VWAP, on at least the
// session's average bar volume; else (null, why)
inline std::pair<J, std::string> pullback_break(const Frame &sess, bool need_vwap = true) {
    size_t n = sess.size();
    if(n < 4) return {J(), "confirm: not enough bars this session"};
    size_t k = n - 1, p = n - 2;
    if(!(sess.c[p] < sess.o[p])) return {J(), "confirm: no pullback bar before the last one"};
    double level = sess.h[p];
    if(!(sess.h[k] > level && sess.c[k] > level)) return {J(), "confirm: no close over the pullback high " + fmt("%.4g", level)};
    Opt vw = session_vwap(sess);
    if(need_vwap && (!vw || !(sess.c[k] > *vw))) return {J(), "confirm: the break is not over the VWAP"};
    if(!sess.has_volume) return {J(), "confirm: the break bar has under the average volume"};
    Col vol = vol0(sess);
    double sum = 0;
    for(size_t i = 0; i < k; i++) sum += vol[i];
    if(vol[k] < sum / double(k)) return {J(), "confirm: the break bar has under the average volume"};
    return {{{"last", sess.c[k]}, {"level", level}, {"low", std::min(sess.l[p], sess.l[k])}, {"vwap", vw ? J(*vw) : J()}}, ""};
}

// runner.confirm_levels: one marketable buy runner_buy_pad_pct over the last price, the stop runner_stop_buffer_pct under
// the pullback low, Target 1 the plan's own when at least confirm_target_r risk away, else that; Target 2 one risk more
inline J confirm_levels(const J &read, const J &row, const J &s) {
    double last = fnum(read["last"], "last");
    double buy = px(last * (1 + sf(s, "runner_buy_pad_pct") / 100));
    double stop = px(fnum(read["low"], "low") * (1 - sf(s, "runner_stop_buffer_pct") / 100));
    double risk = buy - stop, t1v, t2v;
    Opt t1 = num(get(row, "Sell_Target_1"));
    if(risk <= 0) t1v = t2v = buy;
    else {
        double need = buy + sf(s, "confirm_target_r") * risk;
        t1v = px((t1 && *t1 >= need) ? *t1 : need);
        t2v = px(t1v + risk);
    }
    return {{"Buy_Start", buy}, {"Add_Price", buy}, {"Stop_Exit", stop}, {"Sell_Target_1", t1v}, {"Sell_Target_2", t2v},
            {"Reward_Risk", risk > 0 ? J(py_round((t1v - buy) / risk, 2)) : J(NaN)},
            {"Entry_Style", "Full size"}, {"Direction", "Bullish"}, {"Intraday_Trend", "Bullish"}, {"Intraday_Last", read["last"]},
            {"Reference_Price", read["last"]}, {"Selloff_Type", "n/a"}, {"Peak_Broken", false}, {"Higher_Low", true},
            {"Model", CONFIRM_BREAK}, {"Confirm_Break_Level", read["level"]}};
}

inline J hod_levels(const J &read, const J &s) {
    double last = fnum(read["last"], "last");
    double buy = px(last * (1 + sf(s, "runner_buy_pad_pct") / 100));
    double stop = px(buy * (1 - sf(s, "runner_stop_pct") / 100));
    double target = px(buy * (1 + sf(s, "runner_target_pct") / 100));
    return {{"Buy_Start", buy}, {"Add_Price", buy}, {"Stop_Exit", stop}, {"Sell_Target_1", target}, {"Sell_Target_2", target},
            {"Sell_Target_3", target}, {"Sell_Target_4", target},
            {"Reward_Risk", buy > stop ? J(py_round((target - buy) / (buy - stop), 2)) : J(NaN)},
            {"Entry_Style", "Full size"}, {"Direction", "Bullish"}, {"Intraday_Trend", "Bullish"}, {"Intraday_Last", read["last"]},
            {"Reference_Price", read["last"]}, {"Selloff_Type", "n/a"}, {"Peak_Broken", false}, {"Higher_Low", true},
            {"Model", "runner_hod"}, {"Runner_Break_Level", read["level"]}};
}

inline J vwap_levels(const J &read, const J &s) {
    J out = hod_levels({{"last", read["last"]}, {"level", read["vwap"]}, {"high", read["high"]}}, s);
    double buy = fnum(out["Buy_Start"], "buy");
    double vw = fnum(read["vwap"], "vwap"), lo = fnum(read["low"], "low");
    double stop = px(py_max(py_min(vw, lo) * (1 - sf(s, "list_runner_vwap_stop_pct") / 100), buy * (1 - sf(s, "runner_stop_pct") / 100)));
    out["Stop_Exit"] = stop;
    out["Reward_Risk"] = buy > stop ? J(py_round((fnum(out["Sell_Target_1"], "t") - buy) / (buy - stop), 2)) : J(NaN);
    out["Runner_Vwap"] = py_round(vw, 4);
    return out;
}

inline J levels(const J &read, const J &s) {
    double last = fnum(read["last"], "last");
    double buy = px(last * (1 + sf(s, "runner_buy_pad_pct") / 100));
    double stop = px(py_min(fnum(read["low"], "low"), fnum(read["ema9"], "ema9")) * (1 - sf(s, "runner_stop_buffer_pct") / 100));
    double cap = px(buy * (1 + sf(s, "pressure_cap_pct") / 100));
    return {{"Buy_Start", buy}, {"Add_Price", buy}, {"Stop_Exit", stop}, {"Sell_Target_1", cap}, {"Sell_Target_2", cap},
            {"Reward_Risk", buy > stop ? J(py_round((cap - buy) / (buy - stop), 2)) : J(NaN)},
            {"Entry_Style", "Full size"}, {"Direction", "Bullish"}, {"Intraday_Trend", "Bullish"}, {"Intraday_Last", read["last"]},
            {"Reference_Price", read["last"]}, {"Selloff_Type", "n/a"}, {"Peak_Broken", false}, {"Higher_Low", true}};
}

inline Opt upside_pct(const J &row) {
    Opt up = num(get(row, "Upside_Pct"));
    if(up) return up;
    Opt d = num(get(row, "High52_Dist"));
    if(d && 0 < std::fabs(*d) && std::fabs(*d) < 1) return (1 / (1 - std::fabs(*d)) - 1) * 100;
    return Opt();
}

inline double min_gain(const J &s, const std::string &phase) {
    J own = phase.empty() ? J(0.0) : attr_or(s, ("runner_min_gain_" + phase + "_pct").c_str(), J(0.0));
    double o = py_truthy(own) ? fnum(own, "own") : 0.0;
    return o > 0 ? o : sf(s, "runner_min_gain_pct");
}

inline long long strength(const J &row, const J &s, const std::string &phase) {
    long long st = 0;
    Opt up = upside_pct(row);
    double step = sf(s, "runner_upside_step_pct");
    if(up && step > 0 && *up >= step) st++;
    Opt gain = num(get(row, "Runner_Gain_Pct"));
    double need = min_gain(s, phase);
    if(gain && need > 0) {
        st += *gain >= fnum(attr_or(s, "runner_strength_gain_x", J(2.0)), "x") * need;
        st += *gain >= fnum(attr_or(s, "runner_strength_gain_x2", J(4.0)), "x2") * need;
    }
    Opt rsc = num(get(row, "Runner_Score"));
    if((rsc && *rsc != 0.0 ? *rsc : 0.0) >= fnum(attr_or(s, "runner_strength_score", J(5)), "score")) st++;
    if(strategy::text_or_empty(get(row, "News_Hot_Rating")) == "explode") st++;
    return std::min((long long)fnum(attr_or(s, "runner_strength_max", J(2)), "max"), st);
}

inline long long py_int(const J &v) {
    if(v.is_number_integer()) return v.get<long long>();
    if(v.is_number() || v.is_boolean()) { double d = reg::to_float(v, "int"); return (long long)d; }
    if(v.is_string()) { double d; std::string t = strip(v.get<std::string>());
        for(char c : t) if(!(isdigit((unsigned char)c) || c == '-' || c == '+' || c == '_')) throw RuleError("ValueError: int()");
        if(!reg::py_float_str(t, d)) throw RuleError("ValueError: int()"); return (long long)d; }
    throw RuleError("TypeError: int()");
}

// (shares, why) of a runner buy on the share ladder; (0, '') when the ladder is off
inline std::pair<long long, std::string> ladder_shares(const J &row, const J &s, const std::string &phase, Opt capital) {
    std::vector<long long> ladder;
    const J &lad = attr(s, "runner_ladder_shares");
    if(py_truthy(lad)) for(const auto &x : lad) { long long v = py_int(x); if(v > 0) ladder.push_back(v); }
    Opt buy = num(get(row, "Buy_Start")), stop = num(get(row, "Stop_Exit"));
    if(ladder.empty() || !buy || *buy == 0.0) return {0, ""};
    long long k = std::min(strength(row, s, phase), (long long)ladder.size() - 1);
    long long shares = ladder[(size_t)k];
    std::vector<std::string> why = {"ladder step " + std::to_string(k + 1) + ": " + fmt_commas_0f(double(shares))};
    double mcp = sf(s, "runner_max_capital_pct");
    if(capital && *capital != 0.0 && mcp > 0) {
        long long cap = (long long)py_floordiv(*capital * mcp / 100, *buy);
        if(cap < shares) { shares = cap; why.push_back(fmt_g(mcp) + "% of capital: " + fmt_commas_0f(double(cap))); }
    }
    double mrt = sf(s, "max_risk_per_trade");
    if(stop && *stop != 0.0 && *buy > *stop && mrt > 0) {
        long long cap = (long long)py_floordiv(mrt, *buy - *stop);
        if(cap < shares) { shares = cap; why.push_back("risk to the stop: " + fmt_commas_0f(double(cap))); }
    }
    Opt vol = num(get(row, "Session_Volume"));
    if(!vol || *vol == 0.0) vol = num(get(row, "Volume"));
    double mvp = sf(s, "runner_max_volume_pct");
    if(vol && *vol != 0.0 && mvp > 0) {
        long long cap = (long long)(*vol * mvp / 100);
        if(cap < shares) { shares = cap; why.push_back(fmt_g(mvp) + "% of the session volume: " + fmt_commas_0f(double(cap))); }
    }
    std::string w;
    for(size_t i = 0; i < why.size(); i++) w += (i ? "; " : "") + why[i];
    return {std::max(0LL, shares), w};
}

// The movers list and the session list, one row a ticker (the first row; News_* filled from the later rows)
inline J candidates(const J &movers, const J &session_rows) {
    J out = J::array();
    std::map<std::string, size_t> at;
    auto take = [&](const J &list) {
        if(!list.is_array()) return;
        for(const auto &r : list) {
            std::string t = upper(py_truthy(get(r, "Ticker")) ? py_str(get(r, "Ticker")) : "");
            if(t.empty()) continue;
            auto it = at.find(t);
            if(it == at.end()) {
                J row = r;
                row["Ticker"] = t;
                at[t] = out.size();
                out.push_back(row);
                continue;
            }
            J &row = out[it->second];
            for(auto kv = r.begin(); kv != r.end(); ++kv) {
                if(kv.key().rfind("News_", 0) != 0) continue;
                const J &cur = get(row, kv.key());
                bool empty_cur = !row.contains(kv.key()) || cur.is_null() || (cur.is_string() && cur.get<std::string>().empty());
                bool has_v = !(kv->is_null() || (kv->is_string() && kv->get<std::string>().empty()));
                if(empty_cur && has_v) row[kv.key()] = *kv;
            }
        }
    };
    take(movers);
    take(session_rows);
    return out;
}

// (the runner plan rows to try, best gain first; {ticker: why skipped})
inline std::pair<J, J> plan_rows(const J &cands, const std::map<std::string, Frame> &bars_for, const std::string &now,
                                 const std::string &phase, const J &s, const std::string &day) {
    struct R { double gain; const J *row; Frame full; };
    std::vector<R> ranked;
    J skipped = J::object();
    static const Frame empty;
    for(const auto &row : cands) {
        std::string t = py_str(row.at("Ticker"));
        auto it = bars_for.find(t);
        const Frame &bars = it == bars_for.end() ? empty : it->second;
        Frame full = plan_rules::bars_to(bars, now);
        Opt gain = session_gain(bars, now, phase);
        if(!gain) { skipped[t] = "runner: no bars"; continue; }
        double need = min_gain(s, phase);
        if(*gain < need) { skipped[t] = "runner: session gain " + fmt("%.1f", *gain) + "% under " + fmt_g(need) + "%"; continue; }
        ranked.push_back({*gain, &row, full});
    }
    std::stable_sort(ranked.begin(), ranked.end(), [](const R &a, const R &b) { return -a.gain < -b.gain; });
    long long top = (long long)sf(s, "runner_top");
    J out = J::array();
    J re = attr_or(s, "runner_entry", J("pullback"));
    bool hod = re.is_string() && re.get<std::string>() == "hod_break";
    long long count = 0;
    for(const auto &r : ranked) {
        if(top >= 0 ? count >= top : count >= (long long)ranked.size() + top) break;     // ranked[:top] (a negative top: Python slicing)
        count++;
        std::string t = py_str(r.row->at("Ticker"));
        Frame sess = phase_bars(today_of(r.full, now), phase);
        std::string why = volume_ok(sess, phase, *r.row, s);
        J read;
        if(why.empty()) {
            auto p = hod ? hod_break(sess, s) : pullback(sess, r.full, s);
            read = p.first;
            why = p.second;
        }
        if(!why.empty()) { skipped[t] = why; continue; }
        J lv = hod ? hod_levels(read, s) : levels(read, s);
        J o = *r.row;
        for(auto kv = lv.begin(); kv != lv.end(); ++kv) o[kv.key()] = *kv;
        o["Ticker"] = t; o["Session_Day"] = day; o["Session_Phase"] = phase.empty() ? J() : J(phase);
        o["Day_Trade_Score"] = 100.0; o["Session_Score"] = 100.0; o["Runner_Gain_Pct"] = py_round(r.gain, 2);
        o["Entry_State"] = hod ? "Runner HOD break" : "Runner pullback";
        out.push_back(o);
    }
    return {out, skipped};
}

}  // namespace runner
}  // namespace otr

#endif
