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
// osa_analogs: the setup analogs, "the past setups most like this one, and how they ended", from the pattern
// database's own 1 minute candles. The C++ production version of osa_public's python/osa_sip/osa_analogs.py
// (osa_sip/analogs/: vector.py, corpus.py, search.py, study.py, analogs_for); the Python stays the development
// version and the reference (automate/tests/run_osa_analogs_tests.sh, docs/automation/osa_analogs.md).
//
//   osa_analogs build --from YYYY-MM-DD [--to YYYY-MM-DD] [--every 5] [--refresh]
//                     the corpus: a vector + outcome for every 5th 1 minute bar (one .npz a day)
//   osa_analogs study --fit D --test D [--to D] [--k 50] [--pair t5_s3] [--per-day 2000] [--ext-atr 3]
//                     [--seed 7] [--min-history 5000]     the walk-forward study (report.md under var/osa_analogs)
//   osa_analogs query --ticker T --day D --at HH:MM [--k 50] [--pair t5_s3]   one bar's analogs
//   osa_analogs status                                    corpus days and size
//   osa_analogs dump FILE.npz                             every array of a corpus file as text (tests)
//   osa_analogs rng-check                                 numpy default_rng / choice draws (tests)
//
// Reads only local files ($OSA_PATTERNS_DIR, else $OSA_DATA/patterns: candles/); writes only under
// $OSA_ANALOGS_DIR, else $OSA_DATA/var/osa_analogs. No data fetch, no keys, never places or changes an order.
// Exit 0, 1 (nothing to do / no data, as the Python), 2 usage.
// ----------------------------------------------------------- //
#include <sys/stat.h>
#include <unistd.h>
#include <zlib.h>

#include <chrono>
#include <cstdio>
#include <ctime>
#include <iostream>
#include <numeric>
#include <set>

#include "analogs.h"
#include "np_random.h"

using namespace analogs;

static double now_secs() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
static std::string fmt(const char *f, double x) { char b[64]; std::snprintf(b, sizeof b, f, x); return b; }
static std::string frepr(double x) { return reg::float_repr(x); }
static long long dnum(const std::string &iso) { return otr::days_from_civil(std::stoi(iso.substr(0, 4)), std::stoi(iso.substr(5, 2)), std::stoi(iso.substr(8, 2))); }
static std::string today() { time_t t = std::time(nullptr); struct tm lt; localtime_r(&t, &lt); char b[16]; std::strftime(b, sizeof b, "%Y-%m-%d", &lt); return b; }

// float32 repr (numpy: the shortest digits that round trip as float32, Python's repr layout)
static std::string f32repr(float v) {
    if(std::isnan(v)) return "nan";
    if(std::isinf(v)) return v > 0 ? "inf" : "-inf";
    char buf[64];
    auto r = std::to_chars(buf, buf + sizeof buf, v, std::chars_format::scientific);
    std::string s(buf, r.ptr), sign;
    if(!s.empty() && s[0] == '-') { sign = "-"; s.erase(0, 1); }
    size_t e = s.find('e');
    std::string mant = s.substr(0, e), digits;
    int exp10 = std::atoi(s.c_str() + e + 1);
    for(char c : mant) if(c != '.') digits += c;
    while(digits.size() > 1 && digits.back() == '0') digits.pop_back();
    int decpt = exp10 + 1;
    std::string out;
    if(decpt <= -4 || decpt > 16) {
        out = digits.substr(0, 1);
        if(digits.size() > 1) out += "." + digits.substr(1);
        char eb[16];
        std::snprintf(eb, sizeof eb, "e%c%02d", exp10 < 0 ? '-' : '+', std::abs(exp10));
        out += eb;
    } else if(decpt <= 0) out = "0." + std::string((size_t)-decpt, '0') + digits;
    else if((size_t)decpt >= digits.size()) out = digits + std::string((size_t)decpt - digits.size(), '0') + ".0";
    else out = digits.substr(0, (size_t)decpt) + "." + digits.substr((size_t)decpt);
    return sign + out;
}

static std::string json_dumps(const J &v) { std::string o; reg::dump_value(o, v, 0, false); return o; }
static J jnum(double x) { return J(x); }                         // a float (NaN kept: json writes NaN)
static J r4(double x) { return J(otr::py_round(x, 4)); }

// ---------------------------------------------------------------- arguments
struct Args {
    std::string cmd;
    std::map<std::string, std::string> kv;
    std::set<std::string> flags;
    std::vector<std::string> pos;
};
[[noreturn]] static void usage(const std::string &why) {
    std::fprintf(stderr, "usage: osa_analogs {build,study,query,status,dump,rng-check} ...\nosa_analogs: error: %s\n", why.c_str());
    std::exit(2);
}
static std::string iso_day(const std::string &s, const char *opt) {
    std::string d = s;
    if(d.size() == 8 && std::all_of(d.begin(), d.end(), ::isdigit)) d = d.substr(0, 4) + "-" + d.substr(4, 2) + "-" + d.substr(6, 2);
    int y, m, dd;
    if(d.size() != 10 || !reg::parse_date(d, y, m, dd)) usage(std::string("argument ") + opt + ": invalid _day value: '" + s + "'");
    return d;
}

// ---------------------------------------------------------------- build (corpus.build_day)
struct BuildResult { long long rows = 0; long long tickers = -1; std::string skipped; };
static BuildResult build_day(const std::string &day, int every, bool refresh) {
    std::string path = day_path(day);
    struct stat st;
    if(stat(path.c_str(), &st) == 0 && !refresh) {
        try {
            Corpus c;
            if(read_day(path, c, day)) return {(long long)c.size(), -1, "exists"};
        } catch(const std::exception &) {}                       // a damaged file is rebuilt
    }
    time_t t = std::time(nullptr);
    struct tm lt;
    localtime_r(&t, &lt);
    char b[16];
    std::strftime(b, sizeof b, "%Y-%m-%d", &lt);
    std::string td = b;
    if(td < day || (td == day && lt.tm_hour < 20)) return {0, 0, "day not complete"};
    std::string folder = patterns_root() + "/candles/" + day;
    auto pcs = prev_closes(day);
    long long dn = dnum(day);
    Corpus all;
    long long tickers = 0;
    for(auto &n : list_names(folder)) {
        const std::string suf = "_1m.csv.gz";
        if(n.size() <= suf.size() || n.compare(n.size() - suf.size(), suf.size(), suf) != 0) continue;
        std::string ticker = n.substr(0, n.size() - suf.size());
        Corpus rows;
        try {
            Candles cd;
            if(!read_cached(day, ticker, cd) || cd.size() == 0) continue;
            auto it = pcs.find(ticker);
            otr::Opt pc = it == pcs.end() ? otr::Opt() : otr::Opt(it->second);
            rows = frame_rows(cd.b, ticker, dn, pc, every);
        } catch(const std::exception &e) {
            std::fprintf(stderr, "WARNING %s %s: %s\n", day.c_str(), ticker.c_str(), e.what());
            continue;
        }
        if(rows.size()) { all.append(rows); tickers++; }
    }
    std::error_code ec;
    fs::create_directories(fs::path(path).parent_path(), ec);
    std::string tmp = path + ".tmp.npz";
    osa_npz::save_compressed(tmp, to_arrays(all));
    if(std::rename(tmp.c_str(), path.c_str()) != 0) throw std::runtime_error("cannot rename " + tmp);
    return {(long long)all.size(), tickers, ""};
}

static int cmd_build(const Args &a) {
    if(!a.kv.count("from")) usage("the following arguments are required: --from");
    std::string from = iso_day(a.kv.at("from"), "--from"), to = a.kv.count("to") ? iso_day(a.kv.at("to"), "--to") : today();
    int every = a.kv.count("every") ? std::stoi(a.kv.at("every")) : EVERY;
    auto days = candle_days(from, to);
    if(days.empty()) { std::printf("no candle days from %s to %s in the pattern database\n", from.c_str(), to.c_str()); return 1; }
    long long total = 0;
    for(auto &d : days) {
        double t0 = now_secs();
        BuildResult r = build_day(d, every, a.flags.count("refresh") > 0);
        total += r.rows;
        std::string line = d + ": " + std::to_string(r.rows) + " rows";
        if(r.tickers >= 0) line += ", " + std::to_string(r.tickers) + " tickers";
        if(!r.skipped.empty()) line += " (" + r.skipped + ")";
        line += ", " + fmt("%.1f", now_secs() - t0) + " s";
        std::printf("%s\n", line.c_str());
        std::fflush(stdout);
    }
    std::printf("corpus: %lld rows in %zu days\n", total, days.size());
    return 0;
}

// ---------------------------------------------------------------- status
static int cmd_status(const Args &) {
    auto days = corpus_days("0000-00-00", "9999-99-99");
    double size = 0;
    for(auto &d : days) { struct stat st; if(stat(day_path(d).c_str(), &st) == 0) size += (double)st.st_size; }
    std::string line = root() + ": " + std::to_string(days.size()) + " corpus days, " + fmt("%.1f", size / 1e6) + " MB";
    if(!days.empty()) line += ", " + days.front() + " .. " + days.back();
    std::printf("%s\n", line.c_str());
    return 0;
}

// ---------------------------------------------------------------- query (analogs_for)
static int cmd_query(const Args &a) {
    for(const char *k : {"ticker", "day", "at"}) if(!a.kv.count(k)) usage(std::string("the following arguments are required: --") + k);
    std::string ticker_arg = a.kv.at("ticker"), day = iso_day(a.kv.at("day"), "--day"), at = a.kv.at("at");
    int k = a.kv.count("k") ? std::stoi(a.kv.at("k")) : 50;
    std::string pair = a.kv.count("pair") ? a.kv.at("pair") : "t5_s3";
    if(pair_index(pair) < 0) { std::fprintf(stderr, "KeyError: '%s'\n", pair.c_str()); return 1; }
    std::string ticker = reg::upper(ticker_arg);
    Candles cd;
    if(!read_cached(day, ticker, cd) || cd.size() == 0) { std::printf("no cached 1 minute candles for %s on %s\n", ticker_arg.c_str(), day.c_str()); return 1; }
    size_t colon = at.find(':');
    if(colon == std::string::npos) { std::fprintf(stderr, "ValueError: bad --at %s\n", at.c_str()); return 1; }
    int hh = std::stoi(at.substr(0, colon)), mm = std::stoi(at.substr(colon + 1));
    long long dn = dnum(day);
    long long sel = -1;
    for(size_t j = 0; j < cd.size(); j++) {
        int m = cd.b.minute(j);
        if(cd.b.day(j) == dn && std::make_pair(m / 60, m % 60) <= std::make_pair(hh, mm)) sel = (long long)j;
    }
    if(sel < 0) { std::printf("no bar at or before %s\n", at.c_str()); return 1; }
    auto pcs = prev_closes(day);
    auto it = pcs.find(ticker);
    otr::Opt pc = it == pcs.end() ? otr::Opt() : otr::Opt(it->second);
    J out = J::object();
    out["ticker"] = ticker;
    out["bar"] = cd.stamp[(size_t)sel];
    FrameVectors fv(cd.b, pc);
    std::vector<float> v;
    if(fv.at((size_t)sel, v)) {
        int ph = fv.phase((size_t)sel);
        std::string first = otr::civil_date(dn - 60), last = otr::civil_date(dn - 1);
        Corpus hist = load_days(corpus_days(first, last));
        if(hist.size()) {
            Index index(hist, hist.X);
            std::vector<long long> idx;
            std::vector<float> dist;
            index.query(v.data(), k, ph, day, ticker, idx, dist);
            Summary s = summarize(hist, idx, pair);
            if(s.n) {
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
            }
        }
    }
    std::printf("%s\n", json_dumps(out).c_str());
    return 0;
}

// ---------------------------------------------------------------- study (study.py)
// pandas Series.rank(method='average') of finite values (1 based)
static Col rank_average(const Col &x) {
    size_t n = x.size();
    std::vector<size_t> o(n);
    std::iota(o.begin(), o.end(), 0);
    std::stable_sort(o.begin(), o.end(), [&](size_t a, size_t b) { return x[a] < x[b]; });
    Col r(n);
    for(size_t i = 0; i < n;) {
        size_t j = i;
        while(j + 1 < n && x[o[j + 1]] == x[o[i]]) j++;
        double avg = (double)(i + 1 + j + 1) / 2.0;
        for(size_t q = i; q <= j; q++) r[o[q]] = avg;
        i = j + 1;
    }
    return r;
}
static Col rank_first(const Col &x) {
    size_t n = x.size();
    std::vector<size_t> o(n);
    std::iota(o.begin(), o.end(), 0);
    std::stable_sort(o.begin(), o.end(), [&](size_t a, size_t b) { return x[a] < x[b]; });
    Col r(n);
    for(size_t i = 0; i < n; i++) r[o[i]] = (double)(i + 1);
    return r;
}
// study._rank_auc
static double rank_auc(const Col &score, const std::vector<char> &positive) {
    Col s;
    std::vector<char> p;
    for(size_t i = 0; i < score.size(); i++) if(std::isfinite(score[i])) { s.push_back(score[i]); p.push_back(positive[i]); }
    long long npos = 0, nneg = 0;
    for(char c : p) (c ? npos : nneg)++;
    if(!npos || !nneg) return NaN;
    Col r = rank_average(s), rp;
    for(size_t i = 0; i < r.size(); i++) if(p[i]) rp.push_back(r[i]);
    return (otr::np_sum(rp) - (double)npos * (double)(npos + 1) / 2) / ((double)npos * (double)nneg);
}
// np.corrcoef(a, b)[0, 1] (the products summed in long double; numpy's BLAS order differs past the 1e-15s)
static double corrcoef(const Col &a, const Col &b) {
    size_t n = a.size();
    double ma = otr::np_sum(a) / (double)n, mb = otr::np_sum(b) / (double)n;
    long double saa = 0, sbb = 0, sab = 0;
    for(size_t i = 0; i < n; i++) { long double x = a[i] - ma, y = b[i] - mb; saa += x * x; sbb += y * y; sab += x * y; }
    double caa = (double)saa / (double)(n - 1), cbb = (double)sbb / (double)(n - 1), cab = (double)sab / (double)(n - 1);
    double c = cab / std::sqrt(caa) / std::sqrt(cbb);
    if(std::isnan(c)) return c;
    return std::max(-1.0, std::min(1.0, c));
}
static double spearman(const Col &a, const Col &b) {
    Col x, y;
    for(size_t i = 0; i < a.size(); i++) if(std::isfinite(a[i]) && std::isfinite(b[i])) { x.push_back(a[i]); y.push_back(b[i]); }
    if(x.size() < 10) return NaN;
    return corrcoef(rank_average(x), rank_average(y));
}
// pd.qcut(ranks 1..n (rank first), 5, labels=False)
static std::vector<int> qcut5(const Col &ranks) {
    size_t n = ranks.size();
    Col sorted(ranks);
    std::sort(sorted.begin(), sorted.end());
    double edges[6];
    for(int k = 0; k <= 5; k++) {
        double q = k == 5 ? 1.0 : (double)k * 0.2;                  // np.linspace(0, 1, 6)
        q = q * 100 / 100;                                           // Series.quantile -> np.percentile(q * 100)
        double vi = q * (double)(n - 1);
        double prev = std::floor(vi);
        size_t pi = (size_t)prev, ni = std::min(pi + 1, n - 1);
        double gamma = vi - prev, lo = sorted[pi], hi = sorted[ni], diff = hi - lo;
        edges[k] = gamma >= 0.5 ? hi - diff * (1 - gamma) : lo + diff * gamma;
    }
    std::vector<int> out(n);
    for(size_t i = 0; i < n; i++) {
        double x = ranks[i];
        int id = (int)(std::lower_bound(edges, edges + 6, x) - edges);   // searchsorted side='left' (right=True bins)
        if(x == edges[0]) id = 1;                                    // include_lowest
        out[i] = id - 1;
    }
    return out;
}
static double kahan_mean(const Col &v) {
    double s = 0, comp = 0;
    long long n = 0;
    for(double x : v) {
        if(std::isnan(x)) continue;
        n++;
        double y = x - comp, t = s + y;
        comp = t - s - y;
        if(comp != comp) comp = 0;
        s = t;
    }
    return n ? s / (double)n : NaN;
}
static double mean_of(const Col &v) { return v.empty() ? NaN : otr::np_sum(v) / (double)v.size(); }
static double nanmedian(const Col &v) {
    Col f;
    for(double x : v) if(!std::isnan(x)) f.push_back(x);
    if(f.empty()) return NaN;
    std::sort(f.begin(), f.end());
    size_t m = f.size();
    return m % 2 ? f[m / 2] : (f[m / 2 - 1] + f[m / 2]) / 2.0;
}

struct Pred {                           // one query's row of predictions.csv.gz
    std::string day, ticker, phase;
    int minute;
    float vwap_atr, lod_atr, day_chg;
    double ev;
    int label;
    bool faded;
    std::map<std::string, Summary> v;
};

static const char *VARIANTS[3] = {"full", "context", "random"};

static J pooled(const std::vector<std::pair<std::string, J>> &by_phase) {
    if(by_phase.empty()) return J{{"queries", 0}};
    long long tot = 0;
    for(auto &kv : by_phase) tot += kv.second.at("queries").get<long long>();
    auto avg = [&](auto get) -> J {
        std::vector<double> prods;
        long long n = 0;
        for(auto &kv : by_phase) {
            const J *v = get(kv.second);
            if(!v || !v->is_number()) continue;
            double x = v->get<double>();
            if(!std::isfinite(x)) continue;
            long long w = kv.second.at("queries").get<long long>();
            prods.push_back(x * (double)w);
            n += w;
        }
        return n ? J(otr::py_round(reg::py_sum(prods) / (double)n, 4)) : J();
    };
    J out = J::object();
    out["queries"] = tot;
    out["pooled"] = "query-weighted mean of the phases";
    for(const char *k : {"base_ev", "base_win", "base_fade"})
        out[k] = avg([&](const J &r) -> const J * { return r.contains(k) ? &r.at(k) : nullptr; });
    for(const char *v : VARIANTS) {
        std::set<std::string> keys;
        for(auto &kv : by_phase) if(kv.second.contains(v)) for(auto it = kv.second.at(v).begin(); it != kv.second.at(v).end(); ++it) keys.insert(it.key());
        J o = J::object();
        for(auto &k : keys) {
            if(k == "ext_queries") continue;
            o[k] = avg([&](const J &r) -> const J * { return r.contains(v) && r.at(v).contains(k) ? &r.at(v).at(k) : nullptr; });
        }
        out[v] = o;
    }
    return out;
}

static std::string pystr(const J &v) {               // f"{value}" of a summary value
    if(v.is_null()) return "None";
    if(v.is_number_float()) return frepr(v.get<double>());
    if(v.is_number()) return std::to_string(v.get<long long>());
    if(v.is_string()) return v.get<std::string>();
    return v.dump();
}
static std::string get_s(const J &r, const char *k, const char *dflt = nullptr) {
    if(r.contains(k)) return pystr(r.at(k));
    return dflt ? dflt : "None";
}

struct QRow { std::string phase, variant; int quintile; long long n; double pred_ev, ev, win, faded; };

static std::string report(const J &summary, const std::vector<QRow> &quint) {
    std::string L;
    auto line = [&](const std::string &s) { L += s + "\n"; };
    std::string tds;
    for(auto &d : summary.at("test_days")) tds += (tds.empty() ? "" : ", ") + d.get<std::string>();
    line("# Setup analogs study " + summary.at("made").get<std::string>());
    line("");
    line("Fit history from " + summary.at("fit_from").get<std::string>() + ", test days " + tds + "; " + pystr(summary.at("queries")) +
         " queries against " + pystr(summary.at("history_rows")) + " corpus rows (earlier days only), k = " + pystr(summary.at("k")) +
         ", pair " + summary.at("pair").get<std::string>() + ", vector v" + pystr(summary.at("vector_version")) + ".");
    line("");
    line("Read it this way: auc 0.5 = no better than a coin, spearman 0 = no ordering; \"random\" is the control and should show neither. "
         "\"context\" is what plain features give; the gap from \"context\" to \"full\" is what the chart shape adds.");
    line("");
    const J &results = summary.at("results");
    for(auto it = results.begin(); it != results.end(); ++it) {
        const J &res = it.value();
        line("## " + it.key() + " (" + pystr(res.at("queries")) + " queries; base ev " + get_s(res, "base_ev") + "%, win " + get_s(res, "base_win") +
             ", fade " + get_s(res, "base_fade") + ")");
        line("");
        line("| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |");
        line("|---|---|---|---|---|---|---|---|");
        for(const char *v : VARIANTS) {
            if(!res.contains(v) || res.at(v).empty()) continue;
            const J &r = res.at(v);
            line(std::string("| ") + v + " | " + get_s(r, "spearman_ev") + " | " + get_s(r, "auc_win") + " | " + get_s(r, "auc_fade") + " | " +
                 get_s(r, "top_minus_bottom_ev", "") + " | " + get_s(r, "top_ev", "") + " | " + get_s(r, "ext_auc_fade", "") + " | " +
                 get_s(r, "ext_fade_when_pred_high", "") + " / " + get_s(r, "ext_fade_when_pred_low", "") + " |");
        }
        line("");
    }
    if(!quint.empty()) {
        line("## Quintiles (full vector, regular session)");
        line("");
        line("| quintile | n | predicted ev | realized ev | win | faded |");
        line("|---|---|---|---|---|---|");
        for(auto &q : quint)
            if(q.phase == "regular" && q.variant == "full")
                line("| " + std::to_string(q.quintile) + " | " + std::to_string(q.n) + " | " + frepr(q.pred_ev) + " | " + frepr(q.ev) + " | " +
                     frepr(q.win) + " | " + frepr(q.faded) + " |");
        line("");
    }
    return L;
}

static std::string csv_f(double x) { return std::isnan(x) ? "" : frepr(x); }
static std::string csv_f32(float x) { return std::isnan(x) ? "" : f32repr(x); }

static int cmd_study(const Args &a) {
    for(const char *k : {"fit", "test"}) if(!a.kv.count(k)) usage(std::string("the following arguments are required: --") + k);
    std::string fit = iso_day(a.kv.at("fit"), "--fit"), test = iso_day(a.kv.at("test"), "--test");
    std::string to = a.kv.count("to") ? iso_day(a.kv.at("to"), "--to") : today();
    int k = a.kv.count("k") ? std::stoi(a.kv.at("k")) : 50;
    std::string pair = a.kv.count("pair") ? a.kv.at("pair") : "t5_s3";
    long long per_day = a.kv.count("per-day") ? std::stoll(a.kv.at("per-day")) : 2000;
    double ext_atr = a.kv.count("ext-atr") ? std::stod(a.kv.at("ext-atr")) : 3.0;
    uint64_t seed = a.kv.count("seed") ? std::stoull(a.kv.at("seed")) : 7;
    long long min_history = a.kv.count("min-history") ? std::stoll(a.kv.at("min-history")) : 5000;
    if(pair_index(pair) < 0) { std::fprintf(stderr, "KeyError: '%s'\n", pair.c_str()); return 1; }

    auto days = corpus_days(fit, to);
    std::vector<std::string> test_days;
    for(auto &d : days) if(d >= test) test_days.push_back(d);
    if(test_days.empty()) { std::fprintf(stderr, "no corpus days from %s to %s (run build first)\n", test.c_str(), to.c_str()); return 1; }
    Corpus data = load_days(days);
    if(!data.size()) { std::fprintf(stderr, "the corpus is empty\n"); return 1; }
    size_t N = data.size();
    osa_np::PCG64 rng(seed);
    std::vector<size_t> q;
    for(auto &d : test_days) {
        std::vector<size_t> rows;
        long long earlier = 0;
        for(size_t r = 0; r < N; r++) { if(data.day[r] == d) rows.push_back(r); if(data.day[r] < d) earlier++; }
        if((long long)rows.size() > per_day) {
            auto pick = rng.choice((int64_t)rows.size(), per_day);
            std::vector<size_t> s;
            for(auto p : pick) s.push_back(rows[(size_t)p]);
            std::sort(s.begin(), s.end());
            rows = s;
        }
        if(earlier >= min_history) q.insert(q.end(), rows.begin(), rows.end());
    }
    if(q.empty()) { std::fprintf(stderr, "no test day has %lld earlier corpus rows\n", min_history); return 1; }
    int fp = pair_index("t3_s3"), pp = pair_index(pair);
    std::vector<Pred> preds(q.size());
    for(size_t j = 0; j < q.size(); j++) {
        size_t r = q[j];
        Pred &p = preds[j];
        p.day = data.day[r]; p.ticker = data.ticker[r]; p.minute = data.minute[r];
        int ph = data.phase[r];
        p.phase = ph >= 0 && ph < 3 ? PHASES[ph] : "?";
        p.vwap_atr = data.ext[r * 3]; p.lod_atr = data.ext[r * 3 + 1]; p.day_chg = data.ext[r * 3 + 2];
        p.ev = pair_ev(data, r, pair);
        p.label = data.labels[r * 9 + pp];
        p.faded = data.labels[r * 9 + fp] < 0;
    }
    J timings = J::object();
    for(const char *variant : VARIANTS) {
        double t0 = now_secs();
        std::string var = variant;
        std::vector<std::vector<long long>> idx(q.size(), std::vector<long long>((size_t)k, -1));
        if(var == "random") {
            std::map<std::pair<std::string, int>, std::vector<size_t>> groups;          // sorted keys, members in order
            for(size_t j = 0; j < q.size(); j++) groups[{data.day[q[j]], data.phase[q[j]]}].push_back(j);
            for(auto &g : groups) {
                std::vector<size_t> pool;
                for(size_t r = 0; r < N; r++) if(data.day[r] < g.first.first && data.phase[r] == g.first.second) pool.push_back(r);
                if(pool.empty()) continue;
                int64_t m = std::min<int64_t>(k, (int64_t)pool.size());
                for(size_t j : g.second) {
                    auto pick = rng.choice((int64_t)pool.size(), m);
                    for(int64_t c = 0; c < m; c++) idx[j][(size_t)c] = (long long)pool[(size_t)pick[(size_t)c]];
                }
            }
        } else {
            std::vector<float> X(data.X);
            if(var == "context")
                for(size_t r = 0; r < N; r++) for(int c = 0; c < WIDTH; c++) if(c < B_CONTEXT) X[r * WIDTH + c] = X[r * WIDTH + c] * 0.0f;
            Index index(data, X);
            std::vector<float> dist;
            for(size_t j = 0; j < q.size(); j++) {
                size_t r = q[j];
                index.query(&X[r * WIDTH], k, data.phase[r], data.day[r], data.ticker[r], idx[j], dist);
            }
        }
        for(size_t j = 0; j < q.size(); j++) preds[j].v[var] = summarize(data, idx[j], pair);
        double secs = now_secs() - t0;
        timings[var] = otr::py_round(secs, 2);
        std::fprintf(stderr, "analogs study: %s done in %.1f s (%zu queries)\n", variant, otr::py_round(secs, 2), q.size());
    }

    char made[32];
    { time_t t = std::time(nullptr); struct tm lt; localtime_r(&t, &lt); std::strftime(made, sizeof made, "%Y-%m-%dT%H:%M:%S", &lt); }
    std::set<std::string> tds;
    for(auto &p : preds) tds.insert(p.day);
    J summary = J::object();
    summary["made"] = made;
    summary["fit_from"] = fit; summary["test_from"] = test; summary["to"] = to;
    summary["test_days"] = J::array();
    for(auto &d : tds) summary["test_days"].push_back(d);
    summary["k"] = k; summary["pair"] = pair;
    summary["queries"] = (long long)q.size(); summary["history_rows"] = (long long)N;
    summary["vector_version"] = VERSION;
    summary["vector_spec"] = J{{"version", VERSION}, {"window", WINDOW}, {"blocks", J{{"shape", 1.0}, {"volume", 0.6}, {"path", 1.0}, {"context", 1.2}}}};
    summary["seconds"] = timings;
    summary["ext_atr"] = ext_atr;
    std::vector<std::pair<std::string, J>> by_phase;
    std::vector<QRow> qrows;
    for(const char *phase : PHASES) {
        std::vector<size_t> part;
        for(size_t j = 0; j < preds.size(); j++) if(preds[j].phase == phase) part.push_back(j);
        if(part.size() < 50) continue;
        Col ev, isw, isf;
        for(size_t j : part) { ev.push_back(preds[j].ev); isw.push_back(preds[j].label > 0); isf.push_back(preds[j].faded); }
        J res = J::object();
        res["queries"] = (long long)part.size();
        res["base_ev"] = otr::py_round(mean_of(ev), 4);
        res["base_win"] = otr::py_round(mean_of(isw), 4);
        res["base_fade"] = otr::py_round(mean_of(isf), 4);
        for(const char *variant : VARIANTS) {
            Col pe, pw, pf;
            for(size_t j : part) { auto &s = preds[j].v[variant]; pe.push_back(s.ev); pw.push_back(s.win); pf.push_back(s.fade); }
            J r = J::object();
            r["spearman_ev"] = jnum(otr::py_round(spearman(pe, ev), 4));
            Col pwd;
            std::vector<char> posd, fadedv;
            for(size_t i = 0; i < part.size(); i++) if(preds[part[i]].label != 0) { pwd.push_back(pw[i]); posd.push_back(preds[part[i]].label > 0); }
            for(size_t i = 0; i < part.size(); i++) fadedv.push_back(preds[part[i]].faded);
            r["auc_win"] = jnum(otr::py_round(rank_auc(pwd, posd), 4));
            r["auc_fade"] = jnum(otr::py_round(rank_auc(pf, fadedv), 4));
            std::vector<size_t> ok;
            for(size_t i = 0; i < part.size(); i++) if(std::isfinite(pe[i])) ok.push_back(i);
            if(ok.size() >= 50) {
                Col pok;
                for(size_t i : ok) pok.push_back(pe[i]);
                std::vector<int> bins = qcut5(rank_first(pok));
                Col gev[5], gfaded[5], gpred[5];
                long long gn[5] = {0}, gwin[5] = {0};
                for(size_t c = 0; c < ok.size(); c++) {
                    int b = bins[c];
                    size_t i = ok[c];
                    gn[b]++; gev[b].push_back(ev[i]); gfaded[b].push_back(isf[i]); gpred[b].push_back(pe[i]);
                    gwin[b] += preds[part[i]].label > 0;
                }
                double first_ev = NaN, last_ev = NaN;
                bool have = false;
                for(int b = 0; b < 5; b++) {
                    if(!gn[b]) continue;
                    double gev_m = kahan_mean(gev[b]);
                    qrows.push_back({phase, variant, b + 1, gn[b], otr::py_round(kahan_mean(gpred[b]), 4), otr::py_round(gev_m, 4),
                                     otr::py_round((double)gwin[b] / (double)gn[b], 4), otr::py_round(kahan_mean(gfaded[b]), 4)});
                    if(!have) { first_ev = gev_m; have = true; }
                    last_ev = gev_m;
                }
                r["top_minus_bottom_ev"] = otr::py_round(last_ev - first_ev, 4);
                r["top_ev"] = otr::py_round(last_ev, 4);
            }
            Col epf, ef;
            for(size_t i = 0; i < part.size(); i++) if((double)preds[part[i]].vwap_atr >= ext_atr) { epf.push_back(pf[i]); ef.push_back(isf[i]); }
            if(epf.size() >= 50) {
                std::vector<char> efc(ef.begin(), ef.end());
                r["ext_queries"] = (long long)epf.size();
                r["ext_base_fade"] = otr::py_round(mean_of(ef), 4);
                r["ext_auc_fade"] = jnum(otr::py_round(rank_auc(epf, efc), 4));
                double med = nanmedian(epf);
                Col hi, lo;
                for(size_t i = 0; i < epf.size(); i++) (epf[i] >= med ? hi : lo).push_back(ef[i]);
                r["ext_fade_when_pred_high"] = hi.empty() ? J() : J(otr::py_round(mean_of(hi), 4));
                r["ext_fade_when_pred_low"] = lo.empty() ? J() : J(otr::py_round(mean_of(lo), 4));
            }
            res[variant] = r;
        }
        by_phase.push_back({phase, res});
    }
    J results = J::object();
    results["all"] = pooled(by_phase);
    for(auto &kv : by_phase) results[kv.first] = kv.second;
    summary["results"] = results;

    std::string out = a.kv.count("out") ? a.kv.at("out") : root() + "/study_" + [] {
        time_t t = std::time(nullptr); struct tm lt; localtime_r(&t, &lt); char b[32]; std::strftime(b, sizeof b, "%Y%m%d_%H%M%S", &lt); return std::string(b);
    }();
    std::error_code ec;
    fs::create_directories(out, ec);
    auto write = [](const std::string &p, const std::string &text) {
        FILE *f = std::fopen(p.c_str(), "wb");
        if(!f) throw std::runtime_error("cannot write " + p);
        std::fwrite(text.data(), 1, text.size(), f);
        std::fclose(f);
    };
    write(out + "/summary.json", json_dumps(summary) + "\n");
    std::string qcsv;
    if(qrows.empty()) qcsv = "\"\"\n";
    else {
        qcsv = "phase,variant,quintile,n,pred_ev,ev,win,faded\n";
        for(auto &r : qrows)
            qcsv += r.phase + "," + r.variant + "," + std::to_string(r.quintile) + "," + std::to_string(r.n) + "," + csv_f(r.pred_ev) + "," + csv_f(r.ev) + "," +
                    csv_f(r.win) + "," + csv_f(r.faded) + "\n";
    }
    write(out + "/quintiles.csv", qcsv);
    std::string pc = "day,ticker,minute,phase,vwap_atr,lod_atr,day_chg,ev,label,faded";
    for(const char *v : VARIANTS) for(const char *kk : {"n", "win", "loss", "fade", "ev", "ret_15", "mae"}) pc += std::string(",") + v + "_" + kk;
    pc += "\n";
    for(auto &p : preds) {
        pc += p.day + "," + p.ticker + "," + std::to_string(p.minute) + "," + p.phase + "," + csv_f32(p.vwap_atr) + "," + csv_f32(p.lod_atr) + "," +
              csv_f32(p.day_chg) + "," + csv_f(p.ev) + "," + std::to_string(p.label) + "," + (p.faded ? "True" : "False");
        for(const char *v : VARIANTS) {
            auto &s = p.v[v];
            pc += "," + std::to_string(s.n) + "," + csv_f(s.win) + "," + csv_f(s.loss) + "," + csv_f(s.fade) + "," + csv_f(s.ev) + "," + csv_f(s.ret_15) + "," + csv_f(s.mae);
        }
        pc += "\n";
    }
    gzFile g = gzopen((out + "/predictions.csv.gz").c_str(), "wb");
    if(!g) throw std::runtime_error("cannot write predictions.csv.gz");
    gzwrite(g, pc.data(), (unsigned)pc.size());
    gzclose(g);
    std::string rep = report(summary, qrows);
    write(out + "/report.md", rep);
    std::printf("%s\nwritten to %s\n", rep.c_str(), out.c_str());
    return 0;
}

// ---------------------------------------------------------------- dump / rng-check (tests)
static int cmd_dump(const Args &a) {
    if(a.pos.empty()) usage("dump FILE.npz");
    auto z = osa_npz::load(a.pos[0]);
    for(auto &kv : z) {
        const auto &arr = kv.second;
        std::string shape;
        for(size_t s : arr.shape) shape += (shape.empty() ? "" : ",") + std::to_string(s);
        std::printf("%s %s (%s)\n", kv.first.c_str(), arr.descr.c_str(), shape.c_str());
        size_t cols = arr.shape.size() == 2 ? arr.shape[1] : 1, n = arr.count();
        for(size_t i = 0; i < n; i++) {
            std::string v;
            if(arr.descr == "<f4") v = f32repr(arr.as<float>()[i]);
            else if(arr.descr == "<f8") v = frepr(arr.as<double>()[i]);
            else if(arr.descr == "<i4") v = std::to_string(arr.as<int32_t>()[i]);
            else if(arr.descr == "<i8") v = std::to_string(arr.as<int64_t>()[i]);
            else if(arr.descr == "<i2") v = std::to_string(arr.as<int16_t>()[i]);
            else if(arr.descr == "|i1") v = std::to_string((int)arr.as<signed char>()[i]);
            else if(arr.descr.compare(0, 2, "<U") == 0) v = arr.str(i);
            else v = "?";
            std::printf("%s%s", v.c_str(), (i + 1) % cols == 0 ? "\n" : " ");
        }
    }
    return 0;
}
static int cmd_rng_check(const Args &) {
    osa_np::PCG64 g(7);
    for(int i = 0; i < 3; i++) std::printf("%llu\n", (unsigned long long)g.next64());
    const int cases[][2] = {{1000, 600}, {20000, 2000}, {50000, 50}, {30, 30}, {5, 3}, {12000, 11999}};
    for(auto &c : cases) {
        auto v = g.choice(c[0], c[1]);
        long long s = 0;
        for(auto x : v) s += x;
        std::printf("%d %d:", c[0], c[1]);
        for(size_t i = 0; i < 6 && i < v.size(); i++) std::printf(" %lld", (long long)v[i]);
        std::printf(" sum %lld\n", s);
    }
    osa_np::PCG64 g11(11);
    auto v = g11.choice(300000, 1000);
    long long s = 0;
    for(auto x : v) s += x;
    std::printf("seed 11 300000 1000: %lld %lld sum %lld\n", (long long)v[0], (long long)v[999], s);
    return 0;
}

int main(int argc, char **argv) {
    if(!std::getenv("TZ")) setenv("TZ", "America/New_York", 1);
    tzset();
    if(argc < 2) usage("the following arguments are required: cmd");
    Args a;
    a.cmd = argv[1];
    if(a.cmd == "-h" || a.cmd == "--help") {
        std::printf("osa_analogs {build,study,query,status,dump,rng-check}: the setup analogs (docs/automation/osa_analogs.md)\n");
        return 0;
    }
    static const std::set<std::string> FLAGS = {"refresh"};
    static const std::map<std::string, std::set<std::string>> OPTS = {
        {"build", {"from", "to", "every", "refresh"}},
        {"study", {"fit", "test", "to", "k", "pair", "per-day", "ext-atr", "seed", "min-history", "out"}},
        {"query", {"ticker", "day", "at", "k", "pair"}},
        {"status", {}}, {"dump", {}}, {"rng-check", {}}};
    auto oit = OPTS.find(a.cmd);
    if(oit == OPTS.end()) usage("argument cmd: invalid choice: '" + a.cmd + "'");
    for(int i = 2; i < argc; i++) {
        std::string s = argv[i];
        if(s.size() > 2 && s.compare(0, 2, "--") == 0) {
            std::string k = s.substr(2), v;
            size_t eq = k.find('=');
            bool has_v = eq != std::string::npos;
            if(has_v) { v = k.substr(eq + 1); k = k.substr(0, eq); }
            if(!oit->second.count(k)) usage("unrecognized arguments: " + s);
            if(FLAGS.count(k)) { a.flags.insert(k); continue; }
            if(!has_v) {
                if(i + 1 >= argc) usage("argument --" + k + ": expected one argument");
                v = argv[++i];
            }
            a.kv[k] = v;
        } else if(a.cmd == "dump") a.pos.push_back(s);
        else usage("unrecognized arguments: " + s);
    }
    try {
        if(a.cmd == "build") return cmd_build(a);
        if(a.cmd == "study") return cmd_study(a);
        if(a.cmd == "query") return cmd_query(a);
        if(a.cmd == "status") return cmd_status(a);
        if(a.cmd == "dump") return cmd_dump(a);
        return cmd_rng_check(a);
    } catch(const std::exception &e) {
        std::fprintf(stderr, "ERROR %s\n", e.what());
        return 1;
    }
}
