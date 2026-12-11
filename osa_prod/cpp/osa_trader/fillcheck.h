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

// fillcheck.h: the fill check in C++ (python/osa_sip/osa_sip/broker/fillcheck.py, which stays the development
// version and the reference): every fill the broker reported, held against the 5 minute bars around it. Read only:
// it reads the ledgers and bars and writes its own CSV files (trader/fills/<mode>_<day>.csv and the mode's all-days
// trader/sip_trader_fills_<mode>.csv, each with its internal twin); it never places, changes or cancels an order
// and never touches the kill switch.
//
// The all-days file is pd.concat of the day files read back with pd.read_csv: read_csv here infers the column types
// as pandas does (int64 / float64 / bool / object, the default NA strings) and concat upcasts them the same way, so
// the file is the same bytes.

#ifndef OSA_TRADER_FILLCHECK_H
#define OSA_TRADER_FILLCHECK_H

#include <cmath>
#include <filesystem>
#include <functional>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "../osa_sip_run/sip_run_csv.h"
#include "../osa_sip_run/sip_run_select.h"
#include "../osa_sip_run/sip_run_outputs.h"
#include "csv_frame.h"
#include "entry_discipline.h"
#include "ledger.h"
#include "mtf.h"
#include "trader_py.h"

namespace otr {
namespace fillcheck {

namespace fs = std::filesystem;

inline const double BAR = 300, TICK = 0.005, LATE_MIN = 15.0;
inline const std::vector<std::string> &COLUMNS() {
    static const std::vector<std::string> c = {"Day", "Mode", "Ticker", "Leg", "Purpose", "Side", "Type", "Session", "Placed", "Seen", "Shares",
                                               "Order_Price", "Fill_Price", "Bar_Low", "Bar_High", "In_Range", "Through_At", "Minutes_Late",
                                               "Gap_Per_Share", "Gap_Dollars", "Suspect", "Flags"};
    return c;
}

// base._f: float(value), else none (NaN stays NaN)
inline Opt f(const J &v) {
    if(v.is_number()) return v.get<double>();
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(v.is_string()) {
        try { return reg::to_float(v, "f"); } catch(...) { return std::nullopt; }
    }
    return std::nullopt;
}
inline bool truthy_f(const Opt &x) { return x && *x != 0.0; }

// pd.Timestamp(text) of a naive ET ledger time, as seconds
inline double ts(const J &v) { return entry_discipline::naive_et(py_str(v)); }

// str(pd.Timestamp)[a:b]: 'YYYY-MM-DD HH:MM:SS[.ffffff]'
inline std::string ts_text(double t) {
    std::string s = secs_iso(t);
    if(s.size() > 10) s[10] = ' ';
    return s;
}

struct Fill {
    J intent = J::object();                                            // the placed intent with the replaces in
    std::string placed, seen;
    std::vector<std::tuple<std::string, J, J>> prices;                 // (time, limit, stop) in force from then
    double shares = 0, fill_price = 0;
};

// fills: one per increase of an order's filled quantity, with the order's own terms and the time it went in
inline std::vector<Fill> fills(const J &records) {
    std::map<std::string, Fill> placed;
    std::map<std::string, double> done;
    std::vector<Fill> out;
    for(const auto &r : records) {
        std::string ev = py_str(get(r, "event"));
        if(ev == "placed") {
            J i = py_truthy(get(r, "intent")) ? r.at("intent") : J::object();
            Fill fl;
            fl.intent = i;
            fl.placed = py_str(r.at("time"));
            fl.prices = {{fl.placed, get(i, "limit_price"), get(i, "stop_price")}};
            placed[py_str(get(i, "client_order_id"))] = fl;
        } else if(ev == "replaced" && placed.count(py_str(get(r, "client_order_id")))) {
            Fill &o = placed[py_str(get(r, "client_order_id"))];
            for(const char *k : {"limit_price", "stop_price", "quantity"})
                if(!get(r, k).is_null()) o.intent[k] = r.at(k);
            o.prices.push_back({py_str(r.at("time")), get(o.intent, "limit_price"), get(o.intent, "stop_price")});
        } else if(ev == "status") {
            std::string cid = py_str(get(r, "client_order_id"));
            double qty = py_truthy(get(r, "filled_qty")) ? reg::to_float(r.at("filled_qty"), "q") : 0.0;
            double d = done.count(cid) ? done[cid] : 0.0;
            if(!placed.count(cid) || qty <= d + 1e-9 || !truthy_f(f(get(r, "filled_price")))) continue;
            Fill x = placed[cid];
            x.seen = py_str(r.at("time"));
            x.shares = qty - d;
            x.fill_price = reg::to_float(r.at("filled_price"), "p");
            out.push_back(x);
            done[cid] = qty;
        }
    }
    return out;
}

inline Opt price_at(const Fill &fl, double when, const std::string &key) {
    Opt value = f(get(fl.intent, key.c_str()));
    if(fl.prices.empty()) return value;
    for(const auto &p : fl.prices)
        if(ts(J(std::get<0>(p))) <= when) value = f(key == "limit_price" ? std::get<1>(p) : std::get<2>(p));
    return value;
}

inline std::string f2(double x) { char b[64]; std::snprintf(b, sizeof b, "%.2f", x); return b; }

// check_fill: one fill against its bars (5 minute, naive ET). The COLUMNS row less Day and Mode
inline J check_fill(const Fill &fl, const mtf::TB &b) {
    double placed = ts(J(fl.placed)), seen = ts(J(fl.seen));
    double price = fl.fill_price;
    std::string side = py_str(get(fl.intent, "side")), kind = py_str(get(fl.intent, "order_type"));
    Opt limit = f(get(fl.intent, "limit_price")), stop = f(get(fl.intent, "stop_price"));
    J order_price = kind == "LIMIT" ? opt_json(limit) : kind == "STOP_LOSS" ? opt_json(stop) : J();
    J row = J::object();
    row["Ticker"] = get(fl.intent, "ticker");
    row["Leg"] = get(fl.intent, "leg");
    row["Purpose"] = get(fl.intent, "purpose");
    row["Side"] = get(fl.intent, "side");
    row["Type"] = get(fl.intent, "order_type");
    row["Session"] = get(fl.intent, "session");
    row["Placed"] = ts_text(placed).substr(11, 8);
    row["Seen"] = ts_text(seen).substr(11, 8);
    row["Shares"] = (long long)py_round_int(fl.shares);
    row["Order_Price"] = order_price;
    row["Fill_Price"] = price;
    row["Bar_Low"] = J();
    row["Bar_High"] = J();
    row["In_Range"] = J();
    row["Through_At"] = "";
    row["Minutes_Late"] = J();
    row["Gap_Per_Share"] = 0.0;
    row["Gap_Dollars"] = 0.0;
    row["Suspect"] = false;
    row["Flags"] = "";
    std::vector<std::string> flags;
    double gap = 0.0;
    double bad = side == "BUY" ? 1 : -1;
    if(kind == "LIMIT" && limit && bad * (price - *limit) > TICK) {
        flags.push_back(std::string(side == "BUY" ? "over the buy" : "under the sell") + " limit " + f2(*limit));
        gap = std::fabs(price - *limit);
    }
    double p0 = std::floor(placed / BAR) * BAR;
    std::vector<size_t> w;
    for(size_t i = 0; i < b.size(); i++) if(b.t[i] >= p0 && b.t[i] < seen) w.push_back(i);
    if(b.size() && w.empty()) {
        double s0 = std::floor(seen / BAR) * BAR;
        for(size_t i = 0; i < b.size(); i++) if(b.t[i] >= p0 && b.t[i] <= s0) w.push_back(i);
    }
    if(!w.empty()) {
        double lo = NAN, hi = NAN;
        for(size_t i : w) {
            if(!std::isnan(b.l[i]) && (std::isnan(lo) || b.l[i] < lo)) lo = b.l[i];
            if(!std::isnan(b.h[i]) && (std::isnan(hi) || b.h[i] > hi)) hi = b.h[i];
        }
        bool in_range = lo - TICK <= price && price <= hi + TICK;
        row["Bar_Low"] = py_round(lo, 4);
        row["Bar_High"] = py_round(hi, 4);
        row["In_Range"] = in_range;
        if(!in_range) {
            double off = price < lo ? lo - price : price - hi;
            flags.push_back(std::string(price < lo ? "under" : "over") + " the bars' range " + f2(lo) + "-" + f2(hi));
            if(bad * (price - (price < lo ? lo : hi)) > 0) gap = std::max(gap, off);
        }
        std::string key = kind == "LIMIT" ? "limit_price" : kind == "STOP_LOSS" ? "stop_price" : "";
        std::vector<Opt> at;
        for(size_t i : w) at.push_back(key.empty() ? Opt() : price_at(fl, std::min(b.t[i] + BAR, seen), key));
        std::vector<bool> hit;
        if(kind == "LIMIT" && limit) {
            for(size_t j = 0; j < w.size(); j++)
                hit.push_back(at[j] && (side == "BUY" ? b.l[w[j]] < *at[j] - 1e-9 : b.h[w[j]] > *at[j] + 1e-9));
        } else if(kind == "STOP_LOSS" && stop) {
            for(size_t j = 0; j < w.size(); j++) hit.push_back(at[j] && b.l[w[j]] <= *at[j] + 1e-9);
        } else {
            for(size_t j = 0; j < w.size(); j++) hit.push_back(j == 0);
        }
        long first = -1;
        for(size_t j = 0; j < w.size(); j++) if(hit[j]) { first = (long)j; break; }
        if(first < 0) {
            bool reached = true;
            if(kind == "LIMIT" && limit) {
                reached = false;
                for(size_t j = 0; j < w.size(); j++)
                    if(at[j] && (side == "BUY" ? b.l[w[j]] <= *at[j] + TICK : b.h[w[j]] >= *at[j] - TICK)) reached = true;
            }
            if(!reached) flags.push_back("filled although the bars never reached its price");
        } else {
            double t0 = b.t[w[(size_t)first]];
            double late = std::max(0.0, (seen - (t0 + BAR)) / 60);
            row["Through_At"] = ts_text(t0).substr(11, 5);
            row["Minutes_Late"] = py_round(late, 1);
            if(late > LATE_MIN) {
                char bb[64];
                std::snprintf(bb, sizeof bb, "%.0f", late);
                flags.push_back(std::string("seen ") + bb + " min after the price went through");
            }
        }
    } else {
        flags.push_back("no bars");
    }
    row["Gap_Per_Share"] = py_round(gap, 4);
    row["Gap_Dollars"] = py_round(gap * double(row["Shares"].get<long long>()), 2);
    bool suspect = false;
    for(auto &x : flags) if(x != "no bars") suspect = true;
    row["Suspect"] = suspect;
    std::string fj;
    for(size_t i = 0; i < flags.size(); i++) fj += (i ? "; " : "") + flags[i];
    row["Flags"] = fj;
    return row;
}

// fetch(symbol) -> 5 minute bars (naive ET) covering the day, or nullopt; it may throw
using Fetch = std::function<std::optional<mtf::TB>(const std::string &)>;

inline std::vector<J> check_day(const std::string &ledger_file, const std::string &mode, const Fetch &fetch) {
    std::string day = fs::path(ledger_file).stem().string();
    std::map<std::string, mtf::TB> cache;
    std::vector<J> rows;
    for(const auto &fl : fills(ledger::Writer::read_records_py(ledger_file))) {
        std::string t = py_str(get(fl.intent, "ticker"));
        if(!cache.count(t)) {
            mtf::TB keep;
            try {
                auto got = fetch(t);
                long long dn = mtf::day_of(entry_discipline::naive_et(day + "T00:00:00"));   // pd.Timestamp(day)
                if(got) for(size_t i = 0; i < got->size(); i++)
                    if(mtf::day_of(got->t[i]) == dn) keep.push(got->t[i], got->o[i], got->h[i], got->l[i], got->c[i], got->v[i]);
            } catch(const std::exception &) {
            }
            cache[t] = keep;
        }
        J row = J{{"Day", day}, {"Mode", mode}};
        J c = check_fill(fl, cache[t]);
        for(auto it = c.begin(); it != c.end(); ++it) row[it.key()] = it.value();
        rows.push_back(row);
    }
    return rows;
}

struct Summary { long long fills = 0, suspect = 0, late = 0, through_limit = 0, out_of_range = 0; double gap = 0; };
inline Summary summary(const std::vector<J> &rows) {
    Summary s;
    std::vector<double> g;
    for(const auto &r : rows) {
        s.fills++;
        if(r.at("Suspect").get<bool>()) s.suspect++;
        g.push_back(fnum(r.at("Gap_Dollars"), "g"));
        std::string fl = py_str(r.at("Flags"));
        if(fl.find("min after") != std::string::npos) s.late++;
        if(fl.find("limit") != std::string::npos) s.through_limit++;
        if(fl.find("bars' range") != std::string::npos) s.out_of_range++;
    }
    s.gap = py_round(g.empty() ? 0.0 : py_sum(g), 2);
    return s;
}

// ---- pd.read_csv / pd.concat / atomic_write_csv of these files ----

inline bool na_text(const std::string &s) {
    static const std::set<std::string> NA = {"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND", "1.#QNAN",
                                             "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null"};
    return NA.count(s) > 0;
}

// csv module rows (quoted fields, doubled quotes, quoted newlines)
inline std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
    std::vector<std::vector<std::string>> out;
    std::vector<std::string> row;
    std::string cell;
    bool q = false, any = false;
    for(size_t i = 0; i < text.size(); i++) {
        char c = text[i];
        if(q) {
            if(c == '"') {
                if(i + 1 < text.size() && text[i + 1] == '"') { cell += '"'; i++; }
                else q = false;
            } else cell += c;
            continue;
        }
        if(c == '"') { q = true; any = true; }
        else if(c == ',') { row.push_back(cell); cell.clear(); any = true; }
        else if(c == '\n' || c == '\r') {
            if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
            if(any || !cell.empty() || !row.empty()) { row.push_back(cell); out.push_back(row); }
            row.clear(); cell.clear(); any = false;
        } else { cell += c; any = true; }
    }
    if(any || !cell.empty() || !row.empty()) { row.push_back(cell); out.push_back(row); }
    return out;
}

inline bool int_text(const std::string &s) {
    static const std::regex re(R"(^\s*[+-]?\d+\s*$)");
    return std::regex_match(s, re);
}
inline bool float_text(const std::string &s, double &v) {
    std::string t = strip(s);
    if(t.empty()) return false;
    std::string l = lower(t);
    if(l == "inf" || l == "+inf" || l == "infinity" || l == "+infinity") { v = INFINITY; return true; }
    if(l == "-inf" || l == "-infinity") { v = -INFINITY; return true; }
    char *end = nullptr;
    v = std::strtod(t.c_str(), &end);
    return end && *end == 0;
}

// pd.read_csv(path): the typed table (throws when the file can't be read or has no header)
inline siprun::Table2 read_csv(const std::string &path) {
    std::string text;
    if(!csv::read_text(path, text)) throw RuleError("OSError: cannot read " + path);
    auto rows = csv_rows(text);
    if(rows.empty()) throw RuleError("EmptyDataError: No columns to parse from file");
    siprun::Table2 t;
    for(const auto &h : rows[0]) { siprun::Column c; c.name = h; t.cols.push_back(c); }
    t.rows = rows.size() - 1;
    for(size_t ci = 0; ci < t.cols.size(); ci++) {
        std::vector<std::string> raw;
        for(size_t r = 1; r < rows.size(); r++) raw.push_back(ci < rows[r].size() ? rows[r][ci] : "");
        bool all_na = true, ints = true, floats = true, bools = true, has_na = false;
        for(const auto &s : raw) {
            if(na_text(s)) { has_na = true; continue; }
            all_na = false;
            double v;
            if(!int_text(s)) ints = false;
            if(!float_text(s, v)) floats = false;
            if(s != "True" && s != "False" && s != "TRUE" && s != "FALSE" && s != "true" && s != "false") bools = false;
        }
        siprun::Column &c = t.cols[ci];
        if(all_na) {
            c.dtype = raw.empty() ? siprun::DType::Object : siprun::DType::Float;
            for(size_t r = 0; r < raw.size(); r++) c.cells.push_back(J(NAN));
        } else if(ints && !has_na) {
            c.dtype = siprun::DType::Int;
            for(const auto &s : raw) c.cells.push_back(J((long long)std::stoll(strip(s))));
        } else if(floats) {
            c.dtype = siprun::DType::Float;
            for(const auto &s : raw) { double v = NAN; if(!na_text(s)) float_text(s, v); c.cells.push_back(J(v)); }
        } else if(bools) {
            c.dtype = has_na ? siprun::DType::Object : siprun::DType::Bool;
            for(const auto &s : raw) c.cells.push_back(na_text(s) ? J(NAN) : J(lower(s) == "true"));
        } else {
            c.dtype = siprun::DType::Object;
            for(const auto &s : raw) c.cells.push_back(na_text(s) ? J(NAN) : J(s));
        }
    }
    return t;
}

// pd.concat(frames, ignore_index=True) as pandas 3 does it (measured 11/18 on every order of int / float / all-NaN /
// bool columns): an object column anywhere (or a header-only frame) -> object; bool with float -> float when the first
// frame's column is a float one, else object; bool with int (no float) -> int; int with float -> float. A bool
// coerced into int / float reads 1 / 0.
inline siprun::Table2 concat(const std::vector<siprun::Table2> &frames) {
    using siprun::DType;
    siprun::Table2 out;
    std::vector<std::string> names;
    for(const auto &f : frames) for(const auto &c : f.cols) if(std::find(names.begin(), names.end(), c.name) == names.end()) names.push_back(c.name);
    for(const auto &f : frames) out.rows += f.rows;
    for(const auto &n : names) {
        siprun::Column col;
        col.name = n;
        bool has_i = false, has_f = false, has_b = false, has_o = false, first_f = false, first = true;
        for(const auto &f : frames) {
            const siprun::Column *c = nullptr;
            for(const auto &x : f.cols) if(x.name == n) c = &x;
            DType d = c ? c->dtype : DType::Float;              // a frame without the column: all NaN
            if(f.rows == 0 && c) d = DType::Object;
            if(d == DType::Int) has_i = true;
            else if(d == DType::Float) has_f = true;
            else if(d == DType::Bool) has_b = true;
            else has_o = true;
            if(first) { first_f = d == DType::Float; first = false; }
        }
        if(has_o) col.dtype = DType::Object;
        else if(has_b && has_f) col.dtype = first_f ? DType::Float : DType::Object;
        else if(has_b) col.dtype = has_i ? DType::Int : DType::Bool;
        else col.dtype = has_f ? DType::Float : DType::Int;
        for(const auto &f : frames) {
            const siprun::Column *c = nullptr;
            for(const auto &x : f.cols) if(x.name == n) c = &x;
            for(size_t r = 0; r < f.rows; r++) {
                J v = c ? c->cells[r] : J(NAN);
                if(col.dtype == DType::Float && v.is_boolean()) v = J(v.get<bool>() ? 1.0 : 0.0);
                else if(col.dtype == DType::Float && (v.is_number_integer() || v.is_number_unsigned())) v = J(v.get<double>());
                else if(col.dtype == DType::Int && v.is_boolean()) v = J((long long)(v.get<bool>() ? 1 : 0));
                col.cells.push_back(v);
            }
        }
        out.cols.push_back(std::move(col));
    }
    return out;
}

// storage.atomic_write_csv of a public file: the whole table to its internal twin, the scrubbed one to the path
inline void write_csv_twin(const std::string &data_dir, const std::string &path, const siprun::Table2 &t) {
    fs::path p = fs::absolute(path), d = fs::absolute(data_dir);
    std::string rel = p.lexically_relative(d).string();
    if(!rel.empty() && rel.rfind("..", 0) != 0) siprun::write_file((fs::path(var_paths::tree("internal", data_dir)) / rel).string(), siprun::to_csv(t));
    siprun::write_file(path, siprun::to_csv(siprun::public_table(t)));
}

inline std::string fills_dir(const std::string &report_dir) { return (fs::path(report_dir) / "fills").string(); }

// write_day: one day's checked fills and the mode's all-days file the trader page reads
inline std::string write_day(const std::string &data_dir, const std::string &report_dir, const std::string &mode, const std::string &day,
                             const std::vector<J> &rows) {
    fs::path folder = fills_dir(report_dir);
    fs::path path = folder / (mode + "_" + day + ".csv");
    write_csv_twin(data_dir, path.string(), siprun::make_table(rows, COLUMNS()));
    std::vector<std::string> files;
    std::error_code ec;
    std::string pre = mode + "_";
    if(fs::is_directory(folder, ec))
        for(const auto &e : fs::directory_iterator(folder, ec)) {
            std::string n = e.path().filename().string();
            if(n.rfind(pre, 0) == 0 && e.path().extension() == ".csv") files.push_back(e.path().string());
        }
    std::sort(files.begin(), files.end());
    std::vector<siprun::Table2> frames;
    for(auto &f : files) frames.push_back(read_csv(f));
    siprun::Table2 every = frames.empty() ? siprun::make_table({}, COLUMNS()) : concat(frames);
    write_csv_twin(data_dir, (fs::path(report_dir) / ("sip_trader_fills_" + mode + ".csv")).string(), every);
    return path.string();
}

// read_all: the mode's checked fills (all days) as records (NaN as null), or [] before the first check
inline std::vector<J> read_all(const std::string &report_dir, const std::string &mode) {
    std::vector<J> out;
    siprun::Table2 t;
    try { t = read_csv((fs::path(report_dir) / ("sip_trader_fills_" + mode + ".csv")).string()); } catch(const std::exception &) { return out; }
    for(size_t r = 0; r < t.rows; r++) {
        J rec = J::object();
        for(const auto &c : t.cols) {
            J v = c.cells[r];
            if(v.is_number_float() && std::isnan(v.get<double>())) v = J();
            rec[c.name] = v;
        }
        out.push_back(rec);
    }
    return out;
}

// run: check the fills of `days` for one mode and write their files; every row
inline std::vector<J> run(const std::string &data_dir, const std::string &report_dir, const std::string &mode_dir, const std::string &mode,
                          const std::vector<std::string> &days, const Fetch &fetch) {
    std::vector<J> out;
    for(const auto &day : days) {
        fs::path ledger = fs::path(mode_dir) / (day + ".jsonl");
        std::error_code ec;
        if(!fs::exists(ledger, ec)) continue;
        auto rows = check_day(ledger.string(), mode, fetch);
        write_day(data_dir, report_dir, mode, day, rows);
        for(auto &r : rows) out.push_back(r);
    }
    return out;
}

}  // namespace fillcheck
}  // namespace otr

#endif
