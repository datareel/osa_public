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

// plan_rules.h: the owner's Trading_Plan rules as trader options, and the position slots by market conditions.
//
// The C++ production versions of python/osa_sip/osa_sip/broker/plan_rules.py and the pure part of conditions.py
// (both stay the development versions and the reference; tests: python/osa_sip/tests/test_trader_rules_cpp.py).
// Pure functions on bars and the trade settings, no I/O. Not ported here (they need the intraday session reader):
// conditions.market_trend and conditions.session_score.

#ifndef OSA_TRADER_PLAN_RULES_H
#define OSA_TRADER_PLAN_RULES_H

#include <regex>

#include "pandas_lite.h"
#include "strategy.h"

namespace otr {
namespace plan_rules {

const int FADE_VOTES = 2;

inline double sf(const J &settings, const char *k) { return fnum(attr(settings, k), k); }
inline double sf_or(const J &settings, const char *k, double d) { return fnum(attr_or(settings, k, J(d)), k); }
inline bool sb(const J &settings, const char *k) { return py_truthy(attr(settings, k)); }

// The bars up to now; today's bars up to now
inline Frame bars_to(const Frame &bars, const std::string &now) {
    Frame f;
    f.has_volume = bars.has_volume;
    for(size_t i = 0; i < bars.size(); i++)
        if(bars.t[i] <= now) f.push(bars.t[i], bars.o[i], bars.h[i], bars.l[i], bars.c[i], bars.v[i]);
    return f;
}
inline Frame session_bars(const Frame &bars, const std::string &now) {
    Frame d = bars_to(bars, now), f;
    f.has_volume = d.has_volume;
    std::string day = now.substr(0, 10);
    for(size_t i = 0; i < d.size(); i++)
        if(d.date(i) == day) f.push(d.t[i], d.o[i], d.h[i], d.l[i], d.c[i], d.v[i]);
    return f;
}

inline Col typical(const Frame &d) {
    Col t(d.size());
    for(size_t i = 0; i < d.size(); i++) t[i] = (d.h[i] + d.l[i] + d.c[i]) / 3;
    return t;
}
inline Col volume_filled(const Frame &d) {
    Col v(d.size(), 0.0);
    if(d.has_volume)
        for(size_t i = 0; i < d.size(); i++) v[i] = d.v[i] == d.v[i] ? d.v[i] : 0.0;
    return v;
}

// The session VWAP; bars without volume count each bar once
inline Col vwap(const Frame &day) {
    Col tp = typical(day), vol = volume_filled(day);
    if(nansum(vol) <= 0) vol.assign(day.size(), 1.0);
    Col cum = cumsum(vol);
    for(auto &x : cum) if(x == 0) x = NaN;
    Col tv(day.size());
    for(size_t i = 0; i < day.size(); i++) tv[i] = tp[i] * vol[i];
    Col ctv = cumsum(tv), out(day.size());
    for(size_t i = 0; i < day.size(); i++) out[i] = ctv[i] / cum[i];
    return out;
}

// Wilder's RSI
inline Col rsi(const Col &close, int length = 14) {
    Col d = diff(close), g(d.size()), l(d.size());
    for(size_t i = 0; i < d.size(); i++) {
        g[i] = d[i] != d[i] ? NaN : (d[i] < 0 ? 0.0 : d[i]);
        l[i] = d[i] != d[i] ? NaN : -(d[i] > 0 ? 0.0 : d[i]);
    }
    Col gain = ewm(g, 1.0 / length), loss = ewm(l, 1.0 / length), out(d.size());
    for(size_t i = 0; i < d.size(); i++) {
        double lo = loss[i] == 0 ? NaN : loss[i];
        double rs = gain[i] / lo;
        double r = 100 - 100 / (1 + rs);
        out[i] = r != r ? 100.0 : r;
    }
    return out;
}

// EMA 9 over EMA 20 of today's closes, and the last close over its VWAP
inline bool uptrend(const Frame &day) {
    if(day.size() < 3) return false;
    Col e9 = ewm_span(day.c, 9), e20 = ewm_span(day.c, 20), vw = vwap(day);
    size_t n = day.size() - 1;
    return e9[n] > e20[n] && day.c[n] > vw[n];
}

// '' when the plan allows a buy now, else why not
inline std::string entry_gate_reason(const Frame &bars, const std::string &now, Opt last, const J &settings) {
    if(!sb(settings, "entry_gate")) return "";
    Frame day = session_bars(bars, now);
    if(day.size() < 3) return "entry gate: not enough bars today";
    double lst = last ? *last : day.c.back();
    Opt vw = num(J(vwap(day).back()));
    double over = sf(settings, "entry_vwap_max_over_pct");
    if(vw && *vw != 0.0 && lst > *vw * (1 + over / 100))
        return "entry gate: " + fmt("%.2f", lst) + " is over VWAP " + fmt("%.2f", *vw) + " by more than " + fmt_g(over) + "%";
    Frame upto = bars_to(bars, now);
    Col closes;
    for(double x : upto.c) if(x == x) closes.push_back(x);
    Col r = rsi(closes);
    if(r.size() >= 2) {
        double now_rsi = r[r.size() - 1], before = r[r.size() - 2];
        double mx = sf(settings, "entry_rsi_max");
        if(now_rsi >= mx) return "entry gate: RSI " + fmt_0f(now_rsi) + " not under " + fmt_g(mx);
        if(now_rsi > before) return "entry gate: RSI " + fmt_0f(now_rsi) + " rising (wait for it to drop)";
    }
    if(sb(settings, "entry_red_candle") && uptrend(day)) {
        size_t n = day.size() - 1;
        if(!(day.c[n] < day.o[n])) return "entry gate: uptrend, waiting for a red candle";
    }
    return "";
}

// The proxy read of the last n bars: each read 'buyers', 'sellers' or None; faded at fade_votes sellers
inline J buyer_pressure(const Frame &day, long long n = 6, long long fade_votes = FADE_VOTES, double volume_dry = 0.6,
                        double close_range = 0.4) {
    J out = J::object();
    out["up_volume"] = nullptr; out["volume_trend"] = nullptr; out["close_in_range"] = nullptr;
    out["vwap_slope"] = nullptr; out["faded"] = false;
    if(day.size() < 3) return out;
    // day.iloc[-n:] (n <= 0: Python slicing rules)
    size_t len = day.size(), s;
    if(n > 0) s = (size_t)n >= len ? 0 : len - (size_t)n;
    else if(n == 0) s = 0;
    else s = std::min(len, (size_t)(-n));
    Frame tail = day.slice(s, len);
    Col vol = volume_filled(tail);
    double vs = nansum(vol);
    if(vs > 0) {
        Col upv;
        for(size_t i = 0; i < tail.size(); i++) if(tail.c[i] >= tail.o[i]) upv.push_back(vol[i]);
        double up = nansum(upv);
        out["up_volume"] = up >= vs / 2 ? "buyers" : "sellers";
        size_t half = std::max<size_t>(1, tail.size() / 2);
        Col rv(vol.end() - std::min(half, vol.size()), vol.end());
        double recent = nanmean(rv);
        double before = NaN;
        if(tail.size() > half) before = nanmean(Col(vol.begin(), vol.end() - half));
        if(before == before && before > 0) {
            size_t k = tail.size() - 1;
            bool sell = recent < volume_dry * before || (recent > before && tail.c[k] < tail.o[k]);
            out["volume_trend"] = sell ? "sellers" : "buyers";
        }
    }
    size_t k = day.size() - 1;
    double rng = day.h[k] - day.l[k];
    if(rng > 0) out["close_in_range"] = (day.c[k] - day.l[k]) / rng >= close_range ? "buyers" : "sellers";
    Col vw = vwap(day);
    if(vw.size() >= 4 && vw[vw.size() - 4] == vw[vw.size() - 4])
        out["vwap_slope"] = (vw.back() >= vw[vw.size() - 4] && day.c[k] >= vw.back()) ? "buyers" : "sellers";
    long long sellers = 0;
    for(const char *key : {"up_volume", "volume_trend", "close_in_range", "vwap_slope"})
        if(out[key].is_string() && out[key].get<std::string>() == "sellers") sellers++;
    out["faded"] = sellers >= fade_votes;
    return out;
}

// '' to hold, else why to sell now (pressure_exits)
inline std::string pressure_exit(double avg_cost, Opt last, Opt high, const Frame &day, const J &settings) {
    if(!sb(settings, "pressure_exits") || avg_cost == 0.0 || !last) return "";
    double gain = (*last / avg_cost - 1) * 100;
    double hl = high && *high != 0.0 ? *high : *last;
    double best = py_max(hl, *last);
    double best_gain = (best / avg_cost - 1) * 100;
    double tmin = sf(settings, "target_min_pct");
    if(best_gain >= tmin && *last <= avg_cost)
        return "back to cost " + fmt("%.2f", avg_cost) + " after reaching +" + fmt("%.1f", best_gain) + "%";
    if(best_gain >= sf(settings, "trail_from_pct")) {
        double wf = sf(settings, "trail_wide_from_pct");
        bool wide = wf > 0 && best_gain >= wf;
        double pct = wide ? sf(settings, "trail_wide_pct") : sf(settings, "trail_pct");
        double trail = best * (1 - pct / 100);
        if(*last <= trail)
            return "trailing stop " + fmt("%.2f", trail) + " (" + fmt_g(pct) + "% under the high " + fmt("%.2f", best) + ")";
    }
    if(gain < py_max(tmin, sf(settings, "fade_from_pct"))) return "";
    long long votes = (long long)sf_or(settings, "pressure_fade_votes", FADE_VOTES);
    J read = buyer_pressure(day, (long long)sf(settings, "pressure_bars"), votes,
                            sf_or(settings, "pressure_volume_dry", 0.6), sf_or(settings, "pressure_close_range", 0.4));
    if(read["faded"].get<bool>()) {
        std::string sellers;
        for(auto it = read.begin(); it != read.end(); ++it)
            if(it->is_string() && it->get<std::string>() == "sellers") sellers += (sellers.empty() ? "" : ", ") + it.key();
        return "buyer pressure faded at +" + fmt("%.1f", gain) + "% (" + sellers + ")";
    }
    return "";
}

// The stop the plan raises the position's stop to, or none
inline Opt ratchet_stop(double avg_cost, Opt high, const J &settings) {
    if(avg_cost == 0.0 || !high) return Opt();
    double best = (*high / avg_cost - 1) * 100;
    Opt out;
    double be = sf(settings, "resting_breakeven_pct");
    if(be > 0 && best >= be) out = avg_cost * (1 + sf(settings, "resting_breakeven_pad_pct") / 100);
    double tf = sf(settings, "resting_trail_from_pct");
    if(tf > 0 && best >= tf) {
        double wf = sf(settings, "trail_wide_from_pct");
        bool wide = wf > 0 && best >= wf;
        double pct = wide ? sf(settings, "trail_wide_pct") : sf(settings, "trail_pct");
        double cur = out && *out != 0.0 ? *out : 0.0;
        out = py_max(cur, *high * (1 - pct / 100));
    }
    if(out && *out != 0.0) return strategy::px(*out);
    return Opt();
}

// The plan's position cap in dollars, else none
inline Opt position_cap(const J &settings, Opt capital) {
    double pct = sf(settings, "position_pct_of_capital");
    if(pct <= 0 || !capital || *capital == 0.0) return Opt();
    return *capital * pct / 100;
}

inline double runner_dollars(double runner_position_dollars, double cut, Opt cap) {
    double dollars = runner_position_dollars * py_max(0.0, py_min(1.0, cut));
    return cap && *cap > 0 ? py_min(dollars, *cap) : dollars;
}

inline long long round_lot(long long shares, long long lot) {
    if(lot > 0 && shares >= lot) {
        long long m = shares % lot;                         // Python %: the sign of the divisor
        if(m < 0) m += lot;
        return shares - m;
    }
    return shares;
}

// strptime('%H:%M') of str(t).strip(): one or two digits each, hour 0-23, minute 0-59 -> seconds of the day
inline bool hhmm(const std::string &raw, long long &secs) {
    static const std::regex re(R"(^(\d{1,2}):(\d{1,2})$)");
    std::smatch m;
    std::string t = strip(raw);
    if(!std::regex_match(t, m, re)) return false;
    int h = std::stoi(m[1].str()), mi = std::stoi(m[2].str());
    if(h > 23 || mi > 59) return false;
    secs = h * 3600LL + mi * 60LL;
    return true;
}
// now: "YYYY-MM-DDTHH:MM:SS[.ffffff]" -> seconds of the day (with the fraction)
inline double time_of_day(const std::string &now) {
    if(now.size() < 19) throw RuleError("now is not an ISO time: " + now);
    double s = std::stoi(now.substr(11, 2)) * 3600.0 + std::stoi(now.substr(14, 2)) * 60.0 + std::stoi(now.substr(17, 2));
    if(now.size() > 20 && now[19] == '.') s += std::stod("0" + now.substr(19));
    return s;
}

// now from start to end (HH:MM; the same time or malformed: never)
inline bool in_blackout(const J &start, const J &end, const std::string &now) {
    long long a, b;
    if(!hhmm(py_str(start), a) || !hhmm(py_str(end), b)) return false;
    double t = time_of_day(now);
    return double(a) <= t && t < double(b);
}

inline bool has_news(const J &row) {
    Opt nc = num(get(row, "News_Count"));
    double c = nc && *nc != 0.0 ? *nc : 0.0;
    std::string ln = strip(strategy::text_or_empty(get(row, "Latest_News")));
    return c > 0 || !(ln.empty() || ln == "nan" || ln == "None");
}

// The plan's session and trade-count rules: '' or why no new entry
inline std::string session_reason(const J &row, const std::string &phase, const std::string &now, const J &settings,
                                  long long traded) {
    double mx = sf(settings, "max_trades_per_day");
    if(mx > 0 && double(traded) >= mx) {
        const J &scope = attr(settings, "max_tickers_scope");
        std::string where = scope.is_string() && scope.get<std::string>() == "session" ? "this session" : "today";
        return std::to_string(traded) + " tickers bought " + where + " (max_trades_per_day " +
               py_str(attr(settings, "max_trades_per_day")) + ")";
    }
    if(phase == "pre" && in_blackout(attr(settings, "pre_blackout_start"), attr(settings, "pre_blackout_end"), now))
        return "pre-market blackout " + py_str(attr(settings, "pre_blackout_start")) + "-" +
               py_str(attr(settings, "pre_blackout_end"));
    if(phase == "post" && sb(settings, "post_news_only") && !has_news(row)) return "after hours: no news or catalyst";
    return "";
}

// '' or why a buy now would chase a fading spike (the 5 minute MACD after a big move in the last hour)
inline std::string momentum_fade(const Frame &b5, double min_move_pct = 15.0, long long decline_bars = 3) {
    if(b5.size() < 30) return "";
    size_t n = b5.size(), s = n - 12;
    // idxmax of High over the last 12 (the first maximum; NaN skipped)
    size_t hi_at = s;
    bool any = false;
    for(size_t i = s; i < n; i++)
        if(b5.h[i] == b5.h[i] && (!any || b5.h[i] > b5.h[hi_at])) { hi_at = i; any = true; }
    if(!any) throw RuleError("ValueError: attempt to get argmax of an empty sequence");
    // last.loc[:hi_at] by label: every row of the last 12 up to the first one with hi_at's timestamp... and beyond
    // it when the label repeats (unique timestamps: up to hi_at)
    Col lows;
    for(size_t i = s; i <= hi_at; i++) lows.push_back(b5.l[i]);
    double lo = nanmin(lows);
    double move = lo > 0 ? (b5.h[hi_at] / lo - 1) * 100 : 0.0;
    if(move < min_move_pct) return "";
    Col e12 = ewm_span(b5.c, 12), e26 = ewm_span(b5.c, 26), macd(n);
    for(size_t i = 0; i < n; i++) macd[i] = e12[i] - e26[i];
    Col sig = ewm_span(macd, 9), hist(n);
    for(size_t i = 0; i < n; i++) hist[i] = macd[i] - sig[i];
    if((long long)n > decline_bars) {
        bool all_down = true;
        for(long long i = 1; i <= decline_bars; i++)
            if(!(hist[n - i] < hist[n - i - 1])) { all_down = false; break; }
        if(all_down)
            return "momentum fading: up " + fmt_0f(move) + "% in the hour, the 5m MACD histogram down " +
                   std::to_string(decline_bars) + " bars";
    }
    bool last_below = macd[n - 1] < sig[n - 1], all_below = true;
    for(size_t i = n - 12; i < n; i++) if(!(macd[i] < sig[i])) all_below = false;
    if(last_below && !all_below)
        return "momentum fading: up " + fmt_0f(move) + "% in the hour, the 5m MACD crossed under its signal";
    return "";
}

// '' or why to wait: far over the 5 minute SMA50 buys only near the 5 minute EMA20 or the session VWAP
inline std::string extended_wait(const Frame &b5, double last, double max_ext_pct = 12.0, double near_pct = 1.0) {
    if(b5.size() < 50 || last == 0.0) return "";
    double sma50 = nanmean(Col(b5.c.end() - 50, b5.c.end()));
    if(last <= sma50 * (1 + max_ext_pct / 100)) return "";
    double ema20 = ewm_span(b5.c, 20).back();
    std::string day = b5.date(b5.size() - 1);
    Col tv, vol;
    for(size_t i = 0; i < b5.size(); i++) {
        if(b5.date(i) != day) continue;
        double v = b5.v[i] == b5.v[i] ? b5.v[i] : 0.0;
        vol.push_back(v);
        tv.push_back((b5.h[i] + b5.l[i] + b5.c[i]) / 3 * v);
    }
    double vs = nansum(vol);
    double vwap_v = vs > 0 ? nansum(tv) / vs : ema20;
    double anchor = py_max(ema20, vwap_v);
    if(last <= anchor * (1 + near_pct / 100)) return "";
    return "extended " + fmt_0f(100 * (last / sma50 - 1)) + "% over the 5m SMA50: waiting for a pullback to " +
           fmt("%.4g", anchor) + " (EMA20 / VWAP)";
}

}  // namespace plan_rules

// ------------------------------------------------------------------ conditions.py (the pure part)
namespace conditions {

using plan_rules::sf;

inline double market_factor(const std::string &trend, const J &settings) {
    if(trend == "Bullish") return sf(settings, "market_factor_bullish");
    if(trend == "Bearish") return sf(settings, "market_factor_bearish");
    return sf(settings, "market_factor_neutral");
}

inline double score_factor(Opt score, const J &settings) {
    if(!score) return sf(settings, "score_factor_unknown");
    if(*score >= sf(settings, "score_good")) return 1.0;
    if(*score >= sf(settings, "score_fair")) return sf(settings, "score_factor_fair");
    return sf(settings, "score_factor_poor");
}

struct Slots {
    long long slots = 0;
    std::string market;
    double market_factor = 0;
    Opt score;
    std::string score_source;
    double score_factor = 0;
    std::optional<long long> by_capital;
    std::string why() const {
        std::string sc = score ? fmt_0f(*score) + " (" + score_source + ")" : "none yet";
        std::string cap = by_capital ? ", cash pays for " + std::to_string(*by_capital) : "";
        return std::to_string(slots) + " positions: market " + market + " x" + fmt_g(market_factor) + ", session score " +
               sc + " x" + fmt_g(score_factor) + cap;
    }
    J record() const {
        J r = J::object();
        r["slots"] = slots; r["market"] = market; r["market_factor"] = market_factor; r["score"] = opt_json(score);
        r["score_source"] = score_source; r["score_factor"] = score_factor;
        r["by_capital"] = by_capital ? J(*by_capital) : J();
        return r;
    }
};

// Python floor division of a float by a float, as an int
inline long long floordiv(double a, double b) { return (long long)std::floor(a / b); }

inline Slots position_slots(const J &settings, const std::string &trend, Opt score, const std::string &score_source,
                            long long open_now, Opt spendable) {
    double mf = market_factor(trend, settings), sfac = score_factor(score, settings);
    double mx = sf(settings, "position_slots_max");
    long long slots = (long long)std::floor(mx * mf * sfac + 0.5);
    std::optional<long long> by_capital;
    double mpd = sf(settings, "max_position_dollars");
    if(spendable && mpd > 0) {
        // spendable // max_position_dollars: CPython's float floor division
        double a = *spendable, b = mpd, mod = std::fmod(a, b), div = (a - mod) / b, q;
        if(mod != 0 && ((b < 0) != (mod < 0))) { mod += b; div -= 1.0; }
        if(div != 0) { q = std::floor(div); if(div - q > 0.5) q += 1.0; }
        else q = std::copysign(0.0, a / b);
        by_capital = open_now + (long long)q;
        slots = std::min(slots, *by_capital);
    }
    Slots s;
    s.slots = std::max(0LL, std::min(slots, (long long)mx));
    s.market = trend; s.market_factor = mf; s.score = score; s.score_source = score_source; s.score_factor = sfac;
    s.by_capital = by_capital;
    return s;
}

}  // namespace conditions
}  // namespace otr

#endif
