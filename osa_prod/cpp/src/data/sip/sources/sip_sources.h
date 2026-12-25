// SPDX-License-Identifier: GPL-3.0-or-later
// sources/sip_sources.h: the SIP service's market-data inputs behind one small interface each. osa_prod makes no feed call
// of its own until the owner moves the feeds (one poller per provider: "we cannot duplicate the feeds or they will
// get capped"). Every live source asks osa_owns_feeds() first; it is false unless $OSA_PROD_DATA/etc/feeds_owner.json
// says {"schema": "feeds_owner/1", "owner": "osa"} (the shared guard; the old OSA owns them by default). No live scan is built here: the scan itself belongs to the market data
// port's provider chain. The recorded source replays a scan the old OSA recorded (the driver's alpaca_scan.json).
#ifndef OSA_SIP_SOURCES_H
#define OSA_SIP_SOURCES_H

#include <string>
#include <vector>

#include "../sip_io.h"
#include "provider_chain.h"

namespace osa::sip {

// true only when osa_prod owns the feeds: the shared guard (provider_chain.h, docs/data_providers.md); why says what was found
inline bool osa_owns_feeds(const std::string &prod_data, std::string &why) {
  if(prod_data.empty()) { why = "no $OSA_PROD_DATA"; return false; }
  data::FeedsOwner o = data::read_feeds_owner(prod_data);
  if(!o.osa()) { why = std::string(data::kFeedsHeld) + (o.error.empty() ? "" : "; " + o.error); return false; }
  why = "feeds_owner.json: osa_prod";
  return true;
}

// One gainers scan: the rows (Ticker, Change, Price, Dollar_Volume, ...) or an error
struct ScanAnswer {
  std::vector<json> rows;
  std::string error;
  bool none = false;        // no answer at all
};

struct GainersScan {
  virtual ~GainersScan() = default;
  virtual ScanAnswer scan() = 0;
};

// The default: no request is made
struct DisabledScan : GainersScan {
  std::string why;
  explicit DisabledScan(std::string w) : why(std::move(w)) {}
  ScanAnswer scan() override { ScanAnswer a; a.error = "no live scan in osa_prod (" + why + ")"; return a; }
};

// A recorded scan: {"seen": [rows], "error": ""} as the old OSA's driver keeps it (screens_gainers/out/alpaca_scan.json)
struct RecordedScan : GainersScan {
  std::string path;
  explicit RecordedScan(std::string p) : path(std::move(p)) {}
  ScanAnswer scan() override {
    ScanAnswer a;
    json d;
    std::string e;
    if(!read_json(path, d, e) || !d.is_object()) { a.none = true; a.error = e; return a; }
    if(d.contains("error") && d["error"].is_string() && !d["error"].get<std::string>().empty()) { a.error = d["error"]; return a; }
    if(d.contains("seen") && d["seen"].is_array()) for(auto &r : d["seen"]) if(r.is_object()) a.rows.push_back(r);
    return a;
  }
};

}  // namespace osa::sip

#endif
