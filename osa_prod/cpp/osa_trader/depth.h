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

// depth.h: the Webull order book and tape reads behind the book narrative, NON-DISPLAY only (Webull's Level 2 terms
// allow no redistribution, display or storage of the data). The C++ production version of osa_public's
// python/osa_sip/osa_sip/broker/depth.py (DepthCollector.book_narrative / sample / due_held, narrative,
// unknown_narrative, track_walls, l1_fields' spread trend, parse_book, parse_ticks, alpaca_trades).
//
// Everything read from Webull (book levels, the top of book, ticks) lives in this process's memory only (memory()):
// no file is written, no ledger / log line carries a price, size, level, count, spread or imbalance number from it.
// What leaves the process is the book narrative (the TradeSettings key book_narrative, default off, never live):
// categorical buckets only, on the entry line and on each exit fill line; the bucket thresholds are the constants
// below, never in the narrative.
//
// Depth: asks for `levels` (the Webull API setting depth_levels, default 20). Without Level 2 Webull answers
// "depth not more than 1": the collector then asks for that cap and remembers it CAP_MEMORY_MIN minutes in memory,
// then asks for `levels` again. The tape: Webull ticks, else (ticks refused: TICKS_OFF_MIN) Alpaca SIP trades.
// Book reads happen only with book_narrative on: at an entry decision, at an exit fill, and for held names at most
// once a minute (HELD_SAMPLE_SEC, HELD_PER_PASS names a pass) to feed the wall tracker and the spread trend.
//
// LIMITATION: snapshots, not every book message: every wall / spoof bucket is an ESTIMATE.
//
// Only what the narrative uses is computed here: depth.py's other in-memory fields (tape / book / spoof numbers of
// sample()) are never written or shown on either side, so they are left out. Tests:
// automate/tests/run_osa_depth_tests.sh (cpp/osa_trader/depth_parity.cpp against recorded depth.py outputs).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_TRADER_DEPTH_H
#define OSA_TRADER_DEPTH_H

#include <algorithm>
#include <cmath>
#include <ctime>
#include <functional>
#include <limits>
#include <map>
#include <memory>
#include <optional>
#include <regex>
#include <set>
#include <string>
#include <vector>

#include "alpaca_data.h"
#include "broker.h"
#include "entry_discipline.h"
#include "trader_py.h"

namespace otr {
namespace depth {

inline const double CAP_MEMORY_MIN = 30;
inline const double TICKS_OFF_MIN = 30;
inline const double HELD_SAMPLE_SEC = 60;
inline const size_t HELD_PER_PASS = 4;
inline const int TICKS_COUNT = 200;
inline const double TAPE_WINDOW_SEC = 300;
inline const size_t SPREAD_N = 5;
inline const double SPREAD_KEEP_SEC = 1800;
inline const double SPREAD_WIDE_PCT = 1.0;
inline const double WALL_PCT = 0.02;
inline const double WALL_X = 3.0;
inline const double WALL_MEDIAN_X = 3.0;
inline const double NEAR_PCT = 0.02;
inline const double KEEP = 0.5;
inline const double APPROACH_TICKS = 2;
inline const double FLICKER_SEC = 120;
inline const double STALE_SEC = 600;
inline const double RECENT_SEC = 600;
inline const double SPREAD_TIGHT_PCT = 0.2;
inline const double IMBALANCE_STRONG = 2.0;
inline const double DEPTH_PCT = 0.02;
inline const double DEPTH_DEEP_X = 5.0;
inline const double LARGE_10X = 10.0, LARGE_50X = 50.0;
inline const double NEAR_1_PCT = 0.01, NEAR_3_PCT = 0.03;
inline const double SPOOF_LT = 5.0, SPOOF_MID = 30.0;
inline const size_t NARRATIVE_LIST_CAP = 5;
inline const char *UNKNOWN = "unknown";

struct Lv { double p, s; };
using Levels = std::vector<Lv>;
struct Print { double t, p, s; };
using Prints = std::vector<Print>;

struct Wall {
    std::string side;
    double price, origin, size0, size, max, first, last, seen, ref, filled = 0;
    int flicker = 0, walked = 0;
    double ref0 = 0;                                    // the market when the wall was first seen
    std::optional<double> closest, absent;
};
using WallP = std::shared_ptr<Wall>;
struct Done { std::string side, label, gone; double price, origin, size, max, filled, first, end, ref, ref0 = 0; };

struct Sym {
    std::vector<WallP> walls;
    std::vector<Done> done;
    std::vector<std::pair<double, double>> spreads;     // [now, spread_pct]
    std::optional<double> last_book, last_held;
};
struct Memory {
    std::optional<std::pair<int, double>> cap;          // (levels, until)
    std::optional<double> ticks_off, l2_seen;
    std::optional<std::string> day;
    std::map<std::string, Sym> symbols;
};
// depth.MEMORY: per process (the cap memory, the ticks refusal, the wall tracker, the spread history)
inline Memory &memory() { static Memory m; return m; }
inline void reset_memory() { memory() = Memory(); }

// ---- parsing

// depth._num: float(v), None for a NaN or what float() refuses
inline std::optional<double> num(const J &v) {
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(v.is_number()) { double f = v.get<double>(); if(f != f) return std::nullopt; return f; }
    if(v.is_string()) {
        std::string s = strip(v.get<std::string>());
        if(s.empty()) return std::nullopt;
        std::string t;
        for(char c : s) if(c != '_') t += c;
        char *end = nullptr;
        double f = std::strtod(t.c_str(), &end);
        if(!end || *end || f != f) return std::nullopt;
        return f;
    }
    return std::nullopt;
}
inline bool lt_lv(const Lv &a, const Lv &b) { return a.p < b.p || (a.p == b.p && a.s < b.s); }

// parse_book: (bids high -> low, asks low -> high) from a depth body (one dict, or a list / 'data')
inline std::pair<Levels, Levels> parse_book(const J &body) {
    const J *item = &body;
    if(item->is_object() && item->contains("data") && (item->at("data").is_array() || item->at("data").is_object())) item = &item->at("data");
    static const J empty = J::object();
    if(item->is_array()) item = item->empty() ? &empty : &item->at(0);
    if(!item->is_object()) return {{}, {}};
    auto side = [&](const char *key) {
        Levels out;
        if(!item->contains(key) || !py_truthy(item->at(key)) || !item->at(key).is_array()) return out;
        for(const auto &lv : item->at(key)) {
            if(!lv.is_object()) continue;
            auto p = num(lv.contains("price") ? lv.at("price") : J()), s = num(lv.contains("size") ? lv.at("size") : J());
            if(p && *p != 0 && *p > 0 && s && *s >= 0) out.push_back({*p, *s});
        }
        return out;
    };
    Levels bids = side("bids"), asks = side("asks");
    std::sort(bids.begin(), bids.end(), [](const Lv &a, const Lv &b) { return lt_lv(b, a); });
    std::sort(asks.begin(), asks.end(), lt_lv);
    return {bids, asks};
}

// parse_ticks: [(epoch s, price, size)] oldest first from a ticks body ({'result': [{time ms, price, volume}]})
inline Prints parse_ticks(const J &body) {
    const J *rows = &body;
    if(body.is_object()) { static const J none; rows = body.contains("result") ? &body.at("result") : &none; }
    Prints out;
    if(!rows->is_array()) return out;
    for(const auto &r : *rows) {
        if(!r.is_object()) continue;
        auto t = num(r.contains("time") ? r.at("time") : J()), p = num(r.contains("price") ? r.at("price") : J()),
             v = num(r.contains("volume") ? r.at("volume") : J());
        if(t && *t != 0 && p && *p != 0 && v) out.push_back({*t > 1e11 ? *t / 1000.0 : *t, *p, *v});
    }
    std::sort(out.begin(), out.end(), [](const Print &a, const Print &b) {
        return a.t < b.t || (a.t == b.t && (a.p < b.p || (a.p == b.p && a.s < b.s)));
    });
    return out;
}

// alpaca_trades: Alpaca SIP trades in [start, end] (one request, at most 1000; [] on any failure or while the
// process's Alpaca reads are paused). The tape when Webull refuses ticks.
inline Prints alpaca_trades(const std::string &symbol, double start, double end, double timeout = 3.0) {
    try {
        if(!alpaca_data::paused().empty()) return {};
        auto iso = [](double e) {
            std::time_t x = (std::time_t)std::floor(e);
            std::tm g{};
            gmtime_r(&x, &g);
            char b[32];
            std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
            return std::string(b);
        };
        auto k = alpaca_data::keys();
        J data = alpaca_data::get_json("https://data.alpaca.markets/v2/stocks/" + symbol + "/trades",
                                       {{"start", iso(start)}, {"end", iso(end)}, {"limit", "1000"}, {"feed", "sip"}}, k, timeout);
        Prints out;
        if(data.is_object() && data.contains("trades") && data.at("trades").is_array())
            for(const auto &r : data.at("trades")) out.push_back({htf::utc_secs(py_str(r.at("t"))), reg::to_float(r.at("p"), "p"), reg::to_float(r.at("s"), "s")});
        std::sort(out.begin(), out.end(), [](const Print &a, const Print &b) {
            return a.t < b.t || (a.t == b.t && (a.p < b.p || (a.p == b.p && a.s < b.s)));
        });
        return out;
    } catch(const std::exception &) {
        return {};
    }
}

inline double tick_size(double price) { return price >= 1 ? 0.01 : 0.0001; }

// et_day: the US Eastern date of an epoch
inline std::string et_day(double epoch) {
    double et = entry_discipline::utc_to_et(epoch);
    std::time_t x = (std::time_t)std::floor(et);
    std::tm g{};
    gmtime_r(&x, &g);
    char b[16];
    std::strftime(b, sizeof b, "%Y-%m-%d", &g);
    return b;
}

// l1_fields: (spread_pct, spread_trend) of the top of book vs the earlier spreads (oldest first)
inline std::pair<std::optional<double>, std::optional<std::string>> l1_spread(const Levels &bids, const Levels &asks, const std::vector<double> &history) {
    if(bids.empty() || asks.empty()) return {};
    double bp = bids[0].p, ap = asks[0].p;
    double mid = (bp + ap) / 2;
    if(mid <= 0 || ap < bp) return {};
    double sp = py_round(100 * (ap - bp) / mid, 4);
    std::optional<std::string> trend;
    std::vector<double> prev(history.size() > SPREAD_N ? history.end() - SPREAD_N : history.begin(), history.end());
    if(prev.size() >= 2) {
        double sum = 0;
        for(double h : prev) sum += h;
        double base = sum / prev.size();
        trend = (base <= 0 && sp <= 0) ? "steady" : sp > base * 1.25 + 1e-9 ? "widening" : sp < base * 0.8 - 1e-9 ? "narrowing" : "steady";
    }
    return {sp, trend};
}

// ---- the wall / spoof tracker

inline double at_price(const Levels &levels, double price, double tick) {
    double s = 0;
    for(const auto &l : levels) if(std::fabs(l.p - price) <= tick / 2) s += l.s;
    return s;
}
inline double traded_at(const Prints &prints, const std::string &side, double price, double tick) {
    double s = 0;
    for(const auto &p : prints) if(side == "ask" ? p.p >= price - tick / 2 : p.p <= price + tick / 2) s += p.s;
    return s;
}
inline double median(std::vector<double> v) {
    std::sort(v.begin(), v.end());
    size_t n = v.size();
    return n % 2 ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2;
}
// large_levels: >= WALL_MEDIAN_X x the median level size, within NEAR_PCT of the inside (3+ levels)
inline Levels large_levels(const Levels &levels, double inside) {
    if(levels.size() < 3) return {};
    std::vector<double> sizes;
    for(const auto &l : levels) sizes.push_back(l.s);
    double med = median(sizes);
    if(med <= 0) return {};
    Levels out;
    for(const auto &l : levels) if(l.s >= WALL_MEDIAN_X * med && std::fabs(l.p - inside) <= inside * NEAR_PCT) out.push_back(l);
    return out;
}
inline Done finish(const Wall &w, double now, const std::string &gone, const std::string &label, double ref) {
    return Done{w.side, label, gone, w.price, w.origin, w.size0, w.max, py_round(w.filled, 1), py_round(w.first, 1), py_round(now, 1), ref, w.ref0};
}
inline double ref_of(std::optional<double> price, const Levels &bids, const Levels &asks) {
    if(price && *price != 0) return *price;
    if(!bids.empty() && !asks.empty()) return (bids[0].p + asks[0].p) / 2;
    return 0;
}

// track_walls: follows the large orders from the symbol's last snapshot to this one; the walls that went, labelled
// (appended to sym.done too). prints: the tape since the last snapshot (none: unknown)
inline std::vector<Done> track_walls(Sym &sym, const Levels &bids, const Levels &asks, const std::optional<Prints> &prints, std::optional<double> price, double now) {
    std::vector<Done> done;
    double ref = ref_of(price, bids, asks);
    if(ref == 0) return done;
    double tick = tick_size(ref);
    auto &walls = sym.walls;
    auto remove = [&](const WallP &w) { walls.erase(std::find(walls.begin(), walls.end(), w)); };
    for(auto w : std::vector<WallP>(walls)) if(now - w->last > STALE_SEC) { remove(w); done.push_back(finish(*w, now, "stale", "unknown", ref)); }
    static const Prints no_prints;
    for(const std::string side : {"ask", "bid"}) {
        const Levels &levels = side == "ask" ? asks : bids;
        if(levels.empty()) continue;
        Levels large = large_levels(levels, levels[0].p);
        std::set<double> used;
        std::vector<WallP> mine;
        for(auto &w : walls) if(w->side == side) mine.push_back(w);
        for(auto wp : mine) {
            Wall &w = *wp;
            Prints since;
            for(const auto &p : prints ? *prints : no_prints) if(p.t > w.seen) since.push_back(p);
            double reach = ref;
            for(const auto &p : since) reach = side == "ask" ? std::max(reach, p.p) : std::min(reach, p.p);
            double dist = py_round((side == "ask" ? (w.price - reach) : (reach - w.price)) / tick, 3);
            w.closest = w.closest ? std::min(*w.closest, dist) : dist;
            double traded = prints ? traded_at(since, side, w.price, tick) : 0.0;
            w.filled += traded;
            double cur = at_price(levels, w.price, tick);
            if(w.absent && *w.absent != 0) {
                if(cur >= KEEP * w.size) {              // back at the same price: a flicker
                    w.absent.reset(); w.size = cur; w.max = std::max(w.max, cur); w.last = now; w.seen = now;
                    w.flicker += 1;
                    used.insert(py_round(w.price, 6));
                } else if(now - *w.absent > FLICKER_SEC || traded > 0) {
                    remove(wp);
                    std::string label = w.filled > 0 ? "real" : ((w.walked || w.flicker >= 2) ? "spoof" : "unknown");
                    done.push_back(finish(w, now, traded > 0 ? "filled" : "cancelled", label, ref));
                }
                continue;
            }
            if(cur >= KEEP * w.size) {                  // still there (maybe partly filled)
                w.size = cur; w.max = std::max(w.max, cur); w.last = now; w.seen = now; w.ref = ref;
                used.insert(py_round(w.price, 6));
                continue;
            }
            double drop = w.size - cur;
            if(prints && (traded >= 0.5 * drop || w.filled >= 0.5 * w.max)) {
                remove(wp);
                done.push_back(finish(w, now, "filled", "real", ref));
                continue;
            }
            bool toward = side == "ask" ? ref > w.ref : ref < w.ref;
            Levels farther;
            for(const auto &l : large) {
                if(used.count(py_round(l.p, 6))) continue;
                if(!(side == "ask" ? l.p > w.price : l.p < w.price)) continue;
                if(!(0.5 * w.size <= l.s && l.s <= 2 * w.size)) continue;
                bool taken = false;
                for(auto &o : walls) if(o != wp && o->side == side && std::fabs(o->price - l.p) <= tick / 2) taken = true;
                if(!taken) farther.push_back(l);
            }
            if(toward && !farther.empty()) {            // re-posted farther as the market came: walked
                Lv best = farther[0];
                for(const auto &l : farther) if(std::fabs(l.p - w.price) < std::fabs(best.p - w.price)) best = l;
                w.price = best.p; w.size = best.s; w.max = std::max(w.max, best.s); w.last = now; w.seen = now; w.ref = ref; w.closest.reset();
                w.walked += 1;
                used.insert(py_round(best.p, 6));
                continue;
            }
            if(w.filled > 0) { remove(wp); done.push_back(finish(w, now, "cancelled", "real", ref)); }
            else if(prints && w.closest && *w.closest <= APPROACH_TICKS) { remove(wp); done.push_back(finish(w, now, "cancelled", "spoof", ref)); }
            else if(w.walked || w.flicker >= 2) { remove(wp); done.push_back(finish(w, now, "cancelled", "spoof", ref)); }
            else { w.absent = now; w.seen = now; }     // went while the market was far: watch for a flicker
        }
        for(const auto &l : large) {
            if(used.count(py_round(l.p, 6))) continue;
            bool there = false;
            for(auto &w : walls) if(w->side == side && std::fabs(w->price - l.p) <= tick / 2) there = true;
            if(there) continue;
            auto w = std::make_shared<Wall>();
            w->side = side; w->price = l.p; w->origin = l.p; w->size0 = l.s; w->size = l.s; w->max = l.s;
            w->first = now; w->last = now; w->seen = now; w->ref = ref; w->ref0 = ref;
            walls.push_back(w);
        }
    }
    sym.done.insert(sym.done.end(), done.begin(), done.end());
    return done;
}

// ---- book_narrative: categorical buckets only (no prices, sizes, levels, counts or timestamps)

inline bool in_enum(const std::string &v, std::initializer_list<const char *> e) { for(const char *x : e) if(v == x) return true; return false; }

// unknown_narrative: every bucket unknown (no Level 2 read: skipped, refused, or depth_shadow off: book 'off')
inline J unknown_narrative(const std::string &kind = "entry", const std::string &book = "none", const std::string &gate = "none", const J &reasons = J::array()) {
    J out = J::object();
    for(const char *k : {"kind", "book", "spread", "spread_trend", "imbalance", "depth_vs_size", "wall_above_within_pct", "wall_below_within_pct",
                         "spoof_seen", "spoof_count_bucket", "gate"}) out[k] = UNKNOWN;
    out["kind"] = in_enum(kind, {"entry", "exit"}) ? kind : "entry";
    out["book"] = book;
    out["gate"] = gate;
    out["large_orders"] = J::array();
    out["spoofs"] = J::array();
    J rs = J::array();
    if(reasons.is_array()) for(const auto &r : reasons) { if(rs.size() >= NARRATIVE_LIST_CAP) break; rs.push_back(py_str(r)); }
    out["reasons"] = rs;
    return out;
}
inline std::string yn(std::optional<bool> v) { return !v ? UNKNOWN : (*v ? "yes" : "no"); }
inline double side_shares(const Levels &levels, double lo, double hi) {
    double s = 0;
    for(const auto &l : levels) if(lo - 1e-9 <= l.p && l.p <= hi + 1e-9) s += l.s;
    return s;
}
inline std::optional<bool> wall_near(const Levels &levels, double lo, double hi) {
    if(levels.empty()) return std::nullopt;
    double sum = 0;
    for(const auto &l : levels) sum += l.s;
    double avg = sum / levels.size();
    double mx = -1;
    bool any = false;
    for(const auto &l : levels) if(lo - 1e-9 <= l.p && l.p <= hi + 1e-9) { mx = any ? std::max(mx, l.s) : l.s; any = true; }
    return any && avg > 0 && mx >= WALL_X * avg;
}
inline std::string size_bucket(double size, std::optional<double> sh) {
    if(!sh || *sh == 0 || *sh <= 0) return UNKNOWN;
    double x = size / *sh;
    return x > LARGE_50X ? "gt50x" : x > LARGE_10X ? "gt10x" : "le10x";
}
inline std::string distance_bucket(double price, double ref, std::optional<double> inside, double tick) {
    if(inside && std::fabs(price - *inside) <= tick / 2) return "at_touch";
    double d = std::fabs(price - ref) / ref;
    return d <= NEAR_1_PCT ? "within_1pct" : d <= NEAR_3_PCT ? "within_3pct" : "beyond";
}
inline std::string lifetime_bucket(double sec) { return sec < SPOOF_LT ? "lt5s" : sec <= SPOOF_MID ? "5to30s" : "gt30s"; }
inline std::string count_bucket(size_t n) { return n == 0 ? "0" : n == 1 ? "1" : n <= 3 ? "2-3" : "4+"; }

// narrative: the book narrative of one decision from the book in memory. side: our order's side (BUY: the asks are
// the depth we take, SELL: the bids); sym: the wall tracker after this snapshot (null: not tracked); done: the walls
// that went at this snapshot
inline J narrative(const Levels &bids, const Levels &asks, std::optional<double> price, const J &shares, const std::string &side, const Sym *sym,
                   const std::vector<Done> &done, double now, const std::string &kind, const std::optional<std::string> &spread_trend,
                   const std::string &gate, const J &reasons) {
    J out = unknown_narrative(kind, "none", gate, reasons);
    if(bids.empty() && asks.empty()) return out;
    bool deep = std::max(bids.size(), asks.size()) > 1;
    out["book"] = deep ? "level2" : "level1";
    double ref = ref_of(price, bids, asks);
    if(!bids.empty() && !asks.empty() && asks[0].p >= bids[0].p) {
        double mid = (bids[0].p + asks[0].p) / 2;
        if(mid > 0) {
            double sp = 100 * (asks[0].p - bids[0].p) / mid;
            out["spread"] = sp <= SPREAD_TIGHT_PCT ? "tight" : sp > SPREAD_WIDE_PCT ? "wide" : "normal";
        }
        if(spread_trend && in_enum(*spread_trend, {"narrowing", "steady", "widening", "unknown"})) out["spread_trend"] = *spread_trend;
        double b = side_shares(bids, bids[0].p * (1 - NEAR_PCT), bids[0].p);
        double a = side_shares(asks, asks[0].p, asks[0].p * (1 + NEAR_PCT));
        if(a > 0 || b > 0) {
            double r = a > 0 ? b / a : std::numeric_limits<double>::infinity();
            out["imbalance"] = r >= IMBALANCE_STRONG ? "strong_bid" : r <= 1 / IMBALANCE_STRONG ? "strong_ask" : "balanced";
        }
    }
    if(ref == 0) return out;
    std::optional<double> sh = num(shares);
    if(sh && *sh != 0 && *sh > 0) {
        std::optional<double> avail;
        if(upper(side) == "SELL") { if(!bids.empty()) avail = side_shares(bids, ref * (1 - DEPTH_PCT), std::numeric_limits<double>::infinity()); }
        else if(!asks.empty()) avail = side_shares(asks, 0.0, ref * (1 + DEPTH_PCT));
        if(avail) out["depth_vs_size"] = *avail < *sh ? "thin" : *avail >= DEPTH_DEEP_X * *sh ? "deep" : "ok";
    }
    if(!deep) return out;
    out["wall_above_within_pct"] = yn(wall_near(asks, ref, ref * (1 + WALL_PCT)));
    out["wall_below_within_pct"] = yn(wall_near(bids, ref * (1 - WALL_PCT), ref));
    if(!sym) return out;
    double tick = tick_size(ref);
    std::vector<Done> spoofs;
    for(const auto &d : sym->done) if(d.gone != "stale" && now - d.end <= RECENT_SEC && d.label == "spoof") spoofs.push_back(d);
    std::stable_sort(spoofs.begin(), spoofs.end(), [](const Done &a, const Done &b) { return -a.end < -b.end; });
    std::vector<WallP> active;
    for(const auto &w : sym->walls) if(!(w->absent && *w->absent != 0)) active.push_back(w);
    bool suspect = false;
    for(const auto &w : active) if(w->walked || w->flicker >= 2) suspect = true;
    out["spoof_seen"] = yn(!spoofs.empty() || suspect);
    out["spoof_count_bucket"] = count_bucket(spoofs.size());
    J sp = J::array();
    for(size_t i = 0; i < spoofs.size() && i < NARRATIVE_LIST_CAP; i++)
        sp.push_back(J{{"side", spoofs[i].side}, {"lifetime", lifetime_bucket(spoofs[i].end - spoofs[i].first)}});
    out["spoofs"] = sp;
    std::optional<double> in_bid = bids.empty() ? std::nullopt : std::optional<double>(bids[0].p);
    std::optional<double> in_ask = asks.empty() ? std::nullopt : std::optional<double>(asks[0].p);
    std::vector<std::pair<double, J>> items;
    for(const auto &w : active)
        items.push_back({std::fabs(w->price - ref), J{{"side", w->side}, {"distance", distance_bucket(w->price, ref, w->side == "bid" ? in_bid : in_ask, tick)},
                                                      {"size", size_bucket(w->size, sh)}, {"behavior", w->first >= now ? "added" : "held"}}});
    for(const auto &d : done) {
        if(d.gone == "stale") continue;
        items.push_back({std::fabs(d.price - ref), J{{"side", d.side}, {"distance", distance_bucket(d.price, ref, d.side == "bid" ? in_bid : in_ask, tick)},
                                                     {"size", size_bucket(d.max, sh)}, {"behavior", d.gone == "filled" ? "filled" : "pulled"}}});
    }
    std::stable_sort(items.begin(), items.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
    J lo = J::array();
    for(size_t i = 0; i < items.size() && i < NARRATIVE_LIST_CAP; i++) lo.push_back(items[i].second);
    out["large_orders"] = lo;
    return out;
}

// owner_reads (personal core 11/25: "large sell orders pushing the price up and large buy orders pushing the price down,
// turn over rate compared to the spread"): three more buckets on a Level 2 narrative.
//   sell_wall_price_up   yes: a large ask (held now, or filled in the last RECENT_SEC) with the price risen over a tick
//                        since it showed; no: large asks, none like that; none: no large ask seen
//   buy_wall_price_down  the same for a large bid with the price fallen
//   turnover_vs_spread   the tape's shares over the last TAPE_WINDOW_SEC against the book's shares within NEAR_PCT of
//                        each touch (fast: 1x or more, normal: 0.2x or more, slow: under), then the spread bucket, as
//                        fast_tight / slow_wide / ...; unknown without a tape or a spread
inline void owner_reads(J &out, const Levels &bids, const Levels &asks, std::optional<double> price, const Sym *sym, const std::optional<Prints> &tape, double now) {
    out["sell_wall_price_up"] = UNKNOWN;
    out["buy_wall_price_down"] = UNKNOWN;
    out["turnover_vs_spread"] = UNKNOWN;
    out["full_book"] = UNKNOWN;
    out["tape_side"] = UNKNOWN;
    // full_book (personal 11/25: "more sellers than buyers the price will drop ... that is only clear on 50 levels"): all
    // the bid shares against all the ask shares of the whole book read (up to 50 levels a side)
    {
        double b = 0, a = 0;
        for(const auto &l : bids) b += l.s;
        for(const auto &l : asks) a += l.s;
        if(a > 0 && b > 0 && std::min(bids.size(), asks.size()) > 1) {
            double r = b / a;
            out["full_book"] = r >= 2.0 ? "buyers_strong" : r >= 1.25 ? "buyers_lead" : r <= 0.5 ? "sellers_strong" : r <= 0.8 ? "sellers_lead" : "balanced";
        }
    }
    double ref = ref_of(price, bids, asks);
    if(ref == 0) return;
    double tick = tick_size(ref);
    if(sym) {
        for(const char *side : {"ask", "bid"}) {
            bool seen = false, moved = false;
            auto check = [&](double r0) {
                seen = true;
                if(r0 > 0 && (std::string(side) == "ask" ? ref > r0 + tick : ref < r0 - tick)) moved = true;
            };
            for(const auto &w : sym->walls) if(w->side == side && !(w->absent && *w->absent != 0)) check(w->ref0);
            for(const auto &d : sym->done) if(d.side == side && d.gone == "filled" && now - d.end <= RECENT_SEC) check(d.ref0);
            out[std::string(side) == "ask" ? "sell_wall_price_up" : "buy_wall_price_down"] = !seen ? "none" : moved ? "yes" : "no";
        }
    }
    // tape_side (personal 11/25: "was the underlying security actually bought"): the tick test over the tape's last
    // TAPE_WINDOW_SEC (a print over the one before: a buy, under it: a sell, the same: as the one before); the buy
    // shares against the sell shares: buyers_lifting (1.5x+), sellers_hitting (1 / 1.5x or less), balanced; 20+ prints
    if(tape) {
        double buy = 0, sell = 0, prev = 0;
        int side = 0, n = 0;
        for(const auto &p : *tape) {
            if(now - p.t > TAPE_WINDOW_SEC) { prev = p.p; continue; }
            if(prev > 0) side = p.p > prev ? 1 : p.p < prev ? -1 : side;
            prev = p.p;
            if(side > 0) buy += p.s; else if(side < 0) sell += p.s;
            n++;
        }
        if(n >= 20 && buy + sell > 0)
            out["tape_side"] = sell == 0 || buy / sell >= 1.5 ? "buyers_lifting" : buy == 0 || sell / buy >= 1.5 ? "sellers_hitting" : "balanced";
    }
    if(tape && !bids.empty() && !asks.empty() && asks[0].p >= bids[0].p) {
        double traded = 0;
        for(const auto &p : *tape) if(now - p.t <= TAPE_WINDOW_SEC) traded += p.s;
        double near = side_shares(bids, bids[0].p * (1 - NEAR_PCT), bids[0].p) + side_shares(asks, asks[0].p, asks[0].p * (1 + NEAR_PCT));
        double mid = (bids[0].p + asks[0].p) / 2;
        if(near > 0 && mid > 0) {
            double x = traded / near, sp = 100 * (asks[0].p - bids[0].p) / mid;
            std::string t = x >= 1 ? "fast" : x >= 0.2 ? "normal" : "slow";
            out["turnover_vs_spread"] = t + "_" + (sp <= SPREAD_TIGHT_PCT ? "tight" : sp > SPREAD_WIDE_PCT ? "wide" : "normal");
        }
    }
}

// narrative_text (personal 11/25: "for history we can keep a short narrative in the trading journal per ticker"): one
// line of plain words from a narrative's buckets; '' when the book was not read
inline std::string narrative_text(const J &n) {
    auto v = [&](const char *k) { const J &x = get(n, k); return x.is_string() ? x.get<std::string>() : std::string(UNKNOWN); };
    std::string book = v("book");
    if(book != "level2" && book != "level1") return "";
    std::vector<std::string> parts{book == "level2" ? "Level 2" : "Level 1"};
    auto add = [&](const std::string &s) { if(!s.empty()) parts.push_back(s); };
    if(v("spread") != UNKNOWN) add("spread " + v("spread") + (v("spread_trend") != UNKNOWN ? " (" + v("spread_trend") + ")" : ""));
    std::string im = v("imbalance");
    add(im == "strong_bid" ? "near the price: bids heavy" : im == "strong_ask" ? "near the price: asks heavy" : im == "balanced" ? "near the price: balanced" : "");
    std::string fb = v("full_book");
    add(fb == "buyers_strong" ? "full book: buyers strong" : fb == "buyers_lead" ? "full book: buyers lead" : fb == "sellers_strong" ? "full book: sellers strong" :
        fb == "sellers_lead" ? "full book: sellers lead" : fb == "balanced" ? "full book: balanced" : "");
    if(v("depth_vs_size") != UNKNOWN) add("depth " + v("depth_vs_size") + " for our size");
    if(v("wall_above_within_pct") == "yes") add("sell wall within 2%");
    if(v("wall_below_within_pct") == "yes") add("buy wall within 2%");
    if(v("sell_wall_price_up") == "yes") add("big sell order while price rose");
    if(v("buy_wall_price_down") == "yes") add("big buy order while price fell");
    std::string tv = v("turnover_vs_spread");
    if(tv != UNKNOWN) { auto u = tv.find('_'); add(tv.substr(0, u) + " turnover, " + tv.substr(u + 1) + " spread"); }
    std::string ts = v("tape_side");
    add(ts == "buyers_lifting" ? "tape: buyers lifting the ask" : ts == "sellers_hitting" ? "tape: sellers hitting the bid" : ts == "balanced" ? "tape: balanced" : "");
    if(v("spoof_seen") == "yes") add(v("spoof_count_bucket") == "0" ? std::string("spoofing suspected (walls moving)") : "spoofing seen (" + v("spoof_count_bucket") + ")");
    std::string out;
    for(size_t i = 0; i < parts.size(); i++) out += (i ? "; " : "") + parts[i];
    return out;
}

// ---- the collector (memory only)

// The broker reads it needs (WebullBroker.depth_quote / ticks): a null answer = no room in the rate window (skipped);
// a refusal throws broker::BrokerError
struct Reads {
    std::function<J(const std::string &, int)> depth_quote;
    std::function<J(const std::string &, int)> ticks;              // empty: the broker has no ticks
};

// virtual_reads: the Level 2 reads for a virtual core (book_narrative with etc/book_depth.on), set by osa_trader.cpp
// (broker_webull.h DepthReader) when OSA_DEPTH_APP_KEY / _SECRET are set; empty: none
inline std::function<std::optional<Reads>()> &virtual_reads() { static std::function<std::optional<Reads>()> f; return f; }

class Collector {
public:
    Reads reads;
    int levels;
    double cap_sec;
    std::function<double()> clock;
    std::function<Prints(const std::string &, double, double)> trades;      // empty: none (default alpaca_trades)
    Memory *mem;
    std::map<std::string, long long> calls{{"depth", 0}, {"ticks", 0}, {"trades", 0}, {"skipped", 0}};
    bool owner = false;          // owner_reads on every narrative (the trader turns it on; the parity tests leave it off)
    std::function<void(const std::string &)> log = [](const std::string &m) { std::fprintf(stderr, "%s\n", m.c_str()); };

    Collector(Reads r, int levels_ = 20, double cap_min = CAP_MEMORY_MIN, std::function<double()> clock_ = nullptr, Memory *memory_ = nullptr)
        : reads(std::move(r)), levels(std::max(1, std::min(50, levels_ ? levels_ : 1))), cap_sec(cap_min * 60),
          clock(clock_ ? std::move(clock_) : std::function<double()>([] {
              return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); })),
          trades([](const std::string &s, double a, double b) { return alpaca_trades(s, a, b); }),
          mem(memory_ ? memory_ : &memory()) {}

    int asked_levels(double now) const {
        return (mem->cap && now < mem->cap->second) ? std::min(levels, mem->cap->first) : levels;
    }

    // due_held: the held names due a sample (none in the last HELD_SAMPLE_SEC), stalest first, at most HELD_PER_PASS
    std::vector<std::string> due_held(const std::vector<std::string> &symbols, std::optional<double> now_ = std::nullopt) const {
        double now = now_ ? *now_ : clock();
        std::vector<std::pair<std::string, double>> due;
        for(const auto &s : symbols) {
            auto it = mem->symbols.find(s);
            double last = it != mem->symbols.end() && it->second.last_held ? *it->second.last_held : 0;
            if(now - last >= HELD_SAMPLE_SEC) due.push_back({s, last});
        }
        std::stable_sort(due.begin(), due.end(), [](const auto &a, const auto &b) { return a.second < b.second; });
        std::vector<std::string> out;
        for(size_t i = 0; i < due.size() && i < HELD_PER_PASS; i++) out.push_back(due[i].first);
        return out;
    }

    // sample: an in-memory book sample (feeds the wall tracker and the spread trend; nothing leaves). Never throws.
    void sample(const std::string &symbol, const J &price = J(), const J &stop = J(), const J &shares = J(), const std::string &kind = "entry",
                std::optional<double> now = std::nullopt) {
        safe(symbol, price, stop, shares, kind, now, nullptr);
    }

    // book_narrative: one book read and its narrative (buckets only). Never throws: unknown buckets on any failure
    // or a skipped read.
    J book_narrative(const std::string &symbol, const J &price = J(), const J &shares = J(), const std::string &side = "BUY",
                     const std::string &kind = "entry", const J &stop = J(), const std::string &gate = "none", const J &reasons = J::array(),
                     std::optional<double> now = std::nullopt) {
        Narr n{side, gate, reasons};
        J out = safe(symbol, price, stop, shares, kind, now, &n);
        return out.is_null() ? unknown_narrative(kind, "none", gate, reasons) : out;
    }

private:
    struct Narr { std::string side, gate; J reasons; };

    J safe(const std::string &symbol, const J &price, const J &stop, const J &shares, const std::string &kind, std::optional<double> now, const Narr *narr) {
        try {
            return sample_(upper(symbol), price, stop, shares, kind, now ? *now : clock(), narr);
        } catch(const std::exception &e) {
            log(symbol + ": depth shadow failed");
            return J();
        }
    }

    std::optional<std::pair<Levels, Levels>> book(const std::string &symbol, double now) {
        static const std::regex cap_re(R"(depth not more than (\d+))", std::regex::icase);
        int asked = asked_levels(now);
        for(int attempt = 0; attempt < 2; attempt++) {
            J body;
            try {
                body = reads.depth_quote(symbol, asked);
            } catch(const broker::BrokerError &error) {
                std::smatch m;
                std::string msg = error.what();
                if(!std::regex_search(msg, m, cap_re) || std::stoi(m[1].str()) >= asked) {
                    log("depth " + symbol + ": refused (" + (error.code.empty() ? std::string("error") : error.code) + ")");
                    return std::nullopt;
                }
                int cap = std::max(1, std::stoi(m[1].str()));
                mem->cap = std::make_pair(cap, now + cap_sec);
                log("depth " + symbol + ": the API allows " + std::to_string(cap) + " level(s): asking " + std::to_string(cap) + " for " +
                    std::to_string((long long)std::floor(cap_sec / 60)) + " min");
                asked = cap;
                continue;
            }
            calls["depth"]++;
            if(body.is_null()) { calls["skipped"]++; return std::nullopt; }
            auto bk = parse_book(body);
            if(std::max(bk.first.size(), bk.second.size()) > 1) { mem->cap.reset(); mem->l2_seen = now; }     // Level 2 is on: forget any cap
            return bk;
        }
        return std::nullopt;
    }

    std::optional<Prints> tape(const std::string &symbol, double now, double since) {
        double off = mem->ticks_off ? *mem->ticks_off : 0;
        if(now >= off && reads.ticks) {
            try {
                J body = reads.ticks(symbol, TICKS_COUNT);
                if(body.is_null()) { calls["skipped"]++; return std::nullopt; }
                calls["ticks"]++;
                return parse_ticks(body);
            } catch(const broker::BrokerError &error) {
                if(error.rate_limited()) return std::nullopt;
                log("ticks " + symbol + " refused (" + (error.code.empty() ? std::string("error") : error.code) + "): Alpaca trades for " +
                    std::to_string((int)TICKS_OFF_MIN) + " min");
                mem->ticks_off = now + TICKS_OFF_MIN * 60;
            }
        }
        if(!trades) return std::nullopt;
        calls["trades"]++;
        return trades(symbol, std::min(since, now - TAPE_WINDOW_SEC), now);
    }

    J sample_(const std::string &symbol, const J &price_j, const J &, const J &shares, const std::string &kind, double now, const Narr *narr) {
        std::string day = et_day(now);
        if(!mem->day || *mem->day != day) { mem->day = day; mem->symbols.clear(); }      // a new day: yesterday's walls go
        Sym &sym = mem->symbols[symbol];
        if(kind == "held") sym.last_held = now;          // claimed first: a slow read is never asked twice
        auto got = book(symbol, now);
        if(!got) return J();
        const Levels &bids = got->first, &asks = got->second;
        bool deep = std::max(bids.size(), asks.size()) > 1;
        auto prints = tape(symbol, now, sym.last_book ? *sym.last_book : now - TAPE_WINDOW_SEC);
        std::vector<double> hist;
        for(const auto &h : sym.spreads) hist.push_back(h.second);
        auto l1 = l1_spread(bids, asks, hist);
        std::vector<Done> done;
        if(l1.first) {
            std::vector<std::pair<double, double>> keep;
            for(const auto &h : sym.spreads) if(now - h.first <= SPREAD_KEEP_SEC) keep.push_back(h);
            if(keep.size() > SPREAD_N - 1) keep.erase(keep.begin(), keep.end() - (SPREAD_N - 1));
            keep.push_back({now, *l1.first});
            sym.spreads = keep;
        }
        std::optional<double> price = num(price_j);
        if(deep) {
            std::optional<Prints> since;
            if(prints) {
                double lb = sym.last_book ? *sym.last_book : 0;
                since = Prints();
                for(const auto &p : *prints) if(p.t > lb) since->push_back(p);
            }
            auto d = track_walls(sym, bids, asks, since, price, now);
            done.insert(done.end(), d.begin(), d.end());
            std::vector<Done> kept;
            for(const auto &x : sym.done) if(et_day(x.end) == day) kept.push_back(x);
            if(kept.size() > 200) kept.erase(kept.begin(), kept.end() - 200);
            sym.done = kept;
        }
        sym.last_book = now;
        if(!narr) return J();
        J out = narrative(bids, asks, price, shares, narr->side, deep ? &sym : nullptr, done, now, kind == "exit" ? "exit" : "entry", l1.second,
                          narr->gate, narr->reasons);
        if(owner && deep) owner_reads(out, bids, asks, price, &sym, prints, now);
        return out;
    }
};

}  // namespace depth
}  // namespace otr

#endif
