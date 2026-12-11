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
// osa_core_eval: the resident C++ evaluator of one OSA SIP core.
//
// One process per core. It reads daily bars from the market bar store
// (osa_market, DataReel), the per-ticker inputs the feeder writes
// ($OSA_DATA/market/inputs/inputs.json: profile + news counts) and the
// core's params file, and writes the core's analysis rows - the same
// fields as pipeline.analyze_ticker's model part - every time a bar,
// an input or a param changes:
//
//   $OSAvar/osa_core_engine/<core>/params.json   the core's rules, read again whenever the file changes
//                                                (a bad file is refused, the last good one stays)
//   $OSAvar/osa_core_engine/<core>/rows.jsonl    one analysis row per ticker (written whole, then renamed)
//   $OSAvar/osa_core_engine/<core>/status.json   the last pass: time, counts, params version, errors
//   $OSAvar/osa_core_engine/<core>/engine.lock   one evaluator per core (flock)
//
// A pass checks the stop flag before every ticker, so SIGTERM ends it in
// well under a second; SIGHUP re-reads the params at once.
//
//   osa_core_eval --core NAME --follow | --once [--output DIR] [--params FILE]
//   osa_core_eval --batch FILE|- [--params FILE]   JSON lines {"t","bars":[[date,o,h,l,c,v],..],"inputs":{}} -> rows
//   osa_core_eval --defaults                        the built-in params as JSON
//   [--data DIR] [--var DIR] [--max-wait SEC]
// ----------------------------------------------------------- //
#include <chrono>
#include <csignal>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <vector>

#include "osa_bar_store.h"
#include "osa_core_lib.h"

using osacore::json;

static volatile sig_atomic_t g_stop = 0, g_reload = 0;
static void on_term(int) { g_stop = 1; }
static void on_hup(int) { g_reload = 1; }

static int64_t now_us() { return osamkt::now_us(); }

static std::string iso_now() {
  time_t t = time(nullptr);
  struct tm lt;
  osaplat::local_tm(t, lt);
  char b[32];
  strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S", &lt);
  return b;
}

struct FileStamp {
  int64_t mtime_ns = 0, size = -1;
  bool operator!=(const FileStamp &o) const { return mtime_ns != o.mtime_ns || size != o.size; }
  static FileStamp of(const std::string &path) {
    FileStamp s;
    struct stat st;
    if(stat(path.c_str(), &st) == 0) {
      s.mtime_ns = (int64_t)st.st_mtim.tv_sec * 1000000000 + st.st_mtim.tv_nsec;
      s.size = (int64_t)st.st_size;
    }
    return s;
  }
};

static bool write_atomic(const std::string &path, const std::string &text, const std::string &folder) {
  std::string tmp = path + ".tmp" + std::to_string(osaplat::pid());
  {
    std::ofstream f(tmp, std::ios::binary);
    if(!f) return false;
    f << text;
    if(!f) return false;
  }
  return rename(tmp.c_str(), path.c_str()) == 0 || (void(folder), false);
}

// ----------------------------------------------------------- //
// Params: the core's rules, re-read whenever the file changes
// ----------------------------------------------------------- //
struct LiveParams {
  std::string path;
  osacore::Params p;                 // the last good params
  FileStamp stamp;
  std::string error;                 // why the file on disk was refused ('' when it is in use)
  std::vector<std::string> unknown;
  int64_t loaded_us = 0;
  bool from_file = false;

  // true when the params in use changed
  bool refresh(bool force) {
    FileStamp s = FileStamp::of(path);
    if(!force && !(s != stamp)) return false;
    stamp = s;
    if(s.size < 0) {                 // no file: the built-in rules
      bool changed = from_file || !error.empty();
      if(changed) { p = osacore::Params(); from_file = false; unknown.clear(); }
      error.clear();
      return changed;
    }
    try {
      std::ifstream f(path);
      json j = json::parse(f);
      osacore::Params q;
      std::vector<std::string> u = q.load(j);
      p = q; unknown = u; error.clear(); from_file = true; loaded_us = now_us();
      for(auto &k : unknown) std::cerr << "osa_core_eval: params: unknown key '" << k << "' kept, not used\n";
      std::cerr << "osa_core_eval: params version " << p.version << " in use (" << path << ")\n";
      return true;
    } catch(const std::exception &e) {
      error = e.what();
      std::cerr << "osa_core_eval: params refused, the last good ones stay: " << error << "\n";
      return false;
    }
  }
};

// ----------------------------------------------------------- //
// Inputs: profile + news per ticker, from the feeder
// ----------------------------------------------------------- //
struct LiveInputs {
  std::string path;
  FileStamp stamp;
  std::map<std::string, osacore::Inputs> by_ticker;
  std::vector<std::string> symbols;   // the order the feeder gave
  std::string updated, error;

  bool refresh() {
    FileStamp s = FileStamp::of(path);
    if(!(s != stamp)) return false;
    stamp = s;
    if(s.size < 0) { error = "no inputs file " + path; return false; }
    try {
      std::ifstream f(path);
      json j = json::parse(f);
      std::map<std::string, osacore::Inputs> m;
      std::vector<std::string> order;
      auto syms = j.find("symbols");
      if(syms == j.end() || !syms->is_object()) throw std::runtime_error("no 'symbols' object");
      for(auto it = syms->begin(); it != syms->end(); ++it) {
        m[it.key()] = osacore::Inputs::from_json(it.value());
        order.push_back(it.key());
      }
      by_ticker.swap(m); symbols.swap(order);
      updated = j.value("updated", "");
      error.clear();
      return true;
    } catch(const std::exception &e) {
      error = std::string("inputs refused, the last good ones stay: ") + e.what();
      std::cerr << "osa_core_eval: " << error << "\n";
      return false;
    }
  }
};

static osacore::Bars to_bars(const std::vector<osamkt::Bar> &in) {
  osacore::Bars b;
  for(auto &x : in) b.push(osamkt::ymd_str(x.t), x.o, x.h, x.l, x.c, x.v);
  return b;
}

// ----------------------------------------------------------- //
// --batch: rows for bars given on stdin / in a file (parity tests, replays)
// ----------------------------------------------------------- //
static int batch(const std::string &file, const osacore::Params &p) {
  std::ifstream f;
  std::istream *in = &std::cin;
  if(file != "-") { f.open(file); if(!f) { std::cerr << "osa_core_eval: cannot read " << file << "\n"; return 1; } in = &f; }
  std::string line;
  while(std::getline(*in, line)) {
    if(line.empty()) continue;
    json j = json::parse(line);
    osacore::Bars b;
    for(auto &r : j["bars"]) b.push(r[0].get<std::string>(), r[1].get<double>(), r[2].get<double>(), r[3].get<double>(),
                                    r[4].get<double>(), r[5].get<double>());
    osacore::Inputs inp = osacore::Inputs::from_json(j.value("inputs", json::object()));
    std::string why;
    json row = osacore::analyze(j.value("t", ""), b, inp, p, why);
    if(row.is_null()) row = json{{"Ticker", j.value("t", "")}, {"error", why}};
    std::cout << row.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace) << "\n";
  }
  return 0;
}

// ----------------------------------------------------------- //
// The resident evaluator
// ----------------------------------------------------------- //
class Engine {
public:
  std::string core, data, var, state, out_dir, store_dir;
  int max_wait_s = 60;
  LiveParams params;
  LiveInputs inputs;
  uint64_t passes = 0;

  bool init(const std::string &params_file) {
    state = var + "/osa_core_engine/" + core;
    if(out_dir.empty()) out_dir = state;
    std::error_code ec;
    osamkt::fs::create_directories(state, ec);
    osamkt::fs::create_directories(out_dir, ec);
    params.path = params_file.empty() ? state + "/params.json" : params_file;
    inputs.path = data + "/market/inputs/inputs.json";
    store_dir = var + "/osa_market/daily";
    params.refresh(true);
    inputs.refresh();
    return true;
  }

  bool lock() {
    if(lock_.try_lock(state + "/engine.lock")) return true;
    std::cerr << "osa_core_eval: core " << core << " already has an evaluator (" << state << "/engine.lock)\n";
    return false;
  }

  // One pass over every ticker: false when stopped part way
  bool pass(const std::string &why) {
    int64_t t0 = now_us();
    osamkt::BarStore store;
    std::string err;
    json status = base_status();
    status["reason"] = why;
    if(!store.open(store_dir, "daily", false, err)) {
      status["error"] = err;
      write_status(status);
      return true;
    }
    uint64_t gen = store.commit()->generation;
    std::ostringstream rows;
    size_t n = 0, failed = 0, missing = 0;
    std::vector<osamkt::Bar> bars;
    json fails = json::object();
    for(auto &t : inputs.symbols) {
      if(g_stop) { status["stopped"] = true; break; }
      if(osamkt::read_retry(store, t, osamkt::KIND_DAILY, 0, bars) != 0) { failed++; fails[t] = "store busy"; continue; }
      if(bars.empty()) { missing++; continue; }
      std::string reason;
      json row = osacore::analyze(t, to_bars(bars), inputs.by_ticker[t], params.p, reason);
      if(row.is_null()) { failed++; fails[t] = reason; continue; }
      row["Engine_Core"] = core;
      row["Engine_Params_Version"] = params.p.version;
      row["Engine_Bar_Final"] = bars.back().final;
      rows << row.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace) << "\n";
      n++;
    }
    bool complete = !g_stop;
    int64_t t1 = now_us();
    // a pass where every ticker failed (store busy during a swap) keeps the last good rows (review 11/20)
    bool all_failed = n == 0 && failed > 0;
    if(complete && !all_failed) write_atomic(out_dir + "/rows.jsonl", rows.str(), out_dir);
    status["kept_previous_rows"] = all_failed;
    passes++;
    status["complete"] = complete;
    status["rows"] = n; status["failed"] = failed; status["no_bars"] = missing;
    status["failures"] = fails;
    status["pass_ms"] = (t1 - t0) / 1000.0;
    status["store_generation"] = gen;
    status["store_last_bar_us"] = store.commit() ? store.commit()->last_bar_us : 0;   // a store reopen that failed (11/13)
    status["finished"] = iso_now();
    write_status(status);
    last_gen_ = gen;
    return complete;
  }

  // Waits for a reason to run again: a store commit, new inputs, new params, a reload signal, or max_wait
  std::string wait() {
    int64_t start = now_us();
    while(!g_stop) {
      if(g_reload) { g_reload = 0; params.refresh(true); return "reload signal"; }
      std::string err_before = params.error;
      if(params.refresh(false)) return "params changed";
      if(params.error != err_before) {            // a refused file: say so at once (the last good params stay)
        last_status_["params_error"] = params.error;
        last_status_["params_unknown_keys"] = params.unknown;
        write_status(last_status_);
      }
      if(inputs.refresh()) return "inputs changed";
      uint64_t gen = store_generation();
      if(gen && gen != last_gen_ && !(gen & 1)) return "new bars";
      if(now_us() - start >= (int64_t)max_wait_s * 1000000) return "timer";
      if(now_us() - last_beat_ > 5000000) beat();
      osaplat::sleep_ms(250);
    }
    return "";
  }

private:
  osaplat::ProcessLock lock_;
  uint64_t last_gen_ = 0;
  int64_t last_beat_ = 0;
  osaplat::MappedFile gen_map_;

  osaplat::FileIds gen_ids_;

  // 11/13/2026 (gxrepl F7 review round 3, 5a): the store's commit block, mapped once; a gxrepl swap replaces it
  // with a new file and leaves the old one odd for good, so an odd generation whose commit.bin is not the store's
  // any more is mapped again (osaplat::FileIds)
  uint64_t store_generation() {
    const osamkt::MarketCommit *c = (const osamkt::MarketCommit *)gen_map_.data();
    if(c && (c->generation & 1) && gen_ids_.changed()) { gen_map_.close(); c = nullptr; }
    if(!c) {
      gen_ids_.note({store_dir + "/commit.bin"});
      c = (const osamkt::MarketCommit *)gen_map_.open(store_dir + "/commit.bin", 4096, false);
    }
    return (c && c->magic == osamkt::MCOMMIT_MAGIC) ? c->generation : 0;
  }

  json base_status() {
    json s;
    s["core"] = core; s["pid"] = osaplat::pid(); s["started"] = iso_now(); s["pass"] = passes + 1;
    s["params_version"] = params.p.version; s["params_file"] = params.path; s["params_from_file"] = params.from_file;
    s["params_error"] = params.error; s["params_unknown_keys"] = params.unknown;
    s["inputs_updated"] = inputs.updated; s["inputs_error"] = inputs.error; s["symbols"] = inputs.symbols.size();
    s["heartbeat_us"] = now_us();
    return s;
  }

  json last_status_;

  void write_status(const json &s) {
    last_status_ = s;
    write_atomic(out_dir + "/status.json", s.dump(1) + "\n", out_dir);
    beat();
  }

  void beat() {
    last_beat_ = now_us();
    write_atomic(out_dir + "/heartbeat", std::to_string(last_beat_ / 1000000) + " " + std::to_string(osaplat::pid()) + "\n",
                 out_dir);
  }
};

int main(int argc, char **argv) {
  osaplat::set_eastern_tz();
  std::string mode, core, data, var, params_file, batch_file, out_dir;
  int max_wait = 60;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string {
      size_t eq = a.find('=');
      if(eq != std::string::npos) return a.substr(eq + 1);
      return i + 1 < argc ? std::string(argv[++i]) : std::string();
    };
    std::string name = a.substr(0, a.find('='));
    if(name == "--follow" || name == "--once" || name == "--defaults") mode = name.substr(2);
    else if(name == "--batch") { mode = "batch"; batch_file = val(); }
    else if(name == "--core") core = val();
    else if(name == "--params") params_file = val();
    else if(name == "--output") out_dir = val();
    else if(name == "--data") data = val();
    else if(name == "--var") var = val();
    else if(name == "--max-wait") max_wait = atoi(val().c_str());
    else if(name == "-h" || name == "--help") mode = "help";
    else { std::cerr << "osa_core_eval: unknown argument " << a << "\n"; return 64; }
  }
  if(mode.empty() || mode == "help") {
    std::cout << "osa_core_eval --core NAME --follow | --once [--output DIR] [--params FILE] [--max-wait SEC]\n"
                 "osa_core_eval --batch FILE|- [--params FILE]\n"
                 "osa_core_eval --defaults\n"
                 "              [--data DIR] [--var DIR]\n";
    return mode.empty() ? 64 : 0;
  }
  if(mode == "defaults") { std::cout << osacore::Params().to_json().dump(2) << "\n"; return 0; }
  if(mode == "batch") {
    LiveParams lp;
    lp.path = params_file;
    if(!params_file.empty()) {
      lp.refresh(true);
      if(!lp.error.empty()) return 2;
    }
    return batch(batch_file, lp.p);
  }
  if(core.empty()) { std::cerr << "osa_core_eval: --core NAME\n"; return 64; }
  for(char c : core)
    if(!(isalnum((unsigned char)c) || c == '_' || c == '-')) { std::cerr << "osa_core_eval: bad core name\n"; return 64; }
  if(data.empty()) data = getenv("OSA_DATA") ? getenv("OSA_DATA") : osaplat::home() + "/osa_data";
  if(var.empty()) var = getenv("OSAvar") ? getenv("OSAvar") : data + "/var";

  signal(SIGTERM, on_term);
  signal(SIGINT, on_term);
  signal(SIGHUP, on_hup);
  Engine e;
  e.core = core; e.data = data; e.var = var; e.out_dir = out_dir; e.max_wait_s = max_wait;
  e.init(params_file);
  if(out_dir.empty() && !e.lock()) return 3;
  if(mode == "once") {
    bool ok = e.pass("once");
    return ok ? 0 : 1;
  }
  std::cerr << "osa_core_eval: core " << core << " evaluating, pid " << osaplat::pid() << "\n";
  std::string why = "start";
  while(!g_stop) {
    e.pass(why);
    why = e.wait();
  }
  std::cerr << "osa_core_eval: core " << core << " stopped\n";
  return 0;
}
