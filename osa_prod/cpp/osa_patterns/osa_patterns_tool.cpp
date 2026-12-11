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
// osa_patterns_tool: the pattern database's operator commands, the C++ production version of osa_public's
// `osa_patterns.py catalog | show | signal` (python/osa_sip/osa_patterns.py, osa_sip/patterns/store.py, signal.py;
// the Python stays the development version and the reference). Nothing here places or changes an order.
//
//   osa_patterns_tool catalog                       write the definitions (kind 20) into patterns/catalog.jsonl
//                                                   (keys written once), print them
//   osa_patterns_tool show --day YYYY-MM-DD [--ticker T] [--pattern P] [--tf 1m] [--limit 50] [--json]
//                                                   the day's detections (patterns/detections/<day>.jsonl)
//   osa_patterns_tool signal --ticker T --day YYYY-MM-DD [--at HH:MM] [--tf 1m|5m] [--bars N]
//                                                   the trader interface on our cached 1 minute candles
//                                                   (patterns/candles/<day>/<T>_1m.csv.gz): pattern_signal,
//                                                   candle_checks and pattern_checks as JSON
//
// Data: $OSA_PATTERNS_DIR, else $OSA_DATA/patterns. PROD difference: signal reads only the cached candles (the
// nightly collect writes them; the Python fetched Alpaca bars for a day not cached yet); none: "no candles", exit 1.
// Tests: automate/tests/run_osa_patterns_tool_tests.sh (recorded DEV outputs). Exit 0, 1 (no candles), 2 usage.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#include <zlib.h>

#include <cstdio>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "carry.h"
#include "entry_discipline.h"
#include "pattern_defs.h"
#include "patterns.h"
#include "pyjson.h"

using namespace otr;
namespace fs = std::filesystem;

static int usage(const std::string &why) {
    std::fprintf(stderr, "usage: osa_patterns_tool catalog | show --day D [--ticker T] [--pattern P] [--tf TF] [--limit N] [--json] |\n"
                         "       signal --ticker T --day D [--at HH:MM] [--tf 1m|5m] [--bars N]\n"
                         "osa_patterns_tool: error: %s\n", why.c_str());
    return 2;
}

static std::string pad(const std::string &s, size_t n, bool right = false) {
    if(s.size() >= n) return s;
    return right ? std::string(n - s.size(), ' ') + s : s + std::string(n - s.size(), ' ');
}
static std::string sign_d(long long d) { return (d >= 0 ? "+" : "") + std::to_string(d); }

// store.append_unique: the records whose key is not in the file yet, under an flock, whole lines
static int append_unique(const std::string &path, const std::vector<std::pair<std::string, std::string>> &recs) {
    if(recs.empty()) return 0;
    std::error_code ec;
    fs::create_directories(fs::path(path).parent_path(), ec);
    int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_APPEND, 0644);
    if(fd < 0) throw std::runtime_error("cannot open " + path);
    flock(fd, LOCK_EX);
    std::string text;
    char buf[65536];
    ssize_t n;
    lseek(fd, 0, SEEK_SET);
    while((n = ::read(fd, buf, sizeof buf)) > 0) text.append(buf, (size_t)n);
    std::set<std::string> have;
    bool tail_ok = true;
    std::istringstream is(text);
    std::string line;
    size_t pos = 0;
    while(pos < text.size()) {
        size_t e = text.find('\n', pos);
        tail_ok = e != std::string::npos;
        line = text.substr(pos, tail_ok ? e - pos : std::string::npos);
        pos = tail_ok ? e + 1 : text.size();
        try {
            J d = pyjson::loads(line);
            if(d.is_object() && d.contains("key") && d["key"].is_string()) have.insert(d["key"].get<std::string>());
        } catch(const std::exception &) {}
    }
    std::string out;
    int added = 0;
    for(auto &r : recs) {
        if(have.count(r.first)) continue;
        have.insert(r.first);
        out += r.second + "\n";
        added++;
    }
    if(added) {
        if(!tail_ok) out = "\n" + out;
        ssize_t w = ::write(fd, out.data(), out.size());
        (void)w;
        fsync(fd);
    }
    flock(fd, LOCK_UN);
    ::close(fd);
    return added;
}

static int cmd_catalog() {
    // the detectors' catalog (patterns_catalog.h) and the definitions must agree
    const auto &pats = patterns::PATTERNS();
    size_t nd = sizeof(osapat::DEFS) / sizeof(osapat::DEFS[0]);
    if(pats.size() != nd) { std::fprintf(stderr, "ERROR: %zu definitions, %zu detector patterns\n", nd, pats.size()); return 1; }
    for(size_t i = 0; i < nd; i++) {
        const auto &d = osapat::DEFS[i];
        if(pats[i].name != d.name || pats[i].family != d.family || pats[i].direction != d.direction || pats[i].bars != d.bars) {
            std::fprintf(stderr, "ERROR: pattern %zu: definition %s differs from the detectors' %s\n", i, d.name, pats[i].name.c_str());
            return 1;
        }
    }
    std::vector<std::pair<std::string, std::string>> recs;
    for(size_t i = 0; i < nd; i++) {
        const auto &d = osapat::DEFS[i];
        J r = J::object();          // sort_keys=True, separators=(',', ':')
        r["bars"] = d.bars;
        r["catalog_version"] = osapat::CATALOG_VERSION;
        r["description"] = d.description;
        r["direction"] = d.direction;
        r["family"] = d.family;
        r["key"] = std::string("pattern:") + d.name;
        r["name"] = d.name;
        r["source"] = d.source;
        r["type"] = "pattern";
        recs.push_back({std::string("pattern:") + d.name, dumps_tight(r)});
    }
    std::string path = (fs::path(patterns::patterns_root()) / "catalog.jsonl").string();
    int n = append_unique(path, recs);
    for(size_t i = 0; i < nd; i++) {
        const auto &d = osapat::DEFS[i];
        std::printf("%s %s %s %s  %s\n", pad(d.name, 28).c_str(), pad(d.family, 7).c_str(), sign_d(d.direction).c_str(),
                    pad(std::to_string(d.bars), 3, true).c_str(), d.description);
    }
    std::printf("%zu patterns, %d new definition records in %s\n", nd, n, path.c_str());
    return 0;
}

static J get_or_none(const J &r, const char *k) { return (r.is_object() && r.contains(k)) ? r.at(k) : J(); }

static int cmd_show(const std::string &day, const std::string &ticker, const std::string &pattern, const std::string &tf, long long limit, bool js) {
    std::string path = (fs::path(patterns::patterns_root()) / "detections" / (day + ".jsonl")).string();
    std::ifstream f(path);
    std::string line, up = pyjson::py_upper(ticker);
    long long n = 0;
    while(std::getline(f, line)) {
        J r;
        try { r = pyjson::loads(line); } catch(const std::exception &) { continue; }
        if(!ticker.empty() && py_str(r.at("ticker")) != up) continue;
        if(!pattern.empty() && py_str(r.at("pattern")) != pattern) continue;
        if(!tf.empty() && py_str(r.at("tf")) != tf) continue;
        if(js) std::printf("%s\n", dumps_compact(r).c_str());
        else
            std::printf("%s %s %s %s %s %s lvl %s stop %s str %s\n", py_str(r.at("time")).substr(0, 16).c_str(), pad(py_str(r.at("ticker")), 6).c_str(),
                        pad(py_str(r.at("tf")), 3).c_str(), pad(py_str(r.at("pattern")), 24).c_str(), sign_d(r.at("direction").get<long long>()).c_str(),
                        py_str(get_or_none(r, "price")).c_str(), py_str(get_or_none(r, "level")).c_str(), py_str(get_or_none(r, "stop")).c_str(),
                        py_str(get_or_none(r, "strength")).c_str());
        n++;
        if(n >= limit) break;
    }
    return 0;
}

// bars.read_cached: patterns/candles/<day>/<SYM>_1m.csv.gz (Datetime in ET with its offset, Open..Volume, Trades, VWAP)
static bool read_cached(const std::string &day, const std::string &sym, Frame &out) {
    std::string safe = sym;
    for(auto &c : safe) if(c == '/' || c == '^') c = '_';
    std::string path = (fs::path(patterns::patterns_root()) / "candles" / day / (safe + "_1m.csv.gz")).string();
    gzFile g = gzopen(path.c_str(), "rb");
    if(!g) return false;
    std::string text;
    char buf[65536];
    int n;
    while((n = gzread(g, buf, sizeof buf)) > 0) text.append(buf, (size_t)n);
    gzclose(g);
    std::istringstream is(text);
    std::string line;
    std::getline(is, line);
    std::vector<std::string> head;
    { std::string c; std::istringstream hs(line); while(std::getline(hs, c, ',')) head.push_back(strip(c)); }
    auto col = [&](const char *name) { for(size_t i = 0; i < head.size(); i++) if(head[i] == name) return (long)i; return -1L; };
    long io = col("Open"), ih = col("High"), il = col("Low"), ic = col("Close"), iv = col("Volume");
    if(io < 0 || ih < 0 || il < 0 || ic < 0) return false;
    out.has_volume = iv >= 0;
    while(std::getline(is, line)) {
        if(strip(line).empty()) continue;
        std::vector<std::string> v;
        { std::string c; std::istringstream ls(line); while(std::getline(ls, c, ',')) v.push_back(c); }
        if(v.empty() || v[0].size() < 19) continue;
        std::string ts = v[0].substr(0, 10) + "T" + v[0].substr(11, 8);
        auto num = [&](long i) { return (i >= 0 && (size_t)i < v.size() && !v[i].empty()) ? std::strtod(v[i].c_str(), nullptr) : NaN; };
        out.push(ts, num(io), num(ih), num(il), num(ic), iv >= 0 ? num(iv) : NaN);
    }
    return true;
}

// the ET offset of a naive ET time ("-05:00" / "-04:00"): the detection times as the Python's tz-aware isoformat
static std::string et_offset(double naive) {
    double guess = naive + 5 * 3600;
    double off = entry_discipline::utc_to_et(guess) - guess;
    if(entry_discipline::utc_to_et(guess) != naive) {        // EDT: 4 hours
        double g2 = naive + 4 * 3600;
        off = entry_discipline::utc_to_et(g2) - g2;
    }
    int h = (int)std::lround(-off / 3600);
    char b[8];
    std::snprintf(b, sizeof b, "-%02d:00", h);
    return b;
}

static Frame to_frame(const patterns::Bars &b) {
    Frame f;
    for(size_t i = 0; i < b.size(); i++) f.push(secs_iso(b.t[i]), b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]);
    return f;
}

// signal.load_edges: {(pattern, tf, direction, phase): row} of edges.json's 'edges' rows ({} on any error)
static std::map<std::string, J> load_edges() {
    std::map<std::string, J> m;
    try {
        J doc = pyjson::read_json((fs::path(patterns::patterns_root()) / "edges.json").string());
        for(const auto &r : doc.value("edges", J::array()))
            m[patterns::vkey(py_str(r.at("pattern")), py_str(r.at("tf")), (int)fnum(r.at("direction"), "direction"), py_str(r.at("phase")))] = r;
    } catch(const std::exception &) {
        m.clear();
    }
    return m;
}

static bool enabled_by_env() {
    const char *e = std::getenv("OSA_PATTERN_SIGNAL");
    std::string v = lower(strip(e ? e : "off"));
    return v == "on" || v == "1" || v == "yes" || v == "true";
}

// signal.pattern_signal(bars, tf, ticker, lookback=3): a score from the patterns on the last bars
static J pattern_signal(const patterns::Bars &bars, const std::string &tf, int lookback = 3) {
    J out = J{{"Pattern_Signal", 0.0}, {"Pattern_Basis", "none"}, {"Pattern_Names", ""}, {"Pattern_Edge", ""}, {"Pattern_Enabled", false},
              {"Pattern_Bars", (long long)bars.size()}};
    if(bars.size() < 3) return out;
    long long day = bars.day(bars.size() - 1);
    auto recs = patterns::detect_frame(bars, tf, day, Opt(), Opt(), Opt());
    std::vector<patterns::Rec> recent;
    for(auto &r : recs) if(r.bar >= (long long)bars.size() - lookback) recent.push_back(r);
    if(recent.empty()) return out;
    auto edges = load_edges();
    std::vector<std::string> names, used;
    double score_e = 0, score_c = 0;
    for(auto &r : recent) {
        names.push_back(r.pattern);
        J ph = get(r.features, "phase");
        std::string phase = ph.is_null() ? "all" : py_str(ph);
        int kd = r.direction ? r.direction : 1;
        auto it = edges.find(patterns::vkey(r.pattern, tf, kd, phase));
        if(it == edges.end()) it = edges.find(patterns::vkey(r.pattern, tf, kd, "all"));
        if(it != edges.end()) {
            const J &row = it->second;
            double lift = py_truthy(get(row, "test_ev_lift")) ? fnum(row.at("test_ev_lift"), "lift") : 0.0;
            score_e += kd * std::min(1.0, std::max(0.0, lift / 2)) * (0.5 + 0.5 * r.strength);
            used.push_back(r.pattern + "@" + tf + "/" + py_str(row.at("phase")) + " " + fmt("%+.1f", lift) + "%");
        }
        score_c += 0.25 * r.direction;
    }
    std::vector<std::string> uniq;
    std::set<std::string> seen;
    for(auto &n : names) if(seen.insert(n).second) uniq.push_back(n);
    std::string nm, ed;
    for(size_t i = 0; i < uniq.size(); i++) nm += (i ? "," : "") + uniq[i];
    for(size_t i = 0; i < used.size(); i++) ed += (i ? "; " : "") + used[i];
    out["Pattern_Names"] = nm;
    auto clip = [](double x) { return std::max(-1.0, std::min(1.0, x)); };
    if(!used.empty()) {
        out["Pattern_Signal"] = py_round(clip(score_e), 3);
        out["Pattern_Basis"] = "edge";
        out["Pattern_Edge"] = ed;
        out["Pattern_Enabled"] = enabled_by_env();
    } else {
        out["Pattern_Signal"] = py_round(clip(score_c), 3);
        out["Pattern_Basis"] = "catalog";
    }
    return out;
}

static int cmd_signal(const std::string &ticker_in, const std::string &day, const std::string &at, const std::string &tf, long long nbars) {
    std::string t = pyjson::py_upper(ticker_in);
    Frame raw;
    if(!read_cached(day, t, raw) || raw.empty()) { std::printf("no candles\n"); return 1; }
    patterns::Bars all = patterns::from_frame(raw);
    double at_secs = std::numeric_limits<double>::quiet_NaN();
    patterns::Bars df = all;
    if(!at.empty()) {
        int hh = std::stoi(at.substr(0, at.find(':'))), mm = std::stoi(at.substr(at.find(':') + 1));
        at_secs = iso_secs(day + "T00:00:00") + hh * 3600.0 + mm * 60.0;
        patterns::Bars cut;
        for(size_t i = 0; i < df.size(); i++)
            if(df.t[i] <= at_secs) { cut.t.push_back(df.t[i]); cut.o.push_back(df.o[i]); cut.h.push_back(df.h[i]); cut.l.push_back(df.l[i]); cut.c.push_back(df.c[i]); cut.v.push_back(df.v[i]); }
        df = cut;
    }
    if(tf == "5m") df = patterns::resample(df, 5);
    J out = pattern_signal(df, tf);
    Frame f = to_frame(df);
    out["checks"] = patterns::candle_checks(nbars ? f.tail((size_t)nbars) : f);
    J pc = patterns::pattern_checks(t, day, raw, J::array({"1m", "5m"}), 3, Opt(), Opt(), Opt(), "", at_secs);
    for(auto &p : pc)
        if(p.contains("time") && p["time"].is_string() && p["time"].get<std::string>().size() == 19)
            p["time"] = p["time"].get<std::string>() + et_offset(iso_secs(p["time"].get<std::string>()));
    out["patterns"] = pc;
    std::printf("%s\n", dumps_indent(out, 1).c_str());
    return 0;
}

int main(int argc, char **argv) {
    if(argc < 2) return usage("a command is required (catalog, show, signal)");
    std::string cmd = argv[1];
    std::string day, ticker, pattern, tf, at;
    long long limit = 50, nbars = 0;
    bool js = false;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &dst) { if(i + 1 >= argc) return false; dst = argv[++i]; return true; };
        auto ival = [&](long long &dst) { std::string v; if(!val(v)) return false; try { size_t n; dst = std::stoll(v, &n); return n == v.size(); } catch(...) { return false; } };
        bool ok = true;
        if(a == "--day") ok = val(day);
        else if(a == "--ticker") ok = val(ticker);
        else if(a == "--pattern" && cmd == "show") ok = val(pattern);
        else if(a == "--tf") ok = val(tf);
        else if(a == "--limit" && cmd == "show") ok = ival(limit);
        else if(a == "--json" && cmd == "show") js = true;
        else if(a == "--at" && cmd == "signal") ok = val(at);
        else if(a == "--bars" && cmd == "signal") ok = ival(nbars);
        else if(a == "--verbose") {}
        else return usage("unrecognized arguments: " + a);
        if(!ok) return usage("argument " + a + ": expected a value");
    }
    if(cmd == "catalog") return cmd_catalog();
    if(cmd == "show") {
        if(day.empty()) return usage("the following arguments are required: --day");
        return cmd_show(day, ticker, pattern, tf, limit, js);
    }
    if(cmd == "signal") {
        if(ticker.empty() || day.empty()) return usage("the following arguments are required: --ticker, --day");
        if(tf.empty()) tf = "1m";
        if(tf != "1m" && tf != "5m") return usage("argument --tf: invalid choice: '" + tf + "' (choose from '1m', '5m')");
        static const std::regex atrx(R"(^\d{1,2}:\d{1,2}$)");
        if(!at.empty() && !std::regex_match(at, atrx)) return usage("argument --at: HH:MM");
        return cmd_signal(ticker, day, at, tf, nbars);
    }
    return usage("invalid choice: '" + cmd + "' (choose from 'catalog', 'show', 'signal'; collect: osa_patterns_collect, study: osa_pattern_study)");
}
