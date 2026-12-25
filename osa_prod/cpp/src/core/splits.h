// SPDX-License-Identifier: GPL-3.0-or-later
// splits.h: stock splits (CHANGELOG A433). The file <osa_data>/market/splits.json (schema splits/1, written by
// `osa_services market splits`, cpp/src/data/market/market_splits.h) and the arithmetic a holder needs: on the ex date a
// position of q shares becomes q x new / old shares, every price of its plan is divided by the same ratio, and what it
// cost does not change. The hold book (hold_book.cpp apply_splits) and the plan runs (data/hold/hold_run.cpp) use it.
#ifndef OSA_CORE_SPLITS_H
#define OSA_CORE_SPLITS_H

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

struct Split {
  std::string symbol, ex_date;       // ex_date YYYY-MM-DD: the first day the stock trades at the new price
  double new_rate = 0, old_rate = 0; // new_rate shares for old_rate shares (4 for 1; a reverse split 1 for 10)
  double ratio() const { return old_rate > 0 ? new_rate / old_rate : 0; }
  // a ratio no real split has is a data error, never applied
  bool ok() const {
    double r = ratio();
    return !symbol.empty() && ex_date.size() == 10 && std::isfinite(r) && r >= 0.0001 && r <= 10000 && std::fabs(r - 1) > 1e-9;
  }
};

inline std::string splits_path(const std::string &osa_data) { return osa_data + "/market/splits.json"; }

inline J split_json(const Split &s) {
  return J{{"symbol", s.symbol}, {"ex_date", s.ex_date}, {"new_rate", s.new_rate}, {"old_rate", s.old_rate}};
}

// The usable splits of a list of split_json objects, oldest ex date first, one a symbol and day
inline std::vector<Split> parse_splits(const J &list) {
  std::vector<Split> out;
  if(!list.is_array()) return out;
  for(const J &x : list) {
    if(!x.is_object() || !x.contains("symbol") || !x["symbol"].is_string() || !x.contains("ex_date") || !x["ex_date"].is_string() ||
       !x.contains("new_rate") || !x["new_rate"].is_number() || !x.contains("old_rate") || !x["old_rate"].is_number())
      continue;
    Split s{x["symbol"].get<std::string>(), x["ex_date"].get<std::string>(), x["new_rate"].get<double>(), x["old_rate"].get<double>()};
    if(s.ok()) out.push_back(s);
  }
  std::stable_sort(out.begin(), out.end(), [](const Split &a, const Split &b) {
    return a.ex_date != b.ex_date ? a.ex_date < b.ex_date : a.symbol < b.symbol;
  });
  out.erase(std::unique(out.begin(), out.end(), [](const Split &a, const Split &b) { return a.symbol == b.symbol && a.ex_date == b.ex_date; }),
            out.end());
  return out;
}

// false (with why) when the file is missing or is not a splits/1 file
inline bool load_splits(const std::string &path, std::vector<Split> &out, std::string *why = nullptr) {
  J j;
  out.clear();
  if(!read_json(path, j, why)) return false;
  if(!j.is_object() || !j.contains("schema") || j["schema"] != "splits/1" || !j.contains("splits")) {
    if(why) *why = path + ": not a splits/1 file";
    return false;
  }
  out = parse_splits(j["splits"]);
  return true;
}

// A439: cash dividends, in the same file ("dividends": [{"symbol", "ex_date", "rate"}], dollars a share). Who held the
// stock before the ex date is paid
struct Dividend {
  std::string symbol, ex_date;
  double rate = 0;
};
inline J dividend_json(const Dividend &d) { return J{{"symbol", d.symbol}, {"ex_date", d.ex_date}, {"rate", d.rate}}; }
// the usable rows, oldest first; two payments of one day (a special with the regular one) are one sum
inline std::vector<Dividend> parse_dividends(const J &list) {
  std::vector<Dividend> out;
  if(!list.is_array()) return out;
  for(const J &x : list) {
    if(!x.is_object() || !x.contains("symbol") || !x["symbol"].is_string() || !x.contains("ex_date") || !x["ex_date"].is_string() ||
       !x.contains("rate") || !x["rate"].is_number())
      continue;
    Dividend d{x["symbol"].get<std::string>(), x["ex_date"].get<std::string>(), x["rate"].get<double>()};
    if(d.symbol.empty() || d.ex_date.size() != 10 || !std::isfinite(d.rate) || d.rate <= 0 || d.rate > 10000) continue;
    auto same = std::find_if(out.begin(), out.end(), [&](const Dividend &o) { return o.symbol == d.symbol && o.ex_date == d.ex_date; });
    if(same == out.end()) out.push_back(d);
    else same->rate += d.rate;
  }
  std::stable_sort(out.begin(), out.end(), [](const Dividend &a, const Dividend &b) {
    return a.ex_date != b.ex_date ? a.ex_date < b.ex_date : a.symbol < b.symbol;
  });
  return out;
}
inline bool load_dividends(const std::string &path, std::vector<Dividend> &out) {
  J j;
  out.clear();
  if(!read_json(path, j) || !j.is_object() || !j.contains("schema") || j["schema"] != "splits/1" || !j.contains("dividends")) return false;
  out = parse_dividends(j["dividends"]);
  return true;
}

// a price of before the split at the new scale (0 stays 0: no price)
inline double split_price(double p, const Split &s) { return p * s.old_rate / s.new_rate; }
inline Px split_px(Px p, const Split &s) { return static_cast<Px>(std::llround(split_price(static_cast<double>(p), s))); }
// the whole shares after the split; frac: the part of a new share left over (paid in cash)
inline Qty split_qty(Qty q, const Split &s, double *frac = nullptr) {
  double v = static_cast<double>(q) * s.new_rate / s.old_rate;
  double whole = std::floor(v + 1e-6);
  if(frac) *frac = std::max(0.0, v - whole) < 1e-6 ? 0.0 : v - whole;
  return static_cast<Qty>(whole);
}
// true when price is at the scale from before the split, judged against a known price of before it (the nearer one by
// ratio): a bar provider may adjust its history hours after the ex date begins
inline bool before_split_scale(double price, double known_before, const Split &s) {
  if(!(price > 0) || !(known_before > 0)) return false;
  return std::fabs(std::log(price / known_before)) < std::fabs(std::log(price / split_price(known_before, s)));
}

}  // namespace osa

#endif
