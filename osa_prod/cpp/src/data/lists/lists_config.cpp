// SPDX-License-Identifier: GPL-3.0-or-later
#include "lists_config.h"

#include <algorithm>
#include <cmath>
#include <functional>
#include <regex>

namespace osa::lists {

ListsConfig::ListsConfig() {
  etf_pool_3x = {"SOXL", "SOXS", "TECL", "TECS", "TQQQ", "SQQQ", "SPXL", "SPXS", "UPRO", "SPXU", "UDOW", "SDOW", "TNA",
                 "TZA",  "URTY", "SRTY", "LABU", "LABD", "FNGU", "FNGD", "BULZ", "BERZ", "GDXU", "GDXD", "YINN", "YANG",
                 "OILU", "OILD", "NRGU", "WTID", "FAS",  "FAZ",  "DPST", "EDC",  "EDZ",  "TMF",  "TMV",  "DRN",  "DRV",
                 "CURE", "PILL", "NAIL", "RETL", "KORU", "WEBL", "DFEN", "SHNY", "HIBS", "UTSL", "JETD"};
  premium_seed = {"PLTR", "ALAB", "NVDA", "AMD", "AVGO", "TSLA", "META", "MU", "SMCI", "ARM", "COIN", "MSTR"};
}

J ListsConfig::etf_params() const {
  return J{{"etf_add_to_run", etf_add_to_run},
           {"etf_allowlist", etf_allowlist},
           {"etf_denylist", etf_denylist},
           {"etf_lookback", etf_lookback},
           {"etf_max", etf_max},
           {"etf_max_age_hours", etf_max_age_hours},
           {"etf_min_atr_pct", etf_min_atr_pct},
           {"etf_min_avg_volume", etf_min_avg_volume},
           {"etf_min_dollar_volume", etf_min_dollar_volume},
           {"etf_min_intraday_range_pct", etf_min_intraday_range_pct},
           {"etf_norm_lookback", etf_norm_lookback},
           {"etf_pool_3x", etf_pool_3x}};
}

J ListsConfig::premium_params() const {
  return J{{"premium_allowlist", premium_allowlist},
           {"premium_atr_days", premium_atr_days},
           {"premium_denylist", premium_denylist},
           {"premium_max", premium_max},
           {"premium_max_age_hours", premium_max_age_hours},
           {"premium_min_atr_usd", premium_min_atr_usd},
           {"premium_min_dollar_volume", premium_min_dollar_volume},
           {"premium_min_market_cap", premium_min_market_cap},
           {"premium_min_price", premium_min_price},
           {"premium_seed", premium_seed},
           {"premium_volume_days", premium_volume_days}};
}

namespace {

struct Field {
  const char *name;
  std::function<std::string(const J &, ListsConfig &)> set;   // "" when applied, else why not
};

std::function<std::string(const J &, ListsConfig &)> whole(long ListsConfig::*m, long lo, long hi) {
  return [m, lo, hi](const J &v, ListsConfig &c) -> std::string {
    if(!v.is_number_integer()) return "must be a whole number";
    long x = v.get<long>();
    if(x < lo || x > hi) return "must be between " + std::to_string(lo) + " and " + std::to_string(hi);
    c.*m = x;
    return "";
  };
}

std::function<std::string(const J &, ListsConfig &)> real(double ListsConfig::*m, double lo, double hi) {
  return [m, lo, hi](const J &v, ListsConfig &c) -> std::string {
    if(!v.is_number()) return "must be a number";
    double x = v.get<double>();
    if(!std::isfinite(x) || x < lo || x > hi) return "must be between " + J(lo).dump() + " and " + J(hi).dump();
    c.*m = x;
    return "";
  };
}

std::function<std::string(const J &, ListsConfig &)> flag(bool ListsConfig::*m) {
  return [m](const J &v, ListsConfig &c) -> std::string {
    if(!v.is_boolean()) return "must be true or false";
    c.*m = v.get<bool>();
    return "";
  };
}

std::function<std::string(const J &, ListsConfig &)> tickers(std::vector<std::string> ListsConfig::*m) {
  return [m](const J &v, ListsConfig &c) -> std::string {
    static const std::regex re("[A-Z][A-Z0-9.]{0,9}");
    if(!v.is_array()) return "must be a list of tickers";
    std::vector<std::string> out;
    for(auto &x : v) {
      if(!x.is_string() || !std::regex_match(x.get<std::string>(), re)) return "must be a list of upper-case tickers";
      out.push_back(x.get<std::string>());
    }
    c.*m = out;
    return "";
  };
}

std::function<std::string(const J &, ListsConfig &)> record(std::string ListsConfig::*m) {
  return [m](const J &v, ListsConfig &c) -> std::string {
    static const std::regex re("[a-z0-9_]+/[a-z0-9_]+");
    if(!v.is_string() || !std::regex_match(v.get<std::string>(), re)) return "must be a key store record name like lists/alpaca";
    c.*m = v.get<std::string>();
    return "";
  };
}

const std::vector<Field> &fields() {
  using C = ListsConfig;
  static const std::vector<Field> f = {
      {"etf_pool_3x", tickers(&C::etf_pool_3x)},
      {"etf_allowlist", tickers(&C::etf_allowlist)},
      {"etf_denylist", tickers(&C::etf_denylist)},
      {"etf_lookback", whole(&C::etf_lookback, 2, 250)},
      {"etf_norm_lookback", whole(&C::etf_norm_lookback, 2, 250)},
      {"etf_max", whole(&C::etf_max, 0, 50)},
      {"etf_max_age_hours", whole(&C::etf_max_age_hours, 1, 240)},
      {"etf_min_atr_pct", real(&C::etf_min_atr_pct, 0, 100)},
      {"etf_min_intraday_range_pct", real(&C::etf_min_intraday_range_pct, 0, 100)},
      {"etf_min_avg_volume", whole(&C::etf_min_avg_volume, 0, 10000000000L)},
      {"etf_min_dollar_volume", whole(&C::etf_min_dollar_volume, 0, 1000000000000L)},
      {"etf_add_to_run", flag(&C::etf_add_to_run)},
      {"premium_seed", tickers(&C::premium_seed)},
      {"premium_allowlist", tickers(&C::premium_allowlist)},
      {"premium_denylist", tickers(&C::premium_denylist)},
      {"premium_max", whole(&C::premium_max, 0, 200)},
      {"premium_atr_days", whole(&C::premium_atr_days, 1, 250)},
      {"premium_volume_days", whole(&C::premium_volume_days, 1, 250)},
      {"premium_min_price", real(&C::premium_min_price, 0, 100000)},
      {"premium_min_atr_usd", real(&C::premium_min_atr_usd, 0, 10000)},
      {"premium_min_dollar_volume", real(&C::premium_min_dollar_volume, 0, 1e13)},
      {"premium_min_market_cap", real(&C::premium_min_market_cap, 0, 1e14)},
      {"premium_max_age_hours", real(&C::premium_max_age_hours, 1, 720)},
      {"asset_names_min", whole(&C::asset_names_min, 1, 100000)},
      {"night_news_min_price", real(&C::night_news_min_price, 0, 100000)},
      {"night_min_price", real(&C::night_min_price, 0, 100000)},
      {"night_top", whole(&C::night_top, 0, 100)},
      {"night_tech_gate", flag(&C::night_tech_gate)},
      {"night_max_adr", real(&C::night_max_adr, 0, 100)},
      {"night_max_rsi", real(&C::night_max_rsi, 0, 100)},
      {"night_min_hold", real(&C::night_min_hold, 0, 1)},
      {"night_low_slack", real(&C::night_low_slack, 0, 1)},
      {"night_min_bars", whole(&C::night_min_bars, 1, 1000)},
      {"night_min_data", whole(&C::night_min_data, 0, 7)},
      {"alpaca_key_record", record(&C::alpaca_key_record)},
  };
  return f;
}

bool looks_like_credential(const std::string &k) {
  static const std::regex re("(key|secret|token|password|passwd)", std::regex::icase);
  return std::regex_search(k, re) && k != "alpaca_key_record";
}

}  // namespace

bool parse_lists_config(const J &obj, ListsConfig &out, std::string &why) {
  if(!obj.is_object()) { why = "lists.json is not a JSON object"; return false; }
  ListsConfig c;
  for(auto it = obj.begin(); it != obj.end(); ++it) {
    const std::string &k = it.key();
    if(!k.empty() && k[0] == '_') continue;   // "_comment" and the like
    if(looks_like_credential(k)) { why = k + ": credentials never go in lists.json (the key store holds them)"; return false; }
    auto f = std::find_if(fields().begin(), fields().end(), [&](const Field &x) { return k == x.name; });
    if(f == fields().end()) { why = k + ": unknown key"; return false; }
    std::string bad = f->set(it.value(), c);
    if(!bad.empty()) { why = k + ": " + bad; return false; }
  }
  out = c;
  return true;
}

bool load_lists_config(const std::string &prod_data, ListsConfig &out, std::string &why) {
  std::string path = prod_data + "/etc/lists.json", text;
  if(!read_text(path, text)) { out = ListsConfig(); return true; }
  J obj = J::parse(text, nullptr, false);
  if(obj.is_discarded()) { why = path + ": not JSON"; return false; }
  if(!parse_lists_config(obj, out, why)) { why = path + ": " + why; return false; }
  return true;
}

}  // namespace osa::lists
