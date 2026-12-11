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

// night_chart.h: the overnight list's chart (osa_public python/osa_sip/osa_sip/charts.py session_timeline 'night' +
// _night_ladder) on the SIP run's cairo plot base (cpp/osa_sip_run/sip_run_plot.h, sip_run_charts.h): one row per
// pick, drawn as a price ladder on its own scale (stop, buy and Target 1 ticks with labelled arrows, the 'now' dot at
// the night's last price coloured by its move over tonight's passes), the move at the right; no shared time axis.
// Plus its click map (<dir>/.<name>.json) for the C++ windows. The picture follows the Python one; PNG bytes differ.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_SIP_JOBS_NIGHT_CHART_H
#define OSA_SIP_JOBS_NIGHT_CHART_H

#include "night_list.h"
#include "sip_run_charts.h"

namespace sj {
namespace night {

inline const char *NIGHT_NOTE = "Overnight (8p-4a): only stocks with an overnight session at the broker. Very thin trading: "
                                "limit orders only, size small.\nNo learned windows overnight, so each bar is a price ladder "
                                "(its own scale): stop, buy and Target 1. The dot is the price now, coloured by its move since 8p.";
inline const char *NIGHT_LADDER_NOTE = "Each bar runs from its lowest to its highest price (stop, buy, Target 1 and the price now), "
                                       "so the bars do not share a scale.\nA level is a limit price for the overnight session, "
                                       "not a time.";

// night_list.chart's rows: the move since 8 PM from tonight's history, the levels text, the trend of the drift
inline std::vector<Row> chart_rows(const std::vector<Row> &rows, const std::vector<J> &history) {
    std::vector<Row> out;
    for(auto &r : rows) {
        std::string t = siprun::str(r, "Ticker");
        std::vector<double> moves;
        for(auto &h : history) {
            const J &p = nh::get(nh::get(h, "quotes"), t);
            if(p.is_object() && nh::truthy(nh::get(p, "q")) && nh::truthy(nh::get(p, "base"))) moves.push_back(nh::fnum(p["q"]) / nh::fnum(p["base"]) - 1);
        }
        double drift = moves.size() > 1 ? moves.back() - moves.front() : (moves.empty() ? 0.0 : moves.back());
        std::string levels;
        for(const char *k : {"Buy_Start", "Sell_Target_1"}) { std::string x = pxv(siprun::get(r, k)); if(!x.empty()) levels += (levels.empty() ? "" : " > ") + x; }
        std::string stop = pxv(siprun::get(r, "Stop_Exit"));
        if(!stop.empty()) levels += (levels.empty() ? "" : ", ") + std::string("stop ") + stop;
        Row o = Row::object();
        o["Ticker"] = t;
        o["DT_Rank"] = siprun::get(r, "DT_Rank");
        o["Session_Day"] = siprun::get(r, "Session_Day");
        o["Session_Move"] = moves.empty() ? siprun::get(r, "Session_Move") : J(moves.back());
        o["Entry_State"] = levels;
        o["Intraday_Trend"] = drift > 0.005 ? "Bullish" : drift < -0.005 ? "Bearish" : "Sideways";
        for(const char *k : {"Buy_Start", "Stop_Exit", "Sell_Target_1", "Night_Last"}) o[k] = siprun::get(r, k);
        out.push_back(o);
    }
    return out;
}

inline bool night_timeline(const std::vector<Row> &rows, const std::string &path, const std::string &json_path, const When &now, double dpi = 110) {
    using namespace siprun;
    if(rows.empty()) return false;
    double lo = 20 * 60, hi = 28 * 60;
    double k = (hi - lo) / (CH_END - CH_START), sep = LABEL_MIN_SEP * k * 1.6;
    int n = (int)rows.size();
    auto [height, bottom, top] = timeline_frame(n);
    Fig F(9.6, height, dpi);
    Axes ax(F, 0.1, bottom, 0.97, top);
    ax.xmin = lo - 0.117 * (hi - lo); ax.xmax = hi + 0.16 * (hi - lo); ax.ymin = -0.95; ax.ymax = n - 0.4;
    double unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin);
    double half_row = ROW_PT / 2 / unit_pt;
    double xspan = (hi - lo) * (1 + 0.117 + 0.16);
    struct Lv { const char *key, *word, *col; };
    const Lv LEVELS[] = {{"Stop_Exit", "stop", C_CHASE}, {"Buy_Start", "buy", C_ENTRY}, {"Sell_Target_1", "T1", C_PEAK}};
    J clicks = J::array();
    int ladders = 0;
    int now_min = now.minute();
    if(now_min < lo) now_min += 24 * 60;
    bool in_session = lo <= now_min && now_min <= hi;
    for(int y = 0; y < n; y++) {
        const Row &r = rows[(size_t)(n - 1 - y)];
        std::string trend = truthy(r, "Intraday_Trend") ? py_str_of(get(r, "Intraday_Trend")) : "Sideways";
        row_bar(F, ax, lo, hi, y, ROW_PT, color("#eeeeea"), 1);
        // _night_ladder
        std::vector<std::pair<double, int>> lv;
        bool all = true;
        for(int i = 0; i < 3; i++) { opt p = f(r, LEVELS[i].key); if(!p) { all = false; break; } lv.push_back({*p, i}); }
        opt last = f(r, "Night_Last");
        bool drawn = false;
        if(all) {
            double p_lo = lv[0].first, p_hi = lv[0].first;
            for(auto &x : lv) { p_lo = std::min(p_lo, x.first); p_hi = std::max(p_hi, x.first); }
            if(last) { p_lo = std::min(p_lo, *last); p_hi = std::max(p_hi, *last); }
            if(p_hi > p_lo) {
                drawn = true;
                ladders++;
                double margin = 0.08 * (hi - lo);
                auto x_of = [&](double p) { return lo + margin + (p - p_lo) / (p_hi - p_lo) * (hi - lo - 2 * margin); };
                std::vector<double> xs;
                for(auto &x : lv) xs.push_back(x_of(x.first));
                double xmn = *std::min_element(xs.begin(), xs.end()), xmx = *std::max_element(xs.begin(), xs.end());
                F.line({{ax.X(xmn), ax.Y(y)}, {ax.X(xmx), ax.Y(y)}}, 2, color("#c9c8c2"), 2, {}, "butt", false);
                std::vector<size_t> order = {0, 1, 2};
                std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return xs[a] < xs[b]; });
                std::vector<double> lx;
                for(size_t i : order) lx.push_back(xs[i]);
                for(size_t j = 1; j < lx.size(); j++) lx[j] = std::max(lx[j], lx[j - 1] + sep);
                double over = lx.back() - (hi - sep / 2.5);
                if(over > 0) for(auto &x : lx) x -= over;
                for(int j = (int)lx.size() - 2; j >= 0; j--) lx[(size_t)j] = std::min(lx[(size_t)j], lx[(size_t)j + 1] - sep);
                J levels = J::array();
                for(size_t j = 0; j < order.size(); j++) {
                    size_t i = order[j];
                    const Lv &L = LEVELS[lv[i].second];
                    F.line({{ax.X(xs[i]), ax.Y(y - half_row)}, {ax.X(xs[i]), ax.Y(y + half_row)}}, 2.2, color(L.col), 3, {}, "butt", false);
                    label_arrow(F, ax.X(lx[j]), ax.Y(y - 0.40), ax.X(xs[i]), ax.Y(y - half_row), std::string(L.word) + "\n" + fmtf(lv[i].first, 2), color(L.col));
                }
                for(size_t i = 0; i < 3; i++) levels.push_back(J::array({LEVELS[lv[i].second].word, lv[i].first, xs[i]}));
                if(last) F.dot(ax.X(x_of(*last)), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
                J ck = J::object();
                ck["ticker"] = str(r, "Ticker"); ck["y"] = y;
                ck["scale"] = J::array({x_of(p_lo), p_lo, x_of(p_hi), p_hi});
                ck["levels"] = levels;
                clicks.push_back(ck);
            }
        }
        if(!drawn) {
            std::string text = "no learned window: trade the levels only";
            F.text(ax.X((lo + hi) / 2), ax.Y(y), text, Font{6.5, false, true}, color(C_MUTED), "center", "center", 3, 1.2, 0, LABEL_PAD * 6.5);
            if(in_session) F.dot(ax.X(now_min), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
            J ck = J::object();
            ck["ticker"] = str(r, "Ticker"); ck["y"] = y; ck["scale"] = J(); ck["levels"] = J::array();
            clicks.push_back(ck);
        }
        F.text(ax.X(lo - 0.081 * (hi - lo)), ax.Y(y), (r.contains("DT_Rank") ? py_str_of(get(r, "DT_Rank")) : "") + ".", Font{8}, color(C_INK), "right", "center");
        F.text(ax.X(lo - 0.075 * (hi - lo)), ax.Y(y), str(r, "Ticker"), Font{8}, color(C_INK), "left", "center");
        opt mv = f(r, "Session_Move");
        std::string right = (mv ? pct(*mv, 1, true) + "  " : "") + (truthy(r, "Entry_State") ? py_str_of(get(r, "Entry_State")) : "");
        F.text(ax.X(hi + 0.03 * (hi - lo)), ax.Y(y), right, Font{7}, color(C_MUTED), "left", "center");
    }
    (void)xspan;
    Box clip = ax.box();
    if(in_session && !ladders) F.line({{ax.X(now_min), ax.ax_y(0)}, {ax.X(now_min), ax.ax_y(1)}}, 0.8, color(C_INK), 0, {}, "projecting", true, &clip);
    if(!ladders) {
        std::vector<std::pair<double, std::string>> ticks;
        for(int t = (int)lo; t <= (int)hi; t += 60) {
            char b[16]; snprintf(b, sizeof(b), "%d:%02d%s", (t % 1440 / 60 - 1 + 12) % 12 + 1, t % 60, t % 1440 < 720 ? "a" : "p");
            ticks.push_back({(double)t, b});
        }
        timeline_axis(F, ax, ticks);
    }
    Clock c;
    c.now_s = double(now.t) / 1e6;
    c.day = now.et.y * 10000 + now.et.m * 100 + now.et.d;
    c.minute = now.minute();
    timeline_heading(F, ax, "Overnight top " + std::to_string(n) + " - " + day_long(session_date(rows, c)), c, NIGHT_NOTE);
    std::vector<LegendEntry> h;
    if(ladders) h = {{C_CHASE, "stop"}, {C_ENTRY, "buy"}, {C_PEAK, "Target 1"}};
    else h = {{C_ENTRY, "session low = buy"}, {C_PEAK, "high after the low = sell"}};
    h.push_back({trend_color("Bullish"), "now: trend up", true});
    h.push_back({trend_color("Bearish"), "now: trend down", true});
    h.push_back({trend_color("Sideways"), "now: sideways (gray)", true});
    legend_and_notes(F, ax, h, 5, ladders ? NIGHT_LADDER_NOTE : "");
    Box crop;
    if(!F.save(path, &crop)) return false;
    auto px = [&](double x, double y) { return std::pair<double, double>{pyround(ax.X(x) - crop.x0, 1), pyround(crop.y1 - ax.Y(y), 1)}; };
    J rowsj = J::array();
    for(auto &ck : clicks) {
        int y = ck["y"].get<int>();
        J o = J::object();
        o["ticker"] = ck["ticker"];
        o["y0"] = px(0, y + 0.45).second;
        o["y1"] = px(0, y - 0.45).second;
        if(ck["scale"].is_array()) {
            auto &s = ck["scale"];
            o["scale"] = J{{"x0", px(s[0].get<double>(), y).first}, {"p0", s[1]}, {"x1", px(s[2].get<double>(), y).first}, {"p1", s[3]}};
        } else o["scale"] = J();
        J lv = J::array();
        for(auto &l : ck["levels"]) lv.push_back({{"name", l[0]}, {"price", l[1]}, {"x", px(l[2].get<double>(), y).first}});
        o["levels"] = lv;
        rowsj.push_back(o);
    }
    std::string name = path.substr(path.rfind('/') + 1);
    J cm = {{"version", 1}, {"png", name}, {"phase", "night"}, {"width", (int)std::lround(crop.w())}, {"height", (int)std::lround(crop.h())}, {"rows", rowsj}};
    nh::makedirs(nh::fs::path(json_path).parent_path().string());
    return write_file(json_path, nh::dump_indent1(cm));
}

// night_list.chart
inline ChartFn chart_fn(double dpi = 110) {
    return [dpi](const std::vector<Row> &rows, const std::vector<J> &history, const std::string &path, const When &now) {
        if(rows.empty()) return false;
        std::string dir = path.substr(0, path.rfind('/'));
        nh::makedirs(dir);
        // the click map beside the chart's internal twin: <data>/var/internal/screeners/.../<name>.json (never uploaded)
        size_t pos = path.find("/screeners/");
        std::string twin = pos == std::string::npos ? "" : path.substr(0, pos) + "/var/internal" + path.substr(pos);
        std::string json_path = twin.empty() ? path.substr(0, path.size() - 4) + ".json" : twin.substr(0, twin.size() - 4) + ".json";
        return night_timeline(chart_rows(rows, history), path, json_path, now, dpi);
    };
}

}  // namespace night
}  // namespace sj

#endif
