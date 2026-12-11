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

// agent_context.h: what the AI agent core's agent decides from - the context bundle of one decision point
// (agent/<day>/context_<point>_<stamp>.json), as the agent runner writes it before it asks the agent.
//
// The C++ production version of python/osa_sip/osa_sip/cores/agent.py build_context / write_context / RULES /
// _atomic_json (the Python file stays the development version and the reference; tests:
// automate/tests/run_osa_agent_runner_tests.sh, byte equal on the same core files). The reader side (validate,
// read, controls) is agent.h.
//
// Times are naive local (TZ) wall times in microseconds (the same scale as agent::mtime_us), written the way Python's
// datetime.isoformat() writes them. The CSV lists are read as Python's csv.DictReader reads them (text values,
// None for a short row), the virtual ledger as read_text().splitlines() + json.loads per line.

#ifndef OSA_TRADER_AGENT_CONTEXT_H
#define OSA_TRADER_AGENT_CONTEXT_H

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <string>
#include <vector>

#include "agent.h"
#include "settings.h"

namespace otr {
namespace agent {

// An error the Python runner does not catch (a traceback there, exit 1): what and its Python class
struct Uncaught : std::runtime_error {
    std::string kind;
    Uncaught(const std::string &k, const std::string &m) : std::runtime_error(m), kind(k) {}
};

// ---- naive wall times (microseconds; days_from_civil * 86400e6 + the time of day)

inline long long wall_now_us() {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    time_t sec = ts.tv_sec;
    struct tm lt;
    localtime_r(&sec, &lt);
    long long secs = days_from_civil(lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday) * 86400LL + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec;
    return secs * 1000000LL + ts.tv_nsec / 1000;
}

inline long long floor_div(long long a, long long b) { long long q = a / b; if((a % b) && ((a < 0) != (b < 0))) q--; return q; }

// datetime.isoformat(): YYYY-MM-DDTHH:MM:SS[.ffffff] (the fraction only when it is not 0); seconds_only: timespec='seconds'
inline std::string iso_us(long long us, bool seconds_only = false) {
    long long secs = floor_div(us, 1000000), micro = us - secs * 1000000;
    long long days = floor_div(secs, 86400), tod = secs - days * 86400;
    int y, m, d;
    civil_from_days(days, y, m, d);
    char b[48];
    std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02lld:%02lld:%02lld", y, m, d, tod / 3600, (tod / 60) % 60, tod % 60);
    std::string s = b;
    if(!seconds_only && micro) { std::snprintf(b, sizeof b, ".%06lld", micro); s += b; }
    return s;
}
inline std::string day_of_us(long long us) { return iso_us(us, true).substr(0, 10); }
// now.strftime('%Y%m%d_%H%M%S')
inline std::string stamp_of_us(long long us) {
    std::string s = iso_us(us, true);
    return s.substr(0, 4) + s.substr(5, 2) + s.substr(8, 2) + "_" + s.substr(11, 2) + s.substr(14, 2) + s.substr(17, 2);
}
// "YYYY-MM-DDTHH:MM:SS[.ffffff]" (or a space for the T) -> microseconds; false when it is not one
inline bool parse_wall(const std::string &s, long long &us) {
    int y, mo, d, h, mi, se;
    char sep;
    if(s.size() < 19 || std::sscanf(s.c_str(), "%4d-%2d-%2d%c%2d:%2d:%2d", &y, &mo, &d, &sep, &h, &mi, &se) != 7) return false;
    if(sep != 'T' && sep != ' ') return false;
    long long micro = 0;
    if(s.size() > 19) {
        if(s[19] != '.' || s.size() > 26 || s.size() < 21) return false;
        std::string f = s.substr(20);
        for(char c : f) if(c < '0' || c > '9') return false;
        while(f.size() < 6) f += '0';
        micro = std::atoll(f.c_str());
    }
    us = (days_from_civil(y, mo, d) * 86400LL + h * 3600 + mi * 60 + se) * 1000000LL + micro;
    return true;
}

// ---- Python text and paths

// the code points of UTF-8 text decoded strictly (read_text()); Uncaught UnicodeDecodeError otherwise
inline std::vector<char32_t> text_cps(const std::string &bytes) {
    try {
        return pyjson::decode_utf8(bytes);
    } catch(const pyjson::PyError &e) {
        throw Uncaught("UnicodeDecodeError", e.what());
    }
}
inline std::string cps_utf8(const std::vector<char32_t> &cps, size_t from = 0, size_t to = std::string::npos) {
    std::string o;
    if(to > cps.size()) to = cps.size();
    for(size_t i = from; i < to; i++) pyjson::put_utf8(o, cps[i]);
    return o;
}
// universal newlines (open() in text mode, newline=None): \r\n and \r become \n
inline std::string universal_newlines(const std::string &s) {
    std::string o;
    o.reserve(s.size());
    for(size_t i = 0; i < s.size(); i++) {
        if(s[i] == '\r') { o += '\n'; if(i + 1 < s.size() && s[i + 1] == '\n') i++; }
        else o += s[i];
    }
    return o;
}
// Path(p).read_text(): the bytes, strictly UTF-8, universal newlines
inline std::string read_text(const std::string &path) {
    std::string bytes;
    try {
        bytes = pyjson::read_bytes(path);
    } catch(const pyjson::PyError &e) {
        throw Uncaught(std::string(e.what()).find("[Errno 2]") != std::string::npos ? "FileNotFoundError" : "OSError", e.what());
    }
    text_cps(bytes);
    return universal_newlines(bytes);
}
// str.isspace() of one code point (str.strip() with no argument strips these)
inline bool py_space(char32_t c) {
    return (c >= 0x09 && c <= 0x0D) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}
inline std::string py_strip_text(const std::string &s) {
    auto cps = pyjson::decode_utf8(s);
    size_t a = 0, b = cps.size();
    while(a < b && py_space(cps[a])) a++;
    while(b > a && py_space(cps[b - 1])) b--;
    return cps_utf8(cps, a, b);
}
// str.splitlines() on code points
inline std::vector<std::string> py_splitlines(const std::vector<char32_t> &cps) {
    std::vector<std::string> out;
    size_t start = 0, i = 0, n = cps.size();
    while(i < n) {
        char32_t c = cps[i];
        bool br = c == '\n' || c == '\r' || c == 0x0B || c == 0x0C || c == 0x1C || c == 0x1D || c == 0x1E ||
                  c == 0x85 || c == 0x2028 || c == 0x2029;
        if(!br) { i++; continue; }
        out.push_back(cps_utf8(cps, start, i));
        i += (c == '\r' && i + 1 < n && cps[i + 1] == '\n') ? 2 : 1;
        start = i;
    }
    if(start < n) out.push_back(cps_utf8(cps, start, n));
    return out;
}
// str(Path(p)): repeated slashes and '.' parts dropped, no trailing slash (no '..' resolving)
inline std::string py_path(const std::string &p) {
    if(p.empty()) return ".";
    std::vector<std::string> parts;
    size_t i = 0;
    while(i <= p.size()) {
        size_t j = p.find('/', i);
        if(j == std::string::npos) j = p.size();
        std::string part = p.substr(i, j - i);
        if(!part.empty() && part != ".") parts.push_back(part);
        i = j + 1;
    }
    std::string lead = p[0] == '/' ? (p.size() > 1 && p[1] == '/' && (p.size() < 3 || p[2] != '/') ? "//" : "/") : "";
    std::string o = lead;
    for(size_t k = 0; k < parts.size(); k++) { if(k) o += '/'; o += parts[k]; }
    return o.empty() ? "." : o;
}
inline std::string pjoin(const std::string &a, const std::string &b) { return py_path(a + "/" + b); }

// json.dump(doc, f, indent=1, default=str)
inline std::string dumps_indent1(const J &v) {
    std::string o;
    reg::dump_value(o, v, 0, false);
    return o;
}

// _atomic_json: the folder made, a mkstemp file (mode 600) '.<name>.XXXXXXXX' beside it, renamed over the path
inline std::string atomic_json(const std::string &path, const J &doc) {
    fs::path p(path);
    std::error_code ec;
    fs::create_directories(p.parent_path(), ec);
    std::string tmpl = (p.parent_path() / ("." + p.filename().string() + ".XXXXXXXX")).string();
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back('\0');
    int fd = ::mkstemp(buf.data());
    if(fd < 0) throw Uncaught("OSError", "[Errno " + std::to_string(errno) + "] " + std::strerror(errno) + ": " + pyjson::py_repr(tmpl));
    std::string text = dumps_indent1(doc);
    size_t off = 0;
    while(off < text.size()) {
        ssize_t w = ::write(fd, text.data() + off, text.size() - off);
        if(w < 0) { if(errno == EINTR) continue; int e = errno; ::close(fd); ::unlink(buf.data()); throw Uncaught("OSError", std::strerror(e)); }
        off += size_t(w);
    }
    ::close(fd);
    if(::rename(buf.data(), path.c_str()) != 0) { int e = errno; ::unlink(buf.data()); throw Uncaught("OSError", std::strerror(e)); }
    return path;
}

// ---- csv.DictReader (the excel dialect, strict off) on the text of a file opened in text mode

inline std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
    // text: universal newlines already (only \n ends a line)
    std::vector<std::vector<std::string>> out;
    size_t i = 0, n = text.size();
    while(i < n) {
        std::vector<std::string> rec;
        std::string f;
        enum { START_FIELD, IN_FIELD, IN_QUOTED, QUOTE_IN_QUOTED } st = START_FIELD;
        bool ended = false, any = false;
        while(i < n) {
            char c = text[i++];
            if(st == START_FIELD) {
                if(c == '\n') { if(any) rec.push_back(f); ended = true; break; }
                any = true;
                if(c == '"') st = IN_QUOTED;
                else if(c == ',') rec.push_back("");
                else { f += c; st = IN_FIELD; }
            } else if(st == IN_FIELD) {
                if(c == '\n') { rec.push_back(f); ended = true; break; }
                if(c == ',') { rec.push_back(f); f.clear(); st = START_FIELD; }
                else f += c;
            } else if(st == IN_QUOTED) {
                if(c == '"') st = QUOTE_IN_QUOTED;
                else f += c;
            } else {
                if(c == '"') { f += '"'; st = IN_QUOTED; }
                else if(c == ',') { rec.push_back(f); f.clear(); st = START_FIELD; }
                else if(c == '\n') { rec.push_back(f); ended = true; break; }
                else { f += c; st = IN_FIELD; }
            }
        }
        if(!ended) {   // the end of the text inside a record
            if(st == START_FIELD) { if(any) rec.push_back(f); }
            else rec.push_back(f);
        }
        out.push_back(rec);
    }
    return out;
}

// [{key: value | None}] of the first `limit` rows, only the keys of `keep` (in keep's order) that the row has
inline J dict_rows(const std::string &text, const std::vector<std::string> &keep, size_t limit) {
    auto rows = csv_rows(text);
    J out = J::array();
    if(rows.empty()) return out;
    const std::vector<std::string> &names = rows[0];
    size_t taken = 0;
    for(size_t r = 1; r < rows.size() && taken < limit; r++) {
        const auto &row = rows[r];
        if(row.empty()) continue;
        std::map<std::string, J> d;
        for(size_t k = 0; k < names.size(); k++) d[names[k]] = k < row.size() ? J(row[k]) : J();   // restval None
        J o = J::object();
        for(const auto &k : keep) { auto it = d.find(k); if(it != d.end()) o[k] = it->second; }
        out.push_back(o);
        taken++;
    }
    return out;
}

// ---- the context bundle

inline const J &RULES() {
    static const J r = J{
        {"session_plan", "Decide whether the core trades this session and at most how many entries (never more than "
                         "limits.entries). Only side 'long' exists for now."},
        {"pick_review", "Keep (in your order) or drop the picks of the current list. You cannot add tickers. A drop "
                        "means no new entry today."},
        {"sizing", "A size factor 0.1-1.0 per ticker; never above 1.0 (the trade limits stay)."},
        {"exits", "Only {\"exit\": \"target1\"} per ticker: sell everything at Target 1. You cannot widen an exit."},
        {"nightly_tune", "Proposals of trade-setting changes for the owner to review; never applied automatically."},
        {"trade_plan", "An ai_trader core's own entries: any number of {ticker, buy, stop, target, reason, shares or "
                       "dollars} with stop < buy < target. You size each trade yourself with shares (or dollars); "
                       "without them the trader uses the core's risk per trade. In virtual and paper no trade rule or "
                       "limit applies, only the account's cash; in live the owner's hard limits refuse an entry and "
                       "the soft limits alert the owner."}};
    return r;
}

inline const std::vector<std::string> &LIST_KEEP() {
    static const std::vector<std::string> v{"Ticker", "DT_Rank", "Day_Trade_Score", "Session_Score", "Collapse_Risk", "Sessions",
                                            "Buy_Start", "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_2", "Reward_Risk",
                                            "Entry_Style", "Entry_State", "Intraday_Trend", "Change", "RVOL", "ATR_Pct", "Reasons",
                                            "Warnings", "Regression_Adj"};
    return v;
}

// build_context: the payload of a point from the core's files. settings: null = none (no limits)
inline J build_context(const std::string &root_in, const std::string &point, long long now, const J &settings, const std::string *key) {
    std::string root = py_path(root_in);
    std::string reports = pjoin(root, "screeners/sip/reports");
    J lists = J::object();
    std::vector<std::string> names{"sip_daytrade_top10.csv"};
    for(const auto &p : PHASES()) names.push_back("sip_daytrade_top10_" + p + ".csv");
    for(const auto &name : names) {
        std::string path = pjoin(reports, name);
        std::error_code ec;
        if(!fs::exists(path, ec)) continue;
        lists[name.substr(0, name.size() - 4)] = dict_rows(read_text(path), LIST_KEEP(), 20);
    }
    // personal 11/30/2026: the AI traders are bound by no SIP rule. etc/agent_sip_free.on: the SIP lists lose the SIP's own
    // judgment (ranks, scores, levels, entry reads, reasons) and a "movers" pool is added: up to 40 of the market's top
    // movers from the newest gainers scan of the main root (var/osa_sip_run_cpp/driver/<stamp>/inputs/gainers.csv),
    // raw market data only, in ticker order (unranked). The agent picks from both; its trade plan may name any of them.
    J movers = J::array();
    std::error_code sfec;
    if(fs::exists(fs::path(root) / "etc" / "agent_sip_free.on", sfec)) {
        static const std::set<std::string> JUDGMENT{"DT_Rank", "Day_Trade_Score", "Session_Score", "Collapse_Risk", "Buy_Start",
            "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_2", "Reward_Risk", "Entry_Style", "Entry_State", "Reasons",
            "Warnings", "Regression_Adj"};
        for(auto it = lists.begin(); it != lists.end(); ++it)
            for(auto &row : it.value()) if(row.is_object()) for(const auto &k : JUDGMENT) row.erase(k);
        // the main root: <main>/cores/<name> is a core's root
        fs::path main = fs::path(root).parent_path().parent_path();
        fs::path drv = main / "var" / "osa_sip_run_cpp" / "driver";
        std::string newest;
        for(fs::directory_iterator di(drv, sfec), end; !sfec && di != end; di.increment(sfec)) {
            std::string n = di->path().filename().string();
            if(n > newest && fs::exists(di->path() / "inputs" / "gainers.csv", sfec)) newest = n;
        }
        if(!newest.empty()) {
            J all = dict_rows(read_text((drv / newest / "inputs" / "gainers.csv").string()),
                              {"Ticker", "Price", "Change", "Volume", "Market_Cap", "Sector", "Industry", "Country", "ATR",
                               "High52_Dist", "Low52_Dist"}, 100000);
            std::vector<std::pair<double, J>> by;
            for(const auto &r : all) {
                double c = 0;
                try { c = std::stod(py_str(get(r, "Change"))); } catch(...) {}
                by.push_back({c, r});
            }
            std::stable_sort(by.begin(), by.end(), [](const auto &x, const auto &y) { return x.first > y.first; });
            std::vector<J> top;
            for(size_t i = 0; i < by.size() && i < 40; i++) top.push_back(by[i].second);
            std::sort(top.begin(), top.end(), [](const J &x, const J &y) { return py_str(get(x, "Ticker")) < py_str(get(y, "Ticker")); });
            for(auto &r : top) movers.push_back(r);
        }
    }
    std::string day = day_of_us(now);
    std::string ledger = pjoin(root, "trading/webull/virtual/" + day + ".jsonl");
    long long entries = 0, fills = 0, events = 0;
    std::error_code ec;
    if(fs::exists(ledger, ec)) {
        std::string bytes;
        try { bytes = pyjson::read_bytes(ledger); } catch(const pyjson::PyError &e) { throw Uncaught("OSError", e.what()); }
        for(const auto &line : py_splitlines(text_cps(bytes))) {
            J r;
            try { r = pyjson::loads(line); } catch(const pyjson::PyError &) { continue; }
            events++;
            if(!r.is_object()) throw Uncaught("AttributeError", "'" + human::type_name(r) + "' object has no attribute 'get'");
            if(py_eq(get(r, "event"), J("placed"))) {     // (r.get('intent') or {}).get('purpose') == 'entry'
                const J &intent = get(r, "intent");
                if(py_truthy(intent) && !intent.is_object())
                    throw Uncaught("AttributeError", "'" + human::type_name(intent) + "' object has no attribute 'get'");
                if(py_truthy(intent) && py_eq(get(intent, "purpose"), J("entry"))) entries++;
            }
            if(py_eq(get(r, "event"), J("status")) && py_eq(get(r, "status"), J("FILLED"))) fills++;
        }
    }
    J kj;
    if(key && !key->empty()) kj = *key;
    else if(has(STAMPED(), point)) kj = stamp_of_us(now);
    J payload = J::object();
    payload["key"] = kj;
    payload["phase"] = point == "session_plan" ? (key ? J(*key) : J()) : J();
    payload["now"] = iso_us(now, true);
    payload["lists"] = lists;
    if(!movers.empty()) payload["movers"] = movers;
    payload["trader_day"] = J{{"entries", entries}, {"fills", fills}, {"events", events}};
    if(!settings.is_null()) {
        payload["limits"] = J{{"entries", entry_limits(settings)}, {"size_factor", J::array({SIZE_LO, SIZE_HI})},
                              {"max_position_dollars", attr(settings, "max_position_dollars")},
                              {"max_open_positions", attr(settings, "max_open_positions")},
                              {"max_daily_loss", attr(settings, "max_daily_loss")},
                              {"max_risk_per_trade", attr_or(settings, "max_risk_per_trade", J())},
                              {"trade_plan_max", TRADE_PLAN_MAX}};
        // personal 11/27 "remove all limits": with etc/agent_self_tune_any.on the agent may change any trade setting
        // (agent_runner.h self_tune), so it sees them all
        std::error_code aec;
        if((point == "trade_plan" || point == "nightly_tune") && fs::exists(fs::path(root) / "etc" / "agent_self_tune_any.on", aec)) {
            payload["self_tune_any"] = true;
            payload["your_settings"] = settings;
        }
        if(point == "trade_plan" && fs::exists(fs::path(root) / "etc" / "agent_blank_slate.on", aec)) {
            std::ifstream pf((fs::path(root) / "agent" / "playbook.md").string());
            std::stringstream ss;
            ss << pf.rdbuf();
            payload["your_playbook"] = ss.str().empty() ? J("(empty: you have not written one yet)") : J(ss.str());
        }
    }
    return payload;
}

// write_context: agent/<day>/context_<point>_<stamp>.json with the schema it answers in, the deadline and the decision
// file it must write; returns its path
inline std::string write_context(const std::string &root_in, const std::string &point, long long now, const J &payload, const J &cfg) {
    std::string root = py_path(root_in), day = day_of_us(now), stamp = stamp_of_us(now);
    const J &pk = get(payload, "key");
    std::string key = py_truthy(pk) ? py_str(pk) : stamp;
    std::string name = "context_" + point + "_" + stamp + ".json";
    const J &dls = get(cfg, "deadlines");
    J deadline = dls.is_object() && dls.contains(point) ? dls.at(point) : DEFAULT_DEADLINES().at(point);
    const Spec &spec = schema(point);
    J ds = J::object();
    ds["schema"] = point + "/1";
    for(const auto &kv : spec.required) ds[kv.first] = kind_name(kv.second);     // 'schema' -> 'str', in the first place
    J opt = J::object();
    for(const auto &kv : spec.optional) opt[kv.first] = kind_name(kv.second);
    ds["optional"] = opt;
    J doc = J::object();
    doc["side"] = "long";
    doc["point"] = point;
    doc["created"] = iso_us(now, true);
    doc["day"] = day;
    doc["context_file"] = name;
    doc["deadline_sec"] = deadline;
    doc["decision_file"] = py_path(decision_path(root, day, point, key));
    doc["decision_schema"] = ds;
    doc["rules"] = RULES().at(point);
    for(auto it = payload.begin(); it != payload.end(); ++it) doc[it.key()] = it.value();
    return atomic_json(pjoin(day_dir(root, day), name), doc);
}

}  // namespace agent
}  // namespace otr

#endif
