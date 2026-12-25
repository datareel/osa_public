// SPDX-License-Identifier: GPL-3.0-or-later
#include "premium_list.h"

#include <algorithm>
#include <cmath>
#include <filesystem>

#include "calendar.h"

namespace osa::lists {

namespace fs = std::filesystem;

namespace {
J opt(const Opt &o) { return o ? J(*o) : J(); }
Opt opt_from(const J &row, const char *k) {
  if(row.contains(k) && row[k].is_number()) return row[k].get<double>();
  return std::nullopt;
}
bool has(const std::vector<std::string> &v, const std::string &t) { return std::find(v.begin(), v.end(), t) != v.end(); }
std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
  return o;
}
}  // namespace

Universe universe_from_csv(const std::string &snapshot, const std::string &csv_text) {
  Universe u;
  u.snapshot = snapshot;
  Csv t = parse_csv(csv_text);
  if(t.rows.empty()) return u;
  u.have = true;
  int tc = t.col("Ticker"), pc = t.col("Price"), ac = t.col("ATR"), vc = t.col("Avg_Volume"), mc = t.col("Market_Cap");
  auto num = [&](size_t r, int c) -> Opt {
    double x;
    if(c >= 0 && parse_float_text(t.cell(r, c), x)) return x;
    return std::nullopt;
  };
  for(size_t r = 0; r < t.rows.size(); r++)
    u.rows.push_back({ascii_upper(py_strip(t.cell(r, tc))), num(r, pc), num(r, ac), num(r, vc), num(r, mc)});
  return u;
}

// a run that finished: the old OSA's driver wrote out/lists.json; osa_prod's gather writes gather.json last (no "error": the
// inputs are whole). A438 (H12): only the old OSA's form was taken, so the list stayed on the old OSA's last run of 12/18
static bool run_finished(const fs::path &run) {
  std::error_code ec;
  if(fs::exists(run / "out" / "lists.json", ec)) return true;
  std::string text;
  if(!read_text((run / "gather.json").string(), text)) return false;
  J g = J::parse(text, nullptr, false);
  return !g.is_discarded() && g.is_object() && !g.contains("error");
}

long universe_age_days(const Universe &u, const std::string &today) {
  cal::Date a, b;
  if(u.snapshot.size() < 8 || !cal::parse_date(u.snapshot.substr(0, 4) + "-" + u.snapshot.substr(4, 2) + "-" + u.snapshot.substr(6, 2), a) ||
     !cal::parse_date(today, b))
    return -1;
  return cal::days_from_civil(b) - cal::days_from_civil(a);
}

Universe read_universe(const std::string &osa_data) {
  fs::path dir = fs::path(osa_data) / "var" / "osa_sip_run_cpp" / "driver";
  std::vector<std::string> runs;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec))
    if(e.is_directory(ec) && fs::exists(e.path() / "inputs" / "universe.csv", ec) && run_finished(e.path()))
      runs.push_back(e.path().filename().string());
  Universe u;
  if(runs.empty()) return u;
  std::sort(runs.begin(), runs.end());
  std::string text;
  if(!read_text((dir / runs.back() / "inputs" / "universe.csv").string(), text)) { u.snapshot = runs.back(); return u; }
  return universe_from_csv(runs.back(), text);
}

std::vector<Candidate> premium_candidates(const ListsConfig &cfg, const Universe &u,
                                          const std::map<std::string, ProfileRow> &profile) {
  std::vector<Candidate> found;   // the universe stocks that pass the premium numbers on the screen, first-seen order
  if(u.have)
    for(auto &r : u.rows) {
      if(r.ticker.empty() || !r.price || !r.atr || !r.avg_volume) continue;
      if(*r.price >= cfg.premium_min_price && *r.atr >= cfg.premium_min_atr_usd &&
         *r.avg_volume * *r.price >= cfg.premium_min_dollar_volume && (!r.market_cap || *r.market_cap >= cfg.premium_min_market_cap)) {
        auto it = std::find_if(found.begin(), found.end(), [&](const Candidate &c) { return c.ticker == r.ticker; });
        if(it == found.end()) found.push_back({r.ticker, r.market_cap});
        else it->market_cap = r.market_cap;   // a repeated ticker keeps its place, its last cap
      }
    }
  std::vector<std::string> order = cfg.premium_seed;
  order.insert(order.end(), cfg.premium_allowlist.begin(), cfg.premium_allowlist.end());
  for(auto &c : found) order.push_back(c.ticker);
  std::vector<Candidate> out;
  for(auto &t : order) {
    if(std::any_of(out.begin(), out.end(), [&](const Candidate &c) { return c.ticker == t; }) || has(cfg.premium_denylist, t) ||
       has(cfg.etf_pool_3x, t))
      continue;
    auto fi = std::find_if(found.begin(), found.end(), [&](const Candidate &c) { return c.ticker == t; });
    if(fi != found.end()) out.push_back(*fi);
    else {
      auto pi = profile.find(t);
      out.push_back({t, pi == profile.end() ? Opt() : pi->second.market_cap});
    }
  }
  return out;
}

PremiumMetrics premium_metrics(const std::vector<DailyBar> &all, long atr_days, long volume_days) {
  std::vector<DailyBar> bars;
  for(auto &b : all)
    if(std::isfinite(b.o) && std::isfinite(b.h) && std::isfinite(b.l) && std::isfinite(b.c) && std::isfinite(b.v)) bars.push_back(b);
  PremiumMetrics m;
  if(bars.size() < 2) return m;
  std::vector<double> tr;
  for(size_t i = 1; i < bars.size(); i++) {
    double pc = bars[i - 1].c;
    tr.push_back(std::max(bars[i].h, pc) - std::min(bars[i].l, pc));
  }
  m.sessions = (long)tr.size();
  m.last_close = bars.back().c;
  m.last_day = bars.back().day;
  size_t r0 = tr.size() > (size_t)atr_days ? tr.size() - (size_t)atr_days : 0;
  std::vector<double> recent(tr.begin() + (long)r0, tr.end());
  m.atr_usd = py_fsum(recent) / (double)recent.size();
  if(*m.last_close > 0) m.atr_pct = *m.atr_usd / *m.last_close * 100;
  size_t v0 = bars.size() > (size_t)volume_days ? bars.size() - (size_t)volume_days : 0;
  std::vector<double> dv;
  for(size_t i = v0; i < bars.size(); i++) dv.push_back(bars[i].c * bars[i].v);
  m.dollar_volume = py_fsum(dv) / (double)dv.size();
  return m;
}

PremiumMetrics premium_metrics_from_json(const J &row) {
  PremiumMetrics m;
  m.sessions = row.value("sessions", 0L);
  m.last_close = opt_from(row, "last_close");
  m.atr_usd = opt_from(row, "atr_usd");
  m.atr_pct = opt_from(row, "atr_pct");
  m.dollar_volume = opt_from(row, "dollar_volume");
  m.last_day = row.value("last_day", std::string());
  return m;
}

namespace {
// premium_policy.misses: why a candidate is not on the list ("" = it passes)
std::vector<std::string> misses(const ListsConfig &cfg, const PremiumMetrics &m, const Opt &cap) {
  if(m.sessions < cfg.premium_atr_days)
    return {std::to_string(m.sessions) + " sessions of bars (needs " + std::to_string(cfg.premium_atr_days) + ")"};
  std::vector<std::string> why;
  struct K { const Opt *v; double floor; const char *label; };
  for(const K &k : {K{&m.last_close, cfg.premium_min_price, "price"}, K{&m.atr_usd, cfg.premium_min_atr_usd, "ATR $"},
                    K{&m.dollar_volume, cfg.premium_min_dollar_volume, "dollar volume"}})
    if(!*k.v || **k.v < k.floor)
      why.push_back(std::string(k.label) + " " + (*k.v ? py_float(py_round2(**k.v)) : std::string("None")) + " under " +
                    fmt("%g", k.floor));
  if(cap && *cap < cfg.premium_min_market_cap)
    why.push_back("market cap " + fmt("%.1f", *cap / 1e9) + "B under " + fmt("%g", cfg.premium_min_market_cap / 1e9) + "B");
  return why;
}
}  // namespace

J build_premium_doc(const ListsConfig &cfg, const PremiumInputs &in) {
  struct Row {
    Candidate c;
    PremiumMetrics m;
    bool seed = false, in_ = false;
    long rank = 0;
    std::string why;
  };
  std::vector<Row> rows;
  std::vector<size_t> passing;
  for(auto &c : in.candidates) {
    Row r;
    r.c = c;
    auto mi = in.metrics.find(c.ticker);
    if(mi != in.metrics.end()) r.m = mi->second;
    r.seed = has(cfg.premium_seed, c.ticker);
    auto w = misses(cfg, r.m, c.market_cap);
    r.why = join(w, "; ");
    if(w.empty()) passing.push_back(rows.size());
    rows.push_back(r);
  }
  // seeds first, then by ATR % (highest first), then by ticker
  std::stable_sort(passing.begin(), passing.end(), [&](size_t a, size_t b) {
    const Row &x = rows[a], &y = rows[b];
    double ax = -(x.m.atr_pct && *x.m.atr_pct != 0 ? *x.m.atr_pct : 0.0);
    double ay = -(y.m.atr_pct && *y.m.atr_pct != 0 ? *y.m.atr_pct : 0.0);
    if(x.seed != y.seed) return x.seed;
    if(ax != ay) return ax < ay;
    return x.c.ticker < y.c.ticker;
  });
  J selected = J::array();
  long i = 0;
  for(size_t k : passing) {
    Row &r = rows[k];
    r.rank = ++i;
    if((long)selected.size() >= cfg.premium_max) {
      r.why = "rank " + std::to_string(i) + ": no room under premium_max " + std::to_string(cfg.premium_max);
      continue;
    }
    if(!r.m.atr_pct) {   // a close of 0 passes no price floor, so a passing row always has its ATR %
      r.why = "no ATR %";
      continue;
    }
    selected.push_back(r.c.ticker);
    r.in_ = true;
    r.why = std::string(r.seed ? "seed, " : "") + "ATR $" + fmt("%.2f", *r.m.atr_usd) + " (" + fmt("%.1f", *r.m.atr_pct) +
            "%), close " + fmt("%.2f", *r.m.last_close) + ", $" + commas0(*r.m.dollar_volume / 1e6) + "M a day";
  }
  J stocks = J::object();
  for(auto &r : rows)
    stocks[r.c.ticker] = J{{"sessions", r.m.sessions},   {"last_close", opt(r.m.last_close)},
                           {"last_day", r.m.last_day},   {"atr_usd", opt(r.m.atr_usd)},
                           {"atr_pct", opt(r.m.atr_pct)}, {"dollar_volume", opt(r.m.dollar_volume)},
                           {"seed", r.seed},              {"market_cap", opt(r.c.market_cap)},
                           {"in", r.in_},                 {"rank", r.rank ? J(r.rank) : J()},
                           {"why", r.why}};
  return J{{"version", 1},
           {"generated", in.generated},
           {"generated_epoch", in.generated_epoch},
           {"source", in.source + "; universe " + (in.snapshot.empty() ? std::string("none") : in.snapshot)},
           {"params", cfg.premium_params()},
           {"selected", selected},
           {"stocks", stocks}};
}

std::string premium_file_text(const J &doc) { return py_dumps(doc, 1) + "\n"; }

std::string period_first_day(const std::string &today, long sessions_needed) {
  long months = std::max(1L, (sessions_needed * 7) / 5 / 30 + 1);
  cal::Date d;
  if(!cal::parse_date(today, d)) return "";
  long total = d.y * 12L + (d.m - 1) - months;
  int ny = (int)(total / 12), nm = (int)(total % 12) + 1;
  static const int mdays[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  int lim = mdays[nm - 1] + ((nm == 2 && ((ny % 4 == 0 && ny % 100 != 0) || ny % 400 == 0)) ? 1 : 0);
  cal::Date first{ny, nm, std::min(d.d, lim)};
  return cal::iso(cal::civil_from_days(cal::days_from_civil(first) - 1));
}

}  // namespace osa::lists
