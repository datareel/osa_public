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

// runners.h: the news runner detector (python/osa_news/osa_news/runners.py): the stocks most likely to run now (the
// hot list's up items of the last 2 hours, today's halts, the session's movers), scored from 2 days of 1 minute bars
// (Yahoo through the yfinance child, one request for all of them); news/hot/runners.json for the trader's runner mode.
// And watch.py: the symbols the news manager watches, each with its tier.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_RUNNERS_H
#define OSA_NEWS_HOT_RUNNERS_H

#include <dirent.h>

#include <regex>

#include "csv_frame.h"
#include "facts_cache.h"
#include "nh_py.h"
#include "hot.h"
#include "yahoo_child.h"

namespace nh {
namespace runners {

struct Bar { Tus t; double o, h, l, c, v; };      // v: NaN for a missing volume (fillna(0) in score)
using Bars = std::vector<Bar>;
using BarsFn = std::function<std::map<std::string, Bars>(const std::vector<std::string> &)>;

inline J defaults() {
    J d = J::object();
    d["min_gain_pct"] = 10.0; d["min_score"] = 3; d["low_float"] = 20e6; d["max_candidates"] = 60; d["movers_top"] = 25;
    d["hot_hours"] = 2.0;
    return d;
}

inline int hm(const Et &e) { return e.H * 60 + e.M; }
inline std::string session_phase(const Et &now) { int t = now.H * 3600 + now.M * 60 + now.S; return t < 9 * 3600 + 1800 ? "pre" : t >= 16 * 3600 ? "post" : "regular"; }
inline bool regular_time(const Et &e) {      // OPEN <= time < CLOSE (microseconds count)
    long long t = (long long)(e.H * 3600 + e.M * 60 + e.S) * 1000000 + e.us;
    return t >= (9LL * 3600 + 1800) * 1000000 && t < 16LL * 3600 * 1000000;
}

// runners.upside
inline J upside(double last, const J &facts) {
    J h = get(facts, "high52_pct");
    if(h.is_null() || last <= 0 || !(-1 < fnum(h) && fnum(h) <= 0)) return J();
    J p = get(facts, "price");
    if(!truthy(p)) return J();
    double high_then = fnum(p) / (1 + fnum(h));
    if(!(high_then != 0)) return J();
    return reg::py_round((high_then / last - 1) * 100, 1);
}

// pandas Series.sum of the volumes: whole numbers of shares, so every summation order gives the same (exact) total
inline double np_sum(const std::vector<double> &v) { double r = 0.0; for(double x : v) r += x; return r; }

// runners.score: the runner read of one stock, nullopt without bars of today
inline std::optional<J> score(const Bars *bars, const Et &now_et, const J &facts, const J *news, bool halted, const J &s) {
    if(!bars || bars->empty()) return std::nullopt;
    std::vector<const Bar *> today, before;
    std::vector<Et> tet, bet;
    for(auto &b : *bars) {
        Et e = et(b.t);
        if(e.dn == now_et.dn) { today.push_back(&b); tet.push_back(e); }
        else if(e.dn < now_et.dn) { before.push_back(&b); bet.push_back(e); }
    }
    if(today.empty()) return std::nullopt;
    double prev_close;
    const Bar *last_reg = nullptr;
    for(size_t i = 0; i < before.size(); i++) if(regular_time(bet[i])) last_reg = before[i];
    if(last_reg) prev_close = last_reg->c;
    else prev_close = !before.empty() ? before.back()->c : today.front()->o;
    std::string phase = session_phase(now_et);
    if(phase == "post") {
        const Bar *lr = nullptr;
        for(size_t i = 0; i < today.size(); i++) if(regular_time(tet[i])) lr = today[i];
        if(lr) prev_close = lr->c;
    }
    double last = today.back()->c;
    double gain = prev_close > 0 ? (last / prev_close - 1) * 100 : 0.0;
    std::vector<double> vol;
    for(auto *b : today) vol.push_back(std::isnan(b->v) ? 0.0 : b->v);
    double session_volume = np_sum(vol);
    int pts = 0;
    std::vector<std::string> why;
    std::string rating = news ? rating_now(*news) : "";
    if(rating == "explode") { pts += 2; why.push_back("explode news"); }
    else if(rating == "up_lot") { pts += 1; why.push_back("up_lot news"); }
    std::vector<double> last15(vol.end() - std::min<size_t>(15, vol.size()), vol.end());
    double per15 = session_volume / std::max(1.0, double(vol.size()) / 15.0);
    J avg = get(facts, "avg_volume");
    double l15 = np_sum(last15);
    if((vol.size() >= 30 && l15 >= 2 * per15 && 2 * per15 > 0) || (truthy(avg) && session_volume >= fnum(avg))) { pts += 1; why.push_back("volume surge"); }
    if(today.size() >= 31) {
        size_t n = today.size();
        double recent = today[n - 1]->c / today[n - 16]->c - 1;
        double earlier = today[n - 16]->c / today[n - 31]->c - 1;
        if(recent > 0 && recent > earlier) { pts += 1; why.push_back("accelerating (" + pct(recent, 1, true) + " in 15 min)"); }
    }
    J flt = get(facts, "float_shares");
    if(truthy(flt) && fnum(flt) < fnum(s["low_float"])) { pts += 1; why.push_back("low float " + fmt("%.1f", fnum(flt) / 1e6) + "M"); }
    if(halted && last > prev_close) { pts += 1; why.push_back("up-halt"); }
    std::string reasons;
    for(size_t i = 0; i < why.size(); i++) reasons += (i ? "; " : "") + why[i];
    J o = J::object();
    o["Ticker"] = J();
    o["Runner_Score"] = pts;
    o["Runner_Reasons"] = reasons;
    o["Gain_Pct"] = reg::py_round(gain, 2);
    o["Last"] = reg::py_round(last, 4);
    o["Prev_Close"] = reg::py_round(prev_close, 4);
    o["Session_Volume"] = session_volume;
    o["Volume"] = session_volume;
    o["Gainer_Change"] = reg::py_round(gain / 100, 4);
    o["Phase"] = phase;
    o["Upside_Pct"] = upside(last, facts);
    o["runner"] = gain >= fnum(s["min_gain_pct"]) && pts >= fnum(s["min_score"]);
    return o;
}

// runners.movers: the session's gainers screen (today's file only), top N
inline std::vector<std::string> movers(const std::string &data, const std::string &phase, int top) {
    std::string path = join(data, "screeners/sip/reports/sip_movers_" + phase + ".csv");
    auto mt = mtime(path);
    if(!mt) return {};
    if(local_day_num(*mt) != local_day_num(time_time())) return {};
    std::string text;
    if(!otr::csv::read_text(path, text)) return {};
    try { otr::pyjson::decode_utf8(text); } catch(...) { return {}; }
    auto rows = otr::csv::rows(text);
    if(rows.empty()) return {};
    std::map<std::string, size_t> col;
    for(size_t c = 0; c < rows[0].size(); c++) col[rows[0][c]] = c;
    auto it = col.find("Ticker");
    std::vector<std::string> out;
    for(size_t r = 1; r < rows.size(); r++) {
        if(it == col.end()) continue;
        std::string t = it->second < rows[r].size() ? rows[r][it->second] : "";
        if(t.empty()) continue;
        out.push_back(py_upper(otr::strip(t)));
    }
    if(top >= 0 && out.size() > (size_t)top) out.resize(size_t(top));
    return out;
}

// runners.halted_today: today's halt items, read on from where the last pass stopped
struct Halts { std::mutex mu; std::string path; unsigned long long ino = 0; long long size = 0; std::set<std::string> symbols; };
inline Halts &halts_state() { static Halts h; return h; }
inline std::set<std::string> halted_today(const std::string &data, const Et &now_et) {
    std::string path = join(join(store_root(data), ymd(now_et.y, now_et.m, now_et.d)), "news.jsonl");
    Halts &st = halts_state();
    std::lock_guard<std::mutex> g(st.mu);
    struct stat info;
    if(::stat(path.c_str(), &info) != 0) return st.path == path ? st.symbols : std::set<std::string>();
    if(st.path != path || st.ino != (unsigned long long)info.st_ino || info.st_size < st.size) {
        st.path = path; st.ino = info.st_ino; st.size = 0; st.symbols.clear();
    }
    if(info.st_size > st.size) {
        std::ifstream in(path, std::ios::binary);
        if(in) {
            in.seekg(st.size);
            std::string line;
            for(;;) {
                line.clear();
                int ch;
                bool nl = false;
                while((ch = in.get()) != EOF) { line += char(ch); if(ch == '\n') { nl = true; break; } }
                if(line.empty() || !nl) break;
                st.size += (long long)line.size();
                if(line.find("halt") == std::string::npos) continue;
                J item;
                try { item = loads(line); } catch(...) { continue; }
                if(item.is_object() && get(item, "kind") == J("halt"))
                    for(auto &s : or_list(get(item, "symbols"))) st.symbols.insert(repr(s));
            }
        }
    }
    return st.symbols;
}

// runners.yahoo_bars through the yfinance child: {symbol: bars}
inline std::map<std::string, Bars> yahoo_bars(const std::vector<std::string> &symbols) {
    std::map<std::string, Bars> out;
    if(symbols.empty()) return out;
    std::vector<std::string> a = {"news_runner_bars"};
    for(auto &s : symbols) a.push_back(s);
    J doc;
    try { doc = otr::yahoo_child::run(a, 120); }
    catch(const otr::yahoo_child::ChildError &e) { throw PyErr(e.type, e.what()); }
    const J &b = get(doc, "bars");
    if(b.is_object())
        for(auto it = b.begin(); it != b.end(); ++it) {
            Bars v;
            for(auto &r : it.value()) {
                auto n = [&](size_t i) { return r[i].is_null() ? std::nan("") : fnum(r[i]); };
                v.push_back({from_ts(fnum(r[0])), n(1), n(2), n(3), n(4), n(5)});
            }
            out[it.key()] = v;
        }
    return out;
}

// runners.detect: one pass; writes news/hot/runners.json and returns it
inline J detect(const std::string &data, Facts &facts, const J &settings, const BarsFn &bars_fn, std::optional<Tus> now_ = std::nullopt) {
    J s = defaults();
    if(settings.is_object()) for(auto it = settings.begin(); it != settings.end(); ++it) s[it.key()] = it.value();
    Tus now = now_ ? *now_ : now_us();
    Et now_et = et(now);
    double t0 = time_time();
    std::vector<J> hl = read_hot(data, fnum(s["hot_hours"]) * 60, nullptr, false, now);
    std::vector<std::string> hot_order;
    std::map<std::string, J> hot;
    for(auto it = hl.rbegin(); it != hl.rend(); ++it) {
        if(!in(rating_now(*it), {"explode", "up_lot"})) continue;
        std::string sym = repr(it->at("symbol"));
        if(!hot.count(sym)) hot_order.push_back(sym);
        hot[sym] = *it;
    }
    std::set<std::string> halts = halted_today(data, now_et);
    std::vector<std::string> all = hot_order;
    for(auto &h : halts) all.push_back(h);
    for(auto &m : movers(data, session_phase(now_et), int(fnum(s["movers_top"])))) all.push_back(m);
    std::vector<std::string> cands;
    std::set<std::string> seen;
    for(auto &c : all) if(seen.insert(c).second) cands.push_back(c);
    size_t mc = size_t(fnum(s["max_candidates"]));
    if(cands.size() > mc) cands.resize(mc);
    std::map<std::string, Bars> bars;
    std::string error;
    try { bars = bars_fn(cands); }
    catch(const PyErr &e) { error = head(e.type + ": " + e.what(), 200); bars.clear(); }
    catch(const std::exception &e) { error = head(std::string("Exception: ") + e.what(), 200); bars.clear(); }
    std::vector<J> runners;
    long looked = 0;
    for(auto &sym : cands) {
        auto bi = bars.find(sym);
        auto hi = hot.find(sym);
        auto read = score(bi == bars.end() ? nullptr : &bi->second, now_et, facts.get(sym), hi == hot.end() ? nullptr : &hi->second,
                          halts.count(sym) > 0, s);
        if(!read) continue;
        looked += 1;
        (*read)["Ticker"] = sym;
        if(hi != hot.end()) {
            const J &e = hi->second;
            (*read)["News_Hot_Rating"] = rating_now(e);
            (*read)["News_Hot_Title"] = jget(e, "title", "");
            (*read)["News_Hot_Time"] = jget(e, "published", "");
        }
        bool is_runner = (*read)["runner"].get<bool>();
        read->erase("runner");
        if(is_runner) runners.push_back(*read);
    }
    std::stable_sort(runners.begin(), runners.end(), [](const J &a, const J &b) {
        int sa = a["Runner_Score"].get<int>(), sb = b["Runner_Score"].get<int>();
        if(sa != sb) return sa > sb;
        return fnum(a["Gain_Pct"]) > fnum(b["Gain_Pct"]);
    });
    J doc = J::object();
    doc["time"] = to_ts(now);
    doc["at"] = iso(now);
    doc["phase"] = session_phase(now_et);
    doc["candidates"] = (long)cands.size();
    doc["with_bars"] = looked;
    doc["runners"] = J(runners);
    doc["seconds"] = reg::py_round(time_time() - t0, 2);
    doc["error"] = error;
    makedirs(hot_dir(data));
    std::string path = join(hot_dir(data), "runners.json");
    write_replace(path, dump_indent1(doc), path + ".tmp");
    for(auto &r : runners)
        log_info("RUNNER " + repr(r["Ticker"]) + " " + fmt("%+.1f", fnum(r["Gain_Pct"])) + "% score " + std::to_string(r["Runner_Score"].get<int>()) +
                 ": " + repr(r["Runner_Reasons"]));
    return doc;
}

}  // namespace runners

// ------------------------------------------------------------------ watch.py
namespace watch {

inline std::string ok(const std::string &raw) {
    std::string s = py_upper(otr::strip(raw));
    static const std::regex SYM(R"(^[A-Z][A-Z0-9.\-]{0,9}$)");
    return !s.empty() && std::regex_match(s, SYM) && s[0] != '^' ? s : std::string();
}

inline std::vector<std::string> csv_tickers(const std::string &path, size_t limit = 0) {
    std::string text;
    if(!otr::csv::read_text(path, text)) return {};
    try { otr::pyjson::decode_utf8(text); } catch(...) { return {}; }
    auto rows = otr::csv::rows(text);
    std::vector<std::string> out;
    if(rows.empty()) return out;
    std::map<std::string, size_t> col;
    for(size_t c = 0; c < rows[0].size(); c++) col[rows[0][c]] = c;
    auto cell = [&](size_t r, const char *name) -> std::string {
        auto it = col.find(name);
        if(it == col.end() || it->second >= rows[r].size()) return "";
        return rows[r][it->second];
    };
    for(size_t r = 1; r < rows.size(); r++) {
        std::string t = cell(r, "Ticker");
        if(t.empty()) t = cell(r, "Symbol");
        std::string s = ok(t);
        if(!s.empty()) out.push_back(s);
    }
    if(limit && out.size() > limit) out.resize(limit);
    return out;
}

// the names a glob '*' gives in one folder (directory order, no hidden names)
inline std::vector<std::string> glob_dir(const std::string &dir) {
    std::vector<std::string> out;
    DIR *d = opendir(dir.c_str());
    if(!d) return out;
    while(struct dirent *e = readdir(d)) {
        std::string n = e->d_name;
        if(n.empty() || n[0] == '.') continue;
        out.push_back(n);
    }
    closedir(d);
    return out;
}

inline std::vector<std::string> ledger_tickers(const std::string &data, const std::string &day) {
    std::vector<std::string> out;
    std::string trading = join(data, "trading");
    for(auto &api : glob_dir(trading))
        for(auto &mode : glob_dir(join(trading, api))) {
            std::string path = join(join(join(trading, api), mode), day + ".jsonl");
            std::ifstream in(path);
            if(!in) continue;
            std::string line;
            while(std::getline(in, line)) {
                if(line.find("\"ticker\"") == std::string::npos) continue;
                J j;
                try { j = loads(line); } catch(...) { continue; }
                std::string s = ok(j.is_object() && j.contains("ticker") && !j["ticker"].is_null() ? repr(j["ticker"]) : "");
                if(!s.empty() && std::find(out.begin(), out.end(), s) == out.end()) out.push_back(s);
            }
        }
    return out;
}

inline std::vector<std::string> watchlist_tickers(const std::string &path) {
    std::vector<std::string> out;
    std::ifstream in(path);
    if(!in) return out;
    std::string line;
    static const std::regex SPLIT(R"([\s,]+)");
    while(std::getline(in, line)) {
        line = otr::strip(line.substr(0, line.find('#')));
        std::sregex_token_iterator it(line.begin(), line.end(), SPLIT, -1), end;
        for(; it != end; ++it) {
            std::string s = ok(*it);
            if(!s.empty() && std::find(out.begin(), out.end(), s) == out.end()) out.push_back(s);
        }
    }
    return out;
}

inline std::vector<std::string> hold_tickers(const std::string &data) {
    std::vector<std::string> out;
    for(const char *key : {"tam", "fam"}) {
        std::string reports = join(data, std::string("screeners/") + key + "/reports");
        J doc;
        if(try_load(join(reports, std::string(key) + "_summary.json"), doc) && doc.is_object())
            for(auto &t : or_list(get(doc, "top10"))) out.push_back(ok(t.is_string() ? t.get<std::string>() : repr(t)));
        if(try_load(join(reports, std::string(key) + "_plans.json"), doc) && doc.is_object()) {
            J act = get(doc, "active");
            if(truthy(act) && act.is_object()) for(auto it = act.begin(); it != act.end(); ++it) out.push_back(ok(it.key()));
            else if(truthy(act) && act.is_array()) for(auto &t : act) out.push_back(ok(repr(t)));
        }
    }
    std::vector<std::string> wl;
    std::string profiles = join(data, "profiles");
    for(auto &p : glob_dir(profiles))
        for(auto &f : glob_dir(join(join(profiles, p), "watchlists")))
            if(f.size() > 4 && f.compare(f.size() - 4, 4, ".txt") == 0) wl.push_back(join(join(join(profiles, p), "watchlists"), f));
    std::sort(wl.begin(), wl.end());
    for(auto &path : wl) for(auto &s : watchlist_tickers(path)) out.push_back(s);
    std::vector<std::string> res;
    std::set<std::string> seen;
    for(auto &s : out) if(seen.insert(s).second && !s.empty()) res.push_back(s);
    return res;
}

const char *const SESSION_LISTS[] = {"sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv", "sip_daytrade_top10_post.csv",
                                     "sip_daytrade_top10.csv", "sip_top10.csv"};
const char *const MOVERS[] = {"sip_movers_pre.csv", "sip_movers_regular.csv", "sip_movers_post.csv"};

// watch.build: {symbol: {'tier': n, 'sources': [...]}}; named = {symbol: when a feed named it}; hot = hot symbols
inline J build(const std::string &data, const std::string &day, const J &named, const std::vector<std::string> &hot) {
    std::string sip = join(data, "screeners/sip/reports");
    std::vector<std::tuple<int, std::string, std::vector<std::string>>> groups;
    groups.emplace_back(0, "trader", ledger_tickers(data, day));
    std::vector<std::string> h;
    for(auto &s : hot) { std::string x = ok(s); if(!x.empty()) h.push_back(x); }
    groups.emplace_back(0, "news hot list", h);
    std::vector<std::string> l1, l2;
    for(auto *f : SESSION_LISTS) for(auto &s : csv_tickers(join(sip, f))) l1.push_back(s);
    groups.emplace_back(1, "SIP lists", l1);
    for(auto *f : MOVERS) for(auto &s : csv_tickers(join(sip, f), 25)) l2.push_back(s);
    groups.emplace_back(2, "SIP movers", l2);
    groups.emplace_back(3, "TAM/FAM", hold_tickers(data));
    groups.emplace_back(4, "SIP candidates", csv_tickers(join(sip, "sip_candidates.csv")));
    std::vector<std::string> nm;
    if(named.is_object()) for(auto it = named.begin(); it != named.end(); ++it) nm.push_back(it.key());
    groups.emplace_back(5, "named by feeds", nm);
    J out = J::object();
    for(auto &g : groups)
        for(auto &s : std::get<2>(g)) {
            if(!out.contains(s)) { out[s] = J::object(); out[s]["tier"] = std::get<0>(g); out[s]["sources"] = J::array(); }
            J &rec = out[s];
            rec["tier"] = std::min(rec["tier"].get<int>(), std::get<0>(g));
            bool have = false;
            for(auto &x : rec["sources"]) if(x == J(std::get<1>(g))) have = true;
            if(!have) rec["sources"].push_back(std::get<1>(g));
        }
    return out;
}

}  // namespace watch
}  // namespace nh

#endif
