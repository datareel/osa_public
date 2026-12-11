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

// pm_trigger.h: the 1-minute price/volume trigger, the after-hours watch, the overnight (Blue Ocean) scan and the
// 04:00 gap plan (12/08/2026 premarket runner study, fixes 2 and 4; personal 12/08: "get all these fixes done tonight").
//
// Why: the 5 minute fast-gainers scan sees a runner only after $250K has traded and it is up 10 %; by then a median
// 31 % of a premarket run is gone (51 % for runs that started after hours). The first minutes of a run are a 5-20 %
// move on $1K-$30K of trades. This scan reads every listed stock's Alpaca SIP snapshot once a minute, and for the ones
// up on the day their 1 minute bars, and fires when a stock is
//   up pm_min_move (5 %) over the last pm_lookback_min (10) minutes, up pm_min_day_move (5 %) on the day,
//   on pm_volume_x (3x) its own volume pace earlier in the session, with pm_min_dollars ($25K) traded in the lookback.
// A fire: a bus event (kind spike, source pm_trigger), a hot pick for the day (the SIP run analyzes the stock even
// when the screener's floors miss it), a trader wake naming the ticker and a SIP run ask (the wake gap holds it).
// Limits: once per symbol, again only 15 % higher and 10 minutes later, at most 3 a symbol a day; per pass the best
// pm_max_fires_per_pass (5, by dollars in the lookback) become picks and share one trader wake; at most
// pm_max_wakes_per_hour (12) wakes and pm_max_picks_per_hour (30) picks. ETFs / ETNs / leveraged funds are
// skipped (pm_skip_funds). Every fire goes on the bus and every mover on the news watch's tier 0.
//
// Windows (ET): 04:00-09:30 pre, 16:00-20:00 post (pm_windows). The post passes are the after-hours watch: a stock
// moving after the close is kept in news/hot/ah_watch/<day>.json with its move, dollars and time (no pick, no wake;
// OSA does not trade after hours). Between 20:00 and 04:00 the overnight scan (pm_boats) reads the Blue Ocean ATS
// snapshots (feed=boats, Algo Trader Plus) every pm_boats_sec (300) against the regular close and keeps the movers in
// news/hot/ah_watch/overnight_<evening>.json. Data only: no overnight trading.
//
// The gap plan (pm_gap_plan, at pm_gap_plan_at 04:01, once a day): every stock from the last after-hours watch, the
// overnight scan and the first premarket prints that moved at least pm_gap_min_move (10 %) on at least
// pm_gap_min_dollars ($25K), ranked by catalyst (its news since the close), float, dollar volume and move; the best
// pm_gap_plan_top (8) become hot picks with a bus event (kind gap_plan), a trader wake and a SIP run ask.
// news/hot/gap_plan/<day>.json keeps the plan with every score.
//
// Every pass rewrites news/hot/movers_1m.json (movers.h) and appends its fires to news/hot/pm_triggers.jsonl.

#ifndef OSA_NEWS_HOT_PM_TRIGGER_H
#define OSA_NEWS_HOT_PM_TRIGGER_H

#include <curl/curl.h>
#include <dirent.h>

#include <algorithm>
#include <functional>
#include <future>
#include <cmath>
#include <map>
#include <regex>
#include <set>
#include <string>
#include <vector>

#include "../osa_fetch/alpaca_gainers.h"
#include "hot.h"
#include "movers.h"
#include "nh_py.h"

namespace nh {
namespace pmt {

using NJ = nlohmann::json;

inline J defaults() {
    return loads(R"({"pm_trigger": true, "pm_trigger_sec": 60, "pm_windows": "04:00-09:30,16:00-20:00",
      "pm_min_move": 0.05, "pm_min_day_move": 0.05, "pm_lookback_min": 10, "pm_volume_x": 3.0, "pm_min_dollars": 25000,
      "pm_min_price": 0.10, "pm_max_quote_age_min": 15, "pm_candidates_max": 400, "pm_refire_pct": 0.15,
      "pm_refire_min": 10, "pm_max_per_symbol": 3, "pm_max_wakes_per_hour": 12, "pm_max_picks_per_hour": 30, "pm_max_fires_per_pass": 5, "pm_skip_funds": true,
      "pm_pick": true, "pm_wake": true, "pm_moving_min_day": 0.10, "pm_moving_min_dollars": 50000,
      "pm_boats": true, "pm_boats_sec": 300, "pm_boats_min_dollars": 25000,
      "pm_gap_plan": true, "pm_gap_plan_at": "04:01", "pm_gap_plan_top": 8, "pm_gap_min_move": 0.10,
      "pm_gap_min_dollars": 25000})");
}

struct Bar { int64_t t; double c, v, vw; };

// the trigger's read of one stock: bars = the session's 1 minute bars (oldest first), last = the newest trade,
// ref = the reference close (the previous close before the open, the day's close after it)
struct Eval {
    bool trigger = false, moving = false;
    double day = 0, recent = 0, ratio = 0, recent_dollars = 0, dollars = 0, high = 0;
};
inline double num(const J &c, const char *k, double d) { return c.contains(k) && c[k].is_number() ? c[k].get<double>() : d; }

inline Eval evaluate(const std::vector<Bar> &bars, double last, double ref, int64_t session_start, int64_t now, const J &cfg) {
    Eval e;
    if(ref <= 0 || last <= 0) return e;
    double lookback = num(cfg, "pm_lookback_min", 10) * 60;
    int64_t wstart = now - (int64_t)lookback;
    double ref_recent = 0, prior_v = 0, recent_v = 0;
    for(auto &b : bars) {
        if(b.t < session_start) continue;
        double px = b.vw > 0 ? b.vw : b.c;
        e.dollars += b.v * px;
        e.high = std::max(e.high, b.c);
        if(b.t < wstart) { ref_recent = b.c; prior_v += b.v; }
        else { recent_v += b.v; e.recent_dollars += b.v * px; }
    }
    e.high = std::max(e.high, last);
    if(ref_recent <= 0) ref_recent = ref;          // no print before the lookback: the move is the gap itself
    e.day = last / ref - 1;
    e.recent = last / ref_recent - 1;
    double prior_min = double(wstart - session_start) / 60.0;
    if(prior_min < 5) e.ratio = 99;                 // the session just opened: every print is new volume
    else e.ratio = recent_v / std::max(prior_v / prior_min * (lookback / 60.0), 1.0);
    e.trigger = last >= num(cfg, "pm_min_price", 0.10) && e.day >= num(cfg, "pm_min_day_move", 0.05) &&
                e.recent >= num(cfg, "pm_min_move", 0.05) && e.ratio >= num(cfg, "pm_volume_x", 3.0) &&
                e.recent_dollars >= num(cfg, "pm_min_dollars", 25000);
    e.moving = e.day >= num(cfg, "pm_moving_min_day", 0.10) && e.dollars >= num(cfg, "pm_moving_min_dollars", 50000);
    return e;
}

// ET minute of the day of a "HH:MM"
inline int hm_min(const std::string &s) {
    size_t c = s.find(':');
    if(c == std::string::npos) return -1;
    try { return std::stoi(s.substr(0, c)) * 60 + std::stoi(s.substr(c + 1)); } catch(...) { return -1; }
}
// the window "pre" / "post" / "regular" the minute is in (pm_windows), else ""
inline std::string window_of(const std::string &windows, int minute) {
    size_t p = 0;
    while(p < windows.size()) {
        size_t q = windows.find(',', p);
        if(q == std::string::npos) q = windows.size();
        std::string w = windows.substr(p, q - p);
        size_t d = w.find('-');
        if(d != std::string::npos) {
            auto strip = [](std::string x) { while(!x.empty() && std::isspace((unsigned char)x.front())) x.erase(0, 1); while(!x.empty() && std::isspace((unsigned char)x.back())) x.pop_back(); return x; };
            int a = hm_min(strip(w.substr(0, d))), b = hm_min(strip(w.substr(d + 1)));
            if(a >= 0 && b > a && a <= minute && minute < b) return a < 9 * 60 + 30 ? "pre" : a >= 16 * 60 ? "post" : "regular";
        }
        p = q + 1;
    }
    return "";
}

// ---- HTTP: its own curl handle per call (osafetch::http_get serializes on one handle the instant checks share)
inline size_t wcb(char *p, size_t s, size_t n, void *ud) { ((std::string *)ud)->append(p, s * n); return s * n; }
inline std::string get_body(const std::string &url, const std::vector<std::string> &headers, long timeout_sec) {
    CURL *c = curl_easy_init();
    if(!c) throw std::runtime_error("curl init failed");
    std::string body;
    struct curl_slist *h = nullptr;
    for(auto &x : headers) h = curl_slist_append(h, x.c_str());
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, wcb);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &body);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, timeout_sec);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "");
    CURLcode rc = curl_easy_perform(c);
    long status = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
    curl_slist_free_all(h);
    curl_easy_cleanup(c);
    if(rc != CURLE_OK) throw std::runtime_error(std::string("HTTP: ") + curl_easy_strerror(rc));
    if(status != 200) throw std::runtime_error("HTTP " + std::to_string(status) + ": " + body.substr(0, 160));
    return body;
}

inline double jn(const NJ &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_number() ? o[k].get<double>() : 0; }
inline std::string js(const NJ &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }

inline std::string fmt_k(double d) { char b[32]; std::snprintf(b, sizeof b, d >= 1e6 ? "$%.1fM" : "$%.0fK", d >= 1e6 ? d / 1e6 : d / 1e3); return b; }
inline std::string fmt_pct(double x) { char b[32]; std::snprintf(b, sizeof b, "%+.0f%%", x * 100); return b; }

class Scanner {
 public:
    explicit Scanner(std::string data) : data_(std::move(data)) {}

    // one pass: "minute" (the trigger, pre / post / regular windows) or "boats" (overnight); the answer:
    // {"kind", "phase", "at", "scanned", "candidates", "movers": {...}, "triggers": [...], "gap_plan": {...}?, "error"}
    J pass(double now_s, const J &cfg, const std::string &kind) {
        J out = J::object();
        out["kind"] = kind;
        out["at"] = now_s;
        out["triggers"] = J::array();
        out["movers"] = J::object();
        int64_t now = (int64_t)now_s;
        std::string k = osafetch::secret("APCA_API_KEY_ID"), s = osafetch::secret("APCA_API_SECRET_KEY");
        if(k.empty() || s.empty()) { out["error"] = "no Alpaca keys in the environment"; return out; }
        try {
            if(kind == "boats") boats_pass(out, now, cfg, k, s);
            else minute_pass(out, now, cfg, k, s);
        } catch(const std::exception &e) {
            out["error"] = osafetch::redact(e.what(), {k, s}).substr(0, 300);
        }
        return out;
    }

    // test hook: the fire rule alone (dedupe across passes)
    bool may_fire(const std::string &sym, double last, int64_t now, const J &cfg) {
        auto it = fired_.find(sym);
        if(it == fired_.end()) return true;
        const Fired &f = it->second;
        return f.n < (int)num(cfg, "pm_max_per_symbol", 3) && last >= f.price * (1 + num(cfg, "pm_refire_pct", 0.15)) &&
               now - f.t >= (int64_t)(num(cfg, "pm_refire_min", 10) * 60);
    }
    void note_fired(const std::string &sym, double last, int64_t now) {
        Fired &f = fired_[sym];
        f.n += 1;
        f.price = last;
        f.t = now;
    }

 private:
    struct Fired { int n = 0; double price = 0; int64_t t = 0; };
    std::string data_;
    std::map<std::string, std::vector<Bar>> bars_;
    std::string bars_key_, fired_day_;
    std::map<std::string, Fired> fired_;
    std::vector<osafetch::Asset> assets_;
    int64_t assets_at_ = 0;

    std::string watch_dir() const { return join(hot_dir(data_), "ah_watch"); }

    const std::vector<osafetch::Asset> &assets(const std::string &k, const std::string &s, int64_t now) {
        if(assets_.empty() || now - assets_at_ > 6 * 3600) {
            std::string cache = join(data_, "var/osa_sip/cache/alpaca_assets.json");
            if(!fs::exists(cache)) cache = join(data_, "proc/osa_sip/cache/alpaca_assets.json");
            assets_ = osafetch::assets(cache, k, s);
            assets_at_ = now;
        }
        return assets_;
    }

    NJ snapshots(const std::string &feed, const std::string &k, const std::string &s, int64_t now, size_t &scanned) {
        const auto &as = assets(k, s, now);
        NJ snaps = NJ::object();
        auto hdr = osafetch::alpaca_headers(k, s);
        // the ~12 requests at once (each takes up to ~5 s on the server; one after another the pass took over a minute)
        std::vector<std::future<std::string>> parts;
        for(size_t i = 0; i < as.size(); i += 1000) {
            std::string list;
            for(size_t j = i; j < std::min(as.size(), i + 1000); j++) list += (j > i ? "," : "") + as[j].symbol;
            std::string url = std::string(osafetch::SNAPSHOTS_URL) + "?" + osafetch::query({{"symbols", list}, {"feed", feed}});
            parts.push_back(std::async(std::launch::async, [url, hdr]() { return get_body(url, hdr, 30); }));
        }
        for(auto &p : parts) {
            NJ doc = NJ::parse(p.get());
            if(doc.is_object()) for(auto it = doc.begin(); it != doc.end(); ++it) if(it->is_object()) snaps[it.key()] = std::move(*it);
        }
        scanned = snaps.size();
        return snaps;
    }

    // the session's 1 minute bars of these symbols: the cached ones from their newest bar on, the new ones from start
    void fetch_bars(const std::vector<std::string> &syms, int64_t start, const std::string &k, const std::string &s) {
        std::vector<std::string> fresh, known;
        int64_t from_known = INT64_MAX;
        for(auto &x : syms) {
            auto it = bars_.find(x);
            if(it == bars_.end() || it->second.empty()) fresh.push_back(x);
            else { known.push_back(x); from_known = std::min(from_known, it->second.back().t); }
        }
        auto hdr = osafetch::alpaca_headers(k, s);
        auto get = [&](const std::vector<std::string> &list, int64_t from) {
            for(size_t i = 0; i < list.size(); i += osafetch::CHUNK) {
                std::string sl;
                for(size_t j = i; j < std::min(list.size(), i + (size_t)osafetch::CHUNK); j++) sl += (j > i ? "," : "") + list[j];
                std::string token;
                std::map<std::string, std::vector<Bar>> got;
                for(int page = 0; page < 50; page++) {
                    std::vector<std::pair<std::string, std::string>> q = {{"symbols", sl}, {"timeframe", "1Min"}, {"start", osafetch::iso_utc(from)},
                        {"limit", "10000"}, {"feed", "sip"}, {"adjustment", "raw"}, {"sort", "asc"}};
                    if(!token.empty()) q.push_back({"page_token", token});
                    NJ doc = NJ::parse(get_body(std::string(osafetch::BARS_URL) + "?" + osafetch::query(q), hdr, 30));
                    if(doc.contains("bars") && doc["bars"].is_object())
                        for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it)
                            if(it->is_array())
                                for(auto &b : *it) got[it.key()].push_back({osafetch::parse_ts(js(b, "t")), jn(b, "c"), jn(b, "v"), jn(b, "vw")});
                    token = js(doc, "next_page_token");
                    if(token.empty()) break;
                }
                for(auto &kv : got) {
                    auto &v = bars_[kv.first];
                    int64_t first = kv.second.front().t;
                    while(!v.empty() && v.back().t >= first) v.pop_back();     // the open minute's bar is replaced
                    for(auto &b : kv.second) v.push_back(b);
                }
            }
        };
        if(!fresh.empty()) get(fresh, start);
        if(!known.empty()) get(known, from_known);
    }

    void minute_pass(J &out, int64_t now, const J &cfg, const std::string &k, const std::string &s) {
        Et e = et(now * 1000000LL);
        int minute = e.H * 60 + e.M;
        std::string phase = window_of(cfg.contains("pm_windows") && cfg["pm_windows"].is_string() ? cfg["pm_windows"].get<std::string>() : "", minute);
        out["phase"] = phase;
        if(phase.empty()) return;
        std::string today = ymd(e.y, e.m, e.d);
        int sh = phase == "pre" ? 4 * 60 : phase == "regular" ? 9 * 60 + 30 : 16 * 60;
        int64_t session_start = et_to_utc(e.dn, sh / 60, sh % 60, 0) / 1000000LL;
        if(bars_key_ != today + phase) { bars_.clear(); bars_key_ = today + phase; }
        if(fired_day_ != today) { fired_.clear(); fired_day_ = today; }
        size_t scanned = 0;
        NJ snaps = snapshots("sip", k, s, now, scanned);
        out["scanned"] = (long)scanned;
        double min_price = num(cfg, "pm_min_price", 0.10), min_day = num(cfg, "pm_min_day_move", 0.05);
        double max_age = num(cfg, "pm_max_quote_age_min", 15) * 60;
        struct C { std::string sym; double last, ref, day; };
        std::vector<C> cands;
        std::map<std::string, double> closes;      // the regular close (post) for the overnight scan
        for(auto it = snaps.begin(); it != snaps.end(); ++it) {
            const NJ &sn = *it;
            const NJ &tr = sn.contains("latestTrade") ? sn["latestTrade"] : NJ();
            const NJ &daily = sn.contains("dailyBar") ? sn["dailyBar"] : NJ();
            const NJ &prev = sn.contains("prevDailyBar") ? sn["prevDailyBar"] : NJ();
            bool daily_today = js(daily, "t").substr(0, 10) == today;
            if(phase == "post" && daily_today && jn(daily, "c") > 0) closes[it.key()] = jn(daily, "c");
            double last = jn(tr, "p");
            int64_t tt = osafetch::parse_ts(js(tr, "t"));
            if(last < min_price || !tt || now - tt > max_age) continue;
            double ref = phase == "post" ? (daily_today ? jn(daily, "c") : 0) : (daily_today ? jn(prev, "c") : jn(daily, "c"));
            if(ref <= 0) continue;
            double day = last / ref - 1;
            if(day < min_day) continue;
            cands.push_back({it.key(), last, ref, day});
        }
        if(truthy(get(cfg, "pm_skip_funds"))) {
            // ETFs, ETNs and leveraged daily funds move with their index, not on a catalyst
            static const std::regex fund("\\b(ETF|ETN|ETFs|Fund|ProShares|Direxion|2X|3X|Daily|Leveraged|Inverse)\\b", std::regex::icase);
            std::map<std::string, const osafetch::Asset *> by;
            for(auto &a : assets(k, s, now)) by[a.symbol] = &a;
            cands.erase(std::remove_if(cands.begin(), cands.end(), [&](const C &c) {
                auto it = by.find(c.sym);
                return it != by.end() && std::regex_search(it->second->name, fund);
            }), cands.end());
        }
        std::sort(cands.begin(), cands.end(), [](const C &a, const C &b) { return a.day > b.day; });
        size_t cap = (size_t)num(cfg, "pm_candidates_max", 400);
        if(cands.size() > cap) cands.resize(cap);
        out["candidates"] = (long)cands.size();
        std::vector<std::string> syms;
        for(auto &c : cands) syms.push_back(c.sym);
        if(!syms.empty()) fetch_bars(syms, session_start, k, s);
        J movers = J::object();
        J fires = J::array();
        for(auto &c : cands) {
            Eval ev = evaluate(bars_[c.sym], c.last, c.ref, session_start, now, cfg);
            bool fire = ev.trigger && may_fire(c.sym, c.last, now, cfg);
            if(!(ev.moving || ev.trigger)) continue;
            J r = J::object();
            r["day"] = std::round(ev.day * 10000) / 10000;
            r["last"] = c.last;
            r["ref"] = c.ref;
            r["dollars"] = std::round(ev.dollars);
            r["recent"] = std::round(ev.recent * 10000) / 10000;
            r["ratio"] = std::round(ev.ratio * 100) / 100;
            r["recent_dollars"] = std::round(ev.recent_dollars);
            r["high"] = ev.high;
            r["trigger"] = fire;
            movers[c.sym] = r;
            if(fire) {
                note_fired(c.sym, c.last, now);
                J f = r;
                f["symbol"] = c.sym;
                f["phase"] = phase;
                f["time"] = iso(now * 1000000LL);
                f["n"] = fired_[c.sym].n;
                fires.push_back(f);
            }
        }
        out["movers"] = movers;
        out["triggers"] = fires;
        J doc = J::object();
        doc["updated"] = (double)now;
        doc["phase"] = phase;
        doc["movers"] = movers;
        makedirs(hot_dir(data_));
        write_replace(movers::path(data_), dumps(doc));
        for(auto &f : fires) append_line(join(hot_dir(data_), "pm_triggers.jsonl"), dumps(f));
        if(phase == "post") ah_watch(today, movers, closes, now);
        if(phase == "pre" && truthy(get(cfg, "pm_gap_plan")) && minute >= hm_min(sor(cfg, "pm_gap_plan_at")) &&
           !fs::exists(join(join(hot_dir(data_), "gap_plan"), today + ".json"))) {
            out["gap_plan"] = gap_plan(today, now, cfg, snaps);
        }
    }

    // ---- the after-hours watch (post passes)
    void ah_watch(const std::string &day, const J &movers, const std::map<std::string, double> &closes, int64_t now) {
        makedirs(watch_dir());
        std::string p = join(watch_dir(), day + ".json");
        J doc;
        if(!try_load(p, doc) || !doc.is_object()) { doc = J::object(); doc["day"] = day; doc["symbols"] = J::object(); }
        for(auto it = movers.begin(); it != movers.end(); ++it) {
            const J &m = it.value();
            J &r = doc["symbols"][it.key()];
            if(!r.is_object()) { r = J::object(); r["first"] = iso(now * 1000000LL); r["first_day"] = m["day"]; }
            r["close"] = m["ref"];
            r["last"] = m["last"];
            r["day"] = m["day"];
            r["max_day"] = std::max(fnum(jget(r, "max_day", J(0.0))), fnum(m["day"]));
            r["dollars"] = m["dollars"];
            r["seen"] = iso(now * 1000000LL);
        }
        doc["updated"] = (double)now;
        write_replace(p, dumps(doc));
        Et e = et(now * 1000000LL);
        std::string cp = join(watch_dir(), "closes_" + day + ".json");
        if(!closes.empty() && (!fs::exists(cp) || e.M % 10 == 0 || e.H * 60 + e.M >= 19 * 60 + 55)) {
            J c = J::object();
            for(auto &kv : closes) c[kv.first] = kv.second;
            write_replace(cp, dumps(c));
        }
    }

    // the newest file in ah_watch matching prefix + "YYYY-MM-DD.json" with the date before (or at) `day`
    std::string newest(const std::string &prefix, const std::string &day, bool or_equal) const {
        std::string best;
        DIR *d = ::opendir(watch_dir().c_str());
        if(!d) return "";
        while(auto *de = ::readdir(d)) {
            std::string n = de->d_name;
            if(n.size() != prefix.size() + 15 || n.rfind(prefix, 0) != 0 || n.substr(n.size() - 5) != ".json") continue;
            std::string dd = n.substr(prefix.size(), 10);
            if(dd.size() != 10 || dd[4] != '-' || !std::isdigit((unsigned char)dd[0])) continue;
            if((or_equal ? dd <= day : dd < day) && dd > best) best = dd;
        }
        ::closedir(d);
        return best.empty() ? "" : join(watch_dir(), prefix + best + ".json");
    }

    // ---- the overnight scan (Blue Ocean ATS, feed=boats)
    void boats_pass(J &out, int64_t now, const J &cfg, const std::string &k, const std::string &s) {
        Et e = et(now * 1000000LL);
        long long evening = e.H >= 16 ? e.dn : e.dn - 1;
        std::string eday = day_str(evening);
        out["phase"] = "overnight";
        std::string cp = newest("closes_", eday, true);
        if(cp.empty()) { out["error"] = "no regular closes saved yet (the after-hours passes write them)"; return; }
        J closes;
        if(!try_load(cp, closes) || !closes.is_object()) { out["error"] = "closes file unreadable: " + cp; return; }
        size_t scanned = 0;
        NJ snaps = snapshots("boats", k, s, now, scanned);
        out["scanned"] = (long)scanned;
        double min_move = num(cfg, "pm_gap_min_move", 0.10), min_dollars = num(cfg, "pm_boats_min_dollars", 25000);
        J movers = J::object();
        for(auto it = snaps.begin(); it != snaps.end(); ++it) {
            if(!closes.contains(it.key())) continue;
            const NJ &sn = *it;
            const NJ &tr = sn.contains("latestTrade") ? sn["latestTrade"] : NJ();
            const NJ &daily = sn.contains("dailyBar") ? sn["dailyBar"] : NJ();
            double last = jn(tr, "p");
            int64_t tt = osafetch::parse_ts(js(tr, "t"));
            if(last <= 0 || now - tt > 12 * 3600) continue;
            double ref = fnum(closes[it.key()]);
            double chg = ref > 0 ? last / ref - 1 : 0;
            double dollars = jn(daily, "v") * (jn(daily, "vw") > 0 ? jn(daily, "vw") : last);
            if(osafetch::parse_ts(js(daily, "t")) < now - 12 * 3600) dollars = 0;
            if(chg < min_move || dollars < min_dollars) continue;
            J r = J::object();
            r["close"] = ref;
            r["last"] = last;
            r["day"] = std::round(chg * 10000) / 10000;
            r["dollars"] = std::round(dollars);
            r["trade_time"] = js(tr, "t");
            movers[it.key()] = r;
        }
        out["movers"] = movers;
        makedirs(watch_dir());
        std::string p = join(watch_dir(), "overnight_" + eday + ".json");
        J doc;
        if(!try_load(p, doc) || !doc.is_object()) { doc = J::object(); doc["evening"] = eday; doc["symbols"] = J::object(); }
        for(auto it = movers.begin(); it != movers.end(); ++it) {
            J &r = doc["symbols"][it.key()];
            if(!r.is_object()) { r = J::object(); r["first"] = iso(now * 1000000LL); }
            r["close"] = it.value()["close"];
            r["last"] = it.value()["last"];
            r["day"] = it.value()["day"];
            r["max_day"] = std::max(fnum(jget(r, "max_day", J(0.0))), fnum(it.value()["day"]));
            r["dollars"] = it.value()["dollars"];
            r["seen"] = iso(now * 1000000LL);
        }
        doc["updated"] = (double)now;
        write_replace(p, dumps(doc));
    }

    // ---- the 04:00 gap plan
    J gap_plan(const std::string &today, int64_t now, const J &cfg, const NJ &snaps) {
        struct G { std::string sym; double ah = 0, on = 0, pre = 0, dollars = 0, last = 0; std::vector<std::string> from; };
        std::map<std::string, G> g;
        double min_move = num(cfg, "pm_gap_min_move", 0.10), min_dollars = num(cfg, "pm_gap_min_dollars", 25000);
        std::string ah_path = newest("", today, false), on_path = newest("overnight_", today, false);
        std::string since_day = ah_path.empty() ? today : fs::path(ah_path).stem().string();
        auto take = [&](const std::string &path, const char *what) {
            J doc;
            if(path.empty() || !try_load(path, doc) || !get(doc, "symbols").is_object()) return;
            for(auto it = doc["symbols"].begin(); it != doc["symbols"].end(); ++it) {
                double mv = fnum(jget(it.value(), "max_day", J(0.0))), d = fnum(jget(it.value(), "dollars", J(0.0)));
                if(mv < min_move || d < min_dollars) continue;
                G &x = g[it.key()];
                x.sym = it.key();
                (std::string(what) == "after hours" ? x.ah : x.on) = mv;
                x.dollars = std::max(x.dollars, d);
                x.from.push_back(what);
            }
        };
        take(ah_path, "after hours");
        take(on_path, "overnight");
        // the first premarket prints: up on the previous close (bars from 04:00 give the dollars)
        for(auto it = snaps.begin(); it != snaps.end(); ++it) {
            const NJ &sn = *it;
            const NJ &tr = sn.contains("latestTrade") ? sn["latestTrade"] : NJ();
            const NJ &daily = sn.contains("dailyBar") ? sn["dailyBar"] : NJ();
            const NJ &prev = sn.contains("prevDailyBar") ? sn["prevDailyBar"] : NJ();
            bool daily_today = js(daily, "t").substr(0, 10) == today;
            double ref = daily_today ? jn(prev, "c") : jn(daily, "c"), last = jn(tr, "p");
            int64_t tt = osafetch::parse_ts(js(tr, "t"));
            if(ref <= 0 || last <= 0 || now - tt > 900) continue;
            double chg = last / ref - 1;
            auto b = bars_.find(it.key());
            double dollars = 0;
            if(b != bars_.end()) for(auto &x : b->second) dollars += x.v * (x.vw > 0 ? x.vw : x.c);
            if(g.count(it.key())) { g[it.key()].pre = chg; g[it.key()].last = last; g[it.key()].dollars = std::max(g[it.key()].dollars, dollars); continue; }
            if(chg < min_move || dollars < min_dollars) continue;
            G &x = g[it.key()];
            x.sym = it.key();
            x.pre = chg;
            x.last = last;
            x.dollars = dollars;
            x.from.push_back("04:00 prints");
        }
        J rows = J::array();
        std::string since = since_day + "T20:00:00Z";       // 15:00 / 16:00 ET of the last session's day
        for(auto &kv : g) {
            G &x = kv.second;
            J r = J::object();
            r["symbol"] = x.sym;
            r["after_hours"] = std::round(x.ah * 1000) / 1000;
            r["overnight"] = std::round(x.on * 1000) / 1000;
            r["premarket"] = std::round(x.pre * 1000) / 1000;
            r["dollars"] = std::round(x.dollars);
            J from = J::array();
            for(auto &f : x.from) from.push_back(f);
            r["from"] = from;
            double cat = 0, flt_pts = 0;
            if(catalyst) {
                J c = catalyst(x.sym, since);
                cat = fnum(jget(c, "score", J(0.0)));
                r["catalyst"] = c;
            }
            double flt = float_of ? float_of(x.sym) : 0;
            r["float"] = flt > 0 ? J(flt) : J();
            if(flt > 0) flt_pts = flt < 10e6 ? 2 : flt < 20e6 ? 1.5 : flt < 50e6 ? 1 : 0;
            double liq = std::clamp(std::log10(std::max(x.dollars, 1.0) / 25000.0), 0.0, 3.0);
            // the move that is still live: today's prints when there are some, else the after-hours / overnight high
            double mv = x.pre > 0 ? x.pre : std::max(x.ah, x.on);
            double move_pts = std::min(std::max(mv, 0.0), 1.0) * 2;
            double score = cat + flt_pts + liq + move_pts;
            r["score"] = std::round(score * 100) / 100;
            r["points"] = J::object({{"catalyst", cat}, {"float", flt_pts}, {"dollars", std::round(liq * 100) / 100}, {"move", std::round(move_pts * 100) / 100}});
            rows.push_back(r);
        }
        std::vector<J> v(rows.begin(), rows.end());
        std::stable_sort(v.begin(), v.end(), [](const J &a, const J &b) { return fnum(a["score"]) > fnum(b["score"]); });
        J plan = J::object();
        plan["day"] = today;
        plan["made"] = iso(now * 1000000LL);
        plan["after_hours_file"] = ah_path;
        plan["overnight_file"] = on_path;
        J ranked = J::array();
        for(auto &x : v) ranked.push_back(x);
        plan["ranked"] = ranked;
        J top = J::array();
        for(size_t i = 0; i < v.size() && i < (size_t)num(cfg, "pm_gap_plan_top", 8); i++) top.push_back(v[i]);
        plan["top"] = top;
        makedirs(join(hot_dir(data_), "gap_plan"));
        write_replace(join(join(hot_dir(data_), "gap_plan"), today + ".json"), dumps(plan));
        return plan;
    }

 public:
    // the worker's readers for the gap plan: {"score", "title", "rating", "rule"} of a stock's news since an ISO time,
    // and its float (0 unknown)
    std::function<J(const std::string &, const std::string &)> catalyst;
    std::function<double(const std::string &)> float_of;
};

}  // namespace pmt
}  // namespace nh

#endif
