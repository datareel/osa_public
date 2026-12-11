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

// night_list.h: the SIP overnight list (osa_public python/osa_sip/osa_sip/night_list.py): every 30 minutes from 20:00
// to 04:00 on the nights Webull trades (and on each news wake) the SIP manager writes
//
//   screeners/sip/reports/sip_daytrade_top10_night.csv (+ its var/internal twin, archive/..._night_<stamp>.csv)
//   screeners/sip/reports/sip_daytrade_night.inc.html   (+ the public copy, sip_public.h render_night)
//   screeners/sip/reports/charts/sip_daytrade_summary_night.png (night_chart.h)
//   var/osa_sip/night/<evening>.jsonl, var/osa_sip/night/sip_daytrade_top10_night_full.csv
//
// Candidates: the hot list's up items fresh for the night and the evening's after-hours list / gainers; only stocks
// Webull trades overnight (the trader's read-only `overnight` view); levels from the after-hours bars; the night's
// technical check from tonight's quotes; ranked by the news run probability, the rating, the move. The reads (the
// broker view, the 5 minute and daily bars) are an IO object (the parity test hands in canned answers).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_SIP_JOBS_NIGHT_LIST_H
#define OSA_SIP_JOBS_NIGHT_LIST_H

#include <functional>
#include <regex>

#include "sip_inputs.h"
#include "sip_run_csv.h"
#include "bar_cache.h"
#include "fillcheck.h"
#include "yahoo_child.h"
#include "sip_public.h"
#include "nh_py.h"
#include "osa_core_lib.h"
#include "sip_run_daytrade.h"
#include "sip_run_html.h"
#include "sip_run_intraday.h"
#include "sip_run_outputs.h"
#include "sip_run_tech.h"

namespace sj {
namespace night {

using nh::J;
using siprun::Frame;
using siprun::Row;
using siprun::opt;

const int START_MIN = 20 * 60, END_MIN = 4 * 60, FRESH_HOURS = 24, MOVERS_TAKE = 10, HISTORY_DAYS = 30;
inline bool in(const std::string &r) { return r == "explode" || r == "up_lot" || r == "up_little"; }   // a RATING_PTS key
// A ticker the night list takes (security review S2): vendor text (the hot list's news symbols, the CSV Ticker
// columns) becomes a command argument and a file name, so only ^[A-Z0-9.^=-]{1,12}$ (osa_sip_validate's set)
inline bool ticker_ok(const std::string &t) {
    static const std::regex re("^[A-Z0-9.^=-]{1,12}$");
    return std::regex_match(t, re);
}

inline bool up(const std::string &r) { return r == "explode" || r == "up_lot" || r == "up_little"; }
inline double rating_pts(const std::string &r) { return r == "explode" ? 25.0 : r == "up_lot" ? 18.0 : r == "up_little" ? 8.0 : 0.0; }
inline int rating_order(const std::string &r) { return r == "explode" ? 3 : r == "up_lot" ? 2 : r == "up_little" ? 1 : 0; }

// night_list._f: float(v), None for NaN / what float() refuses
inline J f_(const J &v) {
    if(v.is_null()) return J();
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(v.is_number()) { double x = v.get<double>(); return std::isnan(x) ? J() : J(x); }
    if(v.is_string()) { double x; if(reg::py_float_str(v.get<std::string>(), x) && !std::isnan(x)) return x; }
    return J();
}

// ---- the clock: an aware now as US Eastern ----
struct When { nh::Tus t; nh::Et et; int minute() const { return et.H * 60 + et.M; } };
inline When at(nh::Tus t) { return {t, nh::et(t)}; }
inline long long evening_of(const When &w) { return w.minute() < END_MIN ? w.et.dn - 1 : w.et.dn; }
inline bool in_night(const When &w) {
    int m = w.minute();
    if(!(m >= START_MIN || m < END_MIN)) return false;
    int wd = nh::weekday_of_day(evening_of(w));
    return wd == 6 || wd == 0 || wd == 1 || wd == 2 || wd == 3;
}
inline long long session_day(const When &w) {
    long long d = evening_of(w) + 1;
    while(nh::weekday_of_day(d) >= 5) d++;
    return d;
}

// pd.Timestamp(str(text)) in UTC; nullopt for what pandas refuses ('' is NaT: `present`)
struct TsVal { bool present = false; nh::OptT t; };
inline TsVal utc_of(const J &v) {
    TsVal r;
    if(v.is_null()) return r;                           // str(None) = 'None': refused
    std::string s = v.is_string() ? v.get<std::string>() : nh::repr(v);
    if(s.empty()) { r.present = true; return r; }       // NaT: compares False with everything
    r.t = nh::parse_iso(s);
    r.present = r.t.has_value();
    return r;
}

// ---- candidates ----
inline J hot_candidates(const std::string &data, const When &now) {
    J doc;
    J out = J::object();
    if(!nh::try_load(nh::join(data, "news/hot/hot_list.json"), doc)) return out;
    J items = doc.is_object() ? nh::get(doc, "items") : doc;
    for(auto &e : nh::or_list(items)) {
        if(!e.is_object() || !nh::truthy(nh::get(e, "symbol"))) continue;
        std::string rating = nh::str_or(e, "rating_after");
        if(rating.empty()) rating = nh::str_or(nh::get(e, "check"), "rating_after");
        if(rating.empty()) rating = nh::str_or(e, "rating");
        if(!up(rating)) continue;
        TsVal fresh = utc_of(nh::get(e, "fresh_at")), pub = utc_of(nh::get(e, "published"));
        if(fresh.present) { if(fresh.t && *fresh.t > now.t) continue; }
        else if(!pub.t || nh::secs(now.t - *pub.t) > FRESH_HOURS * 3600.0) continue;   // NaT published: refused too
        std::string t = nh::py_upper(nh::repr(e["symbol"]));
        if(!ticker_ok(t)) continue;                     // not a ticker: never a candidate (S2)
        std::string ep = nh::get(e, "published").is_null() ? "" : nh::repr(e["published"]);
        if(out.contains(t)) {
            const J &pv = out[t]["News_Hot_Time"];
            std::string pt = nh::truthy(pv) ? nh::repr(pv) : "";
            if(pt >= ep) continue;
        }
        J r = J::object();
        r["News_Hot_Rating"] = rating;
        r["News_Hot_Rule"] = nh::str_or(e, "rule");
        r["News_Hot_Title"] = nh::head(nh::str_or(e, "title"), 200);
        r["News_Hot_Time"] = nh::get(e, "published");
        r["Run_Prob"] = f_(nh::get(e, "run_prob"));
        r["Float_Shares"] = f_(nh::get(e, "float_shares"));
        r["Avg_Volume"] = f_(nh::get(e, "avg_volume"));
        r["News_Price"] = f_(nh::get(e, "price"));
        out[t] = r;
    }
    return out;
}

// the evening's after-hours list and gainers (their Sources only: no other column of theirs reaches an output)
inline std::map<std::string, std::vector<std::string>> mover_candidates(const std::string &reports, long long evening,
                                                                        std::vector<std::string> &order) {
    std::map<std::string, std::vector<std::string>> out;
    for(auto nm : std::vector<std::pair<const char *, const char *>>{{"sip_daytrade_top10_post.csv", "after-hours list"},
                                                                    {"sip_movers_post.csv", "after-hours gainer"}}) {
        std::string path = nh::join(reports, nm.first);
        auto mt = nh::mtime(path);
        if(!mt || nh::local_day_num(*mt) != evening) continue;
        siprun::Table t;
        std::string err;
        if(!siprun::read_csv(path, t, err)) continue;
        if(!t.has("Ticker")) continue;
        size_t ci = t.index.at("Ticker");
        for(size_t r = 0; r < t.rows.size() && (int)r < MOVERS_TAKE; r++) {
            std::string tk = ci < t.rows[r].size() ? nh::py_upper(t.rows[r][ci]) : "";
            if(tk.empty() || tk == "NAN" || !ticker_ok(tk)) continue;
            if(!out.count(tk)) order.push_back(tk);
            out[tk].push_back(nm.second);
        }
    }
    return out;
}

// ---- the reads ----
struct View { std::map<std::string, bool> supported; std::map<std::string, double> quotes; };
struct IO {
    std::function<View(const std::vector<std::string> &)> broker_view;
    // {symbol: (bars, source)}; throws for the daily read (no reads: RSI / ADR / trend 'na')
    std::function<std::map<std::string, std::pair<Frame, std::string>>(const std::vector<std::string> &)> bars5, daily;
};

// night_list.after_hours: the last after-hours session in the bars
inline J after_hours(const Frame *bars) {
    J out = J::object();
    if(!bars || bars->empty()) return out;
    std::vector<const siprun::IBar *> ah;
    for(auto &b : *bars) if(b.minute >= 960 && b.minute < 1200) ah.push_back(&b);
    if(ah.empty()) return out;
    int day = ah.back()->day;
    std::vector<const siprun::IBar *> ahd, reg;
    for(auto *b : ah) if(b->day == day) ahd.push_back(b);
    for(auto &b : *bars) if(b.day == day && b.minute >= 570 && b.minute < 960) reg.push_back(&b);
    J close = reg.empty() ? J() : J(reg.back()->c);
    double last = ahd.back()->c;
    std::vector<double> vols;
    for(auto *b : ahd) vols.push_back(b->v == b->v ? b->v : 0.0);
    double vs = 0;
    for(double v : vols) vs += v;                       // whole shares: any order is exact
    out["AH_Last"] = last;
    out["AH_Day"] = siprun::ymd_iso(day);
    out["AH_Volume"] = (long long)vs;
    out["AH_Change"] = nh::truthy(close) ? J(last / close.get<double>() - 1) : J();
    out["Regular_Close"] = close;
    return out;
}

inline double move_pts(const J &move) {
    if(move.is_null()) return 0.0;
    double m = move.get<double>();
    if(m <= 0) return 0.0;
    for(auto fp : std::vector<std::pair<double, double>>{{0.20, 15.0}, {0.10, 11.0}, {0.05, 8.0}, {0.02, 5.0}})
        if(m >= fp.first) return fp.second;
    return 2.0;
}

// numpy's pairwise sum (np.add.reduce of a float64 array): 8 accumulators per 128-block, halves above
inline double np_pairwise(const double *a, size_t n) {
    if(n < 8) { double r = 0.0; for(size_t i = 0; i < n; i++) r += a[i]; return r; }
    if(n <= 128) {
        double r[8];
        for(int j = 0; j < 8; j++) r[j] = a[j];
        size_t i = 8;
        for(; i < n - (n % 8); i += 8) for(int j = 0; j < 8; j++) r[j] += a[i + j];
        double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for(; i < n; i++) res += a[i];
        return res;
    }
    size_t n2 = n / 2;
    n2 -= n2 % 8;
    return np_pairwise(a, n2) + np_pairwise(a + n2, n - n2);
}

// techcheck.daily_reads: RSI_14, Direction (the analyzer's trend vote) and ADR_Pct from daily bars
inline J daily_reads(const Frame *df) {
    J out = J::object();
    if(!df || df->size() < 30) return out;
    try {
        osacore::Bars b;
        for(auto &x : *df) b.push(siprun::ymd_iso(x.day), x.o, x.h, x.l, x.c, x.v);
        osacore::Ind ind = osacore::indicators(b);
        size_t n = b.size();
        auto vote = [](double a, double c) { double d = a - c; return d != d ? 0 : d > 0 ? 1 : d < 0 ? -1 : 0; };
        std::vector<std::string> raw(n), trend;
        for(size_t i = 0; i < n; i++) {
            int score = ind.sar_trend[i] + vote(ind.macd[i], ind.macd_signal[i]) + vote(ind.sma50[i], ind.sma200[i]) +
                        vote(ind.ema9[i], ind.ema20[i]) + vote(b.c[i], ind.vwap[i]) + vote(ind.rsi[i], 50) + vote(ind.plus_di[i], ind.minus_di[i]);
            std::string tr = score >= 3 ? "Bullish" : score <= -3 ? "Bearish" : "Sideways";
            if(ind.adx[i] < 20) tr = "Sideways";
            raw[i] = ind.adx[i] != ind.adx[i] ? "Warmup" : tr;
        }
        for(size_t i = 0; i < n; i++) {
            size_t a = i + 1 >= 3 ? i - 2 : 0;
            bool same = (i - a + 1) == 3;
            for(size_t k = a; same && k <= i; k++) if(raw[k] != raw[i]) same = false;
            if(trend.empty() || raw[i] == "Warmup" || same) trend.push_back(raw[i]);
            else if(trend.back() == "Warmup") trend.push_back("Sideways");
            else trend.push_back(trend.back());
        }
        double rsi = ind.rsi[n - 1];
        if(rsi == rsi && std::isfinite(rsi)) out["RSI_14"] = rsi;
        const std::string &t = trend.back();
        if(t == "Bullish" || t == "Bearish" || t == "Sideways") out["Direction"] = t;
        // daily_profile's ADR_Pct: ((High - Low) / prev close) of the last 10 kept days, pandas' mean (numpy's
        // pairwise sum of the values, a NaN counted as 0, over the count of the others)
        std::vector<double> adr10;
        for(size_t i = n > 60 ? n - 60 : 0; i < n; i++)
            if(b.o[i] > 0 && b.h[i] >= b.l[i]) adr10.push_back(i > 0 ? (b.h[i] - b.l[i]) / b.c[i - 1] : std::nan(""));
        if(adr10.size() > 10) adr10.erase(adr10.begin(), adr10.end() - 10);
        std::vector<double> vals;
        size_t cnt = 0;
        for(double x : adr10) { vals.push_back(x == x ? x : 0.0); cnt += x == x; }
        J adr = cnt ? J(np_pairwise(vals.data(), vals.size()) / double(cnt)) : J();
        if(nh::truthy(adr)) out["ADR_Pct"] = adr;
    } catch(const std::exception &) {}
    return out;
}

// techcheck.evaluate for 'night': tonight's quotes (path) and the 8 PM close (base)
inline J tech_night(const Row &row, const siprun::TechSettings &ts, const std::vector<double> &path, const J &base) {
    siprun::Detail d;
    for(const char *c : siprun::TECH_CHECKS) d[c] = siprun::Check();
    opt move;
    std::vector<double> quotes;
    for(double q : path) if(q == q && q != 0) quotes.push_back(q);
    if(!quotes.empty()) {
        double last = quotes.back();
        if(nh::truthy(base)) {
            double b = base.get<double>();
            move = last / b - 1;
            double mx = quotes[0];
            for(double q : quotes) if(q > mx) mx = q;
            d["hold"] = siprun::hold_check(b, mx, last, ts);
        }
        int hl = siprun::higher_lows(quotes, ts.low_slack, ts.min_bars);
        if(hl >= 0) d["higher_lows"].state = hl ? "pass" : "fail";
    }
    if(!move) move = siprun::f(row, "Session_Move");
    opt adr = siprun::f(row, "ADR_Pct");
    if(!adr || *adr == 0) adr = siprun::f(row, "ATR_Pct");
    if(adr && *adr > 0 && move) {
        double mult = std::max(*move, 0.0) / *adr;
        d["extension"].state = mult <= ts.max_adr ? "pass" : "fail";
        d["extension"].value = mult;
    }
    if(auto rsi = siprun::f(row, "RSI_14")) { d["rsi"].state = *rsi <= ts.max_rsi ? "pass" : "fail"; d["rsi"].value = *rsi; }
    const J &dir = siprun::get(row, "Direction");
    if(dir.is_string() && !dir.get<std::string>().empty() && dir.get<std::string>() != "Warmup") {
        d["trend"].state = dir.get<std::string>() == "Bearish" ? "fail" : "pass";
        d["trend"].value = dir;
    }
    return siprun::tech_verdict(d, ts);
}

// ---- the quote history ----
inline std::string night_dir(const std::string &data) { return nh::pick(nh::join(data, "var/osa_sip/night"), nh::join(data, "proc/osa_sip/night")); }
inline std::string history_file(const std::string &data, long long evening) { return nh::join(night_dir(data), nh::day_str(evening) + ".jsonl"); }
inline std::vector<J> load_history(const std::string &data, long long evening) {
    std::vector<J> out;
    std::ifstream in(history_file(data, evening));
    std::string line;
    while(std::getline(in, line)) { try { out.push_back(nh::loads(line)); } catch(...) {} }
    return out;
}
// isoformat(timespec='seconds') of the aware ET time
inline std::string et_isoformat(nh::Tus t) {
    nh::Et e = nh::et(t);
    long long wall = nh::days_from_civil(e.y, unsigned(e.m), unsigned(e.d)) * 86400 + e.H * 3600 + e.M * 60 + e.S;
    long long s = t >= 0 ? t / 1000000 : -((-t + 999999) / 1000000);
    long long off = wall - s;
    char b[48];
    std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d%c%02lld:%02lld", e.y, e.m, e.d, e.H, e.M, e.S, off < 0 ? '-' : '+',
                  std::llabs(off) / 3600, std::llabs(off) % 3600 / 60);
    return b;
}
inline void record_quotes(const std::string &data, const std::vector<Row> &rows, const When &now) {
    J pts = J::object();
    for(auto &r : rows)
        if(nh::truthy(siprun::get(r, "Night_Last"))) {
            J p = J::object();
            p["q"] = r["Night_Last"];
            p["base"] = siprun::get(r, "AH_Last").is_null() || siprun::is_nan(siprun::get(r, "AH_Last")) ? J() : r["AH_Last"];
            pts[nh::repr(r["Ticker"])] = p;
        }
    if(pts.empty()) return;
    long long ev = evening_of(now);
    std::string path = history_file(data, ev);
    nh::makedirs(nh::fs::path(path).parent_path().string());
    J line = J::object();
    line["time"] = et_isoformat(now.t);
    line["quotes"] = pts;
    nh::append_line(path, nh::dumps(line));
    std::string keep = nh::day_str(ev - HISTORY_DAYS);
    std::error_code ec;
    for(auto &e : nh::fs::directory_iterator(nh::fs::path(path).parent_path(), ec)) {
        std::string n = e.path().filename().string();
        if(n.size() == 16 && n.substr(10) == ".jsonl" && n[4] == '-' && n[7] == '-' && n.substr(0, 10) < keep) nh::fs::remove(e.path(), ec);
    }
}

// ---- build ----
struct Settings {
    double news_min_price = 0.01, min_price = 1.0;
    int lookback = 10, top = 10;
    siprun::TechSettings ts;
    static Settings from(const J &st) {
        Settings s;
        s.news_min_price = siprun::jnum(st, "news_min_price", 0.01);
        s.min_price = siprun::jnum(st, "min_price", 1.0);
        s.lookback = (int)siprun::jnum(st, "intraday_lookback_days", 10);
        s.top = (int)siprun::jnum(st, "daytrade_top", 10);
        s.ts = siprun::TechSettings::from(st);
        return s;
    }
};

struct Logger { std::function<void(const std::string &, const std::string &)> out = [](const std::string &, const std::string &) {}; };

inline std::vector<Row> build(const std::string &data, const Settings &S, const IO &io, const When &now, const Logger &log) {
    long long evening = evening_of(now);
    J news = hot_candidates(data, now);
    std::vector<std::string> morder;
    auto movers = mover_candidates(nh::join(data, "screeners/sip/reports"), evening, morder);
    std::set<std::string> ts;
    for(auto it = news.begin(); it != news.end(); ++it) ts.insert(it.key());
    for(auto &kv : movers) ts.insert(kv.first);
    std::vector<std::string> tickers(ts.begin(), ts.end());
    if(tickers.empty()) { log.out("INFO", "night list: no candidates"); return {}; }
    View view = io.broker_view(tickers);
    std::vector<std::string> unknown, keep, dropped;
    for(auto &t : tickers) {
        auto it = view.supported.find(t);
        if(it == view.supported.end()) unknown.push_back(t);
        else if(it->second) keep.push_back(t);
        else dropped.push_back(t);
    }
    auto joinv = [](const std::vector<std::string> &v) { std::string s; for(auto &x : v) s += (s.empty() ? "" : ", ") + x; return s; };
    if(!unknown.empty()) log.out("INFO", "night list: overnight support unknown for " + joinv(unknown) + ": left out");
    if(!dropped.empty()) log.out("INFO", "night list: not traded overnight at Webull: " + joinv(dropped));
    std::map<std::string, std::pair<Frame, std::string>> bars, daily;
    if(!keep.empty()) bars = io.bars5(keep);
    if(!keep.empty()) {
        try { daily = io.daily(keep); }
        catch(const std::exception &e) { log.out("WARNING", std::string("night list: daily bars failed: ") + e.what()); daily.clear(); }
    }
    auto history = load_history(data, evening);
    int today = now.et.y * 10000 + now.et.m * 100 + now.et.d;
    std::vector<Row> rows;
    for(auto &t : keep) {
        Row r = Row::object();
        r["Ticker"] = t;
        r["Session_Phase"] = "night";
        r["Overnight"] = "yes";
        bool is_news = news.contains(t);
        if(movers.count(t)) { J s = J::array(); for(auto &x : movers[t]) s.push_back(x); r["Sources"] = s; }
        if(is_news) for(auto it = news[t].begin(); it != news[t].end(); ++it) r[it.key()] = it.value();
        std::string src = is_news ? "news" : "";
        for(auto &x : movers.count(t) ? movers[t] : std::vector<std::string>()) src += (src.empty() ? "" : ", ") + x;
        r["Sources"] = src;
        auto bi = bars.find(t);
        const Frame *b = bi == bars.end() ? nullptr : &bi->second.first;
        r["Bars_Source"] = bi == bars.end() ? "" : bi->second.second;
        J ah = after_hours(b);
        for(auto it = ah.begin(); it != ah.end(); ++it) r[it.key()] = it.value();
        auto qi = view.quotes.find(t);
        J night = qi == view.quotes.end() ? J() : J(qi->second);
        r["Night_Last"] = night;
        J base = siprun::get(r, "AH_Last");
        if(siprun::is_nan(base)) base = J();
        r["Night_Move"] = (nh::truthy(night) && nh::truthy(base)) ? J(night.get<double>() / base.get<double>() - 1) : J();
        J ref = nh::truthy(night) ? night : nh::truthy(base) ? base : siprun::get(r, "News_Price");
        if(siprun::is_nan(ref) || !nh::truthy(ref)) continue;
        double floor = is_news ? S.news_min_price : S.min_price;
        if(ref.get<double>() < floor) continue;
        try {
            J ep = siprun::extended_profile(b ? *b : Frame(), today, "post", S.lookback);
            for(auto it = ep.begin(); it != ep.end(); ++it) r[it.key()] = it.value();
        } catch(const std::exception &e) { log.out("WARNING", t + ": after-hours profile failed: " + e.what()); }
        Row lr = r;
        lr["AH_Last"] = ref;
        J lv = siprun::session_levels(lr, "post");
        if(lv.contains("Plan_Problem")) { log.out("WARNING", t + ": no plan (night): " + nh::repr(lv["Plan_Problem"])); continue; }
        if(lv.empty()) continue;
        for(auto it = lv.begin(); it != lv.end(); ++it) r[it.key()] = it.value();
        r["Reference_Source"] = nh::truthy(night) ? "overnight quote" : "after-hours close";
        J move = !r["Night_Move"].is_null() ? r["Night_Move"] : (siprun::is_nan(siprun::get(r, "AH_Change")) ? J() : siprun::get(r, "AH_Change"));
        r["Session_Move"] = move;
        J rp = siprun::get(r, "Run_Prob");
        // Python: 60 * (Run_Prob or 0) + RATING_PTS.get(rating, 0) is the int 0 with neither (min() then keeps the int)
        bool has_rp = nh::truthy(rp) && !siprun::is_nan(rp);
        double rpt = rating_pts(siprun::str(r, "News_Hot_Rating"));
        bool news_int = !has_rp && rpt == 0.0 && !in(siprun::str(r, "News_Hot_Rating"));
        double news_pts = 60 * (has_rp ? rp.get<double>() : 0.0) + rpt;
        double score = reg::py_round(std::min(100.0, news_pts + move_pts(move)), 1);
        r["Night_Score"] = score;
        double np = news_pts < score ? news_pts : score;
        r["News_Points"] = (news_pts < score && news_int) ? J((long long)0) : J(reg::py_round(np, 1));
        r["Tech_Points"] = reg::py_round(score - np, 1);
        auto di = daily.find(t);
        J dr = daily_reads(di == daily.end() ? nullptr : &di->second.first);
        for(auto it = dr.begin(); it != dr.end(); ++it) r[it.key()] = it.value();
        std::vector<double> path;
        for(auto &h : history) {
            const J &q = nh::get(nh::get(nh::get(h, "quotes"), t), "q");
            if(nh::truthy(q)) path.push_back(nh::fnum(q));
        }
        if(nh::truthy(night)) path.push_back(night.get<double>());
        J tv = tech_night(r, S.ts, path, base);
        for(auto it = tv.begin(); it != tv.end(); ++it) r[it.key()] = it.value();
        r["Session_Score"] = r["Night_Score"];
        r["Day_Trade_Score"] = r["Night_Score"];
        rows.push_back(r);
    }
    // techcheck.gate: the rows already carry their night verdict
    std::vector<Row> kept;
    for(auto &r : rows) {
        if(r["Tech_Pass"].get<bool>() || !S.ts.gate) kept.push_back(r);
        else log.out("INFO", "  night " + nh::repr(r["Ticker"]) + " refused: " + nh::repr(r["Tech_Refusal"]) + " (" + nh::repr(r["Tech_Checks"]) + ")");
    }
    auto key_rp = [](const Row &r) { J v = siprun::get(r, "Run_Prob"); return (v.is_null() || siprun::is_nan(v)) ? -1.0 : v.get<double>(); };
    auto key_mv = [](const Row &r) { J v = siprun::get(r, "Session_Move"); return v.is_null() ? -9.0 : v.get<double>(); };
    std::stable_sort(kept.begin(), kept.end(), [&](const Row &a, const Row &b) {
        double x = -key_rp(a), y = -key_rp(b);
        if(x != y) return x < y;
        int ra = -rating_order(siprun::str(a, "News_Hot_Rating")), rb = -rating_order(siprun::str(b, "News_Hot_Rating"));
        if(ra != rb) return ra < rb;
        double ma = -key_mv(a), mb = -key_mv(b);
        if(ma != mb) return ma < mb;
        return siprun::str(a, "Ticker") < siprun::str(b, "Ticker");
    });
    if((int)kept.size() > S.top) kept.resize(size_t(std::max(0, S.top)));
    std::string day = nh::day_str(session_day(now));
    for(size_t i = 0; i < kept.size(); i++) {
        Row &r = kept[i];
        r["DT_Rank"] = (long)(i + 1);
        r["Session_Day"] = day;
        char b[512];
        J rpj = siprun::get(r, "Run_Prob");
        std::string rp = rpj.is_null() ? "None" : otr::py_str(rpj);
        std::string mv = r["Session_Move"].is_null() ? "n/a" : reg::pct(r["Session_Move"].get<double>(), 1, true);
        std::snprintf(b, sizeof b, "  night %2zu %-6s score %5.1f run_prob %s %s move %s  ref %.4g buy %.4g stop %.4g T1 %.4g", i + 1,
                      siprun::str(r, "Ticker").c_str(), r["Night_Score"].get<double>(), rp.c_str(),
                      siprun::str(r, "News_Hot_Rating").empty() ? "-" : siprun::str(r, "News_Hot_Rating").c_str(), mv.c_str(),
                      nh::fnum(r["Reference_Price"]), nh::fnum(r["Buy_Start"]), nh::fnum(r["Stop_Exit"]), nh::fnum(r["Sell_Target_1"]));
        log.out("INFO", b);
    }
    return kept;
}

// ---- write ----
inline const std::vector<std::string> &COLUMNS() {
    static const std::vector<std::string> v = {"DT_Rank", "Ticker", "Overnight", "Reference_Price", "Night_Last", "Night_Move", "AH_Last", "AH_Change",
        "AH_Volume", "AH_Day", "Session_Move", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Sell_Target_1", "Sell_Target_2",
        "Sell_Target_3", "Sell_Target_4", "Reward_Risk", "Session_Levels", "Session_Phase", "Session_Day", "Tech_Pass", "Tech_Passed",
        "Tech_Checks", "Tech_Reasons", "Tech_Refusal", "Tech_Points", "RSI_14", "ADR_Pct", "Direction"};
    return v;
}
inline const std::vector<std::string> &INTERNAL_COLUMNS() {
    static std::vector<std::string> v;
    if(v.empty()) {
        v = {"DT_Rank", "Ticker", "Night_Score", "Run_Prob", "News_Hot_Rating", "News_Hot_Rule", "News_Hot_Time", "News_Hot_Title", "Sources",
             "Reference_Source", "Bars_Source", "Session_Score", "Day_Trade_Score", "News_Points"};
        for(size_t i = 2; i < COLUMNS().size(); i++) v.push_back(COLUMNS()[i]);
    }
    return v;
}
// night_list.to_frame: {c: r.get(c)} (a missing key is None)
inline siprun::Table2 to_frame(const std::vector<Row> &rows, const std::vector<std::string> &cols) {
    std::vector<Row> rs;
    for(auto &r : rows) { Row x = Row::object(); for(auto &c : cols) x[c] = r.contains(c) ? r[c] : J(); rs.push_back(x); }
    siprun::Table2 t = siprun::make_table(rs, cols);
    siprun::round4(t);
    return t;
}

inline std::string pctv(const J &v) {
    if(v.is_null() || siprun::is_nan(v)) return "";
    return nh::fmt("%+.1f", 100 * v.get<double>()) + "%";
}
inline std::string pxv(const J &v) {
    J f = f_(v);
    if(f.is_null()) return "";
    double x = f.get<double>();
    return x >= 1 ? nh::fmt("%.2f", x) : nh::fmt("%.4f", x);
}
inline std::string day_title(long long d) {                 // f"{day:%a %b} {day.day}"
    static const char *W[] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
    static const char *M[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    int y, m, dd;
    nh::civil_from_days(d, y, m, dd);
    return std::string(W[nh::weekday_of_day(d)]) + " " + M[m - 1] + " " + std::to_string(dd);
}
inline std::string render(const std::vector<Row> &rows, const When &now, const std::string &generated) {
    std::string head = "<h2 style=\"margin-top:22px\">Overnight top " + std::to_string(rows.empty() ? 10 : rows.size()) +
                       " for the night before " + day_title(session_day(now)) + " (8:00 PM - 4:00 AM ET)</h2>";
    std::string note = "<p class=\"osa-small osa-muted\">Overnight trading (the 24-hour market from 8 PM to 4 AM ET) works only "
                       "with limit orders, at brokers that offer it, and only for the stocks they list for it: this list keeps "
                       "stocks with an overnight session. Volume is very thin and spreads wide; size small and never chase. "
                       "Every pick passed the technical check (above its 8 PM close and holding it, not overextended against its "
                       "average daily range, RSI not overheated, daily trend not bearish).</p>";
    if(rows.empty()) return head + note + "<p class=\"osa-muted\">No overnight setups yet tonight.</p>";
    std::string fig = "<figure class=\"osa-dt-summary\"><img class=\"osa-zoom\" src=\"charts/sip_daytrade_summary_night.png\" "
                      "alt=\"Overnight moves since 8 PM\"></figure>";
    std::string trs;
    for(auto &r : rows) {
        std::string reasons = siprun::esc(siprun::get(r, "Tech_Reasons").is_null() ? J("") : r["Tech_Reasons"]);
        if(nh::truthy(siprun::get(r, "Tech_Passed"))) reasons += " (" + siprun::esc(r["Tech_Passed"]) + ")";
        std::vector<std::string> cells = {std::to_string(r["DT_Rank"].get<long>()), "<strong>" + siprun::esc(r["Ticker"]) + "</strong>", reasons,
                                          pxv(siprun::get(r, "Reference_Price")), pctv(siprun::get(r, "Session_Move")), pxv(siprun::get(r, "Buy_Start")),
                                          pxv(siprun::get(r, "Stop_Exit")), pxv(siprun::get(r, "Sell_Target_1")), pxv(siprun::get(r, "Sell_Target_2"))};
        trs += "<tr>";
        for(auto &c : cells) trs += "<td>" + c + "</td>";
        trs += "</tr>";
    }
    std::string table = "<div class=\"osa-table-wrap\"><table class=\"osa-table\"><thead><tr><th>#</th><th>Ticker</th>"
                        "<th>Technical reasons</th><th>Price</th><th>Move</th><th>Buy</th><th>Stop</th>"
                        "<th>Target 1</th><th>Target 2</th></tr></thead><tbody>" + trs + "</tbody></table></div>";
    std::string rules = "<p class=\"osa-small\">Exits: sell with a limit order at or just under the bid if it trades below the stop "
                        "(stop orders do not trigger overnight); after Target 2 raise your exit to your cost; be out by 4 AM or "
                        "carry it into the pre-market with a stop.</p>";
    return head + note + fig + table + rules + "\n<p class=\"osa-small osa-muted\">Updated " + siprun::esc_s(generated) + ".</p>";
}

inline std::string generated_text(const When &now) {         // '%a %b %d, %Y %I:%M %p ET'
    static const char *W[] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
    static const char *M[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    char b[64];
    int h12 = now.et.H % 12 == 0 ? 12 : now.et.H % 12;
    std::snprintf(b, sizeof b, "%s %s %02d, %04d %02d:%02d %s ET", W[now.et.wday], M[now.et.m - 1], now.et.d, now.et.y, h12, now.et.M,
                  now.et.H < 12 ? "AM" : "PM");
    return b;
}
inline std::string stamp_of(const When &now) {                // FILE_STAMP_FORMAT %Y%m%d_%H%M%S
    char b[32];
    std::snprintf(b, sizeof b, "%04d%02d%02d_%02d%02d%02d", now.et.y, now.et.m, now.et.d, now.et.H, now.et.M, now.et.S);
    return b;
}

// the chart: written by the caller's function (night_chart.h), nullopt-free: returns whether a file was written
using ChartFn = std::function<bool(const std::vector<Row> &, const std::vector<J> &, const std::string &, const When &)>;

inline void write(const std::string &data, const std::vector<Row> &rows, const When &now, const ChartFn &chart, const Logger &log) {
    std::string reports = nh::join(data, "screeners/sip/reports"), archive = nh::join(reports, "archive");
    std::string stamp = stamp_of(now);
    siprun::Table2 frame = to_frame(rows, COLUMNS());
    nh::makedirs(reports);
    nh::makedirs(archive);
    siprun::write_public_csv(data, "screeners/sip/reports/sip_daytrade_top10_night.csv", frame);
    siprun::write_file(nh::join(archive, "sip_daytrade_top10_night_" + stamp + ".csv"), siprun::to_csv(frame));
    nh::makedirs(night_dir(data));
    siprun::write_file(nh::join(night_dir(data), "sip_daytrade_top10_night_full.csv"), siprun::to_csv(to_frame(rows, INTERNAL_COLUMNS())));
    record_quotes(data, rows, now);
    try {
        std::string png = nh::join(reports, "charts/sip_daytrade_summary_night.png");
        if(chart && chart(rows, load_history(data, evening_of(now)), png, now)) {
            nh::makedirs(nh::join(archive, "charts"));
            std::error_code ec;
            nh::fs::copy_file(png, nh::join(archive, "charts/sip_daytrade_summary_night_" + stamp + ".png"),
                              nh::fs::copy_options::overwrite_existing, ec);
        }
    } catch(const std::exception &e) { log.out("WARNING", std::string("night chart failed: ") + e.what()); }
    std::string generated = generated_text(now);
    std::string run_stamp = siprun::run_stamp("night", now.t / 1000000);
    siprun::write_file(nh::join(reports, "sip_daytrade_night.inc.html"), siprun::public_text(run_stamp + siprun::fragment("sip", render(rows, now, generated))));
    try {
        if(sippublic::enabled()) {
            long long sd = session_day(now);
            int y, m, d;
            nh::civil_from_days(sd, y, m, d);
            sippublic::Day day{y, m, d};
            std::vector<Row> rs(rows.begin(), rows.end());
            std::string html = run_stamp + sippublic::render_night(rs, day, generated);
            sippublic::write_checked(nh::join(reports, "sip_daytrade_night_public.inc.html"), html, rs, "night",
                                     nh::join(data, "var/osa_sip_public_status.json"));
        }
    } catch(const std::exception &e) { log.out("WARNING", std::string("public night list not written: ") + e.what()); }
    log.out("INFO", "night list: " + std::to_string(rows.size()) + " picks written (sip_daytrade_top10_night.csv)");
}

}  // namespace night
}  // namespace sj

#endif
