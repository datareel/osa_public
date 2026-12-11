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
// osa_patterns_collect: the nightly pattern database collect. The C++ production version of osa_public's
// `osa_patterns.py collect` (python/osa_sip/osa_sip/patterns/collect.py, bars.py, outcome.py, store.py, finviz.py);
// the Python stays the development version and the reference (automate/tests/run_osa_patterns_collect_tests.sh).
//
//   osa_patterns_collect --from YYYY-MM-DD [--to YYYY-MM-DD] [--tickers A,B] [--only-tickers] [--finviz]
//                        [--no-baseline] [--refresh] [--now "YYYY-MM-DD HH:MM"] [--finviz-dir DIR]
//
// For each weekday: the day's tickers (every archived SIP list and gainers scan of the day under
// $OSA_DATA/screeners/sip/reports/archive{,/history}), our own 1 minute candles for every session (the cache
// patterns/candles/<day>/<SYM>_1m.csv.gz first, else Alpaca SIP raw bars 20:00 the evening before to 20:00; the
// Alpaca adjusted bars, then Yahoo through python/osa_yahoo, as the backup), daily bars (Alpaca, Yahoo backup),
// session candles, detections on 1m / 5m / 1d bars, labels for the detections whose horizon is over, the baseline
// labels, and with --finviz the Finviz Elite daily pattern screens for the day's tickers. Keys are written once
// (append_unique), so a day can be run again. Output: patterns/{detections,outcomes,candles}/<day>.jsonl and
// patterns/baseline/<day>.jsonl.gz under $OSA_PATTERNS_DIR or $OSA_DATA/patterns.
//
// Keys from the environment only (APCA_API_KEY_ID / APCA_API_SECRET_KEY, FINVIZ_AUTH_TOKEN), never printed.
// --now sets the clock (tests); --finviz-dir reads <DIR>/<screen code>.csv instead of the Finviz export (tests);
// OSA_PATTERN_DAILY_FILE reads the daily bars from a recorded JSON file instead of Alpaca / Yahoo (tests).
// Exit 0, 1 when a day failed, 64 usage.
// ----------------------------------------------------------- //
#include <dirent.h>
#include <fnmatch.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#include <zlib.h>

#include <chrono>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "alpaca_bars.h"
#include "finviz.h"
#include "csv_frame.h"
#include "entry_discipline.h"
#include "patterns.h"
#include "pyjson.h"
#include "yahoo_child.h"

using otr::J;
using otr::Col;
using otr::NaN;
namespace P = otr::patterns;

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
static std::string up(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }
static void log_warn(const std::string &m) { std::fprintf(stderr, "WARNING %s\n", m.c_str()); }

// ---------------------------------------------------------------- dates and times (TZ=America/New_York)
static long long dnum(const std::string &iso) { return otr::days_from_civil(std::stoi(iso.substr(0, 4)), std::stoi(iso.substr(5, 2)), std::stoi(iso.substr(8, 2))); }
static std::string diso(long long d) { return otr::civil_date(d); }
static std::string dstamp(long long d) { std::string s = diso(d); return s.substr(0, 4) + s.substr(5, 2) + s.substr(8, 2); }
static int64_t et_epoch(long long day, int h, int m) {            // ET wall time -> UTC seconds
    int y, mo, d;
    otr::civil_from_days(day, y, mo, d);
    struct tm t{};
    t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = m; t.tm_isdst = -1;
    return (int64_t)mktime(&t);
}
static double et_naive(int64_t utc) { return otr::entry_discipline::utc_to_et((double)utc); }
// an aware ET time as pandas' isoformat ("T") or to_csv (" ") writes it
static std::string aware(int64_t utc, char sep) {
    double nv = et_naive(utc);
    std::string s = otr::secs_iso(nv);
    s[10] = sep;
    long long off = (long long)std::llround(nv - (double)utc);
    char b[16];
    std::snprintf(b, sizeof b, "%c%02lld:%02lld", off < 0 ? '-' : '+', std::llabs(off) / 3600, (std::llabs(off) / 60) % 60);
    return s + b;
}
static std::string iso_z(int64_t t) { time_t x = (time_t)t; struct tm g; gmtime_r(&x, &g); char b[32]; strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g); return b; }
static int64_t parse_utc(const std::string &s) {                   // 2026-11-18T09:00:00Z | 2026-11-18 04:00:00-05:00
    struct tm tm{};
    if(s.size() < 19 || !strptime(s.substr(0, 19).c_str(), s[10] == 'T' ? "%Y-%m-%dT%H:%M:%S" : "%Y-%m-%d %H:%M:%S", &tm)) throw std::runtime_error("bad time " + s);
    int64_t t = (int64_t)timegm(&tm);
    std::string rest = s.substr(19);
    size_t k = 0;
    if(!rest.empty() && rest[0] == '.') { k = 1; while(k < rest.size() && isdigit((unsigned char)rest[k])) k++; }
    rest = rest.substr(k);
    if(rest.empty() || rest == "Z" || rest == "+00:00") return t;
    int sg = rest[0] == '-' ? -1 : 1;
    int hh = std::stoi(rest.substr(1, 2)), mm = std::stoi(rest.substr(rest.size() - 2, 2));
    return t - sg * (hh * 3600 + mm * 60);
}

// ---------------------------------------------------------------- JSON as Python writes it
static void dump(std::string &o, const J &v, bool sort) {
    if(v.is_object()) {
        std::vector<std::pair<std::string, const J *>> items;
        for(auto it = v.begin(); it != v.end(); ++it) items.emplace_back(it.key(), &it.value());
        if(sort) std::stable_sort(items.begin(), items.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
        o += '{';
        for(size_t i = 0; i < items.size(); i++) { if(i) o += ','; reg::dump_string(o, items[i].first); o += ':'; dump(o, *items[i].second, sort); }
        o += '}';
    } else if(v.is_array()) {
        o += '[';
        for(size_t i = 0; i < v.size(); i++) { if(i) o += ','; dump(o, v[i], sort); }
        o += ']';
    } else reg::dump_value(o, v, 0, false);
}
static std::string dumps(const J &v, bool sort) { std::string o; dump(o, v, sort); return o; }
static J fnum(double x) { return J(x); }                                // a float, NaN kept (json writes NaN)
static J opt_round(double x, int nd) { return std::isfinite(x) ? J(otr::py_round(x, nd)) : J(); }

// ---------------------------------------------------------------- files
static void mkdirs(const std::string &dir) {
    std::string cur;
    for(size_t i = 0; i < dir.size(); i++) { cur += dir[i]; if(dir[i] == '/' && i) mkdir(cur.c_str(), 0755); }
    mkdir(dir.c_str(), 0755);
}
static std::string parent(const std::string &p) { return p.substr(0, p.rfind('/')); }
static bool read_file(const std::string &path, std::string &out) {
    std::ifstream f(path, std::ios::binary);
    if(!f) return false;
    std::stringstream ss; ss << f.rdbuf(); out = ss.str();
    return true;
}
static bool read_gz(const std::string &path, std::string &out) {
    gzFile g = gzopen(path.c_str(), "rb");
    if(!g) return false;
    char buf[65536];
    int n;
    out.clear();
    while((n = gzread(g, buf, sizeof buf)) > 0) out.append(buf, (size_t)n);
    gzclose(g);
    return n >= 0;
}
static void write_gz(const std::string &path, const std::string &text) {
    mkdirs(parent(path));
    std::string tmp = path + ".tmp";
    gzFile g = gzopen(tmp.c_str(), "wb9");
    if(!g) throw std::runtime_error("cannot write " + path);
    if(!text.empty() && gzwrite(g, text.data(), (unsigned)text.size()) <= 0) { gzclose(g); throw std::runtime_error("cannot write " + path); }
    gzclose(g);
    if(rename(tmp.c_str(), path.c_str()) != 0) throw std::runtime_error("cannot write " + path);
}

static std::string ROOT;                                              // store.root()
static std::string day_file(const std::string &kind, const std::string &ds) { return ROOT + "/" + kind + "/" + ds + ".jsonl"; }

// the 'key' of a JSONL line as json.loads(line)['key'] gives it ("" when the line is not a dict with a key)
static std::string line_key(const std::string &line) {
    J v = J::parse(line, nullptr, false);
    if(v.is_discarded()) {
        try { v = otr::pyjson::loads(line); } catch(const std::exception &) { return ""; }
    }
    if(!v.is_object() || !v.contains("key")) return "";
    const J &k = v["key"];
    return k.is_string() ? k.get<std::string>() : "\x01" + k.dump();
}

// store.append_unique: the records whose key is not in the file yet, under an flock; returns how many
static long append_unique(const std::string &path, const std::vector<J> &records) {
    if(records.empty()) return 0;
    mkdirs(parent(path));
    FILE *fh = std::fopen(path.c_str(), "a+");
    if(!fh) throw std::runtime_error("cannot open " + path);
    flock(fileno(fh), LOCK_EX);
    std::set<std::string> have;
    bool tail_ok = true;
    {
        std::fseek(fh, 0, SEEK_SET);
        std::string line;
        char buf[1 << 16];
        bool any = false;
        while(std::fgets(buf, sizeof buf, fh)) {
            line += buf;
            if(line.back() != '\n' && !std::feof(fh)) continue;
            any = true;
            tail_ok = line.back() == '\n';
            std::string k = line_key(line);
            if(!k.empty()) have.insert(k);
            line.clear();
        }
        if(!line.empty()) { any = true; tail_ok = false; std::string k = line_key(line); if(!k.empty()) have.insert(k); }
        (void)any;
    }
    std::string out;
    long n = 0;
    for(const auto &r : records) {
        std::string k = r["key"].get<std::string>();
        if(have.count(k)) continue;
        have.insert(k);
        out += dumps(r, true) + "\n";
        n++;
    }
    if(n) {
        std::fseek(fh, 0, SEEK_END);
        if(!tail_ok) std::fputc('\n', fh);
        std::fwrite(out.data(), 1, out.size(), fh);
        std::fflush(fh);
    }
    flock(fileno(fh), LOCK_UN);
    std::fclose(fh);
    return n;
}

// ---------------------------------------------------------------- the day's tickers (collect._scan)
static double change_pct(const std::string &raw) {
    std::string x = otr::strip(raw);
    if(otr::csv::default_na(x)) return NaN;
    if(!x.empty() && x.back() == '%') { double f = otr::csv::xstrtod(x.substr(0, x.size() - 1)); return f; }
    double f = otr::csv::xstrtod(x);
    if(std::isnan(f)) return NaN;
    return std::fabs(f) < 5 ? f * 100 : f;
}
static std::vector<std::string> list_dir(const std::string &dir) {        // os.scandir order (readdir)
    std::vector<std::string> out;
    DIR *d = opendir(dir.c_str());
    if(!d) return out;
    while(struct dirent *e = readdir(d)) { std::string n = e->d_name; if(n[0] != '.') out.push_back(n); }
    closedir(d);
    return out;
}
struct Seen { std::string origin; std::string first; };

static std::vector<std::pair<std::string, Seen>> scan(const std::string &reports, long long day) {
    std::string stamp = dstamp(day), ds = diso(day);
    std::vector<std::pair<std::string, Seen>> out;
    std::map<std::string, size_t> pos;
    static const std::regex stamp_re(R"(_(\d{8})_(\d{6})\.csv$)"), tick_re(R"([A-Z][A-Z0-9.\-]{0,9})");
    const std::vector<std::pair<std::string, std::vector<std::string>>> kinds = {
        {"gainers", {"*gainers*.csv", "*scan*.csv", "sip_candidates_*.csv"}}, {"list", {"sip_daytrade_top10*.csv"}}};
    for(auto &kd : kinds)
        for(const std::string folder : {reports + "/archive/history", reports + "/archive"}) {
            struct stat st;
            if(stat(folder.c_str(), &st) != 0 || !S_ISDIR(st.st_mode)) continue;
            auto names = list_dir(folder);
            for(auto &g : kd.second)
                for(auto &name : names) {
                    if(fnmatch(g.c_str(), name.c_str(), 0) != 0) continue;
                    std::smatch m;
                    if(!std::regex_search(name, m, stamp_re) || m[1] != stamp) continue;
                    std::string run = m[1].str() + m[2].str();                 // YYYYMMDDHHMMSS sorts as the time
                    std::string text;
                    if(!read_file(folder + "/" + name, text)) continue;
                    std::vector<std::vector<std::string>> rows;
                    try { rows = otr::csv::rows(text); } catch(const std::exception &) { continue; }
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
                        auto it = pos.find(t);
                        if(it == pos.end()) { pos[t] = out.size(); out.push_back({t, Seen{kd.first, run}}); }
                        else { auto &s = out[it->second].second; s.first = std::min(s.first, run); s.origin = kd.first; }
                    }
                }
        }
    return out;
}

// ---------------------------------------------------------------- minute bars (bars.minute_bars)
struct MBars {
    std::vector<int64_t> utc;
    Col o, h, l, c, v, n, vw;
    size_t size() const { return utc.size(); }
    bool empty() const { return utc.empty(); }
};
static MBars rows_to_frame(const J &rows) {
    std::map<int64_t, std::array<double, 7>> keyed;
    if(rows.is_array())
        for(const auto &r : rows) {
            auto f = [&](const char *k, double d) { return r.contains(k) && r[k].is_number() && r[k].get<double>() != 0 ? r[k].get<double>() : d; };
            double c = r["c"].get<double>();
            keyed[parse_utc(r["t"].get<std::string>())] = {r["o"].get<double>(), r["h"].get<double>(), r["l"].get<double>(), c, f("v", 0), f("n", 0), f("vw", c)};
        }
    MBars b;
    for(auto &kv : keyed) {
        b.utc.push_back(kv.first);
        b.o.push_back(kv.second[0]); b.h.push_back(kv.second[1]); b.l.push_back(kv.second[2]); b.c.push_back(kv.second[3]);
        b.v.push_back(kv.second[4]); b.n.push_back(kv.second[5]); b.vw.push_back(kv.second[6]);
    }
    return b;
}
static std::string cache_path(long long day, std::string sym) {
    for(auto &ch : sym) if(ch == '/' || ch == '^') ch = '_';
    return ROOT + "/candles/" + diso(day) + "/" + sym + "_1m.csv.gz";
}
static bool read_cached(long long day, const std::string &sym, MBars &b) {
    std::string text;
    std::string path = cache_path(day, sym);
    struct stat st;
    if(stat(path.c_str(), &st) != 0) return false;
    if(!read_gz(path, text)) throw std::runtime_error("cannot read " + path);
    auto rows = otr::csv::rows(text);
    std::map<int64_t, size_t> order;                                  // the cache is written sorted and unique
    b = MBars();
    auto num = [](const std::vector<std::string> &r, size_t k) { return k < r.size() && !otr::csv::default_na(r[k]) ? otr::csv::xstrtod(r[k]) : NaN; };
    for(size_t i = 1; i < rows.size(); i++) {
        auto &r = rows[i];
        if(r.empty() || r[0].empty()) continue;
        b.utc.push_back(parse_utc(r[0]));
        b.o.push_back(num(r, 1)); b.h.push_back(num(r, 2)); b.l.push_back(num(r, 3)); b.c.push_back(num(r, 4));
        b.v.push_back(num(r, 5)); b.n.push_back(num(r, 6)); b.vw.push_back(num(r, 7));
    }
    return true;
}
static std::string g6(double x) { if(std::isnan(x)) return ""; char b[64]; std::snprintf(b, sizeof b, "%.6g", x); return b; }
static void write_cached(long long day, const std::string &sym, const MBars &b) {
    std::string out = "Datetime,Open,High,Low,Close,Volume,Trades,VWAP\n";
    for(size_t i = 0; i < b.size(); i++)
        out += aware(b.utc[i], ' ') + "," + g6(b.o[i]) + "," + g6(b.h[i]) + "," + g6(b.l[i]) + "," + g6(b.c[i]) + "," + g6(b.v[i]) + "," +
               g6(b.n[i]) + "," + g6(b.vw[i]) + "\n";
    write_gz(cache_path(day, sym), out);
}
static bool day_finished(long long day, int64_t now_utc) {
    double nv = et_naive(now_utc);
    long long today = (long long)std::floor(nv / 86400.0);
    int mins = int((nv - today * 86400.0) / 60);
    return day < today || (day == today && mins >= 20 * 60);
}

// the Alpaca bars request (osa_news bars.alpaca_bars_many): {symbol: rows}; throws on a refusal / error
static J alpaca_many(const std::vector<std::string> &syms, int64_t start, int64_t end, const std::string &feed, double timeout,
                     const std::string &tf, const std::string &adjustment) {
    std::string key = osafetch::secret("APCA_API_KEY_ID"), sec = osafetch::secret("APCA_API_SECRET_KEY");
    if(key.empty() || sec.empty()) throw std::runtime_error("no Alpaca keys");
    std::string list;
    for(size_t i = 0; i < syms.size(); i++) list += (i ? "," : "") + syms[i];
    std::vector<std::pair<std::string, std::string>> q = {{"symbols", list}, {"timeframe", tf}, {"start", iso_z(start)}, {"limit", "10000"},
                                                          {"feed", feed}, {"adjustment", adjustment}, {"sort", "asc"}, {"end", iso_z(end)}};
    J out = J::object();
    std::string token;
    for(int page = 0; page < 200; page++) {
        auto qq = q;
        if(!token.empty()) qq.push_back({"page_token", token});
        std::string body;
        try {
            body = osafetch::http_get(std::string(osafetch::BARS_URL) + "?" + osafetch::query(qq),
                                      {"APCA-API-KEY-ID: " + key, "APCA-API-SECRET-KEY: " + sec, "Accept: application/json"}, timeout, {key, sec});
        } catch(const std::exception &e) { throw std::runtime_error(osafetch::redact(e.what(), {key, sec})); }
        J doc = J::parse(body);
        if(doc.contains("bars") && doc["bars"].is_object())
            for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it) {
                if(!out.contains(it.key())) out[it.key()] = J::array();
                if(it.value().is_array()) for(auto &r : it.value()) out[it.key()].push_back(r);
            }
        token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
        if(token.empty()) return out;
    }
    throw std::runtime_error("more than 200 pages of bars");
}
static std::string dots(std::string s, char a, char b) { for(auto &c : s) if(c == a) c = b; return s; }

// provider.history_day(s, day, '1m'): Alpaca adjusted bars of the calendar day 4:00-20:00, else Yahoo; NaN trades / VWAP
static MBars history_day(const std::string &s, long long day, bool use_provider) {
    MBars b;
    if(!use_provider) return b;
    std::string a = osafetch::alpaca_symbol(s);
    if(!a.empty()) {
        try {
            J got = alpaca_many({a}, et_epoch(day, 0, 0), et_epoch(day + 1, 0, 0), "sip", 15, "1Min", "all");
            if(got.contains(a)) {
                std::map<int64_t, std::array<double, 5>> keyed;
                for(auto &r : got[a]) {
                    int64_t t = parse_utc(r["t"].get<std::string>());
                    double nv = et_naive(t);
                    int mins = int(std::floor((nv - std::floor(nv / 86400.0) * 86400.0) / 60));
                    if(mins < 240 || mins >= 1200) continue;
                    keyed[t] = {r["o"].get<double>(), r["h"].get<double>(), r["l"].get<double>(), r["c"].get<double>(),
                                double((int64_t)(r.contains("v") && r["v"].is_number() ? r["v"].get<double>() : 0))};
                }
                for(auto &kv : keyed) {
                    b.utc.push_back(kv.first); b.o.push_back(kv.second[0]); b.h.push_back(kv.second[1]); b.l.push_back(kv.second[2]);
                    b.c.push_back(kv.second[3]); b.v.push_back(kv.second[4]); b.n.push_back(NaN); b.vw.push_back(NaN);
                }
                if(!b.empty()) return b;
            }
        } catch(const std::exception &) {}
    }
    try {
        J doc = otr::yahoo_child::run({"day", s, diso(day), "1m"}, 90);
        if(doc.contains("bars"))
            for(auto &r : doc["bars"]) {
                b.utc.push_back((int64_t)std::llround(r[0].get<double>()));
                b.o.push_back(r[1].get<double>()); b.h.push_back(r[2].get<double>()); b.l.push_back(r[3].get<double>()); b.c.push_back(r[4].get<double>());
                b.v.push_back(r[5].get<double>()); b.n.push_back(NaN); b.vw.push_back(NaN);
            }
    } catch(const std::exception &e) { std::fprintf(stderr, "INFO %s %s 1m backup failed: %s\n", s.c_str(), diso(day).c_str(), e.what()); }
    return b;
}

static std::map<std::string, MBars> minute_bars(const std::vector<std::string> &symbols, long long day, bool refresh, int64_t now_utc, bool provider) {
    bool finished = day_finished(day, now_utc);
    std::map<std::string, MBars> out;
    std::vector<std::string> need;
    for(auto &s : symbols) {
        if(out.count(s) || std::find(need.begin(), need.end(), s) != need.end()) continue;
        MBars b;
        bool have = !refresh && read_cached(day, s, b);
        if(have && (finished || !b.empty())) out[s] = b;
        else need.push_back(s);
    }
    if(need.empty()) return out;
    int64_t start = et_epoch(day - 1, 20, 0), end = et_epoch(day, 20, 0);
    J got = J::object();
    try {
        std::string feed = env_or("OSA_PATTERN_FEED", "sip");
        for(size_t i = 0; i < need.size(); i += 50) {
            std::vector<std::string> part;
            for(size_t k = i; k < std::min(need.size(), i + 50); k++) part.push_back(dots(need[k], '-', '.'));
            J g = alpaca_many(part, start, end, feed, 30, "1Min", "raw");
            for(auto it = g.begin(); it != g.end(); ++it) got[dots(it.key(), '.', '-')] = it.value();
        }
    } catch(const std::exception &e) {
        log_warn("Alpaca 1 minute bars for " + diso(day) + " failed: " + std::string(e.what()).substr(0, 160));
    }
    for(auto &s : need) {
        MBars b = rows_to_frame(got.contains(s) ? got[s] : J::array());
        if(b.empty()) b = history_day(s, day, provider);
        if(!b.empty() && finished) write_cached(day, s, b);
        out[s] = b;
    }
    return out;
}

// ---------------------------------------------------------------- daily bars (bars.daily_bars)
struct DBars { std::vector<long long> day; Col o, h, l, c, v; size_t size() const { return day.size(); } };

static std::map<std::string, DBars> daily_bars(const std::vector<std::string> &symbols, long long last_day, int64_t now_utc) {
    std::map<std::string, DBars> out;
    long long start = last_day - 400;
    std::string recorded = env_or("OSA_PATTERN_DAILY_FILE");
    if(!recorded.empty()) {                 // tests: a recorded {symbol: [[YYYY-MM-DD, o, h, l, c, v], ...]}, no network
        std::ifstream in(recorded);
        if(!in) throw std::runtime_error("cannot read " + recorded);
        J doc = J::parse(in);
        for(auto &s : symbols) {
            if(!doc.contains(s) || !doc[s].is_array()) continue;
            DBars d;
            for(auto &r : doc[s]) {
                long long day = dnum(r[0].get<std::string>());
                if(day < start || day > last_day + 14) continue;
                d.day.push_back(day);
                d.o.push_back(r[1].get<double>()); d.h.push_back(r[2].get<double>()); d.l.push_back(r[3].get<double>()); d.c.push_back(r[4].get<double>()); d.v.push_back(r[5].get<double>());
            }
            if(d.size()) out[s] = d;
        }
        return out;
    }
    osafetch::BarsAnswer a = osafetch::history_many(symbols, "", "1d", false, now_utc, "sip", 15, start);
    for(auto &kv : a.bars) {
        DBars d;
        for(auto &b : kv.second) { d.day.push_back(b.day); d.o.push_back(b.o); d.h.push_back(b.h); d.l.push_back(b.l); d.c.push_back(b.c); d.v.push_back(double(b.v)); }
        if(d.size()) out[kv.first] = d;
    }
    std::vector<std::string> rest;
    for(auto &s : symbols) if(!out.count(s)) rest.push_back(s);
    if(!rest.empty()) {
        std::fprintf(stderr, "INFO %zu of %zu symbols' daily bars from Yahoo: %s\n", rest.size(), symbols.size(), a.error.empty() ? "alpaca: no bars" : a.error.c_str());
        std::vector<std::string> args = {"hold_history", "1d", diso(start), "2.0"};
        for(auto &s : rest) args.push_back(s);
        try {
            J doc = otr::yahoo_child::run(args, 600);
            if(doc.contains("bars") && doc["bars"].is_object())
                for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it) {
                    DBars d;
                    for(auto &r : it.value()) {
                        d.day.push_back(dnum(r[0].get<std::string>()));
                        d.o.push_back(r[1].get<double>()); d.h.push_back(r[2].get<double>()); d.l.push_back(r[3].get<double>()); d.c.push_back(r[4].get<double>()); d.v.push_back(r[5].get<double>());
                    }
                    if(d.size()) out[it.key()] = d;
                }
        } catch(const std::exception &e) { log_warn(std::string("Yahoo daily bars failed: ") + e.what()); }
    }
    for(auto &kv : out) {                                              // df[df.index.date <= last_day + 14]
        DBars &d = kv.second, k;
        for(size_t i = 0; i < d.size(); i++) if(d.day[i] <= last_day + 14) { k.day.push_back(d.day[i]); k.o.push_back(d.o[i]); k.h.push_back(d.h[i]); k.l.push_back(d.l[i]); k.c.push_back(d.c[i]); k.v.push_back(d.v[i]); }
        d = k;
    }
    return out;
}

// ---------------------------------------------------------------- labels (outcome.label)
static const int TARGETS[3] = {3, 5, 7}, STOPS[3] = {3, 5, 10};

static J label(const Col &H, const Col &L, const Col &C, long long i, int direction, long long horizon_end, J pattern_stop, int bar_minutes) {
    double entry = C[(size_t)i];
    if(!std::isfinite(entry) || entry <= 0 || i + 1 >= horizon_end) return J();
    size_t s = (size_t)i + 1, e = (size_t)horizon_end, nb = e - s;
    int sign = direction < 0 ? -1 : 1;
    Col fav(nb), adv(nb);
    for(size_t k = 0; k < nb; k++) {
        double h = H[s + k], l = L[s + k];
        fav[k] = sign > 0 ? (h / entry - 1) * 100 : (1 - l / entry) * 100;
        adv[k] = sign > 0 ? (1 - l / entry) * 100 : (h / entry - 1) * 100;
    }
    auto first = [&](const Col &a, double thr) -> long long { for(size_t k = 0; k < a.size(); k++) if(a[k] >= thr) return (long long)k; return -1; };
    J out = J::object();
    out["entry"] = otr::py_round(entry, 6);
    out["bars"] = (long long)nb;
    out["side"] = sign > 0 ? "long" : "short";
    long long ft[3];
    for(int t = 0; t < 3; t++) ft[t] = first(fav, TARGETS[t]);
    J labels = J::object();
    for(int t = 0; t < 3; t++)
        for(int q = 0; q < 3; q++) {
            long long ti = ft[t], si = first(adv, STOPS[q]);
            int v = (ti < 0 && si < 0) ? 0 : (si >= 0 && (ti < 0 || si <= ti)) ? -1 : 1;
            labels["t" + std::to_string(TARGETS[t]) + "_s" + std::to_string(STOPS[q])] = v;
        }
    out["labels"] = labels;
    auto nanmax = [](const Col &a) { double m = NaN; for(double x : a) if(!std::isnan(x) && (std::isnan(m) || x > m)) m = x; return m; };
    out["mfe_pct"] = otr::py_round(nanmax(fav), 3);
    out["mae_pct"] = otr::py_round(nanmax(adv), 3);
    out["ret_end_pct"] = otr::py_round(sign * (C[e - 1] / entry - 1) * 100, 3);
    int steps[4];
    if(bar_minutes >= 390) { steps[0] = 1; steps[1] = 3; steps[2] = 5; steps[3] = 10; }
    else { const int mm[4] = {5, 15, 30, 60}; for(int k = 0; k < 4; k++) steps[k] = std::max(1, mm[k] / bar_minutes); }
    const char *names[4] = {"ret_5", "ret_15", "ret_30", "ret_60"};
    for(int k = 0; k < 4; k++) out[names[k]] = (size_t)steps[k] <= nb ? J(otr::py_round(sign * (C[s + steps[k] - 1] / entry - 1) * 100, 3)) : J();
    for(int t = 0; t < 3; t++) out["min_to_t" + std::to_string(TARGETS[t])] = ft[t] >= 0 ? J((long long)(ft[t] + 1) * bar_minutes) : J();
    if(pattern_stop.is_number()) {
        double ps = pattern_stop.get<double>();
        if(std::isfinite(ps) && ps > 0) {
            double stop_dist = sign * (entry - ps) / entry * 100;
            if(stop_dist > 0) {
                long long si = first(adv, stop_dist), ti = ft[1];
                out["pstop_pct"] = otr::py_round(stop_dist, 3);
                out["t5_pstop"] = (ti < 0 && si < 0) ? 0 : (si >= 0 && (ti < 0 || si <= ti)) ? -1 : 1;
            }
        }
    }
    return out;
}

static J outcome_record(const J &det, const J &lab) {
    J rec = J::object();
    for(const char *k : {"day", "ticker", "tf", "time", "pattern", "pattern_id", "family", "direction", "source", "strength", "features", "price", "stop", "universe"})
        if(det.contains(k)) rec[k] = det[k];
    rec["type"] = "outcome";
    rec["key"] = "out:" + det["key"].get<std::string>().substr(4);
    rec["det_key"] = det["key"];
    for(auto it = lab.begin(); it != lab.end(); ++it) rec[it.key()] = it.value();
    return rec;
}

// ---------------------------------------------------------------- frames and detections
struct TFrame { P::Bars b; std::vector<int64_t> utc; };            // bars + their UTC times (aware isoformat)

static TFrame tframe(const MBars &m) {
    TFrame f;
    for(size_t i = 0; i < m.size(); i++) {
        f.b.t.push_back(et_naive(m.utc[i])); f.utc.push_back(m.utc[i]);
        f.b.o.push_back(m.o[i]); f.b.h.push_back(m.h[i]); f.b.l.push_back(m.l[i]); f.b.c.push_back(m.c[i]); f.b.v.push_back(m.v[i]);
    }
    return f;
}
static TFrame resample5(const TFrame &f) {
    TFrame o;
    o.b = P::resample(f.b, 5);
    for(double t : o.b.t) {                                            // the group's UTC start (offset of its first bar)
        size_t k = 0;
        while(k < f.b.size() && std::floor(f.b.t[k] / 300.0) * 300.0 != t) k++;
        o.utc.push_back(f.utc[k] - (int64_t)std::llround(f.b.t[k] - t));
    }
    return o;
}

static int pattern_id(const std::string &name) {
    const auto &v = P::PATTERNS();
    for(size_t i = 0; i < v.size(); i++) if(v[i].name == name) return int(i) + 1;
    throw std::runtime_error("unknown pattern " + name);
}
static std::string family_of(const std::string &name) { const P::Pat *p = P::by_name(name); return p ? p->family : ""; }

// detect.detect_frame records for an intraday frame (aware times) or a daily one (dates)
static std::vector<J> detect(const TFrame &f, const std::string &ticker, const std::string &tf, long long day, otr::Opt pc, otr::Opt ph, otr::Opt pl,
                             const std::string &universe) {
    std::vector<J> out;
    bool intraday = tf != "1d";
    for(auto &r : P::detect_frame(f.b, tf, day, pc, ph, pl)) {
        size_t i = (size_t)r.bar;
        std::string when, stamp, dday;
        if(intraday) {
            when = aware(f.utc[i], 'T');
            std::string nv = otr::secs_iso(f.b.t[i]);
            stamp = nv.substr(11, 2) + nv.substr(14, 2);
            dday = nv.substr(0, 10);
        } else {
            when = otr::secs_iso(f.b.t[i]);
            dday = when.substr(0, 10);
            stamp = dday.substr(0, 4) + dday.substr(5, 2) + dday.substr(8, 2);
        }
        J d = J::object();
        d["type"] = "detection";
        d["key"] = "det:" + dday + ":" + ticker + ":" + tf + ":" + stamp + ":" + r.pattern;
        d["day"] = dday; d["ticker"] = ticker; d["tf"] = tf; d["time"] = when; d["bar"] = r.bar;
        d["pattern"] = r.pattern; d["pattern_id"] = pattern_id(r.pattern); d["family"] = family_of(r.pattern); d["direction"] = r.direction;
        d["source"] = "osa"; d["price"] = r.price; d["level"] = r.level; d["stop"] = r.stop; d["target"] = r.target;
        d["strength"] = r.strength; d["features"] = r.features;
        d["detector_version"] = P::DETECTOR_VERSION; d["catalog_version"] = 1;
        d["universe"] = universe;
        out.push_back(d);
    }
    return out;
}

static std::string shape(double o, double h, double l, double c) {
    double rng = h - l;
    if(rng <= 0) return "flat";
    double body = std::fabs(c - o), up = h - std::max(o, c), lo = std::min(o, c) - l;
    if(body <= 0.1 * rng) { if(lo >= 0.6 * rng) return "dragonfly_doji"; if(up >= 0.6 * rng) return "gravestone_doji"; return "doji"; }
    if(body >= 0.9 * rng) return c > o ? "bull_marubozu" : "bear_marubozu";
    if(lo >= 2 * body && up <= 0.15 * rng) return "hammer_shape";
    if(up >= 2 * body && lo <= 0.15 * rng) return "inverted_hammer_shape";
    if(body <= 0.3 * rng) return "spinning_top";
    return c > o ? "bull" : "bear";
}

// bars.session_candles (kind 23)
static std::vector<J> session_candles(const MBars &m, const TFrame &f, const std::string &ticker, long long day, otr::Opt prev_close) {
    std::vector<J> out;
    struct S { const char *name; int lo, hi; };
    const S sessions[] = {{"overnight", -1, P::PRE_START}, {"pre", P::PRE_START, P::REG_START}, {"regular", P::REG_START, P::REG_END},
                          {"post", P::REG_END, P::POST_END}, {"day", P::PRE_START, P::POST_END}};
    std::string ds = diso(day);
    for(auto &s : sessions) {
        std::vector<size_t> idx;
        for(size_t i = 0; i < m.size(); i++) {
            long long d = f.b.day(i);
            int mm = f.b.minute(i);
            bool sel = s.lo < 0 ? ((d < day && mm >= P::POST_END) || (d == day && mm < P::PRE_START)) : (d == day && mm >= s.lo && mm < s.hi);
            if(sel) idx.push_back(i);
        }
        if(idx.empty()) continue;
        double o = m.o[idx.front()], c = m.c[idx.back()], h = NaN, l = NaN;
        Col vv, pv, tr;
        bool vw_all = true, tr_any = false;
        for(size_t i : idx) {
            if(!std::isnan(m.h[i]) && (std::isnan(h) || m.h[i] > h)) h = m.h[i];
            if(!std::isnan(m.l[i]) && (std::isnan(l) || m.l[i] < l)) l = m.l[i];
            vv.push_back(m.v[i]);
            pv.push_back(m.vw[i] * m.v[i]);
            if(std::isnan(m.vw[i])) vw_all = false;
            if(!std::isnan(m.n[i])) { tr.push_back(m.n[i]); tr_any = true; }
        }
        double v = otr::nansum(vv);
        J vw = J();
        if(v > 0 && vw_all) vw = otr::py_round(otr::nansum(pv) / v, 6);
        J rec = J::object();
        rec["type"] = "candle"; rec["key"] = "candle:" + ds + ":" + ticker + ":" + s.name; rec["day"] = ds; rec["ticker"] = ticker;
        rec["tf"] = "session"; rec["session"] = s.name; rec["time"] = aware(m.utc[idx.front()], 'T'); rec["end"] = aware(m.utc[idx.back()], 'T');
        rec["open"] = o; rec["high"] = h; rec["low"] = l; rec["close"] = c; rec["volume"] = v;
        rec["trades"] = tr_any ? J(otr::nansum(tr)) : J();
        rec["vwap"] = vw; rec["bars"] = (long long)idx.size();
        rec["range_pct"] = l > 0 ? J(otr::py_round((h / l - 1) * 100, 3)) : J();
        rec["chg_pct"] = (prev_close && *prev_close) ? J(otr::py_round((c / *prev_close - 1) * 100, 3)) : J();
        rec["shape"] = shape(o, h, l, c); rec["source"] = "osa";
        out.push_back(rec);
    }
    return out;
}

// collect.baseline: every Nth bar of 4:00-20:00 of the day, both directions
static std::vector<J> baseline(const TFrame &f, const std::string &ticker, long long day, const std::string &tf, int every) {
    std::vector<J> out;
    int bm = P::tf_minutes(tf);
    long long nth = 0;
    for(size_t i = 0; i < f.b.size(); i++) {
        int mm = f.b.minute(i);
        if(!(f.b.day(i) == day && mm >= P::PRE_START && mm < P::POST_END)) continue;
        if(nth++ % every) continue;
        for(int dir : {1, -1}) {
            J lab = label(f.b.h, f.b.l, f.b.c, (long long)i, dir, (long long)f.b.size(), J(), bm);
            if(lab.is_null()) continue;
            J r = J::object();
            r["type"] = "baseline"; r["day"] = diso(day); r["ticker"] = ticker; r["tf"] = tf; r["time"] = aware(f.utc[i], 'T');
            r["phase"] = P::phase_of(mm); r["direction"] = dir;
            for(const char *k : {"labels", "mfe_pct", "mae_pct", "ret_end_pct", "ret_15", "ret_60"}) r[k] = lab[k];
            out.push_back(r);
        }
    }
    return out;
}

// ---------------------------------------------------------------- collect_day
struct Counts { J doc = J::object(); };

static J collect_day(long long day, const std::vector<std::pair<std::string, std::string>> &tickers, int64_t now_utc, bool with_baseline, bool refresh) {
    double nv = et_naive(now_utc);
    long long today = (long long)std::floor(nv / 86400.0);
    int hour = int((nv - today * 86400.0) / 3600);
    bool complete = today > day || (today == day && hour >= 20);
    std::vector<std::string> syms;
    for(auto &t : tickers) syms.push_back(t.first);
    auto minute = minute_bars(syms, day, refresh, now_utc, true);
    std::map<std::string, DBars> daily;
    try { daily = daily_bars(syms, day, now_utc); } catch(const std::exception &e) { log_warn("daily bars for " + diso(day) + " failed: " + e.what()); }
    std::vector<J> dets_all, outs_all, cand_all, base_all;
    for(auto &tu : tickers) {
        const std::string &s = tu.first, &universe = tu.second;
        otr::Opt pc, ph, pl;
        auto dit = daily.find(s);
        if(dit != daily.end()) {
            long long k = -1;
            for(size_t i = 0; i < dit->second.size(); i++) if(dit->second.day[i] < day) k = (long long)i;
            if(k >= 0) { pc = dit->second.c[(size_t)k]; ph = dit->second.h[(size_t)k]; pl = dit->second.l[(size_t)k]; }
        }
        auto mit = minute.find(s);
        if(mit != minute.end() && !mit->second.empty()) {
            TFrame f1 = tframe(mit->second);
            auto c = session_candles(mit->second, f1, s, day, pc);
            cand_all.insert(cand_all.end(), c.begin(), c.end());
            TFrame f5 = resample5(f1);
            for(auto *pr : {&f1, &f5}) {
                std::string tf = pr == &f1 ? "1m" : "5m";
                std::vector<J> dets;
                try { dets = detect(*pr, s, tf, day, pc, ph, pl, universe); }
                catch(const std::exception &e) { log_warn(s + " " + diso(day) + " " + tf + " detection failed: " + e.what()); continue; }
                dets_all.insert(dets_all.end(), dets.begin(), dets.end());
                if(complete)
                    for(auto &d : dets) {
                        J lab = label(pr->b.h, pr->b.l, pr->b.c, d["bar"].get<long long>(), d["direction"].get<int>(), (long long)pr->b.size(), d["stop"], P::tf_minutes(tf));
                        if(!lab.is_null()) outs_all.push_back(outcome_record(d, lab));
                    }
                if(with_baseline && complete) { auto b = baseline(*pr, s, day, tf, tf == "1m" ? 5 : 1); base_all.insert(base_all.end(), b.begin(), b.end()); }
            }
        }
        if(dit != daily.end()) {
            const DBars &dd = dit->second;
            bool has_day = false;
            for(long long x : dd.day) if(x == day) has_day = true;
            if(has_day) {
                TFrame up;
                size_t full_n = 0;
                for(size_t i = 0; i < dd.size(); i++) {
                    if(dd.day[i] <= day + 10) full_n++;
                    if(dd.day[i] > day) continue;
                    up.b.t.push_back(dd.day[i] * 86400.0); up.utc.push_back(0);
                    up.b.o.push_back(dd.o[i]); up.b.h.push_back(dd.h[i]); up.b.l.push_back(dd.l[i]); up.b.c.push_back(dd.c[i]); up.b.v.push_back(dd.v[i]);
                }
                auto dets = detect(up, s, "1d", day, std::nullopt, std::nullopt, std::nullopt, universe);
                dets_all.insert(dets_all.end(), dets.begin(), dets.end());
                long long i_day = (long long)up.b.size() - 1;
                if((long long)full_n >= i_day + 6) {
                    Col H, L, C;
                    for(size_t i = 0; i < dd.size(); i++) if(dd.day[i] <= day + 10) { H.push_back(dd.h[i]); L.push_back(dd.l[i]); C.push_back(dd.c[i]); }
                    for(auto &d : dets) {
                        J lab = label(H, L, C, i_day, d["direction"].get<int>(), i_day + 6, d["stop"], 390);
                        if(!lab.is_null()) outs_all.push_back(outcome_record(d, lab));
                    }
                }
            }
        }
    }
    std::string ds = diso(day);
    long with_bars = 0;
    for(auto &s : syms) { auto it = minute.find(s); if(it != minute.end() && !it->second.empty()) with_bars++; }
    J counts = J::object();
    counts["tickers"] = (long long)syms.size();
    counts["with_bars"] = with_bars;
    counts["detections"] = append_unique(day_file("detections", ds), dets_all);
    counts["outcomes"] = append_unique(day_file("outcomes", ds), outs_all);
    counts["candles"] = append_unique(day_file("candles", ds), cand_all);
    if(!base_all.empty()) {
        std::string text;
        for(auto &r : base_all) text += dumps(r, false) + "\n";
        write_gz(ROOT + "/baseline/" + ds + ".jsonl.gz", text);
    }
    counts["baseline"] = (long long)base_all.size();
    return counts;
}

// ---------------------------------------------------------------- Finviz screens (finviz.collect)
static std::vector<std::pair<std::string, std::string>> screens() {
    static const std::vector<std::pair<std::string, std::string>> candles = {
        {"lls", "long_lower_shadow"}, {"lus", "long_upper_shadow"}, {"h", "hammer"}, {"ih", "inverted_hammer"}, {"stw", "spinning_top_white"},
        {"stb", "spinning_top_black"}, {"d", "doji"}, {"dd", "dragonfly_doji"}, {"gd", "gravestone_doji"}, {"mw", "marubozu_white"}, {"mb", "marubozu_black"}};
    static const char *pats[] = {"horizontal", "horizontal2", "tlresistance", "tlresistance2", "tlsupport", "tlsupport2", "wedgeup", "wedgeup2",
                                 "wedgedown", "wedgedown2", "wedgeresistance", "wedgeresistance2", "wedgesupport", "wedgesupport2", "wedge", "wedge2",
                                 "channelup", "channelup2", "channeldown", "channeldown2", "channel", "channel2", "doubletop", "doublebottom",
                                 "multipletop", "multiplebottom", "headandshoulders", "headandshouldersinv"};
    std::vector<std::pair<std::string, std::string>> out;
    for(auto &c : candles) out.push_back({"ta_candlestick_" + c.first, "fv_" + c.second});
    for(auto *p : pats) out.push_back({std::string("ta_pattern_") + p, std::string("fv_") + p});
    return out;
}

static std::vector<J> finviz_collect(long long day, const std::vector<std::pair<std::string, std::string>> &tickers, const std::string &fixture_dir) {
    std::vector<J> out;
    std::string auth = env_or("FINVIZ_AUTH_TOKEN");
    if(auth.empty() && fixture_dir.empty()) { log_warn("Finviz pattern screens skipped: FINVIZ_AUTH_TOKEN not set"); return out; }
    std::map<std::string, std::string> uni(tickers.begin(), tickers.end());
    std::string ds = diso(day);
    bool first = true;
    for(auto &sc : screens()) {
        osafetch::RawTable t;
        try {
            if(!fixture_dir.empty()) {
                std::string text;
                if(!read_file(fixture_dir + "/" + sc.first + ".csv", text)) continue;
                auto rows = osafetch::csv_rows(text);
                if(rows.empty()) continue;
                t.cols = rows[0];
                t.rows.assign(rows.begin() + 1, rows.end());
            } else {
                if(!first) std::this_thread::sleep_for(std::chrono::seconds(3));      // ~3 s between screens (Finviz's rate limit)
                first = false;
                t = osafetch::export_table("overview", auth, "Over 50K", {sc.first}, "", "usa", 3.0, 2, 20, 60);
            }
        } catch(const std::exception &e) {
            log_warn("Finviz screen " + sc.first + " failed");
            continue;
        }
        auto ct = std::find(t.cols.begin(), t.cols.end(), "Ticker");
        if(t.rows.empty() || ct == t.cols.end()) continue;
        size_t kt = size_t(ct - t.cols.begin());
        auto cp = std::find(t.cols.begin(), t.cols.end(), "Price");
        long long total = (long long)t.rows.size();
        std::map<std::string, J> price;
        auto tick = [&](const std::vector<std::string> &r) { std::string x = kt < r.size() ? r[kt] : ""; return otr::csv::default_na(x) ? std::string("nan") : x; };
        for(auto &r : t.rows) {
            J p = J();
            if(cp != t.cols.end()) {
                size_t k = size_t(cp - t.cols.begin());
                std::string x = k < r.size() ? r[k] : "";
                p = otr::csv::default_na(x) ? J(NaN) : J(otr::csv::xstrtod(x));
            }
            price[tick(r)] = p;
        }
        const P::Pat *pat = P::by_name(sc.second);
        for(auto &r : t.rows) {
            std::string tk = tick(r);
            if(!uni.count(tk)) continue;
            J d = J::object();
            d["type"] = "detection"; d["key"] = "det:" + ds + ":" + tk + ":1d:" + dstamp(day) + ":" + sc.second;
            d["day"] = ds; d["ticker"] = tk; d["tf"] = "1d"; d["time"] = ds; d["bar"] = -1; d["pattern"] = sc.second;
            d["pattern_id"] = pattern_id(sc.second); d["family"] = "finviz"; d["direction"] = pat ? pat->direction : 0; d["source"] = "finviz";
            d["price"] = price[tk]; d["level"] = J(); d["stop"] = J(); d["target"] = J(); d["strength"] = 0.5; d["screen"] = sc.first;
            d["screen_matches"] = total; d["features"] = J{{"phase", "daily"}}; d["universe"] = uni[tk];
            d["detector_version"] = 0; d["catalog_version"] = 1;
            out.push_back(d);
        }
        if(fixture_dir.empty()) std::this_thread::sleep_for(std::chrono::seconds(1));
    }
    return out;
}

// ---------------------------------------------------------------- main (osa_patterns.py cmd_collect)
static std::string py_counts(const J &c) {                            // json.dumps(counts): ", " and ": "
    std::string o = "{";
    bool f = true;
    for(auto it = c.begin(); it != c.end(); ++it) { if(!f) o += ", "; f = false; reg::dump_string(o, it.key()); o += ": " + it.value().dump(); }
    return o + "}";
}

int main(int argc, char **argv) {
    setenv("TZ", "America/New_York", 1);   // always ET (review round 1: a cron TZ=UTC moved the ET day math)
    tzset();
    tzset();
    if(env_or("OSA_REPO").empty()) {                                  // the Yahoo child: this repo's python/osa_yahoo
        char buf[4096];
        ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
        if(n > 0) { buf[n] = 0; std::string p = buf; for(int i = 0; i < 3; i++) p = p.substr(0, p.rfind('/')); setenv("OSA_REPO", p.c_str(), 1); }
    }
    std::string from, to, extra_s, now_s, fixture;
    bool only = false, fv = false, no_base = false, refresh = false;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&]() -> std::string { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } return argv[++i]; };
        if(a == "collect") continue;
        else if(a == "--from") from = val();
        else if(a == "--to") to = val();
        else if(a == "--tickers") extra_s = val();
        else if(a == "--only-tickers") only = true;
        else if(a == "--finviz") fv = true;
        else if(a == "--no-baseline") no_base = true;
        else if(a == "--refresh") refresh = true;
        else if(a == "--now") now_s = val();
        else if(a == "--finviz-dir") fixture = val();
        else {
            std::fprintf(stderr, "usage: osa_patterns_collect --from DAY [--to DAY] [--tickers A,B] [--only-tickers] [--finviz] [--no-baseline] [--refresh] [--now 'YYYY-MM-DD HH:MM'] [--finviz-dir DIR]\n");
            return 64;
        }
    }
    if(from.empty()) { std::fprintf(stderr, "--from is required\n"); return 64; }
    std::string data = env_or("OSA_DATA", env_or("OSAdata", env_or("HOME") + "/osa_data"));
    ROOT = env_or("OSA_PATTERNS_DIR", data + "/patterns");
    if(ROOT.rfind("~", 0) == 0) ROOT = env_or("HOME") + ROOT.substr(1);
    {   // store.write_catalog: the definitions are written by the development repo; check they are all there
        std::string text;
        std::set<std::string> have;
        if(read_file(ROOT + "/catalog.jsonl", text)) { std::istringstream is(text); std::string line; while(std::getline(is, line)) { std::string k = line_key(line); if(!k.empty()) have.insert(k); } }
        long missing = 0;
        for(auto &p : P::PATTERNS()) if(!have.count("pattern:" + p.name)) missing++;
        if(missing) log_warn(std::to_string(missing) + " pattern definitions are not in " + ROOT + "/catalog.jsonl (osa_patterns.py catalog writes them)");
    }
    std::string reports = data + "/screeners/sip/reports";
    int64_t now_utc = (int64_t)std::time(nullptr);
    if(!now_s.empty()) {
        long long d = dnum(now_s);
        now_utc = et_epoch(d, std::stoi(now_s.substr(11, 2)), std::stoi(now_s.substr(14, 2)));
    }
    std::vector<std::string> extra;
    { std::string cur; for(char ch : extra_s + ",") { if(ch == ',') { cur = up(otr::strip(cur)); if(!cur.empty()) extra.push_back(cur); cur.clear(); } else cur += ch; } }
    int rc = 0;
    long long d0 = dnum(from), d1 = dnum(to.empty() ? from : to);
    for(long long day = d0; day <= d1; day++) {
        if(otr::weekday_of(day) >= 5) continue;
        auto t0 = std::chrono::steady_clock::now();
        std::vector<std::pair<std::string, std::string>> tickers;
        if(!only) for(auto &kv : scan(reports, day)) tickers.push_back({kv.first, kv.second.origin});
        for(auto &t : extra) {
            bool have = false;
            for(auto &x : tickers) if(x.first == t) have = true;
            if(!have) tickers.push_back({t, "extra"});
        }
        if(!env_or("OSA_PATTERNS_PRINT_TICKERS").empty()) { for(auto &t : tickers) std::printf("%s %s\n", t.first.c_str(), t.second.c_str()); continue; }
        if(tickers.empty()) { std::printf("%s: no tickers (no archived lists for the day)\n", diso(day).c_str()); std::fflush(stdout); continue; }
        J counts;
        try {
            counts = collect_day(day, tickers, now_utc, !no_base, refresh);
            if(fv) counts["finviz"] = append_unique(day_file("detections", diso(day)), finviz_collect(day, tickers, fixture));
        } catch(const std::exception &e) {
            std::printf("%s: FAILED %s\n", diso(day).c_str(), e.what());
            std::fflush(stdout);
            rc = 1;
            continue;
        }
        double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        std::printf("%s: %s in %.0f s\n", diso(day).c_str(), py_counts(counts).c_str(), secs);
        std::fflush(stdout);
    }
    return rc;
}
