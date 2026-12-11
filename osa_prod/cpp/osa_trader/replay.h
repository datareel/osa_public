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

// replay.h: the trader replay in C++ (python/osa_sip/osa_sip/broker/replay.py, which stays the development version and
// the reference): one past trading day re-run through the C++ trader, cycle by cycle, as cron runs it (a cycle every
// 5 minutes 4:00-19:55, the scheduled flatten at 15:55 and 19:55), on the archived SIP lists already written at each
// cycle's time and the day's real 5 minute bars cut to the bars that had closed. Orders fill against the bars between
// two cycles (ReplayBroker): a buy limit once the low trades under it, a sell limit once the high trades over it, a stop
// when the low reaches it, a market order at the bar's open; a bar that touches both legs of an OCO pair counts as the
// stop. Outside 9:30-16:00 only session-ALL limit orders fill, pessimistically (ext_fill_price). A limit priced more
// than PRICE_BAND_PCT through the last price is rejected as the broker does. Everything is written to a scratch
// trading folder: the real ledgers and kill switches are only read.
//
// The two-week replay gate runs this and the Python replay on the same days and compares the ledgers byte for byte.

#ifndef OSA_TRADER_REPLAY_H
#define OSA_TRADER_REPLAY_H

#include <sys/stat.h>

#include "trader.h"
#include "report.h"

namespace otr {
namespace replay {

namespace fs = std::filesystem;

inline const double BAR = 300;
inline const int CYCLE_SECOND = 10;
inline const double WRITE_LAG = 300;
inline const double PRICE_BAND_PCT = 10.0;

// cycle_times: the cron run times of the day (naive ET): every 5 minutes 4:00:10-19:55:10
// the day's regular close minute (960, or the early close: 780 on 11/27; review 11/20: the replay used 16:00 always)
inline int replay_close_minute(const std::string &day) {
    static const osacal::Closes c = osacal::from_env();
    return osacal::close_minute(day, c);
}
inline std::string hm_of_minute(int m) { char b[8]; std::snprintf(b, sizeof b, "%02d:%02d", m / 60, m % 60); return b; }
inline std::vector<std::string> cycle_times(const std::string &day) {
    std::vector<std::string> out;
    // the last cycle 5 minutes before the extended end (19:55, or 16:55 after a 13:00 close)
    std::string last = hm_of_minute(replay_close_minute(day) + 240 - 5);
    double t0 = entry_discipline::naive_et(day + "T04:00:10"), end = entry_discipline::naive_et(day + "T" + last + ":10");
    for(double t = t0; t <= end; t += BAR) out.push_back(secs_iso(t));
    return out;
}

// BarStore: each symbol's bars (naive ET), loaded once, served cut to the bars that had closed at the replay time
class BarStore {
public:
    using Fetch = std::function<std::optional<mtf::TB>(const std::string &)>;
    BarStore(Fetch fetch, const std::string &day, int lookback_days = 21) : fetch_(std::move(fetch)) {
        long long d = mtf::day_of(entry_discipline::naive_et(day + "T12:00:00"));
        first_ = double(d - lookback_days) * 86400.0;
        end_ = double(d + 1) * 86400.0;
    }
    std::set<std::string> missing;

    const mtf::TB &full(const std::string &symbol) {
        auto it = bars_.find(symbol);
        if(it != bars_.end()) return it->second;
        mtf::TB keep;
        try {
            auto got = fetch_(symbol);
            if(got) {                                       // sorted by time (_eastern), then cut to the window
                std::vector<size_t> idx(got->size());
                for(size_t i = 0; i < idx.size(); i++) idx[i] = i;
                std::stable_sort(idx.begin(), idx.end(), [&](size_t a, size_t b) { return got->t[a] < got->t[b]; });
                for(size_t i : idx)
                    if(got->t[i] >= first_ && got->t[i] < end_) keep.push(got->t[i], got->o[i], got->h[i], got->l[i], got->c[i], got->v[i]);
            }
        } catch(const std::exception &) {
        }
        if(keep.size() == 0) missing.insert(symbol);
        return bars_[symbol] = keep;
    }
    // the bars that had closed by now (start + 5 minutes <= now)
    mtf::TB until(const std::string &symbol, const std::string &now) {
        const mtf::TB &b = full(symbol);
        double cut = entry_discipline::naive_et(now) - BAR;
        return b.where([&](size_t i) { return b.t[i] <= cut; });
    }
    // the bars that start in [start, end), both rounded down to the bar
    std::vector<size_t> between(const std::string &symbol, const std::string &start, const std::string &end) {
        const mtf::TB &b = full(symbol);
        double first = std::floor(entry_discipline::naive_et(start) / BAR) * BAR, last = std::floor(entry_discipline::naive_et(end) / BAR) * BAR;
        std::vector<size_t> out;
        for(size_t i = 0; i < b.size(); i++) if(b.t[i] >= first && b.t[i] < last) out.push_back(i);
        return out;
    }

private:
    Fetch fetch_;
    double first_ = 0, end_ = 0;
    std::map<std::string, mtf::TB> bars_;
};

inline Opt f_(const J &v) {
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { double d; if(reg::py_float_str(v.get<std::string>(), d)) return d; }
    return std::nullopt;
}

// price_rejection: why the broker would reject a limit order as priced too far through the last price, else ''
inline std::string price_rejection(const J &o, const J &last_j, double band) {
    Opt limit = f_(get(o, "limit_price"));
    if(py_str(get(o, "order_type")) != "LIMIT" || !limit || !py_truthy(last_j) || band == 0) return "";
    double last = fnum(last_j, "last");
    char b[256], g[32];
    std::snprintf(g, sizeof g, "%g", band);
    std::string sym = py_str(get(o, "symbol"));
    if(py_str(o.at("side")) == "SELL" && *limit < last * (1 - band / 100)) {
        std::snprintf(b, sizeof b, "%s sell limit %.2f is more than %s%% under the last %.2f", sym.c_str(), *limit, g, last);
        return b;
    }
    if(py_str(o.at("side")) == "BUY" && *limit > last * (1 + band / 100)) {
        std::snprintf(b, sizeof b, "%s buy limit %.2f is more than %s%% over the last %.2f", sym.c_str(), *limit, g, last);
        return b;
    }
    return "";
}

inline std::string session_of_order(const J &o) { return o.contains("support_trading_session") ? py_str(o.at("support_trading_session")) : "CORE"; }

// fill_price: one working order in one bar, or none. Outside 9:30-16:00 only session-ALL limits fill
inline Opt fill_price(const J &o, double bo, double hi, double lo, bool core) {
    std::string kind = py_str(o.at("order_type")), side = py_str(o.at("side"));
    if(!core && (kind != "LIMIT" || session_of_order(o) != "ALL")) return std::nullopt;
    Opt limit = f_(get(o, "limit_price")), stop = f_(get(o, "stop_price"));
    if(kind == "MARKET") return bo;
    if(kind == "LIMIT" && side == "BUY" && limit && lo < *limit) return std::min(*limit, bo);
    if(kind == "LIMIT" && side == "SELL" && limit && hi > *limit) return std::max(*limit, bo);
    if(kind == "STOP_LOSS" && stop && lo <= *stop) return std::min(*stop, bo);
    return std::nullopt;
}

inline bool urgent_sell(const J &o) {
    std::string cid = o.contains("client_order_id") ? py_str(o.at("client_order_id")) : "";
    return py_str(o.at("side")) == "SELL" && (cid.find("xsv") != std::string::npos || cid.find("flv") != std::string::npos);
}

// ext_fill_price: pre-market / after-hours fills, pessimistic (a thin book fills where the market is, not on a wick)
inline Opt ext_fill_price(const J &o, double bo, long long bars_seen) {
    if(py_str(o.at("order_type")) != "LIMIT" || session_of_order(o) != "ALL") return std::nullopt;
    Opt limit = f_(get(o, "limit_price"));
    if(!limit) return std::nullopt;
    if(urgent_sell(o)) return bars_seen >= 2 ? Opt(std::min(*limit, bo)) : Opt();
    if(py_str(o.at("side")) == "BUY") return bo <= *limit ? Opt(*limit) : Opt();
    return bo >= *limit ? Opt(*limit) : Opt();
}

// ReplayBroker: the dry-run broker, filled from the bars instead of the cycle's last price
class ReplayBroker : public broker::DryRunBroker {
public:
    ReplayBroker(double cash, double band = PRICE_BAND_PCT, bool honest_ext = true) : DryRunBroker(cash, ""), band_(band), honest_ext_(honest_ext) {}

    J place(const J &orders, const J &combo) override {
        for(const auto &o : orders) {
            std::string why = price_rejection(o, get(prices_, py_str(o.at("symbol"))), band_);
            if(!why.empty()) throw broker::BrokerError("place: " + why, J(417), "OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE");
        }
        return DryRunBroker::place(orders, combo);
    }

    // advance: walk the bars between two cycles over the orders that were working, in time order
    void advance(BarStore &store, const std::string &start, const std::string &end) {
        std::set<std::string> syms;
        for(auto it = orders_.begin(); it != orders_.end(); ++it) if(py_str((*it)["status"]) == "SUBMITTED") syms.insert(py_str((*it)["symbol"]));
        for(const auto &symbol : syms) {
            const mtf::TB &b = store.full(symbol);
            for(size_t i : store.between(symbol, start, end)) {
                std::vector<std::string> mine;
                for(auto it = orders_.begin(); it != orders_.end(); ++it)
                    if(py_str((*it)["symbol"]) == symbol && py_str((*it)["status"]) == "SUBMITTED") mine.push_back(it.key());
                if(mine.empty()) break;
                int m = mtf::minute_of_day(b.t[i]);
                bool core = 570 <= m && m < replay_close_minute(civil_date(mtf::day_of(b.t[i])));
                std::stable_sort(mine.begin(), mine.end(), [&](const std::string &x, const std::string &y) {
                    bool xs = py_str(orders_[x]["order_type"]) == "STOP_LOSS", ys = py_str(orders_[y]["order_type"]) == "STOP_LOSS";
                    return xs && !ys;
                });
                for(const auto &cid : mine) {
                    J &o = orders_[cid];
                    if(py_str(o["status"]) != "SUBMITTED") continue;
                    Opt price;
                    if(!core && honest_ext_) {
                        long long n = (o.contains("_ext_bars") ? o["_ext_bars"].get<long long>() : 0) + 1;
                        o["_ext_bars"] = n;
                        price = ext_fill_price(o, b.o[i], n);
                    } else {
                        price = fill_price(o, b.o[i], b.h[i], b.l[i], core);
                    }
                    if(!price) continue;
                    o["status"] = "FILLED";
                    o["filled_qty"] = fnum(o["quantity"], "quantity");
                    o["filled_price"] = py_round(*price, 4);
                    if(py_truthy(get(o, "combo")))
                        for(auto jt = orders_.begin(); jt != orders_.end(); ++jt)
                            if(jt.key() != cid && get(*jt, "combo") == o["combo"] && py_str((*jt)["status"]) == "SUBMITTED") (*jt)["status"] = "CANCELLED";
                }
            }
        }
    }

protected:
    void match() override {}                 // fills only happen in advance(), never on a status query

private:
    double band_;
    bool honest_ext_;
};

// ---- the archived lists ----

struct ListVersion { std::string phase; double written = 0; std::string path; };

inline std::vector<ListVersion> list_versions(const std::string &reports_dir, const std::string &day, int days_before = 4) {
    static const std::regex LIST_RE(R"(^sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8})_(\d{6})\.csv$)");
    long long d = mtf::day_of(entry_discipline::naive_et(day + "T12:00:00"));
    auto compact = [](long long dn) { std::string s = civil_date(dn); return s.substr(0, 4) + s.substr(5, 2) + s.substr(8, 2); };
    std::string first = compact(d - days_before), last = compact(d);
    std::vector<std::string> order;
    std::map<std::string, std::pair<std::smatch, std::string>> found;
    std::map<std::string, std::array<std::string, 3>> groups;
    for(const char *sub : {"archive/history", "archive"}) {
        fs::path folder = fs::path(reports_dir) / sub;
        std::error_code ec;
        if(!fs::is_directory(folder, ec)) continue;
        std::vector<std::string> names;
        for(const auto &e : fs::directory_iterator(folder, ec)) names.push_back(e.path().filename().string());
        for(const auto &n : names) {
            std::smatch m;
            if(!std::regex_match(n, m, LIST_RE)) continue;
            if(!(first <= m[2].str() && m[2].str() <= last)) continue;
            if(!groups.count(n)) order.push_back(n);
            groups[n] = {m[1].str(), m[2].str(), m[3].str()};
            found[n].second = (folder / n).string();
        }
    }
    std::vector<ListVersion> out;
    for(const auto &n : order) {
        auto &g = groups[n];
        std::string s = g[1], c = g[2];
        double stamp = entry_discipline::naive_et(s.substr(0, 4) + "-" + s.substr(4, 2) + "-" + s.substr(6, 2) + "T" + c.substr(0, 2) + ":" + c.substr(2, 2) + ":" + c.substr(4, 2));
        struct stat stt;
        Opt mtime;
        if(::stat(found[n].second.c_str(), &stt) == 0)
            mtime = entry_discipline::utc_to_et(double(stt.st_mtim.tv_sec) + double(stt.st_mtim.tv_nsec) * 1e-9);
        double written = (mtime && stamp <= *mtime && *mtime <= stamp + 3600) ? *mtime : stamp + WRITE_LAG;
        out.push_back({g[0], written, found[n].second});
    }
    std::stable_sort(out.begin(), out.end(), [](const ListVersion &a, const ListVersion &b) { return a.written < b.written; });
    return out;
}

inline std::string present(const std::string &path) {
    std::error_code ec;
    if(fs::exists(path, ec)) return path;
    fs::path moved = fs::path(path).parent_path() / "history" / fs::path(path).filename();
    return fs::exists(moved, ec) ? moved.string() : path;
}

inline void stage_lists(const std::vector<ListVersion> &versions, const std::string &work, const std::string &now, std::map<std::string, std::string> &staged) {
    double t = entry_discipline::naive_et(now);
    std::map<std::string, const ListVersion *> current;
    for(const auto &v : versions) if(v.written <= t) current[v.phase] = &v;
    fs::path reports = fs::path(work) / "screeners" / "sip" / "reports";
    for(const char *ph : {"", "pre", "regular", "post"}) {
        std::string phase = ph;
        fs::path target = reports / (phase.empty() ? std::string("sip_daytrade_top10.csv") : "sip_daytrade_top10_" + phase + ".csv");
        auto it = current.find(phase);
        std::error_code ec;
        if(it == current.end()) {
            fs::remove(target, ec);
            staged.erase(phase);
        } else if(!staged.count(phase) || staged[phase] != it->second->path) {
            fs::copy_file(present(it->second->path), target, fs::copy_options::overwrite_existing, ec);
            staged[phase] = it->second->path;
        }
    }
}

inline Opt start_cash(const std::string &ledger_file) {
    std::ifstream f(ledger_file);
    std::string line;
    while(std::getline(f, line)) {
        J r;
        if(!reg::loads(line, r)) return std::nullopt;
        if(eq(r, "event", "start_of_day") && py_truthy(get(r, "settled_cash"))) return reg::to_float(r.at("settled_cash"), "cash");
    }
    return std::nullopt;
}

// replay_day: the day through the C++ trader in work (its own ledgers); io: the trader's other hooks (no network)
// Result: what replay.ReplayResult gives validate.replay_trader (osa_sip_validate's trader section)
struct Result {
    long long lists = 0, cycles = 0;
    std::vector<J> trades;                  // report.day_trades rows (an Open one marked at the last price)
    J total = J::object();
    J refused = J::object();                // ticker -> the last refusal reason
    std::set<std::string> unfilled;         // entry buys placed that never filled
    std::vector<std::string> missing;       // tickers without bars
};

// replay_day: the day through the C++ trader in work (its own ledgers); io: the trader's other hooks.
// active_from "HH:MM" (or ""): the first cycle that runs (the cycles before it do nothing). res (when given): the
// ReplayResult summary
inline long long replay_day(const std::string &data_dir, const std::string &day, BarStore::Fetch fetch, const std::string &mode, const J &settings_,
                            const std::string &work, trader::Io io, bool honest_ext = true, const std::string &active_from = "",
                            Result *res = nullptr) {
    settings::TradePaths real{data_dir, "webull"}, tp{work, "webull"};
    auto versions = list_versions((fs::path(data_dir) / "screeners" / "sip" / "reports").string(), day);
    bool any = false;
    for(auto &v : versions) if(civil_date(mtf::day_of(v.written)) == day) { any = true; if(res) res->lists++; }
    if(!any) return 0;
    fs::create_directories(tp.mode_dir(mode));
    fs::create_directories(fs::path(work) / "screeners" / "sip" / "reports");
    fs::path validation = fs::path(data_dir) / "screeners" / "sip" / "validation";
    std::error_code ec;
    if(fs::is_directory(validation, ec) && !fs::exists(fs::path(work) / "screeners" / "sip" / "validation", ec))
        fs::create_directory_symlink(validation, fs::path(work) / "screeners" / "sip" / "validation", ec);
    if(fs::is_directory(real.mode_dir(mode), ec)) {
        std::vector<fs::path> past;
        for(const auto &e : fs::directory_iterator(real.mode_dir(mode), ec)) if(e.path().extension() == ".jsonl") past.push_back(e.path());
        std::sort(past.begin(), past.end());
        static const std::regex day_rx(R"(^\d{4}-\d{2}-\d{2}$)");
        for(auto &p : past) {
            std::string stem = p.stem().string();
            if(std::regex_match(stem, day_rx) && stem < day) fs::copy_file(p, fs::path(tp.mode_dir(mode)) / p.filename(), fs::copy_options::overwrite_existing, ec);
        }
    }
    Opt sc = start_cash(real.ledger_file(mode, day));
    ReplayBroker brk(sc ? *sc : fnum(attr(settings_, "dry_run_cash"), "cash"), PRICE_BAND_PCT, honest_ext);
    BarStore store(std::move(fetch), day);
    kill::KillSwitch ks(tp.mode_kill_file(mode), {tp.kill_file()}, "", std::map<std::string, std::string>{});
    std::string previous;
    std::map<std::string, std::string> staged;
    long long cycles = 0;
    std::string plan = (fs::path(work) / "screeners" / "sip" / "reports" / "sip_daytrade_top10.csv").string();
    for(const auto &now : cycle_times(day)) {
        if(!active_from.empty() && now.substr(11, 8) < active_from + ":00") continue;     // now.time() < active_from
        if(!previous.empty()) brk.advance(store, previous, now);
        stage_lists(versions, work, now, staged);
        trader::Io cio = io;
        cio.clock = [now] { return now; };
        cio.bars_loader = [&store, now](const std::string &t) -> std::optional<mtf::TB> { return store.until(t, now); };
        trader::Trader tr(mode, settings_, tp, brk, plan, cio, &ks, 0, true);
        // planner.eligible's ETF guard: the Python replay's trader_exclusion reads its environment's root ($OSA_DATA), not
        // the replay's source data_dir (the gate runs both sides on a scratch $OSA_DATA), with the wall clock
        tr.etf_guard_root = etf_fast::trader_root();
        std::string hm = now.substr(11, 5);
        int cm = replay_close_minute(day);
        if(hm == hm_of_minute(cm - 5) || hm == hm_of_minute(cm + 240 - 5)) tr.scheduled_flatten();
        else tr.cycle();
        cycles++;
        previous = now;
    }
    std::string close = day + "T20:00:00";
    if(!previous.empty()) brk.advance(store, previous, close);
    trader::Io cio = io;
    cio.clock = [close] { return close; };
    trader::Trader tr(mode, settings_, tp, brk, plan, cio, &ks, 0, false);
    tr.etf_guard_root = etf_fast::trader_root();
    tr.sync();
    if(res) {
        res->cycles = cycles;
        J records = ledger::Writer::read_records_py(tp.ledger_file(mode, day));
        auto d = report::day_trades(day, records, report::goals(settings_).first, io.closes);
        res->trades = d.trades;
        res->total = d.total;
        // mark_open: a position still held at the end is marked at the last bar (the day's net is not flattered)
        std::map<std::string, long long> held;
        for(auto &p : ledger::fold(records).held()) held[p.first] = p.second->shares();
        std::string after = secs_iso(entry_discipline::naive_et(close) + BAR);
        for(auto &t : res->trades) {
            std::string tk = py_str(t.at("Ticker"));
            if(t.at("Result") != J("Open") || !held.count(tk) || !held[tk]) continue;
            mtf::TB b = store.until(tk, after);
            if(b.size() == 0) continue;
            double last = b.c[b.size() - 1];
            double net = py_round(t.at("Net").get<double>() + double(held[tk]) * (last - t.at("Avg_Buy").get<double>()), 2);
            t["Net"] = net;
            t["Net_Pct"] = py_truthy(t.at("Cost")) ? J(py_round(net / t.at("Cost").get<double>(), 5)) : J();
            t["Result"] = "Open (marked at the last price)";
        }
        std::vector<double> nets;
        for(auto &t : res->trades) nets.push_back(t.at("Net").get<double>());
        res->total["Net"] = nets.empty() ? J(0LL) : J(py_round(py_sum(nets), 2));
        std::set<std::string> traded;
        for(auto &t : res->trades) traded.insert(py_str(t.at("Ticker")));
        for(const auto &r : records) {
            if(eq(r, "event", "refused")) res->refused[py_str(r.at("ticker"))] = r.at("reason");
            if(eq(r, "event", "placed")) {
                const J &in = r.at("intent");
                if(eq(in, "purpose", "entry") && !traded.count(py_str(in.at("ticker")))) res->unfilled.insert(py_str(in.at("ticker")));
            }
        }
        res->missing.assign(store.missing.begin(), store.missing.end());
    }
    return cycles;
}

}  // namespace replay
}  // namespace otr

#endif
