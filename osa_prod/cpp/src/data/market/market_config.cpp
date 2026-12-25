// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_config.h"

#include <algorithm>
#include <cmath>
#include <functional>
#include <regex>

#include "market_bars.h"
#include "sources/sources.h"

namespace osa::market {

namespace {
template <class T>
struct Field {
  const char *name;
  std::function<std::string(const J &, T &)> set;   // "" when applied, else why not
};

std::function<std::string(const J &, int &)> integer(long lo, long hi) {
  return [lo, hi](const J &v, int &out) -> std::string {
    if(!v.is_number_integer()) return "must be a whole number";
    long long d = v.get<long long>();
    if(d < lo || d > hi) return "must be between " + std::to_string(lo) + " and " + std::to_string(hi);
    out = static_cast<int>(d);
    return "";
  };
}
std::string boolean(const J &v, bool &out) {
  if(!v.is_boolean()) return "must be true or false";
  out = v.get<bool>();
  return "";
}
std::function<std::string(const J &, double &)> number(double lo, double hi) {
  return [lo, hi](const J &v, double &out) -> std::string {
    if(!v.is_number()) return "must be a number";
    double d = v.get<double>();
    if(!std::isfinite(d) || d < lo || d > hi) return "must be between " + J(lo).dump() + " and " + J(hi).dump();
    out = d;
    return "";
  };
}
std::function<std::string(const J &, std::string &)> pattern(const char *re) {
  return [re](const J &v, std::string &out) -> std::string {
    if(!v.is_string() || !std::regex_match(v.get<std::string>(), std::regex(re))) return std::string("must match ") + re;
    out = v.get<std::string>();
    return "";
  };
}
std::string symbol_list(const J &v, std::vector<std::string> &out) {
  if(!v.is_array()) return "must be a list of tickers";
  std::vector<std::string> s;
  for(const auto &x : v) {
    if(!x.is_string() || !valid_symbol(x.get<std::string>())) return "must be a list of tickers";
    s.push_back(x.get<std::string>());
  }
  out = s;
  return "";
}
std::string chain_list(const J &v, std::vector<std::string> &out) {
  if(!v.is_array() || v.empty()) return "must be a non-empty list of bar sources";
  const auto &known = sources::bar_source_names();
  std::vector<std::string> s;
  for(const auto &x : v) {
    if(!x.is_string() || std::find(known.begin(), known.end(), x.get<std::string>()) == known.end())
      return "unknown bar source (known: alpaca_sip, alpaca_iex)";
    s.push_back(x.get<std::string>());
  }
  out = s;
  return "";
}

const std::vector<Field<FeedConfig>> &feed_fields() {
  static const std::vector<Field<FeedConfig>> f = {
      {"every_sec", [](const J &v, FeedConfig &c) { return integer(15, 3600)(v, c.every_sec); }},
      {"recent_days", [](const J &v, FeedConfig &c) { return integer(1, 30)(v, c.recent_days); }},
      {"history_period", [](const J &v, FeedConfig &c) { return pattern("^[0-9]{1,2}(d|wk|mo|y)$")(v, c.history_period); }},
      {"prior_period", [](const J &v, FeedConfig &c) { return pattern("^[0-9]{1,2}d$")(v, c.prior_period); }},
      {"index_symbols", [](const J &v, FeedConfig &c) { return symbol_list(v, c.index_symbols); }},
      {"bars_chain", [](const J &v, FeedConfig &c) { return chain_list(v, c.bars_chain); }},
      {"bars1m_keep_days", [](const J &v, FeedConfig &c) { return integer(3, 365)(v, c.bars1m_keep_days); }},
      {"sip_cache", [](const J &v, FeedConfig &c) { return boolean(v, c.sip_cache); }},
      {"sip_cache_symbols", [](const J &v, FeedConfig &c) { return pattern("^(candidates|listed)$")(v, c.sip_cache_symbols); }},
      {"htf_refresh_sec", [](const J &v, FeedConfig &c) { return integer(0, 86400)(v, c.htf_refresh_sec); }},
      {"alert_after_failed_polls", [](const J &v, FeedConfig &c) { return integer(1, 100)(v, c.alert_after_failed_polls); }},
  };
  return f;
}
const std::vector<Field<QuotesConfig>> &quote_fields() {
  static const std::vector<Field<QuotesConfig>> f = {
      {"band_pad", [](const J &v, QuotesConfig &c) { return number(0.0, 1.0)(v, c.band_pad); }},
      {"keep_days", [](const J &v, QuotesConfig &c) { return integer(1, 365)(v, c.keep_days); }},
      {"avg_volume_filter", [](const J &v, QuotesConfig &c) { return pattern("^(sh_avgvol_[a-z0-9]+)?$")(v, c.avg_volume_filter); }},
      {"retries", [](const J &v, QuotesConfig &c) { return integer(0, 5)(v, c.retries); }},
  };
  return f;
}

const std::vector<Field<GainersSettings>> &gainer_fields() {
  static const std::vector<Field<GainersSettings>> f = {
      {"pool", [](const J &v, GainersSettings &c) { return integer(0, 1000)(v, c.pool); }},
      {"pool_min_price", [](const J &v, GainersSettings &c) { return number(0, 10000)(v, c.pool_min_price); }},
      {"pool_min_dollar_volume", [](const J &v, GainersSettings &c) { return number(0, 1e12)(v, c.pool_min_dollar_volume); }},
  };
  return f;
}

const std::vector<Field<TamOptionsConfig>> &tam_option_fields() {
  static const std::vector<Field<TamOptionsConfig>> f = {
      {"max_symbols", [](const J &v, TamOptionsConfig &c) { return integer(1, 2000)(v, c.max_symbols); }},
      {"rate_per_min", [](const J &v, TamOptionsConfig &c) { return integer(1, 200)(v, c.rate_per_min); }},
      {"connect_timeout_sec", [](const J &v, TamOptionsConfig &c) { return integer(1, 60)(v, c.connect_timeout_sec); }},
      {"request_timeout_sec", [](const J &v, TamOptionsConfig &c) { return integer(5, 120)(v, c.request_timeout_sec); }},
      {"max_retries", [](const J &v, TamOptionsConfig &c) { return integer(0, 10)(v, c.max_retries); }},
      {"backoff_base_sec", [](const J &v, TamOptionsConfig &c) { return integer(1, 300)(v, c.backoff_base_sec); }},
      {"backoff_cap_sec", [](const J &v, TamOptionsConfig &c) { return integer(1, 900)(v, c.backoff_cap_sec); }},
      {"max_pages", [](const J &v, TamOptionsConfig &c) { return integer(1, 200)(v, c.max_pages); }},
      {"snapshot_feed", [](const J &v, TamOptionsConfig &c) { return pattern("^(paid|indicative|none)$")(v, c.snapshot_feed); }},
  };
  return f;
}

bool looks_like_credential(const std::string &k) {
  static const std::regex re("(key|secret|token|auth|password|passwd)", std::regex::icase);
  return std::regex_search(k, re);
}

template <class T>
bool apply(const J &obj, const std::vector<Field<T>> &fields, const std::string &where, T &out, std::string &why) {
  if(!obj.is_object()) {
    why = where + " must be an object";
    return false;
  }
  T tmp = out;
  for(auto it = obj.begin(); it != obj.end(); ++it) {
    if(looks_like_credential(it.key())) {
      why = where + "." + it.key() + ": keys never go in a config file (the key store only)";
      return false;
    }
    auto f = std::find_if(fields.begin(), fields.end(), [&](const Field<T> &x) { return it.key() == x.name; });
    if(f == fields.end()) {
      why = where + "." + it.key() + ": unknown setting";
      return false;
    }
    std::string e = f->set(it.value(), tmp);
    if(!e.empty()) {
      why = where + "." + it.key() + ": " + e;
      return false;
    }
  }
  out = tmp;
  return true;
}
}  // namespace

bool parse_config(const J &j, MarketConfig &out, std::string &why) {
  if(!j.is_object()) {
    why = "the market config must be an object";
    return false;
  }
  MarketConfig tmp;
  for(auto it = j.begin(); it != j.end(); ++it) {
    if(it.key() == "feed") {
      if(!apply(it.value(), feed_fields(), "feed", tmp.feed, why)) return false;
    } else if(it.key() == "quotes") {
      if(!apply(it.value(), quote_fields(), "quotes", tmp.quotes, why)) return false;
    } else if(it.key() == "tam_options") {
      if(!apply(it.value(), tam_option_fields(), "tam_options", tmp.tam_options, why)) return false;
      if(tmp.tam_options.backoff_cap_sec < tmp.tam_options.backoff_base_sec) {
        why = "tam_options.backoff_cap_sec: must not be below backoff_base_sec";
        return false;
      }
    } else if(it.key() == "gainers") {   // A278
      if(!apply(it.value(), gainer_fields(), "gainers", tmp.gainers, why)) return false;
    } else if(it.key() == "comment") {
      continue;
    } else {
      why = it.key() + ": unknown section (feed, quotes, tam_options, gainers)";
      return false;
    }
  }
  out = tmp;
  return true;
}

MarketConfig load_config(const std::string &prod_data, const std::string &repo_dir, std::string &why) {
  MarketConfig c;
  for(const std::string &p : {prod_data + "/etc/market.json", repo_dir + "/etc/market.json"}) {
    std::string text;
    if(!read_text(p, text)) continue;   // no file here: the next place
    J j = J::parse(text, nullptr, false);
    if(j.is_discarded()) why = p + ": not valid JSON (defaults used)";
    else if(!parse_config(j, c, why)) why = p + ": " + why + " (defaults used)";
    return c;
  }
  return c;
}

}  // namespace osa::market
