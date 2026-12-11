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

// reg_store.h: the corrections file and the "what to do better" report, written as the Python fit writes them
//
//   store.write   {schema 1, model, host, ...fit} as json.dumps(indent=1, sort_keys=True), whole (a temporary
//                 file renamed over corrections.json), a history copy history/<stamp>.json, 200 kept
//   report.write  <model>_regression.json (the fit without schema / model / host) and <model>_regression.html
//   summary_line  the one line the regression manager keeps as the fit's summary
// Before anything is written the document is checked (check_doc): it must read back as store.read reads it,
// and every correction must sit inside its cap. A fit that fails the check writes nothing, so the last good
// corrections.json stays in force.

#ifndef OSA_REG_STORE_H
#define OSA_REG_STORE_H

#include <filesystem>
#include <fstream>
#include <unistd.h>

#include "reg_trader.h"

namespace reg {

const int SCHEMA = 1;
const size_t HISTORY_KEEP = 200;
const double MAX_AGE_HOURS = 36.0;

inline std::string host() {
    char b[256] = {0};
    if(gethostname(b, sizeof(b) - 1) != 0) return "";
    std::string h(b);
    size_t d = h.find('.');
    return d == std::string::npos ? h : h.substr(0, d);
}

// Write a file whole: a temporary file in the same folder, then renamed over the name
inline void write_whole(const std::string &path, const std::string &text, const std::string &tmp_name) {
    namespace fs = std::filesystem;
    fs::path p(path);
    fs::path tmp = p.parent_path() / tmp_name;
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        if(!f) throw FitError("cannot write " + tmp.string());
        f << text;
        f.flush();
        if(!f) throw FitError("cannot write " + tmp.string());
    }
    std::error_code ec;
    fs::rename(tmp, p, ec);
    if(ec) {
        fs::remove(tmp, ec);
        throw FitError("cannot replace " + path);
    }
}

inline J with_header(const std::string &model, const J &doc) {
    J out = J::object();
    out["schema"] = SCHEMA;
    out["model"] = model;
    out["host"] = host();
    for(auto it = doc.begin(); it != doc.end(); ++it) out[it.key()] = it.value();
    return out;
}

// store.read_path's checks plus the caps: '' when the document may be written, else why not
inline std::string check_doc(const std::string &model, const std::string &text) {
    J doc;
    if(!loads(text, doc) || !doc.is_object()) return "the corrections do not read back as JSON";
    if(!(get(doc, "schema").is_number_integer() && get(doc, "schema").get<int64_t>() == SCHEMA) ||
       !(get(doc, "model").is_string() && get(doc, "model").get<std::string>() == model))
        return "another schema or model";
    IsoTime t;
    if(!trader::parse_stamp(get(doc, "generated"), t) || !t.has_tz) return "no time with its UTC offset";
    auto in = [](const J &v, double lo, double hi) {
        return v.is_number() && std::isfinite(v.get<double>()) && v.get<double>() >= lo && v.get<double>() <= hi;
    };
    if(model == "sip") {
        for(const char *ph : {"regular", "pre", "post"}) {
            const J &p = get(get(doc, "phases"), ph);
            if(!p.is_object()) return std::string("no ") + ph + " phase";
            if(!in(get(p, "score_offset"), sip::SCORE_DOWN, sip::SCORE_UP)) return std::string(ph) + " score_offset out of its cap";
            if(!in(get(p, "dip_factor"), sip::DIP_LO, sip::DIP_HI)) return std::string(ph) + " dip_factor out of its cap";
            if(!in(get(p, "target_factor"), sip::TARGET_LO, sip::TARGET_HI)) return std::string(ph) + " target_factor out of its cap";
            if(!in(get(p, "stop_factor"), sip::STOP_LO, sip::STOP_HI)) return std::string(ph) + " stop_factor out of its cap";
            const J &fs = get(p, "features");
            for(auto it = fs.begin(); fs.is_object() && it != fs.end(); ++it)
                if(!in(get(it.value(), "points_per_sd"), -sip::FEATURE_EACH, sip::FEATURE_EACH))
                    return "feature " + it.key() + " out of its cap";
        }
    } else {
        const J &apis = get(doc, "apis");
        if(!apis.is_object()) return "no apis";
        for(auto ai = apis.begin(); ai != apis.end(); ++ai)
            for(auto mi = ai.value().begin(); mi != ai.value().end(); ++mi) {
                const J &ph = get(mi.value(), "phases");
                for(auto pi = ph.begin(); ph.is_object() && pi != ph.end(); ++pi) {
                    const J &p = pi.value();
                    if(!in(get(p, "entry_offset_pct"), trader::OFF_LO, trader::OFF_HI) ||
                       !in(get(p, "size_factor"), trader::SIZE_LO, trader::SIZE_HI) ||
                       !in(get(p, "floor_raise"), trader::FLOOR_LO, trader::FLOOR_HI))
                        return ai.key() + " " + mi.key() + " " + pi.key() + " out of its caps";
                }
            }
    }
    return "";
}

// store.write into a model folder (the live var/osa_regression/<model> or the shadow's); returns the text
inline std::string write_corrections(const std::string &folder, const std::string &model, const J &doc) {
    namespace fs = std::filesystem;
    J full = with_header(model, doc);
    std::string text = dumps(full);
    std::string why = check_doc(model, text);
    if(!why.empty()) throw FitError("corrections refused before writing: " + why);
    fs::create_directories(fs::path(folder) / "history");
    write_whole(folder + "/corrections.json", text, ".corrections." + std::to_string(getpid()) + ".tmp");
    std::string st = get(doc, "generated").is_string() ? doc["generated"].get<std::string>() : "";
    std::string s;
    for(char c : st) if(c != ':' && c != '-') s += (c == 'T' ? '_' : c);
    if(s.size() > 15) s.resize(15);
    if(s.empty()) s = "fit";
    // the history copy whole too (a SIP run reads the newest history copy first; review 11/20)
    write_whole(folder + "/history/" + s + ".json", text, "." + s + "." + std::to_string(getpid()) + ".tmp");
    std::vector<std::string> old;
    std::error_code ec;
    for(fs::directory_iterator it(folder + "/history", ec), end; !ec && it != end; it.increment(ec)) {
        std::string n = it->path().filename().string();
        if(n.size() > 5 && n.compare(n.size() - 5, 5, ".json") == 0) old.push_back(it->path().string());
    }
    std::sort(old.begin(), old.end());
    for(size_t i = 0; i + HISTORY_KEEP < old.size(); ++i) fs::remove(old[i], ec);
    return text;
}

// ------------------------------------------------------------------ report.py
inline std::string esc(const std::string &s) {         // html.escape(s, quote=True)
    std::string o;
    for(char c : s) {
        switch(c) {
        case '&': o += "&amp;"; break;
        case '<': o += "&lt;"; break;
        case '>': o += "&gt;"; break;
        case '"': o += "&quot;"; break;
        case '\'': o += "&#x27;"; break;
        default: o += c;
        }
    }
    return o;
}

inline std::string fmt(const J &v) {                    // report._fmt
    if(v.is_null()) return "-";
    if(v.is_number_float()) {
        double d = v.get<double>();
        if(std::fabs(d) < 100) {
            std::string s = fixed(d, 3);
            while(!s.empty() && s.back() == '0') s.pop_back();
            while(!s.empty() && s.back() == '.') s.pop_back();
            return s;
        }
        if(std::isnan(d)) return "nan";
        if(std::isinf(d)) return d > 0 ? "inf" : "-inf";
        return fixed(d, 0);
    }
    return py_str(v);
}

inline std::string table(const std::vector<J> &rows, const std::vector<std::string> &cols) {
    std::string head, body;
    for(const auto &c : cols) head += "<th>" + esc(c) + "</th>";
    for(const auto &r : rows) {
        body += "<tr>";
        for(const auto &c : cols) body += "<td>" + esc(fmt(get(r, c.c_str()))) + "</td>";
        body += "</tr>";
    }
    return "<table><thead><tr>" + head + "</tr></thead><tbody>" + body + "</tbody></table>";
}

inline int severity_rank(const J &s) {
    std::string v = s.is_string() ? s.get<std::string>() : "";
    return v == "high" ? 0 : v == "medium" ? 1 : v == "low" ? 2 : v == "info" ? 3 : 9;
}

inline std::vector<J> sorted_findings(const J &doc) {
    std::vector<J> f;
    const J &fs = get(doc, "findings");
    if(fs.is_array()) for(const auto &x : fs) f.push_back(x);
    std::stable_sort(f.begin(), f.end(), [](const J &a, const J &b) {
        return severity_rank(get(a, "severity")) < severity_rank(get(b, "severity"));
    });
    return f;
}

inline const char *title(const std::string &model) {
    return model == "sip" ? "SIP regression" : model == "sip_trader" ? "SIP trader regression" : "";
}

inline std::string render(const std::string &model, const J &doc, const std::string &applied) {
    std::string t = title(model);
    if(t.empty()) t = model;
    std::string items;
    for(const auto &f : sorted_findings(doc)) {
        std::string sev = py_str(get(f, "severity")), area = py_str(get(f, "area")), text = py_str(get(f, "text"));
        items += "<li class='" + esc(sev) + "'><b>" + esc(sev) + "</b> " + esc(area) + ": " + esc(text) + "</li>";
    }
    if(items.empty()) items = "<li>Nothing yet.</li>";
    std::string parts = "<h1>" + t + "</h1>";
    const J &h = get(doc, "host");
    parts += "<p>Fit " + esc(py_str(get(doc, "generated"))) + " on " + esc(h.is_null() && !doc.contains("host") ? "" : py_str(h)) +
             ". " + esc(applied) + "</p>";
    parts += "<h2>What we need to do better</h2><ul>" + items + "</ul><h2>Corrections in effect</h2>";
    if(model == "sip") {
        std::vector<J> rows;
        const J &ph = or_obj(get(doc, "phases"));
        for(auto it = ph.begin(); it != ph.end(); ++it) {
            J r = J::object();
            r["session"] = it.key();
            for(auto f = it.value().begin(); f != it.value().end(); ++f)
                if(!f.value().is_object()) r[f.key()] = f.value();
            rows.push_back(r);
        }
        parts += table(rows, {"session", "n_picks", "n_entered", "win_rate", "promised_win_rate", "avg_net_pct",
                              "score_offset", "no_entry_rate", "dip_factor", "t1_rate", "target_factor", "stop_rate",
                              "stop_factor"});
        std::vector<J> feats;
        const J &fs = or_obj(get(or_obj(get(ph, "regular")), "features"));
        for(auto it = fs.begin(); it != fs.end(); ++it) {
            J r = J::object();
            r["feature"] = it.key();
            for(auto f = it.value().begin(); f != it.value().end(); ++f) r[f.key()] = f.value();
            feats.push_back(r);
        }
        if(!feats.empty())
            parts += "<h3>Day list feature corrections</h3>" + table(feats, {"feature", "mean", "sd", "coef", "points_per_sd"});
    } else {
        std::vector<J> rows;
        const J &apis = or_obj(get(doc, "apis"));
        for(auto ai = apis.begin(); ai != apis.end(); ++ai)
            for(auto mi = ai.value().begin(); mi != ai.value().end(); ++mi) {
                const J &ph = or_obj(get(mi.value(), "phases"));
                for(auto pi = ph.begin(); pi != ph.end(); ++pi) {
                    J r = J::object();
                    r["api"] = ai.key();
                    r["mode"] = mi.key();
                    r["active"] = get(mi.value(), "active");
                    r["session"] = pi.key();
                    for(auto f = pi.value().begin(); f != pi.value().end(); ++f) r[f.key()] = f.value();
                    rows.push_back(r);
                }
            }
        parts += table(rows, {"api", "mode", "active", "session", "attempts", "fill_rate", "missed_winner_rate", "trades",
                              "win_rate", "avg_net_pct", "entry_offset_pct", "size_factor", "floor_raise"});
    }
    std::string style = "body{font-family:sans-serif;margin:16px;max-width:1100px}table{border-collapse:collapse;font-size:13px}"
                        "td,th{border:1px solid #ccc;padding:3px 6px;text-align:right}th{background:#eee}"
                        "li.high b{color:#b00}li.medium b{color:#a60}li.low b{color:#070}li.info b{color:#555}";
    return "<!doctype html><html><head><meta charset='utf-8'><title>" + t + "</title><style>" + style +
           "</style></head><body>" + parts + "</body></html>\n";
}

const char *const APPLIED = "Applied automatically by every SIP run and SIP trader cycle (OSA_REGRESSION=off turns it off).";

// report.write: <dir>/<model>_regression.json and .html, each written whole
inline void write_report(const std::string &dir, const std::string &model, const J &doc, const std::string &applied) {
    std::filesystem::create_directories(dir);
    std::string pid = std::to_string(getpid());
    std::string j = model + "_regression.json", h = model + "_regression.html";
    write_whole(dir + "/" + j, dumps(doc), "." + j + "." + pid + ".tmp");
    write_whole(dir + "/" + h, render(model, doc, applied), "." + h + "." + pid + ".tmp");
}

// osa_sip_regression.summary_line
inline std::string summary_line(const std::string &model, const J &doc) {
    auto f = sorted_findings(doc);
    std::string top = f.empty() ? "no findings" : py_str(get(f[0], "text"));
    if(model == "sip") {
        std::string shifts;
        const J &p = get(doc, "phases");
        bool first = true;
        for(auto it = p.begin(); it != p.end(); ++it) {
            const J &so = get(it.value(), "score_offset");
            shifts += (first ? "" : ", ") + it.key() + " " + fixed(so.is_number() ? so.get<double>() : 0.0, 1, true);
            first = false;
        }
        return "sip fit: " + py_str(get(get(doc, "inputs"), "learning_records")) + " picks, score offsets " + shifts +
               "; " + top;
    }
    std::string act;
    const J &modes = or_obj(get(get(doc, "apis"), "webull"));
    bool first = true;
    for(auto it = modes.begin(); it != modes.end(); ++it) {
        const J &ct = get(it.value(), "closed_trades");
        act += (first ? "" : ", ") + it.key() + " " + (truthy(get(it.value(), "active")) ? "active" : "not active") +
               " (" + (ct.is_null() ? std::string("0") : py_str(ct)) + " trades)";
        first = false;
    }
    return "sip_trader fit: " + act + "; " + top;
}

}  // namespace reg

#endif
