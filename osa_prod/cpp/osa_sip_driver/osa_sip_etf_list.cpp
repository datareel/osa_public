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
// osa_sip_etf_list: the SIP day trade ETF list, nightly, in C++ (the
// production twin of python/osa_sip/osa_sip/etf_policy.py refresh / show;
// the document itself is osa_sip_run --etf-list, sip_run_etf_list.h).
//
//   osa_sip_etf_list refresh [--data DIR] [--out DIR] [--bars FILE] [--no-fetch]
//   osa_sip_etf_list show [--data DIR] [--out DIR]
//
// refresh: the 3x pool's daily bars (one osa_fetch bars call, Alpaca), the
// model params' sip block, the newest Finviz profile table's names and the
// reviewed overrides -> $OSA_DATA/var/osa_sip_run_cpp/etf_effective.json
// (json.dumps(indent=1, sort_keys=True)). Refuses a fetch in market hours
// (09:30-16:00 ET on weekdays): exit 2. Exit 0 written, 1 failed, 64 usage.
// ----------------------------------------------------------- //
#include <sys/wait.h>
#include <unistd.h>

#include <filesystem>
#include <iostream>

#include "sip_inputs.h"
#include "sip_run_csv.h"
#include "driver_records.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {
using sipdriver::ojson;
namespace fs = std::filesystem;

ojson sorted(const ojson &j) {
  if(j.is_object()) {
    std::vector<std::string> keys;
    for(auto it = j.begin(); it != j.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    ojson o = ojson::object();
    for(auto &k : keys) o[k] = sorted(j[k]);
    return o;
  }
  if(j.is_array()) {
    ojson a = ojson::array();
    for(auto &x : j) a.push_back(sorted(x));
    return a;
  }
  return j;
}

bool run_capture(const std::vector<std::string> &argv, std::string &out, int &rc, double timeout) {
  int p[2];
  if(pipe(p) != 0) return false;
  pid_t pid = fork();
  if(pid == 0) {
    dup2(p[1], 1);
    close(p[0]); close(p[1]);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execv(a[0], a.data());
    _exit(127);
  }
  close(p[1]);
  char buf[65536];
  ssize_t n;
  auto t0 = std::chrono::steady_clock::now();
  while((n = read(p[0], buf, sizeof buf)) > 0) {
    out.append(buf, (size_t)n);
    if(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() > timeout) { kill(pid, SIGKILL); break; }
  }
  close(p[0]);
  int st = 0;
  waitpid(pid, &st, 0);
  rc = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
  return true;
}

void log_line(const std::string &level, const std::string &msg) {
  time_t t = time(nullptr);
  struct tm l;
  localtime_r(&t, &l);
  char ts[32];
  strftime(ts, sizeof ts, "%Y-%m-%d %H:%M:%S", &l);
  std::cerr << ts << "," << "000 " << level << " " << msg << "\n";
}
}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  std::error_code ec;
  fs::path exe = fs::canonical("/proc/self/exe", ec);
  std::string bin = exe.parent_path().string();
  const char *er = getenv("OSA_REPO");
  std::string repo = er && *er ? er : exe.parent_path().parent_path().parent_path().string();
  if(argc < 2) { std::cerr << "usage: osa_sip_etf_list refresh|show [--data DIR] [--out DIR] [--bars FILE] [--no-fetch]\n"; return 64; }
  std::string cmd = argv[1], data, out, bars_file;
  bool no_fetch = false;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() { return i + 1 < argc ? std::string(argv[++i]) : std::string(); };
    if(a == "--data") data = val();
    else if(a == "--out") out = val();
    else if(a == "--bars") bars_file = val();
    else if(a == "--no-fetch") no_fetch = true;
    else { std::cerr << "osa_sip_etf_list: unknown option " << a << "\n"; return 64; }
  }
  if(data.empty()) { const char *d = getenv("OSA_DATA"); data = d && *d ? d : std::string(getenv("HOME")) + "/osa_data"; }
  std::string target = (out.empty() ? data : out) + "/var/osa_sip_run_cpp/etf_effective.json";
  if(cmd == "show") {
    bool ok;
    std::string t = sipdriver::slurp_file(target, ok);
    if(!ok) { std::cerr << "no ETF list: cannot read " << target << "\n"; return 1; }
    std::cout << t;
    return 0;
  }
  if(cmd != "refresh") { std::cerr << "osa_sip_etf_list: refresh or show\n"; return 64; }
  time_t now_t = time(nullptr);
  struct tm l;
  localtime_r(&now_t, &l);
  if(bars_file.empty() && !no_fetch && l.tm_wday >= 1 && l.tm_wday <= 5) {
    int m = l.tm_hour * 60 + l.tm_min;
    if(m >= 9 * 60 + 30 && m < 16 * 60) { std::cerr << "refusing a fetch in market hours (09:30-16:00 ET)\n"; return 2; }
  }
  // the model params' sip block (model_params.read: the defaults on a missing or bad file)
  const char *ov = getenv("OSAvar");
  sipdriver::ModelParams mp = sipdriver::read_model_params(sipdriver::params_file(ov && *ov ? ov : data + "/var"));
  ojson p = mp.params["sip"];
  // the bars
  std::string lines, source;
  if(!bars_file.empty()) {
    bool ok;
    lines = sipdriver::slurp_file(bars_file, ok);
    if(!ok) { std::cerr << "cannot read " << bars_file << "\n"; return 1; }
    source = "file " + fs::path(bars_file).filename().string();
  } else if(!no_fetch) {
    long sessions = (long)p["etf_norm_lookback"].get<double>() + 10;
    std::string period = std::to_string(std::max(1L, (sessions * 7) / 5 / 30 + 1)) + "mo";
    std::string syms;
    for(auto &t : p["etf_pool_3x"]) syms += (syms.empty() ? "" : ",") + t.get<std::string>();
    int rc;
    if(!run_capture({bin + "/osa_fetch", "bars", "--period", period, "--interval", "1d", "--symbols", syms}, lines, rc, 120) || rc != 0) {
      std::cerr << "osa_fetch bars exit " << rc << "\n";
      return 1;
    }
    source = "osa_fetch bars";
  } else { std::cerr << "no bars: give --bars FILE or allow the fetch\n"; return 1; }
  // bars_from_lines: {SYMBOL: daily bars oldest first}, in first-seen order
  std::vector<std::string> order;
  std::map<std::string, std::vector<std::pair<std::string, ojson>>> per;
  std::stringstream ss(lines);
  std::string line;
  while(std::getline(ss, line)) {
    if(sipdriver::pstrip(line).empty()) continue;
    ojson j;
    try { j = ojson::parse(line); } catch(...) { continue; }
    if(!j.is_object() || j.value("k", "") != "d" || !j.contains("s") || !j["s"].is_string() || j["s"].get<std::string>().empty()) continue;
    std::string s = j["s"];
    if(!per.count(s)) order.push_back(s);
    per[s].push_back({j.value("d", ""), j});
  }
  std::string bl;
  for(auto &s : order) {
    auto &v = per[s];
    std::stable_sort(v.begin(), v.end(), [](auto &a, auto &b) { return a.first < b.first; });
    for(auto &b : v) bl += sipinputs::py_dumps(b.second) + "\n";
  }
  // the newest saved Finviz profile table's names
  ojson names = ojson::object();
  std::vector<std::string> tables;
  for(auto &e : fs::directory_iterator(data + "/var/stock_market_data", ec)) {
    std::string n = e.path().filename().string();
    if(n.rfind("finvizelite_profile_stock_table_", 0) == 0 && n.size() > 4 && n.compare(n.size() - 4, 4, ".csv") == 0) tables.push_back(e.path().string());
  }
  std::sort(tables.begin(), tables.end());
  if(!tables.empty()) {
    siprun::Table t;
    std::string err;
    if(siprun::read_csv(tables.back(), t, err) && t.has("Ticker"))
      for(size_t r = 0; r < t.size(); r++) {
        std::string tk = sipdriver::upper(sipdriver::pstrip(t.cell(r, "Ticker")));
        if(!tk.empty()) names[tk] = t.has("Company") ? t.cell(r, "Company") : "";
      }
  }
  std::string ovf = repo + "/data/sip/etf_leverage_overrides.json";
  if(!sipdriver::file_exists(ovf)) ovf = repo + "/python/osa_sip/osa_sip/data/etf_leverage_overrides.json";
  // generated: now.isoformat(timespec='seconds') with the offset; generated_epoch: now.timestamp()
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  double epoch = (double)ts.tv_sec + ts.tv_nsec / 1e9;
  char g[40], off[8];
  strftime(g, sizeof g, "%Y-%m-%dT%H:%M:%S", &l);
  strftime(off, sizeof off, "%z", &l);
  std::string o = off;
  std::string generated = std::string(g) + o.substr(0, 3) + ":" + o.substr(3);
  std::string tmp = data + "/var/osa_sip_run_cpp/.etf_list_" + std::to_string(getpid());
  fs::create_directories(tmp, ec);
  sipinputs::spit(tmp + "/bars.jsonl", bl);
  ojson req = ojson::object();
  req["bars_file"] = tmp + "/bars.jsonl"; req["params"] = p; req["names"] = names; req["overrides"] = sipdriver::load_overrides(ovf);
  req["generated"] = generated; req["generated_epoch"] = epoch; req["source"] = source;
  sipinputs::spit(tmp + "/request.json", sipinputs::py_dumps(req));
  std::string doc_text;
  int rc;
  bool ran = run_capture({bin + "/osa_sip_run", "--etf-list", tmp + "/request.json"}, doc_text, rc, 60);
  fs::remove_all(tmp, ec);
  if(!ran || rc != 0) { std::cerr << "osa_sip_run --etf-list exit " << rc << "\n"; return 1; }
  ojson doc;
  try { doc = ojson::parse(doc_text); } catch(const std::exception &e) { std::cerr << "osa_sip_run --etf-list: " << e.what() << "\n"; return 1; }
  fs::create_directories(fs::path(target).parent_path(), ec);
  std::string t2 = target + ".tmp";
  if(!sipinputs::spit(t2, sipinputs::py_dumps(sorted(doc), 1) + "\n") || rename(t2.c_str(), target.c_str()) != 0) {
    std::cerr << "cannot write " << target << "\n";
    return 1;
  }
  // the parity line the Python refresh wrote (published cpp, no Python check in production)
  FILE *h = fopen((data + "/var/osa_sip_run_cpp/etf_list_parity.jsonl").c_str(), "a");
  if(h) {
    char t3[32];
    strftime(t3, sizeof t3, "%Y-%m-%dT%H:%M:%S", &l);
    fprintf(h, "{\"time\": \"%s\", \"published\": \"cpp\", \"check\": \"off\"}\n", t3);
    fclose(h);
  }
  std::string sel;
  for(auto &t : doc["selected"]) sel += (sel.empty() ? "" : " ") + t.get<std::string>();
  log_line("INFO", "ETF effective list: " + (sel.empty() ? std::string("none") : sel) + " -> " + target);
  std::cout << (sel.empty() ? "(none)" : sel) << "\n";
  return 0;
}
