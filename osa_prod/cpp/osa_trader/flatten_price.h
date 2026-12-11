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

// flatten_price.h: the limit flatten's price: a sane reference, a bid only inside a band, the floor, the extreme
// drop confirmation and the re-price ladder.
//
// The C++ production version of python/osa_sip/osa_sip/broker/flatten_price.py (the Python file stays the
// development version and the reference; tests: python/osa_sip/tests/test_trader_flatten_price_cpp.py). Bars are a
// naive US Eastern Frame; times in the quote / SIP are epoch seconds.

#ifndef OSA_TRADER_FLATTEN_PRICE_H
#define OSA_TRADER_FLATTEN_PRICE_H

#include "entry_discipline.h"
#include "pandas_lite.h"
#include "strategy.h"

namespace otr {
namespace flatten_price {

using strategy::px;

inline Opt f(const J &v) { return entry_discipline::pnum(v); }   // _f: float(v), None for NaN / text

// tz_localize('America/New_York') of a naive Eastern time -> epoch seconds (the DST gap and the repeated hour raise,
// as pandas' default)
inline double et_to_utc(double local) {
    int y, m, d;
    civil_from_days((long long)std::floor(local / 86400.0), y, m, d);
    double start = entry_discipline::nth_sunday(y, 3, 2) * 86400.0 + 2 * 3600;   // local 02:00
    double end = entry_discipline::nth_sunday(y, 11, 1) * 86400.0 + 2 * 3600;    // local 02:00 (EDT)
    if(local >= start && local < start + 3600) throw RuleError("NonExistentTimeError");
    if(local >= end - 3600 && local < end) throw RuleError("AmbiguousTimeError");
    bool dst = local >= start + 3600 && local < end - 3600;
    return local + (dst ? 4 : 5) * 3600.0;
}
// epoch seconds -> 'YYYY-MM-DDTHH:MM:SS' US Eastern (_et); '' on an error
inline std::string et_text(double epoch) { return secs_iso(entry_discipline::utc_to_et(epoch)); }

inline std::string repr(double x) { return float_str(x); }

struct FlattenPrice {
    std::string ticker;
    Opt reference;
    std::string source = "none";
    bool stale = false;
    std::string last_time;
    Opt bid, raw_bid, prior_close, floor;
    std::string note;
    bool suspect = false, real_drop = false, unconfirmed = false;
    Opt anchor;

    Opt target(double slippage_pct) const {
        if(bid && *bid != 0.0) return bid;
        if(reference && *reference != 0.0) return *reference * (1 - slippage_pct / 100);
        return Opt();
    }
    double clamp(double price) const {
        if(floor && *floor != 0.0) price = py_max(price, *floor);
        return py_max(px(price), 0.0001);
    }
    Opt step_price(double pct, double slippage_pct) const {
        Opt t = target(slippage_pct);
        return t ? Opt(clamp(*t * (1 - pct / 100))) : Opt();
    }
    Opt final_price(double final_pct, double final_cents, double slippage_pct = 0.0, double last_step_pct = 0.0) const {
        Opt base = target(slippage_pct);
        if(!base || *base == 0.0) return Opt();
        double fin = *base - py_max(*base * final_pct / 100, final_cents);
        return clamp(py_min(fin, *base * (1 - last_step_pct / 100)));
    }
    J record() const {
        J r = J::object();
        auto putd = [&](const char *k, const Opt &v) { if(v) r[k] = *v; };
        auto puts = [&](const char *k, const std::string &v) { if(!v.empty()) r[k] = v; };
        putd("reference", reference); puts("source", source); r["stale"] = stale; puts("last_time", last_time);
        putd("bid", bid); putd("raw_bid", raw_bid); putd("prior_close", prior_close); putd("floor", floor);
        puts("note", note); r["suspect"] = suspect; r["real_drop"] = real_drop; r["unconfirmed"] = unconfirmed;
        putd("anchor", anchor);
        return r;
    }
};

// (last close, its bar's time) of a bars frame
inline bool bars_last(const Frame &b, double &close, std::string &time) {
    if(b.empty()) return false;
    close = b.c.back();
    time = b.t.back();
    return true;
}

// The latest regular-session close in the bars before now (today's 16:00 close after 16:00, else the previous day's)
inline Opt regular_close(const Frame &b, const std::string &now) {
    if(b.empty()) return Opt();
    double t = iso_secs(now);
    long long today = (long long)std::floor(t / 86400.0);
    double tod = t - today * 86400.0;
    long long day = tod >= 16 * 3600 ? today : today - 1;
    double cut = day * 86400.0 + 16 * 3600;
    long long last = -1;
    for(size_t i = 0; i < b.size(); i++) {
        double s = iso_secs(b.t[i]);
        double sod = s - std::floor(s / 86400.0) * 86400.0;
        if(s < cut && sod < 16 * 3600 && sod >= 9.5 * 3600) last = (long long)i;
    }
    if(last < 0) return Opt();
    double v = b.c[(size_t)last];
    return v > 0 ? Opt(v) : Opt();
}

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }

// (confirmed, how): the Alpaca SIP last trade or the recent 1 minute bars confirm a trade price ref
inline std::pair<bool, std::string> confirmed(double ref, const std::string &now, double epoch_now, const J &s,
                                              const J &sip, const Frame *bars1m) {
    double tol = fnum(attr_or(s, "flatten_confirm_tol_pct", J(5.0)), "tol") / 100;
    double max_age = sf(s, "ext_flatten_quote_max_age_sec");
    const J &sp0 = py_truthy(sip) ? sip : J::object();
    Opt sp = f(get(sp0, "price")), st = f(get(sp0, "time"));
    if(sp && *sp != 0.0 && st && epoch_now - *st <= max_age && std::fabs(*sp - ref) <= tol * ref)
        return {true, "the Alpaca SIP trade " + repr(*sp)};
    long long need = (long long)fnum(attr_or(s, "flatten_confirm_bars", J(3)), "need");
    if(need > 0 && bars1m && !bars1m->empty()) {
        double t = iso_secs(now);
        std::vector<size_t> recent;
        for(size_t i = 0; i < bars1m->size(); i++) {
            double x = iso_secs(bars1m->t[i]);
            if(x <= t && x >= t - (max_age + 60)) recent.push_back(i);
        }
        if((long long)recent.size() >= need && bars1m->has_volume) {
            bool ok = true;
            for(size_t k = recent.size() - (size_t)need; k < recent.size(); k++) {
                size_t i = recent[k];
                if(!(bars1m->v[i] > 0) || !(std::fabs(bars1m->c[i] - ref) <= tol * ref)) ok = false;
            }
            if(ok) return {true, std::to_string(need) + " recent bars near " + repr(ref)};
        }
    }
    return {false, ""};
}

inline FlattenPrice assess(const std::string &ticker, const std::string &now, const J &s, const J &quote_in,
                           const Frame *bars, Opt dry_price, Opt avg_cost, Opt epoch_now_in, Opt prior_close,
                           const J &sip, const Frame *bars1m) {
    double max_age = sf(s, "ext_flatten_quote_max_age_sec");
    double band = sf(s, "ext_flatten_bid_band_pct") / 100;
    double epoch_now = epoch_now_in ? *epoch_now_in : et_to_utc(iso_secs(now));
    const J &quote = py_truthy(quote_in) ? quote_in : J::object();
    Opt q_price = f(get(quote, "price")), q_time = f(get(quote, "time"));
    double tod = iso_secs(now) - std::floor(iso_secs(now) / 86400.0) * 86400.0;
    bool late = tod >= 16 * 3600 || tod < 9.5 * 3600;
    Opt prior = prior_close && *prior_close != 0.0 ? prior_close : Opt();
    if(!prior) { Opt c = late ? f(get(quote, "close")) : Opt(); if(c && *c != 0.0) prior = c; }
    if(!prior) { Opt pc = f(get(quote, "prev_close")); prior = pc; }
    Opt raw_bid = f(get(quote, "bid")), ask = f(get(quote, "ask"));
    double b_close = 0;
    std::string b_time;
    bool have_bars = bars && bars_last(*bars, b_close, b_time);
    Opt ref;
    std::string source = "none", when;
    bool stale = false;
    std::vector<std::string> notes;
    if(q_price && *q_price != 0.0 && q_time && epoch_now - *q_time <= max_age) {
        ref = q_price; source = "quote"; when = et_text(*q_time);
    } else if(have_bars && b_close != 0.0 && b_close == b_close && (iso_secs(now) - iso_secs(b_time)) <= max_age + 60) {
        ref = b_close; source = "bars"; when = b_time;
    } else if(have_bars && b_close != b_close && (iso_secs(now) - iso_secs(b_time)) <= max_age + 60) {
        ref = b_close; source = "bars"; when = b_time;               // a NaN close is truthy in Python
    } else if(dry_price && *dry_price != 0.0) {
        ref = *dry_price; source = "dry_run";
    } else {
        stale = true;
        if(have_bars && b_close != 0.0) { ref = b_close; source = "stale bars"; when = b_time; }
        else if(q_price && *q_price != 0.0) { ref = q_price; source = "stale quote"; when = q_time && *q_time != 0.0 ? et_text(*q_time) : ""; }
        else if(avg_cost && *avg_cost != 0.0) { ref = *avg_cost; source = "cost"; }
        notes.push_back("no fresh price: the flatten limit is from the " + source + " " + (ref ? repr(*ref) : std::string("None")) +
                        (when.empty() ? "" : " of " + when));
    }
    // anchor = max of the truthy ones of (ref, prior), else 0.0
    std::vector<double> ap;
    if(ref && *ref != 0.0) ap.push_back(*ref);
    if(prior && *prior != 0.0) ap.push_back(*prior);
    double anchor = 0.0;
    if(!ap.empty()) { anchor = ap[0]; for(double x : ap) if(x > anchor) anchor = x; }
    Opt floor = anchor != 0.0 ? Opt(anchor * (1 - band)) : Opt();
    bool suspect = false, real_drop = false, unconfirmed = false;
    if(ref && *ref != 0.0 && floor && *floor != 0.0 && !stale && *ref < *floor) {
        double drop = 1 - *ref / anchor;
        bool conf = true;
        std::string how;
        if(drop * 100 > fnum(attr_or(s, "flatten_confirm_drop_pct", J(25.0)), "drop")) {
            auto c = confirmed(*ref, now, epoch_now, s, sip, bars1m);
            conf = c.first;
            how = c.second;
        }
        bool book_low = ask && *ask != 0.0 && raw_bid && *raw_bid != 0.0 && *ask < *floor && *raw_bid < *floor && *raw_bid <= *ask;
        if(book_low && !conf) {
            suspect = unconfirmed = true;
            notes.push_back("unconfirmed extreme drop: the " + source + " trade " + repr(*ref) + " is " + fmt_0f(100 * drop) +
                            " % under " + repr(anchor) + " (no SIP trade or bars near it): held at the floor " +
                            repr(px(*floor)) + ", sell by hand if real");
        } else if(book_low) {
            real_drop = true;
            if(!how.empty()) notes.push_back("extreme drop confirmed by " + how);
            notes.push_back("real drop over " + fmt_g(sf(s, "ext_flatten_bid_band_pct")) + " %: the " + source + " trade " +
                            repr(*ref) + ", the bid " + repr(*raw_bid) + " and the ask " + repr(*ask) + " are under " +
                            repr(px(*floor)) + " (" + repr(anchor) + "): the anchor is the trade");
            anchor = *ref;
            floor = anchor * (1 - band);
        } else {
            suspect = true;
            notes.push_back("the " + source + " trade " + repr(*ref) + " is " + fmt_0f(100 * (1 - *ref / anchor)) + " % under " +
                            repr(anchor) + ": suspect, the floor " + repr(px(*floor)) + " stands");
        }
    }
    Opt bid;
    if(raw_bid && *raw_bid != 0.0 && *raw_bid > 0) {
        if(anchor != 0.0 && *raw_bid >= *floor) {
            double b = *raw_bid;
            Opt c1 = (stale || suspect) ? Opt() : ref;
            for(const Opt &x : {c1, ask})
                if(x && *x != 0.0 && *x > 0 && *x < b) b = *x;
            bid = b;
            if(b < *raw_bid) notes.push_back("bid " + repr(*raw_bid) + " is over the last / ask: capped at " + repr(b));
        } else if(anchor != 0.0) {
            notes.push_back("bid " + repr(*raw_bid) + " is " + fmt_0f(100 * (1 - *raw_bid / anchor)) + " % under " + repr(anchor) +
                            " (band " + py_str(attr(s, "ext_flatten_bid_band_pct")) + " %): not used");
        } else {
            notes.push_back("bid " + repr(*raw_bid) + " with no last trade or prior close to check it against: not used");
        }
    }
    FlattenPrice fp;
    fp.ticker = ticker; fp.reference = ref; fp.source = source; fp.stale = stale; fp.last_time = when; fp.bid = bid;
    fp.raw_bid = raw_bid; fp.prior_close = prior;
    fp.floor = floor && *floor != 0.0 ? Opt(px(*floor)) : Opt();
    std::string note;
    for(size_t i = 0; i < notes.size(); i++) note += (i ? "; " : "") + notes[i];
    fp.note = note; fp.suspect = suspect; fp.real_drop = real_drop; fp.unconfirmed = unconfirmed;
    fp.anchor = anchor != 0.0 ? Opt(anchor) : Opt();
    return fp;
}

// (limit, final) for ladder step `step` (0 = the first sell)
inline std::pair<Opt, bool> ladder_price(const FlattenPrice &fp, long long step, const J &s) {
    std::vector<double> steps;
    const J &lp = attr(s, "ext_flatten_ladder_pct");
    if(py_truthy(lp)) for(const auto &x : lp) steps.push_back(fnum(x, "step"));
    else steps.push_back(0);
    double slip = sf(s, "ext_flatten_slippage_pct");
    if(step < (long long)steps.size()) return {fp.step_price(steps[(size_t)step], slip), false};
    return {fp.final_price(sf(s, "ext_flatten_final_pct"), sf(s, "ext_flatten_final_cents"), slip,
                           steps.empty() ? 0.0 : steps.back()), true};
}

}  // namespace flatten_price
}  // namespace otr

#endif
