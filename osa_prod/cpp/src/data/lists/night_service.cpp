// SPDX-License-Identifier: GPL-3.0-or-later
// night_service.cpp: one overnight list run (night_service.h).
#include "night_service.h"

#include <filesystem>

#include "json_io.h"
#include "lists_config.h"
#include "lists_service.h"
#include "night_list.h"
#include "sip_plan_settings.h"
#include "night_provider.h"
#include "sip_timelines.h"

namespace osa::lists::night {

namespace fs = std::filesystem;

namespace {

const char *CSV_REL = "screeners/sip/reports/sip_daytrade_top10_night.csv";

void write_status(const NightOptions &o, const NightResult &r) {
  std::string path = status_path(o.prod_data, "night");
  J st;
  read_json(path, st);
  if(!st.is_object()) st = J::object();
  st["list"] = "night";
  st["file"] = html_path(o.staging);
  st["last_try"] = cal::et_iso(o.now);
  st["last_rc"] = r.rc;
  st["last_message"] = r.message;
  if(r.rc == 0) {
    st["last_success"] = cal::et_iso(o.now);
    st["failures_in_row"] = 0;
    st.erase("last_error");   // A242: a success shows no stale error (last_message is this run's)
    st["last_source"] = o.recorded.empty() ? "live" : "recorded " + fs::path(o.recorded).filename().string();
    st["rows"] = r.rows;
  } else {
    st["failures_in_row"] = st.value("failures_in_row", 0) + 1;
    st["last_error"] = r.message;
  }
  atomic_write(path, st.dump(1) + "\n");
}

// tonight's quote line appended; history files older than HISTORY_DAYS evenings removed
void record_history(const std::string &dir, const std::string &line, long evening) {
  if(line.empty()) return;
  std::string path = dir + "/" + cal::iso(cal::civil_from_days(evening)) + ".jsonl";
  with_lock(path, [&]() {
    std::string text;
    read_text(path, text);
    atomic_write(path, text + line);
  });
  std::string keep = cal::iso(cal::civil_from_days(evening - HISTORY_DAYS));
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() == 16 && n.substr(10) == ".jsonl" && n[4] == '-' && n[7] == '-' && n.substr(0, 10) < keep) {
      fs::remove(e.path(), ec);
      fs::remove(e.path().string() + ".lock", ec);
    }
  }
}

// D50: the per-run archive (the old OSA's screeners/sip/reports/archive/sip_daytrade_top10_night_<stamp>.csv), kept
// HISTORY_DAYS (30) days: older night archives are removed (by the stamp's day)
void archive_run(const std::string &staging, const std::string &public_text, Ts now) {
  std::string dir = archive_dir(staging);
  atomic_write(dir + "/" + archive_name(now), public_text);
  cal::Date today = cal::to_et(now).date;
  cal::Date old = cal::civil_from_days(cal::days_from_civil(today) - HISTORY_DAYS);
  char keep[16];
  std::snprintf(keep, sizeof keep, "%04d%02d%02d", old.y, old.m, old.d);
  const std::string pre = "sip_daytrade_top10_night_";
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() == pre.size() + 19 && n.compare(0, pre.size(), pre) == 0 && n.substr(n.size() - 4) == ".csv" &&
       n.substr(pre.size(), 8) < keep)
      fs::remove(e.path(), ec);
  }
}

}  // namespace

std::string archive_name(Ts now) {
  cal::EtTime e = cal::to_et(now);
  char b[64];
  std::snprintf(b, sizeof b, "sip_daytrade_top10_night_%04d%02d%02d_%02d%02d%02d.csv", e.date.y, e.date.m, e.date.d, e.minute / 60,
                e.minute % 60, e.second);
  return b;
}
std::string archive_dir(const std::string &staging) { return staging + "/screeners/sip/reports/archive"; }
std::string chart_path(const std::string &staging) { return staging + "/screeners/sip/reports/charts/sip_daytrade_summary_night.png"; }

std::string public_csv_path(const std::string &staging) { return staging + "/" + CSV_REL; }
std::string html_path(const std::string &staging) { return staging + "/screeners/sip/reports/sip_daytrade_night.inc.html"; }
std::string stamp_path(const std::string &staging) { return staging + "/all_stocks/osa_sip_night_list_last_update.txt"; }
std::string night_dir(const std::string &prod_data) { return prod_data + "/lists/night"; }

NightResult run(const NightOptions &o) {
  NightResult r;
  if(!o.force && !in_night(o.now)) {
    r.message = "outside the night (20:00-04:00 before a trading day): nothing to do";
    return r;
  }
  ListsConfig cfg;
  std::string why;
  if(!load_lists_config(o.prod_data, cfg, why)) {
    r = {1, "etc/lists.json: " + why, 0};
    write_status(o, r);
    return r;
  }
  SipPlanSettings plan;                   // $OSA_PROD_DATA/etc/sip_plan.json: one entry per position after the takeover
  if(!load_sip_plan_settings(o.prod_data, "", plan, why)) {
    r = {1, why, 0};
    write_status(o, r);
    return r;
  }
  NightPlanner planner;
  const bool live = o.recorded.empty();
  long evening = evening_of(o.now);
  if(live) {   // A154: the live reads from osa_prod's own files (night_provider.h), behind the feeds guard
    if(!provider_planner(o.prod_data, o.staging, o.now, planner, why)) {
      r = {2, "no overnight reads: " + why, 0};
      write_status(o, r);
      return r;
    }
  } else {
    std::string text;
    if(!read_text(o.recorded, text) || !recorded_planner(text, planner, why)) {
      r = {1, o.recorded + ": " + (why.empty() ? "cannot read" : why), 0};
      write_status(o, r);
      return r;
    }
  }
  // the news candidates: --hot, else (live) osa_prod's hot list rules on its news store (A155), else (recorded) the old OSA's
  J hot = J::object();
  if(!o.hot_list.empty()) read_json(o.hot_list, hot);
  else if(live) hot = store_hot_doc(o.prod_data + "/news/items", o.staging + "/news/facts/facts.json", o.now);
  else read_json(o.osa_data + "/news/hot/hot_list.json", hot);   // none: no news candidates
  std::map<std::string, std::vector<std::string>> extra;
  if(live) extra = overnight_movers(o.staging, evening);
  std::string dir = night_dir(o.prod_data);
  std::vector<J> history = read_jsonl(dir + "/" + cal::iso(cal::civil_from_days(evening)) + ".jsonl");
  Build b = build(hot, o.reports.empty() ? o.osa_data + "/screeners/sip/reports" : o.reports, history, settings_of(cfg), planner, o.now,
                  extra);
  std::error_code ec;
  // the chart (the old OSA night_list.write: tonight's quote history with this pass, before the page): its dated copy
  // archive/charts/sip_daytrade_summary_night_<stamp>.png and its click map under <staging>/var/internal
  if(!b.rows.empty()) {
    std::vector<J> hist = history;
    J line = J::parse(history_line(b.rows, o.now), nullptr, false);
    if(!line.is_discarded() && line.is_object()) hist.push_back(line);
    std::string stamp = archive_name(o.now);
    stamp = stamp.substr(std::string("sip_daytrade_top10_night_").size(), 15);
    charts::DrawOptions dopt;
    dopt.plan = false;
    charts::DrawResult dr;
    std::vector<sip::json> rows, quotes;                  // the SIP rows' ordered json
    for(auto &r : b.rows) rows.push_back(sip::json::parse(r.dump()));
    for(auto &h : hist) quotes.push_back(sip::json::parse(h.dump()));
    charts::write_summary_chart(o.staging, charts::night_chart_rows(rows, quotes), nullptr,
                                sip::Clock::from((int64_t)o.now * 1000000000LL), stamp, "night", dopt, dr);
    if(dr.failed) b.log.push_back("night chart not drawn");
  }
  bool chart = fs::exists(chart_path(o.staging), ec);   // D50: no <img> until a chart exists
  std::string pub = public_csv(b.rows, plan.legacy_columns);
  bool ok = atomic_write(o.staging + "/var/internal/" + CSV_REL, internal_csv(b.rows, plan.legacy_columns), &why) &&
            atomic_write(public_csv_path(o.staging), pub, &why) && atomic_write(html_path(o.staging), html(b.rows, o.now, chart), &why) &&
            atomic_write(dir + "/sip_daytrade_top10_night_full.csv", full_csv(b.rows), &why) &&
            atomic_write(stamp_path(o.staging), std::to_string((long long)o.now) + "\n", &why);
  if(!ok) {
    r = {1, "cannot write: " + why, 0};
    write_status(o, r);
    return r;
  }
  record_history(dir, history_line(b.rows, o.now), evening);
  // the archive is the validation replay's input (never published): the old OSA's columns in both modes (Add_Price)
  archive_run(o.staging, plan.legacy_columns ? pub : public_csv(b.rows, true), o.now);
  r.rows = b.rows.size();
  r.message = "night list: " + std::to_string(r.rows) + " picks written (" + public_csv_path(o.staging) + ")";
  for(auto &l : b.log) r.message += "\n  " + l;
  write_status(o, r);
  return r;
}

}  // namespace osa::lists::night
