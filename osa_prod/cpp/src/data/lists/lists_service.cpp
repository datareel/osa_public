// SPDX-License-Identifier: GPL-3.0-or-later
#include "lists_service.h"

#include <filesystem>

#include "asset_names.h"
#include "calendar.h"
#include "etf_list.h"
#include "premium_list.h"
#include "provider_chain.h"
#include "sources/list_sources.h"

namespace osa::lists {

namespace fs = std::filesystem;

bool osa_owns_feeds(const std::string &prod_data, std::string &why) {
  // the shared feeds-owner guard (cpp/src/data/provider_chain.h, docs/data_providers.md)
  data::FeedsOwner o = data::read_feeds_owner(prod_data);
  std::string path = prod_data + "/etc/feeds_owner.json";
  if(!o.osa()) {
    why = std::string(data::kFeedsHeld) + " (" + path + (o.from_file ? "" : " missing: the default") +
          (o.error.empty() ? "" : "; " + o.error) + ")";
    return false;
  }
  why = "osa_prod owns the feeds (" + path + ")";
  return true;
}

const std::vector<std::string> &list_names() {
  static const std::vector<std::string> n = {"etf", "premium", "asset_names"};
  return n;
}

std::string list_file(const std::string &list) {
  if(list == "etf") return "etf_effective.json";
  if(list == "premium") return "premium_effective.json";
  if(list == "asset_names") return "asset_names.json";
  return "";
}

std::string job_name(const std::string &list) { return "lists_" + list; }

std::string staging_file(const std::string &staging, const std::string &list) {
  return staging + "/var/osa_sip_run_cpp/" + list_file(list);
}

std::string status_path(const std::string &prod_data, const std::string &list) { return prod_data + "/lists/status/" + list + ".json"; }

namespace {

void save_status(const RunOptions &o, const std::string &list, const RunResult &r, const std::string &source) {
  J st;
  read_json(status_path(o.prod_data, list), st);
  if(!st.is_object()) st = J::object();
  st["list"] = list;
  st["file"] = staging_file(o.staging, list);
  st["last_try"] = cal::et_iso(o.now);
  st["last_rc"] = r.rc;
  st["last_message"] = r.message;
  if(r.rc == 0) {
    st["last_success"] = cal::et_iso(o.now);
    st["failures_in_row"] = 0;
    st.erase("last_error");   // A242: a success shows no stale error (last_message is this run's)
    st["last_source"] = source;
    st["selected"] = r.selected;
  } else {
    st["failures_in_row"] = st.value("failures_in_row", 0) + 1;
    st["last_error"] = r.message;
  }
  fs::create_directories(fs::path(status_path(o.prod_data, list)).parent_path());
  atomic_write(status_path(o.prod_data, list), st.dump(1) + "\n");
}

// the daily bars: a recorded file, or one fetch (saved under lists/inputs/<day>/ so the day can be replayed)
bool daily_bars(const RunOptions &o, const ListsConfig &cfg, const std::string &list, const std::vector<std::string> &symbols, long sessions,
                BarsBySymbol &bars, std::string &source, RunResult &r) {
  if(!o.bars_file.empty()) {
    std::string text;
    if(!read_text(o.bars_file, text)) { r = {1, "cannot read " + o.bars_file, "", {}}; return false; }
    bars = bars_from_lines(text);
    source = "file " + fs::path(o.bars_file).filename().string();
    return true;
  }
  if(!o.fetcher) {
    r = {2, "no bars: give --bars FILE or --answers DIR; " + o.no_fetch_why, "", {}};
    return false;
  }
  if(cal::session_at(o.now) == cal::Session::Regular) {
    r = {2, "refusing a fetch in the regular session", "", {}};
    return false;
  }
  std::string today = cal::iso(cal::to_et(o.now).date);
  DailyFetch f = fetch_daily_bars(*o.fetcher, symbols, period_first_day(today, sessions), cfg.alpaca_key_record);
  if(f.bars.empty()) {   // nothing answered: nothing is written
    r = {1, "daily bars: " + (f.error.empty() ? std::string("no answer") : f.error), "", {}};
    return false;
  }
  bars = f.bars;
  source = "alpaca daily bars" + (f.missing.empty() ? std::string() : " (" + std::to_string(f.missing.size()) + " without bars)");
  std::string dir = o.prod_data + "/lists/inputs/" + today;
  fs::create_directories(dir);
  atomic_write(dir + "/" + list + "_bars.jsonl", bars_to_lines(bars));
  return true;
}

bool write_file(const RunOptions &o, const std::string &list, const std::string &text, RunResult &r) {
  std::string path = staging_file(o.staging, list), why;
  fs::create_directories(fs::path(path).parent_path());
  if(!atomic_write(path, text, &why)) { r = {1, "cannot write " + path + ": " + why, "", {}}; return false; }
  r.path = path;
  return true;
}

RunResult build_etf(const RunOptions &o, const ListsConfig &cfg, std::string &source) {
  RunResult r;
  BarsBySymbol bars;
  if(!daily_bars(o, cfg, "etf", cfg.etf_pool_3x, cfg.etf_norm_lookback + 10, bars, source, r)) return r;
  EtfInputs in;
  for(auto &t : cfg.etf_pool_3x) {
    auto it = bars.find(t);
    if(it != bars.end()) in.metrics[t] = etf_metrics(it->second, cfg.etf_lookback, cfg.etf_norm_lookback);
  }
  for(auto &kv : read_profile_table(newest_profile_table(o.osa_data))) in.names[kv.first] = kv.second.company;
  in.overrides = load_overrides(o.repo + "/etc/lists/etf_leverage_overrides.json");
  in.generated = generated_iso(o.now);
  in.generated_epoch = o.now_epoch;
  in.source = source;
  J doc = build_etf_doc(cfg, in);
  if(!write_file(o, "etf", etf_file_text(doc), r)) return r;
  for(auto &t : doc["selected"]) r.selected.push_back(t.get<std::string>());
  r.message = "ETF list: " + std::to_string(r.selected.size()) + " selected -> " + r.path;
  return r;
}

RunResult build_premium(const RunOptions &o, const ListsConfig &cfg, std::string &source) {
  RunResult r;
  Universe u = read_universe(o.osa_data);
  PremiumInputs in;
  in.candidates = premium_candidates(cfg, u, read_profile_table(newest_profile_table(o.osa_data)));
  std::vector<std::string> syms;
  for(auto &c : in.candidates) syms.push_back(c.ticker);
  BarsBySymbol bars;
  if(!daily_bars(o, cfg, "premium", syms, std::max(cfg.premium_atr_days, cfg.premium_volume_days) + 10, bars, source, r)) return r;
  for(auto &t : syms) {
    auto it = bars.find(t);
    if(it != bars.end()) in.metrics[t] = premium_metrics(it->second, cfg.premium_atr_days, cfg.premium_volume_days);
  }
  in.generated = generated_iso(o.now);
  in.generated_epoch = o.now_epoch;
  in.source = source;
  in.snapshot = u.snapshot;
  J doc = build_premium_doc(cfg, in);
  if(!write_file(o, "premium", premium_file_text(doc), r)) return r;
  for(auto &t : doc["selected"]) r.selected.push_back(t.get<std::string>());
  r.message = "premium list: " + std::to_string(r.selected.size()) + " selected -> " + r.path;
  // A438: a long weekend is 4 days; an older run (or none) means the SIP runs are not found: written, but a failure
  const long age = universe_age_days(u, in.generated.substr(0, 10));
  if(age < 0 || age > 5) {
    r.rc = 1;
    r.message += age < 0 ? "; no finished SIP run was found, only the seeds were read"
                         : "; the newest finished SIP run is " + std::to_string(age) + " days old (" + u.snapshot + ")";
  }
  return r;
}

RunResult build_asset_names(const RunOptions &o, const ListsConfig &cfg, std::string &source) {
  RunResult r;
  Names names;
  if(o.fetcher) {
    AssetsFetch f = fetch_asset_names(*o.fetcher, cfg.alpaca_key_record, cfg.asset_names_min);
    source = f.source;
    if(f.ok) names = f.names;
  } else {
    source = o.no_fetch_why;
  }
  if(names.empty()) {   // the gainers scan's asset day cache over the last file
    std::string text;
    J doc;
    Names cached;
    if(read_text(o.osa_data + "/var/osa_sip/cache/alpaca_assets.json", text)) {
      doc = J::parse(text, nullptr, false);
      if(!doc.is_discarded()) cached = names_from_assets(doc, true);
    }
    if(cached.empty()) {
      r = {2, "asset names: no source answered (" + source + ") and no asset day cache; the file is left as it is", "", {}};
      return r;
    }
    names = read_names_file(staging_file(o.staging, "asset_names"));
    for(auto &kv : cached) names[kv.first] = kv.second;
    source = "fallback: var/osa_sip/cache/alpaca_assets.json (" + std::to_string(cached.size()) + ") over the old file";
  }
  if(!write_file(o, "asset_names", names_file_text(names), r)) return r;
  r.message = "asset names: " + std::to_string(names.size()) + " names from " + source + " -> " + r.path;
  return r;
}

}  // namespace

RunResult build_list(const std::string &list, const RunOptions &o) {
  RunResult r;
  ListsConfig cfg;
  std::string why, source;
  if(!load_lists_config(o.prod_data, cfg, why)) {
    r = {1, why, "", {}};
  } else if(list == "etf") {
    r = build_etf(o, cfg, source);
  } else if(list == "premium") {
    r = build_premium(o, cfg, source);
  } else if(list == "asset_names") {
    r = build_asset_names(o, cfg, source);
  } else {
    r = {64, "unknown list " + list, "", {}};
    return r;
  }
  save_status(o, list, r, source);
  return r;
}

}  // namespace osa::lists
