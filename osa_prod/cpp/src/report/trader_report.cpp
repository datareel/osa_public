// SPDX-License-Identifier: GPL-3.0-or-later
#include "trader_report.h"

#include <filesystem>

#include "../core/pandas_csv.h"
#include "../data/hold/hold_text.h"   // the old OSA's ICON and VENDOR (sip_run_html_text.h), already vendored for the hold pages
#include "json_io.h"
#include "output_root.h"
#include "site_export.h"

namespace fs = std::filesystem;

namespace osa {
namespace {

const char *const TITLE = "SIP trader";
const char *const DESCRIPTION = "The OSA SIP trader: paper trading results of the SIP day trade top 10";
const char *const PRODUCT = "OSA SIP";
const char *const CSS = "../css/osa_sip.css";   // the old OSA's legacy layout: screeners/sip/trader/ (one folder up)

std::string esc(const std::string &s) {   // html.escape
  std::string o;
  for(char c : s) {
    switch(c) {
      case '&': o += "&amp;"; break;
      case '<': o += "&lt;"; break;
      case '>': o += "&gt;"; break;
      case '"': o += "&quot;"; break;
      case '\'': o += "&#x27;"; break;
      default: o += c;
    }
  }
  return o;
}

// the old OSA's siprun::standalone_page
std::string standalone_page(const std::string &frag) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
                     "<meta name=\"description\" content=\"") + esc(DESCRIPTION) + "\">\n<meta name=\"robots\" content=\"noindex\">\n"
         "<meta name=\"author\" content=\"" + hdata::VENDOR + "\">\n<meta name=\"generator\" content=\"" + PRODUCT + "\">\n"
         "<link rel=\"icon\" href=\"" + hdata::ICON + "\">\n<link rel=\"stylesheet\" href=\"" + esc(CSS) + "\">\n<title>" +
         esc(TITLE) + " | " + PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" + frag +
         "</body>\n</html>\n";
}

const std::vector<std::string> &trade_columns() {
  static const std::vector<std::string> v = {"Day",  "Ticker", "Session", "Entry",   "Exit_Mode", "Result", "Net",
                                             "Net_Pct", "Shares", "Cost", "Avg_Buy", "Avg_Sell",  "Exits"};
  return v;
}
const std::vector<std::string> &day_columns() {
  static const std::vector<std::string> v = {"Day", "Trades", "Wins", "Win_Rate", "Net", "Goal", "Goal_Pct", "Cumulative", "Orders", "Note"};
  return v;
}

// a JSON value as Python's json.dumps writes it (floats as repr)
std::string py_value(const J &v) {
  if(v.is_number_float()) return pandas::py_repr(v.get<double>());
  return v.dump();
}
// the old OSA's head_json: json.dumps(head, indent=1) + "\n", keys in the old OSA's order
std::string head_json(const std::vector<std::pair<std::string, J>> &head) {
  std::string s = "{\n";
  for(size_t i = 0; i < head.size(); i++)
    s += " " + J(head[i].first).dump() + ": " + py_value(head[i].second) + (i + 1 < head.size() ? ",\n" : "\n");
  return s + "}\n";
}

}  // namespace

std::string trader_report_name(const std::string &mode) { return mode == "paper" ? "sip_trader" : "sip_trader_" + mode; }

TraderReportResult write_trader_report(const TraderReportOptions &o) {
  TraderReportResult r;
  if(o.mode != "paper" && o.mode != "dry_run") {
    r.error = "mode " + o.mode + ": paper or dry_run";
    return r;
  }
  std::string root = o.root.empty() ? read_output_root(o.prod_data).root : o.root;
  r.dir = root + "/screeners/sip/trader";
  TraderPageOptions po;
  po.core = o.core;
  po.kill = o.kill;   // A134: the page's badge shows the same state as the .json
  TraderPage page = build_trader_page(o.prod_data, o.now, po);
  r.core = page.core;
  if(!page.ok || page.html.empty()) {   // never an empty page: the old files stay
    r.error = page.error.empty() ? "empty trader page" : page.error;
    return r;
  }
  r.days = page.days;
  r.trades = page.trades;
  r.net = page.net;
  std::string name = trader_report_name(o.mode);
  std::vector<std::pair<std::string, std::string>> files;   // path, text
  files.push_back({r.dir + "/" + name + ".inc.html", page.html});
  if(o.public_copy) {
    po.public_copy = true;
    TraderPage pub = build_trader_page(o.prod_data, o.now, po);
    if(!pub.ok) {
      r.error = pub.error;
      return r;
    }
    files.push_back({r.dir + "/" + name + "_public.inc.html", pub.html});
  }
  files.push_back({r.dir + "/" + name + ".html", standalone_page(page.html)});
  // write_csv_twin: the whole table internal, the public scrub beside the page
  auto twin = [&](const std::string &suffix, const std::vector<J> &rows, const std::vector<std::string> &cols) {
    pandas::Table<J> t = pandas::make_table<J>(rows, cols);
    files.push_back({root + "/var/internal/screeners/sip/trader/" + name + suffix, pandas::to_csv(t)});
    files.push_back({r.dir + "/" + name + suffix, pandas::to_csv(pandas::public_table(t))});
  };
  twin("_trades.csv", page.trade_rows, trade_columns());
  twin("_days.csv", page.day_rows, day_columns());
  files.push_back({r.dir + "/" + name + ".json",
                   head_json({{"mode", o.mode == "paper" ? page.run_mode : o.mode},   // A449: a virtual core is not "paper"
                              {"generated", page.generated},
                              {"days", page.days},
                              {"trades", page.trades},
                              {"wins", page.wins},
                              {"closed", page.closed},
                              {"net", J(page.net)},
                              {"daily_goal", nullptr},
                              {"weekly_goal", nullptr},
                              {"kill", o.kill.empty() ? "clear" : o.kill}})});
  for(const auto &f : files) {
    std::string old, why;
    if(read_text(f.first, old) && old == f.second) continue;
    std::error_code ec;
    fs::create_directories(fs::path(f.first).parent_path(), ec);
    if(!atomic_write(f.first, f.second, &why)) {
      r.error = f.first + ": " + why;
      return r;
    }
    r.written.push_back(f.first);
  }
  r.ok = true;
  return r;
}

}  // namespace osa
