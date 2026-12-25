// SPDX-License-Identifier: GPL-3.0-or-later
// sip_pages.cpp: see sip_pages.h.
#include "sip_pages.h"

#include <cctype>
#include <filesystem>
#include <regex>
#include <set>

#include "calendar.h"
#include "night_list.h"
#include "sip_html.h"
#include "sip_outputs.h"
#include "sip_timelines.h"

namespace fs = std::filesystem;

namespace osa::sip::pages {

namespace {

const char *REPORTS = "screeners/sip/reports/";

bool put(std::vector<std::string> &files, const std::string &root, const std::string &rel, const std::string &body) {
  if(!write_file(root + "/" + rel, body)) return false;
  files.push_back(rel);
  return true;
}

// pipeline.replace_watchlist: the previous list moves to watchlists/archive (# PROC:NO) under its own stamp, then the
// new one is written
bool replace_watchlist(const std::string &dir, const std::string &name, const std::string &body, std::vector<std::string> &files,
                       const std::string &rel_dir) {
  std::string cur = dir + "/" + name, old;
  if(read_file(cur, old)) {
    std::smatch m;
    static const std::regex st("^# STAMP:(\\S+)", std::regex::multiline);
    std::string stamp;
    if(std::regex_search(old, m, st)) stamp = m[1].str();
    else {
      std::error_code ec;
      auto t = fs::last_write_time(cur, ec);
      auto sys = std::chrono::time_point_cast<std::chrono::seconds>(t - fs::file_time_type::clock::now() + std::chrono::system_clock::now());
      struct tm lt = local((int64_t)std::chrono::system_clock::to_time_t(sys));
      char b[32];
      strftime(b, sizeof(b), "%Y%m%d_%H%M%S", &lt);
      stamp = b;
    }
    size_t p;
    while((p = old.find("# PROC:YES")) != std::string::npos) old.replace(p, 10, "# PROC:NO");
    std::string stem = name.substr(0, name.rfind('.'));
    if(!write_file(dir + "/archive/" + stem + "_" + stamp + ".txt", old)) return false;
    files.push_back(rel_dir + "/archive/" + stem + "_" + stamp + ".txt");
  }
  if(!write_file(cur, body)) return false;
  files.push_back(rel_dir + "/" + name);
  return true;
}

// "12:18 PM–3:48 PM" -> [738, 948]; false when it is not that text
bool window_minutes(const std::string &s, double &a, double &b) {
  static const std::regex re("^\\s*(\\d{1,2}):(\\d{2}) (AM|PM)\xE2\x80\x93(\\d{1,2}):(\\d{2}) (AM|PM)\\s*$");
  std::smatch m;
  if(!std::regex_match(s, m, re)) return false;
  auto mins = [](const std::string &h, const std::string &mm, const std::string &ap) {
    int x = std::stoi(h) % 12 + (ap == "PM" ? 12 : 0);
    return (double)(x * 60 + std::stoi(mm));
  };
  a = mins(m[1], m[2], m[3]);
  b = mins(m[4], m[5], m[6]);
  return true;
}

// a pandas CSV field back to its value: "" None, True / False, a whole number int, a number float, else text
json cell_value(const std::string &s) {
  if(s.empty()) return json();
  if(s == "True") return true;
  if(s == "False") return false;
  static const std::regex whole("-?[0-9]+");
  if(std::regex_match(s, whole)) {
    try { return json((int64_t)std::stoll(s)); } catch(...) { return json(s); }
  }
  char *end = nullptr;
  double d = std::strtod(s.c_str(), &end);
  if(end != s.c_str() && *end == 0 && s.find_first_of("0123456789") != std::string::npos &&
     s.find_first_not_of("0123456789.eE+-") == std::string::npos)
    return json(d);
  return json(s);
}

// a "; "-joined list back to its items. An item may hold "; " itself ("Overbought (RSI 93): it can reverse fast; take
// profits early"): the lists' items start with a capital letter or a digit, so a piece that starts in lower case
// continues the item before it (items false: a plain split, for the toxicity reasons, which start in lower case).
json split_list(const std::string &s, bool items = true) {
  json a = json::array();
  for(size_t p = 0; !s.empty() && p <= s.size();) {
    size_t q = s.find("; ", p);
    std::string piece = s.substr(p, q == std::string::npos ? std::string::npos : q - p);
    if(items && !a.empty() && !piece.empty() && std::islower((unsigned char)piece[0]))
      a.back() = a.back().get<std::string>() + "; " + piece;
    else a.push_back(piece);
    if(q == std::string::npos) break;
    p = q + 2;
  }
  return a;
}

std::string read_or_empty(const std::string &path) {
  std::string t;
  if(!read_file(path, t)) return "";
  return t;
}

// the session day of a list: its rows' Session_Day, else the run's day
int session_day_of(const std::vector<Row> &rows, int fallback) {
  if(rows.empty()) return fallback;
  std::string d = str(rows[0], "Session_Day");
  if(d.size() < 10) return fallback;
  return std::atoi((d.substr(0, 4) + d.substr(5, 2) + d.substr(8, 2)).c_str());
}

Clock clock_of(int64_t epoch) { return Clock::from(epoch * 1000000000LL); }

}  // namespace

std::string report_note(size_t universe_rows, const std::string &first_source, size_t analyzed) {
  std::string src = first_source.substr(0, first_source.find(' '));
  std::string feed = src == "Finviz" ? "a paid market-data provider" : (src == "Nasdaq" || src == "Yahoo") ? "a public screener"
                   : "a market-data provider";
  return universe_rows ? std::to_string(universe_rows) + " stocks pre-screened from " + feed + ", " + std::to_string(analyzed) + " analyzed"
                       : std::to_string(analyzed) + " requested stocks analyzed";
}

bool write_run_pages(const std::string &data, const RunPages &p, std::vector<std::string> &files) {
  bool ok = true;
  const std::string rep = REPORTS;
  ok &= put(files, data, "screeners/sip/css/" + std::string(html_text::CSS_FILE), html_text::STYLESHEET);
  ok &= put(files, data, rep + "sip_movers_" + p.phase + ".inc.html",
            public_text(render_movers(p.movers, p.movers_ah_volume, p.phase, p.generated, p.epoch)));
  // A226: each fragment's derived-only copy beside it (sip_derived.h), what the upload sends to the web host
  ok &= put(files, data, derived_name(rep + "sip_movers_" + p.phase + ".inc.html"),
            public_text(render_movers(derived_rows(p.movers), p.movers_ah_volume, p.phase, p.generated, p.epoch, true)));
  if(p.has_session) {
    int sday = session_day_of(p.sess, 0);
    ok &= put(files, data, rep + "sip_daytrade_" + p.phase + ".inc.html",
              public_text(render_session(p.sess, sday, p.phase, p.generated, p.epoch, p.legacy)));
    ok &= put(files, data, derived_name(rep + "sip_daytrade_" + p.phase + ".inc.html"),
              public_text(render_session(derived_rows(p.sess), sday, p.phase, p.generated, p.epoch, p.legacy)));
  }
  std::string frag = render_report(p.results, p.generated, p.note, "../../../", p.keep, p.session_day, p.label, p.regime, p.legacy);
  ok &= put(files, data, rep + "sip_report.inc.html", public_text(frag));
  ok &= put(files, data, derived_name(rep + "sip_report.inc.html"),
            public_text(render_report(derived_rows(p.results), p.generated, p.note, "../../../", derived_rows(p.keep), p.session_day,
                                      p.label, p.regime, p.legacy, true)));
  ok &= put(files, data, rep + "sip_report.html",
            public_text(standalone_page(html_text::REPORT_TITLE, frag, std::string("../css/") + html_text::CSS_FILE,
                                        html_text::REPORT_DESCRIPTION)));
  if(p.archive)
    ok &= put(files, data, rep + "archive/sip_report_" + p.stamp + ".html",
              standalone_page(std::string(html_text::REPORT_TITLE) + " " + p.generated.substr(0, 16),
                              render_report(p.results, p.generated, p.note, "../../../../", p.keep, p.session_day, p.label, p.regime,
                                            p.legacy),
                              std::string("../../css/") + html_text::CSS_FILE, html_text::REPORT_DESCRIPTION));
  ok &= replace_watchlist(data + "/screeners/sip/watchlists", "sip_daytrade_top10.txt",
                          public_text(daytrade_watchlist(p.keep, p.session_day, p.stamp, p.legacy)), files, "screeners/sip/watchlists");
  if(p.archive) prune_runs(data + "/screeners/sip/watchlists/archive", p.keep_runs);
  return ok;
}

std::vector<Row> rows_from_list_csv(const std::string &text) {
  Table t;
  parse_csv(text, t);
  static const std::set<std::string> lists = {"Warnings", "Exit_Rules", "Sessions"};
  static const std::vector<std::pair<const char *, const char *>> windows = {
      {"Entry_Window", "Entry_Window_Min"}, {"Peak_Window", "Peak_Window_Min"}, {"Bounce_Window", "Bounce_Window_Min"},
      {"PM_Buy_Window", "PM_Buy_Window_Min"}, {"PM_Sell_Window", "PM_Sell_Window_Min"},
      {"AH_Buy_Window", "AH_Buy_Window_Min"}, {"AH_Sell_Window", "AH_Sell_Window_Min"}};
  std::vector<Row> out;
  for(size_t r = 0; r < t.size(); r++) {
    Row row = json::object();
    for(auto &c : t.columns) {
      const std::string &s = t.cell(r, c);
      row[c] = lists.count(c) ? split_list(s) : cell_value(s);
    }
    // the published Tech_Reasons carries the toxicity tag the list writer adds (tox_annotate: "<reasons>; toxicity N
    // (why, why)"); the run's rows, which the cards show, do not
    if(t.has("Tech_Reasons") && t.has("Toxicity")) {
      double tox = t.num(r, "Toxicity");
      const std::string &prev = t.cell(r, "Tech_Reasons");
      if(tox == tox && tox > 0) {
        std::string tag = "toxicity " + std::to_string((long long)tox), why = t.cell(r, "Toxicity_Reasons");
        if(!why.empty()) {
          std::string j;
          json parts = split_list(why, false);
          for(size_t i = 0; i < parts.size(); i++) j += (i ? ", " : "") + parts[i].get<std::string>();
          tag += " (" + j + ")";
        }
        if(prev == tag) row["Tech_Reasons"] = json();
        else if(prev.size() > tag.size() + 2 && prev.compare(prev.size() - tag.size() - 2, std::string::npos, "; " + tag) == 0)
          row["Tech_Reasons"] = prev.substr(0, prev.size() - tag.size() - 2);
      }
    }
    for(auto &w : windows) {
      double a, b;
      if(t.has(w.first) && window_minutes(t.cell(r, w.first), a, b)) row[w.second] = json::array({a, b});
    }
    out.push_back(row);
  }
  return out;
}

void set_tam_reports(std::vector<Row> &rows, const std::string &data_root) {
  for(auto &r : rows) {
    std::string name = str(r, "Ticker");
    for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
    std::error_code ec;
    r["TAM_Report"] = !data_root.empty() && !name.empty() && fs::exists(data_root + "/all_stocks/" + name + "/" + name + ".html", ec)
                          ? "all_stocks/" + name + "/" + name + ".html" : "";
  }
}

bool stamp_epoch(const std::string &stamp, int64_t &out) {
  static const std::regex re("^(\\d{4})(\\d{2})(\\d{2})_(\\d{2})(\\d{2})(\\d{2})$");
  std::smatch m;
  if(!std::regex_match(stamp, m, re)) return false;
  cal::Date d{std::stoi(m[1]), std::stoi(m[2]), std::stoi(m[3])};
  out = (int64_t)cal::from_et(d, std::stoi(m[4]) * 60 + std::stoi(m[5]), std::stoi(m[6]));
  return true;
}

std::string stamp_generated(const std::string &s) {
  if(s.size() != 15) return s;
  return s.substr(0, 4) + "-" + s.substr(4, 2) + "-" + s.substr(6, 2) + " " + s.substr(9, 2) + ":" + s.substr(11, 2) + ":" + s.substr(13, 2);
}

std::string published_stamp(const std::string &reports, const std::string &file, const std::string &prefix) {
  std::error_code ec;
  auto mt = fs::last_write_time(file, ec);
  if(ec) return "";
  auto sys = std::chrono::time_point_cast<std::chrono::seconds>(mt - fs::file_time_type::clock::now() + std::chrono::system_clock::now());
  int64_t written = (int64_t)std::chrono::system_clock::to_time_t(sys);
  static const std::regex st("_(\\d{8}_\\d{6})\\.csv$");
  std::string best;
  for(const std::string &dir : {reports + "/archive", reports + "/archive/history"}) {
    for(auto &e : fs::directory_iterator(dir, ec)) {
      std::string name = e.path().filename().string();
      std::smatch m;
      if(name.rfind(prefix + "_", 0) != 0 || !std::regex_search(name, m, st)) continue;
      if(name.size() != prefix.size() + 1 + 15 + 4) continue;   // <prefix>_<stamp>.csv, not a longer list name
      int64_t at;
      std::string s = m[1].str();
      if(stamp_epoch(s, at) && at <= written && s > best) best = s;
    }
  }
  return best;
}

std::string session_page(const std::string &csv, const std::string &phase, const std::string &stamp, bool legacy,
                         const std::string &tam_root) {
  std::vector<Row> rows = rows_from_list_csv(csv);
  set_tam_reports(rows, tam_root);
  if(!legacy) for(auto &r : rows) single_entry(r);
  int64_t epoch = 0;
  stamp_epoch(stamp, epoch);
  int sday = session_day_of(rows, clock_of(epoch).day);
  return public_text(render_session(rows, sday, phase, stamp_generated(stamp), epoch, legacy));
}

std::string movers_page(const std::string &csv, const std::string &phase, const std::string &stamp) {
  Table t;
  parse_csv(csv, t);
  std::vector<Row> rows;
  for(size_t r = 0; r < t.size(); r++) {
    Row row = json::object();
    for(auto &c : t.columns) row[c] = cell_value(t.cell(r, c));
    rows.push_back(row);
  }
  int64_t epoch = 0;
  stamp_epoch(stamp, epoch);
  return public_text(render_movers(rows, t.has("AH_Volume"), phase, stamp_generated(stamp), epoch));
}

std::string report_page(const std::string &day_csv, const std::string &cand_csv, const std::string &universe_csv,
                        const json &regime, const std::string &stamp, bool legacy, const std::string &tam_root) {
  std::vector<Row> keep = rows_from_list_csv(day_csv), results = rows_from_list_csv(cand_csv);
  set_tam_reports(keep, tam_root);
  set_tam_reports(results, tam_root);
  if(!legacy) for(auto &r : keep) single_entry(r);
  Table u;
  parse_csv(universe_csv, u);
  int64_t epoch = 0;
  stamp_epoch(stamp, epoch);
  auto ns = next_session(clock_of(epoch));
  std::string note = report_note(u.size(), u.size() ? u.cell(0, "Source") : "", results.size());
  return public_text(render_report(results, stamp_generated(stamp), note, "../../../", keep, ns.first, ns.second, regime, legacy));
}

std::string night_page(const std::string &csv, const std::string &stamp, bool, bool chart) {
  int64_t epoch = 0;
  if(!stamp_epoch(stamp, epoch)) return "";
  std::string why;
  return osa::lists::night::html_from_csv(csv, (Ts)epoch, chart, why);
}

// tonight's quote history under a data root (the old OSA: var/osa_sip/night, else proc/osa_sip/night), read only
std::vector<json> night_history(const std::string &root, int64_t epoch) {
  std::vector<json> out;
  cal::EtTime et = cal::to_et((Ts)epoch);
  long days = cal::days_from_civil(et.date);
  if(et.minute < 4 * 60) days -= 1;                       // before 04:00 the night belongs to the evening before
  std::string name = cal::iso(cal::civil_from_days(days)) + ".jsonl";
  for(const char *d : {"/var/osa_sip/night/", "/proc/osa_sip/night/"}) {
    std::string text;
    if(!read_file(root + d + name, text)) continue;
    size_t s = 0;
    while(s < text.size()) {
      size_t e = text.find('\n', s);
      std::string line = text.substr(s, e == std::string::npos ? std::string::npos : e - s);
      if(!line.empty()) {                                 // the passes up to the run (the old OSA drew it then)
        json j = json::parse(line, nullptr, false);
        Ts t = 0;
        if(!j.is_discarded() && j.is_object() && (!j.contains("time") || !j["time"].is_string() ||
                                                  !cal::parse_time(j["time"].get<std::string>(), t) || t <= (Ts)epoch))
          out.push_back(j);
      }
      if(e == std::string::npos) break;
      s = e + 1;
    }
    break;
  }
  return out;
}

PublishedResult render_published(const PublishedOptions &o) {
  PublishedResult res;
  // a summary timeline from a published list, at its run's time (phase "" = the day list, night = the overnight list)
  auto summary = [&](const std::string &csv, const std::string &phase, const std::string &stamp) {
    if(!o.charts) return;
    int64_t epoch = 0;
    if(!stamp_epoch(stamp, epoch)) return;
    std::vector<Row> rows = rows_from_list_csv(csv);
    if(phase == "night") rows = charts::night_chart_rows(rows, night_history(o.from, epoch));
    charts::DrawOptions dopt;
    dopt.dpi = o.dpi; dopt.archive = false; dopt.plan = false; dopt.click_map = false;
    charts::DrawResult dr;
    if(charts::write_summary_chart(o.out, rows, nullptr, clock_of(epoch), "", phase, dopt, dr)) {
      res.charts++;
      for(auto &f : dr.files) res.files.push_back(f);
    } else if(!rows.empty()) res.errors.push_back(charts::summary_chart_name(phase) + ": not drawn");
  };
  const std::string reports = o.from + "/" + REPORTS, out = o.out + "/" + REPORTS;
  auto file = [&](const std::string &name) { return reports + name; };
  auto emit = [&](const std::string &name, const std::string &body) {
    if(body.empty()) { res.errors.push_back(name + ": nothing rendered"); return; }
    if(put(res.files, o.out, std::string(REPORTS) + name, body)) return;
    res.errors.push_back("cannot write " + out + name);
  };
  auto stamp_of = [&](const std::string &given, const std::string &name, const std::string &prefix) {
    return !given.empty() ? given : published_stamp(reports, file(name), prefix);
  };
  // the session lists and their gainers
  for(std::string ph : {"pre", "regular", "post"}) {
    const std::string &given = ph == "pre" ? o.stamp_pre : ph == "regular" ? o.stamp_regular : o.stamp_post;
    std::string list = "sip_daytrade_top10_" + ph + ".csv", text;
    if(read_file(file(list), text)) {
      std::string st = stamp_of(given, list, "sip_daytrade_top10_" + ph);
      if(st.empty()) res.errors.push_back(list + ": no archived run for it");
      else {
        summary(text, ph, st);
        emit("sip_daytrade_" + ph + ".inc.html", session_page(text, ph, st, o.legacy, o.from));
      }
    } else res.missing.push_back(list);
    std::string mv = "sip_movers_" + ph + ".csv";
    if(read_file(file(mv), text)) {
      std::string st = stamp_of(given, mv, "sip_candidates");
      if(st.empty()) res.errors.push_back(mv + ": no archived run for it");
      else emit("sip_movers_" + ph + ".inc.html", movers_page(text, ph, st));
    } else res.missing.push_back(mv);
  }
  // the overnight list
  {
    std::string list = "sip_daytrade_top10_night.csv", text;
    if(read_file(file(list), text)) {
      std::string st = stamp_of(o.stamp_night, list, "sip_daytrade_top10_night");
      if(!st.empty()) summary(text, "night", st);
      std::error_code ec;
      bool chart = fs::exists(o.out + "/" + REPORTS + "charts/sip_daytrade_summary_night.png", ec);
      if(st.empty()) res.errors.push_back(list + ": no archived run for it");
      else emit("sip_daytrade_night.inc.html", night_page(text, st, o.legacy, chart));
    } else res.missing.push_back(list);
  }
  // the report (the Blended tab)
  {
    std::string day, cand;
    if(read_file(file("sip_daytrade_top10.csv"), day) && read_file(file("sip_candidates.csv"), cand)) {
      std::string st = stamp_of(o.stamp_report, "sip_candidates.csv", "sip_candidates");
      if(st.empty()) res.errors.push_back("sip_candidates.csv: no archived run for it");
      else {
        std::string uni = read_or_empty(reports + "archive/sip_universe_" + st + ".csv");
        if(uni.empty()) uni = read_or_empty(reports + "archive/history/sip_universe_" + st + ".csv");
        json regime;
        std::string why;
        if(!read_json(o.regime.empty() ? o.from + "/var/market_regime/regime.json" : o.regime, regime, why)) regime = json();
        summary(day, "", st);
        emit("sip_report.inc.html", report_page(day, cand, uni, regime, st, o.legacy, o.from));
      }
    } else res.missing.push_back("sip_daytrade_top10.csv / sip_candidates.csv");
  }
  return res;
}

}  // namespace osa::sip::pages
