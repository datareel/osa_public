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

// hot.h: the news hot list (python/osa_news/osa_news/hot.py): new items rated explode / up_lot / down_lot / dumped
// about a liquid stock, story groups (a reworded copy of a hot entry's story is not a new entry), the closed-market
// queue (requeue: a fresh check at the open, or at 20:00 for the night session), read_hot, refilter, and the
// run probability of a queued entry (learn/priors.py score_entry).
//
//   $OSA_DATA/news/hot/hot_list.json   the entries of the last keep_hours, newest first (json.dump indent=1)
//   $OSA_DATA/news/hot/events.jsonl    hot / story_copy / requeued / checked lines
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_HOT_H
#define OSA_NEWS_HOT_HOT_H

#include <functional>

#include "calibrate.h"
#include "facts_cache.h"
#include "nh_py.h"
#include "movers.h"
#include "news_items.h"

namespace nh {

inline const std::vector<std::string> &RATINGS() {
    static const std::vector<std::string> v = {"explode", "up_lot", "up_little", "down_little", "down_lot", "dumped"};
    return v;
}
inline bool is_hot_rating(const std::string &r) { return in(r, {"explode", "up_lot", "down_lot", "dumped"}); }
inline bool is_up(const std::string &r) { return in(r, {"explode", "up_lot", "up_little"}); }
inline bool has_score(const std::string &r) { return in(r, {"explode", "up_lot", "up_little", "down_little", "down_lot", "dumped"}); }
inline int SCORE(const std::string &r) {
    if(r == "explode") return 3;
    if(r == "up_lot") return 2;
    if(r == "up_little") return 1;
    if(r == "down_little") return -1;
    if(r == "down_lot") return -2;
    if(r == "dumped") return -3;
    return 0;
}
inline std::string jstr(const J &v) { return v.is_string() ? v.get<std::string>() : std::string(); }
// d.get(k, dflt): the value when the key is there (None too), else dflt
inline J jget(const J &d, const char *k, const J &dflt) { return d.is_object() && d.contains(k) ? d.at(k) : dflt; }
// `x or ''` of a str value
inline std::string sor(const J &d, const char *k) { const J &v = get(d, k); return truthy(v) && v.is_string() ? v.get<std::string>() : (truthy(v) ? repr(v) : std::string()); }
// the rating after the check, else the rating
inline std::string rating_now(const J &e) { std::string r = sor(e, "rating_after"); return r.empty() ? sor(e, "rating") : r; }

inline J hot_defaults() {
    J d = J::object();
    d["enabled"] = true;
    d["ratings"] = J::array({"explode", "up_lot", "down_lot", "dumped"});
    d["min_conf"] = 0.5;
    d["max_age_min"] = 240;
    d["keep_hours"] = 24;
    d["min_price"] = 0.01;
    d["min_avg_volume"] = 300000;
    d["calibrated_conf"] = true;
    d["story_hours"] = 6;
    d["story_min_jaccard"] = 0.5;
    d["event_dedupe"] = true;
    // personal 12/07 (BTQ): a "little" up item about the company goes on the list too, as a reaction watch: the instant
    // check promotes it to up_lot when the stock moves on the news (react_move / react_volume in the check settings)
    d["react"] = true;
    d["react_ratings"] = J::array({"up_little"});
    d["react_rules"] = J::array({"contract / launch", "FDA filing / designation", "price target raised", "beat",
                                 "buyback / dividend", "regains compliance", "good words"});
    d["react_window_min"] = 60;
    // 12/08 premarket runner study (fix 6): a stock already moving (movers.h: up moving_min_day on the day with
    // moving_min_dollars traded this session, from the 1-minute trigger) gets its news on the list even when its
    // average volume is under min_avg_volume (CRE 140K, CIGL 231K, NTHI 208K, FRSX 16K were refused), an up rating
    // under min_conf needs only moving_min_conf, and a "little" item in moving_react_rules is a reaction watch from
    // now on (not only within react_window_min of publication; IMCC's release came after its move). The instant check
    // then promotes it when the stock is up on the day (check.h react_day_move).
    d["moving"] = true;
    d["moving_min_day"] = 0.10;
    d["moving_min_dollars"] = 50000;
    d["moving_min_conf"] = 0.2;
    d["moving_react_rules"] = J::array({"contract / launch", "FDA filing / designation", "price target raised", "beat",
                                        "buyback / dividend", "regains compliance", "good words", "no rule (neutral)"});
    return d;
}

// hot.load_settings: the defaults with the file's known keys (a file that is not an object raises, as in Python)
inline J load_settings(const std::string &data) {
    J out = hot_defaults();
    J doc;
    if(!try_load(join(hot_dir(data), "settings.json"), doc)) return out;
    if(!doc.is_object()) throw PyErr("AttributeError", "'" + std::string(doc.is_array() ? "list" : "object") + "' object has no attribute 'items'");
    for(auto it = doc.begin(); it != doc.end(); ++it) if(out.contains(it.key())) out[it.key()] = it.value();
    return out;
}

inline void write_hot_file(const std::string &path, const J &doc) { write_replace(path, dump_indent1(doc)); }

// hot.same_story
inline std::set<std::pair<std::string, std::string>> title_pairs(const std::string &title) {
    std::string t = osan::normalize_title(title);
    std::vector<std::string> w;
    size_t i = 0;
    while(i < t.size()) { size_t j = t.find(' ', i); if(j == std::string::npos) j = t.size(); if(j > i) w.push_back(t.substr(i, j - i)); i = j + 1; }
    std::set<std::pair<std::string, std::string>> out;
    for(size_t k = 0; k + 1 < w.size(); k++) out.insert({w[k], w[k + 1]});
    return out;
}
inline bool same_story(const std::string &a, const std::string &b, double min_jaccard = 0.5) {
    for(const std::string *t : {&a, &b}) {
        std::string n = osan::normalize_title(*t);
        size_t i = 0;
        while(i < n.size()) {
            size_t j = n.find(' ', i);
            if(j == std::string::npos) j = n.size();
            std::string w = n.substr(i, j - i);
            if(w == "correction" || w == "corrected" || w == "correcting") return false;
            i = j + 1;
        }
    }
    auto pa = title_pairs(a), pb = title_pairs(b);
    if(pa.empty() || pb.empty()) return false;
    size_t common = 0;
    for(auto &p : pa) common += pb.count(p);
    size_t uni = pa.size() + pb.size() - common;
    if(double(common) / double(uni) >= min_jaccard) return true;
    size_t mn = std::min(pa.size(), pb.size());
    return mn >= 3 && double(common) / double(mn) >= 0.8;
}

// hot.market_hours: 4:00-20:00 US Eastern on a weekday
inline bool market_hours(Tus ts) { Et t = et(ts); return t.wday < 5 && t.H >= 4 && t.H < 20; }

// hot.fresh_time: max(published or '', fresh_at or '')
inline std::string fresh_time(const J &e) { std::string p = sor(e, "published"), f = sor(e, "fresh_at"); return std::max(p, f); }

inline J read_items(const std::string &path, bool &ok) {
    J doc;
    ok = try_load(path, doc);
    if(!ok) return J::array();
    if(!doc.is_object()) throw PyErr("AttributeError", "'list' object has no attribute 'get'");
    J items = get(doc, "items");
    return truthy(items) ? items : J::array();
}

// hot.read_hot
inline std::vector<J> read_hot(const std::string &data, std::optional<double> max_age_min = std::nullopt,
                               const std::vector<std::string> *ratings = nullptr, bool up_only = false,
                               std::optional<Tus> now_ = std::nullopt) {
    bool ok;
    J entries = read_items(join(hot_dir(data), "hot_list.json"), ok);
    if(!ok) return {};
    Tus now = now_ ? *now_ : now_us();
    std::vector<J> out;
    for(auto &e : entries) {
        std::string rating = rating_now(e);
        if(ratings && !ratings->empty() && std::find(ratings->begin(), ratings->end(), rating) == ratings->end()) continue;
        if(up_only && !is_up(rating)) continue;
        if(max_age_min) {
            std::string ft = fresh_time(e);
            OptT ts = parse_iso(ft);
            if(!ts) continue;
            double age = secs(now - *ts);
            const J &fa = get(e, "fresh_at");
            bool fa_eq = fa.is_string() && fa.get<std::string>() == ft;
            if(age > *max_age_min * 60 || (age < 0 && fa_eq)) continue;
        }
        out.push_back(e);
    }
    return out;
}

// hot._merge_write: the entry replaced in what is on disk now; an entry no longer there is not written back
inline J merge_write(const std::string &path, const J &doc, const J *entry = nullptr) {
    J cur;
    if(try_load(path, cur)) {
        if(!cur.is_object() || !get(cur, "items").is_array()) cur = doc;
    } else cur = doc;
    if(entry) {
        J &items = cur["items"];
        bool found = false;
        for(auto &x : items) {
            if(x.is_object() && reg::truthy(J(true)) && otr::py_eq(get(x, "key"), get(*entry, "key"))) { x = *entry; found = true; break; }
        }
        if(!found) return cur;
        write_hot_file(path, cur);
    }
    return cur;
}

// ---- learn/priors.py score_entry (the run probability of a queued entry) ----
namespace priors {
inline std::string out_dir(const std::string &data) {
    std::string o = env("OSA_LEARN_OUT");
    return o.empty() ? join(data.empty() ? home() + "/osa_data" : data, "learn") : o;
}
struct Cache { std::mutex mu; std::map<std::string, std::pair<double, J>> m; };
inline Cache &cache() { static Cache c; return c; }
inline std::optional<J> priors_doc(const std::string &out) {
    std::string path = join(join(out, "priors"), "priors.json");
    auto mt = mtime(path);
    if(!mt) return std::nullopt;
    {
        std::lock_guard<std::mutex> g(cache().mu);
        auto it = cache().m.find(path);
        if(it != cache().m.end() && it->second.first == *mt) return it->second.second;
    }
    J doc;
    if(!try_load(path, doc)) return std::nullopt;
    std::lock_guard<std::mutex> g(cache().mu);
    cache().m[path] = {*mt, doc};
    return doc;
}
inline std::string bucket(const J &v, std::initializer_list<double> edges, std::initializer_list<const char *> labels) {
    if(v.is_null()) return "unknown";
    double x = fnum(v);
    auto l = labels.begin();
    for(double e : edges) { if(x < e) return *l; ++l; }
    return *(labels.end() - 1);
}
inline double logit(double p) { p = std::min(std::max(p, 1e-4), 1 - 1e-4); return std::log(p / (1 - p)); }
inline std::string price_bucket(double p) { return p < 1 ? "<1" : p < 5 ? "1-5" : p < 20 ? "5-20" : ">20"; }
// score_entry: P(run) of a hot-list entry, None (nullopt) before a learning run wrote the priors
inline std::optional<double> score_entry(const J &entry, const std::string &data) {
    auto doc = priors_doc(out_dir(data));
    if(!doc || !doc->is_object() || !truthy(get(*doc, "ran"))) return std::nullopt;
    const J &b = get(get(*doc, "base"), "ran");
    double base = truthy(b) ? fnum(b) : 0.0;
    if(!(base != 0)) base = 1e-3;
    J price = get(entry, "price");
    if(!truthy(price)) price = get(entry, "prev_close");
    if(!truthy(price)) price = get(entry, "last");
    J slot = get(entry, "pub_slot");
    if(!truthy(slot) && truthy(get(entry, "published"))) {
        OptT t = parse_iso(repr(entry["published"]));
        slot = J();
        if(t) { Et e = et(*t); slot = e.wday >= 5 ? J("weekend/holiday") : e.H >= 20 ? J("evening") : e.H < 4 ? J("overnight") : J(); }
    }
    J r = J::object();
    J rule = get(entry, "rule");
    if(!truthy(rule)) rule = get(entry, "rating_rule");
    r["rule"] = rule;
    J pb = get(entry, "price_bucket");
    r["price_bucket"] = truthy(pb) ? pb : (truthy(price) ? J(price_bucket(fnum(price))) : J());
    r["pub_slot"] = slot;
    r["prior_move_pct"] = get(entry, "prior_move_pct");
    r["n_stories"] = get(entry, "n_stories");
    r["float_shares"] = get(entry, "float_shares");
    r["short_float"] = get(entry, "short_float");
    r["market_cap"] = get(entry, "market_cap");
    auto blank = [](const J &v) { return v.is_null() || (v.is_string() && v.get<std::string>().empty()); };
    std::vector<std::pair<std::string, std::string>> used;     // dim name, the entry's value in it
    auto dimv = [&](const std::string &d) -> std::string {
        if(d == "rule") return truthy(r["rule"]) ? repr(r["rule"]) : "?";
        if(d == "price_bucket") return truthy(r["price_bucket"]) ? repr(r["price_bucket"]) : "unknown";
        if(d == "pub_slot") return truthy(r["pub_slot"]) ? repr(r["pub_slot"]) : "?";
        if(d == "prior_move") return bucket(r["prior_move_pct"], {-5, 5}, {"<=-5%", "-5..5%", ">=5%"});
        if(d == "n_stories") return bucket(r["n_stories"], {2, 4}, {"1", "2-3", "4+"});
        if(d == "float") { const J &f = r["float_shares"]; return bucket(truthy(f) ? J(fnum(f) / 1e6) : J(), {5, 20, 100}, {"<5M", "5-20M", "20-100M", ">=100M"}); }
        if(d == "short") return bucket(r["short_float"], {0.05, 0.15}, {"<5%", "5-15%", ">=15%"});
        if(d == "mcap") { const J &m = r["market_cap"]; return bucket(truthy(m) ? J(fnum(m) / 1e6) : J(), {50, 300, 2000}, {"<50M", "50-300M", "300M-2B", ">=2B"}); }
        return "?";
    };
    for(auto dk : std::vector<std::pair<const char *, const char *>>{{"rule", "rule"}, {"price_bucket", "price_bucket"}, {"pub_slot", "pub_slot"},
                                                                     {"prior_move", "prior_move_pct"}, {"n_stories", "n_stories"}, {"float", "float_shares"},
                                                                     {"short", "short_float"}, {"mcap", "market_cap"}})
        if(!blank(r[dk.second])) used.push_back({dk.first, ""});
    if(used.empty()) return std::nullopt;
    const J &tab = (*doc)["ran"];
    double z = logit(base);
    for(auto &u : used) {
        const J &d = get(tab, u.first);
        const J &cell = get(d, dimv(u.first));
        if(truthy(cell)) z += 0.5 * (logit(fnum(cell["p"])) - logit(base));
    }
    return reg::py_round(1 / (1 + std::exp(-z)), 4);
}
}  // namespace priors

inline J run_probability(const J &entry, const std::string &data) {
    try {
        auto p = priors::score_entry(entry, data);
        return p ? J(*p) : J();
    } catch(const std::exception &e) {
        log_warn("run probability of " + sget(entry, "symbol") + " failed: " + e.what());
        return J();
    }
}

// check.store's twin lives in check.h; requeue takes the check as a function: entry -> the check result stored on it
using StoreCheck = std::function<void(J &entry)>;

// hot.requeue
inline std::vector<J> requeue(const std::string &data, Tus now, const std::function<bool(Tus)> &market_open, double days,
                              const StoreCheck *checker, std::optional<Tus> fresh_at, const std::vector<std::string> *ratings,
                              const std::string &stage, std::optional<double> budget_sec, const std::function<void()> &beat,
                              bool *complete) {
    std::string path = join(hot_dir(data), "hot_list.json");
    if(complete) *complete = true;
    J doc;
    if(!try_load(path, doc)) return {};
    if(!doc.is_object()) throw PyErr("AttributeError", "'list' object has no attribute 'get'");
    Tus fresh_dt = fresh_at ? *fresh_at : now;
    std::string oldest = iso(now - (Tus)std::llround(days * 86400.0 * 1e6));
    double start = mono();
    std::vector<J> done;
    J items = get(doc, "items");
    if(!truthy(items)) items = J::array();
    for(J e : items) {
        OptT seen = parse_iso(get(e, "seen"));
        bool again = stage == "open" && get(e, "requeued_for") == J("night");
        if(!seen || (truthy(get(e, "requeued_at")) && !again) || iso(*seen) < oldest || market_open(*seen)) continue;
        if(budget_sec && mono() - start >= *budget_sec) {
            if(complete) *complete = false;
            break;
        }
        if(checker) {
            try { (*checker)(e); }
            catch(const std::exception &err) { log_warn(sget(e, "symbol") + ": open check failed: " + err.what()); }
        }
        e["requeued_at"] = iso(now);
        e["requeued_for"] = stage;
        e["run_prob"] = run_probability(e, data);
        std::string rnow = rating_now(e);
        if(!truthy(get(e, "rating_after"))) rnow = repr(e.at("rating"));
        bool fresh = ratings ? std::find(ratings->begin(), ratings->end(), rnow) != ratings->end() : is_hot_rating(rnow);
        if(fresh) {
            e["fresh_at"] = iso(fresh_dt);
            done.push_back(e);
            J ev = J::object();
            ev["event"] = "requeued";
            ev["key"] = e.at("key");
            ev["symbol"] = e.at("symbol");
            ev["rating"] = e.at("rating");
            ev["rating_after"] = get(e, "rating_after");
            ev["published"] = e.at("published");
            ev["fresh_at"] = e["fresh_at"];
            ev["stage"] = stage;
            append_line(join(hot_dir(data), "events.jsonl"), dumps(ev));
        } else if(e.contains("fresh_at")) e.erase("fresh_at");
        merge_write(path, doc, &e);
        if(beat) { try { beat(); } catch(...) {} }
    }
    if(!done.empty()) {
        doc = merge_write(path, doc);
        std::vector<J> v(doc["items"].begin(), doc["items"].end());
        std::stable_sort(v.begin(), v.end(), [](const J &a, const J &b) { return fresh_time(a) > fresh_time(b); });
        doc["items"] = J(v);
        write_hot_file(path, doc);
    }
    return done;
}

// HotList
class HotList {
 public:
    HotList(std::string data, Facts &facts) : data_(std::move(data)), facts_(facts) { settings = load_settings(data_); }
    J settings;
    std::optional<std::map<std::string, double>> cal;          // calibrated confidences, read once (None: not yet)
    std::function<Tus()> clock = now_us;
    Facts &facts() { return facts_; }
    const std::string &data() const { return data_; }

    bool queued(const J &e, Tus now) const {
        OptT seen = parse_iso(get(e, "seen"));
        return seen && (!truthy(get(e, "requeued_at")) || get(e, "requeued_for") == J("night")) && !market_hours(*seen) &&
               *seen >= now - 7LL * 86400 * 1000000;
    }

    // (entry or None, why not)
    std::pair<std::optional<J>, std::string> qualify(const J &item, const std::string &symbol, Tus now) {
        const J &s = settings;
        auto in_list = [](const J &list, const J &v) { if(!list.is_array()) return false; for(auto &x : list) if(otr::py_eq(x, v)) return true; return false; };
        bool react = false;
        std::optional<J> mv;
        if(truthy(jget(s, "moving", true)))
            mv = movers::moving(data_, symbol, fnum(jget(s, "moving_min_day", J(0.10))), fnum(jget(s, "moving_min_dollars", J(50000))));
        const J &react_rules = mv ? s["moving_react_rules"] : s["react_rules"];
        if(!in_list(s["ratings"], get(item, "rating"))) {
            if(!(truthy(s["react"]) && in_list(s["react_ratings"], get(item, "rating")) && in_list(react_rules, get(item, "rating_rule"))))
                return {std::nullopt, "not a hot rating"};
            react = true;
        }
        J subs = get(item, "subjects");
        if(subs.is_null()) {
            osan::Companies &co = companies();
            subs = osan::subjects(item, co);
        }
        if(!in_list(subs, J(symbol))) return {std::nullopt, "not about this company (only mentioned)"};
        std::string company = facts_.company(symbol);
        osan::RateFor rf = osan::rate_for(item, symbol, company);
        if(react) {
            if(!(in_list(s["react_ratings"], J(rf.rating)) && in_list(react_rules, J(rf.rule))))
                return {std::nullopt, rf.rule + ": the rating is about another company in the item"};
        } else if(!in_list(s["ratings"], J(rf.rating))) return {std::nullopt, rf.rule + ": the rating is about another company in the item"};
        double conf = truthy(rf.conf) ? fnum(rf.conf) : 0.0;
        J confj = conf;
        if(truthy(s["calibrated_conf"])) {
            if(!cal) cal = calib::calibrated_conf(data_);
            auto it = cal->find(rf.rule);
            if(it != cal->end()) { conf = it->second; confj = conf; }
        }
        double min_conf = mv ? std::min(fnum(s["min_conf"]), fnum(jget(s, "moving_min_conf", J(0.2)))) : fnum(s["min_conf"]);
        if(!react && conf < min_conf) return {std::nullopt, "confidence " + repr(confj) + " < " + repr(mv ? J(min_conf) : s["min_conf"])};
        OptT published = parse_iso(get(item, "time"));
        OptT seen = parse_iso(get(item, "fetched"));
        Tus seen_t = seen ? *seen : now;
        if(!published || secs(seen_t - *published) > fnum(s["max_age_min"]) * 60) return {std::nullopt, "old news"};
        // a reaction watch is only worth it while the reaction can still be measured
        if(react && !mv && secs(now - *published) > fnum(s["react_window_min"]) * 60) return {std::nullopt, "old news for a reaction watch"};
        J f = facts_.get(symbol);
        J price = get(f, "price"), avg = get(f, "avg_volume");
        if(!price.is_null() && fnum(price) < fnum(s["min_price"])) return {std::nullopt, "price " + repr(price) + " < " + repr(s["min_price"])};
        if(!mv && !avg.is_null() && fnum(avg) < fnum(s["min_avg_volume"])) return {std::nullopt, "average volume " + fmt("%.0f", fnum(avg)) + " < " + repr(s["min_avg_volume"])};
        std::string liquidity = mv ? "moving" : price.is_null() && avg.is_null() ? "unknown" : "ok";
        J e = J::object();
        e["key"] = repr(item.at("id")) + ":" + symbol;
        e["id"] = item.at("id");
        e["symbol"] = symbol;
        e["rating"] = rf.rating;
        e["rule"] = rf.rule;
        e["conf"] = get(item, "rating_conf");
        e["score"] = SCORE(rf.rating);
        e["title"] = jget(item, "title", "");
        e["url"] = jget(item, "url", "");
        e["publisher"] = jget(item, "publisher", "");
        e["apis"] = truthy(get(item, "apis")) ? item["apis"] : J::array();
        e["kind"] = jget(item, "kind", "");
        e["tags"] = truthy(get(item, "tags")) ? item["tags"] : J::array();
        e["published"] = iso(*published);
        e["seen"] = iso(seen_t);
        e["rated"] = iso(now);
        e["liquidity"] = liquidity;
        e["price"] = price;
        e["avg_volume"] = avg;
        e["float_shares"] = get(f, "float_shares");
        e["market_cap"] = get(f, "market_cap");
        e["check"] = J();
        if(mv) e["moving"] = *mv;
        if(react) {
            Tus from = mv ? std::max(*published, now) : *published;     // a mover: the watch runs from now
            e["react"] = true;
            e["react_until"] = iso(from + (Tus)std::llround(fnum(s["react_window_min"]) * 60e6));
        }
        return {e, ""};
    }

    // add: the hot ones of these items onto the list; the new entries
    std::vector<J> add(const J &items) {
        if(!truthy(jget(settings, "enabled", true))) return {};
        Tus now = clock();
        std::vector<J> fresh;
        if(items.is_array())
            for(auto &item : items) {
                const J &syms = get(item, "symbols");
                if(!truthy(syms)) continue;
                for(auto &sym : syms) {
                    auto q = qualify(item, sym.is_string() ? sym.get<std::string>() : repr(sym), now);
                    if(q.first) fresh.push_back(*q.first);
                }
            }
        if(fresh.empty()) return {};
        makedirs(hot_dir(data_));
        std::string path = join(hot_dir(data_), "hot_list.json");
        bool ok;
        J entries_j = read_items(path, ok);
        std::vector<J> entries(entries_j.begin(), entries_j.end());
        std::set<std::string> known;
        std::vector<J> knownj;
        for(auto &e : entries) knownj.push_back(get(e, "key"));
        auto is_known = [&](const J &k) { for(auto &x : knownj) if(otr::py_eq(x, k)) return true; return false; };
        std::vector<J> nw;
        for(auto &e : fresh) if(!is_known(e["key"])) { knownj.push_back(e["key"]); nw.push_back(e); }
        std::vector<std::pair<J, J>> copies;
        nw = story_copies(nw, entries, copies);
        if(nw.empty() && copies.empty()) return {};
        std::string cutoff = iso(now - (Tus)std::llround(fnum(settings["keep_hours"]) * 3600.0 * 1e6));
        std::vector<J> all;
        for(auto &e : nw) all.push_back(e);
        for(auto &e : entries) all.push_back(e);
        std::vector<J> keep;
        for(auto &e : all) if(fresh_time(e) >= cutoff || queued(e, now)) keep.push_back(e);
        std::stable_sort(keep.begin(), keep.end(), [](const J &a, const J &b) { return sor(a, "published") > sor(b, "published"); });
        J doc = J::object();
        doc["updated"] = iso(now);
        doc["items"] = J(keep);
        write_hot_file(path, doc);
        std::string ev;
        for(auto &c : copies) {
            const J &e = c.first;
            J l = J::object();
            l["event"] = "story_copy"; l["key"] = e["key"]; l["symbol"] = e["symbol"]; l["of"] = c.second["key"];
            l["rating"] = e["rating"]; l["published"] = e["published"]; l["title"] = head(jstr(e["title"]), 200);
            ev += dumps(l) + "\n";
        }
        for(auto &e : nw) {
            Tus pub = *parse_iso(e["published"]), seen = *parse_iso(e["seen"]);
            J l = J::object();
            l["event"] = "hot"; l["key"] = e["key"]; l["symbol"] = e["symbol"]; l["rating"] = e["rating"]; l["rule"] = e["rule"];
            l["published"] = e["published"]; l["seen"] = e["seen"]; l["rated"] = e["rated"];
            l["seen_sec"] = reg::py_round(secs(seen - pub), 1);
            l["rated_sec"] = reg::py_round(secs(now - pub), 1);
            ev += dumps(l) + "\n";
        }
        if(!write_text(join(hot_dir(data_), "events.jsonl"), ev, true)) throw PyErr("OSError", "events.jsonl not written");
        for(auto &c : copies)
            log_info("story copy " + repr(c.first["symbol"]) + " " + repr(c.first["rating"]) + " of " + repr(c.second["key"]) + ": " + head(jstr(c.first["title"]), 100));
        for(auto &e : nw)
            log_info("HOT " + repr(e["symbol"]) + " " + repr(e["rating"]) + " (" + repr(e["rule"]) + ", " + repr(e["liquidity"]) + "): " + head(jstr(e["title"]), 100));
        return nw;
    }

    // hot._story_copies: the new stories; copies get their first entry (changed in place: in entries or in new)
    std::vector<J> story_copies(std::vector<J> &nw, std::vector<J> &entries, std::vector<std::pair<J, J>> &copies) {
        J sh = get(settings, "story_hours");
        double hours = truthy(sh) ? fnum(sh) : 0.0;
        if(hours <= 0) return nw;
        J sj = get(settings, "story_min_jaccard");
        double thr = truthy(sj) ? fnum(sj) : 0.5;
        bool event_dedupe = truthy(jget(settings, "event_dedupe", true));
        std::vector<size_t> order(nw.size());
        for(size_t i = 0; i < nw.size(); i++) order[i] = i;
        std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return sor(nw[a], "published") < sor(nw[b], "published"); });
        std::vector<size_t> kept;
        for(size_t ix : order) {
            J &e = nw[ix];
            OptT pub = parse_iso(get(e, "published"));
            J *first = nullptr;
            std::vector<J *> pool;
            for(size_t k : kept) pool.push_back(&nw[k]);
            for(auto &o : entries) pool.push_back(&o);
            int escore = e["score"].get<int>();
            for(J *o : pool) {
                if(!otr::py_eq(get(*o, "symbol"), e["symbol"])) continue;
                std::string ora = get(*o, "rating").is_string() ? (*o)["rating"].get<std::string>() : "";
                int os_ = has_score(ora) ? SCORE(ora) : 0;
                if((os_ > 0) != (escore > 0)) continue;
                if(std::abs(escore) > std::abs(os_)) continue;
                OptT opub = parse_iso(get(*o, "published"));
                if(!pub || !opub || std::fabs(secs(*pub - *opub)) > hours * 3600) continue;
                if(same_story(jstr(jget(*o, "title", "")), jstr(jget(e, "title", "")), thr)) { first = o; break; }
                // event_dedupe (SIP review 12/07 rank 10): one event per symbol + catalyst type (the rating rule) + ET
                // day, whatever the article id or headline (the same FDA approval from Benzinga, the wire and email)
                std::string erule = jstr(jget(e, "rule", "")), orule = jstr(jget(*o, "rule", ""));
                if(event_dedupe && !erule.empty() && erule == orule && et_day(*pub) == et_day(*opub)) { first = o; break; }
            }
            if(!first) { kept.push_back(ix); continue; }
            if(!first->contains("copy_keys")) (*first)["copy_keys"] = J::array();
            J &seen_keys = (*first)["copy_keys"];
            bool had = false;
            for(auto &k : seen_keys) if(otr::py_eq(k, e["key"])) had = true;
            if(had) continue;
            seen_keys.push_back(e["key"]);
            (*first)["copies"] = (long)seen_keys.size();
            std::set<std::string> apis;
            for(auto &a : or_list(get(*first, "apis"))) apis.insert(repr(a));
            for(auto &a : or_list(get(e, "apis"))) apis.insert(repr(a));
            J al = J::array();
            for(auto &a : apis) al.push_back(a);
            (*first)["apis"] = al;
            copies.push_back({e, *first});
        }
        std::sort(kept.begin(), kept.end());
        std::vector<J> out;
        for(size_t k : kept) out.push_back(nw[k]);
        // the first entries that are new stories carry their copies' counts (changed in place above)
        return out;
    }

    osan::Companies &companies() {
        if(!companies_) companies_ = std::make_unique<osan::Companies>(data_);
        return *companies_;
    }

 private:
    std::string data_;
    Facts &facts_;
    std::unique_ptr<osan::Companies> companies_;
};

// hot.refilter: the hot entries whose ticker is not the item's subject (removed with apply)
inline std::vector<J> refilter(const std::string &data, bool apply) {
    std::string path = join(hot_dir(data), "hot_list.json");
    J doc;
    if(!try_load(path, doc)) return {};
    osan::Companies co(data);
    std::vector<J> out;
    J keep = J::array();
    J items = get(doc, "items");
    for(auto &e : or_list(items)) {
        J item = J::object();
        item["symbols"] = J::array({e.at("symbol")});
        item["title"] = jget(e, "title", "");
        item["kind"] = get(e, "kind");
        item["apis"] = or_list(get(e, "apis"));
        J subs = osan::subjects(item, co);
        bool mine = false;
        for(auto &s : subs) if(otr::py_eq(s, e.at("symbol"))) mine = true;
        if(mine) keep.push_back(e); else out.push_back(e);
    }
    if(apply && !out.empty()) { doc["items"] = keep; write_hot_file(path, doc); }
    return out;
}

}  // namespace nh

#endif
