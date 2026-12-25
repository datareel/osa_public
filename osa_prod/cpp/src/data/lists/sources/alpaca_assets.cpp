// SPDX-License-Identifier: GPL-3.0-or-later
// alpaca_assets: the names of every active US equity and ETF for asset_names.json (the old OSA's osa_asset_names:
// GET /v2/assets?status=active&asset_class=us_equity on the trading API). Names only, no prices. Used only while every
// lists_* job is disabled and the feeds-owner guard keeps the fetch off (CTest no_market_data_feeds). Not ported:
// the old OSA's second try with each core's paper-trading key pair (osa_prod keeps one key store record).
#include "list_sources.h"

namespace osa::lists {

AssetsFetch fetch_asset_names(Fetcher &f, const std::string &key_record, long min_names) {
  AssetsFetch out;
  Request r;
  r.source = "alpaca_assets";
  r.label = "alpaca_assets";
  r.url = "https://api.alpaca.markets/v2/assets";   // public-endpoint: Alpaca
  r.params = {{"status", "active"}, {"asset_class", "us_equity"}};
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = key_record;
  Response a = f.get(r);
  if(a.status != 200) {
    out.source = "Alpaca trading API: " + (a.status ? "HTTP " + std::to_string(a.status) : a.error);
    return out;
  }
  J doc = J::parse(a.body, nullptr, false);
  if(doc.is_discarded()) {
    out.source = "Alpaca trading API: the answer is not JSON";
    return out;
  }
  Names got = names_from_assets(doc, false);
  if((long)got.size() < min_names) {
    out.source = "Alpaca trading API: only " + std::to_string(got.size()) + " names";
    return out;
  }
  out.names = got;
  out.ok = true;
  out.source = "Alpaca trading API /v2/assets (" + std::to_string(got.size()) + " names)";
  return out;
}

}  // namespace osa::lists
