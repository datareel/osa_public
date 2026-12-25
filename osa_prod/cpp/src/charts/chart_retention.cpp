// SPDX-License-Identifier: GPL-3.0-or-later
// chart_retention.cpp: see chart_retention.h
#include "chart_retention.h"

#include <sys/stat.h>

#include <algorithm>
#include <filesystem>
#include <regex>
#include <set>

#include "calendar.h"

namespace fs = std::filesystem;

namespace osa::charts {

bool parse_charts_config(const J &obj, ChartsConfig &out, std::string &why) {
  if(!obj.is_object()) { why = "charts config: not a JSON object"; return false; }
  ChartsConfig c;
  static const std::set<std::string> known = {"retention_days", "archive_copies", "plan_charts", "dpi", "comment"};
  for(auto it = obj.begin(); it != obj.end(); ++it)
    if(!known.count(it.key())) { why = "charts config: unknown key '" + it.key() + "'"; return false; }
  if(obj.contains("retention_days")) {
    const J &v = obj["retention_days"];
    if(!v.is_number_integer()) { why = "charts config: retention_days must be a whole number"; return false; }
    c.retention_days = v.get<long>();
    if(c.retention_days < 1 || c.retention_days > 90) { why = "charts config: retention_days must be 1..90"; return false; }
  }
  for(const char *k : {"archive_copies", "plan_charts"})
    if(obj.contains(k)) {
      if(!obj[k].is_boolean()) { why = std::string("charts config: ") + k + " must be true or false"; return false; }
      (std::string(k) == "archive_copies" ? c.archive_copies : c.plan_charts) = obj[k].get<bool>();
    }
  if(obj.contains("dpi")) {
    if(!obj["dpi"].is_number()) { why = "charts config: dpi must be a number"; return false; }
    c.dpi = obj["dpi"].get<double>();
    if(!(c.dpi >= 72 && c.dpi <= 220)) { why = "charts config: dpi must be 72..220"; return false; }
  }
  if(obj.contains("comment") && !obj["comment"].is_string()) { why = "charts config: comment must be text"; return false; }
  out = c;
  return true;
}

bool load_charts_config(const std::string &prod_data, ChartsConfig &out, std::string &why) {
  std::string p = prod_data + "/etc/charts.json";
  std::error_code ec;
  if(prod_data.empty() || !fs::exists(p, ec)) { out = ChartsConfig(); return true; }
  J j;
  std::string e;
  if(!read_json(p, j, &e)) { why = "charts config: " + p + ": " + (e.empty() ? "not JSON" : e); return false; }
  return parse_charts_config(j, out, why);
}

namespace {

// a real folder (not a link) at or below root; "" = fine, else why not
std::string folder_check(const fs::path &root, const fs::path &dir) {
  std::error_code ec;
  if(!fs::exists(dir, ec)) return "";             // nothing to prune
  if(fs::is_symlink(fs::symlink_status(dir, ec))) return dir.string() + " is a link";
  if(!fs::is_directory(dir, ec)) return dir.string() + " is not a folder";
  fs::path r = fs::canonical(root, ec);
  if(ec) return "cannot resolve " + root.string();
  fs::path d = fs::canonical(dir, ec);
  if(ec) return "cannot resolve " + dir.string();
  auto ir = r.begin(), id = d.begin();
  for(; ir != r.end(); ++ir, ++id)
    if(id == d.end() || *ir != *id) return dir.string() + " resolves outside the data root";
  // no link anywhere between the root and the folder
  fs::path walk = root;
  for(auto &part : dir.lexically_relative(root)) {
    walk /= part;
    if(fs::is_symlink(fs::symlink_status(walk, ec))) return walk.string() + " is a link";
  }
  return "";
}

}  // namespace

PruneResult prune_charts(const std::string &data_root, long days, Ts now, bool dry_run) {
  PruneResult r;
  if(data_root.empty() || data_root == "/") { r.error = "no data root"; return r; }
  if(days < 1) { r.error = "days must be 1 or more"; return r; }
  std::error_code ec;
  fs::path root = fs::absolute(data_root, ec).lexically_normal();
  if(!fs::is_directory(root, ec)) { r.error = data_root + " is not a folder"; return r; }
  const fs::path live = root / "screeners/sip/reports/charts", arc = root / "screeners/sip/reports/archive/charts";
  for(auto &d : {live, arc}) {
    std::string why = folder_check(root, d);
    if(!why.empty()) { r.error = "refused: " + why; return r; }
  }
  // the cutoffs: a dated copy whose US Eastern day is before (today - days); a live chart older than days * 24 h
  long today = cal::days_from_civil(cal::to_et(now).date);
  long cutoff_day = today - days;
  Ts cutoff_time = now - (Ts)days * 86400;
  static const std::regex chart_name(R"([A-Za-z0-9_.\-]+\.png)");
  static const std::regex dated(R"(.*_(\d{4})(\d{2})(\d{2})_\d{6}\.png)");
  struct Victim { fs::path p; std::string rel; long long size; };
  std::vector<Victim> victims;
  for(auto &dir : {live, arc}) {
    if(!fs::exists(dir, ec)) continue;
    bool is_arc = dir == arc;
    for(auto &e : fs::directory_iterator(dir, ec)) {
      std::error_code e2;
      fs::file_status st = fs::symlink_status(e.path(), e2);
      std::string name = e.path().filename().string();
      if(e2 || !fs::is_regular_file(st) || !std::regex_match(name, chart_name)) continue;   // only chart files
      struct stat sb;
      if(lstat(e.path().c_str(), &sb) != 0) continue;
      bool old = false;
      std::smatch m;
      if(is_arc && std::regex_match(name, m, dated)) {
        cal::Date d{std::stoi(m[1].str()), std::stoi(m[2].str()), std::stoi(m[3].str())};
        old = cal::days_from_civil(d) < cutoff_day;
      } else {
        old = (Ts)sb.st_mtime < cutoff_time;
      }
      std::string rel = fs::relative(e.path(), root, e2).string();
      if(old) victims.push_back({e.path(), rel, (long long)sb.st_size});
      else r.kept++;
    }
  }
  std::sort(victims.begin(), victims.end(), [](const Victim &a, const Victim &b) { return a.rel < b.rel; });
  for(auto &v : victims) {
    if(!dry_run) {
      std::error_code e3;
      if(!fs::remove(v.p, e3) || e3) { r.kept++; continue; }
    }
    r.removed.push_back(v.rel);
    r.bytes += v.size;
  }
  r.ok = true;
  return r;
}

}  // namespace osa::charts
