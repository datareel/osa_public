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

// worker.h: the hot list side of the news manager (python/osa_news/osa_news/manager.py's NewsManager hot methods and
// cpp_worker.py's Worker): the hot list adds, the instant checks on a pool of `workers` threads, the trader wake and
// the SIP 'run' asks (with the day's wake dedupe), the 03:58 / 04:00 / night queue passes, the provisional rechecks,
// the runner detector, the watch list build and the hot reload of the manager config and news/hot/settings.json.
//
// The C++ news manager talks to it over stdin / stdout, one JSON line each way (cpp_worker.py's protocol):
//   {"op": "init", "dir", "config", "data", "shadow"}   {"op": "watch", "now", "named"}
//   {"op": "tick", "now", "active", "stop", "reason", "batches", "add_only"}   {"op": "reload"}   {"op": "quit"}
// Every answer has "ok" and "log" ([level, message] since the last answer).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_WORKER_H
#define OSA_NEWS_HOT_WORKER_H

#include <malloc.h>

#include <future>
#include <queue>
#include <spawn.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>
#include <cstring>

#include "check.h"
#include "nh_py.h"
#include "hot.h"
#include "mgr_core.h"
#include "news_plan.h"
#include "runners.h"
#include "bus.h"
#include "pm_trigger.h"

namespace nh {

// concurrent.futures.ThreadPoolExecutor: a fixed number of threads, futures to poll
class Pool {
 public:
    explicit Pool(int n) { for(int i = 0; i < std::max(1, n); i++) threads_.emplace_back([this] { run(); }); }
    ~Pool() { shutdown(); }
    template <class F>
    std::future<J> submit(F f) {
        auto task = std::make_shared<std::packaged_task<J()>>(std::move(f));
        auto fut = task->get_future();
        { std::lock_guard<std::mutex> g(mu_); q_.push([task] { (*task)(); }); }
        cv_.notify_one();
        return fut;
    }
    void shutdown() {
        { std::lock_guard<std::mutex> g(mu_); if(stop_) return; stop_ = true; }
        cv_.notify_all();
        for(auto &t : threads_) t.detach();       // shutdown(wait=False): a running check is left to finish
    }

 private:
    void run() {
        for(;;) {
            std::function<void()> job;
            {
                std::unique_lock<std::mutex> g(mu_);
                cv_.wait(g, [&] { return stop_ || !q_.empty(); });
                if(stop_) return;
                job = std::move(q_.front());
                q_.pop();
            }
            job();
        }
    }
    std::vector<std::thread> threads_;
    std::queue<std::function<void()>> q_;
    std::mutex mu_;
    std::condition_variable cv_;
    bool stop_ = false;
};
template <class T>
inline bool ready(const std::future<T> &f) { return f.wait_for(std::chrono::seconds(0)) == std::future_status::ready; }

// ---- test hooks (the worker parity test, never set in production) ----
// OSA_NEWS_HOT_FAKE_IO=<file>: canned reads {"io": {SYMBOL: {"alpaca_bars": c, "yahoo_bars": c, "alpaca_contracts": c,
// "yahoo_contracts": c}}, "runner_bars": {SYMBOL: [[us, o, h, l, c, v], ...]}}, c = {"value": X} | {"error": [type, msg]};
// OSA_NEWS_HOT_FAKE_CLOCK=1: the clock is each tick's "now"
inline J fake_answer(const J &c) {
    if(c.is_object() && c.contains("error")) {
        std::string type = repr(c["error"][0]), msg = repr(c["error"][1]);
        if(type == "BarsError") throw BarsErr(msg);
        if(type == "OptionsError") throw OptionsErr(msg);
        throw PyErr(type, msg);
    }
    if(c.is_null()) throw PyErr("RuntimeError", "no canned answer");
    return get(c, "value");
}
inline J &fake_doc() { static J d; return d; }
inline bool fake_io_on() {
    static int on = -1;
    if(on < 0) { on = !env("OSA_NEWS_HOT_FAKE_IO").empty(); if(on) fake_doc() = load_file(env("OSA_NEWS_HOT_FAKE_IO")); }
    return on == 1;
}
inline CheckIO fake_io() {
    CheckIO o;
    auto pick = [](const std::string &sym, const char *k) { return fake_answer(get(get(get(fake_doc(), "io"), sym), k)); };
    o.alpaca_bars = [pick](const std::string &s, Tus, double) { return pick(s, "alpaca_bars"); };
    o.yahoo_bars = [pick](const std::string &s, double) { return pick(s, "yahoo_bars"); };
    o.alpaca_contracts = [pick](const std::string &s, const std::string &) { return pick(s, "alpaca_contracts"); };
    o.yahoo_contracts = [pick](const std::string &s, const std::string &) { return pick(s, "yahoo_contracts"); };
    return o;
}
inline std::map<std::string, runners::Bars> fake_runner_bars(const std::vector<std::string> &syms) {
    std::map<std::string, runners::Bars> out;
    const J &all = get(fake_doc(), "runner_bars");
    for(auto &s : syms) {
        const J &rows = get(all, s);
        if(!rows.is_array()) continue;
        runners::Bars v;
        for(auto &x : rows) {
            auto n = [&](size_t i) { return x[i].is_null() ? std::nan("") : fnum(x[i]); };
            v.push_back({x[0].get<long long>(), n(1), n(2), n(3), n(4), n(5)});
        }
        out[s] = v;
    }
    return out;
}

inline osam::json to_osam(const J &j) { return osam::json::parse(j.dump()); }
inline J from_osam(const osam::json &j) { return J::parse(j.dump()); }

// the best news item about the stock since `since`: explode / up_lot 3, a rated up_little 2, a press release 1.5,
// any other item 0.5, an offering -2 (the nasdaq feed's items are skipped: it tags unrelated symbols)
inline J pm_catalyst(const std::string &data, const std::string &sym, const std::string &since) {
    J best = J::object();
    best["score"] = 0.0;
    double top = -10;
    std::vector<J> items;
    try { items = news_for(data, sym, 4.0); } catch(...) { return best; }
    for(auto &i : items) {
        if(sor(i, "time") < since) continue;
        J apis = get(i, "apis");
        bool only_nasdaq = apis.is_array() && !apis.empty();
        if(apis.is_array()) for(auto &a : apis) if(a != J("nasdaq")) only_nasdaq = false;
        if(only_nasdaq || sor(i, "kind") == "halt") continue;      // a volatility halt is not a catalyst
        // only an item about this company (the hot list's subject test: many feeds tag every ticker a story mentions)
        J subs = get(i, "subjects");
        if(subs.is_null()) {
            static std::mutex mu;
            static std::unique_ptr<osan::Companies> co;
            static std::string co_data;
            std::lock_guard<std::mutex> g(mu);
            if(!co || co_data != data) { co = std::make_unique<osan::Companies>(data); co_data = data; }
            subs = osan::subjects(i, *co);
        }
        bool about = false;
        for(auto &x : or_list(subs)) if(x == J(sym)) about = true;
        if(!about) continue;
        std::string r = sor(i, "rating"), rule = sor(i, "rating_rule");
        double sc = 0.5;
        if(r == "explode" || r == "up_lot") sc = 3;
        else if(r == "up_little" && rule.find("no rule") == std::string::npos) sc = 2;
        else if(sor(i, "kind") == "press_release") sc = 1.5;
        if(rule == "offering" || r == "dumped") sc = -2;
        if(sc > top) {
            top = sc;
            best["score"] = sc;
            best["title"] = head(sor(i, "title"), 120);
            best["rating"] = r;
            best["rule"] = rule;
            best["time"] = sor(i, "time");
        }
    }
    return best;
}

class HotSide {
 public:
    HotSide(const J &req) {
        std::string dir = sget(req, "dir");
        files_ = osam::Files(dir);
        std::string cfg = truthy(get(req, "config")) ? repr(req["config"]) : files_.config();
        config_path_ = cfg;
        config_ = osam::news::load_config(config_path_);
        explicit_data_ = truthy(get(req, "data"));
        data_ = explicit_data_ ? repr(req["data"]) : data_dir();
        shadow_ = truthy(get(req, "shadow")) || env("OSA_NEWS_SHADOW") == "1";
        facts_ = std::make_unique<Facts>(data_);
        hot_ = std::make_unique<HotList>(data_, *facts_);
        cal_ = make_cal();
        pool_ = std::make_unique<Pool>(int(osam::num(config_, "workers")));
        io_ = fake_io_on() ? fake_io() : real_io();
        config_watch_.source = "news_manager_config";
        config_watch_.process = "news_manager";
        config_watch_.data_dir = data_;
        config_watch_.path_fn = [this] { return config_path_; };
        config_watch_.load = [](const std::string &p) { return osam::news::load_config(p); };
        config_watch_.apply = [this](const osam::json &c) { config_ = c; cal_ = make_cal(); guard_shadow(); };
        config_watch_.init(config_);
        hot_watch_.source = "news_hot_settings";
        hot_watch_.process = "news_manager";
        hot_watch_.data_dir = data_;
        hot_watch_.path_fn = [this] { return join(hot_dir(data_), "settings.json"); };
        hot_watch_.load = [this](const std::string &p) {
            J d = load_file(p);
            if(!d.is_object()) throw PyErr("ValueError", "not a JSON object");
            return to_osam(load_settings(data_));
        };
        hot_watch_.apply = [this](const osam::json &) { hot_->settings = load_settings(data_); hot_->cal.reset(); };
        hot_watch_.init(to_osam(hot_->settings));
        guard_shadow();
    }
    ~HotSide() { if(pool_) pool_->shutdown(); }

    // the C++ manager's answers -------------------------------------------------------------------------------
    J watch(const J &req) {
        if(env("OSA_NEWS_HOT_FAKE_CLOCK") == "1") { fake_clock() = from_ts(fnum(req.at("now"))); osan::set_fake_now(fnum(req.at("now"))); }
        named_ = J::object();
        if(truthy(get(req, "named"))) for(auto it = req["named"].begin(); it != req["named"].end(); ++it) named_[it.key()] = fnum(it.value());
        refresh_watch(fnum(req.at("now")));
        J a = J::object();
        a["watch"] = watch_;
        a["named"] = named_;
        return a;
    }

    J tick(const J &req) {
        double now = fnum(req.at("now"));
        if(env("OSA_NEWS_HOT_FAKE_CLOCK") == "1") { fake_clock() = from_ts(now); osan::set_fake_now(now); }
        active_ = truthy(jget(req, "active", true));
        stop_requested_ = truthy(jget(req, "stop", false));
        if(truthy(get(req, "reason"))) reason_ = repr(req["reason"]);
        for(osam::Watcher *w : {&config_watch_, &hot_watch_}) {
            try { w->poll(); } catch(const std::exception &e) { log_error(std::string("settings reload failed: ") + e.what()); }
        }
        guard_shadow();
        std::set<std::string> before = tier0_hot();
        for(auto &batch : or_list(get(req, "batches"))) add_hot(batch, now);
        if(truthy(get(req, "add_only"))) return answer(before);
        reap_checks(now);
        if(deferred_sip_ && now - last_sip_ask_ >= cfg_num("wake_gap_sec")) {
            std::string why = *deferred_sip_;
            deferred_sip_.reset();
            last_sip_ask_ = now;
            ask_sip_run(why);
            log_info("SIP run (held by the wake gap) for " + why);
        }
        run_detector(now);
        run_pm(now);
        open_queue(now);
        recheck_provisional(now);
        recheck_react(now);
        return memory(answer(before));
    }

    J reload() {
        try { config_ = osam::news::load_config(config_path_); cal_ = make_cal(); }
        catch(const std::exception &e) { log_error(std::string("config not reloaded: ") + e.what() + " - the last good config stays"); }
        hot_->settings = load_settings(data_);
        hot_->cal.reset();
        guard_shadow();
        return J::object();
    }

    void quit() { if(pool_) pool_->shutdown(); }

    bool busy() const { return !checking_.empty() || runner_job_.valid() || pm_job_.valid() || !queue_partial_.empty(); }

 private:
    // ---- helpers ----
    std::unique_ptr<osam::news::Calendar> make_cal() {
        auto c = std::make_unique<osam::news::Calendar>();
        c->config = config_;
        c->var_dir = var_dir(data_, true);
        c->data_dir = data_;
        // manager.holidays reads the SIP manager's config under paths.var_dir() (no data: $OSAvar first)
        c->var_dir = !env("OSAvar").empty() ? env("OSAvar") : join(data_dir(), "var");
        return c;
    }
    bool cfg_true(const char *k) const { return osam::truthy(config_.value(k, osam::json())); }
    double cfg_num(const char *k) const { return osam::num(config_, k); }
    std::string cfg_str(const char *k) const { return osam::str(config_, k); }
    void guard_shadow() { if(shadow_) { config_["wake_trader"] = false; config_["wake_sip"] = false; } }
    Tus T(double ts) const { return from_ts(ts); }
    std::string eday(double now) const { return et_day(T(now)); }

    std::set<std::string> tier0_hot() const {
        std::set<std::string> s;
        for(auto it = watch_.begin(); it != watch_.end(); ++it)
            if(get(it.value(), "tier") == J(0)) for(auto &x : or_list(get(it.value(), "sources"))) if(x == J("news hot list")) s.insert(it.key());
        return s;
    }
    J answer(const std::set<std::string> &before) {
        J tier0 = J::array();
        for(auto it = watch_.begin(); it != watch_.end(); ++it) {
            bool hot = false;
            if(get(it.value(), "tier") == J(0)) for(auto &x : or_list(get(it.value(), "sources"))) if(x == J("news hot list")) hot = true;
            if(hot && !before.count(it.key())) tier0.push_back(it.key());
        }
        J a = J::object();
        a["hot"] = hot_today_;
        a["runners"] = runner_last_;
        a["tier0"] = tier0;
        J mv = J::array();
        for(auto &x : pm_tier0_) mv.push_back(x);
        pm_tier0_.clear();
        a["movers"] = mv;
        a["checking"] = (long)checking_.size();
        return a;
    }
    J memory(J ans) {
        double t = mono();
        if(t >= next_trim_) { next_trim_ = t + 60; malloc_trim(0); }
        double limit = 600;
        std::string v = env("OSA_NEWS_WORKER_MAX_RSS_MB");
        if(!v.empty()) { try { limit = std::stod(v); } catch(...) { limit = 600; } }
        if(limit > 0 && !busy()) {
            double rss = 0;
            std::ifstream f("/proc/self/statm");
            long a = 0, b = 0;
            if(f >> a >> b) rss = double(b) * double(sysconf(_SC_PAGESIZE)) / 1048576.0;
            if(rss > limit) {
                log_warn("hot list worker RSS " + fmt("%.0f", rss) + " MB over " + fmt("%.0f", limit) + " MB: asking the manager for a restart");
                ans["recycle"] = true;
                ans["recycle_why"] = "RSS " + fmt("%.0f", rss) + " MB > " + fmt("%.0f", limit) + " MB";
            }
        }
        return ans;
    }

    // ---- the watch list ----
    void refresh_watch(double now) {
        double cutoff = now - cfg_num("named_keep_hours") * 3600;
        std::vector<std::pair<std::string, double>> nm;
        for(auto it = named_.begin(); it != named_.end(); ++it) if(fnum(it.value()) >= cutoff) nm.push_back({it.key(), fnum(it.value())});
        std::stable_sort(nm.begin(), nm.end(), [](const auto &a, const auto &b) { return -a.second < -b.second; });
        if(nm.size() > (size_t)cfg_num("max_named")) nm.resize(size_t(cfg_num("max_named")));
        named_ = J::object();
        for(auto &p : nm) named_[p.first] = p.second;
        try {
            std::vector<std::string> hot;
            for(auto &e : read_hot(data_, fnum(hot_->settings["keep_hours"]) * 60)) hot.push_back(repr(e.at("symbol")));
            watch_ = watch::build(data_, eday(now), named_, hot);
        } catch(const std::exception &e) {
            log_error(std::string("watch list not read\n") + e.what());
        }
    }

    // ---- the hot list and the checks ----
    void add_hot(const J &items, double now) {
        std::vector<J> nw;
        try { nw = hot_->add(items); }
        catch(const std::exception &e) { log_error(std::string("hot list not updated\n") + e.what()); return; }
        std::string day = eday(now);
        if(sget(hot_today_, "day") != day) { hot_today_ = J::object(); hot_today_["day"] = day; hot_today_["count"] = 0; hot_today_["last"] = J(); }
        for(auto &e : nw) {
            start_check(e, now);
            hot_today_["count"] = hot_today_["count"].get<long>() + 1;
            J last = J::object();
            for(auto k : {"symbol", "rating", "rule", "title", "published", "seen"}) last[k] = e.at(k);
            hot_today_["last"] = last;
            std::string sym = repr(e["symbol"]);
            if(!watch_.contains(sym)) { watch_[sym] = J::object(); watch_[sym]["tier"] = 0; watch_[sym]["sources"] = J::array(); }
            J &rec = watch_[sym];
            rec["tier"] = 0;
            bool have = false;
            for(auto &x : rec["sources"]) if(x == J("news hot list")) have = true;
            if(!have) rec["sources"].push_back("news hot list");
        }
    }
    Checker &checker() {
        if(!checker_) {
            J s = J::object();
            s["quote"] = cfg_true("check_quote");
            checker_ = std::make_unique<Checker>(data_, s, *facts_, io_);
        }
        return *checker_;
    }
    void start_check(const J &entry, double now) {
        if(!cfg_true("check") || !pool_) return;
        Checker *c = &checker();
        J e = entry;
        std::string key = repr(entry.at("key"));
        Job job;
        job.fut = pool_->submit([c, e]() { return c->check(e); });
        job.start = now;
        job.entry = entry;
        job.key = entry.at("key");
        if(!checking_.count(key)) check_order_.push_back(key);
        checking_[key] = std::move(job);
    }
    void reap_checks(double now) {
        std::vector<std::string> order = check_order_;
        for(auto &key : order) {
            auto it = checking_.find(key);
            if(it == checking_.end() || !ready(it->second.fut)) continue;
            Job job = std::move(it->second);
            checking_.erase(it);
            check_order_.erase(std::find(check_order_.begin(), check_order_.end(), key));
            J result;
            try { result = job.fut.get(); }
            catch(const std::exception &e) { log_warn("check " + key + " failed: " + e.what()); continue; }
            std::optional<J> applied;
            try { applied = apply_check(data_, job.key, result); }
            catch(const std::exception &e) { log_warn("check " + key + " not written: " + e.what()); }
            J entry = applied ? *applied : job.entry;
            if(!applied) entry["check"] = result;
            std::string rs;
            for(auto &r : result["reasons"]) rs += (rs.empty() ? "" : "; ") + repr(r);
            log_info("CHECKED " + repr(entry["symbol"]) + " " + repr(entry["rating"]) + " -> " + repr(result["rating_after"]) + " (" +
                     repr(result["verdict"]) + ", " + (result["points"].get<int>() >= 0 ? "+" : "") +
                     std::to_string(result["points"].get<int>()) + ": " + head(rs, 160) + ") in " + fmt("%.1f", fnum(result["seconds"])) + "s");
            if(tradeable(entry)) wake(entry, now);
            to_bus(entry, now);
        }
    }

    // ---- the event bus (bus.h; personal 12/07): every checked hot item rated up or down, once per symbol, rule and
    // rating a day, to every core (the AI cores and TAM / FAM wake on it; no rule, no filter)
    void to_bus(const J &entry, double now) {
        if(shadow_ || !config_.value("bus", osam::json(true)).is_boolean() || !config_.value("bus", osam::json(true)).get<bool>()) return;
        J c = get(entry, "check");
        std::string after = truthy(c) ? sor(c, "rating_after") : sget(entry, "rating");
        if(!in(after, {"explode", "up_lot", "down_lot", "dumped"})) return;
        std::string day = eday(now);
        if(bus_day_ != day) { bus_day_ = day; bus_sent_.clear(); }
        std::string key = sget(entry, "symbol") + "|" + sget(entry, "rule") + "|" + after;
        if(!bus_sent_.insert(key).second) return;
        std::string kind = sget(entry, "kind") == "halt" ? "halt" : "news";
        J syms = J::array();
        syms.push_back(get(entry, "symbol"));
        std::string src = get(entry, "apis").is_array() ? dumps(get(entry, "apis")) : sget(entry, "source");
        if(bus::publish(data_, now, kind, syms, after, head(sget(entry, "title"), 300), src))
            log_info("BUS " + kind + " " + repr(entry["symbol"]) + " " + after + ": " + head(sget(entry, "title"), 100));
        else log_warn("bus event not written for " + repr(entry["symbol"]));
    }
    void runners_to_bus(const J &tickers, double now) {
        if(shadow_ || !tickers.is_array()) return;
        std::string day = eday(now);
        if(bus_day_ != day) { bus_day_ = day; bus_sent_.clear(); }
        for(auto &t : tickers) {
            std::string sym = t.is_string() ? t.get<std::string>() : dumps(t);
            if(!bus_sent_.insert(sym + "|runner").second) continue;
            J syms = J::array();
            syms.push_back(sym);
            if(bus::publish(data_, now, "spike", syms, "runner", sym + ": a runner (volume and price spike)", "runner_detector"))
                log_info("BUS spike " + sym);
        }
    }

    // ---- the wake and its dedupe ----
    std::string wake_path() const { return join(hot_dir(data_), "wake_dedupe.json"); }
    J &wake_state(const std::string &day) {
        if(!woken_loaded_) {
            woken_loaded_ = true;
            J st;
            if(try_load(wake_path(), st) && st.is_object() && get(st, "woken").is_object()) woken_ = st;
            else woken_ = J();
        }
        if(woken_.is_null() || get(woken_, "day") != J(day)) { woken_ = J::object(); woken_["day"] = day; woken_["woken"] = J::object(); }
        return woken_;
    }
    static std::pair<std::string, int> wake_key(const J &e) {
        std::string r = rating_now(e);
        return {sget(e, "symbol") + "|" + sget(e, "rule"), has_score(r) ? SCORE(r) : 0};
    }
    std::optional<J> woken_before(const J &e, double now) {
        auto k = wake_key(e);
        J &st = wake_state(eday(now));
        const J &had = get(st["woken"], k.first);
        if(!had.is_null() && k.second <= fnum(had)) return had;
        return std::nullopt;
    }
    void mark_woken(const std::vector<J> &entries, double now) {
        J &st = wake_state(eday(now));
        for(auto &e : entries) {
            auto k = wake_key(e);
            J cur = get(st["woken"], k.first);
            st["woken"][k.first] = cur.is_null() ? J(k.second) : (k.second > fnum(cur) ? J(k.second) : cur);
        }
        try {
            makedirs(hot_dir(data_));
            write_replace(wake_path(), dumps_sorted(st), wake_path() + ".tmp");
        } catch(const std::exception &e) { log_warn(std::string("wake dedupe not written: ") + e.what()); }
    }
    void write_wake(double now, const J &key, const std::string &why) {
        J w = J::object();
        w["time"] = now;
        w["key"] = key;
        w["why"] = why;
        if(!write_text(join(hot_dir(data_), "trader_wake"), dumps(w))) throw PyErr("OSError", std::strerror(errno));
    }
    void ask_sip_run(const std::string &why) {
        osam::Files sip(join(join(data_, "var"), "osa_sip_manager"));
        if(osam::lock_pid(sip.lock)) osam::send(sip, "run", osam::json{{"why", why}});
    }
    // wake_pick (SIP review 12/07 rank 7): an up wake also makes the symbol a hot pick for the day (cpp/bin/osa_sip_picks
    // add, source manual:news_hot), so the SIP run the wake asks for analyzes it even when the screener missed it, and
    // the trader's cycle sees its plan row. The pick only gets it analyzed: every trade gate still applies.
    void add_pick(const J &entry) {
        add_pick_reason(entry, "news hot " + rating_now(entry) + ": " + head(sget(entry, "title"), 100), "news_hot");
    }
    void add_pick_reason(const J &entry, const std::string &reason_in, const std::string &user) {
        std::string sym = repr(entry["symbol"]);
        char buf[4096];
        ssize_t n = ::readlink("/proc/self/exe", buf, sizeof buf - 1);
        if(n <= 0) return;
        buf[n] = 0;
        std::string bin = join(osam::dirname(std::string(buf)), "osa_sip_picks");
        if(::access(bin.c_str(), X_OK) != 0) { log_warn("news pick for " + sym + " not added: no " + bin); return; }
        std::string reason = head(reason_in, 200);
        std::vector<std::string> args{bin, "add", sym, "--reason", reason, "--expires", "day", "--user", user, "--priority", "3"};
        std::vector<std::string> envs;
        for(char **e = environ; e && *e; ++e) if(std::strncmp(*e, "OSA_DATA=", 9) != 0) envs.push_back(*e);
        envs.push_back("OSA_DATA=" + data_);
        std::vector<char *> argv, envp;
        for(auto &a : args) argv.push_back(const_cast<char *>(a.c_str()));
        argv.push_back(nullptr);
        for(auto &e : envs) envp.push_back(const_cast<char *>(e.c_str()));
        envp.push_back(nullptr);
        posix_spawn_file_actions_t fa;
        posix_spawn_file_actions_init(&fa);
        posix_spawn_file_actions_addopen(&fa, 1, "/dev/null", O_WRONLY, 0);
        posix_spawn_file_actions_addopen(&fa, 2, "/dev/null", O_WRONLY, 0);
        pid_t pid = 0;
        int rc = posix_spawn(&pid, bin.c_str(), &fa, nullptr, argv.data(), envp.data());
        posix_spawn_file_actions_destroy(&fa);
        if(rc != 0) { log_warn("news pick for " + sym + " not added: spawn failed"); return; }
        int st = 0;
        if(::waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0) log_info("pick added for " + sym + " (today, " + user + ")");
        else log_warn("news pick for " + sym + " not added: osa_sip_picks exit " + std::to_string(WIFEXITED(st) ? WEXITSTATUS(st) : -1));
    }
    void wake(const J &entry, double now) {
        if(!cal_->in_fast_window(now)) return;
        // 12/07/2026 (SIP review): the trader is woken for every tradeable symbol at once. wake_gap_sec spaces only
        // the SIP runs a wake asks for (a run takes about a minute); a wake inside the gap still wakes the trader now
        // and its SIP run waits for the gap's end (one run covers every symbol held). Before, one gap for all symbols
        // and one held slot spaced the wakes 5 minutes apart and dropped all but the newest held one.
        if(!(cfg_true("wake_trader") || cfg_true("wake_sip"))) return;
        // SIP review 12/07 rank 17: per-symbol polling (wake_enrich_apis: finnhub) only enriches. An item seen only from those
        // sources, or one published more than wake_max_age_min before now, stays on the list but wakes nothing
        // (11/xx EPRX: a finnhub item 7.5 h late, a repost 2.5 h after the crash woke the trader)
        {
            std::set<std::string> enrich;
            const J &sk = config_.value("wake_enrich_apis", osam::json());
            if(sk.is_array()) for(auto &a : sk) if(a.is_string()) enrich.insert(a.get<std::string>());
            bool only_enrich = !enrich.empty();
            const J &apis = get(entry, "apis");
            if(!apis.is_array() || apis.empty()) only_enrich = false;
            else for(auto &a : apis) if(!enrich.count(a.is_string() ? a.get<std::string>() : repr(a))) only_enrich = false;
            if(only_enrich) {
                log_info("WAKE skipped for " + repr(entry["symbol"]) + ": only per-symbol sources (" + dumps(apis) + "), enrich only");
                return;
            }
            double max_age = config_.contains("wake_max_age_min") ? cfg_num("wake_max_age_min") : 0;
            OptT pub = parse_iso(get(entry, "published"));
            // 12/08 premarket runner study (fix 6): news published while the market was closed (after the last close,
            // before today's fast_from 04:00) is aged from 04:00, not from its publication: an overnight up item was
            // 45+ min old by the first premarket check and never woke the trader (HYL 12/08 04:03, 59 min). A stock
            // already moving (movers.h) is aged from the time its item went hot (the move is what is fresh).
            double age_from = pub ? to_ts(*pub) : now;
            if(pub) {
                Et t = et(T(now));
                std::string ff = cfg_str("fast_from");
                int fh = 4, fm = 0;
                try { fh = std::stoi(ff.substr(0, ff.find(':'))); fm = std::stoi(ff.substr(ff.find(':') + 1)); } catch(...) {}
                double open = to_ts(et_to_utc(t.dn, fh, fm, 0));
                if(age_from < open && now >= open && open - age_from < 20 * 3600) age_from = open;
                if(truthy(get(entry, "moving"))) {
                    OptT rated = parse_iso(get(entry, "rated"));
                    if(rated) age_from = std::max(age_from, to_ts(*rated));
                }
            }
            if(max_age > 0 && pub && now - age_from > max_age * 60) {
                log_info("WAKE skipped for " + repr(entry["symbol"]) + ": published " + std::to_string(int((now - to_ts(*pub)) / 60)) +
                         " min ago (wake_max_age_min " + std::to_string(int(max_age)) + ")");
                return;
            }
        }
        auto had = woken_before(entry, now);
        if(had) {
            log_info("WAKE skipped for " + repr(entry["symbol"]) + " " + rating_now(entry) + " (" + sget(entry, "rule") +
                     "): already woke today for this symbol and rule (score " + repr(*had) + ")");
            return;
        }
        mark_woken({entry}, now);
        if(cfg_true("wake_pick") && !shadow_ && wake_key(entry).second > 0) {
            try { add_pick(entry); } catch(const std::exception &e) { log_warn(std::string("news pick not added: ") + e.what()); }
        }
        std::string why = repr(entry["symbol"]) + " " + rating_now(entry) + ": " + head(sget(entry, "title"), 80);
        if(cfg_true("wake_trader")) {
            try { write_wake(now, entry["key"], why); }
            catch(const std::exception &e) { log_warn(std::string("trader wake not written: ") + e.what()); }
        }
        bool sip_now = false;
        if(cfg_true("wake_sip")) {
            if(now - last_sip_ask_ >= cfg_num("wake_gap_sec")) {
                last_sip_ask_ = now;
                ask_sip_run("news hot: " + why);
                sip_now = true;
            } else {
                deferred_sip_ = deferred_sip_ ? head(*deferred_sip_ + "; " + why, 400) : "news hot: " + why;
            }
        }
        log_info(std::string("WAKE trader") + (sip_now ? " + SIP run" : cfg_true("wake_sip") ? " (SIP run held by the wake gap)" : "") +
                 " for " + why);
    }

    // ---- the queue passes ----
    std::unique_ptr<StoreCheck> open_checker() {
        if(!cfg_true("check")) return nullptr;
        J s = J::object();
        s["quote"] = cfg_true("check_quote");
        auto c = std::make_shared<Checker>(data_, s, *facts_, io_);
        return std::make_unique<StoreCheck>([c](J &e) { J r = c->check(e); store_check(e, r); });
    }
    std::optional<std::vector<J>> queue_pass(double now, const std::pair<std::string, std::string> &key, std::optional<double> fresh_at,
                                             const std::string &stage) {
        bool complete = true;
        std::vector<J> done;
        try {
            auto chk = open_checker();
            std::vector<std::string> ratings;
            const osam::json &qr = config_.value("queue_ratings", osam::json());
            bool have_ratings = !qr.is_null();
            if(qr.is_array()) for(auto &r : qr) ratings.push_back(r.is_string() ? r.get<std::string>() : r.dump());
            double budget = osam::truthy(config_.value("queue_pass_budget_sec", osam::json())) ? cfg_num("queue_pass_budget_sec") : 60;
            done = requeue(data_, T(now), [this](Tus ts) { return cal_->in_fast_window(to_ts(ts)); }, cfg_num("queue_days"), chk.get(),
                           fresh_at ? std::optional<Tus>(T(*fresh_at)) : std::nullopt, have_ratings ? &ratings : nullptr, stage, budget,
                           [this] { osam::beat(files_); }, &complete);
        } catch(const std::exception &e) {
            log_error("hot list queue pass (" + key.first + ", " + key.second + ") failed\n" + e.what());
            return std::nullopt;
        }
        for(auto it = queue_partial_.begin(); it != queue_partial_.end();) { if(it->first != key) it = queue_partial_.erase(it); else ++it; }
        auto &acc = queue_partial_[key];
        for(auto &e : done) acc.push_back(e);
        if(!complete) {
            log_info("QUEUE pass ('" + key.first + "', '" + key.second + "'): " + std::to_string(done.size()) + " entr(ies) done in this tick's budget, the rest next tick");
            return std::nullopt;
        }
        std::vector<J> out = acc;
        queue_partial_.erase(key);
        return out;
    }
    static std::string list_syms(const std::vector<J> &done) {
        std::string s;
        for(auto &e : done) s += (s.empty() ? "" : ", ") + repr(e["symbol"]) + " " + rating_now(e);
        return s;
    }
    void open_queue(double now) {
        if(!active_ || !osam::truthy(config_.value("queue_enabled", osam::json(true)))) return;
        Et t = et(T(now));
        std::string day = ymd(t.y, t.m, t.d), hm = et_hm(T(now));
        std::string ff = cfg_str("fast_from"), qo = cfg_str("queue_open_at");
        std::string early = std::min(qo.empty() ? ff : qo, ff);
        if(osam::truthy(config_.value("queue_night", osam::json(true))) && cal_->in_night(now) && cal_->night_poll() &&
           (hm >= cfg_str("fast_to") || hm < early)) {
            night_queue(now);
            return;
        }
        if(!cal_->trading_day(now)) return;
        if(hm >= cfg_str("fast_to")) return;
        std::string stage;
        if(hm >= ff) stage = "open";
        else if(hm >= early) stage = "early";
        else return;
        if(queue_passes_.count({day, stage})) return;
        int h = std::stoi(ff.substr(0, ff.find(':'))), m = std::stoi(ff.substr(ff.find(':') + 1));
        double opens = to_ts(et_to_utc(t.dn, h, m, 0));
        double start = mono();
        auto done = queue_pass(now, {day, stage}, std::max(now, opens), "open");
        if(!done) return;
        std::set<std::pair<std::string, std::string>> keep;
        for(auto &p : queue_passes_) if(p.first == day) keep.insert(p);
        keep.insert({day, stage});
        queue_passes_ = keep;
        if(stage == "open") opened_day_ = day;
        if(done->empty()) return;
        log_info("QUEUE " + std::to_string(done->size()) + " hot item(s) read while the market was closed are fresh from " + ff + " (" + stage +
                 " pass): " + list_syms(*done));
        double finished = now + (mono() - start);
        if(finished >= opens) wake_queue(now, *done, "open");
        if(finished >= opens && cfg_true("wake_sip")) {
            osam::Files sip(join(join(data_, "var"), "osa_sip_manager"));
            if(osam::lock_pid(sip.lock)) {
                osam::send(sip, "run", osam::json{{"why", "news queue: " + std::to_string(done->size()) + " item(s) fresh from the open"}});
                log_info("WAKE SIP run for the queue (" + std::to_string(done->size()) + " item(s))");
            }
        }
    }
    void night_queue(double now) {
        Et t = et(T(now));
        long long ev = t.H >= 20 ? t.dn : t.dn - 1;
        std::string night = day_str(ev);
        if(queue_passes_.count({night, "night"})) return;
        auto done = queue_pass(now, {night, "night"}, std::nullopt, "night");
        if(!done) return;
        std::set<std::pair<std::string, std::string>> keep;
        for(auto &p : queue_passes_) if(p.second != "night") keep.insert(p);
        keep.insert({night, "night"});
        queue_passes_ = keep;
        if(!done->empty()) {
            log_info("QUEUE " + std::to_string(done->size()) + " hot item(s) read while the market was closed are fresh for the night session: " + list_syms(*done));
            wake_queue(now, *done, "night");
        }
    }
    void wake_queue(double now, const std::vector<J> &done, const std::string &stage) {
        std::vector<J> up;
        for(auto &e : done) if(in(rating_now(e), {"explode", "up_lot"})) up.push_back(e);
        if(up.empty() || !cfg_true("wake_trader")) return;
        mark_woken(up, now);
        try {
            std::string syms;
            for(size_t i = 0; i < up.size() && i < 5; i++) syms += (i ? ", " : "") + repr(up[i]["symbol"]);
            write_wake(now, up[0]["key"], "news queue (" + stage + "): " + syms + (up.size() > 5 ? " ..." : ""));
            log_info("WAKE trader for the queue (" + stage + ", " + std::to_string(up.size()) + " up item(s))");
        } catch(const std::exception &e) { log_warn(std::string("trader wake not written: ") + e.what()); }
    }
    void recheck_provisional(double now) {
        if(!cfg_true("check") || !active_ || !cal_->in_fast_window(now) || !pool_ || now < next_provisional_) return;
        next_provisional_ = now + cfg_num("provisional_recheck_sec");
        std::vector<J> entries;
        try { entries = read_hot(data_, fnum(hot_->settings["max_age_min"])); } catch(...) { return; }
        int n = 0;
        for(auto &e : entries) {
            J chk = get(e, "check");
            if(!truthy(get(chk, "provisional")) || checking_.count(repr(e["key"]))) continue;
            start_check(e, now);
            n += 1;
            if(n >= int(cfg_num("provisional_max"))) break;
        }
        if(n) log_info("RECHECK " + std::to_string(n) + " provisional hot item(s) now that the session has bars");
    }

    // the reaction watches (hot.h react) still waiting: checked every react_recheck_sec, not the 5 minute provisional pace
    void recheck_react(double now) {
        if(!cfg_true("check") || !active_ || !cal_->in_fast_window(now) || !pool_ || now < next_react_) return;
        next_react_ = now + cfg_num("react_recheck_sec");
        std::vector<J> entries;
        try { entries = read_hot(data_, fnum(hot_->settings["max_age_min"])); } catch(...) { return; }
        int n = 0;
        for(auto &e : entries) {
            J chk = get(e, "check");
            if(!truthy(get(e, "react")) || !truthy(chk) || !truthy(get(chk, "provisional")) || checking_.count(repr(e["key"]))) continue;
            start_check(e, now);
            n += 1;
            if(n >= int(cfg_num("provisional_max"))) break;
        }
        if(n) log_info("RECHECK " + std::to_string(n) + " reaction watch(es)");
    }

    // ---- the runner detector ----
    void run_detector(double now) {
        if(runner_job_.valid() && ready(runner_job_)) {
            try {
                J doc = runner_job_.get();
                J r = J::object();
                r["at"] = get(doc, "at");
                r["candidates"] = get(doc, "candidates");
                J t = J::array();
                for(auto &x : or_list(get(doc, "runners"))) t.push_back(x.at("Ticker"));
                r["runners"] = t;
                runners_to_bus(t, now);
                r["seconds"] = get(doc, "seconds");
                r["error"] = get(doc, "error");
                runner_last_ = r;
            } catch(const std::exception &e) {
                runner_last_ = J::object();
                runner_last_["error"] = head(std::string(e.what()), 200);
                log_warn(std::string("runner detector failed: ") + e.what());
            }
            runner_job_ = std::future<J>();
        }
        if(!cfg_true("runner_detector") || runner_job_.valid() || !pool_ || !active_ || stop_requested_ || now < next_runner_ ||
           !cal_->in_fast_window(now))
            return;
        next_runner_ = now + cfg_num("runner_sec");
        std::string data = data_;
        runner_job_ = pool_->submit([data]() {
            Facts f(data);
            return runners::detect(data, f, J::object(), fake_io_on() ? runners::BarsFn(fake_runner_bars) : runners::BarsFn(runners::yahoo_bars));
        });
    }

    // ---- the 1-minute price/volume trigger, after-hours watch, overnight scan and 04:00 gap plan (pm_trigger.h)
    J pm_cfg() const {
        J c = pmt::defaults();
        for(auto it = c.begin(); it != c.end(); ++it)
            if(config_.contains(it.key())) it.value() = loads(config_[it.key()].dump());
        return c;
    }
    void run_pm(double now) {
        if(pm_job_.valid() && ready(pm_job_)) {
            J doc;
            try { doc = pm_job_.get(); } catch(const std::exception &e) { log_warn(std::string("1-min trigger pass failed: ") + e.what()); }
            pm_job_ = std::future<J>();
            if(doc.is_object()) {
                try { pm_apply(doc, now); } catch(const std::exception &e) { log_warn(std::string("1-min trigger result not applied: ") + e.what()); }
            }
        }
        J cfg = pm_cfg();
        if(!truthy(get(cfg, "pm_trigger")) || shadow_ || pm_job_.valid() || !pool_ || !active_ || stop_requested_) return;
        Et e = et(T(now));
        int minute = e.H * 60 + e.M;
        bool trading = cal_->trading_day(now);
        std::string phase = trading ? pmt::window_of(sor(cfg, "pm_windows"), minute) : "";
        std::string kind;
        if(!phase.empty()) {
            if(now < next_pm_) return;
            next_pm_ = now + std::max(20.0, fnum(cfg["pm_trigger_sec"]));
            kind = "minute";
        } else if(truthy(get(cfg, "pm_boats")) && (minute >= 20 * 60 || minute < 4 * 60)) {
            if(now < next_boats_) return;
            next_boats_ = now + std::max(60.0, fnum(cfg["pm_boats_sec"]));
            kind = "boats";
        } else return;
        if(!pm_) {
            pm_ = std::make_unique<pmt::Scanner>(data_);
            std::string data = data_;
            pm_->catalyst = [data](const std::string &sym, const std::string &since) { return pm_catalyst(data, sym, since); };
            Facts *f = facts_.get();
            std::mutex *fm = &pm_facts_mu();
            pm_->float_of = [f, fm](const std::string &sym) {
                std::lock_guard<std::mutex> g(*fm);
                J x = f->get(sym);
                J fl = get(x, "float_shares");
                return fl.is_number() ? fnum(fl) : 0.0;
            };
        }
        pmt::Scanner *sc = pm_.get();
        pm_job_ = pool_->submit([sc, now, cfg, kind]() { return sc->pass(now, cfg, kind); });
    }
    static std::mutex &pm_facts_mu() { static std::mutex m; return m; }
    bool pm_budget(std::vector<double> &v, double now, double per_hour) {
        v.erase(std::remove_if(v.begin(), v.end(), [now](double t) { return now - t > 3600; }), v.end());
        if((double)v.size() >= per_hour) return false;
        v.push_back(now);
        return true;
    }
    void pm_apply(const J &doc, double now) {
        J cfg = pm_cfg();
        std::string err = sor(doc, "error");
        if(!err.empty()) {
            if(err != pm_err_) log_warn("1-min trigger (" + sor(doc, "kind") + "): " + err);
            pm_err_ = err;
            return;
        }
        pm_err_.clear();
        std::string phase = sor(doc, "phase");
        const J &movers = get(doc, "movers");
        if(sor(doc, "kind") == "boats") {
            if(movers.is_object() && !movers.empty()) {
                std::string l;
                for(auto it = movers.begin(); it != movers.end(); ++it)
                    l += (l.empty() ? "" : ", ") + it.key() + " " + pmt::fmt_pct(fnum(it.value()["day"])) + " " + pmt::fmt_k(fnum(it.value()["dollars"]));
                log_info("OVERNIGHT movers (Blue Ocean, " + std::to_string((long)fnum(jget(doc, "scanned", J(0)))) + " scanned): " + head(l, 400));
            }
            return;
        }
        if(movers.is_object()) for(auto it = movers.begin(); it != movers.end(); ++it) pm_tier0_.push_back(it.key());
        // the fires: every one on the bus; the best pm_max_fires_per_pass by dollars traded in the lookback become
        // picks (pm_max_picks_per_hour) and share one trader wake and one SIP run ask (pm_max_wakes_per_hour)
        std::vector<J> fires;
        for(auto &f : or_list(get(doc, "triggers"))) fires.push_back(f);
        std::stable_sort(fires.begin(), fires.end(), [](const J &a, const J &b) { return fnum(a["recent_dollars"]) > fnum(b["recent_dollars"]); });
        std::vector<std::string> named;
        std::string whys;
        for(size_t i = 0; i < fires.size(); i++) {
            const J &f = fires[i];
            std::string sym = sor(f, "symbol");
            std::string why = sym + " " + pmt::fmt_pct(fnum(f["recent"])) + " in " + fmt("%.0f", fnum(cfg["pm_lookback_min"])) + " min (" +
                              pmt::fmt_pct(fnum(f["day"])) + " on the day) on " + fmt("%.1f", std::min(99.0, fnum(f["ratio"]))) + "x volume, " +
                              pmt::fmt_k(fnum(f["recent_dollars"])) + " traded";
            J syms = J::array();
            syms.push_back(sym);
            if(cfg_true("bus")) bus::publish(data_, now, "spike", syms, phase == "post" ? "after_hours" : "pm_trigger", why, "pm_trigger_1m");
            if(phase == "post") { log_info("AH WATCH " + why); continue; }
            bool picked = false;
            if(i < (size_t)fnum(cfg["pm_max_fires_per_pass"]) && truthy(get(cfg, "pm_pick")) && pm_budget(pm_picks_, now, fnum(cfg["pm_max_picks_per_hour"]))) {
                add_pick_sym(sym, "1-min trigger: " + why, "pm_trigger");
                picked = true;
                named.push_back(sym);
                whys += (whys.empty() ? "" : "; ") + why;
            }
            log_info("TRIGGER " + why + (picked ? " -> pick" : " (bus and news watch only: pass / pick budget used)"));
        }
        if(!named.empty() && truthy(get(cfg, "pm_wake")) && cfg_true("wake_trader")) {
            if(pm_budget(pm_wakes_, now, fnum(cfg["pm_max_wakes_per_hour"]))) {
                bool woke = false;
                try { write_wake(now, J(named[0] + ":pm_trigger"), "1-min trigger: " + head(whys, 300)); woke = true; }
                catch(const std::exception &e) { log_warn(std::string("trader wake not written: ") + e.what()); }
                bool sip_now = false;
                if(woke && cfg_true("wake_sip")) {
                    if(now - last_sip_ask_ >= cfg_num("wake_gap_sec")) { last_sip_ask_ = now; ask_sip_run("1-min trigger: " + head(whys, 300)); sip_now = true; }
                    else deferred_sip_ = deferred_sip_ ? head(*deferred_sip_ + "; " + whys, 400) : "1-min trigger: " + head(whys, 300);
                }
                if(woke) log_info(std::string("WAKE trader") + (sip_now ? " + SIP run" : cfg_true("wake_sip") ? " (SIP run held by the wake gap)" : "") +
                                  " for the 1-min trigger: " + head(whys, 300));
            } else log_info("1-min trigger: wake budget used (pm_max_wakes_per_hour), picks only for " + head(whys, 200));
        }
        const J &plan = get(doc, "gap_plan");
        if(plan.is_object()) {
            J top = get(plan, "top");
            J syms = J::array();
            std::string l;
            int rank = 0;
            for(auto &r : or_list(top)) {
                std::string sym = sor(r, "symbol");
                syms.push_back(sym);
                rank++;
                std::string d = "gap plan #" + std::to_string(rank) + " (score " + fmt("%.1f", fnum(r["score"])) + "): AH " + pmt::fmt_pct(fnum(r["after_hours"])) +
                                ", overnight " + pmt::fmt_pct(fnum(r["overnight"])) + ", 04:00 " + pmt::fmt_pct(fnum(r["premarket"])) + ", " + pmt::fmt_k(fnum(r["dollars"]));
                if(truthy(get(r, "float"))) d += ", float " + fmt("%.1f", fnum(r["float"]) / 1e6) + "M";
                std::string t = sor(get(r, "catalyst"), "title");
                if(!t.empty()) d += ", news: " + head(t, 80);
                l += (l.empty() ? "" : "; ") + sym + " " + fmt("%.1f", fnum(r["score"]));
                if(truthy(get(cfg, "pm_pick"))) add_pick_sym(sym, d, "gap_plan");
                log_info("GAP PLAN " + sym + ": " + d);
            }
            if(!syms.empty()) {
                if(cfg_true("bus")) bus::publish(data_, now, "gap_plan", syms, "gap_plan", "04:00 gap plan: " + head(l, 280), "pm_gap_plan");
                if(cfg_true("wake_trader")) {
                    try { write_wake(now, J("gap_plan"), "04:00 gap plan: " + head(l, 200)); } catch(const std::exception &e) { log_warn(std::string("trader wake not written: ") + e.what()); }
                }
                if(cfg_true("wake_sip")) { last_sip_ask_ = now; ask_sip_run("04:00 gap plan: " + head(l, 200)); }
                log_info("WAKE trader + SIP run for the 04:00 gap plan (" + std::to_string(syms.size()) + " stock(s): " + head(l, 300) + ")");
            } else log_info("GAP PLAN: no after-hours, overnight or 04:00 mover qualified");
        }
    }
    // a hot pick for the day without a hot entry (osa_sip_picks add; the same spawn add_pick uses)
    void add_pick_sym(const std::string &sym, const std::string &reason, const std::string &user) {
        if(shadow_) return;
        J e = J::object();
        e["symbol"] = sym;
        e["title"] = reason;
        e["rating"] = user;
        add_pick_reason(e, reason, user);
    }

    struct Job { std::future<J> fut; double start = 0; J entry, key; };
    osam::Files files_;
    std::string config_path_, data_;
    bool explicit_data_ = false, shadow_ = false;
    osam::json config_;
    std::unique_ptr<Facts> facts_;
    std::unique_ptr<HotList> hot_;
    std::unique_ptr<osam::news::Calendar> cal_;
    std::unique_ptr<Pool> pool_;
    std::unique_ptr<Checker> checker_;
    CheckIO io_;
    osam::Watcher config_watch_, hot_watch_;
    J named_ = J::object(), watch_ = J::object();
    J hot_today_ = J{{"day", ""}, {"count", 0}, {"last", nullptr}};
    J runner_last_ = J::object();
    std::map<std::string, Job> checking_;
    std::vector<std::string> check_order_;
    std::future<J> runner_job_;
    std::string bus_day_;                       // the event bus dedupe (symbol|rule|rating, symbol|runner) of one ET day
    std::set<std::string> bus_sent_;
    double last_sip_ask_ = 0, next_runner_ = 0, next_provisional_ = 0, next_trim_ = 0, next_react_ = 0;
    std::optional<std::string> deferred_sip_;   // the SIP run of wakes inside the wake gap, asked when the gap ends
    bool active_ = true, stop_requested_ = false;
    std::string reason_ = "starting", opened_day_;
    std::set<std::pair<std::string, std::string>> queue_passes_;
    std::map<std::pair<std::string, std::string>, std::vector<J>> queue_partial_;
    J woken_;
    bool woken_loaded_ = false;
    // the 1-minute trigger / after-hours watch / overnight scan / gap plan (pm_trigger.h)
    std::unique_ptr<pmt::Scanner> pm_;
    std::future<J> pm_job_;
    double next_pm_ = 0, next_boats_ = 0, last_pm_wake_ = 0;
    std::vector<double> pm_wakes_, pm_picks_;
    std::vector<std::string> pm_tier0_;          // movers for the news watch's tier 0 (the manager's next answer)
    std::string pm_err_;
};

// cpp_worker.main: the request loop on stdin / stdout
inline int worker_main() {
    std::unique_ptr<HotSide> w;
    std::string line;
    while(std::getline(std::cin, line)) {
        std::string t = otr::strip(line);
        if(t.empty()) continue;
        J ans = J::object();
        try {
            J req = loads(t);
            std::string op = sget(req, "op");
            if(op == "init") {
                w = std::make_unique<HotSide>(req);
                ans["pid"] = (long)getpid();
            } else if(op == "quit") {
                if(w) w->quit();
                J a = J::object();
                a["ok"] = true;
                a["log"] = logs().drain();
                std::cout << dumps(a) << "\n" << std::flush;
                break;
            } else if(!w) throw PyErr("RuntimeError", "not initialized");
            else if(op == "watch") ans = w->watch(req);
            else if(op == "tick") ans = w->tick(req);
            else if(op == "reload") ans = w->reload();
            else throw PyErr("ValueError", "unknown op " + otr::pyjson::py_repr(op));
            ans["ok"] = true;
        } catch(const PyErr &e) {
            ans = J::object();
            ans["ok"] = false;
            ans["error"] = head(e.text(), 500);
            ans["trace"] = "";
        } catch(const std::exception &e) {
            ans = J::object();
            ans["ok"] = false;
            ans["error"] = head(std::string("Exception: ") + e.what(), 500);
            ans["trace"] = "";
        }
        ans["log"] = logs().drain();
        std::cout << dumps(ans) << "\n" << std::flush;
        if(!std::cout) break;
    }
    if(w) w->quit();
    return 0;
}

}  // namespace nh

#endif
