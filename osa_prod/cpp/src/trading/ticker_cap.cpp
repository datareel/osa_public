// SPDX-License-Identifier: GPL-3.0-or-later
#include "ticker_cap.h"

#include <filesystem>

namespace osa {

const char *ticker_cap_mode_name(TickerCapMode m) {
  switch(m) {
    case TickerCapMode::Off: return "off";
    case TickerCapMode::Enforce: return "enforce";
    default: return "shadow";
  }
}

bool load_ticker_cap(const J &j, TickerCapSettings &s, std::vector<std::string> &errors) {
  size_t before = errors.size();
  if(!j.is_object()) {
    errors.push_back("ticker_cap.json must be a JSON object");
    return false;
  }
  TickerCapSettings n;
  for(auto it = j.begin(); it != j.end(); ++it) {
    const std::string &k = it.key();
    const J &v = it.value();
    if(k == "description") continue;
    if(k == "mode") {
      std::string m = v.is_string() ? v.get<std::string>() : "";
      if(m == "off") n.mode = TickerCapMode::Off;
      else if(m == "shadow") n.mode = TickerCapMode::Shadow;
      else if(m == "enforce") n.mode = TickerCapMode::Enforce;
      else errors.push_back("mode: must be off, shadow or enforce");
    } else if(k == "max_dollars_per_ticker") {
      if(!v.is_number() || v.get<double>() < 0 || v.get<double>() > 10000000) errors.push_back("max_dollars_per_ticker: a number from 0 to 10000000");
      else n.max_dollars_per_ticker = v.get<double>();
    } else if(k == "max_cores_per_ticker") {
      if(!v.is_number_integer() || v.get<long long>() < 0 || v.get<long long>() > 100) errors.push_back("max_cores_per_ticker: a whole number from 0 to 100");
      else n.max_cores_per_ticker = v.get<int>();
    } else {
      errors.push_back("unknown key \"" + k + "\"");
    }
  }
  if(errors.size() != before) return false;
  s = n;
  return true;
}

J ticker_cap_json(const TickerCapSettings &s) {
  return J{{"mode", ticker_cap_mode_name(s.mode)}, {"max_dollars_per_ticker", s.max_dollars_per_ticker},
           {"max_cores_per_ticker", s.max_cores_per_ticker}};
}

std::string ticker_cap_path(const std::string &prod_data, const std::string &repo) {
  std::error_code ec;
  std::string own = (std::filesystem::path(prod_data) / "etc/ticker_cap.json").string();
  if(!prod_data.empty() && std::filesystem::exists(own, ec)) return own;
  return (std::filesystem::path(repo) / "etc/ticker_cap.json").string();
}

bool TickerCapFile::reload(TickerCapSettings &s) {
  std::string text;
  if(!read_text(path_, text)) text.clear();
  if(text == seen_) return false;
  seen_ = text;
  if(text.empty()) {   // no file: the defaults
    error_.clear();
    s = TickerCapSettings();
    return true;
  }
  J j = J::parse(text, nullptr, false);
  std::vector<std::string> errs;
  TickerCapSettings next;
  if(j.is_discarded()) errs.push_back("ticker_cap.json is not valid JSON");
  else load_ticker_cap(j, next, errs);
  if(!errs.empty()) {
    error_.clear();
    for(const auto &e : errs) error_ += (error_.empty() ? "" : "; ") + e;
    error_ += " (keeps the last good ticker cap settings)";
    return false;
  }
  error_.clear();
  s = next;
  return true;
}

J TickerHolders::to_json() const { return J{{"dollars", dollars}, {"cores", cores}}; }

TickerHolders TickerHolders::from_json(const J &j) {
  TickerHolders h;
  if(!j.is_object()) return h;
  if(j.contains("dollars") && j["dollars"].is_number_integer()) h.dollars = j["dollars"].get<Money>();
  if(j.contains("cores") && j["cores"].is_array())
    for(const J &c : j["cores"])
      if(c.is_string()) h.cores.push_back(c.get<std::string>());
  return h;
}

TickerHolders TickerExposure::others(const std::string &symbol, const std::string &core) const {
  TickerHolders h;
  bool ai = is_ai(core);
  for(const auto &kv : m_) {
    if(kv.first == core || !kv.second) continue;
    if(is_ai(kv.first) != ai) continue;   // A192: another group's holdings never count
    Money d = kv.second(symbol);
    if(d <= 0) continue;
    h.dollars += d;
    h.cores.push_back(kv.first);
  }
  return h;
}

BookTickerCap::BookTickerCap(const TickerExposure *book, const TickerCapSettings *settings, std::string core, std::string record)
    : book_(book), settings_(settings), core_(std::move(core)), record_(std::move(record)) {
  if(record_.empty()) return;
  for(const J &r : read_jsonl(record_))
    if(r.value("type", "") == "ticker_cap" && r.contains("t") && r["t"].is_number_integer() && r.contains("symbol") &&
       r["symbol"].is_string())
      seen_[{r["symbol"].get<std::string>(), r["t"].get<Ts>()}] = TickerHolders::from_json(r.value("others", J()));
}

TickerHolders BookTickerCap::others(const std::string &symbol, Ts now) {
  auto key = std::make_pair(symbol, now);
  auto it = seen_.find(key);
  if(it != seen_.end()) return it->second;
  TickerHolders h = book_ ? book_->others(symbol, core_) : TickerHolders();
  seen_[key] = h;
  if(!record_.empty()) append_jsonl(record_, J{{"type", "ticker_cap"}, {"t", now}, {"symbol", symbol}, {"others", h.to_json()}});
  return h;
}

std::string ticker_cap_over(const TickerCapSettings &s, const TickerHolders &others, Money own, Money add) {
  if(s.mode == TickerCapMode::Off) return "";
  int cores = static_cast<int>(others.cores.size()) + 1;   // the others and this core
  if(s.max_cores_per_ticker > 0 && cores > s.max_cores_per_ticker)
    return std::to_string(cores) + " cores in the ticker over max_cores_per_ticker " + std::to_string(s.max_cores_per_ticker);
  Money total = others.dollars + own + add;
  if(s.max_dollars_per_ticker > 0 && total > px(s.max_dollars_per_ticker) + PX_SCALE)
    return J(dollars(total)).dump() + " dollars in the ticker over max_dollars_per_ticker " + J(s.max_dollars_per_ticker).dump();
  return "";
}

}  // namespace osa
