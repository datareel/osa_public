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

// facts_cache.h: the stock facts of the news stack (python/osa_news/osa_news/facts.py): the Facts reader with its
// reload timing and company names (the files themselves are read by cpp/osa_trader/facts.h, the trader's port of
// Facts.load), the FAM fundamentals row (check.fam_fundamentals) and the nightly facts cache build
// (build_cache: the cash runway from the FAM cache or Yahoo, through the yfinance child).
//
// The float fill (12/08/2026): premarket runners were missing from facts.json (POAS, TWG, SXTC, VGAS, ...: never in
// the universe, so no float, no low-float runner point, and the AI cores refused "float None"). build_cache now reads
// the SIP gainers of the last few sessions first (screeners/sip/gainers/history/<day>/*.json) and, after Yahoo, fills
// float_shares for the whole market from the newest Finviz Elite profile table the SIP run already writes (every
// listing in one export: var/stock_market_data/finvizelite_profile_stock_table_*.csv, no request of its own), then
// from a record's shares_outstanding as the last resort. Each float carries float_from (yahoo | fam |
// finviz_profile | shares_outstanding; shares_outstanding is NOT the float, only an upper bound of it) and
// float_as_of. A record made by the fill alone has no _from and does not join the Yahoo universe the next night.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_FACTS_CACHE_H
#define OSA_NEWS_HOT_FACTS_CACHE_H

#include <fcntl.h>
#include <sys/file.h>

#include <condition_variable>
#include <deque>
#include <functional>
#include <thread>

#include "facts.h"
#include "nh_py.h"

namespace nh {

// datapaths.pick of the FAM fundamentals cache
inline std::string fam_dir(const std::string &data) {
    return pick(join(data, "var/osa_fam/fundamentals"), join(data, "proc/osa_fam/fundamentals"));
}

// check.fam_fundamentals: the FAM cache row's facts (renamed), {} when there is none
inline J fam_fundamentals(const std::string &data, const std::string &symbol) {
    J doc;
    J out = J::object();
    if(!try_load(join(fam_dir(data), py_upper(symbol) + ".json"), doc)) return out;
    if(!doc.is_object()) return out;                          // .get on a list: AttributeError -> {}
    J row = get(doc, "row");
    if(!truthy(row)) row = J::object();
    if(!row.is_object()) return out;
    static const std::vector<std::pair<const char *, const char *>> KEYS = {
        {"Cash_Runway_Months", "runway_months"}, {"Total_Cash", "total_cash"}, {"Operating_Cash_Flow", "operating_cash_flow"},
        {"Float_Shares", "float_shares"}, {"Short_Percent_Of_Float", "short_float"}, {"Market_Cap", "market_cap"},
        {"Employees", "employees"}};
    for(auto &kv : KEYS) {
        const J &v = get(row, kv.first);
        if(!v.is_null()) out[kv.second] = v;
    }
    return out;
}

// Facts(data): get(symbol) re-reads the files every reload_sec when one of them changed
class Facts {
 public:
    explicit Facts(std::string data, double reload_sec = 300) : data_(std::move(data)), reload_(reload_sec) {}
    std::vector<std::pair<std::string, double>> sources() const {
        std::vector<std::pair<std::string, double>> out;
        for(auto &f : otr::facts::files(data_)) out.emplace_back(f, mtime(f).value_or(0));
        return out;
    }
    void load() {
        std::lock_guard<std::mutex> g(mu_);
        load_locked();
    }
    J get(const std::string &symbol) {
        std::lock_guard<std::mutex> g(mu_);
        if(!has_ || time_time() - loaded_ > reload_) load_locked();
        const J &v = facts_.contains(py_upper(symbol)) ? facts_[py_upper(symbol)] : J();
        return v.is_object() ? v : J::object();
    }
    J all() {
        std::lock_guard<std::mutex> g(mu_);
        if(!has_) load_locked();
        return facts_;
    }
    std::string company(const std::string &symbol) {
        J f = get(symbol);
        const J &n = nh::get(f, "company");
        if(truthy(n)) return n.is_string() ? n.get<std::string>() : repr(n);
        std::lock_guard<std::mutex> g(mu_);
        if(!sec_loaded_) {
            sec_loaded_ = true;
            J doc;
            if(try_load(join(sec_root(data_), "company_tickers.json"), doc)) {
                auto take = [&](const J &r) {
                    if(!r.is_object()) return;
                    std::string t = py_upper(r.contains("ticker") ? repr(r["ticker"]) : std::string());
                    const J &ti = nh::get(r, "title");
                    sec_[t] = r.contains("title") ? (ti.is_string() ? ti.get<std::string>() : repr(ti)) : std::string();
                };
                if(doc.is_object()) for(auto &r : doc) take(r);
                else if(doc.is_array()) for(auto &r : doc) take(r);
            }
        }
        auto it = sec_.find(py_upper(symbol));
        return it == sec_.end() ? std::string() : it->second;
    }
    const std::string &data() const { return data_; }

 private:
    void load_locked() {
        auto src = sources();
        loaded_ = time_time();
        if(has_ && src == src_) return;
        facts_ = otr::facts::load(data_);
        src_ = src;
        has_ = true;
    }
    std::string data_;
    double reload_;
    std::mutex mu_;
    J facts_ = J::object();
    std::vector<std::pair<std::string, double>> src_;
    bool has_ = false;
    double loaded_ = 0;
    bool sec_loaded_ = false;
    std::map<std::string, std::string> sec_;
};

// facts.runway: months of cash at the yearly operating cash burn (None when the company makes cash or unknown)
inline J runway(const J &total_cash, const J &ocf) {
    if(!truthy(total_cash) || ocf.is_null() || fnum(ocf) >= 0) return J();
    return reg::py_round(fnum(total_cash) / (-fnum(ocf) / 12.0), 1);
}

// facts.INFO_KEYS order
inline const std::vector<std::pair<const char *, const char *>> &INFO_KEYS() {
    static const std::vector<std::pair<const char *, const char *>> v = {
        {"totalCash", "total_cash"}, {"operatingCashflow", "operating_cash_flow"}, {"floatShares", "float_shares"},
        {"shortPercentOfFloat", "short_float"}, {"marketCap", "market_cap"}, {"averageVolume", "avg_volume"},
        {"sharesOutstanding", "shares_outstanding"}, {"sector", "sector"}, {"industry", "industry"},
        {"fullTimeEmployees", "employees"}};
    return v;
}
// facts.yahoo_info from the yfinance .info dict (the child hands it over)
inline J info_from_yahoo(const J &info) {
    J out = J::object();
    if(!info.is_object()) return out;
    for(auto &kv : INFO_KEYS()) { const J &v = get(info, kv.first); if(!v.is_null()) out[kv.second] = v; }
    if(!out.empty()) out["runway_months"] = runway(get(out, "total_cash"), get(out, "operating_cash_flow"));
    return out;
}

inline J employees_dated(J rec, const std::string &source, double now) {
    if(!get(rec, "employees").is_null()) { rec["employees_as_of"] = now; rec["employees_from"] = source; }
    return rec;
}

// the float sources: a fill source may be replaced by a newer fill, a read source (yahoo, fam) is never replaced
inline bool float_fill_source(const J &rec) {
    const J &f = get(rec, "float_from");
    return f.is_string() && (f.get<std::string>() == "finviz_profile" || f.get<std::string>() == "shares_outstanding");
}
// a record the float fill made alone (no Yahoo / FAM read yet)
inline bool fill_only(const J &rec) { return rec.is_object() && !rec.contains("_from") && rec.contains("float_from"); }

// a read (yahoo / fam) merged into a record: its float, when it has one, is now from that read
inline void mark_float(J &nrec, const J &read, const std::string &source, double now) {
    if(get(read, "float_shares").is_null()) return;
    nrec["float_from"] = source;
    nrec["float_as_of"] = now;
}

// the local day of an epoch time as YYYY-MM-DD
inline std::string local_day(double t) {
    time_t tt = time_t(t);
    struct tm tmv;
    localtime_r(&tt, &tmv);
    char b[16];
    std::strftime(b, sizeof b, "%Y-%m-%d", &tmv);
    return b;
}

// the SIP gainers of the last `days` sessions up to the day of `now` (screeners/sip/gainers/history/<day>/*.json
// rows' Ticker), the newest day first; [] when there are none
inline std::vector<std::string> recent_gainers(const std::string &data, int days, double now) {
    std::vector<std::string> out;
    if(days <= 0) return out;
    std::string root = join(data, "screeners/sip/gainers/history"), today = local_day(now);
    std::vector<std::string> dirs;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec)) {
        std::string n = e.path().filename().string();
        if(n.size() == 10 && n[4] == '-' && n[7] == '-' && n <= today && e.is_directory(ec)) dirs.push_back(n);
    }
    std::sort(dirs.rbegin(), dirs.rend());
    if(dirs.size() > size_t(days)) dirs.resize(size_t(days));
    std::set<std::string> seen;
    for(auto &d : dirs) {
        std::vector<std::string> names;
        for(auto &e : fs::directory_iterator(join(root, d), ec)) {
            std::string n = e.path().filename().string();
            if(n.size() > 5 && n.compare(n.size() - 5, 5, ".json") == 0 && n[0] != '.') names.push_back(n);
        }
        std::sort(names.begin(), names.end());
        for(auto &n : names) {
            J doc;
            if(!try_load(join(join(root, d), n), doc) || !doc.is_object()) continue;
            const J &rows = get(doc, "rows");
            if(!rows.is_array()) continue;
            for(auto &r : rows) {
                const J &t = get(r, "Ticker");
                if(!t.is_string()) continue;
                std::string s = py_upper(otr::strip(t.get<std::string>()));
                if(!s.empty() && seen.insert(s).second) out.push_back(s);
            }
        }
    }
    return out;
}

// the newest Finviz Elite profile table (every listing; the SIP run writes it), "" when there is none
inline std::string profile_table(const std::string &data) {
    return otr::facts::newest(otr::facts::market_data_dir(data), "finvizelite_profile_stock_table_", ".csv");
}

// the float fill: float_shares from the profile table for every listing that has no float from a read, then a
// record's shares_outstanding where there is still none. Stats {profile, profile_rows, finviz_new, finviz_updated,
// outstanding}
inline J float_fill(const std::string &data, J &cache, double now, double profile_max_age_h) {
    J st = {{"profile", ""}, {"profile_rows", 0}, {"finviz_new", 0}, {"finviz_updated", 0}, {"outstanding", 0}};
    std::string path = profile_table(data);
    double pt = path.empty() ? 0 : otr::facts::mtime(path);
    std::string text;
    if(!path.empty() && (profile_max_age_h <= 0 || now - pt < profile_max_age_h * 3600) && otr::csv::read_text(path, text)) {
        st["profile"] = fs::path(path).filename().string();
        auto rows = otr::csv::rows(text);
        std::map<std::string, size_t> col;
        if(!rows.empty()) for(size_t c = 0; c < rows[0].size(); c++) col[rows[0][c]] = c;
        if(col.count("Ticker") && col.count("Shares Float")) {
            size_t ct = col["Ticker"], cf = col["Shares Float"];
            for(size_t r = 1; r < rows.size(); r++) {
                const auto &row = rows[r];
                if(ct >= row.size() || cf >= row.size()) continue;
                std::string sym = py_upper(otr::strip(row[ct]));
                if(sym.empty() || sym[0] == '^') continue;
                J v = otr::facts::number(J(row[cf]));
                if(v.is_null() || !(fnum(v) > 0)) continue;
                st["profile_rows"] = st["profile_rows"].get<int>() + 1;
                bool had = cache.contains(sym) && cache[sym].is_object();
                if(!had) cache[sym] = J::object();
                J &rec = cache[sym];
                const J &cur = get(rec, "float_shares");
                if(truthy(cur) && !float_fill_source(rec)) continue;        // a read's float stays
                bool fresh = !truthy(cur);
                rec["float_shares"] = fnum(v);
                rec["float_from"] = "finviz_profile";
                rec["float_as_of"] = pt;
                const char *k = fresh ? "finviz_new" : "finviz_updated";
                st[k] = st[k].get<int>() + 1;
            }
        }
    }
    for(auto it = cache.begin(); it != cache.end(); ++it) {
        J &rec = it.value();
        if(!rec.is_object()) continue;
        const J &cur = get(rec, "float_shares");
        if(truthy(cur)) {
            // a float read before float_from existed: its source is the record's
            if(!rec.contains("float_from") && get(rec, "_from").is_string()) rec["float_from"] = rec["_from"];
            continue;
        }
        const J &so = get(rec, "shares_outstanding");
        if(!truthy(so) || !(fnum(so) > 0)) continue;
        rec["float_shares"] = fnum(so);                              // an upper bound of the float, marked as such
        rec["float_from"] = "shares_outstanding";
        rec["float_as_of"] = truthy(get(rec, "_as_of")) ? rec["_as_of"] : J(now);
        st["outstanding"] = st["outstanding"].get<int>() + 1;
    }
    return st;
}

inline void save_facts(const std::string &path, const J &cache, double now) {
    makedirs(fs::path(path).parent_path().string());
    J doc = J::object();
    doc["updated"] = now;
    doc["symbols"] = cache;
    write_replace(path, dumps(doc));
}

struct FactsBusy : std::runtime_error { using std::runtime_error::runtime_error; };

struct FactsOptions {
    std::vector<std::string> symbols;   // empty + !have_symbols = the tables' universe plus the watch list
    bool have_symbols = false;
    int max_symbols = 1500;
    double rate_per_min = 300, fam_max_age_h = 72, fresh_hours = 20, runway_max_cap = 2e9, max_minutes = 30,
           request_timeout = 30;
    int save_every = 100, workers = 6;
    int gainer_days = 10;               // the SIP gainers of the last N sessions join the universe first (0: none)
    bool float_fill = true;             // the float fill after the reads (profile table, then shares outstanding)
    double profile_max_age_h = 96;      // a profile table older than this is not used (0: any age)
    std::function<J(const std::string &)> info;               // facts.yahoo_info (throws on a failure)
    std::function<void(const std::string &)> progress;
    std::function<double()> clock = time_time;
    std::function<void(double)> sleep = [](double s) { std::this_thread::sleep_for(std::chrono::duration<double>(s)); };
};

// facts.build_cache: the stats {'symbols', 'fam', 'yahoo', 'failed', 'fresh', 'large', 'timed_out'}
inline J build_cache(const std::string &data, FactsOptions o) {
    std::string fdir = join(news_root(data), "facts");
    makedirs(fdir);
    int lock = ::open(join(fdir, "facts.lock").c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if(lock < 0 || ::flock(lock, LOCK_EX | LOCK_NB) != 0) {
        if(lock >= 0) ::close(lock);
        throw FactsBusy("another facts run is running (news/facts/facts.lock)");
    }
    struct Closer { int fd; ~Closer() { ::close(fd); } } closer{lock};
    auto clock = o.clock;
    Facts found(data);
    found.load();
    std::string path = join(fdir, "facts.json");
    J cache = J::object();
    {
        J doc;
        if(try_load(path, doc) && doc.is_object()) { const J &c = get(doc, "symbols"); if(truthy(c)) cache = c; }
        if(!cache.is_object()) cache = J::object();
    }
    std::vector<std::string> symbols;
    std::vector<std::string> gainers;
    if(!o.have_symbols) {
        gainers = recent_gainers(data, o.gainer_days, clock());
        for(auto &s : gainers) symbols.push_back(s);
        J all = found.all();
        // a symbol the float fill alone put in facts.json stays out unless another file has it (as before the fill)
        J others;
        bool others_read = false;
        for(auto it = all.begin(); it != all.end(); ++it) {
            if(fill_only(get(cache, it.key()))) {
                if(!others_read) {
                    std::vector<std::string> fl;
                    for(auto &f : otr::facts::files(data)) if(f != path) fl.push_back(f);
                    others = otr::facts::load_files(fl);
                    others_read = true;
                }
                if(!others.contains(it.key())) continue;
            }
            symbols.push_back(it.key());
        }
        J w;
        if(try_load(join(news_root(data), "watch.json"), w) && w.is_object()) {
            const J &s = get(w, "symbols");
            if(truthy(s) && s.is_object()) for(auto it = s.begin(); it != s.end(); ++it) symbols.push_back(it.key());
        }
    } else symbols = o.symbols;
    std::vector<std::string> syms;
    std::set<std::string> seen;
    for(auto &s : symbols) {
        if(s.empty() || !seen.insert(s).second) continue;     // dict.fromkeys(symbols) then the filter
        if(s[0] == '^') continue;
        syms.push_back(py_upper(s));
    }
    J stats = {{"symbols", 0}, {"fam", 0}, {"yahoo", 0}, {"failed", 0}, {"fresh", 0}, {"large", 0}, {"timed_out", false}};
    if(o.gainer_days > 0 && !o.have_symbols) {
        stats["gainers"] = (int)gainers.size();
    }
    if(o.runway_max_cap != 0) {
        std::vector<std::string> small;
        for(auto &s : syms) {
            J cap = get(found.get(s), "market_cap");
            if(!cap.is_null() && fnum(cap) >= o.runway_max_cap) stats["large"] = stats["large"].get<int>() + 1;
            else small.push_back(s);
        }
        syms = small;
    }
    if(o.max_symbols >= 0 && (size_t)o.max_symbols < syms.size()) syms.resize(size_t(o.max_symbols));
    stats["symbols"] = (int)syms.size();
    std::string famd = fam_dir(data);
    double gap = o.rate_per_min ? 60.0 / o.rate_per_min : 0;
    double started = clock();
    auto say = [&](const std::string &t) { if(o.progress) o.progress(t); };
    if(stats.contains("gainers"))
        say("facts: " + std::to_string(gainers.size()) + " SIP gainers of the last " + std::to_string(o.gainer_days) +
            " sessions go first");
    std::vector<std::string> stale;
    if(o.fresh_hours != 0) {
        for(auto &s : syms) {
            const J &rec = get(cache, s);
            const J &asof = get(rec, "_as_of");
            double a = truthy(asof) ? fnum(asof) : 0.0;
            if(clock() - a >= o.fresh_hours * 3600) stale.push_back(s);
        }
        stats["fresh"] = int(syms.size() - stale.size());
    } else stale = syms;
    std::vector<std::string> yahoo;
    for(auto &s : stale) {
        std::string fam = join(famd, s + ".json");
        auto mt = mtime(fam);
        if(mt && clock() - *mt < o.fam_max_age_h * 3600) {
            J rec = fam_fundamentals(data, s);
            if(!rec.empty()) {
                J nrec = cache.contains(s) && cache[s].is_object() ? cache[s] : J::object();
                J d = employees_dated(rec, "fam", clock());
                for(auto it = d.begin(); it != d.end(); ++it) nrec[it.key()] = it.value();
                mark_float(nrec, d, "fam", clock());
                nrec["_from"] = "fam";
                nrec["_as_of"] = clock();
                cache[s] = nrec;
                stats["fam"] = stats["fam"].get<int>() + 1;
                continue;
            }
        }
        yahoo.push_back(s);
    }
    say("facts: " + std::to_string(syms.size()) + " symbols (runway: " + std::to_string(stats["large"].get<int>()) +
        " large companies left out), " + std::to_string(stats["fresh"].get<int>()) + " fresh (younger than " +
        fmt("%g", o.fresh_hours) + " h), " + std::to_string(stats["fam"].get<int>()) + " from FAM, " +
        std::to_string(yahoo.size()) + " to read from Yahoo with " + std::to_string(std::max(1, o.workers)) + " at once");

    // the pool: `workers` threads, one request start every `gap` seconds across them
    // the pool: `workers` threads, one request start every `gap` seconds across them. The shared state lives on
    // the heap: a thread left behind on a hung request (timed out) may outlive this call
    struct Job { std::string sym; double began = 0; bool started = false, done = false; J rec; };
    struct Pool {
        std::vector<std::shared_ptr<Job>> jobs;
        std::mutex mu, pace;
        std::condition_variable cv;
        size_t next = 0;
        bool cancel = false;
        double slot = 0;
    };
    auto P = std::make_shared<Pool>();
    for(auto &s : yahoo) { auto j = std::make_shared<Job>(); j->sym = s; P->jobs.push_back(j); }
    P->slot = clock();
    auto worker = [P, gap, info = o.info, sleep = o.sleep, clock]() {
        for(;;) {
            std::shared_ptr<Job> j;
            {
                std::lock_guard<std::mutex> g(P->mu);
                if(P->cancel || P->next >= P->jobs.size()) return;
                j = P->jobs[P->next++];
            }
            if(gap) {
                double wait;
                {
                    std::lock_guard<std::mutex> g(P->pace);
                    wait = P->slot - clock();
                    P->slot = std::max(P->slot, clock()) + gap;
                }
                if(wait > 0) sleep(wait);
            }
            { std::lock_guard<std::mutex> g(P->mu); j->began = mono(); j->started = true; if(P->cancel) return; }
            J rec;
            bool ok = true;
            try { rec = info(j->sym); } catch(const std::exception &) { ok = false; }
            {
                std::lock_guard<std::mutex> g(P->mu);
                j->rec = ok ? rec : J::object();
                j->done = true;
            }
            P->cv.notify_all();
        }
    };
    auto &jobs = P->jobs;
    int done = 0;
    auto finish = [&](const std::string &s, const J &rec) {
        if(truthy(rec)) {
            J nrec = cache.contains(s) && cache[s].is_object() ? cache[s] : J::object();
            J d = employees_dated(rec, "yahoo", clock());
            for(auto it = d.begin(); it != d.end(); ++it) nrec[it.key()] = it.value();
            mark_float(nrec, d, "yahoo", clock());
            nrec["_from"] = "yahoo";
            nrec["_as_of"] = clock();
            cache[s] = nrec;
            stats["yahoo"] = stats["yahoo"].get<int>() + 1;
        } else stats["failed"] = stats["failed"].get<int>() + 1;
        done += 1;
        if(o.save_every && done % o.save_every == 0 && (size_t)done < yahoo.size()) {
            save_facts(path, cache, clock());
            double rate = (clock() - started) / done;
            say("facts: " + std::to_string(done) + "/" + std::to_string(yahoo.size()) + " read (yahoo " +
                std::to_string(stats["yahoo"].get<int>()) + ", failed " + std::to_string(stats["failed"].get<int>()) +
                "), saved; about " + fmt("%.1f", rate * double(yahoo.size() - size_t(done)) / 60) + " min left");
        }
    };
    bool abandoned = false;
    double deadline = o.max_minutes ? mono() + o.max_minutes * 60 : 0;
    std::vector<std::thread> threads;
    int nw = std::max(1, o.workers);
    for(int i = 0; i < nw && i < (int)jobs.size(); i++) threads.emplace_back(worker);
    std::set<size_t> pending;
    for(size_t i = 0; i < jobs.size(); i++) pending.insert(i);
    std::set<size_t> reported;
    while(!pending.empty()) {
        if(deadline && mono() >= deadline) {
            stats["timed_out"] = true;
            say("facts: stopped after " + fmt("%g", o.max_minutes) + " min, " + std::to_string(pending.size()) +
                " not read (the next run reads them)");
            break;
        }
        std::vector<size_t> ready;
        {
            std::unique_lock<std::mutex> g(P->mu);
            P->cv.wait_for(g, std::chrono::seconds(1), [&] { for(size_t i : pending) if(jobs[i]->done) return true; return false; });
            for(size_t i : pending) if(jobs[i]->done) ready.push_back(i);
        }
        for(size_t i : ready) { pending.erase(i); finish(jobs[i]->sym, jobs[i]->rec); }
        if(o.request_timeout) {
            double now = mono();
            std::vector<size_t> stuck;
            {
                std::lock_guard<std::mutex> g(P->mu);
                for(size_t i : pending) if(jobs[i]->started && !jobs[i]->done && now - jobs[i]->began > o.request_timeout) stuck.push_back(i);
            }
            if(!stuck.empty()) abandoned = true;
            for(size_t i : stuck) { pending.erase(i); finish(jobs[i]->sym, J::object()); }
        }
    }
    { std::lock_guard<std::mutex> g(P->mu); P->cancel = true; }
    bool left = stats["timed_out"].get<bool>() || abandoned;
    for(auto &t : threads) { if(left) t.detach(); else t.join(); }
    if(o.float_fill) {
        J ff = float_fill(data, cache, clock(), o.profile_max_age_h);
        stats["float_fill"] = ff;
        int with_float = 0;
        for(auto it = cache.begin(); it != cache.end(); ++it) if(truthy(get(it.value(), "float_shares"))) with_float++;
        stats["with_float"] = with_float;
        stats["cached"] = (int)cache.size();
        say("facts: float fill from " + (truthy(ff["profile"]) ? ff["profile"].get<std::string>() : std::string("no profile table")) +
            " (" + std::to_string(ff["profile_rows"].get<int>()) + " floats): " + std::to_string(ff["finviz_new"].get<int>()) +
            " new, " + std::to_string(ff["finviz_updated"].get<int>()) + " updated; " + std::to_string(ff["outstanding"].get<int>()) +
            " from shares outstanding");
    }
    save_facts(path, cache, clock());
    say("facts: done, " + std::to_string(done) + " read from Yahoo in " + fmt("%.1f", (clock() - started) / 60) + " min");
    return stats;
}

}  // namespace nh

#endif
