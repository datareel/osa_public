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

// analogs.h: the setup analogs ("the past setups most like this one, and how they ended") in C++: the setup vector
// of one 1 minute bar, the corpus of past bars with their outcomes, and the exact nearest neighbor search. The C++
// production version of osa_public's python/osa_sip/osa_sip/analogs/vector.py (VERSION 2, 79 numbers), corpus.py
// and search.py, and analogs_for() in __init__.py; the Python stays the development version and the reference
// (automate/tests/run_osa_analogs_tests.sh, docs/automation/osa_analogs.md).
//
// Reads the pattern database's own 1 minute candles ($OSA_PATTERNS_DIR, else $OSA_DATA/patterns:
// candles/<day>/<SYM>_1m.csv.gz and the kind 23 session candles candles/<day>.jsonl) with prod's pattern context
// (cpp/osa_trader/patterns.h frame_context). Writes only the corpus files $OSA_ANALOGS_DIR, else
// $OSA_DATA/var/osa_analogs: corpus/<day>.npz, the same .npz files numpy writes (npz.h). No fetch, no keys, no order.

#ifndef OSA_ANALOGS_ANALOGS_H
#define OSA_ANALOGS_ANALOGS_H

#include <sys/stat.h>
#include <zlib.h>

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "csv_frame.h"
#include "np_random.h"
#include "npz.h"
#include "pandas_lite.h"
#include "patterns.h"

namespace analogs {

namespace fs = std::filesystem;
namespace P = otr::patterns;
using otr::Col;
using otr::NaN;
using otr::J;

inline const int VERSION = 2, WINDOW = 30, MIN_BARS = 10, EVERY = 5;
inline const double CLIP = 5.0;
inline const int PATH_STEPS[5] = {5, 15, 30, 60, 120};
inline const int NCTX = 14;
inline const int WIDTH = WINDOW + WINDOW + 5 + NCTX;                 // 79
inline const char *PHASES[3] = {"pre", "regular", "post"};
inline const char *PAIRS[9] = {"t3_s3", "t3_s5", "t3_s10", "t5_s3", "t5_s5", "t5_s10", "t7_s3", "t7_s5", "t7_s10"};
inline const int TARGETS[3] = {3, 5, 7}, STOPS[3] = {3, 5, 10};
inline const int NRET = 7;                                           // ret_5 ret_15 ret_30 ret_60 ret_end mfe mae
inline const int R_RET15 = 1, R_RET60 = 3, R_END = 4, R_MAE = 6;
// the blocks' offsets in the vector: shape, volume, path, context
inline const int B_SHAPE = 0, B_VOLUME = WINDOW, B_PATH = 2 * WINDOW, B_CONTEXT = 2 * WINDOW + 5;

inline int pair_index(const std::string &p) { for(int i = 0; i < 9; i++) if(p == PAIRS[i]) return i; return -1; }
inline int phase_code(int m) {
    if(m >= P::PRE_START && m < P::REG_START) return 0;
    if(m >= P::REG_START && m < P::REG_END) return 1;
    if(m >= P::REG_END && m < P::POST_END) return 2;
    return -1;
}

// ---------------------------------------------------------------- paths
inline std::string env_or(const char *k, const std::string &d = "") { const char *v = std::getenv(k); return v && *v ? v : d; }
inline std::string data_dir() {
    std::string d = env_or("OSA_DATA", env_or("OSAdata"));
    return d.empty() ? env_or("HOME") + "/osa_data" : d;
}
inline std::string patterns_root() { std::string p = env_or("OSA_PATTERNS_DIR"); return p.empty() ? data_dir() + "/patterns" : p; }
inline std::string root() { std::string p = env_or("OSA_ANALOGS_DIR"); return p.empty() ? data_dir() + "/var/osa_analogs" : p; }
inline std::string day_path(const std::string &day) { return root() + "/corpus/" + day + ".npz"; }

inline std::vector<std::string> list_names(const std::string &dir) {
    std::vector<std::string> out;
    std::error_code ec;
    if(!fs::is_directory(dir, ec)) return out;
    for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) out.push_back(it->path().filename().string());
    std::sort(out.begin(), out.end());
    return out;
}
inline bool iso_day_name(const std::string &n) {
    if(n.size() < 10) return false;
    for(int i = 0; i < 10; i++) if(i == 4 || i == 7 ? n[i] != '-' : !(n[i] >= '0' && n[i] <= '9')) return false;
    return true;
}
// corpus.candle_days: the candle day folders first..last
inline std::vector<std::string> candle_days(const std::string &first, const std::string &last) {
    std::vector<std::string> out;
    std::string dir = patterns_root() + "/candles";
    for(auto &n : list_names(dir)) {
        std::error_code ec;
        if(n.size() == 10 && fs::is_directory(dir + "/" + n, ec) && first <= n && n <= last) out.push_back(n);
    }
    return out;
}
// corpus.corpus_days: the corpus files ????-??-??.npz first..last
inline std::vector<std::string> corpus_days(const std::string &first, const std::string &last) {
    std::vector<std::string> out;
    for(auto &n : list_names(root() + "/corpus"))
        if(n.size() == 14 && iso_day_name(n) && n.compare(10, 4, ".npz") == 0 && first <= n.substr(0, 10) && n.substr(0, 10) <= last) out.push_back(n.substr(0, 10));
    return out;
}

// corpus.prev_closes: {ticker: the prior day's regular-session close} from the latest earlier candles/<day>.jsonl
inline std::map<std::string, double> prev_closes(const std::string &day) {
    std::map<std::string, double> out;
    std::string dir = patterns_root() + "/candles", last;
    for(auto &n : list_names(dir))
        if(n.size() == 16 && iso_day_name(n) && n.compare(10, 6, ".jsonl") == 0 && n.substr(0, 10) < day) last = n;
    if(last.empty()) return out;
    std::ifstream in(dir + "/" + last);
    std::string line;
    while(std::getline(in, line)) {
        J r;
        try { r = J::parse(line); } catch(const std::exception &) { continue; }
        if(!r.is_object()) continue;
        auto s = r.find("session"), c = r.find("close"), t = r.find("ticker");
        if(s == r.end() || !s->is_string() || s->get<std::string>() != "regular" || c == r.end() || t == r.end() || !t->is_string()) continue;
        double v;
        if(c->is_number()) v = c->get<double>();
        else continue;
        if(v == 0) continue;
        out[t->get<std::string>()] = v;
    }
    return out;
}

// ---------------------------------------------------------------- candles (bars.read_cached)
struct Candles {
    std::vector<std::string> stamp;     // the CSV's Datetime as written (ET with its offset)
    P::Bars b;                          // naive ET; every row kept (the Python frame has no dropna)
    size_t size() const { return b.size(); }
};
inline std::string safe_sym(std::string s) { for(auto &c : s) if(c == '/' || c == '^') c = '_'; return s; }
inline bool read_cached(const std::string &day, const std::string &sym, Candles &out) {
    std::string path = patterns_root() + "/candles/" + day + "/" + safe_sym(sym) + "_1m.csv.gz";
    struct stat st;
    if(stat(path.c_str(), &st) != 0) return false;
    gzFile g = gzopen(path.c_str(), "rb");
    if(!g) throw std::runtime_error("cannot read " + path);
    std::string text;
    char buf[65536];
    int n;
    while((n = gzread(g, buf, sizeof buf)) > 0) text.append(buf, (size_t)n);
    gzclose(g);
    auto rows = otr::csv::rows(text);
    out = Candles();
    if(rows.empty()) return true;
    auto &head = rows[0];
    auto col = [&](const char *name) { for(size_t i = 0; i < head.size(); i++) if(head[i] == name) return (long)i; return -1L; };
    long io = col("Open"), ih = col("High"), il = col("Low"), ic = col("Close"), iv = col("Volume");
    if(io < 0 || ih < 0 || il < 0 || ic < 0) throw std::runtime_error(path + ": no OHLC columns");
    auto num = [](const std::vector<std::string> &r, long k) { return k >= 0 && (size_t)k < r.size() && !otr::csv::default_na(r[(size_t)k]) ? otr::csv::xstrtod(r[(size_t)k]) : NaN; };
    for(size_t i = 1; i < rows.size(); i++) {
        auto &r = rows[i];
        if(r.empty() || r[0].size() < 19) continue;
        out.stamp.push_back(r[0].substr(0, 10) + "T" + r[0].substr(11));
        out.b.t.push_back(otr::iso_secs(r[0].substr(0, 10) + "T" + r[0].substr(11, 8)));
        out.b.o.push_back(num(r, io)); out.b.h.push_back(num(r, ih)); out.b.l.push_back(num(r, il)); out.b.c.push_back(num(r, ic));
        out.b.v.push_back(iv >= 0 ? num(r, iv) : 0.0);
    }
    return true;
}

// ---------------------------------------------------------------- the setup vector (vector.py FrameVectors)
inline double clip(double x, double lo = -CLIP, double hi = CLIP) {
    if(std::isnan(x)) x = 0.0;
    else if(std::isinf(x)) x = x > 0 ? hi : lo;
    return x < lo ? lo : x > hi ? hi : x;
}

struct FrameVectors {
    const P::Bars &b;
    P::Ctx ctx;
    size_t n;
    Col atr, lr, logc, vol;
    std::vector<int> minute;
    std::vector<long long> date;
    std::vector<long long> day_start;
    std::vector<char> on_day;

    FrameVectors(const P::Bars &bars, otr::Opt prev_close) : b(bars), ctx(P::frame_context(bars, prev_close, true)), n(bars.size()) {
        atr.resize(n); lr.resize(n); logc.resize(n); vol.resize(n); minute.resize(n); date.resize(n); day_start.resize(n); on_day.resize(n);
        for(size_t i = 0; i < n; i++) {
            double a = ctx.atr_pct[i];
            atr[i] = std::isfinite(a) && a > 0 ? a / 100.0 : NaN;
            logc[i] = b.c[i] > 0 ? std::log(b.c[i]) : NaN;
            double v = b.v[i];
            vol[i] = std::isfinite(v) && v >= 0 ? v : 0.0;
            minute[i] = b.minute(i);
            date[i] = b.day(i);
            on_day[i] = minute[i] >= P::PRE_START && minute[i] < P::POST_END;
        }
        for(size_t i = 0; i < n; i++) {
            double d = i ? logc[i] - logc[i - 1] : 0.0;
            lr[i] = std::isnan(d) ? 0.0 : d;
        }
        long long start = -1, prev = LLONG_MIN;
        for(size_t i = 0; i < n; i++) {
            if(date[i] != prev) { start = -1; prev = date[i]; }
            if(on_day[i] && start < 0) start = (long long)i;
            day_start[i] = start;
        }
    }
    int phase(size_t i) const { return phase_code(minute[i]); }
    bool usable(size_t i) const {
        long long s = day_start[i];
        return on_day[i] && s >= 0 && (long long)i - s + 1 >= MIN_BARS && std::isfinite(atr[i]);
    }
    // the vector at the close of bar i (79 float32), false when the bar has none
    bool at(size_t i, std::vector<float> &out) const {
        if(!usable(i)) return false;
        const int w = WINDOW;
        double a = atr[i];
        size_t lo = i + 1 >= (size_t)w ? i - w + 1 : 0;
        size_t len = i + 1 - lo;
        double shape[WINDOW] = {0}, volume[WINDOW] = {0}, path[5] = {0}, context[NCTX];
        for(size_t k = 0; k < len; k++) shape[w - len + k] = lr[lo + k] / a;
        size_t s = (size_t)day_start[i];
        std::vector<double> pos;
        for(size_t k = s; k <= i; k++) if(vol[k] > 0) pos.push_back(vol[k]);
        double med = 0.0;
        if(!pos.empty()) {
            std::sort(pos.begin(), pos.end());
            size_t m = pos.size();
            med = m % 2 ? pos[m / 2] : (pos[m / 2 - 1] + pos[m / 2]) / 2.0;
        }
        if(med > 0)
            for(size_t k = 0; k < len; k++) volume[w - len + k] = std::log1p(vol[lo + k] / med) - std::log(2.0);
        for(int j = 0; j < 5; j++) {
            int k = PATH_STEPS[j];
            size_t bb = i >= (size_t)k ? i - k : 0;
            if(std::isfinite(logc[i]) && std::isfinite(logc[bb])) path[j] = (logc[i] - logc[bb]) / a / std::sqrt((double)k);
        }
        double rsi = ctx.rsi[i], rv = ctx.rvol[i], dc = ctx.day_chg[i], gp = ctx.gap[i], tr = ctx.trend[i];
        double rng = ctx.hod[i] - ctx.lod[i];
        double tod = (double)(minute[i] - P::PRE_START) / (double)(P::POST_END - P::PRE_START) * 2 * M_PI;
        double c[NCTX] = {
            ctx.vwap_dist[i] / 100 / a / 4,
            ctx.from_hod[i] / 100 / a / 4,
            ctx.from_lod[i] / 100 / a / 4,
            std::isfinite(rsi) ? (rsi - 50) / 25 : 0.0,
            std::isfinite(rv) && rv > 0 ? std::log(rv) : 0.0,
            std::isfinite(dc) ? dc / 20 : 0.0,
            std::isfinite(gp) ? gp / 20 : 0.0,
            std::isfinite(tr) ? tr : 0.0,
            std::sin(tod), std::cos(tod),
            std::isfinite(rng) && rng > 0 ? ((b.c[i] - ctx.lod[i]) / rng * 2 - 1) : 0.0,
            std::isfinite(dc) ? 0.0 : 1.0,
            std::isfinite(rsi) ? 0.0 : 1.0,
            std::isfinite(rv) && rv > 0 ? 0.0 : 1.0,
        };
        std::copy(c, c + NCTX, context);
        out.resize(WIDTH);
        const double ws = 1.0 / std::sqrt((double)w), wv = 0.6 / std::sqrt((double)w), wp = 1.0 / std::sqrt(5.0), wc = 1.2 / std::sqrt((double)NCTX);
        for(int k = 0; k < w; k++) out[B_SHAPE + k] = (float)(clip(shape[k]) * ws);
        for(int k = 0; k < w; k++) out[B_VOLUME + k] = (float)(clip(volume[k], -3, 3) * wv);
        for(int k = 0; k < 5; k++) out[B_PATH + k] = (float)(clip(path[k]) * wp);
        for(int k = 0; k < NCTX; k++) out[B_CONTEXT + k] = (float)(clip(context[k]) * wc);
        return true;
    }
    // vwap_atr, lod_atr, day_chg (reports and subsets; not in the vector)
    void extension(size_t i, float e[3]) const {
        double a = atr[i];
        e[0] = (float)(std::isfinite(a) ? ctx.vwap_dist[i] / 100 / a : NaN);
        e[1] = (float)(std::isfinite(a) ? ctx.from_lod[i] / 100 / a : NaN);
        e[2] = (float)(std::isfinite(ctx.day_chg[i]) ? ctx.day_chg[i] : NaN);
    }
};

// outcome.label(df, i, direction 1, horizon_end, None, 1): the long labels and returns of an entry at the close of
// bar i (the same arithmetic as cpp/osa_patterns/osa_patterns_collect.cpp label()); false without a later bar
inline bool label_long(const P::Bars &b, size_t i, size_t horizon_end, signed char labels[9], float rets[NRET]) {
    double entry = b.c[i];
    if(!std::isfinite(entry) || entry <= 0 || i + 1 >= horizon_end) return false;
    size_t s = i + 1, nb = horizon_end - s;
    Col fav(nb), adv(nb);
    for(size_t k = 0; k < nb; k++) {
        fav[k] = (b.h[s + k] / entry - 1) * 100;
        adv[k] = (1 - b.l[s + k] / entry) * 100;
    }
    auto first = [](const Col &a, double thr) -> long long { for(size_t k = 0; k < a.size(); k++) if(a[k] >= thr) return (long long)k; return -1; };
    for(int t = 0; t < 3; t++) {
        long long ti = first(fav, TARGETS[t]);
        for(int q = 0; q < 3; q++) {
            long long si = first(adv, STOPS[q]);
            labels[t * 3 + q] = (signed char)((ti < 0 && si < 0) ? 0 : (si >= 0 && (ti < 0 || si <= ti)) ? -1 : 1);
        }
    }
    auto nanmax = [](const Col &a) { double m = NaN; for(double x : a) if(!std::isnan(x) && (std::isnan(m) || x > m)) m = x; return m; };
    const int mm[4] = {5, 15, 30, 60};
    for(int k = 0; k < 4; k++)
        rets[k] = (size_t)mm[k] <= nb ? (float)otr::py_round((b.c[s + mm[k] - 1] / entry - 1) * 100, 3) : (float)NaN;
    rets[4] = (float)otr::py_round((b.c[horizon_end - 1] / entry - 1) * 100, 3);
    rets[5] = (float)otr::py_round(nanmax(fav), 3);
    rets[6] = (float)otr::py_round(nanmax(adv), 3);
    return true;
}

// ---------------------------------------------------------------- the corpus (corpus.py)
struct Corpus {
    std::vector<float> X;               // n x WIDTH
    std::vector<signed char> labels;    // n x 9
    std::vector<float> rets;            // n x 7
    std::vector<signed char> phase;
    std::vector<int16_t> minute;
    std::vector<float> ext;             // n x 3
    std::vector<std::string> ticker, day;
    size_t width_tk = 0;                // the stored <U width (0: the tickers' longest)
    size_t size() const { return phase.size(); }
    void append(const Corpus &o) {
        X.insert(X.end(), o.X.begin(), o.X.end()); labels.insert(labels.end(), o.labels.begin(), o.labels.end());
        rets.insert(rets.end(), o.rets.begin(), o.rets.end()); phase.insert(phase.end(), o.phase.begin(), o.phase.end());
        minute.insert(minute.end(), o.minute.begin(), o.minute.end()); ext.insert(ext.end(), o.ext.begin(), o.ext.end());
        ticker.insert(ticker.end(), o.ticker.begin(), o.ticker.end()); day.insert(day.end(), o.day.begin(), o.day.end());
        width_tk = std::max(width_tk, o.width_tk);
    }
};

// corpus.frame_rows: every `every`th bar of the day (4:00-20:00) with a vector and a label
inline Corpus frame_rows(const P::Bars &b, const std::string &ticker, long long day, otr::Opt prev_close, int every) {
    FrameVectors fv(b, prev_close);
    Corpus out;
    std::vector<size_t> on;
    for(size_t i = 0; i < fv.n; i++) if(fv.date[i] == day && fv.on_day[i]) on.push_back(i);
    std::vector<float> v;
    for(size_t j = 0; j < on.size(); j += (size_t)every) {
        size_t i = on[j];
        if(!fv.at(i, v)) continue;
        signed char lab[9];
        float r[NRET];
        if(!label_long(b, i, fv.n, lab, r)) continue;
        out.X.insert(out.X.end(), v.begin(), v.end());
        out.labels.insert(out.labels.end(), lab, lab + 9);
        out.rets.insert(out.rets.end(), r, r + NRET);
        out.phase.push_back((signed char)fv.phase(i));
        out.minute.push_back((int16_t)fv.minute[i]);
        float e[3];
        fv.extension(i, e);
        out.ext.insert(out.ext.end(), e, e + 3);
        out.ticker.push_back(ticker);
    }
    out.width_tk = ticker.size();
    return out;
}

inline std::vector<std::pair<std::string, osa_npz::Array>> to_arrays(const Corpus &c) {
    size_t n = c.size();
    std::vector<int32_t> ver = {VERSION, WINDOW};
    return {{"version", osa_npz::make("<i4", {2}, ver)},
            {"X", osa_npz::make("<f4", {n, (size_t)WIDTH}, c.X)},
            {"labels", osa_npz::make("|i1", {n, 9}, c.labels)},
            {"rets", osa_npz::make("<f4", {n, (size_t)NRET}, c.rets)},
            {"phase", osa_npz::make("|i1", {n}, c.phase)},
            {"minute", osa_npz::make("<i2", {n}, c.minute)},
            {"ext", osa_npz::make("<f4", {n, 3}, c.ext)},
            {"ticker", osa_npz::make_str(c.ticker, n ? std::max<size_t>(1, c.width_tk) : 12)}};
}

// one corpus file; false when its vector version is another (load_days skips it)
inline bool read_day(const std::string &path, Corpus &c, const std::string &day = "") {
    auto z = osa_npz::load(path);
    auto need = [&](const char *k) -> const osa_npz::Array & {
        auto it = z.find(k);
        if(it == z.end()) throw std::runtime_error(path + ": no " + k);
        return it->second;
    };
    const auto &ver = need("version");
    if(ver.count() != 2 || ver.descr.substr(1) != "i4" || ver.as<int32_t>()[0] != VERSION || ver.as<int32_t>()[1] != WINDOW) return false;
    const auto &X = need("X"), &lab = need("labels"), &rets = need("rets"), &ph = need("phase"), &mi = need("minute"), &ext = need("ext"), &tk = need("ticker");
    if(X.descr != "<f4" || lab.descr != "|i1" || rets.descr != "<f4" || ph.descr != "|i1" || mi.descr != "<i2" || ext.descr != "<f4" || tk.descr.compare(0, 2, "<U") != 0)
        throw std::runtime_error(path + ": unexpected dtypes");
    size_t n = ph.count();
    if(X.count() != n * WIDTH || lab.count() != n * 9 || rets.count() != n * NRET || mi.count() != n || ext.count() != n * 3 || tk.count() != n)
        throw std::runtime_error(path + ": unexpected shapes");
    c = Corpus();
    c.X.assign(X.as<float>(), X.as<float>() + n * WIDTH);
    c.labels.assign(lab.as<signed char>(), lab.as<signed char>() + n * 9);
    c.rets.assign(rets.as<float>(), rets.as<float>() + n * NRET);
    c.phase.assign(ph.as<signed char>(), ph.as<signed char>() + n);
    c.minute.assign(mi.as<int16_t>(), mi.as<int16_t>() + n);
    c.ext.assign(ext.as<float>(), ext.as<float>() + n * 3);
    for(size_t i = 0; i < n; i++) c.ticker.push_back(tk.str(i));
    c.day.assign(n, day);
    c.width_tk = tk.itemsize() / 4;
    return true;
}

// corpus.load_days: the given days' corpus in one set of arrays (days without a file, or of another version, left out)
inline Corpus load_days(const std::vector<std::string> &days) {
    Corpus all;
    for(auto &d : days) {
        std::string p = day_path(d);
        struct stat st;
        if(stat(p.c_str(), &st) != 0) continue;
        Corpus c;
        if(!read_day(p, c, d)) { std::fprintf(stderr, "WARNING %s: corpus made with another vector version: run build --refresh\n", d.c_str()); continue; }
        all.append(c);
    }
    return all;
}

// ---------------------------------------------------------------- the search (search.py, exact)
struct Index {
    const Corpus &h;
    const std::vector<float> &X;        // the (possibly masked) vectors
    std::vector<float> norm;
    std::map<std::string, int> tmap;
    std::vector<int> tcode;
    Index(const Corpus &hist, const std::vector<float> &x) : h(hist), X(x) {
        size_t n = h.size();
        norm.resize(n);
        for(size_t r = 0; r < n; r++) {
            double s = 0;
            const float *p = &X[r * WIDTH];
            for(int k = 0; k < WIDTH; k++) s += (double)p[k] * (double)p[k];
            norm[r] = (float)s;
        }
        std::vector<std::string> names(h.ticker);
        std::sort(names.begin(), names.end());
        names.erase(std::unique(names.begin(), names.end()), names.end());
        for(size_t i = 0; i < names.size(); i++) tmap[names[i]] = (int)i;
        tcode.resize(n);
        for(size_t r = 0; r < n; r++) tcode[r] = tmap[h.ticker[r]];
    }
    size_t size() const { return h.size(); }
    // the k nearest allowed rows of one query (squared Euclidean, float32 as numpy: qn + nr - 2 q.x), -1 / inf padded.
    // phase < -1: no phase filter; before_day empty: no day filter; exclude empty: no ticker filter
    void query(const float *q, int k, int phase, const std::string &before_day, const std::string &exclude,
               std::vector<long long> &idx, std::vector<float> &dist) const {
        idx.assign((size_t)k, -1);
        dist.assign((size_t)k, INFINITY);
        double qs = 0;
        for(int j = 0; j < WIDTH; j++) qs += (double)q[j] * (double)q[j];
        float qn = (float)qs;
        int ex = -2;
        if(!exclude.empty()) { auto it = tmap.find(exclude); ex = it == tmap.end() ? -1 : it->second; }
        std::vector<std::pair<float, long long>> cand;
        size_t allowed = 0;
        for(size_t r = 0; r < size(); r++) {
            if(phase > -2 && h.phase[r] != phase) continue;
            if(!before_day.empty() && !(h.day[r] < before_day)) continue;
            allowed++;
            if(ex > -2 && tcode[r] == ex) continue;
            const float *x = &X[r * WIDTH];
            double dot = 0;
            for(int j = 0; j < WIDTH; j++) dot += (double)q[j] * (double)x[j];
            float d = (qn + norm[r]) - 2.0f * (float)dot;
            if(d < 0) d = 0;
            cand.push_back({d, (long long)r});
        }
        size_t kk = std::min<size_t>((size_t)k, allowed);
        size_t take = std::min(kk, cand.size());
        std::partial_sort(cand.begin(), cand.begin() + (long)take, cand.end());
        for(size_t j = 0; j < take; j++) { idx[j] = cand[j].second; dist[j] = cand[j].first; }
    }
};

// search.summarize for one query's neighbors
struct Summary { long long n = 0; double win = NaN, loss = NaN, fade = NaN, ev = NaN, ret_15 = NaN, ret_60 = NaN, mae = NaN; };
inline Summary summarize(const Corpus &h, const std::vector<long long> &idx, const std::string &pair) {
    double t = std::atof(pair.substr(1, pair.find("_s") - 1).c_str()), s = std::atof(pair.substr(pair.find("_s") + 2).c_str());
    int p = pair_index(pair), fp = pair_index("t3_s3");
    size_t k = idx.size();
    Col w(k), l(k), f(k), e(k), r15(k), r60(k), ma(k);
    long long n = 0;
    for(size_t j = 0; j < k; j++) {
        bool ok = idx[j] >= 0;
        size_t r = ok ? (size_t)idx[j] : 0;
        double lab = h.labels[r * 9 + p];
        double fade = h.labels[r * 9 + fp] < 0 ? 1.0 : 0.0;
        double re = h.rets[r * NRET + R_END];
        double ev = lab > 0 ? t : lab < 0 ? -s : (std::isnan(re) ? 0.0 : std::isinf(re) ? (re > 0 ? 1.7976931348623157e308 : -1.7976931348623157e308) : re);
        auto nz = [](double x) { return std::isnan(x) ? 0.0 : x; };
        n += ok;
        w[j] = ok ? (lab > 0) : 0.0; l[j] = ok ? (lab < 0) : 0.0; f[j] = ok ? fade : 0.0; e[j] = ok ? ev : 0.0;
        r15[j] = ok ? nz(h.rets[r * NRET + R_RET15]) : 0.0; r60[j] = ok ? nz(h.rets[r * NRET + R_RET60]) : 0.0; ma[j] = ok ? nz(h.rets[r * NRET + R_MAE]) : 0.0;
    }
    Summary out;
    out.n = n;
    if(n > 0) {
        auto m = [&](const Col &a) { return otr::np_pairwise(a.data(), a.size()) / (double)n; };
        out.win = m(w); out.loss = m(l); out.fade = m(f); out.ev = m(e); out.ret_15 = m(r15); out.ret_60 = m(r60); out.mae = m(ma);
    }
    return out;
}

// search.pair_ev: the realized % of an entry under a pair
inline double pair_ev(const Corpus &h, size_t r, const std::string &pair) {
    double t = std::atof(pair.substr(1, pair.find("_s") - 1).c_str()), s = std::atof(pair.substr(pair.find("_s") + 2).c_str());
    int lab = h.labels[r * 9 + pair_index(pair)];
    double re = h.rets[r * NRET + R_END];
    return lab > 0 ? t : lab < 0 ? -s : (std::isnan(re) ? 0.0 : re);
}

// numpy's pairwise sum of float32 (float accumulators): np.mean of a float32 array
inline float np_pairwise_f(const float *a, size_t n) {
    if(n < 8) { float r = 0.f; for(size_t i = 0; i < n; i++) r += a[i]; return r; }
    if(n <= 128) {
        float r[8];
        for(int j = 0; j < 8; j++) r[j] = a[j];
        size_t i;
        for(i = 8; i < n - (n % 8); i += 8) for(int j = 0; j < 8; j++) r[j] += a[i + j];
        float res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for(; i < n; i++) res += a[i];
        return res;
    }
    size_t n2 = n / 2;
    n2 -= n2 % 8;
    return np_pairwise_f(a, n2) + np_pairwise_f(a + n2, n - n2);
}

// ---------------------------------------------------------------- the trader's shadow (__init__.py history / analogs_for / shadow_fields)
inline long long day_number(const std::string &iso) {
    return otr::days_from_civil(std::stoi(iso.substr(0, 4)), std::stoi(iso.substr(5, 2)), std::stoi(iso.substr(8, 2)));
}

// one corpus as a search index (the Index keeps references into data: a History is never moved once built)
struct History {
    Corpus data;
    std::unique_ptr<Index> index;
    size_t size() const { return data.size(); }
};

// the rows keep of a corpus, in that order
inline Corpus take_rows(const Corpus &c, const std::vector<int64_t> &keep) {
    Corpus o;
    o.width_tk = c.width_tk;
    for(int64_t r64 : keep) {
        size_t r = (size_t)r64;
        o.X.insert(o.X.end(), c.X.begin() + (long)(r * WIDTH), c.X.begin() + (long)((r + 1) * WIDTH));
        o.labels.insert(o.labels.end(), c.labels.begin() + (long)(r * 9), c.labels.begin() + (long)((r + 1) * 9));
        o.rets.insert(o.rets.end(), c.rets.begin() + (long)(r * NRET), c.rets.begin() + (long)((r + 1) * NRET));
        o.phase.push_back(c.phase[r]);
        o.minute.push_back(c.minute[r]);
        o.ext.insert(o.ext.end(), c.ext.begin() + (long)(r * 3), c.ext.begin() + (long)((r + 1) * 3));
        o.ticker.push_back(c.ticker[r]);
        o.day.push_back(c.day[r]);
    }
    return o;
}

// analogs.history: the corpus of first..last as a search index, cached until the set of days or a file's mtime
// changes. max_rows > 0 keeps an even sample of that many rows: np.sort(default_rng(11).choice(n, max_rows,
// replace=False)), draw for draw (np_random.h). The Python holds one index per process; this keeps the last few
// (the same answers: a cache hit is the index a reload would build).
inline const History &history(const std::string &first, const std::string &last, size_t max_rows = 0) {
    struct Entry { std::vector<std::pair<std::string, long long>> stamp; std::unique_ptr<History> h; };
    static std::map<std::string, Entry> cache;
    std::vector<std::string> days = corpus_days(first, last);
    std::vector<std::pair<std::string, long long>> stamp;
    for(auto &d : days) {
        struct stat st;
        long long ns = stat(day_path(d).c_str(), &st) == 0 ? (long long)st.st_mtim.tv_sec * 1000000000LL + st.st_mtim.tv_nsec : -1;
        stamp.push_back({d, ns});
    }
    std::string key = root() + "|" + first + "|" + last + "|" + std::to_string(max_rows);
    auto it = cache.find(key);
    if(it != cache.end() && it->second.stamp == stamp) return *it->second.h;
    auto h = std::make_unique<History>();
    h->data = load_days(days);
    size_t n = h->data.size();
    if(max_rows && n > max_rows) {
        osa_np::PCG64 rng(11);
        std::vector<int64_t> keep = rng.choice((int64_t)n, (int64_t)max_rows);
        std::sort(keep.begin(), keep.end());
        h->data = take_rows(h->data, keep);
    }
    h->index = std::make_unique<Index>(h->data, h->data.X);
    if(cache.size() >= 4) cache.clear();
    Entry &e = cache[key];
    e.stamp = stamp;
    e.h = std::move(h);
    return *e.h;
}

// analogs.analogs_for: the analog summary of bar i of a 1 minute frame (Analog_N ... Analog_Dist), neighbors from
// corpus days before `day` in the same session phase, never the same ticker. {} when bar i has no vector or there is
// no history. index: the history to search; null or empty -> the lookback_days before `day` (no sample), as the
// Python's `index or history(...)`.
inline J analogs_for(const P::Bars &b, size_t i, const std::string &day, const std::string &ticker, otr::Opt prev_close,
                     int k = 50, int lookback_days = 60, const std::string &pair = "t5_s3", const History *index = nullptr) {
    J out = J::object();
    FrameVectors fv(b, prev_close);
    std::vector<float> v;
    if(!fv.at(i, v)) return out;
    int ph = fv.phase(i);
    if(ph < 0) return out;
    long long dn = day_number(day);
    if(!index || !index->size()) index = &history(otr::civil_date(dn - lookback_days), otr::civil_date(dn - 1));
    if(!index->size()) return out;
    std::vector<long long> idx;
    std::vector<float> dist;
    index->index->query(v.data(), k, ph, day, ticker, idx, dist);
    Summary s = summarize(index->data, idx, pair);
    if(!s.n) return out;
    std::vector<float> dv;
    for(size_t j = 0; j < idx.size(); j++) if(idx[j] >= 0) dv.push_back(dist[j]);
    float mean = np_pairwise_f(dv.data(), dv.size()) / (float)dv.size();
    out["Analog_N"] = s.n;
    out["Analog_Pair"] = pair;
    out["Analog_Win"] = otr::py_round(s.win, 3);
    out["Analog_Loss"] = otr::py_round(s.loss, 3);
    out["Analog_Fade"] = otr::py_round(s.fade, 3);
    out["Analog_EV"] = otr::py_round(s.ev, 3);
    out["Analog_Ret15"] = otr::py_round(s.ret_15, 3);
    out["Analog_MAE"] = otr::py_round(s.mae, 3);
    out["Analog_Phase"] = PHASES[ph];
    out["Analog_Dist"] = otr::py_round((double)mean, 4);
    return out;
}

inline const char *SHADOW_KEYS[6] = {"analog_n", "analog_win", "analog_fade", "analog_ev", "analog_mae", "analog_dist"};

// analogs.shadow_enabled: OSA_ANALOGS_SHADOW on / 1 / yes / true
inline bool shadow_enabled() {
    std::string e = otr::lower(otr::strip(env_or("OSA_ANALOGS_SHADOW", "off")));
    return e == "on" || e == "1" || e == "yes" || e == "true";
}

// analogs.shadow_fields: the trader's analog shadow fields for an entry at the last closed bar of today's 1 minute
// frame (analog_n / _win / _fade / _ev / _mae / _dist; null values when there is no answer): the 50 nearest rows of
// the lookback_days corpus days before `day`, an even sample of at most max_rows rows. Shadow only. Never throws.
inline J shadow_fields(const P::Bars &b, const std::string &day, const std::string &ticker, otr::Opt prev_close,
                       int k = 50, int lookback_days = 20, size_t max_rows = 300000) {
    J out = J::object();
    for(const char *key : SHADOW_KEYS) out[key] = nullptr;
    try {
        if(b.size() == 0) return out;
        long long dn = day_number(day);
        const History &index = history(otr::civil_date(dn - lookback_days), otr::civil_date(dn - 1), max_rows);
        J a = analogs_for(b, b.size() - 1, day, ticker, prev_close, k, 60, "t5_s3", &index);
        if(!a.empty()) {
            out["analog_n"] = a["Analog_N"]; out["analog_win"] = a["Analog_Win"]; out["analog_fade"] = a["Analog_Fade"];
            out["analog_ev"] = a["Analog_EV"]; out["analog_mae"] = a["Analog_MAE"]; out["analog_dist"] = a["Analog_Dist"];
        }
    } catch(const std::exception &) {}
    return out;
}

}  // namespace analogs

#endif
