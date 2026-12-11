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

// yahoo_child.h: the C++ programs' market data reads of the yfinance child's interface (python/osa_yahoo/yahoo_child.py
// argv and JSON): the toxicity check's yahoo_info, the backup of the trader's bars (cli.yahoo_bars_loader), the news
// slots' 5 minute volumes (news_slots._fetch), the news hot list's reads, the engine feeder's profile, the TAM / FAM
// bars and the patterns' day bars. Two children answer the same interface (the owner 2026-11-20: "replace yfinance with
// Alpaca and Finviz", "yfinance is the backup"):
//   reader    cpp/bin/osa_market_reader (Alpaca market data + Finviz Elite, C++)
//   yfinance  python -m osa_yahoo.yahoo_child (PYTHONPATH the repo's python/)
// The data feeds switch (cpp/osa_fetch/data_feeds.h, $OSA_DATA/flags/data_feeds) orders them: paid = the reader first,
// yfinance the backup; free = yfinance first, the reader (Alpaca IEX, no Finviz) the backup. The backup runs when the
// first child fails (an {"error"} answer, an empty answer is a DataError too, no JSON, a time-out) in the time left
// (the reader first gets 40 % of the time, yfinance first 60 %); the multi-symbol modes (news_runner_bars, news_daily,
// hold_history) ask the backup for the symbols the first answer lacks and merge them; the info modes (yahoo_info,
// news_info, engine_info) fill, once, the required keys the first answer lacks from the backup, and the slow keys
// (operatingCashflow) from a 7 day fill record in var/osa_market_reader/fill. A reader time-out or request failure
// puts yfinance first on the node for 5 minutes (var/osa_market_reader/reader_failing). OSA_YAHOO_CHILD_SOURCE=
// reader | yfinance forces one child (tests); a stderr line names the child that answered (OSA_YAHOO_CHILD_LOG=0: none).
// One child a call (posix_spawn, safe from worker threads), killed after its time; it inherits the environment (keys
// never on its command line).

#ifndef OSA_TRADER_YAHOO_CHILD_H
#define OSA_TRADER_YAHOO_CHILD_H

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <cstdio>
#include <cstring>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "../osa_fetch/data_feeds.h"
#include "../osa_fetch/fetch_common.h"
#include "mtf.h"
#include "pyjson.h"
#include "trader_py.h"

extern char **environ;

namespace otr {
namespace yahoo_child {

// A failure with Python's exception class name ("<type>: <message>" in a note)
struct ChildError : std::runtime_error {
    std::string type;
    ChildError(std::string t, const std::string &m) : std::runtime_error(m), type(std::move(t)) {}
};

inline double mono() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

inline std::string self_dir() {
    char buf[4096];
    ssize_t n = ::readlink("/proc/self/exe", buf, sizeof buf - 1);
    if(n <= 0) return "";
    buf[n] = 0;
    std::string p = buf;
    return p.substr(0, p.rfind('/'));
}

inline std::string repo_dir() {
    const char *o = std::getenv("OSA_REPO");                     // osa_prod's wrapper
    if(o && *o) return o;
    std::string p = self_dir();                                  // else this binary's repo (<repo>/cpp/bin); never osa_public
    if(p.empty()) { const char *h = std::getenv("HOME"); return std::string(h ? h : "") + "/git/osa_prod"; }
    for(int i = 0; i < 2; i++) p = p.substr(0, p.rfind('/'));
    return p;
}

inline bool exists(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0; }

// cpp/bin/osa_market_reader: $OSA_MARKET_READER, else next to this program, else the repo's cpp/bin ("" when none)
inline std::string reader_bin() {
    const char *e = std::getenv("OSA_MARKET_READER");
    if(e && *e) return exists(e) ? e : "";
    std::string s = self_dir() + "/osa_market_reader";
    if(exists(s)) return s;
    s = repo_dir() + "/cpp/bin/osa_market_reader";
    return exists(s) ? s : "";
}
inline bool yfinance_there() { return exists(repo_dir() + "/python/osa_yahoo/yahoo_child.py"); }

// one child: argv + environment -> its JSON answer; {"error": "<Type>: <message>"} raises ChildError
inline J spawn(const std::vector<std::string> &argv, const std::vector<std::string> &envs, double limit, const std::string &who) {
    std::vector<char *> a, ev;
    for(auto &s : argv) a.push_back((char *)s.c_str());
    a.push_back(nullptr);
    for(auto &s : envs) ev.push_back((char *)s.c_str());
    ev.push_back(nullptr);
    int out[2];
    if(pipe2(out, O_CLOEXEC) != 0) throw ChildError("OSError", "pipe failed");
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, out[1], 1);
    posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_addopen(&fa, 2, "/dev/null", O_WRONLY, 0);
    pid_t pid = 0;
    int rc = posix_spawnp(&pid, a[0], &fa, nullptr, a.data(), ev.data());
    posix_spawn_file_actions_destroy(&fa);
    close(out[1]);
    if(rc != 0) { close(out[0]); throw ChildError("FileNotFoundError", "cannot start " + argv[0]); }
    std::string answer;
    double t0 = mono();
    char buf[65536];
    bool killed = false;
    for(;;) {
        struct pollfd pf = {out[0], POLLIN, 0};
        int r = ::poll(&pf, 1, 200);
        if(r > 0) {
            ssize_t k = read(out[0], buf, sizeof buf);
            if(k <= 0) break;
            answer.append(buf, (size_t)k);
        }
        if(mono() - t0 > limit) { ::kill(pid, SIGKILL); killed = true; break; }
    }
    close(out[0]);
    int st = 0;
    waitpid(pid, &st, 0);
    if(killed) throw ChildError("TimeoutError", "the " + who + " child did not answer within " + std::to_string((int)limit) + "s");
    J doc;
    // Python's json.loads (NaN / Infinity too: the news hot list's commands keep a bar's NaN as Python had it)
    try { doc = pyjson::loads(answer); } catch(...) { throw ChildError("RuntimeError", "the " + who + " child answered no JSON"); }
    if(doc.is_object() && doc.contains("error")) {
        std::string e = py_str(doc.at("error"));
        size_t c = e.find(": ");
        if(c != std::string::npos) throw ChildError(e.substr(0, c), e.substr(c + 2));
        throw ChildError("RuntimeError", e);
    }
    return doc;
}

// the reader is told its share of the time (OSA_MARKET_READER_DEADLINE, epoch s): no retry it has no time for
inline J run_reader(const std::vector<std::string> &args, double limit) {
    std::string bin = reader_bin();
    if(bin.empty()) throw ChildError("FileNotFoundError", "cpp/bin/osa_market_reader is not built in " + repo_dir());
    std::vector<std::string> argv = {bin};
    for(const auto &x : args) argv.push_back(x);
    std::vector<std::string> envs;
    for(char **e = environ; *e; e++) if(std::strncmp(*e, "OSA_MARKET_READER_DEADLINE=", 27) != 0) envs.push_back(*e);
    envs.push_back("OSA_MARKET_READER_DEADLINE=" + std::to_string((long long)std::time(nullptr) + (long long)limit));
    return spawn(argv, envs, limit, "osa_market_reader");
}

inline J run_yfinance(const std::vector<std::string> &args, double limit) {
    if(!yfinance_there()) throw ChildError("FileNotFoundError", "python/osa_yahoo/yahoo_child.py is missing in " + repo_dir());
    const char *py = std::getenv("OSA_PYTHON");
    std::vector<std::string> argv = {py && *py ? py : "python3", "-m", "osa_yahoo.yahoo_child"};
    for(const auto &x : args) argv.push_back(x);
    std::vector<std::string> envs;
    for(char **e = environ; *e; e++) if(std::strncmp(*e, "PYTHONPATH=", 11) != 0) envs.push_back(*e);
    envs.push_back("PYTHONPATH=" + repo_dir() + "/python");
    return spawn(argv, envs, limit, "yahoo");
}


// the keys an info answer should have (the backup fills the missing ones once); the split keys and news_info's
// operatingCashflow (no Finviz column) are optional: the slow keys below
inline const std::vector<std::string> &required_keys(const std::string &mode) {
    static const std::vector<std::string> none, yi = {"Market_Cap", "Float_Shares", "Shares_Outstanding", "High_52W", "EPS_TTM", "Country",
                                                     "Volume", "Avg_Volume_3M", "Price_To_Book", "Price_Now"},
        ni = {"totalCash", "floatShares", "shortPercentOfFloat", "marketCap", "averageVolume", "sharesOutstanding",
              "sector", "industry", "fullTimeEmployees"},
        ei = {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap", "longName", "shortName", "sector", "industry"};
    return mode == "yahoo_info" ? yi : mode == "news_info" ? ni : mode == "engine_info" ? ei : none;
}
// slow keys: filled from the backup at most once a symbol in SLOW_DAYS (kept in var/osa_market_reader/fill/)
inline const std::vector<std::string> &slow_keys(const std::string &mode) {
    static const std::vector<std::string> none, ni = {"operatingCashflow"};
    return mode == "news_info" ? ni : none;
}
inline const double SLOW_DAYS = 7;
inline const char *info_field(const std::string &mode) { return mode == "yahoo_info" ? "fund" : "info"; }
inline std::vector<std::string> missing_keys(const std::vector<std::string> &keys, const std::string &mode, const J &doc) {
    std::vector<std::string> out;
    const J &m = get(doc, info_field(mode));
    for(auto &k : keys) if(!m.is_object() || !m.contains(k) || m.at(k).is_null()) out.push_back(k);
    return out;
}

inline void note(const std::string &line) {
    const char *q = std::getenv("OSA_YAHOO_CHILD_LOG");
    if(q && std::string(q) == "0") return;
    std::fprintf(stderr, "INFO yahoo_child: %s\n", line.c_str());
}

inline std::string state_dir() {
    const char *v = std::getenv("OSAvar");
    return (v && *v ? std::string(v) : osafeeds::data_dir() + "/var") + "/osa_market_reader";
}
// "reader failing": a reader time-out or request failure sends the next calls of the node to yfinance first for
// READER_PAUSE seconds (the reader is then the backup; its first good answer ends the pause)
inline const double READER_PAUSE = 300;
inline std::string pause_file() { return state_dir() + "/reader_failing"; }
inline bool reader_paused() {
    struct stat st;
    return ::stat(pause_file().c_str(), &st) == 0 && (double)(std::time(nullptr) - st.st_mtime) < READER_PAUSE;
}
inline bool pausing_error(const ChildError &e) {
    return e.type == "TimeoutError" || e.type == "FetchError" || e.type == "JSONDecodeError" || e.type == "RuntimeError";
}
inline void set_reader_paused(bool on) {
    if(!on) { ::unlink(pause_file().c_str()); return; }
    std::error_code ec;
    std::filesystem::create_directories(state_dir(), ec);
    osafetch::atomic_write_file(pause_file(), std::to_string((long long)std::time(nullptr)) + "\n");
}

// the children in the order of the data feeds switch (or the one OSA_YAHOO_CHILD_SOURCE forces)
inline std::vector<std::string> source_order() {
    const char *f = std::getenv("OSA_YAHOO_CHILD_SOURCE");
    std::string forced = f ? f : "";
    if(forced == "reader" || forced == "yfinance") return {forced};
    if(osafeeds::mode() == "free" || reader_paused()) return {"yfinance", "reader"};
    return {"reader", "yfinance"};
}

// the multi-symbol modes: the index of the first symbol argument (the backup is asked for the missing symbols only)
inline size_t symbols_from(const std::string &mode) {
    return mode == "news_runner_bars" ? 1 : (mode == "news_daily" || mode == "hold_history") ? 4 : 0;
}
inline std::vector<std::string> missing_symbols(const std::vector<std::string> &args, const J &doc) {
    std::vector<std::string> out;
    size_t k = symbols_from(args.empty() ? "" : args[0]);
    if(!k) return out;
    const J &b = get(doc, "bars");
    for(size_t i = k; i < args.size(); i++)
        if((!b.is_object() || !b.contains(args[i])) && std::find(out.begin(), out.end(), args[i]) == out.end()) out.push_back(args[i]);
    return out;
}

inline std::string safe_name(const std::string &s) {
    std::string o;
    for(unsigned char c : s) o += (std::isalnum(c) || c == '.' || c == '-') ? (char)c : '_';
    return o;
}
// the slow-key record of a symbol: {"t": epoch, "keys": {...}} (null: none or older than SLOW_DAYS)
inline J slow_record(const std::string &mode, const std::string &sym) {
    std::string p = state_dir() + "/fill/" + mode + "_" + safe_name(sym) + ".json";
    std::ifstream f(p);
    if(!f) return J();
    std::stringstream ss; ss << f.rdbuf();
    try {
        J r = J::parse(ss.str());
        if(r.is_object() && r.contains("t") && r["t"].is_number() && (double)std::time(nullptr) - r["t"].get<double>() < SLOW_DAYS * 86400) return r;
    } catch(...) {}
    return J();
}
inline void save_slow_record(const std::string &mode, const std::string &sym, const J &keys) {
    std::error_code ec;
    std::filesystem::create_directories(state_dir() + "/fill", ec);
    osafetch::atomic_write_file(state_dir() + "/fill/" + mode + "_" + safe_name(sym) + ".json",
                                J{{"t", (long long)std::time(nullptr)}, {"keys", keys}}.dump() + "\n");
}

inline J run_child(const std::string &src, const std::vector<std::string> &args, double limit) {
    return src == "reader" ? run_reader(args, limit) : run_yfinance(args, limit);
}

// MODE ARGS... -> the first good answer (the backup in the time left); ChildError when every child failed (yfinance's
// error when it ran: it is the one a caller can act on)
inline J run(const std::vector<std::string> &args, double limit = 60) {
    std::string mode = args.empty() ? "" : args[0], what = mode + (args.size() > 1 ? " " + args[1] : "");
    auto order = source_order();
    double t0 = mono();
    auto left = [&]() { return limit - (mono() - t0); };
    std::optional<ChildError> reader_err, yf_err;
    for(size_t i = 0; i < order.size(); i++) {
        bool backup_left = i + 1 < order.size();
        if(left() <= 0.5) break;
        const std::string &src = order[i];
        // the reader's share is 40 % when yfinance follows (yfinance needs the longer time); the backup gets the rest
        double budget = backup_left ? std::max((src == "reader" ? 0.4 : 0.6) * limit, 1.0) : left();
        budget = std::min(budget, left());
        J doc;
        try {
            doc = run_child(src, args, budget);
        } catch(const ChildError &e) {
            note(what + ": " + src + " failed (" + e.type + ": " + std::string(e.what()).substr(0, 120) + ")" + (backup_left ? ", trying the backup" : ""));
            (src == "reader" ? reader_err : yf_err) = e;
            if(src == "reader" && pausing_error(e) && !std::getenv("OSA_YAHOO_CHILD_SOURCE")) set_reader_paused(true);
            continue;
        }
        if(src == "reader" && reader_paused()) set_reader_paused(false);
        if(doc.is_object() && !doc.contains("source") && src == "yfinance") doc["source"] = "yfinance";
        std::string other = backup_left ? order[i + 1] : "";
        std::string how = src + " answered";
        // multi-symbol modes: the symbols the first child has no bars for, from the backup
        auto miss = missing_symbols(args, doc);
        if(!miss.empty() && !other.empty() && left() > 0.5) {
            std::vector<std::string> a2(args.begin(), args.begin() + (long)symbols_from(mode));
            a2.insert(a2.end(), miss.begin(), miss.end());
            try {
                J more = run_child(other, a2, left());
                const J &mb = get(more, "bars");
                std::string got;
                if(mb.is_object()) for(auto it = mb.begin(); it != mb.end(); ++it) { doc["bars"][it.key()] = it.value(); got += " " + it.key(); }
                if(get(more, "failed").is_array()) for(auto &f : more["failed"]) doc["failed"].push_back(f);
                how += ", " + other + " for" + (got.empty() ? std::string(" none of the missing") : got);
            } catch(const ChildError &e) {
                how += " (" + other + " for the missing symbols failed: " + e.type + ")";
            }
            auto still = missing_symbols(args, doc);
            if(still.empty()) doc.erase("missing");
            else { doc["missing"] = J::array(); for(auto &s : still) doc["missing"].push_back(s); }
        } else if(symbols_from(mode) && doc.is_object() && doc.contains("missing") && miss.empty()) doc.erase("missing");
        // info modes: the required keys the first answer lacks, once from the backup; the slow keys from the fill record
        // (or, once in SLOW_DAYS, from the backup)
        if(!required_keys(mode).empty()) {
            const char *fld = info_field(mode);
            if(!doc[fld].is_object()) doc[fld] = J::object();
            auto need = missing_keys(required_keys(mode), mode, doc);
            auto slow = missing_keys(slow_keys(mode), mode, doc);
            std::string sym = args.size() > 1 ? args[1] : "";
            J rec = slow.empty() ? J() : slow_record(mode, sym);
            if(!rec.is_null()) {
                for(auto &k : slow) if(rec["keys"].is_object() && rec["keys"].contains(k)) doc[fld][k] = rec["keys"][k];
                slow.clear();
            }
            if((!need.empty() || !slow.empty()) && !other.empty() && left() > 0.5) {
                try {
                    J more = run_child(other, args, left());
                    const J &mm = get(more, fld);
                    std::string filled;
                    for(auto &k : need) if(mm.is_object() && mm.contains(k) && !mm.at(k).is_null()) { doc[fld][k] = mm.at(k); filled += " " + k; }
                    if(!slow.empty()) {
                        J keep = J::object();
                        for(auto &k : slow) if(mm.is_object() && mm.contains(k) && !mm.at(k).is_null()) { doc[fld][k] = keep[k] = mm.at(k); filled += " " + k; }
                        save_slow_record(mode, sym, keep);
                    }
                    if(mode == "yahoo_info")
                        for(const char *k : {"Last_Split_Factor", "Last_Split_Date"})
                            if(!doc[fld].contains(k) && mm.is_object() && mm.contains(k) && !mm.at(k).is_null()) { doc[fld][k] = mm.at(k); filled += std::string(" ") + k; }
                    how += ", " + other + " filled" + (filled.empty() ? " nothing" : filled);
                } catch(const ChildError &e) {
                    how += " (" + other + " for the missing keys failed: " + e.type + ")";
                }
            }
            if(mode == "yahoo_info") {
                doc["ok"] = !doc[fld].empty();
                if(!doc[fld].empty()) doc.erase("note");
            }
        }
        note(what + ": " + how);
        return doc;
    }
    if(yf_err) throw *yf_err;
    if(reader_err) throw *reader_err;
    throw ChildError("TimeoutError", "no market data child answered within " + std::to_string((int)limit) + "s");
}

// The Yahoo backup of the trader's bars: extended hours, the bars' times as naive ET (nullopt: no bars / failure)
inline std::optional<mtf::TB> bars(const std::string &symbol, const std::string &period, const std::string &interval) {
    try {
        J doc = run({"bars", symbol, period, interval});
        const J &b = get(doc, "bars");
        if(!b.is_array() || b.empty()) return std::nullopt;
        mtf::TB tb;
        for(const auto &r : b) tb.push(entry_discipline::utc_to_et(fnum(r[0], "t")), fnum(r[1], "o"), fnum(r[2], "h"), fnum(r[3], "l"), fnum(r[4], "c"), fnum(r[5], "v"));
        return tb;
    } catch(const std::exception &) {
        return std::nullopt;
    }
}

// news_slots._fetch's Yahoo half: the rows [[ISO time, volume]] (null: Yahoo had no bars); raises ChildError
inline J slot(const std::string &symbol, const std::string &period, const std::string &start_iso, const std::string &end_iso) {
    std::vector<std::string> a = {"slot", symbol, period, start_iso};
    if(!end_iso.empty()) a.push_back(end_iso);
    return get(run(a), "rows");
}

}  // namespace yahoo_child
}  // namespace otr

#endif
