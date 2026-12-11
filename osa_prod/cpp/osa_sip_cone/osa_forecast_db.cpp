/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// osa_forecast_db: the OSA forecast database (forecast_db.h), a
// DataReel 7 object database of the forecast cone: one POD per ET day,
// ForecastDay > ForecastSession > Forecast > ForecastHorizon / Score,
// every object typed with its own plain-words narrative.
//
//   osa_forecast_db [--data DIR] [--var DIR] [--db DIR] --once
//                          read what is new (the scorer runs it after each pass); then the
//                          text export of each closed day that changed (after a round trip)
//   osa_forecast_db --rebuild            make every day again from the JSONL files
//   osa_forecast_db --stats
//   osa_forecast_db --query [--ticker T] [--day D] [--session S] [--kind forecast|score] [--from D] [--to D]
//                   [--limit N]          one JSON line per Forecast / Score object, in time order
//   osa_forecast_db --check DAY          the day's tree, sequences, keys and commit block are sound
//   osa_forecast_db --export DAY [--out FILE]      the day's text export (default <db>/forecast/export/YYYY/MM/DD.txt)
//   osa_forecast_db --import DAY --from FILE [--into DIR]   a day made again from its export
//   osa_forecast_db --roundtrip DAY      export, import into scratch, export again: byte-identical
//   osa_forecast_db --show DAY [--ticker T]        the day's narratives, in tree order
//   osa_forecast_db --keys DAY           every index entry (index, 40 key bytes hex, value) in index order
// ----------------------------------------------------------- //
#include <cstdio>
#include <stdexcept>
#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>

#include "osa_db_paths.h"
#include "forecast_db.h"
#include <csignal>
#include "osa_dayrepl.h"     // 11/19/2026: the days on the gxObjRepl replication root
#include "cone_vector.h"     // forecast/cone/v1: one vector per cone, class "cones" in the node

using namespace fcdb;

static void usage() {
  std::cout << "osa_forecast_db: the forecast cone's DataReel 7 object database\n"
               "  --data DIR    default $OSA_DATA, else ~/osa_data (the JSONL: proc/osa_forecast/<day>/)\n"
               "  --var DIR     default $OSAvar, else <data>/var (the database: <var>/osa_forecast/oodb/YYYY/MM/DD)\n"
               "  --db DIR      the db root of the exports (default: <var>/../db with --var, else $OSAdb, else <data>/db)\n"
               "  --once | --rebuild | --stats\n"
               "  --query [--ticker T] [--day D] [--session S] [--kind forecast|score] [--from D] [--to D] [--limit N]\n"
               "  --check DAY | --roundtrip DAY | --show DAY [--ticker T] | --keys DAY (every index entry, hex)\n"
               "  --export DAY [--out FILE] | --import DAY --from FILE [--into DIR]\n"
               "  --repl-send | --repl-apply-spool IN --into DIR [--apply-secs N] | --repl-check DAY --into DIR\n"
               "                the replication root db/objrepl/forecast (osa_dayrepl.h: one object a day, its export)\n"
               "  --repl-similar-cone ID --repl-root R [--repl-conf F] [--k N]\n"
               "                the K cones nearest cone ID by forecast/cone/v1 (index forecast_cone_vec of the host's node)\n"
               "  --cone-vector ID [--day D]   the cone's forecast/cone/v1 vector from the database (one JSON line)\n";
}

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

static osaoodb::DayOps forecast_ops() {
  osaoodb::DayOps ops;
  ops.prog = "osa_forecast_db";
  ops.export_text = [](const std::string &root, const std::string &day, std::string &text, std::string &why) {
    DayStore st;
    if(!st.open(day_dir(root, day), day, false)) { why = "no database for " + day; return false; }
    return export_day(st, text, &why);
  };
  ops.import_text = [](const std::string &text, const std::string &day, const std::string &into, std::string &why) {
    return import_day(text, day, into, why);
  };
  ops.day_objects = [](const std::string &root, const std::string &day) {
    std::vector<osaoodb::DayOps::Extra> out;
    DayStore st;
    if(!st.open(day_dir(root, day), day, false)) return out;
    uint32_t d = osaoodb::ymd(day);
    st.consistent([&]() {
      out.clear();
      for(int64_t a : st.find_class(CLS_FORECAST)) {
        auto o = st.read(a);
        if(!o || o->cls != CLS_FORECAST) continue;
        Forecast &f = *(Forecast *)o.get();
        out.push_back({"cones", cone_object_id(f.id), encode_cone(d, f.id, cone_vector(f, horizons_of(st, f)))});
      }
    });
    return out;
  };
  return ops;
}

static bool read_file(const std::string &p, std::string &out) {
  std::ifstream in(p, std::ios::binary);
  if(!in) return false;
  out.assign((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  return true;
}

static int real_main(int argc, char **argv) {
  const char *home = getenv("HOME");
  std::string data = getenv("OSA_DATA") ? getenv("OSA_DATA") : std::string(home ? home : ".") + "/osa_data";
  std::string data_arg, var, db_arg, mode, day, out_file, from_file, into, repl_root, repl_conf;
  int apply_secs = 5;
  unsigned k_near = 10;
  std::string cone_id;
  Query q;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 < argc) dst = argv[++i]; };
    if(a == "--data") { val(data); data_arg = data; }
    else if(a == "--var") val(var);
    else if(a == "--db") val(db_arg);
    else if(a == "--once" || a == "--rebuild" || a == "--stats" || a == "--query") mode = a;
    else if(a == "--check" || a == "--export" || a == "--import" || a == "--roundtrip" || a == "--show" || a == "--keys") { mode = a; val(day); }
    else if(a == "--ticker") val(q.ticker);
    else if(a == "--day") val(q.day);
    else if(a == "--session") val(q.session);
    else if(a == "--kind") val(q.kind);
    else if(a == "--from") { if(mode == "--import") val(from_file); else val(q.from); }
    else if(a == "--to") val(q.to);
    else if(a == "--out") val(out_file);
    else if(a == "--into") val(into);
    else if(a == "--limit") { std::string v; val(v); q.limit = atol(v.c_str()); }
    else if(a == "--repl-send") mode = a;
    else if(a == "--repl-apply-spool") { mode = a; val(repl_root); }   // one node per host
    else if(a == "--repl-check") { mode = a; val(day); }
    else if(a == "--repl-root") val(repl_root);
    else if(a == "--repl-similar-cone" || a == "--cone-vector") { mode = a; val(cone_id); }
    else if(a == "--k") { std::string v; val(v); k_near = (unsigned)std::max(1, atoi(v.c_str())); }
    else if(a == "--repl-conf") val(repl_conf);
    else if(a == "--apply-secs") { std::string v; val(v); apply_secs = std::max(1, atoi(v.c_str())); }
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_forecast_db: unknown option " << a << "\n"; usage(); return 64; }
  }
  std::string var_arg = var;
  if(var.empty()) var = getenv("OSAvar") ? getenv("OSAvar") : data + "/var";
  std::string db = osadb::DbRootFor(db_arg, var_arg, data_arg, data);
  std::string root = db_dir(var);
  if(mode.empty()) { usage(); return 64; }
  if(!day.empty() && !iso_day(day)) { std::cerr << "osa_forecast_db: " << day << " is not YYYY-MM-DD\n"; return 64; }
  if(day.empty() && (mode == "--check" || mode == "--export" || mode == "--repl-check" || mode == "--import" || mode == "--roundtrip" ||
                     mode == "--show" || mode == "--keys")) { std::cerr << "osa_forecast_db: " << mode << " needs a DAY\n"; return 64; }

  if(mode == "--repl-send") {                  // the changed days to db/objrepl/forecast (cron, under flock)
    osaoodb::ReplRoot r;
    r.log = [](const std::string &m) { std::cerr << m << "\n"; };
    if(!r.open(data, "forecast", db)) { std::cerr << "osa_forecast_db: no replication root: " << r.why() << "\n"; return r.failed() ? 1 : 0; }
    std::string why;
    int n = osaoodb::send_changed(r, root, forecast_ops(), why);
    if(n < 0) { std::cerr << "osa_forecast_db: --repl-send: " << why << "\n"; return 1; }
    std::cout << "osa_forecast_db: " << n << " day(s) sent to " << r.root() << "\n";
    return r.errors() ? 1 : 0;
  }
  if(mode == "--repl-apply-spool") {
    if(repl_root.empty() || into.empty()) { usage(); return 64; }
    signal(SIGINT, on_signal); signal(SIGTERM, on_signal);
    return osaoodb::day_apply_spool(forecast_ops(), repl_root, into, apply_secs, g_stop);
  }
  if(mode == "--repl-check") {
    if(into.empty()) { usage(); return 64; }
    return osaoodb::check_day(forecast_ops(), root, into, day);
  }
  if(mode == "--cone-vector") {             // from the store: the vector the send puts in the node
    for(auto &d : db_days(root)) {
      if(!q.day.empty() && d != q.day) continue;
      if(cone_id.size() >= 8 && q.day.empty()) {   // the id starts YYYYMMDD
        std::string want = cone_id.substr(0, 4) + "-" + cone_id.substr(4, 2) + "-" + cone_id.substr(6, 2);
        if(d != want) continue;
      }
      DayStore st;
      if(!st.open(day_dir(root, d), d, false)) continue;
      std::string line;
      st.consistent([&]() {
        line.clear();
        for(int64_t a : st.find_class(CLS_FORECAST)) {
          auto o = st.read(a);
          if(!o || o->cls != CLS_FORECAST || ((Forecast *)o.get())->id != cone_id) continue;
          Forecast &f = *(Forecast *)o.get();
          line = nlohmann::json({{"id", f.id}, {"day", d}, {"spec", cone_spec_id()},
                                 {"vector", cone_vector(f, horizons_of(st, f))}}).dump();
        }
      });
      if(!line.empty()) { std::cout << line << "\n"; return 0; }
    }
    std::cerr << "osa_forecast_db: no cone " << cone_id << "\n";
    return 1;
  }
  if(mode == "--repl-similar-cone") {        // a root no process holds (the hub stopped, or a copy of it)
    if(repl_root.empty()) { usage(); return 64; }
    datareel::gxObjReplConfig cfg;
    std::string why;
    if(!osaoodb::load_copy_config(repl_conf, cfg, why)) { std::cerr << "osa_forecast_db: " << why << "\n"; return 2; }
    if(cfg.index.empty()) cfg.index = osaoodb::node_index_config();
    cfg.log = [](const std::string &) {};
    datareel::gxObjRepl node;
    int rc = node.Open(repl_root, cfg, datareel::gxObjRepl::COPY);
    if(rc == 4) rc = node.Open(repl_root, cfg, datareel::gxObjRepl::PRIMARY);
    if(rc != 0) { std::cerr << "osa_forecast_db: " << node.Error() << "\n"; return 2; }
    const std::string CONES = osaoodb::node_db("forecast", "cones");
    std::vector<unsigned char> b;
    uint32_t d; std::string id; std::vector<float> qv;
    if(node.Get(CONES, cone_object_id(cone_id), b) != 0 || !decode_cone(b, d, id, qv) || id != cone_id) {
      std::cerr << "osa_forecast_db: no cone " << cone_id << " in " << repl_root << "\n"; return 1;
    }
    std::vector<datareel::gxObjReplHit> hits;
    if(node.Nearest("forecast_cone_vec", qv.data(), k_near, hits) != 0) { std::cerr << "osa_forecast_db: " << node.Error() << "\n"; return 1; }
    for(auto &h : hits) {
      std::vector<unsigned char> hb;
      uint32_t hd = 0; std::string hid; std::vector<float> hv;
      if(node.Get(CONES, h.id, hb) != 0 || !decode_cone(hb, hd, hid, hv)) continue;
      std::cout << nlohmann::json({{"id", hid}, {"day", osaoodb::ymd_text(hd)}, {"distance", h.distance}}).dump() << "\n";
    }
    node.Close();
    return 0;
  }
  if(mode == "--query") {
    std::vector<std::string> out;
    int rc = query(var, q, out);
    if(rc == 1) { std::cerr << "osa_forecast_db: no forecast database in " << root << "\n"; return 1; }
    if(rc == 2) { std::cerr << "osa_forecast_db: the writer kept the database busy; try again\n"; return 2; }
    for(auto &s : out) std::cout << s << "\n";
    return 0;
  }
  if(mode == "--stats") {
    auto days = db_days(root);
    if(days.empty()) { std::cerr << "osa_forecast_db: no forecast database in " << root << "\n"; return 1; }
    uint64_t total = 0, n[CLS_LAST + 1] = {0};
    std::string last;
    for(auto &d : days) {
      DayStore st;
      if(!st.open(day_dir(root, d), d, false)) continue;
      st.consistent([&]() {
        for(int c = CLS_FIRST; c <= CLS_LAST; c++) n[c] += st.find_class(c).size();
      });
      if(!st.commit) continue;                 // a reopen after a gxrepl swap that failed (11/13/2026)
      total += st.commit->objects;
      int64_t age = (now_us() - st.commit->heartbeat_us) / 1000000;
      last = d + ": " + std::to_string(st.commit->objects) + " objects, writer pid " +
             std::to_string(st.commit->writer_pid) + ", last commit " + std::to_string(age) + " s ago";
      auto r = st.read(st.commit->root);
      if(r) std::cout << "  " << r->narrative << "\n";
    }
    std::cout << "forecast: " << days.size() << " days, " << total << " objects (";
    for(int c = CLS_FIRST; c <= CLS_LAST; c++) std::cout << (c > CLS_FIRST ? ", " : "") << n[c] << " " << class_name(c);
    std::cout << ")\n  latest " << last << "\n";
    return 0;
  }
  if(mode == "--check") {
    DayStore st;
    if(!st.open(day_dir(root, day), day, false)) { std::cerr << "osa_forecast_db: no database for " << day << "\n"; return 1; }
    std::string why = st.check();
    if(!why.empty()) { std::cout << day << ": NOT sound: " << why << "\n"; return 2; }
    if(!st.commit) { std::cerr << "osa_forecast_db: " << day << ": the day could not be opened again\n"; return 1; }
    std::cout << day << ": sound, " << st.commit->objects << " objects\n";
    return 0;
  }
  if(mode == "--keys") {                       // 11/20/2026: index<TAB>40 key bytes hex<TAB>value, in each index's order
    DayStore st;
    if(!st.open(day_dir(root, day), day, false)) { std::cerr << "osa_forecast_db: no database for " << day << "\n"; return 1; }
    static const char *hx = "0123456789abcdef";
    bool ok = st.consistent([&]() {
      std::string out;
      for(int i = 0; i < IX_N; i++)
        st.each_key(i, [&](const osakey::StdKey &k) {
          out += INDEX_NAMES[i]; out += '\t';
          for(size_t b = 0; b < osakey::KEY_BYTES; b++) { out += hx[k.k[b] >> 4]; out += hx[k.k[b] & 15]; }
          out += '\t'; out += std::to_string(osakey::value_of(k)); out += '\n';
        });
      std::cout << out;
    });
    return ok ? 0 : 2;
  }
  if(mode == "--show") {
    DayStore st;
    if(!st.open(day_dir(root, day), day, false)) { std::cerr << "osa_forecast_db: no database for " << day << "\n"; return 1; }
    st.consistent([&]() {
      st.walk([&](Object &o, int depth) {
        if(!q.ticker.empty() && o.cls == CLS_HORIZON && o.event_id.find("|" + q.ticker + "|") == std::string::npos) return;
        if(!q.ticker.empty() && (o.cls == CLS_FORECAST || o.cls == CLS_SCORE) && ticker_of(o) != q.ticker) return;
        std::cout << std::string(depth * 2, ' ') << class_name(o.cls) << ": " << o.narrative << "\n";
      });
    });
    return 0;
  }
  if(mode == "--export" || mode == "--roundtrip") {
    std::string text, why, written;
    if(!round_trip(root, day, text, why)) { std::cerr << "osa_forecast_db: " << day << ": " << why << "\n"; return 2; }
    if(mode == "--roundtrip") { std::cout << day << ": round trip identical (" << text.size() << " bytes)\n"; return 0; }
    std::string path = out_file.empty() ? export_file(db, day) : out_file;
    if(!write_export(text, path, db, written, why)) { std::cerr << "osa_forecast_db: refused: " << why << "\n"; return 2; }
    std::cout << written << "\n";
    return 0;
  }
  if(mode == "--import") {
    std::string text, why;
    if(from_file.empty() || !read_file(from_file, text)) { std::cerr << "osa_forecast_db: --import needs --from FILE\n"; return 64; }
    std::string dst = into.empty() ? day_dir(root, day) : into;
    osaplat::ProcessLock lock;               // the writer's lock when it goes into the writer's folder
    std::error_code ec;
    if(into.empty()) {
      fs::create_directories(root, ec);
      if(!osarepl::lock_waiting_for_gxrepl([&]() { return lock.try_lock(root + "/forecast.lock"); }, root + "/forecast.lock", "osa_forecast_db")) { std::cerr << "osa_forecast_db: " << osarepl::lock_busy_reason(root + "/forecast.lock") << "\n"; return 2; }
    }
    int rc = import_day(text, day, dst, why);
    if(rc) { std::cerr << "osa_forecast_db: import refused: " << why << "\n"; return rc; }
    std::cout << day << ": imported into " << dst << "\n";
    return 0;
  }
  if(mode == "--rebuild") {
    std::error_code ec;
    for(auto &d : db_days(root)) fs::remove_all(day_dir(root, d), ec);
    fs::remove(root + "/sources.json", ec);
  }
  Writer w;
  w.data = data;
  w.var = var;
  w.db = db;
  if(!w.open(true)) { std::cerr << "osa_forecast_db: " << w.err << "\n"; return 1; }
  auto t0 = std::chrono::steady_clock::now();
  w.pass(true);
  double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  w.close();
  std::cerr << "osa_forecast_db: " << w.added << " records added (" << w.skipped << " already in), " << w.objects()
            << " objects in the database, " << w.exported << " day exports written, " << secs << " s\n";
  return 0;
}

// an error (a failed write: forecast_db save_sources) ends the run with exit 1 and one line, never an abort (review round 3)
int main(int argc, char **argv) {
  try { return real_main(argc, argv); }
  catch(const std::exception &e) { std::fprintf(stderr, "osa_forecast_db: %s\n", e.what()); return 1; }
}
