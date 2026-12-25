// SPDX-License-Identifier: GPL-3.0-or-later
// api_watchlist.cpp: a SIP core's picks to its Webull watch list (api_watchlist.h, CHANGELOG A211). Compiled into
// osa_lib_live: it asks the HALT file and the broker network switch, which live there.
#include "api_watchlist.h"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <filesystem>
#include <map>
#include <memory>
#include <set>

#include "api_bridge.h"
#include "api_https.h"
#include "broker_switches.h"
#include "calendar.h"
#include "json_io.h"
#include "output_root.h"

namespace fs = std::filesystem;

namespace osa {
namespace brokerapi {

namespace {

std::string upper(std::string s) {
  for(char &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string lower(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
std::string trim(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

bool valid_symbol(const std::string &s) {
  if(s.empty() || s.size() > 10) return false;
  for(char c : s)
    if(!(std::isalnum(static_cast<unsigned char>(c)) || c == '.' || c == '-')) return false;
  return true;
}

// one CSV line (quoted fields with commas kept whole)
std::vector<std::string> csv_fields(const std::string &line) {
  std::vector<std::string> f(1);
  bool q = false;
  for(size_t i = 0; i < line.size(); i++) {
    char c = line[i];
    if(c == '"') {
      if(q && i + 1 < line.size() && line[i + 1] == '"') {
        f.back() += '"';
        i++;
      } else q = !q;
    } else if(c == ',' && !q) f.emplace_back();
    else if(c != '\r') f.back() += c;
  }
  return f;
}

// CSV records (a quoted field may hold a newline, as the Exit column's text can)
std::vector<std::string> csv_records(const std::string &text) {
  std::vector<std::string> out;
  std::string cur;
  bool q = false;
  for(char c : text) {
    if(c == '"') q = !q;
    if(c == '\n' && !q) {
      out.push_back(cur);
      cur.clear();
    } else cur += c;
  }
  if(!cur.empty()) out.push_back(cur);
  return out;
}

// a plain relative path under the core root: no absolute path, no "..", no empty part
bool plain_relative(const std::string &rel) {
  if(rel.empty() || rel[0] == '/' || rel.find('\\') != std::string::npos) return false;
  for(const auto &part : fs::path(rel))
    if(part == ".." || part == "." || part.empty()) return false;
  return true;
}

std::string stamp_of(const std::string &p) {
  std::error_code ec;
  auto sz = fs::file_size(p, ec);
  if(ec) return "";
  auto mt = fs::last_write_time(p, ec);
  if(ec) return "";
  return std::to_string(sz) + ":" + std::to_string(static_cast<long long>(mt.time_since_epoch().count()));
}

Json instrument(const std::string &sym) { return Json{{"symbol", sym}, {"category", "US_STOCK"}}; }

const Json *unwrap(const Json &body, std::initializer_list<const char *> keys) {
  if(body.is_array()) return &body;
  if(body.is_object())
    for(const char *k : keys)
      if(body.contains(k) && body[k].is_array()) return &body[k];
  return nullptr;
}

}  // namespace

// ---- config

std::string watchlist_config_path(const std::string &core_root) { return (fs::path(core_root) / "etc" / "webull_watchlist.json").string(); }

bool parse_watchlist_config(const Json &j, WatchlistConfig &out, std::vector<std::string> &errors) {
  WatchlistConfig c;
  size_t before = errors.size();
  if(!j.is_object()) {
    errors.push_back("webull_watchlist.json must hold a JSON object");
    return false;
  }
  for(auto it = j.begin(); it != j.end(); ++it) {
    const std::string &k = it.key();
    const Json &v = it.value();
    std::string lk = lower(k);
    bool secret = false;
    for(const char *w : {"key", "secret", "token", "password", "account"})
      if(lk.find(w) != std::string::npos) secret = true;
    if(secret) {
      errors.push_back("webull_watchlist.json must not hold credentials (" + k + ")");
      continue;
    }
    if(k == "description" || (!k.empty() && k[0] == '_')) continue;
    if(k == "list") {
      std::string n = v.is_string() ? trim(v.get<std::string>()) : "";
      if(n.empty() || n.size() > 64) errors.push_back("list must be the Webull watch list's name (1-64 characters)");
      else c.list = n;
    } else if(k == "top") {
      if(!v.is_number_integer() || v.is_boolean() || v.get<long long>() < 1 || v.get<long long>() > kWatchlistTopMax)
        errors.push_back("top must be a whole number 1-" + std::to_string(kWatchlistTopMax));
      else c.top = static_cast<int>(v.get<long long>());
    } else if(k == "pull") {
      if(!v.is_object()) {
        errors.push_back("pull must be an object {\"<Webull list>\": \"<file under the core root>\"}");
        continue;
      }
      if(static_cast<int>(v.size()) > kWatchlistPullMax) errors.push_back("pull names more than " + std::to_string(kWatchlistPullMax) + " lists");
      for(auto p = v.begin(); p != v.end(); ++p) {
        std::string name = trim(p.key());
        std::string rel = p.value().is_string() ? p.value().get<std::string>() : "";
        if(name.empty() || name.size() > 64) errors.push_back("pull: a list name must be 1-64 characters");
        else if(!plain_relative(rel)) errors.push_back("pull: " + name + ": the file must be a plain relative path under the core root");
        else c.pull.push_back({name, rel});
      }
    } else errors.push_back("unknown setting in webull_watchlist.json: " + k);
  }
  if(c.list.empty() && errors.size() == before) errors.push_back("webull_watchlist.json: no list name");
  for(const auto &p : c.pull)
    if(p.first == c.list) errors.push_back("pull: " + p.first + " is the list the picks go to");
  if(errors.size() != before) return false;
  out = c;
  return true;
}

std::vector<WatchlistTarget> watchlist_targets(const std::string &out_root, const std::string &only) {
  std::vector<WatchlistTarget> out;
  std::error_code ec;
  if(out_root.empty()) return out;
  if((only.empty() || only == "main") && fs::exists(watchlist_config_path(out_root), ec)) out.push_back({"main", out_root});
  if(only == "main") return out;
  fs::path cores = fs::path(out_root) / "cores";
  std::vector<std::string> names;
  if(fs::is_directory(cores, ec))
    for(const auto &e : fs::directory_iterator(cores, ec)) {
      std::string n = e.path().filename().string();
      if(!e.is_directory(ec) || n.empty() || n[0] == '.') continue;
      if(!only.empty() && n != only) continue;
      if(fs::exists(watchlist_config_path(e.path().string()), ec)) names.push_back(n);
    }
  std::sort(names.begin(), names.end());
  for(const auto &n : names) out.push_back({n, (cores / n).string()});
  return out;
}

// ---- picks

std::string picks_file_for(int m, int close) {
  return m < 9 * 60 + 30 ? "sip_daytrade_top10_pre.csv" : m < close ? "sip_daytrade_top10.csv" : "sip_daytrade_top10_post.csv";
}

WatchlistPicks watchlist_picks(const std::string &core_root, int et_minutes, int top, int close_minute) {
  WatchlistPicks p;
  p.source = (fs::path(core_root) / "screeners" / "sip" / "reports" / picks_file_for(et_minutes, close_minute)).string();
  std::string text;
  if(!read_text(p.source, text)) return p;
  p.stamp = stamp_of(p.source);
  std::vector<std::string> recs = csv_records(text);
  if(recs.empty()) return p;
  std::vector<std::string> head = csv_fields(recs[0]);
  int tc = -1, rc = -1;
  for(size_t i = 0; i < head.size(); i++) {
    std::string h = trim(head[i]);
    if(i == 0 && h.size() >= 3 && h.compare(0, 3, "\xEF\xBB\xBF") == 0) h = h.substr(3);
    if(h == "Ticker") tc = static_cast<int>(i);
    if(h == "DT_Rank") rc = static_cast<int>(i);
  }
  if(tc < 0) return p;
  struct Row {
    double rank;
    std::string sym;
  };
  std::vector<Row> rows;
  for(size_t r = 1; r < recs.size(); r++) {
    std::vector<std::string> f = csv_fields(recs[r]);
    std::string sym = tc < static_cast<int>(f.size()) ? upper(trim(f[tc])) : "";
    if(sym.empty()) continue;
    double rank = 999;   // the old OSA: float(DT_Rank or 999)
    if(rc >= 0 && rc < static_cast<int>(f.size()) && !trim(f[rc]).empty()) {
      char *end = nullptr;
      std::string s = trim(f[rc]);
      double v = std::strtod(s.c_str(), &end);
      if(end && !*end) rank = v;
    }
    rows.push_back({rank, sym});
  }
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.rank < b.rank; });
  for(const auto &r : rows) {
    if(static_cast<int>(p.symbols.size()) >= top) break;
    if(valid_symbol(r.sym) && std::find(p.symbols.begin(), p.symbols.end(), r.sym) == p.symbols.end()) p.symbols.push_back(r.sym);
  }
  return p;
}

// ---- calls, diff, answers

const std::vector<std::string> &watchlist_calls() {
  static const std::vector<std::string> calls = {"watchlists", "watchlist_create", "watchlist_items", "watchlist_add", "watchlist_remove", "watchlist_sort"};
  return calls;
}

WatchlistDiff watchlist_diff(const std::vector<std::string> &old, const std::vector<std::string> &want) {
  WatchlistDiff d;
  std::set<std::string> o(old.begin(), old.end()), w(want.begin(), want.end());
  for(const auto &s : old)
    if(!w.count(s) && std::find(d.removed.begin(), d.removed.end(), s) == d.removed.end()) {
      d.removed.push_back(s);
      d.remove.push_back(instrument(s));
    }
  for(size_t i = 0; i < want.size(); i++) {
    Json x = instrument(want[i]);
    x["sort"] = 100 - static_cast<int>(i);   // the old OSA: the first pick sorts highest
    if(o.count(want[i])) d.sort.push_back(x);
    else {
      d.added.push_back(want[i]);
      d.add.push_back(x);
    }
  }
  return d;
}

std::vector<std::pair<std::string, Json>> parse_watchlists(const Json &body) {
  std::vector<std::pair<std::string, Json>> out;
  const Json *a = unwrap(body, {"data", "watchlists"});
  if(!a) return out;
  for(const auto &x : *a)
    if(x.is_object() && x.contains("name") && x["name"].is_string() && x.contains("watchlist_id") &&
       (x["watchlist_id"].is_string() || x["watchlist_id"].is_number_integer()))
      out.push_back({x["name"].get<std::string>(), x["watchlist_id"]});
  return out;
}

std::vector<std::string> parse_instruments(const Json &body) {
  std::vector<std::string> out;
  const Json *a = unwrap(body, {"instruments", "data"});
  if(!a && body.is_object() && body.contains("data") && body["data"].is_object()) a = unwrap(body["data"], {"instruments"});
  if(!a) return out;
  for(const auto &x : *a)
    if(x.is_object() && x.contains("symbol") && x["symbol"].is_string()) {
      std::string s = upper(trim(x["symbol"].get<std::string>()));
      if(!s.empty()) out.push_back(s);
    }
  return out;
}

// ---- gate

WatchlistGate watchlist_gate(const std::string &repo, const std::string &prod_data) {
  WatchlistGate g;
  std::string why;
  if(halt_on(prod_data, &why)) {
    g.why = "HALT: " + why;
    return g;
  }
  g.level = webull_live_level(prod_data, &why);
  if(g.level == SwitchLevel::Off) {
    g.why = why;
    return g;
  }
  NetworkSwitch net = load_broker_network(repo, prod_data);
  if(!net.enabled) {
    g.why = net.why;
    return g;
  }
  g.go = true;
  g.why = std::string("the Webull live switch is ") + level_name(g.level) + ", " + net.why;
  return g;
}

// ---- the run

namespace {

std::string watchlist_calls_path(const std::string &prod_data) {
  return (fs::path(prod_data) / "brokers" / "webull" / "live" / "watchlist_calls.jsonl").string();
}

Json find_id(const std::vector<std::pair<std::string, Json>> &lists, const std::string &name) {
  for(const auto &kv : lists)
    if(kv.first == name) return kv.second;
  return Json();
}

}  // namespace

WatchlistRun run_watchlist(const WatchlistRunOptions &ro, const EnvFn &env, const WatchlistTransport &transport) {
  WatchlistRun run;
  run.gate = watchlist_gate(ro.repo, ro.prod_data);
  int minutes = cal::to_et(ro.now).minute;
  int close = cal::close_minute(cal::to_et(ro.now).date);   // A492: the after-hours list from 13:00 on an early close day
  std::string time = cal::et_iso(ro.now).substr(0, 19);
  Keys keys;
  Redactor redact;
  std::string calls_log = watchlist_calls_path(ro.prod_data);
  for(const WatchlistTarget &t : watchlist_targets(ro.out_root, ro.only_core)) {
    WatchlistPush p;
    p.core = t.core;
    p.root = t.root;
    WatchlistConfig cfg;
    std::vector<std::string> errors;
    J cj;
    std::string why;
    if(!read_json(watchlist_config_path(t.root), cj, &why)) errors.push_back(watchlist_config_path(t.root) + " can't be read" + (why.empty() ? "" : " (" + why + ")"));
    else parse_watchlist_config(cj, cfg, errors);
    if(!errors.empty()) {
      p.error = "config: ";
      for(size_t i = 0; i < errors.size(); i++) p.error += (i ? "; " : "") + errors[i];
      run.pushes.push_back(std::move(p));
      continue;
    }
    p.list = cfg.list;
    WatchlistPicks picks = watchlist_picks(t.root, minutes, cfg.top, close);
    p.source = picks.source;
    p.symbols = picks.symbols;
    fs::path vdir = fs::path(t.root) / "var" / "osa_webull_watchlist";
    std::string last_path = (vdir / "last.json").string(), attempt_path = (vdir / "attempt.json").string();
    if(picks.symbols.empty()) {
      p.skipped = "no picks in " + picks.source + ": the list is left as it is";
      run.pushes.push_back(std::move(p));
      continue;
    }
    J last, attempt;
    bool same_last = read_json(last_path, last) && last.is_object() && last.value("source", "") == picks.source &&
                     last.value("source_stamp", "") == picks.stamp;
    bool recent_fail = read_json(attempt_path, attempt) && attempt.is_object() && attempt.value("source", "") == picks.source &&
                       attempt.value("source_stamp", "") == picks.stamp && ro.now - attempt.value("ts", Ts(0)) < kWatchlistRetrySec;
    if(same_last && !ro.force) {
      p.skipped = "this list run is pushed (" + last.value("time", std::string("?")) + ")";
      run.pushes.push_back(std::move(p));
      continue;
    }
    if(recent_fail && !ro.force) {
      p.skipped = "the push of this list run failed at " + attempt.value("time", std::string("?")) + ": tried again " +
                  std::to_string(kWatchlistRetrySec / 60) + " minutes after";
      run.pushes.push_back(std::move(p));
      continue;
    }
    p.due = true;
    if(ro.dry_run) {
      p.skipped = "dry run: no key read, nothing sent";
      run.pushes.push_back(std::move(p));
      continue;
    }
    if(!run.gate.go) {
      p.skipped = run.gate.why;
      run.pushes.push_back(std::move(p));
      continue;
    }
    if(!ro.protected_root.empty() && !output_allowed(ro.prod_data, last_path, ro.protected_root)) {
      p.error = "the core root is inside the old OSA's data root and was not handed over: nothing sent";
      run.pushes.push_back(std::move(p));
      continue;
    }
    // the keys: only now, after every switch said yes and a push is due
    if(!run.keys_read) {
      run.keys_read = true;
      for(const char *k : {"WEBULL_LIVE_APP_KEY", "WEBULL_LIVE_APP_SECRET"}) {
        std::string v = env ? env(k) : std::string();
        if(v.empty()) {
          run.error = std::string(k) + " is not in this process's environment (nothing sent)";
          keys.clear();
          break;
        }
        keys.push_back({k, v});
        redact.add(v);
      }
    }
    if(keys.empty()) {
      p.error = run.error;
      run.pushes.push_back(std::move(p));
      break;
    }
    auto call = [&](const std::string &name, const Json &args) -> Json {
      J line = J{{"time", time}, {"ts", ro.now}, {"core", t.core}, {"call", name}};
      run.calls++;
      try {
        Json r = transport(name, args, keys);
        line["result"] = "ok";
        append_jsonl(calls_log, line);
        return r;
      } catch(const BrokerError &e) {
        line["result"] = e.error_class.empty() ? "error" : e.error_class;
        line["error"] = redact(e.what());
        append_jsonl(calls_log, line);
        throw BrokerError(redact(e.what()), e.error_class.empty() ? "error" : e.error_class);
      } catch(const std::exception &e) {
        line["result"] = "bridge";
        line["error"] = redact(e.what());
        append_jsonl(calls_log, line);
        throw BrokerError(redact(e.what()), "bridge");
      }
    };
    try {
      auto lists = parse_watchlists(call("watchlists", Json::object()));
      for(const auto &pl : cfg.pull) {   // the old OSA: the pull first, not on a dry run
        Json id = find_id(lists, pl.first);
        if(id.is_null()) {
          p.pulled[pl.first] = "no such Webull list";
          continue;
        }
        std::vector<std::string> syms = parse_instruments(call("watchlist_items", Json{{"watchlist_id", id}}));
        std::string text = "# Webull list " + pl.first + ", pulled " + time + "\n";
        for(const auto &s : syms) text += s + "\n";
        std::string path = (fs::path(t.root) / pl.second).string();
        std::error_code ec;
        fs::create_directories(fs::path(path).parent_path(), ec);
        if(!atomic_write(path, text)) throw BrokerError("pull: cannot write " + path, "config");
        p.pulled[pl.first] = syms;
      }
      Json id = find_id(lists, cfg.list);
      if(id.is_null()) {
        call("watchlist_create", Json{{"name", cfg.list}});
        p.created = true;
        id = find_id(parse_watchlists(call("watchlists", Json::object())), cfg.list);
        if(id.is_null()) throw BrokerError("the watch list " + cfg.list + " was not there after its create", "infra");
      }
      std::vector<std::string> old = parse_instruments(call("watchlist_items", Json{{"watchlist_id", id}}));
      WatchlistDiff d = watchlist_diff(old, picks.symbols);
      if(!d.remove.empty()) call("watchlist_remove", Json{{"watchlist_id", id}, {"instruments", d.remove}});
      if(!d.add.empty()) call("watchlist_add", Json{{"watchlist_id", id}, {"instruments", d.add}});
      if(!d.sort.empty()) call("watchlist_sort", Json{{"watchlist_id", id}, {"instruments", d.sort}});
      p.removed = d.removed;
      p.added = d.added;
      p.pushed = true;
      J rec = J{{"list", cfg.list}, {"removed", d.removed}, {"added", d.added}, {"now", picks.symbols}, {"pulled", p.pulled},
                {"time", time}, {"source", picks.source}, {"dry_run", false}, {"source_stamp", picks.stamp}, {"created", p.created}};
      std::error_code ec;
      fs::create_directories(vdir, ec);
      atomic_write(last_path, rec.dump(1) + "\n");
      fs::remove(attempt_path, ec);
    } catch(const std::exception &e) {
      p.error = redact(e.what());
      std::error_code ec;
      fs::create_directories(vdir, ec);
      atomic_write(attempt_path, J{{"time", time}, {"ts", ro.now}, {"source", picks.source}, {"source_stamp", picks.stamp}, {"error", p.error}}.dump(1) + "\n");
    }
    run.pushes.push_back(std::move(p));
  }
  return run;
}

int watchlist_command(const std::vector<std::string> &args, const std::string &repo, const std::string &prod_data,
                      const std::string &osa_data, Ts now, std::ostream &out, std::ostream &err) {
  WatchlistRunOptions ro;
  for(size_t i = 0; i < args.size(); i++) {
    if(args[i] == "--dry-run") ro.dry_run = true;
    else if(args[i] == "--force") ro.force = true;
    else if(args[i] == "--core" && i + 1 < args.size()) ro.only_core = args[++i];
    else {
      err << "osa broker watchlist [--core NAME] [--force] [--dry-run]\n";
      return 2;
    }
  }
  ro.repo = repo;
  ro.prod_data = prod_data;
  ro.out_root = read_output_root(prod_data).root;
  ro.protected_root = osa_data;
  ro.now = now;
  EnvFn env = [](const std::string &k) {
    const char *v = std::getenv(k.c_str());
    return v ? std::string(v) : std::string();
  };
  WatchlistRun run;
  try {
    run = run_watchlist(ro, env, bridge_watchlist_transport(repo));
  } catch(const std::exception &e) {   // the text carries no key: every call's error is redacted before it leaves
    err << "osa broker watchlist: " << e.what() << "\n";
    return 1;
  }
  out << (run.gate.go ? "watch list push on: " : "watch list push off: ") << run.gate.why << "\n";
  if(run.pushes.empty()) out << "no core has etc/webull_watchlist.json under " << ro.out_root << ": nothing to do\n";
  int rc = 0;
  for(const auto &p : run.pushes) {
    out << p.core << ": ";
    if(!p.list.empty()) out << "list \"" << p.list << "\", ";
    if(!p.symbols.empty()) {
      out << "picks ";
      for(size_t i = 0; i < p.symbols.size(); i++) out << (i ? "," : "") << p.symbols[i];
      out << ", ";
    }
    if(p.pushed) {
      out << (p.created ? "created and pushed" : "pushed") << " (" << p.added.size() << " added, " << p.removed.size() << " removed)\n";
    } else if(!p.error.empty()) {
      out << "failed: " << p.error << "\n";
      rc = std::max(rc, p.error.rfind("config: ", 0) == 0 ? 2 : 1);
    } else out << p.skipped << "\n";
  }
  if(!run.error.empty()) err << "osa broker watchlist: " << run.error << "\n";
  return rc;
}

WatchlistTransport bridge_watchlist_transport(const std::string &repo, double timeout_sec) {
  auto holder = std::make_shared<std::unique_ptr<BridgeBroker>>();
  return [holder, repo, timeout_sec](const std::string &call, const Json &args, const Keys &keys) -> Json {
    const auto &ok = watchlist_calls();
    if(std::find(ok.begin(), ok.end(), call) == ok.end())   // a watch list call only: never an order
      throw BrokerError("watchlist: " + call + " is not a watch list call (refused, nothing sent)", "config");
    if(!*holder) {
      std::vector<std::string> argv = {"python3", "-m", "osa_broker.bridge", "--api", "webull_watchlist", "--mode", "live", "--read-only"};
      *holder = std::make_unique<BridgeBroker>("webull_watchlist", Mode::Live, true, Capabilities{true, true, false}, argv,
                                               (fs::path(repo) / "python" / "osa_broker").string(), timeout_sec, keys);
    }
    return (*holder)->request(call, args);
  };
}

}  // namespace brokerapi
}  // namespace osa
