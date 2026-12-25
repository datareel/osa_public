// SPDX-License-Identifier: GPL-3.0-or-later
// news_calendar.cpp: the calendar job's command line (the port of the old OSA's calendar program main: the same options,
// stdout and exit codes), the HTTP seam (recorded answers, or the one live fetcher of the news service) and the macro
// calendar refresh. See news_calendar.h.
#include "news_calendar.h"

#include <memory>

#include "news_keys.h"

#include <sys/file.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <thread>

#include "alerts.h"
#include "cal_entries.h"
#include "cal_json.h"
#include "calendar.h"
#include "json_io.h"
#include "macro_calendar.h"
#include "news_fetch_live.h"
#include "news_service.h"
#include "output_root.h"
#include "feeds_registry.h"
#include "provider_chain.h"
#include "sources/cal_sources.h"
#include "rate_limit.h"

namespace osa::newscal {

namespace {

namespace fs = std::filesystem;
const char *PROG = "osa_services news calendar";

void log_line(const std::string &msg) {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  struct tm t;
  time_t s = tv.tv_sec;
  localtime_r(&s, &t);
  char b[64];
  strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &t);
  fprintf(stderr, "%s,%03d news.calendar %s\n", b, (int)(tv.tv_usec / 1000), msg.c_str());
  fflush(stderr);
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? std::string(v) : std::string();
}

// ---------------------------------------------------------------- HTTP: recorded, replayed or live (the old OSA's Http)
std::string urlencode(const std::string &s) {   // urllib.parse.quote_plus
  static const char *hex = "0123456789ABCDEF";
  std::string o;
  for(unsigned char c : s) {
    if(std::isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') o += (char)c;
    else if(c == ' ') o += '+';
    else {
      o += '%';
      o += hex[c >> 4];
      o += hex[c & 15];
    }
  }
  return o;
}
std::string full_url(const std::string &url, const Params &params) {
  if(params.empty()) return url;
  std::string q;
  for(auto &kv : params) q += (q.empty() ? "" : "&") + urlencode(kv.first) + "=" + urlencode(kv.second);
  return url + (url.find('?') != std::string::npos ? "&" : "?") + q;
}
std::string host_path(const std::string &url) {   // host + path, never the query
  std::string u = url;
  size_t s = u.find("://");
  if(s != std::string::npos) u = u.substr(s + 3);
  size_t q = u.find_first_of("?#");
  return q == std::string::npos ? u : u.substr(0, q);
}
// the recorded answer's file name: the URL without its scheme and api_key parameter, [A-Za-z0-9._-] kept, the rest '_'
// (the old OSA's answer_key: its recorded answers are this program's test fixtures)
std::string answer_key(const std::string &url) {
  std::string u = url;
  size_t s = u.find("://");
  if(s != std::string::npos) u = u.substr(s + 3);
  size_t q = u.find('?');
  if(q != std::string::npos) {
    std::string base = u.substr(0, q), query = u.substr(q + 1), kept;
    std::stringstream ss(query);
    std::string part;
    while(std::getline(ss, part, '&')) {
      if(part.rfind("api_key=", 0) == 0) continue;   // guard-ok: a query parameter name, not a key
      kept += (kept.empty() ? "" : "&") + part;
    }
    u = kept.empty() ? base : base + "?" + kept;
  }
  std::string o;
  for(char c : u) o += (std::isalnum((unsigned char)c) || c == '.' || c == '_' || c == '-') ? c : '_';
  return o;
}
std::string slurp(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  std::stringstream ss;
  ss << f.rdbuf();
  return ss.str();
}
void save_file(const std::string &path, const std::string &text) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::ofstream f(path, std::ios::binary | std::ios::trunc);
  f << text;
}

struct Http {
  std::string replay, record, request_log;
  news::Fetcher *live = nullptr;   // the news service's live fetcher (keys filled from the key store); null: no network
  double gap = 2.0;                // 30 requests a minute, spaced evenly
  std::chrono::steady_clock::time_point next_at{};

  std::string get(const std::string &url0, const std::vector<std::pair<std::string, std::string>> &headers, const Params &params,
                  const std::string &key_record) {
    std::string url = full_url(url0, params), key = answer_key(url), where = host_path(url);
    if(!request_log.empty()) {
      std::ofstream f(request_log, std::ios::app);
      f << key << "\n";
    }
    if(!replay.empty()) {
      std::string base = replay + "/" + key;
      struct stat st;
      if(stat((base + ".status").c_str(), &st) == 0) {
        std::string s = py_strip(slurp(base + ".status"));
        throw HttpError("HTTP " + s + " from " + where, atoi(s.c_str()));
      }
      if(stat((base + ".body").c_str(), &st) != 0) throw HttpError("no answer from " + where + ": no recorded answer", 0);
      return slurp(base + ".body");
    }
    if(!live) throw HttpError("no answer from " + where + ": fetch disabled", 0);
    auto now = std::chrono::steady_clock::now();
    if(next_at > now) std::this_thread::sleep_until(next_at);
    next_at = std::max(now, next_at) + std::chrono::milliseconds((int)(gap * 1000));
    news::Request r;
    r.source = "calendar";
    r.label = where;
    r.url = url0;
    r.params = params;
    r.headers = headers;
    r.key_record = key_record;
    news::Response resp = live->get(r);
    if(resp.status == 0) throw HttpError("no answer from " + where + ": " + resp.error, 0);
    if(resp.status < 200 || resp.status >= 300) {
      if(!record.empty()) save_file(record + "/" + key + ".status", std::to_string(resp.status) + "\n");
      throw HttpError("HTTP " + std::to_string(resp.status) + " from " + where, resp.status);
    }
    if(!record.empty()) save_file(record + "/" + key + ".body", resp.body);
    return resp.body;
  }
};

// ---------------------------------------------------------------- the command line (the old OSA's argparse behaviour)
[[noreturn]] void usage_error(const std::string &msg) {
  fprintf(stderr, "usage: %s [fetch|set|show] ...\n%s: error: %s\n", PROG, PROG, msg.c_str());
  exit(64);
}
bool parse_now(const std::string &s, Now &now) {
  if(s.empty()) return false;
  if(std::all_of(s.begin(), s.end(), [](char c) { return isdig(c) || c == '.'; })) {
    now.us = (int64_t)(strtod(s.c_str(), nullptr) * US + 0.5);
    return true;
  }
  try {
    now.us = parse_utc(s) * US;
    return true;
  } catch(...) {
    return false;
  }
}
Now real_now() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return Now{(int64_t)tv.tv_sec * US + tv.tv_usec};
}

struct Args {
  std::string cmd, out, sources, symbol, kind, note, now_s, replay, record, request_log;
  int days = 30;
  std::vector<std::string> pos, moved_to;
  bool postponed = false, cancelled = false, clear = false, has_actual = false, has_moved = false;
  bool live = false, no_keys = false, test_keys = false, no_macro = false;
  double actual = 0;
};

Args parse_args(int argc, char **argv) {
  Args a;
  for(size_t i = 0; i < calendar_sources().size(); i++) a.sources += (i ? "," : "") + calendar_sources()[i];
  std::vector<std::string> v(argv, argv + argc);
  if(!v.empty() && (v[0] == "-h" || v[0] == "--help")) {
    printf("usage: %s [fetch] [--days N] [--sources LIST] [--live] [--out DIR] [--no-macro]\n"
           "       %s set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear) [--symbol S]"
           " [--kind K] [--note TEXT] [--out DIR] [--no-macro]\n       %s show DAY [--out DIR]\n"
           "  test options of fetch / set: --now WHEN, --replay DIR, --record DIR, --request-log FILE, --no-keys, --test-keys\n",
           PROG, PROG, PROG);
    exit(0);
  }
  if(v.empty() || v[0].rfind("--", 0) == 0) v.insert(v.begin(), "fetch");   // fetch by default (the old OSA's wrapper)
  a.cmd = v[0];
  if(a.cmd != "fetch" && a.cmd != "set" && a.cmd != "show")
    usage_error("argument cmd: invalid choice: '" + a.cmd + "' (choose from 'fetch', 'set', 'show')");
  int modes = 0;
  for(size_t i = 1; i < v.size(); i++) {
    std::string o = v[i], val;
    bool inl = false;
    if(o.rfind("--", 0) == 0 && o.find('=') != std::string::npos) {
      val = o.substr(o.find('=') + 1);
      o = o.substr(0, o.find('='));
      inl = true;
    }
    auto need = [&]() -> std::string {
      if(inl) return val;
      if(i + 1 >= v.size() || (v[i + 1].rfind("-", 0) == 0 && v[i + 1].size() > 1 && !isdig(v[i + 1][1])))
        usage_error("argument " + o + ": expected one argument");
      return v[++i];
    };
    bool fs_ = a.cmd == "fetch" || a.cmd == "set";
    if(o == "--out") a.out = need();
    else if(o == "--days" && a.cmd == "fetch") {
      std::string d = need();
      char *end = nullptr;
      long n = strtol(d.c_str(), &end, 10);
      if(d.empty() || *end || n < 1 || n > 400) usage_error("argument --days: invalid int value: '" + d + "'");
      a.days = (int)n;
    } else if(o == "--sources" && a.cmd == "fetch") a.sources = need();
    else if(o == "--live" && a.cmd == "fetch") a.live = true;
    else if(o == "--now" && fs_) a.now_s = need();
    else if(o == "--replay" && fs_) a.replay = need();
    else if(o == "--record" && fs_) a.record = need();
    else if(o == "--request-log" && fs_) a.request_log = need();
    else if(o == "--no-keys" && fs_) a.no_keys = true;
    else if(o == "--test-keys" && fs_) a.test_keys = true;
    else if(o == "--no-macro" && fs_) a.no_macro = true;
    else if(a.cmd == "set" && o == "--moved-to") {
      a.has_moved = true;
      modes++;
      if(inl) a.moved_to.push_back(val);
      while(i + 1 < v.size() && v[i + 1].rfind("-", 0) != 0) a.moved_to.push_back(v[++i]);
      if(a.moved_to.empty()) usage_error("argument --moved-to: expected at least one argument");
    } else if(a.cmd == "set" && o == "--postponed") {
      a.postponed = true;
      modes++;
    } else if(a.cmd == "set" && o == "--cancelled") {
      a.cancelled = true;
      modes++;
    } else if(a.cmd == "set" && o == "--clear") {
      a.clear = true;
      modes++;
    } else if(a.cmd == "set" && o == "--actual") {
      std::string x = need();
      auto f = py_num(json(x));
      if(!f && ascii_lower(py_strip(x)) != "nan") usage_error("argument --actual: invalid float value: '" + x + "'");
      a.actual = f ? *f : NAN;
      a.has_actual = true;
      modes++;
    } else if(a.cmd == "set" && o == "--symbol") a.symbol = need();
    else if(a.cmd == "set" && o == "--kind") {
      a.kind = need();
      if(a.kind != "" && a.kind != "macro_release" && a.kind != "central_bank" && a.kind != "earnings")
        usage_error("argument --kind: invalid choice: '" + a.kind + "' (choose from '', 'macro_release', 'central_bank', 'earnings')");
    } else if(a.cmd == "set" && o == "--note") a.note = need();
    else if(o.rfind("-", 0) == 0 && o.size() > 1) usage_error("unrecognized arguments: " + v[i]);
    else a.pos.push_back(v[i]);
  }
  size_t want = a.cmd == "set" ? 2 : a.cmd == "show" ? 1 : 0;
  if(a.pos.size() < want)
    usage_error(std::string("the following arguments are required: ") + (a.cmd == "show" ? "day" : a.pos.empty() ? "name, day" : "day"));
  if(a.pos.size() > want) usage_error("unrecognized arguments: " + a.pos[want]);
  if(a.live && a.test_keys) usage_error("--test-keys is a test option: not with --live");
  if(a.cmd == "set") {
    if(modes == 0) usage_error("one of the arguments --moved-to --postponed --cancelled --actual --clear is required");
    if(modes > 1) usage_error("argument: not allowed with another of --moved-to --postponed --cancelled --actual --clear");
  }
  return a;
}

bool under(const std::string &p, const std::string &root) {
  if(root.empty()) return false;
  std::error_code ec;
  std::string a = fs::weakly_canonical(p, ec).string(), b = fs::weakly_canonical(root, ec).string();
  return a == b || (a.size() > b.size() && a.compare(0, b.size(), b) == 0 && a[b.size()] == '/');
}

// ---------------------------------------------------------------- the macro calendar names (A45, D37)
// the macro calendar's event names for one calendar entry ({} when it is not one of the major kinds)
std::vector<std::pair<std::string, int>> macro_names(const json &e) {   // (name, minutes after the entry's time)
  std::string kind = py_strv(get(e, "kind")), name = py_strv(get(e, "name"));
  if(truthy(get(e, "indicator"))) return {};
  if(kind == "central_bank" && is_fomc_decision(name)) return {{"FOMC decision", 0}, {"FOMC press conference", 30}};
  if(kind != "macro_release") return {};
  std::string c = canonical_release(name);
  if(c == "Employment Situation") return {{"Jobs report", 0}};
  if(c == "Consumer Price Index") return {{"CPI", 0}};
  if(c == "Producer Price Index") return {{"PPI", 0}};
  return {};
}
std::string plus_min(const std::string &hhmm_s, int add) {
  int m = cal::parse_hhmm(hhmm_s);
  if(m < 0) return "";
  m += add;
  return m >= 0 && m < 1440 ? cal::hhmm(m) : "";
}

}  // namespace

bool refresh_macro_calendar(const std::string &cal_out, const std::string &base, const std::string &target, const std::string &today,
                            int days, MacroMerge &out, std::string &why) {
  out = MacroMerge();
  J doc;
  std::string rwhy;
  if(!read_json(base, doc, &rwhy)) {
    why = base + ": " + rwhy;
    return false;
  }
  std::vector<MacroEvent> have;
  std::vector<std::string> errs;
  if(!load_macro_calendar(doc, have, errs)) {
    why = base + " refused: " + (errs.empty() ? "?" : errs.front());
    return false;
  }
  // (date, name) -> event; the owner's other events and flags stay as they are
  std::map<std::pair<std::string, std::string>, MacroEvent> ev;
  for(const auto &e : have) ev[{e.date, e.name}] = e;
  cal::Date t0;
  if(!cal::parse_date(today, t0)) {
    why = "bad day " + today;
    return false;
  }
  CalendarStore store(cal_out);
  auto upsert = [&](const std::string &date, const std::string &name, const std::string &time) {
    auto k = std::make_pair(date, name);
    auto it = ev.find(k);
    if(it == ev.end()) {
      MacroEvent m;
      m.date = date;
      m.time = time;
      m.name = name;
      m.major = true;   // the five kinds are major by default (D37); an owner's major: false is kept
      ev[k] = m;
      out.added++;
      out.notes.push_back("added " + date + " " + time + " " + name);
    } else if(it->second.time != time) {
      out.notes.push_back("moved " + date + " " + name + " " + it->second.time + " -> " + time);
      it->second.time = time;
      out.moved++;
    }
  };
  auto drop = [&](const std::string &date, const std::string &name, const std::string &why_drop) {
    if(ev.erase({date, name})) {
      out.removed++;
      out.notes.push_back("removed " + date + " " + name + " (" + why_drop + ")");
    }
  };
  for(int i = 0; i <= days; i++) {
    std::string day = cal::iso(cal::civil_from_days(cal::days_from_civil(t0) + i));
    DayState st = store.load(day);
    for(const auto &id : st.order) {
      const json &e = st.m[id];
      auto names = macro_names(e);
      if(names.empty()) continue;
      auto text_of = [&](const char *k) {   // a JSON null is no value (py_strv would give "None")
        const json &v = get(e, k);
        return v.is_null() ? std::string() : py_strv(v);
      };
      std::string status = text_of("status"), time = text_of("time_et"), moved = text_of("moved_to");
      if(!moved.empty()) {   // "YYYY-MM-DD[ HH:MM]": out of this day, in at the new one when it has a time
        for(auto &n : names) drop(day, n.first, "moved to " + moved);
        std::string md = moved.substr(0, 10), mt = moved.size() >= 16 ? moved.substr(11, 5) : "";
        cal::Date tmp;
        if(cal::parse_date(md, tmp) && !mt.empty())
          for(auto &n : names) {
            std::string tt = plus_min(mt, n.second);
            if(!tt.empty()) upsert(md, n.first, tt);
          }
        continue;
      }
      if(status == "postponed" || status == "cancelled") {
        for(auto &n : names) drop(day, n.first, status);
        continue;
      }
      if(time.empty()) continue;   // a date-only entry: no time to pause around
      for(auto &n : names) {
        std::string tt = plus_min(time, n.second);
        if(!tt.empty()) upsert(day, n.first, tt);
      }
    }
  }
  out.changed = out.added || out.moved || out.removed;
  if(!out.changed && base == target) return true;
  std::vector<MacroEvent> all;
  for(auto &kv : ev) all.push_back(kv.second);
  std::sort(all.begin(), all.end(), [](const MacroEvent &a, const MacroEvent &b) {
    return a.date != b.date ? a.date < b.date : a.time != b.time ? a.time < b.time : a.name < b.name;
  });
  std::string text = "{\n \"schema\": \"macro_calendar/1\",\n \"events\": [\n";
  for(size_t i = 0; i < all.size(); i++)
    text += "  {\"date\": " + J(all[i].date).dump() + ", \"time\": " + J(all[i].time).dump() + ", \"name\": " + J(all[i].name).dump() +
            ", \"major\": " + (all[i].major ? "true" : "false") + "}" + (i + 1 < all.size() ? "," : "") + "\n";
  text += " ]\n}\n";
  std::vector<MacroEvent> check;
  errs.clear();
  if(!load_macro_calendar(J::parse(text), check, errs)) {   // never write a file the trader would refuse
    why = "the refreshed macro calendar would be refused: " + (errs.empty() ? "?" : errs.front());
    return false;
  }
  if(!atomic_write(target, text, &rwhy)) {
    why = target + ": " + rwhy;
    return false;
  }
  return true;
}

int calendar_main(int argc, char **argv, const char *repo_dir) {
  setenv("TZ", "America/New_York", 1);   // every day and HH:MM of the sources is US Eastern
  tzset();
  Args a = parse_args(argc, argv);
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services news calendar: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  OutputRoot root = read_output_root(prod_root);
  std::string out = a.out.empty() ? root.root + "/db/news/calendar" : a.out;
  if(a.cmd != "show") {   // writes: through the output root (the old OSA's data folder only once it is handed over)
    std::string osa = env("OSA_DATA"), home = env("HOME");
    if(!output_allowed(prod_root, out, osa) || (!home.empty() && !output_allowed(prod_root, out, home + "/osa_data"))) {
      std::cerr << "osa_services news calendar: refused: " << out << " is the old OSA's data and the takeover has not handed it over"
                << (root.error.empty() ? "" : " (" + root.error + ")") << "\n";
      return 2;
    }
  }
  CalendarStore store(out);
  auto warn = [](const std::string &m) { log_line(m); };
  Now now = real_now();
  if(!a.now_s.empty() && !parse_now(a.now_s, now)) usage_error("argument --now: 'YYYY-MM-DDTHH:MM:SSZ' or epoch seconds");
  Ts now_s = now.sec();

  if(a.cmd == "show") {
    DayState s = store.load(a.pos[0]);
    std::vector<json> es;
    for(auto &id : s.order) es.push_back(s.m[id]);
    auto key = [](const json &e) {
      return std::make_pair(truthy(get(e, "time")) ? py_strv(e["time"]) : std::string("z"), py_strv(e.at("name")));
    };
    std::stable_sort(es.begin(), es.end(), [&](const json &x, const json &y) { return key(x) < key(y); });
    for(auto &e : es) printf("%s\n", py_dumps(e, false).c_str());
    return 0;
  }

  // one fetch / set at a time
  std::error_code mkec;
  fs::create_directories(prod_root + "/var", mkec);
  int lock = ::open((prod_root + "/var/news_calendar.lock").c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(lock >= 0 && ::flock(lock, LOCK_EX | LOCK_NB) != 0) {
    if(a.cmd == "fetch") {
      std::cout << "news calendar: another run holds var/news_calendar.lock; nothing to do\n";
      return 0;
    }
    if(::flock(lock, LOCK_EX) != 0) return 1;
  }

  // the keys: placeholders only; a live run reads them from the key store through etc/key_map.json (news_keys.h:
  // LiveKeys), a test run has none
  news::NoKeys no_keys;
  std::unique_ptr<news::LiveKeys> live_keys;
  if(a.live) live_keys = std::make_unique<news::LiveKeys>(prod_root, repo_dir);
  news::KeyReader &keys = live_keys ? static_cast<news::KeyReader &>(*live_keys) : no_keys;
  bool replay = !a.replay.empty();
  SecretGet sec = [&](const std::string &record, const std::string &field) -> std::string {
    std::string v;
    if(a.no_keys) return "";
    if(replay || a.test_keys) return "{key:" + field + "}";   // tests: as if the store had the key (never live)
    return keys.field(record, field, v) ? "{key:" + field + "}" : "";
  };
  news::CurlFetcher curl(keys);
  std::unique_ptr<data::RateGate> rate;
  Http http;
  http.replay = a.replay;
  http.record = a.record;
  http.request_log = a.request_log;
  HttpGet get_fn = [&](const std::string &u, const std::vector<std::pair<std::string, std::string>> &h, const Params &p,
                       const std::string &rec) { return http.get(u, h, p, rec); };
  AlertLog alerts(prod_root + "/var/alerts.jsonl");
  std::string today_iso;
  {
    struct tm lt = et_tm(now_s);
    Date d{lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday};
    today_iso = iso(d);
  }
  auto macro_refresh = [&](int days) {
    if(a.no_macro) return;
    MacroMerge mm;
    std::string why, target = prod_root + "/etc/macro_calendar.json";
    std::string base = macro_calendar_path(prod_root, repo_dir);
    if(!refresh_macro_calendar(out, base, target, today_iso, days, mm, why)) {
      log_line("macro calendar not refreshed: " + why);
      alerts.raise("news_calendar:macro", "warn", "news calendar: etc/macro_calendar.json not refreshed: " + why, now_s);
      return;
    }
    for(auto &n : mm.notes) log_line("macro calendar: " + n);
    log_line("macro calendar: " + std::to_string(mm.added) + " added, " + std::to_string(mm.moved) + " moved, " +
             std::to_string(mm.removed) + " removed (" + target + ")");
  };

  try {
    if(a.cmd == "set") {
      std::string action = a.has_moved ? "moved" : a.postponed ? "postponed" : a.cancelled ? "cancelled" : a.has_actual ? "actual" : "clear";
      std::vector<std::string> to = a.moved_to;
      to.push_back("");
      to.push_back("");
      if(a.has_moved && a.moved_to.size() > 2) usage_error("--moved-to DAY [HH:MM]");
      ojson req;
      try {
        req = manual_request(a.pos[0], a.pos[1], action, now, to[0], to[1], a.has_actual ? json(a.actual) : json(), a.kind, a.symbol,
                             a.note);
      } catch(const ValueErr &e) {
        usage_error(e.what());
      }
      append_manual(out, req);
      auto written = update(store, {}, now, !sec(FRED_KEY_RECORD, FRED_KEY_FIELD).empty(), nullptr, load_manual(out), warn);
      ojson dw = ojson::object();
      for(auto &w : written) dw[w.first] = w.second;
      ojson res;
      res["set"] = req;
      res["days_written"] = dw;
      printf("%s\n", py_dumps(res, false).c_str());
      fflush(stdout);
      macro_refresh(60);
      return 0;
    }

    // fetch: a real fetch needs --live and the job enabled; recorded answers (--replay) never leave the machine
    std::string jobs = prod_root + "/etc/jobs.json";
    J probe;
    if(!read_json(jobs, probe)) jobs = std::string(repo_dir) + "/etc/jobs.json";
    if(!replay && (!a.live || !news::job_enabled(jobs, "news_calendar"))) {
      std::cerr << "calendar fetch is disabled: fetch needs --live and the job news_calendar enabled in " << jobs
                << " (the job stays disabled until the owner's takeover), or --replay DIR\n";
      return 2;
    }
    if(!replay) {
      rate = data::live_rate_gate(curl, prod_root, repo_dir);   // the shared provider rate limits (data/rate_limit.h)
      http.live = rate.get();
    }
    data::ProvidersConfig pcfg;
    std::vector<std::string> perrs;
    if(!data::load_providers_file(data::providers_path(prod_root, repo_dir), pcfg, perrs)) {
      std::cerr << "etc/providers.json refused:\n";
      for(auto &e : perrs) std::cerr << "  " << e << "\n";
      return 2;
    }
    data::ProviderChain chain(pcfg.services["calendar"], prod_root);
    if(!data::read_feeds_owner(prod_root).osa()) {   // one poller per provider: nothing is fetched while the old OSA owns the feeds
      data::CycleReport r = chain.run(now_s, [](const data::ProviderSpec &) { return data::Attempt{false, "not asked"}; });
      std::cerr << "news calendar refused: " << data::kFeedsHeld << " (status " << data::level_name(r.level) << ")\n";
      return 2;
    }
    struct tm lt = et_tm(now_s);
    Date today{lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday};
    bool fred_on = !sec(FRED_KEY_RECORD, FRED_KEY_FIELD).empty();
    if(!fred_on)
      log_line("no FRED key in the key store: no BLS release dates (CPI, PPI, jobs, JOLTS) and no actuals; past macro "
               "releases stay 'unconfirmed'");
    std::vector<std::string> wanted;
    {
      std::stringstream ss(a.sources);
      std::string n;
      while(std::getline(ss, n, ','))
        if(!n.empty()) wanted.push_back(n);
    }
    std::vector<json> raws;
    std::vector<std::string> failed, not_on_plan;
    auto fetch_one = [&](const std::string &name) -> bool {   // true: the source answered (or had no key)
      try {
        json got = fetch_source(get_fn, name, sec, today, a.days, out + "/inputs", warn);
        log_line(name + ": " + std::to_string(got.size()) + " entries");
        for(auto &x : got) raws.push_back(x);
        return true;
      } catch(const NotOnPlan &e) {
        not_on_plan.push_back(name);
        log_line(std::string(e.what()) + " (the official schedules stand alone)");
        return true;
      } catch(const std::exception &e) {   // HttpError, ValueErr (a bad page or answer)
        failed.push_back(name);
        log_line(name + ": " + e.what());
        return false;
      }
    };
    bool chain_ran = false;
    data::CycleReport cycle;
    for(size_t i = 0; i < wanted.size(); i++) {
      const std::string &name = wanted[i];
      if(chain_source(name)) {
        if(chain_ran) continue;
        chain_ran = true;
        // the calendar API sources, through the provider chain (in the order asked; a provider the chain does not
        // know how to read answers "no reader")
        cycle = chain.run(now_s, [&](const data::ProviderSpec &p) {
          if(!chain_provider_readable(p.name)) return data::Attempt{false, "no calendar reader for provider " + p.name};
          std::string why;
          bool earnings = false;   // this attempt's earnings call answered
          if(sec(EARNINGS_KEY_RECORD, EARNINGS_KEY_FIELD).empty()) why = "no key " + std::string(EARNINGS_KEY_RECORD) + " in the key store";
          bool ok = true;
          for(size_t j = i; j < wanted.size(); j++)
            if(chain_source(wanted[j])) {
              size_t before = failed.size(), had = raws.size();
              bool got = fetch_one(wanted[j]);
              bool economic = economic_source(wanted[j]);
              if(got && !economic) {
                earnings = true;
                if(a.days >= 7 && raws.size() == had && why.empty()) {   // a week of earnings is never empty
                  why = wanted[j] + ": answered with no entries";
                  ok = false;
                }
              }
              if(!got && economic && earnings) {
                // the economic call is not on every plan and the official schedules stand alone: a time out there is
                // that one source's failure, not the provider's
                alerts.raise("news_calendar_source:" + wanted[j], "warn", "news calendar: source " + wanted[j] + " failed (the others stand)", now_s);
                got = true;
              }
              if(!got && why.empty()) why = wanted[j] + ": " + (failed.size() > before ? "failed" : "no answer");
              ok = ok && got;
              if(j + 1 < wanted.size() && a.replay.empty()) std::this_thread::sleep_for(std::chrono::seconds(1));
            }
          return data::Attempt{ok && why.empty(), why};
        });
        continue;
      }
      bool known = std::find(calendar_sources().begin(), calendar_sources().end(), name) != calendar_sources().end();
      std::string off;
      if(known && !data::feed_enabled(prod_root, "market", name, &off, repo_dir)) {   // etc/feeds.json: no longer used
        log_line(name + ": disabled in etc/feeds.json (" + off + "), not asked");
        continue;
      }
      if(!fetch_one(name) && known)   // the official schedules (supplements): each failure alerted once a day
        alerts.raise("news_calendar_source:" + name, "warn", "news calendar: source " + name + " failed (the others stand)", now_s);
      if(name != "bls_file" && a.replay.empty()) std::this_thread::sleep_for(std::chrono::seconds(1));
    }
    std::string lo = iso(add_days(today, -a.days)), hi = iso(add_days(today, a.days));
    std::vector<json> kept;
    for(auto &r : raws) {
      std::string d = py_strv(r.at("day"));
      if(lo <= d && d <= hi) kept.push_back(r);
    }
    Actuals actuals;
    if(fred_on) actuals = [&](const json &e) { return fetch_fred_actual(get_fn, sec, py_strv(e.at("name")), py_strv(e.at("day"))); };
    auto written = update(store, kept, now, fred_on, actuals, load_manual(out), warn);
    ojson dw = ojson::object();
    for(auto &w : written) dw[w.first] = w.second;
    ojson res;
    res["entries"] = (int64_t)kept.size();
    res["days_written"] = dw;
    res["failed"] = failed;
    res["not_on_plan"] = not_on_plan;
    res["fred"] = fred_on;
    printf("%s\n", py_dumps(res, false).c_str());
    fflush(stdout);
    if(chain_ran) log_line("provider chain calendar: " + std::string(data::level_name(cycle.level)) +
                           (cycle.provider.empty() ? "" : " (" + cycle.provider + ")"));
    if(!kept.empty() || !written.empty()) macro_refresh(a.days);
    return !failed.empty() && kept.empty() ? 1 : 0;
  } catch(const std::exception &e) {
    log_line(std::string("ERROR ") + e.what());
    return 1;
  }
}

}  // namespace osa::newscal
