// SPDX-License-Identifier: GPL-3.0-or-later
// sip_core_lists.cpp: see sip_core_lists.h
#include "sip_core_lists.h"

#include <algorithm>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <set>

#include "json_io.h"
#include "output_root.h"
#include "settings.h"

namespace fs = std::filesystem;

namespace osa::sip {

namespace {

// the run's records and the model params: production's in every core's run (the old OSA's shadow run)
const std::set<std::string> &refused_keys() {
  static const std::set<std::string> k = {"etf_effective", "premium_effective", "employees_effective",
                                          "crowdfunding_effective", "macro_record", "market_regime", "model_params",
                                          "extra"};
  return k;
}

// ---- Selection switches (docs/sip_plan.md "Selection switches") ----
// The per-core list settings that are not in etc/sip_gather.json: each default is today's list.
// Other default-off list settings go next to this block.
const ojson &selection_defaults() {
  static const ojson d = {{"sel_active_stocks", true}, {"sel_active_by", "avg_volume"}, {"sel_growth_pool", 150},
                          {"sel_movers", true}, {"sel_gainers", true}, {"sel_news", true},
                          {"sel_picks_owner", true}, {"sel_picks_news", true}, {"sel_picks_premarket", true},
                          {"sel_picks_gap", true}, {"sel_picks_finviz", true},
                          {"sel_order", "day_trade_score"}, {"sel_score_floor", true}, {"sel_points_off", true},
                          {"sel_price_tier", true}, {"sel_held_places", true},
                          {"sel_hv_source", "off"}, {"sel_hv_min_rel", 3}, {"sel_hv_lookback_days", 20},
                          {"sel_hv_min_change", 0.0}, {"sel_hv_max_change", 0.10}, {"sel_hv_min_price", 0},
                          {"sel_hv_max_price", 0}, {"sel_hv_min_dollars", 50000}, {"sel_hv_max", 10},
                          {"sel_hv_min_growth", 0}, {"sel_hv_places", 0},
                          {"sel_universe", "screener"}, {"sel_hv_x_score", true}, {"sel_tickers", true}};
  return d;
}
const std::set<std::string> &selection_choices(const std::string &k) {
  static const std::set<std::string> by = {"avg_volume", "hourly_growth"};
  static const std::set<std::string> order = {"day_trade_score", "hourly_growth", "screen_rank"};
  static const std::set<std::string> hv = {"off", "add", "replace"};
  static const std::set<std::string> universe = {"screener", "hourly_volume"};
  static const std::set<std::string> none;
  return k == "sel_active_by" ? by : k == "sel_order" ? order : k == "sel_hv_source" ? hv : k == "sel_universe" ? universe : none;
}

bool name_ok(const std::string &n) {
  if(n.empty() || n.size() > 64) return false;
  for(char c : n)
    if(!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_')) return false;
  return true;
}

// the same JSON kind (an integer and a float are both numbers)
bool same_kind(const ojson &a, const ojson &b) {
  if(a.is_number() && b.is_number()) return true;
  if(a.is_null()) return true;   // a setting whose default is null (none): any value
  return a.type() == b.type();
}

bool read_ojson(const std::string &path, ojson &out, std::string &why) {
  std::string text;
  if(!read_text(path, text)) return (why = "cannot read " + path), false;
  out = ojson::parse(text, nullptr, false);
  if(out.is_discarded()) return (why = path + ": not JSON"), false;
  return true;
}

std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}

}  // namespace

bool parse_core_lists(const ojson &obj, const ojson &base, CoreListsConfig &out, std::string &why) {
  CoreListsConfig c;
  if(!obj.is_object()) return (why = "not a JSON object"), false;
  if(!obj.contains("schema") || !obj["schema"].is_string() || obj["schema"].get<std::string>() != "sip_core_lists/1")
    return (why = "schema must be \"sip_core_lists/1\""), false;
  for(auto it = obj.begin(); it != obj.end(); ++it) {
    const std::string &k = it.key();
    if(k == "schema") continue;
    if(k == "_comment" || k == "comment" || k == "note") {
      if(!it->is_string()) return (why = k + " must be text"), false;
      continue;
    }
    if(k != "cores") return (why = "unknown key " + k), false;
    if(!it->is_object()) return (why = "cores must be an object {osa_core: {settings key: value}}"), false;
    for(auto ct = it->begin(); ct != it->end(); ++ct) {
      if(!name_ok(ct.key())) return (why = "cores: " + ct.key() + " is not an old OSA core name (a-z, 0-9, _)"), false;
      if(!ct->is_object()) return (why = "cores." + ct.key() + " must be an object"), false;
      for(auto st = ct->begin(); st != ct->end(); ++st) {
        std::string w = "cores." + ct.key() + "." + st.key();
        if(refused_keys().count(st.key())) return (why = w + ": production's record or model params, not a core's own"), false;
        if(selection_defaults().contains(st.key())) {   // a selection switch (not in etc/sip_gather.json)
          const ojson &d = selection_defaults()[st.key()];
          if(!same_kind(d, st.value())) return (why = w + ": must be a " + std::string(d.type_name())), false;
          const auto &ch = selection_choices(st.key());
          if(!ch.empty() && !ch.count(st.value().get<std::string>())) return (why = w + ": not one of its choices"), false;
          continue;
        }
        if(!base.is_object() || !base.contains(st.key())) return (why = w + ": not a SIP run setting (etc/sip_gather.json)"), false;
        if(!same_kind(base[st.key()], st.value()))
          return (why = w + ": must be a " + std::string(base[st.key()].type_name()) + " like etc/sip_gather.json's"), false;
      }
      c.cores[ct.key()] = *ct;
    }
  }
  out.cores = c.cores;
  return true;
}

bool load_core_lists(const std::string &prod_data, const std::string &repo, CoreListsConfig &out, std::string &why) {
  out = CoreListsConfig();
  auto first = [&](const std::string &name) {
    for(const std::string &root : {prod_data, repo}) {
      if(root.empty()) continue;
      std::error_code ec;
      std::string p = root + "/etc/" + name;
      if(fs::exists(p, ec)) return p;
    }
    return std::string();
  };
  std::string p = first("sip_core_lists.json");
  if(p.empty()) return true;   // no file: production's settings for every core
  std::string bp = first("sip_gather.json");
  ojson base, j;
  if(bp.empty() || !read_ojson(bp, base, why)) return (why = "the SIP run settings (etc/sip_gather.json): " + (bp.empty() ? std::string("none") : why)), false;
  base.erase("_comment");
  if(!read_ojson(p, j, why)) return false;
  std::string e;
  if(!parse_core_lists(j, base, out, e)) return (why = p + ": " + e), false;
  out.path = p;
  return true;
}

std::vector<CoreListTarget> core_list_targets(const std::string &prod_data, std::vector<std::string> &notes) {
  std::map<std::string, CoreListTarget> by;
  std::error_code ec;
  std::vector<std::string> names;
  for(auto &e : fs::directory_iterator(fs::path(prod_data) / "cores", ec))
    if(e.is_directory(ec) && fs::exists(e.path() / "core.json", ec)) names.push_back(e.path().filename().string());
  std::sort(names.begin(), names.end());
  for(const std::string &n : names) {
    J j;
    std::string e;
    std::string p = (fs::path(prod_data) / "cores" / n / "core.json").string();
    if(!read_json(p, j, &e)) { notes.push_back(n + ": core.json not read (" + e + "): skipped"); continue; }
    CoreConfig cfg;
    std::vector<std::string> errs;
    if(!load_core_config(j, cfg, errs)) {
      notes.push_back(n + ": core.json refused (" + (errs.empty() ? std::string("?") : errs.front()) + "): skipped");
      continue;
    }
    if(!cfg.enabled || is_hold_model(cfg.model) || cfg.osa_core.empty()) continue;
    CoreListTarget &t = by[cfg.osa_core];
    t.osa_core = cfg.osa_core;
    t.cores.push_back(n);
    if(cfg.trade.plan_side == "short") t.short_side = true;
  }
  std::vector<CoreListTarget> out;
  for(auto &kv : by) out.push_back(kv.second);
  return out;
}

ojson overlay_for(const CoreListsConfig &cfg, const CoreListTarget &t, const ojson &run_settings, std::string &note) {
  auto it = cfg.cores.find(t.osa_core);
  ojson ov = it == cfg.cores.end() ? ojson::object() : it->second;
  if(t.short_side) {
    ojson st = ov.contains("short_top") ? ov["short_top"]
             : run_settings.is_object() && run_settings.contains("short_top") ? run_settings["short_top"] : ojson(0);
    if(!st.is_number() || st.get<double>() <= 0) {
      ov["short_top"] = 10;
      note = "short_top 10: a core trades the short list and its settings set none";
    }
  }
  return ov;
}

bool production_run_complete(const std::string &run_dir) {
  std::error_code ec;
  if(!fs::exists(fs::path(run_dir) / "inputs/meta.json", ec)) return false;
  if(fs::exists(fs::path(run_dir) / "out/lists.json", ec)) return true;   // the old OSA's driver
  ojson g;
  std::string why;
  if(!read_ojson((fs::path(run_dir) / "gather.json").string(), g, why) || !g.is_object()) return false;
  return !g.contains("error");
}

std::string newest_production_inputs(const std::string &out_root, const std::string &osa_data) {
  for(const std::string &root : {out_root, osa_data}) {
    if(root.empty()) continue;
    fs::path dir = fs::path(root) / "var/osa_sip_run_cpp/driver";
    std::error_code ec;
    std::set<std::string> stamps;
    for(auto &e : fs::directory_iterator(dir, ec))
      if(e.is_directory(ec)) stamps.insert(e.path().filename().string());
    for(auto r = stamps.rbegin(); r != stamps.rend(); ++r)
      if(production_run_complete((dir / *r).string())) return (dir / *r / "inputs").string();
  }
  return "";
}

std::vector<CoreListResult> run_core_lists(const CoreListsOptions &o) {
  std::vector<CoreListResult> out;
  ojson meta;
  std::string why;
  ojson run_settings = ojson::object();
  if(read_ojson(o.inputs + "/meta.json", meta, why) && meta.is_object() && meta.contains("settings")) run_settings = meta["settings"];
  for(const CoreListTarget &t : o.targets) {
    CoreListResult r;
    r.osa_core = t.osa_core;
    r.data_root = o.out_root + "/cores/" + t.osa_core;
    r.overlay = overlay_for(o.config, t, run_settings, r.note);
    RunOptions ro;
    ro.inputs = o.inputs;
    ro.data_root = r.data_root;
    ro.settings_overlay = r.overlay;
    ro.legacy_columns = o.legacy_columns;
    ro.now_utc = o.now_utc;
    ro.charts = false;      // the charts are production's (CPU); the cores trade the CSV files
    ro.gainers = false;     // the gainers file is production's
    r.run = run_plan(ro);
    out.push_back(r);
  }
  return out;
}

NoScoreStep no_score_step(int rc, int runs_before) {
  NoScoreStep s;
  if(rc != 4) return s;
  s.runs = std::max(0, runs_before) + 1;
  s.fail = s.runs >= kNoScoreFailRuns;
  s.text = s.fail ? "no stock scored " + std::to_string(s.runs) + " production runs in a row (an outage): FAIL"
                  : "waiting for the first picks: no stock scored yet (" + std::to_string(s.runs) + " run" + (s.runs > 1 ? "s" : "") +
                        " in a row, a FAIL at " + std::to_string(kNoScoreFailRuns) + "; the old lists stay)";
  return s;
}

// ------------------------------------------------------------------------------------------- osa_services sip cores
int core_lists_main(const std::vector<std::string> &args, const char *repo_dir) {
  auto usage = []() {
    std::cerr << "usage: osa_services sip cores [--inputs DIR | --latest] [--data DIR] [--force] [--dry-run] [--now UTC_SECONDS]\n"
                 "       each core's own SIP lists from one production run (docs/sip_plan.md \"Each core's own lists\")\n";
    return 64;
  };
  std::map<std::string, std::string> opt;
  for(size_t i = 0; i < args.size(); i++) {
    const std::string &a = args[i];
    if(a == "--latest" || a == "--force" || a == "--dry-run") opt[a] = "1";
    else if((a == "--inputs" || a == "--data" || a == "--now") && i + 1 < args.size()) opt[a] = args[++i];
    else return usage();
  }
  std::string prod_root = data_root(), repo = repo_dir ? repo_dir : "", osa = env("OSA_DATA"), home = env("HOME");
  if(prod_root.empty()) { std::cerr << "osa_services sip cores: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n"; return 2; }
  // where the files go: the output root (staging until the takeover hands the old OSA's root over), never the old OSA's
  // data before that (output_root.h)
  std::string out_root = opt.count("--data") ? opt["--data"] : read_output_root(prod_root).root;
  if(!output_allowed(prod_root, out_root, osa) || (!home.empty() && !output_allowed(prod_root, out_root, home + "/osa_data"))) {
    std::cerr << "osa_services sip cores: refused: " << out_root << " is the old OSA's data root (osa_prod writes staging until the takeover hands the root over)\n";
    return 2;
  }
  std::string inputs;
  if(opt.count("--inputs")) inputs = opt["--inputs"];
  else if(opt.count("--latest")) inputs = newest_production_inputs(out_root, osa);
  else return usage();
  std::vector<std::string> notes;
  CoreListsOptions o;
  o.out_root = out_root;
  o.inputs = inputs;
  o.targets = core_list_targets(prod_root, notes);
  std::string why;
  if(!load_core_lists(prod_root, repo, o.config, why)) { std::cerr << "osa_services sip cores: " << why << " (nothing written)\n"; return 2; }
  RunOptions po;   // etc/sip_plan.json (one entry after the takeover, D20), as the production run
  if(!apply_plan_settings(po, prod_root, repo, why)) { std::cerr << "osa_services sip cores: " << why << " (nothing written)\n"; return 2; }
  o.legacy_columns = po.legacy_columns;
  o.now_utc = opt.count("--now") ? std::atoll(opt["--now"].c_str()) : 0;
  ojson rep = {{"inputs", inputs}, {"out_root", out_root}, {"config", o.config.path.empty() ? ojson("none") : ojson(o.config.path)},
               {"provider_calls", 0}, {"notes", notes}};
  ojson tl = ojson::array();
  for(auto &t : o.targets) tl.push_back({{"osa_core", t.osa_core}, {"cores", t.cores}, {"short_side", t.short_side}});
  rep["targets"] = tl;
  if(inputs.empty()) {   // no production run yet: nothing to do (not a failure: the run before the first gather)
    rep["skipped"] = "no complete production run under " + out_root + "/var/osa_sip_run_cpp/driver" +
                     (osa.empty() ? std::string() : " or the old OSA's");
    std::cout << rep.dump(1) << "\n";
    return 0;
  }
  // once per production run (the old OSA: one shadow run on each new production run, once even if it fails)
  std::string state_path = prod_root + "/var/sip/core_lists/state.json";
  ojson state;
  std::string e2;
  if(!read_ojson(state_path, state, e2) || !state.is_object()) state = ojson::object();
  if(opt.count("--latest") && !opt.count("--force") && state.value("inputs", std::string()) == inputs) {
    rep["skipped"] = "this production run's lists are done (" + state.value("at", std::string("?")) + ")";
    std::cout << rep.dump(1) << "\n";
    return 0;
  }
  if(opt.count("--dry-run")) {
    ojson ov = ojson::object();
    ojson meta, rs = ojson::object();
    std::string w;
    if(read_ojson(inputs + "/meta.json", meta, w) && meta.contains("settings")) rs = meta["settings"];
    for(auto &t : o.targets) { std::string note; ov[t.osa_core] = overlay_for(o.config, t, rs, note); }
    rep["dry_run"] = true;
    rep["overlays"] = ov;
    std::cout << rep.dump(1) << "\n";
    return 0;
  }
  int rc = 0;
  ojson cores = ojson::object();
  const ojson before = state.contains("cores") && state["cores"].is_object() ? state["cores"] : ojson::object();
  for(auto &r : run_core_lists(o)) {
    ojson c = {{"rc", r.run.rc}, {"data", r.data_root}, {"own_settings", r.overlay}, {"day_picks", r.run.day_picks},
               {"session_picks", r.run.session_picks}, {"short_picks", r.run.short_picks}, {"shorts_written", r.run.shorts_written},
               {"phase", r.run.phase}};
    if(!r.note.empty()) c["note"] = r.note;
    if(!r.run.error.empty()) c["error"] = r.run.error;
    if(r.run.rc != 0 && r.run.rc != 4) rc = 1;   // 4: nothing scored (the old lists stay), as production's run
    // 12/24: a run that scored nothing waits for the first picks; the same for kNoScoreFailRuns runs is a FAIL
    int prev = 0;
    if(before.contains(r.osa_core) && before[r.osa_core].is_object() && before[r.osa_core].contains("no_score_runs") &&
       before[r.osa_core]["no_score_runs"].is_number_integer())
      prev = before[r.osa_core]["no_score_runs"].get<int>();
    NoScoreStep ns = no_score_step(r.run.rc, prev);
    if(ns.runs > 0) {
      c["no_score_runs"] = ns.runs;
      if(ns.fail) {
        c["error"] = r.run.error + "; " + ns.text;
        rc = 1;
      } else {
        c.erase("error");
        c["waiting"] = ns.text;
      }
    }
    cores[r.osa_core] = c;
  }
  rep["cores"] = cores;
  time_t now = std::time(nullptr);
  char at[32];
  std::strftime(at, sizeof at, "%Y-%m-%dT%H:%M:%SZ", std::gmtime(&now));
  ojson st = {{"schema", "sip_core_lists_state/1"}, {"inputs", inputs}, {"at", at}, {"rc", rc}, {"cores", cores}};
  if(!atomic_write(state_path, st.dump(1) + "\n")) std::cerr << "osa_services sip cores: cannot write " << state_path << "\n";
  std::cout << rep.dump(1) << "\n";
  return rc;
}

}  // namespace osa::sip
