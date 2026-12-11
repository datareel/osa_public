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

// calibrate.h: the news rating calibration (python/osa_news/osa_news/calibrate.py): how often each rating and each
// rule was right about the price move of the item's reaction day, the rules' calibrated confidences
// (news/calibration/calibration.json + report.txt) and calibrated_conf() for the hot list. Daily bars come from Yahoo
// through the yfinance child (the daily fetch is passed in), cached in news/calibration/daily.json.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_CALIBRATE_H
#define OSA_NEWS_HOT_CALIBRATE_H

#include <fcntl.h>
#include <sys/file.h>

#include <algorithm>
#include <functional>
#include <tuple>

#include "exact_mean.h"
#include "facts_cache.h"
#include "nh_py.h"
#include "news_items.h"

namespace nh {
namespace calib {

struct Bar { std::string day; double o, h, l, c; };
using Bars = std::vector<Bar>;
// fetch(symbols, start, end, deadline (mono, 0 = none)) -> {symbol: bars}
using DailyFetch = std::function<std::map<std::string, Bars>(const std::vector<std::string> &, const std::string &,
                                                             const std::string &, double)>;

inline const std::vector<std::string> &ORDER() {
    static const std::vector<std::string> v = {"explode", "up_lot", "up_little", "down_little", "down_lot", "dumped"};
    return v;
}
inline int SIGN(const std::string &r) {
    if(r == "explode" || r == "up_lot" || r == "up_little") return 1;
    if(r == "down_little" || r == "down_lot" || r == "dumped") return -1;
    return 0;
}
const int PRIOR_WEIGHT = 10, MIN_N = 20;

inline std::string cal_dir(const std::string &data) { return join(news_root(data), "calibration"); }

struct Move { std::string day; double close, high, low; std::optional<double> next; std::string symbol, rating, rule; double conf; bool hit, dir; };

inline bool hit(const std::string &r, const Move &m) {
    if(r == "explode") return m.high >= 0.15;
    if(r == "up_lot") return m.high >= 0.05 && m.close > 0;
    if(r == "up_little") return m.close > 0;
    if(r == "down_little") return m.close < 0;
    if(r == "down_lot") return m.low <= -0.05 && m.close < 0;
    if(r == "dumped") return m.low <= -0.15;
    return false;
}

// calibrate.reaction: the item's reaction day against the close before it
inline std::optional<Move> reaction(const Bars &bars, Tus published) {
    Et t = et(published);
    std::string first = (t.H < 16) ? day_str(t.dn) : day_str(t.dn + 1);
    size_t k = bars.size();
    for(size_t i = 0; i < bars.size(); i++) if(bars[i].day >= first) { k = i; break; }
    if(k == bars.size() || k == 0) return std::nullopt;
    double base = bars[k - 1].c;
    if(!(base != 0) || base <= 0) return std::nullopt;
    const Bar &d = bars[k];
    Move m;
    m.day = d.day;
    m.close = d.c / base - 1;
    m.high = d.h / base - 1;
    m.low = d.l / base - 1;
    if(k + 1 < bars.size()) m.next = bars[k + 1].c / base - 1;
    return m;
}

struct Item { std::string id; bool has_id = false; std::string time, rating, rule; double conf; std::vector<std::string> subjects; };

// calibrate.load_items: the store's rated items from start to end (inclusive) with their subjects
inline std::vector<Item> load_items(const std::string &data, const std::string &start, const std::string &end) {
    std::string root = store_root(data);
    std::vector<std::string> days;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec)) {
        std::string n = e.path().filename().string();
        if(n.empty() || n[0] == '.') continue;
        if(exists(join(join(root, n), "news.jsonl"))) days.push_back(n);
    }
    std::sort(days.begin(), days.end());
    std::vector<Item> out;
    std::unique_ptr<osan::Companies> companies;
    for(auto &day : days) {
        if((!start.empty() && day < start) || (!end.empty() && day > end)) continue;
        std::ifstream in(join(join(root, day), "news.jsonl"), std::ios::binary);
        std::string line;
        while(std::getline(in, line)) {
            J i;
            try { i = loads(line); } catch(const std::exception &) { continue; }
            if(!i.is_object()) continue;
            const J &r = get(i, "rating");
            if(!r.is_string() || !SIGN(r.get<std::string>())) continue;
            if(!truthy(get(i, "time"))) continue;
            J subs = get(i, "subjects");
            if(subs.is_null()) {
                if(!companies) companies = std::make_unique<osan::Companies>(data);
                subs = osan::subjects(i, *companies);
            }
            if(!truthy(subs)) continue;
            Item it;
            it.has_id = i.contains("id") && !i["id"].is_null();
            it.id = it.has_id ? repr(i["id"]) : "";
            it.time = repr(i["time"]);
            it.rating = r.get<std::string>();
            it.rule = str_or(i, "rating_rule");
            const J &c = get(i, "rating_conf");
            it.conf = truthy(c) ? fnum(c) : 0.0;
            for(auto &s : subs) it.subjects.push_back(s.is_string() ? s.get<std::string>() : repr(s));
            out.push_back(std::move(it));
        }
    }
    return out;
}

// DailyCache: news/calibration/daily.json, each symbol's daily bars; read again only for days after its last bar
class DailyCache {
 public:
    DailyCache(const std::string &data, DailyFetch fetch, const std::string &today, double deadline)
        : path_(join(cal_dir(data), "daily.json")), fetch_(std::move(fetch)), today_(today), deadline_(deadline) {
        J doc;
        if(try_load(path_, doc) && doc.is_object()) {
            try {
                for(auto it = doc.begin(); it != doc.end(); ++it) {
                    Bars b;
                    for(auto &r : it.value()) b.push_back({repr(r[0]), fnum(r[1]), fnum(r[2]), fnum(r[3]), fnum(r[4])});
                    order_.push_back(it.key());
                    bars_[it.key()] = b;
                }
            } catch(const std::exception &) { bars_.clear(); order_.clear(); }
        }
    }
    std::map<std::string, Bars> get(const std::vector<std::string> &symbols, const std::string &start) {
        std::string end = day_str(day_num(today_) + 1);
        std::vector<std::string> stale;
        std::set<std::string> uniq(symbols.begin(), symbols.end());
        std::string lc = last_closed();
        for(auto &s : uniq) {
            auto it = bars_.find(s);
            if(it == bars_.end()) { stale.push_back(s); continue; }
            if(it->second.empty()) throw PyErr("IndexError", "list index out of range");
            if(it->second.front().day > start || it->second.back().day < lc) stale.push_back(s);
        }
        if(!stale.empty()) {
            auto got = fetch_(stale, start, end, deadline_);
            for(auto &kv : got) {
                std::map<std::string, Bar> m;
                for(auto &b : bars_[kv.first]) m[b.day] = b;
                if(!std::count(order_.begin(), order_.end(), kv.first)) order_.push_back(kv.first);
                for(auto &r : kv.second) if(r.day < today_ || closed_today()) m[r.day] = r;
                Bars out;
                for(auto &x : m) out.push_back(x.second);    // sorted tuples: by day (one bar a day)
                bars_[kv.first] = out;
            }
            save();
        }
        std::map<std::string, Bars> out;
        for(auto &s : symbols) { auto it = bars_.find(s); out[s] = it == bars_.end() ? Bars() : it->second; }
        return out;
    }
    // datetime.now(ET): the real clock (a test's fake clock is not Python's here either)
    bool closed_today() const {
        Tus real = std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
        Et e = et(real);
        return e.H * 60 + e.M >= 16 * 60 + 30;
    }
    std::string last_closed() const {
        long long d = day_num(today_);
        if(!closed_today()) d -= 1;
        while(weekday_of_day(d) >= 5) d -= 1;
        return day_str(d);
    }
    void save() {
        makedirs(fs::path(path_).parent_path().string());
        J doc = J::object();
        for(auto &s : order_) {
            J rows = J::array();
            for(auto &b : bars_[s]) rows.push_back(J::array({b.day, b.o, b.h, b.l, b.c}));
            doc[s] = rows;
        }
        write_replace(path_, dumps(doc));
    }

 private:
    std::string path_;
    DailyFetch fetch_;
    std::string today_;
    double deadline_;
    std::vector<std::string> order_;
    std::map<std::string, Bars> bars_;
};

inline J summary(const std::vector<const Move *> &ms) {
    J o = J::object();
    o["n"] = (int)ms.size();
    if(ms.empty()) { for(auto k : {"hit", "direction", "mean_close", "median_close", "mean_high", "mean_low"}) o[k] = J(); return o; }
    long hits = 0, dirs = 0;
    std::vector<double> closes, highs, lows;
    for(auto *m : ms) { hits += m->hit; dirs += m->dir; closes.push_back(m->close); highs.push_back(m->high); lows.push_back(m->low); }
    o["hit"] = reg::py_round(double(hits) / double(ms.size()), 3);
    o["direction"] = reg::py_round(double(dirs) / double(ms.size()), 3);
    o["mean_close"] = reg::py_round(exact_mean(closes), 4);
    std::vector<double> sc = closes;
    std::sort(sc.begin(), sc.end());
    size_t n = sc.size();
    double med = n % 2 ? sc[n / 2] : (sc[n / 2 - 1] + sc[n / 2]) / 2;
    o["median_close"] = reg::py_round(med, 4);
    o["mean_high"] = reg::py_round(exact_mean(highs), 4);
    o["mean_low"] = reg::py_round(exact_mean(lows), 4);
    return o;
}

inline std::string pctv(const J &v) { return v.is_null() ? std::string() : fmt("%+.1f", fnum(v) * 100) + "%"; }
// f"{text:<w}" / f"{text:>w}" (code points)
inline std::string ljust(const std::string &s, size_t w) { size_t n = ulen(s); return n >= w ? s : s + std::string(w - n, ' '); }
inline std::string rjust(const std::string &s, size_t w) { size_t n = ulen(s); return n >= w ? s : std::string(w - n, ' ') + s; }

inline std::string report(const J &doc) {
    std::vector<std::string> L;
    L.push_back("News rating calibration " + repr(doc["from"]) + " to " + repr(doc["to"]) + ": " + repr(doc["measured"]) +
                " item-stock pairs measured (" + repr(doc["items"]) + " items with a subject)");
    L.push_back("");
    L.push_back(ljust("rating", 12) + " " + rjust("n", 6) + " " + rjust("right", 7) + " " + rjust("dir ok", 7) + " " +
                rjust("close", 8) + " " + rjust("median", 8) + " " + rjust("high", 8) + " " + rjust("low", 8));
    for(auto &r : ORDER()) {
        J s = get(doc["ratings"], r);
        if(!s.is_object()) s = J::object();
        if(!truthy(get(s, "n"))) { L.push_back(ljust(r, 12) + " " + rjust("0", 6)); continue; }
        L.push_back(ljust(r, 12) + " " + rjust(repr(s["n"]), 6) + " " + rjust(fmt("%.0f", fnum(s["hit"]) * 100), 6) + "% " +
                    rjust(fmt("%.0f", fnum(s["direction"]) * 100), 6) + "% " + rjust(pctv(s["mean_close"]), 8) + " " +
                    rjust(pctv(s["median_close"]), 8) + " " + rjust(pctv(s["mean_high"]), 8) + " " + rjust(pctv(s["mean_low"]), 8));
    }
    L.push_back("");
    L.push_back(ljust("rule", 28) + " " + ljust("rating", 12) + " " + rjust("n", 5) + " " + rjust("right", 6) + " " +
                rjust("conf", 5) + " " + rjust("calibrated", 10) + " " + rjust("close", 8));
    std::vector<std::pair<std::string, J>> rules;
    for(auto it = doc["rules"].begin(); it != doc["rules"].end(); ++it) rules.emplace_back(it.key(), it.value());
    auto idx = [](const std::string &r) { auto &o = ORDER(); return size_t(std::find(o.begin(), o.end(), r) - o.begin()); };
    std::stable_sort(rules.begin(), rules.end(), [&](const auto &a, const auto &b) {
        size_t ia = idx(repr(a.second["rating"])), ib = idx(repr(b.second["rating"]));
        if(ia != ib) return ia < ib;
        return a.second["n"].template get<long>() > b.second["n"].template get<long>();
    });
    for(auto &kv : rules) {
        const J &s = kv.second;
        std::string cal = s["conf_cal"].is_null() ? "" : fmt("%.2f", fnum(s["conf_cal"]));
        L.push_back(ljust(head(kv.first, 28), 28) + " " + ljust(repr(s["rating"]), 12) + " " + rjust(repr(s["n"]), 5) + " " +
                    rjust(fmt("%.0f", fnum(s["hit"]) * 100), 5) + "% " + rjust(fmt("%.2f", fnum(s["conf"])), 5) + " " +
                    rjust(cal, 10) + " " + rjust(pctv(s["mean_close"]), 8));
    }
    L.push_back("");
    L.push_back("right: the rating's own test (explode: high +15%; up_lot: high +5% and close up; up/down_little: the "
                "close's direction; down_lot: low -5% and close down; dumped: low -15%), on the reaction day against "
                "the close before it. dir ok: the close moved the rating's way.");
    L.push_back("");
    std::string out;
    for(size_t i = 0; i < L.size(); i++) { if(i) out += "\n"; out += L[i]; }
    return out;
}

struct CalibrateBusy : std::runtime_error { using std::runtime_error::runtime_error; };

struct Options {
    int days = 90, min_n = MIN_N, max_symbols = 3000;
    double max_minutes = 20;
    std::string today;                  // '' = today in US Eastern
    bool write = true;
    DailyFetch fetch;
};

inline J calibrate(const std::string &data, const Options &o) {
    makedirs(cal_dir(data));
    int lock = ::open(join(cal_dir(data), "calibrate.lock").c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if(lock < 0 || ::flock(lock, LOCK_EX | LOCK_NB) != 0) {
        if(lock >= 0) ::close(lock);
        throw CalibrateBusy("another calibrate run is running (news/calibration/calibrate.lock)");
    }
    struct Closer { int fd; ~Closer() { ::close(fd); } } closer{lock};
    std::string today = o.today.empty() ? et_day(now_us()) : o.today;
    std::string start = day_str(day_num(today) - o.days);
    auto items = load_items(data, start, today);
    std::vector<std::pair<const Item *, std::string>> pairs;
    for(auto &i : items) for(auto &s : i.subjects) pairs.emplace_back(&i, s);
    DailyCache cache(data, o.fetch, today, o.max_minutes ? mono() + o.max_minutes * 60 : 0);
    std::string bar_start = day_str(day_num(start) - 7);
    std::map<std::string, long> counts;
    for(auto &p : pairs) counts[p.second] += 1;
    std::vector<std::string> wanted;
    for(auto &kv : counts) wanted.push_back(kv.first);
    if(o.max_symbols) {
        std::stable_sort(wanted.begin(), wanted.end(), [&](const std::string &a, const std::string &b) {
            if(counts[a] != counts[b]) return counts[a] > counts[b];
            return a < b;
        });
        if(wanted.size() > (size_t)o.max_symbols) wanted.resize(size_t(o.max_symbols));
    }
    std::set<std::string> wset(wanted.begin(), wanted.end());
    std::vector<std::pair<const Item *, std::string>> kept;
    for(auto &p : pairs) if(wset.count(p.second)) kept.push_back(p);
    std::sort(wanted.begin(), wanted.end());
    std::map<std::string, Bars> bars;
    if(!kept.empty()) bars = cache.get(wanted, bar_start);
    std::vector<Move> measured;
    std::set<std::pair<std::string, std::string>> seen;
    for(auto &p : kept) {
        const Item &i = *p.first;
        OptT pub = parse_iso(i.time);
        std::string idk = i.has_id ? "1" + i.id : "0";
        if(!pub || seen.count({idk, p.second})) continue;
        auto it = bars.find(p.second);
        auto m = reaction(it == bars.end() ? Bars() : it->second, *pub);
        if(!m) continue;
        seen.insert({idk, p.second});
        m->symbol = p.second;
        m->rating = i.rating;
        m->rule = i.rule;
        m->conf = i.conf;
        m->hit = hit(i.rating, *m);
        m->dir = (m->close * SIGN(i.rating)) > 0;
        measured.push_back(*m);
    }
    J ratings = J::object();
    for(auto &r : ORDER()) {
        std::vector<const Move *> ms;
        for(auto &m : measured) if(m.rating == r) ms.push_back(&m);
        ratings[r] = summary(ms);
    }
    std::set<std::string> rule_names;
    for(auto &m : measured) rule_names.insert(m.rule);
    J rules = J::object();
    for(auto &rule : rule_names) {
        std::vector<const Move *> ms;
        std::vector<double> confs;
        long hits = 0;
        for(auto &m : measured) if(m.rule == rule) { ms.push_back(&m); confs.push_back(m.conf); hits += m.hit; }
        J out = summary(ms);
        double prior = exact_mean(confs);
        out["rating"] = ms[0]->rating;
        out["conf"] = reg::py_round(prior, 2);
        out["conf_cal"] = (long)ms.size() >= o.min_n
                              ? J(reg::py_round((double(hits) + prior * PRIOR_WEIGHT) / double(long(ms.size()) + PRIOR_WEIGHT), 3))
                              : J();
        rules[rule] = out;
    }
    J doc = J::object();
    doc["updated"] = iso(now_us());
    doc["from"] = start;
    doc["to"] = today;
    doc["items"] = (long)items.size();
    doc["measured"] = (long)measured.size();
    doc["min_n"] = o.min_n;
    doc["thresholds"] = J::object();
    doc["thresholds"]["explode"] = 0.15;
    doc["thresholds"]["up_lot"] = 0.05;
    doc["thresholds"]["down_lot"] = -0.05;
    doc["thresholds"]["dumped"] = -0.15;
    doc["ratings"] = ratings;
    doc["rules"] = rules;
    if(o.write) {
        makedirs(cal_dir(data));
        write_replace(join(cal_dir(data), "calibration.json"), dump_indent1(doc));
        if(!write_text(join(cal_dir(data), "report.txt"), report(doc))) throw PyErr("OSError", "report.txt not written");
    }
    return doc;
}

// calibrate.calibrated_conf: {rule: calibrated confidence} of the rules with enough items
inline std::map<std::string, double> calibrated_conf(const std::string &data) {
    std::map<std::string, double> out;
    J doc;
    if(!try_load(join(cal_dir(data), "calibration.json"), doc) || !doc.is_object()) return out;
    try {
        J rules = get(doc, "rules");
        if(!truthy(rules)) return out;
        if(!rules.is_object()) return {};
        for(auto it = rules.begin(); it != rules.end(); ++it)
            if(it.value().is_object() && !get(it.value(), "conf_cal").is_null()) out[it.key()] = fnum(it.value()["conf_cal"]);
    } catch(const std::exception &) { return {}; }
    return out;
}

}  // namespace calib
}  // namespace nh

#endif
