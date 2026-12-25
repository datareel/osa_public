// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_tools.h"

#include <cmath>
#include <cstdio>
#include <filesystem>
#include <ostream>

#include "calendar.h"
#include "hold_models.h"
#include "hold_run.h"
#include "json_io.h"

namespace osa::hdata {
namespace fs = std::filesystem;
using Json = osa::J;

namespace {
const std::vector<ParamField> &fields_of(const std::string &model) { return model == "tam" ? tam_param_fields() : fam_param_fields(); }

std::string text_of(const Json &j, const char *k) { return j.is_object() && j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : ""; }
std::string fixed(double v, int n) {
  char b[48];
  snprintf(b, sizeof b, "%.*f", n, v);
  return b;
}
std::string value_text(const ParamField &f, double v) { return f.integer ? fixed(v, 0) : Json(v).dump(); }

// the newer place first: what osa_prod wrote, else the book it started from
bool read_report(const CorePaths &p, const std::string &model, const std::string &name, Json &j) {
  const std::string rel = "/screeners/" + model + "/reports/" + model + name;
  return osa::read_json(p.out_root + rel, j) || osa::read_json(p.core_in + rel, j);
}

void show_plans(const CorePaths &p, const ToolConfig &c, const std::string &label, std::ostream &out) {
  Json s, b;
  out << label << "\n";
  if(read_report(p, c.model, "_summary.json", s)) {
    out << "  last run " << (text_of(s, "generated").empty() ? "-" : text_of(s, "generated")) << ", top:";
    if(s.contains("top10") && s["top10"].is_array())
      for(const Json &t : s["top10"])
        if(t.is_string()) out << " " << t.get<std::string>();
    out << "\n";
  } else out << "  no run yet\n";
  if(!read_report(p, c.model, "_plans.json", b) || !b.is_object()) return;
  int open = 0, n = 0, wins = 0;
  double sum = 0;
  const Json none = Json::array();
  const Json &active = b.contains("active") && b["active"].is_array() ? b["active"] : none, &closed = b.contains("closed") && b["closed"].is_array() ? b["closed"] : none;
  for(const Json &x : active) open += text_of(x, "status") == "OPEN";
  for(const Json &x : closed) {
    if(!x.is_object() || !x.contains("result_pct") || !x["result_pct"].is_number()) continue;
    const double r = x["result_pct"].get<double>();
    n++;
    wins += r > 0;
    sum += r;
  }
  out << "  plans: " << active.size() << " active (" << open << " open), " << closed.size() << " closed; results of the closed: ";
  if(n) out << n << " trades, " << wins << " wins (" << fixed(100.0 * wins / n, 0) << "%), average " << fixed(100 * sum / n, 1) << "%\n";
  else out << "none\n";
}

// what the trading cores that follow this plan book made of it
void show_trading(const ToolConfig &c, const std::string &model_core, std::ostream &out) {
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(c.prod_root + "/cores", ec)) {
    Json j, b;
    if(!osa::read_json(e.path().string() + "/core.json", j) || text_of(j, "model") != c.model + "_rules") continue;
    if((text_of(j, "osa_core").empty() ? std::string("main") : text_of(j, "osa_core")) != model_core) continue;
    if(!osa::read_json(e.path().string() + "/hold/book.json", b) || !b.is_object() || !b.contains("closed") || !b["closed"].is_array()) continue;
    int n = 0, wins = 0;
    double net = 0;
    for(const Json &x : b["closed"]) {
      auto units = [&](const char *k) { return x.is_object() && x.contains(k) && x[k].is_number() ? x[k].get<double>() / PX_SCALE : 0.0; };
      if(units("invested") <= 0) continue;   // never bought
      n++;
      wins += units("realized") > 0;
      net += units("realized");
    }
    out << "  traded by " << e.path().filename().string() << ": " << n << " closed, " << wins << " wins, " << (net < 0 ? "-$" : "$") << fixed(std::fabs(net), 2) << "\n";
  }
}

struct Pair {
  CorePaths main, test;
  HoldParams a, b;   // main's, the test core's
};
bool load_pair(const ToolConfig &c, Pair &p, std::ostream &out) {
  std::string why;
  std::error_code ec;
  if(c.core == "main") why = "a test core, not main";
  p.main = core_paths(c.prod_root, c.osa_root, c.output_root, c.model, "main");
  p.test = core_paths(c.prod_root, c.osa_root, c.output_root, c.model, c.core);
  if(why.empty() && !fs::exists(p.test.core_in, ec) && !fs::exists(p.test.out_root, ec)) why = "no " + c.model + " core " + c.core;
  if(why.empty() && HoldParams::load(fields_of(c.model), p.main.params_file, p.a, why) && HoldParams::load(fields_of(c.model), p.test.params_file, p.b, why)) return true;
  out << "refused: " << why << "\n";
  return false;
}
int show_diff(const ToolConfig &c, const Pair &p, std::ostream &out) {
  int n = 0;
  for(const ParamField &f : fields_of(c.model))
    if(p.a.get(f.name) != p.b.get(f.name)) {
      out << "  " << f.name << ": " << value_text(f, p.a.get(f.name)) << " -> " << value_text(f, p.b.get(f.name)) << "\n";
      n++;
    }
  if(!n) out << "  none\n";
  return n;
}
}  // namespace

int compare(const ToolConfig &c, std::ostream &out) {
  Pair p;
  if(!load_pair(c, p, out)) return 1;
  show_plans(p.main, c, c.model + " main", out);
  show_trading(c, "main", out);
  show_plans(p.test, c, c.model + " " + c.core, out);
  show_trading(c, c.core, out);
  out << "parameters that differ (main -> " << c.core << "):\n";
  show_diff(c, p, out);
  return 0;
}

int promote(const ToolConfig &c, std::ostream &out) {
  Pair p;
  if(!load_pair(c, p, out)) return 1;
  // no file at all: the run would use the built-in values, which is not a set someone chose to promote
  std::error_code ec;
  if(!fs::exists(p.test.params_file, ec)) {
    out << "refused: " << c.core << " has no parameter file (" << p.test.params_file << ")\n";
    return 1;
  }
  out << "main's parameters that change:\n";
  if(!show_diff(c, p, out)) {
    out << "nothing to do\n";
    return 0;
  }
  if(!c.apply) {
    out << "nothing written: add --apply\n";
    return 0;
  }
  const cal::EtTime t = cal::to_et(c.now);
  if(!c.force && cal::is_trading_day(t.date) && t.minute >= 4 * 60 && t.minute < 20 * 60) {
    out << "refused: a trading day between 04:00 and 20:00 (the main core's plans are followed now); after 20:00, or --force\n";
    return 1;
  }
  const std::string dir = c.prod_root + "/etc/hold/" + c.model + "/main", file = dir + "/params.json";
  std::string old, why, stamp;
  for(char ch : cal::et_iso(c.now))
    if(ch >= '0' && ch <= '9') stamp += ch;
  // the file main runs on now, also when that is still the old OSA's
  if(osa::read_text(p.main.params_file, old) && !osa::atomic_write(file + ".prev_" + stamp, old, &why)) {
    out << "refused: cannot keep the old file: " << why << "\n";
    return 1;
  }
  Json params = Json::object();
  for(const ParamField &f : fields_of(c.model)) {
    if(f.integer) params[f.name] = p.b.geti(f.name);
    else params[f.name] = p.b.get(f.name);
  }
  const Json doc{{"_comment", "from " + c.model + " core " + c.core + ", " + cal::et_iso(c.now)}, {"params", params}};
  if(!osa::atomic_write(file, doc.dump(1) + "\n", &why)) {
    out << "refused: " << why << "\n";
    return 1;
  }
  out << "written: " << file << "\n" << (old.empty() ? "undo: remove it (main ran on the built-in values)\n" : "undo: copy " + file + ".prev_" + stamp + " back over it\n")
      << "main uses it from its next run\n";
  return 0;
}

}  // namespace osa::hdata
