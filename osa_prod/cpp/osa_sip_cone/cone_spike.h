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
// cone_spike.h: the SIP class forecast cone (the spike cone), header only.
//
// personal 11/25: a SIP stock grinds toward zero on low volume until a catalyst spikes it, so the day trade only needs
// a forecast from the start of the spike, at most 4 hours out; a 2 week study of the stock tells nothing. The model
// (var/osa_forecast/spike_model.json, python/osa_forecast_classes/spike_fit.py) pools every past spike of every SIP
// pick: for the spike now it reads the cell of past spikes most like it (session, age, run, how far off the spike
// high, volume against the day before, the daily and 4 hour charts turning up), falling back to a wider cell when a
// cell is thin, and gives that cell's quantiles at 5 minutes to 4 hours, its odds of T1 before the stop (from the
// T1 % x stop % grid) and of a new spike high. The latest Level 2 read and the news are reported next to it.
//
// The spike and the features are spike_fit.py's, step for step: change one, change the other.
// No spike yet: a baseline cone (the trader's cone gate ignores it), with the reason.
// ----------------------------------------------------------- //
#ifndef OSA_CONE_SPIKE_H
#define OSA_CONE_SPIKE_H

#include <algorithm>
#include <cmath>
#include <ctime>
#include <fstream>
#include <functional>
#include <map>
#include <string>
#include <vector>

#include "cone_model.h"

namespace cone {

struct SpikeModel {
  bool ok = false;
  json j;
  std::string fit_date;
  double vol_x = 8.0, run = 1.05;
  std::vector<double> age_edges, run_edges, off_edges, volr_edges, t1_grid, stop_grid, short_edges, cover_edges;
  std::vector<std::vector<std::string>> levels;
};

inline std::vector<double> dvec(const json &n) {
  std::vector<double> v;
  if(n.is_array()) for(auto &x : n) if(x.is_number()) v.push_back(x.get<double>());
  return v;
}

inline SpikeModel load_spike_model(const std::string &path) {
  SpikeModel m;
  std::ifstream f(path);
  if(!f) return m;
  json j = json::parse(f, nullptr, false);
  if(j.is_discarded() || !j.is_object() || j.value("format", 0) != 2 || !j.contains("cells")) return m;
  m.j = j;
  m.fit_date = j.value("fit_date", "");
  m.vol_x = j.value("spike_vol_x", 8.0);
  m.run = j.value("spike_run", 1.05);
  m.age_edges = dvec(j["age_edges"]); m.run_edges = dvec(j["run_edges"]); m.off_edges = dvec(j["off_edges"]);
  m.volr_edges = dvec(j["volr_edges"]); m.t1_grid = dvec(j["t1_grid"]); m.stop_grid = dvec(j["stop_grid"]);
  m.short_edges = dvec(j["short_edges"]); m.cover_edges = dvec(j["cover_edges"]);
  if(j["levels"].is_array())
    for(auto &lv : j["levels"]) {
      std::vector<std::string> keys;
      for(auto &k : lv) keys.push_back(k.get<std::string>());
      m.levels.push_back(keys);
    }
  m.ok = !m.levels.empty() && !m.t1_grid.empty() && !m.stop_grid.empty();
  return m;
}

// bisect.bisect_right(edges, x)
inline int bucket(double x, const std::vector<double> &edges) {
  return (int)(std::upper_bound(edges.begin(), edges.end(), x) - edges.begin());
}

inline std::string session_of(int minute) { return minute < 570 ? "pre" : minute >= 960 ? "post" : "regular"; }

inline double median_of(std::vector<double> v) {
  if(v.empty()) return nan();
  std::sort(v.begin(), v.end());
  size_t n = v.size();
  return n % 2 ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2.0;
}

inline double ema_last(const std::vector<double> &c, int n) {
  if(c.empty()) return nan();
  double k = 2.0 / (n + 1), e = c[0];
  for(size_t i = 1; i < c.size(); i++) e = c[i] * k + e * (1 - k);
  return e;
}

// spike_fit.turn_of: both / one / none / unknown from the HTF cache (var/osa_sip/cache/htf/<day>/<SYM>.json)
inline std::string turn_of(const std::string &data, const std::string &sym, const std::string &day) {
  std::ifstream f(data + "/var/osa_sip/cache/htf/" + day + "/" + sym + ".json");
  if(!f) {                                                 // a dev core's own cache (its trader's HTF reads)
    const char *core = std::getenv("OSAdata");
    if(core && *core && std::string(core) != data) f.open(std::string(core) + "/var/osa_sip/cache/htf/" + day + "/" + sym + ".json");
  }
  if(!f) return "unknown";
  json d = json::parse(f, nullptr, false);
  if(d.is_discarded() || !d.is_object()) return "unknown";
  auto closes = [&](const char *k) {
    std::vector<double> c;
    if(d.contains(k) && d[k].is_array())
      for(auto &b : d[k])
        if(b.is_object() && b.contains("t") && b["t"].is_string() && b["t"].get<std::string>().substr(0, 10) < day && b.contains("c") && b["c"].is_number())
          c.push_back(b["c"].get<double>());
    return c;
  };
  std::vector<double> dc = closes("daily"), hc = closes("m60");
  if(dc.size() < 10 || hc.size() < 40) return "unknown";
  bool d_up = dc.back() > ema_last(dc, 9);
  std::vector<double> h4;
  for(size_t i = hc.size() % 4; i < hc.size(); i += 4) h4.push_back(i + 3 < hc.size() ? hc[i + 3] : hc.back());
  bool h_up = h4.size() >= 9 && h4.back() > ema_last(h4, 9);
  return d_up && h_up ? "both" : (d_up || h_up) ? "one" : "none";
}

// The latest Level 2 labels of the ticker today (proc/osa_forecast/<day>/level2.jsonl, written by the traders and
// the AI inputs), at most max_age minutes before now; null when none
inline json level2_of(const std::string &data, const std::string &sym, const std::string &day, int now_min, int max_age = 30) {
  std::ifstream f(data + "/proc/osa_forecast/" + day + "/level2.jsonl");
  std::string line;
  json best;
  while(std::getline(f, line)) {
    if(line.find("\"" + sym + "\"") == std::string::npos) continue;
    json x = json::parse(line, nullptr, false);
    if(x.is_discarded() || !x.is_object() || x.value("ticker", "") != sym) continue;
    std::string t = x.value("time", "");
    if(t.size() < 16) continue;
    int m = atoi(t.substr(11, 2).c_str()) * 60 + atoi(t.substr(14, 2).c_str());
    if(m <= now_min && now_min - m <= max_age) best = x;
  }
  if(best.is_null()) return best;
  json out = json::object();
  for(const char *k : {"time", "full_book", "imbalance", "spread", "sell_wall_price_up", "buy_wall_price_down", "turnover_vs_spread", "spoof_seen", "tape_side"})
    if(best.contains(k)) out[k] = best[k];
  return out;
}

// The newest option chain read of the ticker today (proc/osa_forecast/<day>/options.jsonl, python/osa_options/
// options_flow.py), at most max_age minutes before now: the tags, the ratios and the near-expiry read; null if none
inline json options_of(const std::string &data, const std::string &sym, const std::string &day, int now_min, int max_age = 60) {
  std::ifstream f(data + "/proc/osa_forecast/" + day + "/options.jsonl");
  std::string line;
  json best;
  while(std::getline(f, line)) {
    if(line.find("\"" + sym + "\"") == std::string::npos) continue;
    json x = json::parse(line, nullptr, false);
    if(x.is_discarded() || !x.is_object() || x.value("ticker", "") != sym) continue;
    std::string t = x.value("time", "");
    if(t.size() < 16) continue;
    int m = atoi(t.substr(11, 2).c_str()) * 60 + atoi(t.substr(14, 2).c_str());
    if(m <= now_min && now_min - m <= max_age) best = x;
  }
  if(best.is_null()) return best;
  json out = json::object();
  for(const char *k : {"time", "tag", "call_volume", "put_volume", "call_put_ratio", "near_expiry", "oi"}) if(best.contains(k)) out[k] = best[k];
  return out;
}

// The direction the options and the shorts lean (personal 11/25: high call and put volume and short interest "give us a
// better idea of direction especially when the options are close to expiring"): words only, the near-expiry read first
inline std::string option_lean(const json &opt, double short_frac) {
  if(!opt.is_object()) return "";
  std::string ne = opt.contains("near_expiry") && opt["near_expiry"].is_object() ? opt["near_expiry"].value("tag", "") : "";
  std::string tag = !ne.empty() && ne != "thin" ? ne : opt.value("tag", "");
  bool shorted = isnum(short_frac) && short_frac >= 0.15;
  if(tag == "heavy_calls") return shorted ? "up: heavy calls on a heavily shorted stock (squeeze fuel)" : "up: heavy calls";
  if(tag == "heavy_puts") return shorted ? "down: heavy puts and heavy shorts" : "down: heavy puts";
  if(tag == "balanced") return "no lean: balanced calls and puts";
  return "no lean: thin options";
}

// The newest news item of the ticker (db/news/by_symbol/<SYM>.json; news/by_symbol before the 11/02 news DB
// migration, frozen since: 12/07/2026 SIP review, the cone's news was always empty) within 24 hours of now:
// {time, title}; null if none
inline json news_of(const std::string &data, const std::string &sym, const std::string &day, int now_min) {
  std::ifstream f(data + "/db/news/by_symbol/" + sym + ".json");
  if(!f) f.open(data + "/news/by_symbol/" + sym + ".json");
  if(!f) return json();
  json d = json::parse(f, nullptr, false);
  if(d.is_discarded() || !d.is_object() || !d.contains("items") || !d["items"].is_array()) return json();
  struct tm tm {};
  if(!strptime((day + " 00:00").c_str(), "%Y-%m-%d %H:%M", &tm)) return json();
  tm.tm_isdst = -1;
  double now = (double)mktime(&tm) + now_min * 60.0;       // US Eastern (the process runs in TZ America/New_York)
  json best;
  double bt = -1;
  for(auto &it : d["items"]) {
    std::string t = it.is_object() ? it.value("time", "") : "";
    if(t.size() < 19) continue;
    struct tm u {};
    if(!strptime(t.substr(0, 19).c_str(), "%Y-%m-%dT%H:%M:%S", &u)) continue;
    double secs = (double)timegm(&u);                      // the items' times are UTC
    if(secs <= now && now - secs <= 86400 && secs > bt) { bt = secs; best = json{{"time", t}, {"title", it.value("title", "")}}; }
  }
  return best;
}

struct Spike { int start = -1; double base_vol = 0; };

// spike_fit.spike_start over today's bars [0, k] (prior: the day before's bars, may be empty)
inline Spike spike_start(const SpikeModel &m, const std::vector<Bar> &today, const std::vector<Bar> &prior, int k) {
  Spike sp;
  std::vector<double> pv;
  for(auto &b : prior) pv.push_back(b.v);
  double ref = !prior.empty() ? prior.back().c : today[0].o;
  double base_prior = pv.size() >= 24 ? median_of(pv) : nan();
  for(int i = 0; i <= k && i < (int)today.size(); i++) {
    double base = base_prior;
    if(!isnum(base)) {
      if(i < 12) continue;
      std::vector<double> v;
      for(int x = 0; x < i; x++) v.push_back(today[x].v);
      base = median_of(v);
    }
    if(isnum(base) && base > 0 && today[i].v >= m.vol_x * base && today[i].c >= m.run * ref) { sp.start = i; sp.base_vol = base; return sp; }
  }
  return sp;
}

inline const json *cell_for(const SpikeModel &m, const std::map<std::string, std::string> &f, const std::function<bool(const json &)> &has,
                            std::string &key_out) {
  const json &cells = m.j["cells"];
  for(auto &lv : m.levels) {
    std::string key;
    for(size_t i = 0; i < lv.size(); i++) key += (i ? "|" : "") + lv[i] + "=" + f.at(lv[i]);
    auto it = cells.find(key);
    if(it != cells.end() && has(*it)) { key_out = key; return &*it; }
  }
  return nullptr;
}

// bilinear in the T1 % x stop % grid (clamped to its edges); nan when a corner is missing
inline double grid_odds(const SpikeModel &m, const json &cell, double t1_pct, double stop_pct) {
  const json &g = cell["hit"];
  if(!g.is_array()) return nan();
  auto locate = [](const std::vector<double> &grid, double x, int &a, double &w) {
    x = std::max(grid.front(), std::min(grid.back(), x));
    a = 0;
    while(a + 1 < (int)grid.size() - 1 && grid[a + 1] < x) a++;
    if(grid.size() == 1) { w = 0; return; }
    w = (x - grid[a]) / (grid[a + 1] - grid[a]);
  };
  int ta, sa;
  double tw, sw;
  locate(m.t1_grid, t1_pct, ta, tw);
  locate(m.stop_grid, stop_pct, sa, sw);
  auto at = [&](int t, int s) -> double {
    if(t >= (int)g.size() || !g[t].is_array() || s >= (int)g[t].size() || !g[t][s].is_number()) return nan();
    return g[t][s].get<double>();
  };
  int tb = std::min(ta + 1, (int)m.t1_grid.size() - 1), sb = std::min(sa + 1, (int)m.stop_grid.size() - 1);
  double a = at(ta, sa), b = at(ta, sb), c = at(tb, sa), d = at(tb, sb);
  if(!isnum(a) || !isnum(b) || !isnum(c) || !isnum(d)) return nan();
  return (1 - tw) * ((1 - sw) * a + sw * b) + tw * ((1 - sw) * c + sw * d);
}

// The SIP class cone of one pick. Fills out like evaluate(); false only when there is no origin bar.
inline bool evaluate_spike(const SpikeModel &m, const std::string &data, const Row &row, const std::string &session,
                           const std::vector<Bar> &bars, const std::string &day, int now_min, Forecast &out) {
  int k = origin_index(bars, day, now_min);
  if(k < 0) return false;
  std::vector<Bar> today = today_upto(bars, day, k), all_today, prior;
  for(auto &b : bars) if(b.date == day && b.final_) all_today.push_back(b);
  std::string pd;
  for(auto &b : bars) if(b.date < day && b.final_ && b.date > pd) pd = b.date;
  for(auto &b : bars) if(b.date == pd && b.final_) prior.push_back(b);
  if((int)prior.size() < 6) prior.clear();
  const Bar &origin = bars[k];
  int ko = (int)today.size() - 1;                          // the origin's index in today
  double p0 = origin.c;
  double sigma = base_sigma(today, pick_value(row, {"ATR_Pct"}));
  std::string sym = row.at("Ticker");
  out = Forecast();
  out.ticker = sym;
  out.session = session;
  out.origin_time = origin.date + " " + hhmm(origin.end);
  out.origin_end = origin.end;
  out.origin_price = p0;
  out.sigma_5m = sigma;
  out.buy_start = pick_value(row, {"Buy_Start"});
  out.t1 = pick_value(row, {"Sell_Target_1"});
  out.t2 = pick_value(row, {"Sell_Target_2"});
  out.t3 = pick_value(row, {"Sell_Target_3"});
  out.stop = pick_value(row, {"Stop_Exit"});
  out.today = today;
  out.row = row;
  json level2 = level2_of(data, sym, day, now_min), news = news_of(data, sym, day, now_min);
  std::string turn = turn_of(data, sym, day);
  out.extra = json{{"class", "SIP"}, {"model", "spike"}, {"turn", turn}, {"level2", level2}, {"news", news}};
  auto baseline_cone = [&](const std::string &why) {
    for(int i = 0; i < N_H; i++) {
      HorizonOut &ho = out.hz[i];
      ho.h = HORIZONS[i];
      ho.cut = origin.end + ho.h > 1200;
      if(ho.cut) continue;
      double sh = sigma * std::sqrt((double)ho.h / BAR_MIN);
      for(int t = 0; t < 5; t++) { ho.q[t] = ho.base[t] = p0 * std::exp(NORMAL_Z[t] * sh); }
      ho.sigma = sh;
      ho.p_up = 0.5;
      out.last_horizon = ho.h;
    }
    out.baseline = true;
    out.extra["spike"] = nullptr;
    out.extra["note"] = why;
  };
  Spike sp = spike_start(m, today, prior, ko);
  if(sp.start < 0) { baseline_cone("no spike yet: the SIP cone forecasts from the start of a spike"); return true; }
  int age = today[ko].start - today[sp.start].start;
  if(age > 240) { baseline_cone("the spike started over 4 hours ago"); return true; }
  double base = today[sp.start].o, hi = 0, vsum = 0;
  for(int i = sp.start; i <= ko; i++) { hi = std::max(hi, today[i].h); vsum += today[i].v; }
  double run = p0 / base - 1, off = p0 / hi - 1, volr = vsum / (ko - sp.start + 1) / sp.base_vol;
  // the short interest (spike_fit.short_feats; personal 11/25: "when the shorts will have to cover"): the pick row's
  // Short_Percent_Of_Float (a fraction) and Float_Shares; cover: the shares traded since the spike / the shorted shares
  double si = pick_value(row, {"Short_Percent_Of_Float"}), fl = pick_value(row, {"Float_Shares"});
  std::string sb = "unknown", cb = "unknown";
  double cover = nan();
  if(isnum(si) && si >= 0) {
    sb = std::to_string(bucket(si, m.short_edges));
    if(isnum(fl) && fl > 0 && si > 0) { cover = vsum / (si * fl); cb = std::to_string(bucket(cover, m.cover_edges)); }
  }
  std::map<std::string, std::string> f = {{"short", sb}, {"cover", cb},{"session", session_of(today[ko].start)}, {"age", std::to_string(bucket(age, m.age_edges))},
                                          {"run", std::to_string(bucket(run, m.run_edges))}, {"off", std::to_string(bucket(off, m.off_edges))},
                                          {"volr", std::to_string(bucket(volr, m.volr_edges))}, {"turn", turn}};
  double rv = realized_sigma(closes_of(today));          // spike_fit.realized_sigma
  rv = isnum(rv) ? std::max(rv, SIGMA_FLOOR) : SIGMA_DEFAULT;
  bool any = false;
  std::string first_key;
  for(int i = 0; i < N_H; i++) {
    HorizonOut &ho = out.hz[i];
    ho.h = HORIZONS[i];
    ho.cut = origin.end + ho.h > 1200;                     // the day ends at 20:00
    if(ho.cut) continue;
    std::string hk = std::to_string(ho.h), key;
    const json *c = cell_for(m, f, [&](const json &x) { return x.contains("h") && x["h"].contains(hk); }, key);
    if(!c) { ho.cut = true; continue; }
    if(first_key.empty()) first_key = key;
    // the cell's quantiles are in z = log return / (rv x sqrt(h / 5)) (spike_fit.py SCALE), widened by the fit's
    // calibration (CALIBRATION) around the median
    const json &q = (*c)["h"][hk]["q"];
    double z[5];
    for(int t = 0; t < 5; t++) z[t] = q[t].get<double>();
    double c50 = 1, c80 = 1;
    const json &cal = m.j.contains("calibration") ? m.j["calibration"] : json();
    if(cal.is_object() && cal.contains(hk) && cal[hk].is_object()) { c50 = cal[hk].value("c50", 1.0); c80 = cal[hk].value("c80", 1.0); }
    double md = z[2];
    double zz[5] = {md - c80 * (md - z[0]), md - c50 * (md - z[1]), md, md + c50 * (z[3] - md), md + c80 * (z[4] - md)};
    zz[0] = std::min(zz[0], zz[1]);
    zz[4] = std::max(zz[4], zz[3]);
    double scale = rv * std::sqrt((double)ho.h / BAR_MIN), sh = sigma * std::sqrt((double)ho.h / BAR_MIN);
    for(int t = 0; t < 5; t++) {
      ho.q[t] = p0 * std::exp(zz[t] * scale);
      ho.base[t] = p0 * std::exp(NORMAL_Z[t] * sh);
    }
    ho.sigma = std::max(1e-6, (zz[4] - zz[0]) * scale / (2 * 1.2815515655446004));
    ho.p_up = (*c)["h"][hk].value("p_up", 0.5);
    out.last_horizon = ho.h;
    any = true;
  }
  if(!any) { baseline_cone("no fitted cell for this spike"); return true; }
  out.baseline = false;
  if(out.hz[3].h == 60 && !out.hz[3].cut) out.p_up_60 = out.hz[3].p_up;
  std::string key;
  if(isnum(out.t1) && isnum(out.stop) && out.t1 > p0 && p0 > out.stop) {
    const json *c = cell_for(m, f, [&](const json &x) { return x.contains("hit") && isnum(grid_odds(m, x, (out.t1 / p0 - 1) * 100, (1 - out.stop / p0) * 100)); }, key);
    if(c) out.p_t1_first = grid_odds(m, *c, (out.t1 / p0 - 1) * 100, (1 - out.stop / p0) * 100);
  }
  const json *cn = cell_for(m, f, [](const json &x) { return x.contains("new_high") && x["new_high"].is_number(); }, key);
  if(cn) out.p_new_high = (*cn)["new_high"].get<double>();
  const json *cd = cell_for(m, f, [](const json &x) { return x.contains("dip_q50") && x["dip_q50"].is_number(); }, key);
  if(cd) out.worst_dip_pct = -100.0 * std::min(0.0, (*cd)["dip_q50"].get<double>());
  out.window_min = std::min(240, 1200 - origin.end);
  const json &c0 = m.j["cells"][first_key];
  std::string fb = level2.is_object() ? level2.value("full_book", "") : "";
  bool confirmed = (turn == "both" || turn == "one") && fb.rfind("buyers", 0) == 0;
  out.extra["spike"] = json{{"start", today[sp.start].date + " " + hhmm(today[sp.start].start)}, {"age_min", age},
                            {"run_pct", std::round(run * 1000) / 10}, {"off_high_pct", std::round(off * 1000) / 10},
                            {"volume_x", std::round(volr * 10) / 10}};
  if(isnum(si)) out.extra["spike"]["short_pct_float"] = std::round(si * 1000) / 10;
  if(isnum(cover)) out.extra["spike"]["shorts_traded_x"] = std::round(cover * 10) / 10;
  const json *cs = cell_for(m, f, [](const json &x) { return x.contains("squeeze") && x["squeeze"].is_number(); }, key);
  out.extra["p_squeeze"] = cs ? json((*cs)["squeeze"].get<double>()) : json(nullptr);    // a high 10%+ over the spike high within 4 h
  json opt = options_of(data, sym, day, now_min);
  out.extra["options"] = opt;
  if(opt.is_object()) out.extra["options_lean"] = option_lean(opt, si);
  out.extra["cell"] = first_key;
  out.extra["cell_spikes"] = c0.value("spikes", 0);
  out.extra["rebound_confirmed"] = level2.is_null() ? json("no Level 2 read") : json(confirmed);
  return true;
}

} // namespace cone

#endif
