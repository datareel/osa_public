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

// ----------------------------------------------------------- //
// osa_pattern_study: the walk-forward pattern study. The C++ production version of osa_public's
// `osa_patterns.py study` (python/osa_sip/osa_sip/patterns/study.py); the Python stays the development version.
//
//   osa_pattern_study --fit FIRST[:LAST] --test FIRST[:LAST] [--min-fit 30] [--min-test 15] [--min-win-lift 0.03]
//                     [--all-times] [--now "YYYY-MM-DDTHH:MM:SS"] [--out DIR]
//
// Groups: pattern x timeframe x direction x session phase (and 'all'). Fit days choose, per group, the pair (target,
// stop) with the best expectancy lift over the baseline (every Nth bar of the same tickers, timeframe, phase, side);
// test days judge it out of sample: edge / no_edge / too_few (study.py's rules). By default only what fired after a
// ticker's first list / gainers file of the day counts (--all-times: everything).
// Writes patterns/edges.json and patterns/edge_patterns.json (the traders read them) and the table
// var/osa_pattern_studies/study_<stamp>/pattern_study.{csv,html}. Never changes a trade setting.
// Parity: automate/tests/run_osa_pattern_study_tests.sh (edges.json, edge_patterns.json and the CSV byte-equal
// with the Python's, the 'generated' time aside; the HTML table is the same content in a plain table).
// ----------------------------------------------------------- //
#include <dirent.h>
#include <fnmatch.h>
#include <sys/stat.h>
#include <unistd.h>
#include <zlib.h>

#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

#include "csv_frame.h"
#include "entry_discipline.h"
#include "patterns.h"
#include "pyjson.h"

using otr::J;
using otr::NaN;
namespace P = otr::patterns;

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
static const char *PAIRS[9] = {"t3_s3", "t3_s5", "t3_s10", "t5_s3", "t5_s5", "t5_s10", "t7_s3", "t7_s5", "t7_s10"};
static const double PT[9] = {3, 3, 3, 5, 5, 5, 7, 7, 7}, PS[9] = {3, 5, 10, 3, 5, 10, 3, 5, 10};

// ---------------------------------------------------------------- interning
struct Intern {
    std::unordered_map<std::string, int> id;
    std::vector<std::string> name;
    int get(const std::string &s) { auto it = id.find(s); if(it != id.end()) return it->second; id[s] = (int)name.size(); name.push_back(s); return (int)name.size() - 1; }
};
static Intern DAYS, TICKS, STR;

struct Row {
    int day, ticker, tf, phase, pattern;       // STR ids for tf / phase / pattern
    int direction;
    double ret_end;
    double t5;                                 // NaN when missing
    double time_naive;                         // the ET wall time (NaN: no time / unreadable)
    signed char lab[9];
};

// ---------------------------------------------------------------- reading
static bool read_all(const std::string &path, std::string &out) {
    if(path.size() > 3 && path.compare(path.size() - 3, 3, ".gz") == 0) {
        gzFile g = gzopen(path.c_str(), "rb");
        if(!g) return false;
        char buf[1 << 16];
        int n;
        out.clear();
        while((n = gzread(g, buf, sizeof buf)) > 0) out.append(buf, (size_t)n);
        gzclose(g);
        return true;
    }
    std::ifstream f(path, std::ios::binary);
    if(!f) return false;
    std::stringstream ss; ss << f.rdbuf(); out = ss.str();
    return true;
}
static std::vector<std::string> list_sorted(const std::string &dir) {
    std::vector<std::string> out;
    DIR *d = opendir(dir.c_str());
    if(!d) return out;
    while(struct dirent *e = readdir(d)) { std::string n = e->d_name; if(n[0] != '.') out.push_back(n); }
    closedir(d);
    std::sort(out.begin(), out.end());
    return out;
}
// pd.Timestamp(time).tz_convert('America/New_York').tz_localize(None) as naive ET seconds (NaN: unreadable / naive)
static double naive_et_of(const std::string &s) {
    if(s.size() < 19) return NaN;
    std::string rest = s.substr(19);
    size_t k = 0;
    if(!rest.empty() && rest[0] == '.') { k = 1; while(k < rest.size() && isdigit((unsigned char)rest[k])) k++; }
    rest = rest.substr(k);
    if(rest.empty()) return NaN;                         // tz_convert of a naive time raises: the row is kept
    double wall;
    try { wall = otr::iso_secs(s.substr(0, 19)); } catch(...) { return NaN; }
    double utc = wall;
    if(rest != "Z") {
        int sg = rest[0] == '-' ? -1 : 1;
        int hh = std::stoi(rest.substr(1, 2)), mm = std::stoi(rest.substr(rest.size() - 2, 2));
        utc = wall - sg * (hh * 3600 + mm * 60);
    }
    return otr::entry_discipline::utc_to_et(utc);
}
static double num_or(const J &v, double d) { return v.is_number() ? v.get<double>() : d; }

// study._frame: one row per record with labels
static void add_rows(const std::string &text, bool baseline, std::vector<Row> &out) {
    size_t a = 0;
    while(a < text.size()) {
        size_t z = text.find('\n', a);
        if(z == std::string::npos) z = text.size();
        if(z > a) {
            std::string line = text.substr(a, z - a);
            J r = J::parse(line, nullptr, false);
            if(r.is_discarded()) { try { r = otr::pyjson::loads(line); } catch(...) { r = J(); } }
            if(r.is_object()) {
                const J &labels = r.contains("labels") ? r["labels"] : J();
                if(labels.is_object() && !labels.empty()) {
                    Row w;
                    std::string phase;
                    if(baseline) { if(r.contains("phase") && r["phase"].is_string()) phase = r["phase"].get<std::string>(); }
                    else if(r.contains("features") && r["features"].is_object() && r["features"].contains("phase") && r["features"]["phase"].is_string())
                        phase = r["features"]["phase"].get<std::string>();
                    if(phase.empty()) phase = "daily";
                    w.day = DAYS.get(r["day"].get<std::string>());
                    w.ticker = TICKS.get(r["ticker"].get<std::string>());
                    w.tf = STR.get(r["tf"].get<std::string>());
                    w.phase = STR.get(phase);
                    w.pattern = STR.get(baseline ? std::string("_baseline") : r["pattern"].get<std::string>());
                    double d = r.contains("direction") ? num_or(r["direction"], 1) : 1;
                    w.direction = d < 0 ? -1 : 1;
                    const J &re = r.contains("ret_end_pct") ? r["ret_end_pct"] : J();
                    w.ret_end = re.is_number() && re.get<double>() != 0 ? re.get<double>() : 0.0;   // r.get(...) or 0.0
                    w.t5 = r.contains("t5_pstop") && r["t5_pstop"].is_number() ? r["t5_pstop"].get<double>() : NaN;
                    w.time_naive = r.contains("time") && r["time"].is_string() ? naive_et_of(r["time"].get<std::string>()) : NaN;
                    for(int k = 0; k < 9; k++) {
                        const J &v = labels.contains(PAIRS[k]) ? labels[PAIRS[k]] : J();
                        w.lab[k] = (signed char)(v.is_number() ? (int)v.get<double>() : 0);
                    }
                    out.push_back(w);
                }
            }
        }
        a = z + 1;
    }
}

static std::string ROOT, DATA;
static void load(const std::string &first, const std::string &last, std::vector<Row> &outs, std::vector<Row> &base) {
    std::string text;
    for(auto &n : list_sorted(ROOT + "/outcomes")) {
        if(fnmatch("????-??-??.jsonl*", n.c_str(), 0) != 0) continue;
        std::string d = n.substr(0, 10);
        if(d < first || d > last) continue;
        if(n != d + ".jsonl") continue;                              // store.day_file('outcomes', d): the .jsonl only
        if(read_all(ROOT + "/outcomes/" + n, text)) add_rows(text, false, outs);
    }
    for(auto &n : list_sorted(ROOT + "/baseline")) {
        if(fnmatch("????-??-??.jsonl.gz", n.c_str(), 0) != 0) continue;
        std::string d = n.substr(0, 10);
        if(d < first || d > last) continue;
        if(read_all(ROOT + "/baseline/" + n, text)) add_rows(text, true, base);
    }
}

// ---------------------------------------------------------------- known_filter (collect.first_seen)
static std::vector<std::string> list_dir(const std::string &dir) {      // readdir order (Path.glob's)
    std::vector<std::string> out;
    DIR *d = opendir(dir.c_str());
    if(!d) return out;
    while(struct dirent *e = readdir(d)) { std::string n = e->d_name; if(n[0] != '.') out.push_back(n); }
    closedir(d);
    return out;
}
static double change_pct(const std::string &raw) {
    std::string x = otr::strip(raw);
    if(otr::csv::default_na(x)) return NaN;
    if(!x.empty() && x.back() == '%') return otr::csv::xstrtod(x.substr(0, x.size() - 1));
    double f = otr::csv::xstrtod(x);
    return std::isnan(f) ? NaN : (std::fabs(f) < 5 ? f * 100 : f);
}
static std::string up(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }

// {ticker: the first run (naive ET seconds) of the day whose list or gainers file named it}
static std::map<std::string, double> first_seen(const std::string &reports, const std::string &ds) {
    std::string stamp = ds.substr(0, 4) + ds.substr(5, 2) + ds.substr(8, 2);
    std::map<std::string, double> out;
    static const std::regex stamp_re(R"(_(\d{8})_(\d{6})\.csv$)"), tick_re(R"([A-Z][A-Z0-9.\-]{0,9})");
    const std::vector<std::vector<std::string>> kinds = {{"*gainers*.csv", "*scan*.csv", "sip_candidates_*.csv"}, {"sip_daytrade_top10*.csv"}};
    for(auto &globs : kinds)
        for(const std::string folder : {reports + "/archive/history", reports + "/archive"}) {
            auto names = list_dir(folder);
            for(auto &g : globs)
                for(auto &name : names) {
                    if(fnmatch(g.c_str(), name.c_str(), 0) != 0) continue;
                    std::smatch m;
                    if(!std::regex_search(name, m, stamp_re) || m[1] != stamp) continue;
                    std::string t6 = m[2];
                    double run = otr::iso_secs(ds + "T" + t6.substr(0, 2) + ":" + t6.substr(2, 2) + ":" + t6.substr(4, 2));
                    std::string text;
                    if(!read_all(folder + "/" + name, text)) continue;
                    auto rows = otr::csv::rows(text);
                    if(rows.empty()) continue;
                    auto &hdr = rows[0];
                    auto col = [&](const std::string &c) { auto it = std::find(hdr.begin(), hdr.end(), c); return it == hdr.end() ? -1 : int(it - hdr.begin()); };
                    int ct = col("Ticker"), cs = col("Session_Day"), csrc = col("Source"), cc = col("Change");
                    if(ct < 0) continue;
                    bool cands = name.rfind("sip_candidates_", 0) == 0;
                    for(size_t r = 1; r < rows.size(); r++) {
                        auto cell = [&](int c) { return c >= 0 && (size_t)c < rows[r].size() ? rows[r][(size_t)c] : std::string(); };
                        if(cands) {
                            std::string src = cell(csrc);
                            bool g1 = csrc >= 0 && !otr::csv::default_na(src) && otr::lower(src).find("gainer") != std::string::npos;
                            double ch = cc >= 0 ? change_pct(cell(cc)) : NaN;
                            if(!(g1 || (cc >= 0 && ch >= 10.0))) continue;
                        }
                        if(cs >= 0) { std::string sd = cell(cs); if(!(otr::csv::default_na(sd) || sd == ds)) continue; }
                        std::string t = cell(ct);
                        if(otr::csv::default_na(t)) continue;
                        t = up(otr::strip(t));
                        if(t.empty() || !std::regex_match(t, tick_re)) continue;
                        auto it = out.find(t);
                        if(it == out.end()) out[t] = run; else it->second = std::min(it->second, run);
                    }
                }
        }
    return out;
}

static void known_filter(std::vector<Row> &rows, const std::string &reports) {
    if(rows.empty()) return;
    std::map<int, std::map<std::string, double>> seen;
    for(auto &r : rows) if(!seen.count(r.day)) seen[r.day] = first_seen(reports, DAYS.name[(size_t)r.day]);
    int d1 = STR.get("1d");
    std::vector<Row> kept;
    kept.reserve(rows.size());
    for(auto &r : rows) {
        bool keep = true;
        if(r.tf != d1) {
            auto &m = seen[r.day];
            auto it = m.find(TICKS.name[(size_t)r.ticker]);
            if(it != m.end() && !std::isnan(r.time_naive)) keep = r.time_naive >= it->second;
        }
        if(keep) kept.push_back(r);
    }
    rows.swap(kept);
}

// ---------------------------------------------------------------- stats and groups
struct Stats { long n = 0; double win = 0, loss = 0, ev = 0; long tickers = 0, days = 0; };
static Stats stats(const std::vector<Row> &all, const std::vector<int> &idx, int pair) {
    Stats s;
    s.n = (long)idx.size();
    if(!s.n) return s;
    otr::Col w(idx.size()), l(idx.size()), ev(idx.size());
    std::set<int> tk, dy;
    for(size_t k = 0; k < idx.size(); k++) {
        const Row &r = all[(size_t)idx[k]];
        int lab = r.lab[pair];
        w[k] = lab > 0; l[k] = lab < 0;
        ev[k] = lab > 0 ? PT[pair] : lab < 0 ? -PS[pair] : r.ret_end;
        tk.insert(r.ticker); dy.insert(r.day);
    }
    double n = (double)idx.size();
    s.win = otr::np_sum(w) / n; s.loss = otr::np_sum(l) / n; s.ev = otr::np_sum(ev) / n;
    s.tickers = (long)tk.size(); s.days = (long)dy.size();
    return s;
}

struct GKey { std::string pattern, tf; int direction; std::string phase; };
// _groups: (pattern, tf, direction) sorted, 'all' first, then each phase sorted
static std::vector<std::pair<GKey, std::vector<int>>> groups(const std::vector<Row> &rows) {
    std::map<std::tuple<std::string, std::string, int>, std::vector<int>> g;
    for(size_t i = 0; i < rows.size(); i++)
        g[{STR.name[(size_t)rows[i].pattern], STR.name[(size_t)rows[i].tf], rows[i].direction}].push_back((int)i);
    std::vector<std::pair<GKey, std::vector<int>>> out;
    for(auto &kv : g) {
        auto &[pattern, tf, direction] = kv.first;
        out.push_back({GKey{pattern, tf, direction, "all"}, kv.second});
        std::map<std::string, std::vector<int>> ph;
        for(int i : kv.second) ph[STR.name[(size_t)rows[(size_t)i].phase]].push_back(i);
        for(auto &p : ph) out.push_back({GKey{pattern, tf, direction, p.first}, p.second});
    }
    return out;
}
static std::vector<int> base_sel(const std::vector<Row> &base, const std::string &tf, int direction, const std::string &phase) {
    std::vector<int> out;
    int t = STR.get(tf), ph = STR.get(phase);
    for(size_t i = 0; i < base.size(); i++)
        if(base[i].tf == t && base[i].direction == direction && (phase == "all" || base[i].phase == ph)) out.push_back((int)i);
    return out;
}

// ---------------------------------------------------------------- output
static std::string dump_indent(const J &v) { std::string o; reg::dump_value(o, v, 0, false); return o; }
static void write_atomic(const std::string &path, const std::string &text) {
    std::string tmp = path + ".tmp";
    { std::ofstream o(tmp, std::ios::binary); o << text; }
    std::rename(tmp.c_str(), path.c_str());
}
static void mkdirs(const std::string &dir) {
    std::string cur;
    for(size_t i = 0; i < dir.size(); i++) { cur += dir[i]; if(dir[i] == '/' && i) mkdir(cur.c_str(), 0755); }
    mkdir(dir.c_str(), 0755);
}

// pd.DataFrame(rows).to_csv(index=False, float_format='%.4f')
static std::string to_csv(const std::vector<J> &rows) {
    std::vector<std::string> cols;
    for(auto &r : rows) for(auto it = r.begin(); it != r.end(); ++it) if(std::find(cols.begin(), cols.end(), it.key()) == cols.end()) cols.push_back(it.key());
    enum Kind { INT, FLOAT, OBJ };
    std::map<std::string, Kind> kind;
    for(auto &c : cols) {
        bool any_num = false, all_int = true, missing = false, any_str = false, any_val = false;
        for(auto &r : rows) {
            if(!r.contains(c) || r[c].is_null()) { missing = true; continue; }
            any_val = true;
            const J &v = r[c];
            if(v.is_number()) { any_num = true; if(!v.is_number_integer()) all_int = false; }
            else any_str = true;
        }
        kind[c] = any_str || !any_val ? OBJ : (all_int && !missing ? INT : FLOAT);
        (void)any_num;
    }
    std::string out;
    for(size_t i = 0; i < cols.size(); i++) out += (i ? "," : "") + cols[i];
    out += "\n";
    for(auto &r : rows) {
        for(size_t i = 0; i < cols.size(); i++) {
            if(i) out += ",";
            const std::string &c = cols[i];
            if(!r.contains(c) || r[c].is_null()) continue;
            const J &v = r[c];
            if(kind[c] == INT) out += std::to_string(v.get<long long>());
            else if(kind[c] == FLOAT) {
                double x = v.get<double>();
                if(std::isnan(x)) continue;
                char b[64]; std::snprintf(b, sizeof b, "%.4f", x); out += b;
            } else {
                std::string s = v.is_string() ? v.get<std::string>() : v.is_number_integer() ? std::to_string(v.get<long long>()) : reg::float_repr(v.get<double>());
                if(s.find_first_of(",\"\n") != std::string::npos) { std::string q = "\""; for(char ch : s) { if(ch == '"') q += '"'; q += ch; } s = q + "\""; }
                out += s;
            }
        }
        out += "\n";
    }
    return out;
}

static std::string esc(const std::string &s) { std::string o; for(char c : s) { if(c == '<') o += "&lt;"; else if(c == '>') o += "&gt;"; else if(c == '&') o += "&amp;"; else o += c; } return o; }
static std::string html(const J &result, const std::vector<J> &rows) {
    const char *cols[] = {"verdict", "pattern", "tf", "phase", "direction", "pair", "n_fit", "fit_win", "fit_base_win", "fit_ev", "fit_base_ev", "n_test",
                          "test_win", "test_base_win", "test_ev", "test_base_ev", "test_ev_lift", "fit_t5_pstop_win"};
    char head[1024];
    std::snprintf(head, sizeof head,
                  "<h1>OSA pattern study</h1><p>Fit %s to %s (%lld labels), test %s to %s (%lld labels). %zu groups with an out-of-sample edge. Win = target "
                  "before stop; EV = average %% per trade (target, -stop, or the end-of-day return); base = every 5th bar of the same tickers.</p>",
                  result["fit"][0].get<std::string>().c_str(), result["fit"][1].get<std::string>().c_str(), result["labels_fit"].get<long long>(),
                  result["test"][0].get<std::string>().c_str(), result["test"][1].get<std::string>().c_str(), result["labels_test"].get<long long>(), result["edges"].size());
    std::string t = "<table class=\"dataframe\">\n  <thead>\n    <tr style=\"text-align: right;\">\n";
    for(auto *c : cols) t += std::string("      <th>") + c + "</th>\n";
    t += "    </tr>\n  </thead>\n  <tbody>\n";
    for(auto &r : rows) {
        t += "    <tr>\n";
        for(auto *cp : cols) {
            std::string c = cp, cell;
            const J &v = r.contains(c) ? r[c] : J();
            auto ends = [&](const std::string &s) { return c.size() >= s.size() && c.compare(c.size() - s.size(), s.size(), s) == 0; };
            if(v.is_null()) cell = "";
            else if(ends("win") || ends("win_lift")) { char b[32]; std::snprintf(b, sizeof b, "%.0f%%", 100 * v.get<double>()); cell = b; }
            else if(ends("ev") || ends("lift")) { char b[32]; std::snprintf(b, sizeof b, "%+.2f%%", v.get<double>()); cell = b; }
            else cell = v.is_string() ? v.get<std::string>() : v.dump();
            t += "      <td>" + esc(cell) + "</td>\n";
        }
        t += "    </tr>\n";
    }
    t += "  </tbody>\n</table>";
    return std::string("<!doctype html><meta charset=\"utf-8\"><title>OSA pattern study</title><style>body{font:13px sans-serif;margin:16px}table{border-collapse:collapse}"
                       "td,th{border:1px solid #ccc;padding:2px 6px;text-align:right}</style>") + head + t;
}

static std::pair<std::string, std::string> range(const std::string &spec) {
    size_t c = spec.find(':');
    std::string a = spec.substr(0, c), b = c == std::string::npos ? "" : spec.substr(c + 1);
    if(b.empty()) b = a;
    return {a, b};
}
static std::string py_tuple(const std::pair<std::string, std::string> &p) { return "('" + p.first + "', '" + p.second + "')"; }

int main(int argc, char **argv) {
    setenv("TZ", "America/New_York", 0);
    tzset();
    std::string fit_s, test_s, now_s, out_dir;
    long min_fit = 30, min_test = 15;
    double min_win_lift = 0.03;
    bool known_only = true;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&]() -> std::string { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } return argv[++i]; };
        if(a == "study") continue;
        else if(a == "--fit") fit_s = val();
        else if(a == "--test") test_s = val();
        else if(a == "--min-fit") min_fit = std::stol(val());
        else if(a == "--min-test") min_test = std::stol(val());
        else if(a == "--min-win-lift") min_win_lift = std::stod(val());
        else if(a == "--all-times") known_only = false;
        else if(a == "--now") now_s = val();
        else if(a == "--out") out_dir = val();
        else { std::fprintf(stderr, "usage: osa_pattern_study --fit A[:B] --test A[:B] [--min-fit N] [--min-test N] [--min-win-lift X] [--all-times]\n"); return 64; }
    }
    if(fit_s.empty() || test_s.empty()) { std::fprintf(stderr, "--fit and --test are required\n"); return 64; }
    DATA = env_or("OSA_DATA", env_or("OSAdata", env_or("HOME") + "/osa_data"));
    ROOT = env_or("OSA_PATTERNS_DIR", DATA + "/patterns");
    if(ROOT.rfind("~", 0) == 0) ROOT = env_or("HOME") + ROOT.substr(1);
    auto fit = range(fit_s), test = range(test_s);
    std::vector<Row> fit_df, fit_base, test_df, test_base;
    load(fit.first, fit.second, fit_df, fit_base);
    load(test.first, test.second, test_df, test_base);
    if(known_only) {
        std::string reports = DATA + "/screeners/sip/reports";
        for(auto *v : {&fit_df, &fit_base, &test_df, &test_base}) known_filter(*v, reports);
    }
    std::map<std::tuple<std::string, std::string, int, std::string>, std::vector<int>> test_groups;
    for(auto &g : groups(test_df)) test_groups[{g.first.pattern, g.first.tf, g.first.direction, g.first.phase}] = g.second;
    std::vector<J> rows;
    for(auto &g : groups(fit_df)) {
        const GKey &k = g.first;
        auto fb = base_sel(fit_base, k.tf, k.direction, k.phase);
        int best = -1;
        double best_lift = 0;
        Stats bst, bbs;
        for(int p = 0; p < 9; p++) {
            Stats st = stats(fit_df, g.second, p), bs = stats(fit_base, fb, p);
            if(!bs.n) continue;
            double lift = st.ev - bs.ev;
            if(best < 0 || lift > best_lift) { best = p; best_lift = lift; bst = st; bbs = bs; }
        }
        const P::Pat *pat = P::by_name(k.pattern);
        J row = J::object();
        row["pattern"] = k.pattern; row["tf"] = k.tf; row["direction"] = k.direction; row["phase"] = k.phase;
        row["n_fit"] = (long long)g.second.size(); row["family"] = pat ? pat->family : "";
        if(best < 0) { row["verdict"] = "no_baseline"; rows.push_back(row); continue; }
        row["pair"] = PAIRS[best]; row["fit_win"] = bst.win; row["fit_ev"] = bst.ev; row["fit_base_win"] = bbs.win; row["fit_base_ev"] = bbs.ev;
        row["fit_ev_lift"] = best_lift; row["fit_win_lift"] = bst.win - bbs.win;
        otr::Col pst;
        for(int i : g.second) if(!std::isnan(fit_df[(size_t)i].t5)) pst.push_back(fit_df[(size_t)i].t5 > 0);
        row["fit_t5_pstop_win"] = pst.empty() ? J() : J(otr::np_sum(pst) / double(pst.size()));
        bool candidate = (long)g.second.size() >= min_fit && best_lift > 0 && row["fit_win_lift"].get<double>() >= min_win_lift;
        auto tg = test_groups.find({k.pattern, k.tf, k.direction, k.phase});
        bool has_lift = false;
        if(tg != test_groups.end() && !tg->second.empty()) {
            Stats ts = stats(test_df, tg->second, best), tb = stats(test_base, base_sel(test_base, k.tf, k.direction, k.phase), best);
            row["n_test"] = ts.n; row["test_win"] = ts.win; row["test_ev"] = ts.ev; row["test_tickers"] = ts.tickers;
            row["test_base_win"] = tb.n ? J(tb.win) : J(); row["test_base_ev"] = tb.n ? J(tb.ev) : J();
            if(tb.n) { row["test_ev_lift"] = ts.ev - tb.ev; row["test_win_lift"] = ts.win - tb.win; has_lift = true; }
        } else row["n_test"] = 0;
        if(!candidate) row["verdict"] = (long)g.second.size() >= min_fit ? "not_selected" : "too_few_fit";
        else if(row["n_test"].get<long long>() < min_test || !has_lift) row["verdict"] = "too_few";
        else if(row["test_ev_lift"].get<double>() > 0 && row["test_win_lift"].get<double>() > 0) {
            row["verdict"] = "edge";
            if(k.direction > 0 && row["test_ev"].get<double>() > 0) row["use"] = "entry";
            else if(k.direction < 0) row["use"] = "exit";
        } else row["verdict"] = "no_edge";
        rows.push_back(row);
    }
    auto rank = [](const J &r) { std::string v = r.value("verdict", ""); return v == "edge" ? 0 : v == "no_edge" ? 1 : v == "too_few" ? 2 : 3; };
    auto lift_of = [](const J &r) {        // -(r.get('test_ev_lift') or r.get('fit_ev_lift') or 0)
        for(const char *k : {"test_ev_lift", "fit_ev_lift"}) if(r.contains(k) && r[k].is_number() && r[k].get<double>() != 0) return r[k].get<double>();
        return 0.0;
    };
    std::stable_sort(rows.begin(), rows.end(), [&](const J &a, const J &b) {
        int ra = rank(a), rb = rank(b);
        if(ra != rb) return ra < rb;
        return -lift_of(a) < -lift_of(b);
    });
    std::string generated = now_s;
    if(generated.empty()) { time_t t = std::time(nullptr); struct tm l; localtime_r(&t, &l); char b[32]; strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l); generated = b; }
    J edges = J::array();
    for(auto &r : rows) if(r.value("verdict", "") == "edge") edges.push_back(r);
    J result = J::object();
    result["generated"] = generated; result["fit"] = J::array({fit.first, fit.second}); result["test"] = J::array({test.first, test.second});
    result["known_only"] = known_only; result["min_fit"] = min_fit; result["min_test"] = min_test; result["min_win_lift"] = min_win_lift;
    result["labels_fit"] = (long long)fit_df.size(); result["labels_test"] = (long long)test_df.size();
    result["baseline_fit"] = (long long)fit_base.size(); result["baseline_test"] = (long long)test_base.size();
    result["edges"] = edges;
    J jrows = J::array();
    for(auto &r : rows) jrows.push_back(r);
    result["rows"] = jrows;
    mkdirs(ROOT);
    write_atomic(ROOT + "/edges.json", dump_indent(result));
    J allow = J::object();
    allow["generated"] = generated; allow["fit"] = result["fit"]; allow["test"] = result["test"];
    allow["note"] = "patterns with an out-of-sample edge; the trader acts only on these (empty = show only)";
    allow["known_only"] = known_only;
    J pats = J::array();
    for(auto &r : edges) {
        if(!r.contains("use")) continue;
        J p = J::object();
        for(const char *k : {"pattern", "tf", "phase", "direction", "use", "pair", "n_fit", "n_test", "test_win", "test_base_win", "test_ev", "test_base_ev",
                             "test_ev_lift", "fit_t5_pstop_win"})
            p[k] = r.contains(k) ? r[k] : J();
        pats.push_back(p);
    }
    allow["patterns"] = pats;
    write_atomic(ROOT + "/edge_patterns.json", dump_indent(allow));
    if(out_dir.empty()) {
        std::string nw = DATA + "/var/osa_pattern_studies", old = DATA + "/proc/osa_patterns";
        struct stat st;
        std::string tree = (stat(nw.c_str(), &st) == 0 || stat(old.c_str(), &st) != 0) ? nw : old;
        std::string g = generated;
        std::string stamp = g.substr(0, 4) + g.substr(5, 2) + g.substr(8, 2) + "_" + g.substr(11, 2) + g.substr(14, 2) + g.substr(17, 2);
        out_dir = tree + "/study_" + stamp;
    }
    mkdirs(out_dir);
    write_atomic(out_dir + "/pattern_study.csv", rows.empty() ? std::string("\n") : to_csv(rows));
    write_atomic(out_dir + "/pattern_study.html", html(result, rows));
    std::printf("fit %s %zu labels (%zu baseline), test %s %zu labels (%zu baseline)\n", py_tuple(fit).c_str(), fit_df.size(), fit_base.size(),
                py_tuple(test).c_str(), test_df.size(), test_base.size());
    std::printf("%zu pattern groups with an out-of-sample edge; table in %s\n", edges.size(), out_dir.c_str());
    for(size_t i = 0; i < edges.size() && i < 40; i++) {
        const J &r = edges[i];
        auto f = [&](const char *k) { return r.contains(k) && r[k].is_number() ? r[k].get<double>() : 0.0; };
        std::string use = r.contains("use") ? r["use"].get<std::string>() : "-";
        std::printf("  EDGE %-5s %-24s %-3s %-8s dir %+d %s: test n %lld win %.0f%% (base %.0f%%) ev %+.2f%% (base %+.2f%%)\n", use.c_str(),
                    r["pattern"].get<std::string>().c_str(), r["tf"].get<std::string>().c_str(), r["phase"].get<std::string>().c_str(), r["direction"].get<int>(),
                    r["pair"].get<std::string>().c_str(), r["n_test"].get<long long>(), 100 * f("test_win"), 100 * f("test_base_win"), f("test_ev"), f("test_base_ev"));
    }
    return 0;
}
