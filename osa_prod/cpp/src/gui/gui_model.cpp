// SPDX-License-Identifier: GPL-3.0-or-later
#include "gui_model.h"

#include "gate.h"
#include "ready_guard.h"
#include "scorecard.h"

#include <sys/stat.h>

#include <sys/file.h>
#include <fcntl.h>
#include <unistd.h>
#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>

#include "audit.h"
#include "broker_switches.h"
#include "calendar.h"
#include "core_host.h"
#include "health.h"
#include "market_source.h"
#include "provider_chain.h"
#include "session.h"

namespace fs = std::filesystem;

namespace osagui {

using namespace osa;

// ---------------- small helpers ----------------

static std::string env_or(const char *k, const std::string &d) {
  const char *v = std::getenv(k);
  return v && *v ? std::string(v) : d;
}
static std::string home() { return env_or("HOME", "."); }

std::string default_data_dir() { return env_or("OSA_PROD_DATA", home() + "/osa_prod_data"); }
std::string default_osa_data_dir() { return env_or("OSA_DATA", home() + "/osa_data"); }
std::string core_file(const std::string &data, const std::string &core) {
  return (fs::path(data) / "cores" / core / "core.json").string();
}
std::string day_folder(const std::string &data, const std::string &core, const std::string &day) {
  return (fs::path(data) / "cores" / core / day).string();
}
std::string today_et(Ts now) { return cal::iso(cal::to_et(now).date); }

static long long mtime_of(const std::string &p) {
  struct stat st {};
  return ::stat(p.c_str(), &st) == 0 ? static_cast<long long>(st.st_mtime) : 0;
}
static std::string js(const J &j, const char *k) {
  if(!j.is_object() || !j.contains(k) || j[k].is_null()) return "";
  return j[k].is_string() ? j[k].get<std::string>() : j[k].dump();
}
static double jd(const J &j, const char *k, double d = 0) {
  return j.is_object() && j.contains(k) && j[k].is_number() ? j[k].get<double>() : d;
}
static long long jll(const J &j, const char *k, long long d = 0) {
  return j.is_object() && j.contains(k) && j[k].is_number() ? j[k].get<long long>() : d;
}
static double pxd(const J &j, const char *k) { return dollars(jll(j, k)); }   // a Px field as dollars
static std::string hhmmss(const std::string &iso) { return iso.size() >= 19 ? iso.substr(11, 8) : iso; }

std::string money(double v) {
  char buf[64];
  std::snprintf(buf, sizeof buf, "%.2f", std::fabs(v));
  std::string d = buf, out;
  size_t dot = d.find('.');
  for(size_t i = 0; i < dot; i++) {
    out += d[i];
    size_t left = dot - i - 1;
    if(left > 0 && left % 3 == 0) out += ',';
  }
  return (v < 0 && std::fabs(v) >= 0.005 ? "-" : "") + out + d.substr(dot);
}
std::string num(double v, int decimals) {
  if(!std::isfinite(v)) return "-";
  char buf[64];
  std::snprintf(buf, sizeof buf, "%.*f", decimals, v);
  return buf;
}
std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string s;
  for(const std::string &x : v) s += (s.empty() ? "" : sep) + x;
  return s;
}

// ---------------- cores ----------------

std::string production_core(const std::string &data) {
  J j;
  if(!read_json((fs::path(data) / "cores" / "registry.json").string(), j) || !j.is_object()) return "";
  return js(j, "production");
}

std::vector<std::string> list_cores(const std::string &data) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(data) / "cores", ec))
    if(e.is_directory() && fs::exists(e.path() / "core.json")) out.push_back(e.path().filename().string());
  std::sort(out.begin(), out.end());
  std::string prod = production_core(data);
  auto it = std::find(out.begin(), out.end(), prod);
  if(it != out.end()) std::rotate(out.begin(), it, it + 1);
  return out;
}

std::vector<std::string> core_days(const std::string &data, const std::string &core) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(data) / "cores" / core, ec)) {
    std::string n = e.path().filename().string();
    cal::Date d;
    if(e.is_directory() && n.size() == 10 && cal::parse_date(n, d)) out.push_back(n);
  }
  std::sort(out.rbegin(), out.rend());
  return out;
}

bool load_core(const std::string &data, const std::string &core, CoreConfig &cfg, std::string *why) {
  std::string text;
  if(!read_text(core_file(data, core), text)) {
    if(why) *why = "no core.json";
    return false;
  }
  CheckResult r = check_core_text(core, text);
  if(!r.ok) {
    if(why) *why = join(r.errors, "; ");
    return false;
  }
  cfg = r.cfg;
  return true;
}

bool parse_prices(const std::string &text, std::vector<double> &out) {
  out.clear();
  std::string w;
  for(size_t i = 0; i <= text.size(); i++) {
    char ch = i < text.size() ? text[i] : ' ';
    if(ch == ' ' || ch == ',' || ch == '\t') {
      if(w.empty()) continue;
      char *e = nullptr;
      double d = std::strtod(w.c_str(), &e);
      if(!e || *e || !std::isfinite(d)) return false;
      out.push_back(d);
      w.clear();
    } else {
      w += ch;
    }
  }
  return true;
}

bool core_manual_buys(const std::string &data, const std::string &core) {
  J raw;
  return read_json(core_file(data, core), raw) && raw.is_object() && raw.contains("hold") && raw["hold"].is_object() &&
         raw["hold"].value("manual_buys", false) == true;
}

std::string hold_buy_refusal(const std::string &data, const std::string &core) {
  CoreConfig cfg;
  std::string why;
  if(!load_core(data, core, cfg, &why)) return "core " + core + ": its core.json is refused (" + why + ")";
  if(cfg.model != ModelType::TamRules && cfg.model != ModelType::FamRules) return "manual buys are for tam_rules / fam_rules cores only";
  if(cfg.run_mode != RunMode::Virtual) return "manual buys are virtual only";
  if(!core_manual_buys(data, core)) return "this core takes no manual buys (hold.manual_buys is false in its core.json)";
  return "";
}

// ---------------- manager ----------------

ReadyView read_ready(const std::string &data, Ts now) {
  ReadyView v;
  J r = osa::read_ready_latest(data);
  std::string today = today_et(now);
  osa::ReadyBlock b = osa::read_ready_block(data, today);
  v.blocks_prod = b.held;
  if(!r.is_object()) {
    v.line = "Readiness: no run yet (osa ready)";
    return v;
  }
  v.have = true;
  v.verdict = r.value("verdict", "");
  v.line = "Readiness: " + osa::ready_line(r) + (r.value("day", "") == today ? "" : " (not today)");
  if(b.held && !r.value("blocks_prod", false))
    v.line += "; PROD new entries held since " + b.spans.back().run + " (an earlier run today failed; osa ready release)";
  else if(b.block && !b.held)
    v.line += "; PROD hold from " + b.spans.back().run + " released at " + cal::et_iso(b.spans.back().until).substr(11, 5);
  return v;
}

// A402: the process is an osa manager, not only some process that got the number after a crash (its command line holds
// the word "manager" as an argument of an osa program)
static bool manager_process(long pid, const std::string &proc) {
  std::string cmd;
  if(pid <= 1 || !read_text(proc + "/" + std::to_string(pid) + "/cmdline", cmd)) return false;
  std::string first = cmd.substr(0, cmd.find('\0'));
  size_t slash = first.rfind('/');
  if(slash != std::string::npos) first = first.substr(slash + 1);
  return first.rfind("osa", 0) == 0 && cmd.find(std::string("\0manager\0", 9)) != std::string::npos;
}

ManagerView read_manager(const std::string &data, Ts now, const std::string &proc) {
  ManagerView m;
  std::string p = (fs::path(data) / "var" / "manager_status.json").string();
  J j;
  if(!read_json(p, j) || !j.is_object()) {
    m.note = "no manager status yet (var/manager_status.json)";
  } else {
    m.have = true;
    m.status = j;
    m.time = js(j, "time");
    Ts t = 0;
    if(!m.time.empty() && cal::parse_time(m.time, t)) m.age_sec = static_cast<long>(now - t);
    m.jobs_error = js(j, "jobs_error");
    if(j.contains("health") && j["health"].is_object() && j["health"].contains("flags") && j["health"]["flags"].is_array())
      for(const J &f : j["health"]["flags"])
        if(f.is_string()) m.flags.push_back(f.get<std::string>());
  }
  std::string pid;
  if(read_text((fs::path(data) / "var" / "manager.pid").string(), pid)) {
    m.pid = std::atol(pid.c_str());
    m.running = manager_process(m.pid, proc);
  }
  // A210: the ai group's manager: its cores and flags shown with the rest
  if(read_text((fs::path(data) / "var" / "manager_ai.pid").string(), pid)) {
    m.ai_split = true;
    m.ai_pid = std::atol(pid.c_str());
    m.ai_running = manager_process(m.ai_pid, proc);
    J a;
    if(read_json((fs::path(data) / "var" / "manager_ai_status.json").string(), a) && a.is_object()) {
      m.ai_time = js(a, "time");
      Ts t = 0;
      if(!m.ai_time.empty() && cal::parse_time(m.ai_time, t)) m.ai_age_sec = static_cast<long>(now - t);
      if(a.contains("cores") && a["cores"].is_object()) {
        if(!m.status.contains("cores") || !m.status["cores"].is_object()) m.status["cores"] = J::object();
        for(auto it = a["cores"].begin(); it != a["cores"].end(); ++it) m.status["cores"][it.key()] = it.value();
      }
      if(a.contains("health") && a["health"].is_object() && a["health"].contains("flags") && a["health"]["flags"].is_array())
        for(const J &f : a["health"]["flags"])
          if(f.is_string()) m.flags.push_back(f.get<std::string>());
    }
  }
  // a manager that lives but stopped writing its status is not working (it writes it every cycle)
  m.stale = m.running && (m.age_sec < 0 || m.age_sec > kManagerStaleSec);
  m.ai_stale = m.ai_split && m.ai_running && (m.ai_age_sec < 0 || m.ai_age_sec > kManagerStaleSec);
  return m;
}

std::string manager_line(const ManagerView &m, bool &warn) {
  warn = !m.have || !m.running || m.stale || (m.ai_split && (!m.ai_running || m.ai_stale));
  if(!m.have) return m.note;
  auto state = [](bool running, bool stale) {
    return std::string(!running ? "NOT running" : stale ? "running but NOT ANSWERING (old status)" : "running");
  };
  auto age = [](long sec) { return sec >= 0 ? " (" + std::to_string(sec) + " s ago)" : std::string(); };
  std::string s = "manager " + state(m.running, m.stale) + ", status " + m.time + age(m.age_sec) +
                  (m.jobs_error.empty() ? "" : ", jobs: " + m.jobs_error);
  if(m.ai_split)   // A210: the ai group's manager, the second line of the two
    s += "   |   AI manager " + state(m.ai_running, m.ai_stale) + (m.ai_time.empty() ? "" : ", status " + m.ai_time) + age(m.ai_age_sec);
  return s;
}

// ---------------- HALT (A403) ----------------

HaltView read_halt(const std::string &data) {
  HaltView h;
  std::string why;
  h.on = halt_on(data, &why);
  h.line = h.on ? "HALT IS ON: no core opens a new entry (exits still go). " + why : "HALT is off";
  return h;
}

bool halt_all(const std::string &data, const std::string &reason, Ts now, std::string &error) {
  audit::install_default(data);   // a halt and a resume are audit events, as from `osa broker halt`
  return set_halt(data, reason, now, error);
}

bool resume_all(const std::string &data, const std::string &confirm, Ts now, std::string &error) {
  audit::install_default(data);
  return clear_halt(data, confirm, now, error);
}

std::vector<std::string> data_service_flags(const std::string &data) {
  std::vector<std::string> out;
  for(const auto &r : osa::data::read_service_rows(data))
    if(r.level != osa::data::Level::Pass && r.level != osa::data::Level::None) out.push_back(osa::data::row_text(r));
  return out;
}

std::vector<AlertRow> read_alerts(const std::string &data, size_t max) {
  std::vector<AlertRow> out;
  const std::vector<J> &recs = grown_jsonl((fs::path(data) / "var" / "alerts.jsonl").string());
  for(auto it = recs.rbegin(); it != recs.rend() && out.size() < max; ++it)
    out.push_back({js(*it, "time"), js(*it, "level"), js(*it, "key"), js(*it, "text")});
  return out;
}

// ---------------- the card ----------------

static void config_state(const std::string &data, const std::string &core, CoreCard &c) {
  J st;
  bool have = read_json((fs::path(data) / "cores" / core / "var" / "status.json").string(), st) && st.is_object();
  std::string text;
  read_text(core_file(data, core), text);
  CheckResult now = check_core_text(core, text);
  char hex[24];
  std::snprintf(hex, sizeof hex, "%016llx", static_cast<unsigned long long>(content_hash(text)));
  if(!have) {
    c.config_bad = !now.ok;
    c.config_status = now.ok ? "file ok; no status yet (the manager has not read it)"
                             : "file refused by the loader: " + join(now.errors, "; ");
    return;
  }
  bool ok = st.value("config_ok", true);
  if(!ok) {
    c.config_bad = true;
    c.config_status = "REFUSED (keeps its last good config): " + js(st, "config_error");
    return;
  }
  if(!now.ok) {
    c.config_bad = true;
    c.config_status = "edited file refused by the loader (the last good config stays): " + join(now.errors, "; ");
    return;
  }
  if(js(st, "hash") != hex) {
    c.pending = true;
    c.config_status = "edited: applies on the manager's next cycle";
    return;
  }
  c.config_status = "ok, applied " + js(st, "applied_at");
}

CoreCard read_core_card(const std::string &data, const std::string &core, const std::string &day,
                        const ManagerView &mgr) {
  CoreCard c;
  c.name = core;
  CoreConfig cfg;
  std::string why;
  bool loaded = load_core(data, core, cfg, &why);
  // the raw file still tells the model and the switch when the loader refuses it
  J raw;
  read_json(core_file(data, core), raw);
  c.model = loaded ? model_name(cfg.model) : js(raw, "model");
  c.run_mode = loaded ? run_mode_name(cfg.run_mode) : js(raw, "run_mode");
  c.description = loaded ? cfg.description : js(raw, "description");
  c.enabled = loaded ? cfg.enabled : (raw.is_object() && raw.value("enabled", false));
  c.hold = c.model == "tam_rules" || c.model == "fam_rules" || c.model == "hold_ai";
  c.allow_short = loaded && cfg.trade.allow_short;
  c.manual_buys = c.hold && hold_buy_refusal(data, core).empty();
  config_state(data, core, c);
  for(const std::string &f : mgr.flags)
    if(f.rfind("core " + core + ":", 0) == 0) c.flags.push_back(f);

  if(c.hold) {
    std::string folder = (fs::path(data) / "cores" / core / "hold").string();
    J st, book;
    bool have_st = read_json(folder + "/status.json", st) && st.is_object();
    bool have_book = read_json(folder + "/book.json", book) && book.is_object();
    if(!have_st && !have_book) {
      c.note = "no hold book yet";
      return c;
    }
    c.has_day = true;
    c.day = js(st, "last_close").empty() ? js(st, "last_open") : js(st, "last_close");
    J sum = have_st ? st : (book.contains("summary") ? book["summary"] : J::object());
    c.cash = jd(sum, "cash");
    c.realized = jd(sum, "realized");
    c.equity = jd(sum, "equity");
    c.unrealized = jd(sum, "unrealized");
    if(have_book && book.contains("positions") && book["positions"].is_object())
      for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) {
        const J &p = it.value();
        PositionRow r;
        r.core = core;
        r.symbol = p.contains("plan") ? js(p["plan"], "product") : "";
        r.shares = jll(p, "shares");
        r.cost = dollars(jll(p, "cost"));
        r.avg = r.shares > 0 ? r.cost / r.shares : 0;
        r.stop = pxd(p, "stop");
        r.is_short = p.contains("plan") && js(p["plan"], "side") == "short";
        r.state = !p.value("open", false) ? "waiting" : r.is_short ? "short" : "held";
        if(r.shares > 0 && book.contains("marks") && book["marks"].is_object() && pxd(book["marks"], r.symbol.c_str()) > 0) {
          r.last = pxd(book["marks"], r.symbol.c_str());   // the hold book's own mark: the last close it stepped
          r.last_at = c.day;
          const double value = r.last * static_cast<double>(r.shares);
          r.open_pnl = r.is_short ? r.cost - value : value - r.cost;
        }
        r.manual = p.contains("plan") && p["plan"].is_object() && p["plan"].value("manual", false) == true;
        c.positions.push_back(r);
      }
    if(have_book && book.contains("tickets") && book["tickets"].is_object())   // the owner's buy tickets not adopted yet
      for(auto it = book["tickets"].begin(); it != book["tickets"].end(); ++it) {
        const J &t = it.value();
        TicketRow r;
        r.id = it.key();
        r.symbol = js(t, "product");
        r.shares = jll(t, "shares");
        r.limit = jd(t, "entry_high");
        r.stop = jd(t, "stop");
        if(t.contains("targets") && t["targets"].is_array())
          for(const J &x : t["targets"]) r.targets.push_back(jd(x, "price"));
        r.entry_by = js(t, "entry_by");
        c.tickets.push_back(r);
      }
    if(have_book && book.contains("orders") && book["orders"].is_array())
      for(const J &o : book["orders"])
        c.working.push_back(OrderRow{core, js(o, "symbol"), js(o, "side"), js(o, "type"), js(o, "purpose"), js(o, "tag"),
                                     "", jll(o, "qty"), pxd(o, "limit"), pxd(o, "stop"),
                                     static_cast<std::uint64_t>(jll(o, "id"))});
    if(have_book && book.contains("closed") && book["closed"].is_array())
      for(const J &x : book["closed"]) {
        if(x.contains("invested") && jll(x, "invested") <= 0) continue;   // a plan that ended before anything was bought is no trade
        c.round_trips++;
        long long r = jll(x, "realized");
        if(r > 0) c.wins++;
        if(r < 0) c.losses++;
      }
    for(const J &r : grown_jsonl(folder + "/journal.jsonl")) {
      std::string t = js(r, "type");
      if(t == "fill") c.fills++;
      else if(t == "refused") c.refusals++;
    }
    return c;
  }

  std::vector<std::string> days = core_days(data, core);
  c.day = day.empty() ? (days.empty() ? "" : days.front()) : day;
  if(!c.day.empty()) c.score = read_core_score(data, core, c.day);
  if(c.day.empty()) {
    c.note = "no trading day yet";
    return c;
  }
  std::string folder = day_folder(data, core, c.day);
  cal::Date d;
  if(!fs::is_directory(folder) || !cal::parse_date(c.day, d)) {
    c.note = "no data for " + c.day;
    return c;
  }
  c.has_day = true;
  // the books, rebuilt from the day's journal by the Session's own recovery (the same arithmetic as the manager)
  CoreConfig base = loaded ? cfg : CoreConfig();
  Session s(base, folder, d);
  std::string rwhy;
  if(!s.recover(&rwhy)) c.note = "journal: " + rwhy;
  const DayState &ds = s.day_state();
  c.cash = dollars(ds.cash);
  c.realized = dollars(ds.realized);
  c.equity = c.cash;
  std::vector<std::string> held;
  for(const auto &kv : ds.positions)
    if(kv.second.qty > 0) {
      PositionRow r;
      r.core = core;
      r.symbol = kv.first;
      r.state = "held";
      r.shares = kv.second.qty;
      r.avg = dollars(kv.second.avg());
      r.cost = dollars(kv.second.cost);
      c.equity += r.cost;
      c.positions.push_back(r);
      held.push_back(r.symbol);
    }
  for(const auto &kv : ds.shorts)   // A400: the short book; its cost is what the sales took in
    if(kv.second.qty > 0) {
      PositionRow r;
      r.core = core;
      r.symbol = kv.first;
      r.state = "short";
      r.is_short = true;
      r.shares = kv.second.qty;
      r.avg = dollars(kv.second.avg());
      r.cost = dollars(kv.second.cost);
      c.equity += dollars(kv.second.held - kv.second.cost);   // the cash held for it less what covering at the cost pays
      c.positions.push_back(r);
      held.push_back(r.symbol);
    }
  // A401: the last price the core traded on and the open profit or loss at it
  std::map<std::string, LastPrice> last = last_prices(data, core, c.day, held);
  for(PositionRow &p : c.positions) {
    auto it = last.find(p.symbol);
    if(it == last.end()) continue;
    p.last = it->second.price;
    p.last_at = it->second.at;
    double value = p.last * static_cast<double>(p.shares);
    p.open_pnl = p.is_short ? p.cost - value : value - p.cost;
    c.unrealized += p.open_pnl;
  }
  c.equity += c.unrealized;
  for(const Order *o : s.open_orders()) {
    c.working.push_back(OrderRow{core, o->in.symbol, side_name(o->in.side), order_type_name(o->in.type),
                                 purpose_name(o->in.purpose), o->in.tag, hhmmss(cal::et_iso(o->placed)), o->in.qty,
                                 dollars(o->in.limit), dollars(o->in.stop), o->id});
    if(o->in.purpose == Purpose::Stop)
      for(PositionRow &p : c.positions)
        if(p.symbol == o->in.symbol && p.is_short == (o->in.side == Side::Cover)) p.stop = dollars(o->in.stop);
  }
  for(const ClosedTrade &t : ds.closed) {
    c.round_trips++;
    if(t.pnl > 0) c.wins++;
    if(t.pnl < 0) c.losses++;
  }
  for(const J &r : grown_jsonl(folder + "/journal.jsonl"))
    if(js(r, "type") == "fill") c.fills++;
  c.decisions = static_cast<int>(grown_jsonl(folder + "/decisions.jsonl").size());
  int placed = 0;
  count_refusals(folder, c.refusals, placed);
  if(mgr.status.contains("cores") && mgr.status["cores"].is_object() && mgr.status["cores"].contains(core)) {
    const J &mc = mgr.status["cores"][core];
    if(js(mc, "day") == c.day) {
      c.next_minute = js(mc, "next_minute");
      c.finished = mc.value("finished", false);
    }
    if(mc.contains("health") && mc["health"].is_object() && mc["health"].value("all_refused", false) && c.flags.empty())
      c.flags.push_back("every entry refused");
  }
  return c;
}

// ---------------- trades ----------------

DayTrades read_day_trades(const std::string &folder, bool hold) {
  DayTrades out;
  std::string path = folder + "/journal.jsonl";
  if(!fs::exists(path)) {
    out.note = "no trades (no journal.jsonl)";
    return out;
  }
  // One round trip per symbol and side (a hold core: per plan). A400: a short opens on SHORT and closes on COVER, and
  // the positions carried in from the last session (carry_in, D47) are held from the start, as Session::carry_in books them
  struct Open {
    long long qty = 0;
    Money cost = 0, in_value = 0, out_value = 0, pnl = 0;
    long long in = 0, sold = 0;
    std::string opened, symbol, exit;
    bool is_short = false, carried = false;
  };
  std::map<std::string, Open> open;
  std::vector<std::string> order;   // keys in the order their trips started
  Money realized = 0;
  auto row = [](const Open &p, const std::string &closed) {
    double in = p.in > 0 ? dollars(p.in_value) / static_cast<double>(p.in) : 0;
    double went = p.sold > 0 ? dollars(p.out_value) / static_cast<double>(p.sold) : 0;
    TripRow t;
    t.symbol = p.symbol;
    t.opened = p.opened;
    t.closed = closed;
    t.exit = closed.empty() ? "held" : p.exit;
    t.side = p.is_short ? "short" : "long";
    t.shares = p.in;
    t.avg_buy = p.is_short ? went : in;
    t.avg_sell = p.is_short ? in : went;
    t.pnl = dollars(p.pnl);
    t.open = closed.empty();
    t.carried = p.carried;
    return t;
  };
  auto start = [&](const std::string &key, const std::string &symbol, const std::string &time, bool is_short) -> Open & {
    Open &p = open[key];
    if(p.qty == 0) {
      p = Open();
      p.opened = time;
      p.symbol = symbol;
      p.is_short = is_short;
      if(std::find(order.begin(), order.end(), key) == order.end()) order.push_back(key);
    }
    return p;
  };
  for(const J &r : grown_jsonl(path)) {
    std::string type = js(r, "type");
    if(type == "carry_in" && !hold) {
      osa::Carry c;
      if(!osa::Carry::from_json(r, c)) continue;
      const bool sh = c.side == osa::Dir::Short;
      Open &p = start(c.symbol + (sh ? "|short" : "|long"), c.symbol, c.from_day.empty() ? js(r, "time") : "carried from " + c.from_day, sh);
      if(!p.carried) p.pnl = c.realized;   // the round trip's part sales of the days before
      p.carried = true;
      p.qty += c.qty;
      p.in += c.qty;
      p.cost += c.cost;
      p.in_value += c.cost;
      continue;
    }
    if(type != "fill") continue;
    FillRow f;
    f.time = js(r, "time");
    f.symbol = js(r, "symbol");
    f.side = js(r, "side");
    f.qty = jll(r, "qty");
    Px price = hold ? px(jd(r, "price")) : jll(r, "price");
    f.price = dollars(price);
    f.purpose = hold ? js(r, "leg") : js(r, "purpose");
    f.tag = js(r, "tag");
    out.fills.push_back(f);
    bool is_short = f.side == "SHORT" || f.side == "COVER";
    std::string key = hold && !js(r, "plan_id").empty() ? js(r, "plan_id") : f.symbol + (is_short ? "|short" : "|long");
    if(f.side == "BUY" || f.side == "SHORT") {
      Open &p = start(key, f.symbol, f.time, is_short);
      p.qty += f.qty;
      p.in += f.qty;
      p.cost += price * f.qty;
      p.in_value += price * f.qty;
      continue;
    }
    if(f.side != "SELL" && f.side != "COVER") continue;
    Open &p = open[key];
    long long q = std::min(f.qty, p.qty);
    if(q <= 0) {
      out.unmatched++;   // shares the journal never took in: said in the note, never silently left out
      continue;
    }
    Money basis = p.cost * q / p.qty;   // the Session's average cost (session.cpp apply_fill, apply_short_fill)
    Money pnl = is_short ? basis - price * q : price * q - basis;
    p.pnl += pnl;
    realized += pnl;
    p.cost -= basis;
    p.qty -= q;
    p.sold += q;
    p.out_value += price * q;
    p.exit = f.purpose;
    if(p.qty == 0) {
      TripRow t = row(p, f.time);
      out.trips.push_back(t);
      if(p.pnl > 0) out.wins++;
      if(p.pnl < 0) out.losses++;
    }
  }
  out.realized = dollars(realized);
  for(const std::string &k : order)
    if(open[k].qty > 0) out.trips.push_back(row(open[k], ""));
  if(out.fills.empty()) out.note = "no fills that day";
  if(out.unmatched) out.note += (out.note.empty() ? "" : "; ") + std::to_string(out.unmatched) + " sale(s) of shares the journal does not hold";
  return out;
}

// ---------------- journal ----------------

static std::string journal_text(const J &r) {
  std::string t = js(r, "type");
  if(t == "order")
    return js(r, "side") + " " + js(r, "qty") + " " + js(r, "otype") + (jll(r, "limit") ? " limit " + num(pxd(r, "limit"), 4) : "") +
           (jll(r, "stop") ? " stop " + num(pxd(r, "stop"), 4) : "") + " (" + js(r, "purpose") + ")";
  if(t == "fill") {
    double p = r.contains("leg") ? jd(r, "price") : pxd(r, "price");
    return js(r, "side") + " " + js(r, "qty") + " at " + num(p, 4) + " (" + (r.contains("leg") ? js(r, "leg") : js(r, "purpose")) + ")";
  }
  if(t == "refused") return js(r, "purpose") + " refused: " + js(r, "reason");
  if(t == "cancel") return "order " + js(r, "id") + " cancelled" + (js(r, "why").empty() ? "" : ": " + js(r, "why"));
  if(t == "config") {
    std::vector<std::string> ch;
    if(r.contains("changes") && r["changes"].is_array())
      for(const J &x : r["changes"]) ch.push_back(js(x, "key") + " " + (x.contains("old") ? x["old"].dump() : "") + " -> " + (x.contains("new") ? x["new"].dump() : ""));
    return (r.contains("enabled") ? std::string(r.value("enabled", true) ? "enabled; " : "disabled; ") : "") + join(ch, ", ") +
           (js(r, "detail").empty() ? "" : " (" + js(r, "detail") + ")");
  }
  if(t == "snapshot")
    return "day end: cash " + money(pxd(r, "cash")) + ", realized " + money(pxd(r, "realized")) + ", " + js(r, "closed") + " round trips";
  J copy = r;
  copy.erase("time");
  copy.erase("type");
  copy.erase("symbol");
  return copy.dump();
}

std::vector<JournalRow> read_core_journal(const std::string &data, const std::string &core, const std::string &day) {
  std::vector<JournalRow> out;
  bool hold = day == "hold";   // a hold core: its book's journal (every day), and every config record
  std::string folder = hold ? (fs::path(data) / "cores" / core / "hold").string() : day_folder(data, core, day);
  for(const J &r : grown_jsonl(folder + "/journal.jsonl")) {
    std::string t = js(r, "type");
    out.push_back({js(r, "time"), t == "config" ? "config" : "journal", t, js(r, "symbol"), journal_text(r), r});
  }
  for(const J &r : grown_jsonl(folder + "/decisions.jsonl")) {
    std::string kind = js(r, "result").empty() ? js(r, "action") : js(r, "result");
    bool memory = js(r, "type") == "memory" || js(r, "kind") == "memory" || r.contains("memory");
    if(memory && kind.empty()) kind = "memory";
    std::string text = js(r, "why");
    if(!js(r, "reason").empty()) text += (text.empty() ? "" : "  |  ") + js(r, "reason");
    if(text.empty()) {
      J copy = r;
      for(const char *k : {"time", "symbol", "model", "result", "action", "why", "reason"}) copy.erase(k);
      text = copy.empty() ? "" : copy.dump();
    }
    out.push_back({js(r, "time"), memory ? "memory" : "decision", kind, js(r, "symbol"), text, r});
  }
  for(const J &r : grown_jsonl((fs::path(data) / "cores" / core / "var" / "config_journal.jsonl").string())) {
    std::string t = js(r, "time");
    if(!hold && t.rfind(day, 0) != 0) continue;
    out.push_back({t, "config", js(r, "action"), "", js(r, "action") + ": " + journal_text(r), r});
  }
  std::stable_sort(out.begin(), out.end(), [](const JournalRow &a, const JournalRow &b) { return a.time < b.time; });
  return out;
}

// ---------------- settings ----------------

std::vector<FormField> form_fields(const J &core_json) {
  std::vector<FormField> out;
  if(!core_json.is_object()) return out;
  auto leaf = [&](const std::string &key, const J &v) {
    FormField f;
    f.key = key;
    if(v.is_boolean()) {
      f.kind = FormField::Bool;
      f.value = v.get<bool>() ? "true" : "false";
    } else if(v.is_number()) {
      f.kind = FormField::Number;
      f.value = v.dump();
    } else if(v.is_string()) {
      f.kind = FormField::Text;
      f.value = v.get<std::string>();
    } else {
      return;   // null, arrays: raw editor only
    }
    out.push_back(f);
  };
  for(auto it = core_json.begin(); it != core_json.end(); ++it) {
    if(it.key() == "name") continue;
    if(it.value().is_object()) {
      for(auto in = it.value().begin(); in != it.value().end(); ++in)
        if(!in.value().is_object()) leaf(it.key() + "." + in.key(), in.value());
    } else {
      leaf(it.key(), it.value());
    }
  }
  return out;
}

bool apply_form(const J &base, const std::vector<FormField> &fields, J &out, std::vector<std::string> &errors) {
  out = base;
  size_t before = errors.size();
  for(const FormField &f : fields) {
    J v;
    if(f.kind == FormField::Bool) {
      if(f.value != "true" && f.value != "false") {
        errors.push_back(f.key + ": not true or false");
        continue;
      }
      v = f.value == "true";
    } else if(f.kind == FormField::Number) {
      std::string s = f.value;
      while(!s.empty() && std::isspace(static_cast<unsigned char>(s.back()))) s.pop_back();
      while(!s.empty() && std::isspace(static_cast<unsigned char>(s.front()))) s.erase(0, 1);
      char *e = nullptr;
      if(s.empty()) {
        errors.push_back(f.key + ": empty (a number)");
        continue;
      }
      bool integer = s.find_first_of(".eE") == std::string::npos;
      if(integer) {
        long long n = std::strtoll(s.c_str(), &e, 10);
        v = n;
      } else {
        double d = std::strtod(s.c_str(), &e);
        v = d;
      }
      if(!e || *e) {
        errors.push_back(f.key + ": \"" + f.value + "\" is not a number");
        continue;
      }
    } else {
      v = f.value;
    }
    size_t dot = f.key.find('.');
    if(dot == std::string::npos) out[f.key] = v;
    else out[f.key.substr(0, dot)][f.key.substr(dot + 1)] = v;
  }
  return errors.size() == before;
}

CheckResult check_core_text(const std::string &core, const std::string &text) {
  // the same steps as CoreHost::begin_cycle (cpp/src/cores/core_host.cpp)
  CheckResult r;
  J j = J::parse(text, nullptr, false);
  if(j.is_discarded()) {
    r.errors = {"core.json is not valid JSON"};
    return r;
  }
  if(!load_core_config(j, r.cfg, r.errors)) return r;
  if(r.cfg.name != core) {
    r.errors = {"name \"" + r.cfg.name + "\" is not the folder name \"" + core + "\""};
    return r;
  }
  r.ok = true;
  return r;
}

SaveResult save_core_text(const std::string &data, const std::string &core, const std::string &text,
                          const std::string &opened_text) {
  SaveResult s;
  s.path = core_file(data, core);
  if(!fs::is_directory(fs::path(data) / "cores" / core)) {
    s.errors = {"no core folder " + core};
    return s;
  }
  CheckResult c = check_core_text(core, text);
  if(!c.ok) {
    s.errors = c.errors;
    return s;
  }
  std::string disk;
  read_text(s.path, disk);
  if(disk != opened_text) {
    s.errors = {"core.json changed on disk since it was opened: reload it, then edit again"};
    return s;
  }
  std::string body = text;
  if(body.empty() || body.back() != '\n') body += "\n";
  std::string why;
  if(!atomic_write(s.path, body, &why)) {
    s.errors = {why};
    return s;
  }
  // read back through the loader: what the manager will read next cycle
  std::string again;
  CheckResult back = read_text(s.path, again) ? check_core_text(core, again) : CheckResult();
  if(!back.ok) {
    s.errors = back.errors.empty() ? std::vector<std::string>{"cannot read back " + s.path} : back.errors;
    return s;
  }
  s.ok = true;
  return s;
}

SaveResult set_core_enabled(const std::string &data, const std::string &core, bool enabled) {
  std::string text;
  if(!read_text(core_file(data, core), text)) {
    SaveResult s;
    s.errors = {"no core.json for " + core};
    return s;
  }
  J j = J::parse(text, nullptr, false);
  if(!j.is_object()) {
    SaveResult s;
    s.errors = {"core.json is not valid JSON: fix it in the raw editor first"};
    return s;
  }
  j["enabled"] = enabled;
  return save_core_text(data, core, j.dump(2), text);
}

// ---------------- SIP ----------------

std::vector<PlanSeen> read_plan_rows(const std::string &data, const std::string &core, const std::string &day) {
  std::vector<PlanSeen> out;
  std::string folder = day_folder(data, core, day);
  for(const J &r : grown_jsonl(folder + "/inputs.jsonl")) {
    if(js(r, "type") != "minute" || !r.contains("rows") || !r["rows"].is_array()) continue;
    for(const J &x : r["rows"]) {
      PlanSeen p;
      p.time = hhmmss(cal::et_iso(jll(x, "time")));
      p.ticker = js(x, "ticker");
      p.buy = pxd(x, "buy");
      p.add = pxd(x, "add");
      p.stop = pxd(x, "stop");
      p.t1 = pxd(x, "t1");
      p.t2 = pxd(x, "t2");
      p.rr = x.contains("rr") && x["rr"].is_number() ? x["rr"].get<double>() : NAN;
      p.score = x.contains("score") && x["score"].is_number() ? x["score"].get<double>() : NAN;
      p.direction = js(x, "direction");
      p.entry_style = js(x, "entry_style");
      out.push_back(p);
    }
  }
  std::map<std::string, std::pair<std::string, std::string>> last;   // ticker -> (result, why)
  for(const J &r : grown_jsonl(folder + "/decisions.jsonl")) {
    std::string s = js(r, "symbol");
    if(s.empty()) continue;
    std::string res = js(r, "result").empty() ? js(r, "action") : js(r, "result");
    last[s] = {res, js(r, "why")};
  }
  std::set<std::string> entered;
  for(const J &r : grown_jsonl(folder + "/journal.jsonl"))
    if(js(r, "type") == "fill" && (js(r, "side") == "BUY" || js(r, "side") == "SHORT") && js(r, "purpose") == "entry") entered.insert(js(r, "symbol"));
  std::map<std::string, double> pnl;
  for(const TripRow &t : read_day_trades(folder).trips)
    if(!t.open) pnl[t.symbol] += t.pnl;
  for(PlanSeen &p : out) {
    auto it = last.find(p.ticker);
    if(it != last.end()) {
      p.outcome = it->second.first;
      p.why = it->second.second;
    }
    p.entered = entered.count(p.ticker) > 0;
    p.pnl = pnl.count(p.ticker) ? pnl[p.ticker] : 0;
    if(p.outcome.empty()) p.outcome = p.entered ? "entered" : "seen";
  }
  return out;
}

std::map<std::string, LastPrice> last_prices(const std::string &data, const std::string &core, const std::string &day,
                                             const std::vector<std::string> &symbols, size_t tail_bytes) {
  return osa::last_bar_prices(day_folder(data, core, day), symbols, tail_bytes);
}

double last_price(const std::string &data, const std::string &core, const std::string &day, const std::string &symbol) {
  std::map<std::string, LastPrice> m = last_prices(data, core, day, {symbol});
  return m.empty() ? 0 : m.begin()->second.price;
}

int CsvTable::col(const std::string &name) const {
  for(size_t i = 0; i < header.size(); i++)
    if(header[i] == name) return static_cast<int>(i);
  return -1;
}
std::string CsvTable::get(size_t row, const std::string &name) const {
  int c = col(name);
  if(c < 0 || row >= rows.size() || static_cast<size_t>(c) >= rows[row].size()) return "";
  return rows[row][static_cast<size_t>(c)];
}

CsvTable read_csv_table(const std::string &path) {
  CsvTable t;
  t.path = path;
  std::string text;
  if(!read_text(path, text)) {
    t.note = "no file " + fs::path(path).filename().string();
    return t;
  }
  t.mtime = mtime_of(path);
  auto rows = csv_rows(text);
  if(rows.empty()) {
    t.note = "empty file";
    return t;
  }
  t.header = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  if(t.rows.empty()) t.note = "no rows";
  return t;
}

bool hidden_plan_column(const std::string &name) {
  std::string l;
  for(char ch : name) l += static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  return l == "entry_style" || l == "add_price" || l.rfind("add_zone", 0) == 0 || l.rfind("scale", 0) == 0;
}

std::string shown_plan_value(const std::string &column, const std::string &value) {
  if(hidden_plan_column(column)) return "";
  std::string l;
  for(char ch : value) l += static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  if(l.find("add zone") != std::string::npos || l.find("scale in") != std::string::npos || l.find("scale-in") != std::string::npos ||
     l.find("scaling in") != std::string::npos)
    return "";
  return value;
}

std::string sip_reports_dir(const std::string &osa_data, const std::string &osa_core) {
  fs::path root = osa_core.empty() ? fs::path(osa_data) : fs::path(osa_data) / "cores" / osa_core;
  return (root / "screeners" / "sip" / "reports").string();
}
std::string sip_validation_dir(const std::string &osa_data, const std::string &osa_core) {
  fs::path root = osa_core.empty() ? fs::path(osa_data) : fs::path(osa_data) / "cores" / osa_core;
  return (root / "screeners" / "sip" / "validation").string();
}

std::vector<std::string> validation_days(const std::string &dir) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();   // sip_validation_YYYY-MM-DD.csv
    cal::Date d;
    if(n.size() == 29 && n.rfind("sip_validation_", 0) == 0 && n.compare(25, 4, ".csv") == 0 && cal::parse_date(n.substr(15, 10), d))
      out.push_back(n.substr(15, 10));
  }
  std::sort(out.rbegin(), out.rend());
  return out;
}

// ---------------- files that grow ----------------

namespace {
struct Grown {
  std::vector<J> recs;
  ino_t inode = 0;
  size_t at = 0;       // the end of the last whole line read
  std::string tail;    // the bytes before `at`: the same file, not one written again in its place
  long used = 0;
};
// one per thread: the launcher looks at the programs on a thread of its own
thread_local std::map<std::string, Grown> g_grown;
thread_local long g_grown_clock = 0;
thread_local size_t g_grown_parsed = 0;
}  // namespace

size_t grown_jsonl_parsed() { return g_grown_parsed; }

const std::vector<J> &grown_jsonl(const std::string &path) {
  Grown &g = g_grown[path];
  g.used = ++g_grown_clock;
  if(g_grown.size() > 64) {
    auto old = g_grown.begin();
    for(auto it = g_grown.begin(); it != g_grown.end(); ++it)
      if(it->second.used < old->second.used) old = it;
    g_grown.erase(old);
  }
  std::string text;
  int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
  struct stat st {};
  if(fd < 0 || ::fstat(fd, &st) != 0) {
    if(fd >= 0) ::close(fd);
    g = Grown{{}, 0, 0, "", g.used};
    return g.recs;
  }
  ::flock(fd, LOCK_SH);   // as read_jsonl: writers append under an exclusive lock
  std::string before(g.tail.size(), '\0');
  bool same = g.inode == st.st_ino && static_cast<size_t>(st.st_size) >= g.at &&
              ::pread(fd, &before[0], before.size(), static_cast<off_t>(g.at - g.tail.size())) == static_cast<ssize_t>(before.size()) &&
              before == g.tail;
  if(!same) g = Grown{{}, st.st_ino, 0, "", g.used};
  char buf[65536];
  off_t from = static_cast<off_t>(g.at);
  for(ssize_t n; (n = ::pread(fd, buf, sizeof buf, from)) > 0; from += n) text.append(buf, static_cast<size_t>(n));
  ::flock(fd, LOCK_UN);
  ::close(fd);
  size_t pos = 0;
  for(size_t nl; (nl = text.find('\n', pos)) != std::string::npos; pos = nl + 1) {   // a last line with no newline waits
    if(nl == pos) continue;
    J j = J::parse(text.begin() + static_cast<long>(pos), text.begin() + static_cast<long>(nl), nullptr, false);
    if(!j.is_discarded()) g.recs.push_back(std::move(j));
  }
  if(pos) {
    g.tail = (g.tail + text.substr(0, pos));
    if(g.tail.size() > 64) g.tail.erase(0, g.tail.size() - 64);
    g.at += pos;
    g_grown_parsed += pos;
  }
  return g.recs;
}

// ---------------- manual orders ----------------

static bool good_symbol(const std::string &s) {
  if(s.empty() || s.size() > 12) return false;
  for(char ch : s)
    if(!(std::isupper(static_cast<unsigned char>(ch)) || std::isdigit(static_cast<unsigned char>(ch)) || ch == '.' || ch == '-')) return false;
  return true;
}

bool build_manual_request(const std::string &data, const ManualOrder &o, Ts now, unsigned rand16, J &out,
                          std::vector<std::string> &errors) {
  size_t before = errors.size();
  CoreConfig cfg;
  std::string why;
  if(o.core.empty() || !fs::exists(core_file(data, o.core))) errors.push_back("unknown core \"" + o.core + "\"");
  else if(!load_core(data, o.core, cfg, &why)) errors.push_back("core " + o.core + ": its core.json is refused (" + why + ")");
  else if(cfg.run_mode != RunMode::Virtual) errors.push_back("core " + o.core + " is not virtual: manual orders are virtual only");
  static const std::set<std::string> actions = {"buy", "short", "sell", "flatten", "cancel", "levels", "pause", "resume", "block", "unblock", "size"};
  if(!actions.count(o.action)) errors.push_back("action must be buy, short, sell, flatten, cancel, levels, pause, resume, block, unblock or size");
  bool needs_symbol = o.action == "buy" || o.action == "short" || o.action == "sell" || o.action == "cancel" ||
                      o.action == "levels" || o.action == "block" || o.action == "unblock";
  if(needs_symbol && !good_symbol(o.symbol)) errors.push_back("a symbol (capital letters, digits, . or -) is needed");
  if((o.action == "flatten" || o.action == "size") && !o.symbol.empty() && !good_symbol(o.symbol)) errors.push_back("not a symbol: " + o.symbol);
  if(o.shares < 0 || o.dollars < 0 || o.limit < 0 || o.stop < 0 || o.target < 0) errors.push_back("sizes and prices cannot be negative");
  bool hold = errors.size() == before && is_hold_model(cfg.model);
  if(o.action == "buy" && hold) {
    // a hold core's manual buy ticket (HoldCore::manual_buy, docs/hold_plans.md "Manual buy tickets"): whole shares
    // at a limit, a DAY limit each day for `days` trading days; an optional stop under the limit and optional
    // targets over it (neither = buy and hold)
    std::string no = hold_buy_refusal(data, o.core);
    if(!no.empty()) errors.push_back(no);
    if(o.dollars > 0) errors.push_back("a hold core's manual buy is sized in shares");
    if(o.shares < 1) errors.push_back("a hold core's manual buy needs whole shares >= 1");
    if(o.limit <= 0) errors.push_back("a hold core's manual buy needs a limit (a DAY limit order each day)");
    else {
      if(o.stop > 0 && o.stop >= o.limit) errors.push_back("the stop must be under the limit");
      bool under = o.target > 0 && o.target <= o.limit;
      for(double t : o.targets) under = under || t <= o.limit;
      if(under) errors.push_back("targets must be over the limit");
    }
    for(double t : o.targets)
      if(!(t > 0)) errors.push_back("targets: must be a list of prices");
    if(o.days != 0 && (o.days < 1 || o.days > 60)) errors.push_back("days: must be a whole number from 1 to 60");
  } else if(o.action == "short" && hold) {
    errors.push_back("a hold core sells nothing short");
  } else if(o.action == "buy" || o.action == "short") {
    // a short sale mirrors a buy: its stop is over the price and its target under it (the old OSA manual.h, SHORT)
    const bool is_short = o.action == "short";
    if(is_short && errors.size() == before && !cfg.trade.allow_short)
      errors.push_back("core " + o.core + " sells nothing short (trade.allow_short is off in its core.json)");
    if(!o.targets.empty() || o.days != 0) errors.push_back("targets and days are for a hold core's ticket");
    if((o.shares > 0) == (o.dollars > 0)) errors.push_back("a " + o.action + " needs a size: shares or dollars (one of them)");
    if(o.stop <= 0) errors.push_back("a " + o.action + " needs a stop");
    double ref = o.limit > 0 ? o.limit : o.last;
    if(ref <= 0) errors.push_back("a marketable " + o.action + " needs a last price: give a limit");
    const std::string at = o.limit > 0 ? "limit" : "last price";
    if(ref > 0 && o.stop > 0 && (is_short ? o.stop <= ref : o.stop >= ref))
      errors.push_back("the stop must be " + std::string(is_short ? "over" : "under") + " the " + at);
    if(ref > 0 && o.target > 0 && (is_short ? o.target >= ref : o.target <= ref))
      errors.push_back("the target must be " + std::string(is_short ? "under" : "over") + " the " + at);
  }
  // A485: new levels of a held position, and the owner's controls. The core checks a level against its own position
  if(o.action == "levels" && o.stop <= 0 && o.target <= 0 && o.targets.empty()) errors.push_back("give a new stop, a new target or both");
  if(o.action == "levels" && o.targets.size() + (o.target > 0 ? 1 : 0) > 1) errors.push_back("one new target: it replaces those not sold yet");
  if(o.action == "pause" || o.action == "resume") {
    if(!o.symbol.empty()) errors.push_back("a " + o.action + " is for the whole core: block holds one stock");
    if(o.session != "" && o.session != "all" && o.session != "pre" && o.session != "regular" && o.session != "post")
      errors.push_back("session must be all, pre, regular or post");
    else if(hold && o.session != "" && o.session != "all") errors.push_back("a TAM or FAM core has no sessions: " + o.action + " it whole (all)");
  }
  if(o.action == "size" && !(o.percent > 0 && o.percent <= 100)) errors.push_back("the size is a percent of the usual one: over 0 and at most 100 (100 = full again)");
  if(o.action == "sell" && o.dollars > 0) errors.push_back("a sell is sized in shares (empty = every share held)");
  // a hold core (TAM / FAM): the manager sells whole positions at the next open and buys only its plans
  // (HoldCore::manual), so the ticket says so before anything is written
  if(hold && o.action == "sell" && o.shares > 0)
    errors.push_back("a hold core sells the whole position at the next open: leave the size empty");
  // A450: a day core takes orders at its minutes only (04:00-20:00 ET); one written at another time would lie there and
  // be refused as stale the next morning, so it is refused here, where the person still sees it
  cal::EtTime et = cal::to_et(now);
  if(errors.size() == before && !hold && (!cal::is_trading_day(et.date) || et.minute < 240 - 25 || et.minute >= 1199))
    errors.push_back("core " + o.core + " takes orders from 04:00 to 20:00 ET on a trading day: now it would only be refused as stale later");
  if(errors.size() != before) return false;
  char id[40];
  std::snprintf(id, sizeof id, "%04d%02d%02dT%02d%02d%02d-%04x", et.date.y, et.date.m, et.date.d, et.minute / 60, et.minute % 60,
                et.second, rand16 & 0xffff);
  out = J{{"schema", "manual_order/1"}, {"id", id}, {"core", o.core}, {"created", cal::et_iso(now)}, {"action", o.action},
          {"symbol", o.symbol}};
  if(o.action == "buy" || o.action == "short" || o.action == "sell") {
    if(o.shares > 0) out["shares"] = o.shares;
    else if(o.dollars > 0) out["dollars"] = o.dollars;
    out["limit"] = o.limit > 0 ? J(o.limit) : J(nullptr);
  }
  if(o.action == "buy" && hold) {
    out["stop"] = o.stop > 0 ? J(o.stop) : J(nullptr);
    std::vector<double> tg = o.targets;
    if(o.target > 0) tg.push_back(o.target);
    std::sort(tg.begin(), tg.end());
    out["targets"] = tg;
    out["days"] = o.days > 0 ? o.days : 5;
  } else if(o.action == "buy" || o.action == "short") {
    out["stop"] = o.stop;
    out["target"] = o.target > 0 ? J(o.target) : J(nullptr);
  }
  if(o.action == "levels") {
    const double t = o.target > 0 ? o.target : o.targets.empty() ? 0 : o.targets.front();
    out["stop"] = o.stop > 0 ? J(o.stop) : J(nullptr);
    out["target"] = t > 0 ? J(t) : J(nullptr);
  }
  if(o.action == "pause" || o.action == "resume") out["session"] = o.session.empty() ? "all" : o.session;
  if(o.action == "size") out["part"] = o.percent / 100.0;
  out["note"] = o.note;
  return true;
}

bool write_manual_request(const std::string &data, const J &request, std::string &path, std::string *why) {
  std::string core = js(request, "core"), id = js(request, "id");
  if(core.empty() || id.empty() || id.find('/') != std::string::npos || core.find('/') != std::string::npos) {
    if(why) *why = "a request needs its core and id";
    return false;
  }
  path = (fs::path(data) / "cores" / core / "manual" / "requests" / (id + ".json")).string();
  if(fs::exists(path)) {
    if(why) *why = "a request " + id + " is already there";
    return false;
  }
  return atomic_write(path, request.dump(2) + "\n", why);
}

static ManualRow manual_row(const J &r, bool done) {
  ManualRow m;
  m.id = js(r, "id");
  m.created = js(r, "created");
  m.action = js(r, "action");
  m.symbol = js(r, "symbol");
  m.size = r.contains("shares") ? js(r, "shares") + " sh" : r.contains("dollars") ? "$" + js(r, "dollars") : "";
  m.limit = r.contains("limit") ? (r["limit"].is_null() ? "marketable" : js(r, "limit")) : "";
  if(r.contains("part") && r["part"].is_number()) m.size = num(r["part"].get<double>() * 100, 0) + "%";
  if(r.contains("session") && r["session"].is_string()) m.size = js(r, "session");
  m.stop = js(r, "stop");
  m.target = r.contains("target") && !r["target"].is_null() ? js(r, "target") : "";
  if(r.contains("targets") && r["targets"].is_array() && !r["targets"].empty()) {
    std::vector<std::string> t;
    for(const J &x : r["targets"]) t.push_back(x.dump());
    m.target = join(t, " ");
  }
  if(r.contains("days") && r["days"].is_number()) m.target += (m.target.empty() ? "" : ", ") + js(r, "days") + " days";
  m.note = js(r, "note");
  m.done = done;
  if(done && r.contains("result") && r["result"].is_object()) {
    m.status = js(r["result"], "status");
    m.reason = js(r["result"], "reason");
    m.at = js(r["result"], "at");
  } else {
    m.status = done ? "done (no result)" : "pending";
  }
  return m;
}

std::vector<ManualRow> read_manual(const std::string &data, const std::string &core) {
  std::vector<ManualRow> pending, done;
  for(int pass = 0; pass < 2; pass++) {
    fs::path dir = fs::path(data) / "cores" / core / "manual" / (pass == 0 ? "requests" : "done");
    std::error_code ec;
    for(const auto &e : fs::directory_iterator(dir, ec)) {
      if(e.path().extension() != ".json") continue;   // the temp files of a write in progress are not requests
      J j;
      if(!read_json(e.path().string(), j) || !j.is_object()) continue;
      (pass == 0 ? pending : done).push_back(manual_row(j, pass == 1));
    }
  }
  auto newest = [](const ManualRow &a, const ManualRow &b) { return a.id > b.id; };
  std::sort(pending.begin(), pending.end(), newest);
  std::sort(done.begin(), done.end(), newest);
  pending.insert(pending.end(), done.begin(), done.end());
  return pending;
}

std::vector<std::string> read_controls(const std::string &data, const std::string &core, Ts now) {
  std::vector<std::string> v;
  const OwnerControls c = read_owner_controls((fs::path(data) / "cores" / core).string(), cal::iso(cal::to_et(now).date));
  for(const std::string &s : c.paused) v.push_back(s == "all" ? "paused: no new entries" : "paused in the " + s + " session");
  for(const std::string &s : c.blocked) v.push_back("blocked: " + s);
  for(const auto &kv : c.size) v.push_back("size " + num(kv.second * 100, 0) + "%: " + (kv.first.empty() ? "every stock" : kv.first));
  return v;
}

// ---------------- the scorecard on a card ----------------

ScoreView read_core_score(const std::string &data, const std::string &core, const std::string &day) {
  ScoreView v;
  v.production = production_core(data) == core;
  CoreConfig cfg;
  bool loaded = load_core(data, core, cfg);
  std::vector<osa::DayResult> days = osa::read_core_days(data, core, day);
  osa::GateStatus g;
  if(osa::read_gate(data, core, g)) {
    v.gate_status = g.status;
    v.gate_day = g.day;
    v.gate_reason = g.reasons.empty() ? "" : g.reasons.front();
  }
  if(days.empty()) return v;
  v.have = true;
  osa::Scorecard sc = osa::score_days(core, days, day, loaded ? cfg.trade.max_daily_loss : NAN);
  if(sc.have_today) {
    v.day_net = sc.today.net;
    v.day_color = sc.today.color();
    v.day_finished = sc.today.finished;
  }
  v.week = osa::week_of(day);
  for(const osa::WeekResult &w : sc.weeks)
    if(w.week == v.week) {
      v.week_net = w.net;
      v.week_color = w.color();
      v.week_complete = w.complete;
    }
  v.win_pct = sc.win_pct;
  v.r10_win_pct = sc.r10.win_pct;
  v.traded = sc.traded;
  v.green = sc.green;
  v.red_streak = sc.red_streak;
  v.longest_red_streak = sc.longest_red_streak;
  v.red_weeks_in_row = sc.red_weeks_in_row;
  return v;
}

std::vector<std::string> ScoreView::lines() const {
  std::vector<std::string> l;
  if(!have) {
    l.push_back("score: no day to score yet");
  } else {
    l.push_back("day " + (day_color.empty() ? std::string("-") : osa::fmt_dollars(day_net) + " " + day_color +
                                                              (day_finished ? "" : " (so far)")) +
                "; win " + osa::fmt_pct(win_pct) + " " + std::to_string(green) + "/" + std::to_string(traded) + "; 10d " +
                osa::fmt_pct(r10_win_pct));
    l.push_back("week of " + week + ": " + (week_color.empty() ? std::string("-") : osa::fmt_dollars(week_net) + " " + week_color) +
                (week_complete ? "" : " (open)"));
    l.push_back("red streak " + std::to_string(red_streak) + " days (max " + std::to_string(longest_red_streak) + "), " +
                std::to_string(red_weeks_in_row) + " weeks");
  }
  std::string gl = gate_status.empty() ? "not scored yet" : gate_status == "fail" ? "FAIL" : gate_status;
  if(!gate_day.empty()) gl += " (" + gate_day + ")";
  if(gate_status == "fail" && !gate_reason.empty()) gl += ": " + gate_reason;
  l.push_back(std::string(production ? "PROD " : "") + "gate: " + gl);
  return l;
}

}  // namespace osagui
