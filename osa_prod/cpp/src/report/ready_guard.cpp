// SPDX-License-Identifier: GPL-3.0-or-later
#include "ready_guard.h"

#include "calendar.h"

#include <algorithm>
#include <filesystem>
#include <regex>
#include <set>

namespace fs = std::filesystem;

namespace osa {

std::vector<J> read_ready_runs(const std::string &prod_data, const std::string &day) {
  std::vector<std::pair<std::string, J>> v;
  std::error_code ec;
  fs::path dir = fs::path(prod_data) / "var" / "ready";
  static const std::regex name("^(\\d{4}-\\d{2}-\\d{2})_(\\d{4})\\.json$");
  for(fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
    std::smatch m;
    std::string f = it->path().filename().string();
    if(!std::regex_match(f, m, name) || m[1].str() != day) continue;
    J j;
    if(!read_json(it->path().string(), j) || !j.is_object() || j.value("schema", "") != "ready/1") continue;
    v.emplace_back(m[2].str(), j);
  }
  std::sort(v.begin(), v.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
  std::vector<J> out;
  for(auto &x : v) out.push_back(std::move(x.second));
  return out;
}

J read_ready_latest(const std::string &prod_data) {
  J j;
  if(read_json((fs::path(prod_data) / "var" / "ready" / "latest.json").string(), j) && j.is_object() &&
     j.value("schema", "") == "ready/1")
    return j;
  return J(nullptr);
}

std::vector<J> read_ready_releases(const std::string &prod_data, const std::string &day) {
  std::vector<J> out;
  for(J &j : read_jsonl((fs::path(prod_data) / "var" / "ready" / (day + "_release.jsonl")).string()))
    if(j.is_object() && j.value("schema", "") == "ready_release/1" && j.value("day", "") == day && j.contains("ts") &&
       j["ts"].is_number())
      out.push_back(std::move(j));
  std::stable_sort(out.begin(), out.end(), [](const J &x, const J &y) { return x["ts"].get<Ts>() < y["ts"].get<Ts>(); });
  return out;
}

// The run's blocking FAIL checks not in `waived` (by id), as "name, name"; empty: the run does not block
static std::string blocking_fails(const J &r, const std::set<std::string> &waived = {}) {
  std::string fails;
  for(const J &c : r.value("checks", J::array()))
    if(c.value("blocks", false) && !waived.count(c.value("id", "")))
      fails += (fails.empty() ? "" : ", ") + c.value("name", "");
  return fails;
}

static bool run_blocks(const J &r, const std::set<std::string> &waived) {
  if(!r.value("blocks_prod", false)) return false;
  bool named = false;   // a blocks_prod run that names no blocking check still blocks (nothing to waive)
  for(const J &c : r.value("checks", J::array()))
    if(c.value("blocks", false)) named = true;
  return !named || !blocking_fails(r, waived).empty();
}

ReadyBlock ready_block(const std::vector<J> &runs, const std::vector<J> &releases) {
  ReadyBlock b;
  // the runs and the releases by time (a release at the same second as a run comes after it)
  struct Ev {
    Ts t;
    int order;
    const J *j;
  };
  std::vector<Ev> ev;
  for(const J &r : runs) ev.push_back({r.value("ts", static_cast<Ts>(0)), 0, &r});
  for(const J &x : releases) ev.push_back({x.value("ts", static_cast<Ts>(0)), 1, &x});
  std::stable_sort(ev.begin(), ev.end(), [](const Ev &x, const Ev &y) { return x.t != y.t ? x.t < y.t : x.order < y.order; });
  bool open = false;
  std::set<std::string> waived;
  for(const Ev &e : ev) {
    if(e.order == 0) {
      if(open || !run_blocks(*e.j, waived)) continue;
      ReadySpan s;
      s.from = e.t;
      s.run = e.j->value("run", "");
      s.why = "readiness check " + s.run + " failed (" + blocking_fails(*e.j, waived) + "): no new entries until the checks pass "
              "and the hold is released (osa ready release); exits still run";
      b.spans.push_back(s);
      open = true;
    } else {
      for(const J &w : e.j->value("waive", J::array()))
        if(w.is_string() && waived.insert(w.get<std::string>()).second) b.waived.push_back(w.get<std::string>());
      if(open) {
        b.spans.back().until = e.t;
        b.spans.back().released_by = e.j->value("reason", "");
        open = false;
      }
    }
  }
  if(!b.spans.empty()) {
    b.block = true;
    b.held = open;
    b.from = b.spans.front().from;
    b.run = b.spans.front().run;
    b.why = b.spans.front().why;
  }
  return b;
}

bool release_ready_hold(const std::string &prod_data, const std::string &day, Ts now, const std::string &reason,
                        const std::vector<std::string> &waive, std::string &out) {
  if(reason.find_first_not_of(" \t") == std::string::npos) {
    out = "a reason is required (--why TEXT)";
    return false;
  }
  // A284: nothing is held; the release only records the owner's note (its waivers as given) and succeeds
  std::vector<J> runs = read_ready_runs(prod_data, day);
  ReadyBlock b = ready_block(runs, read_ready_releases(prod_data, day));
  std::string released = b.held ? b.spans.back().run : "";
  const J last = runs.empty() ? J::object() : runs.back();
  J rec{{"schema", "ready_release/1"}, {"day", day}, {"ts", now}, {"time", cal::et_iso(now)}, {"released_run", released},
        {"passing_run", last.value("run", "")}, {"passing_verdict", last.value("verdict", "")}, {"reason", reason}, {"waive", waive}};
  std::error_code ec;
  fs::create_directories(fs::path(prod_data) / "var" / "ready", ec);
  std::string why;
  if(!append_jsonl((fs::path(prod_data) / "var" / "ready" / (day + "_release.jsonl")).string(), rec, &why)) {
    out = "not written: " + why;
    return false;
  }
  out = std::string("acknowledged: readiness never holds entries (every core keeps trading)") +
        (released.empty() ? "" : "; the old hold from the " + released + " run is closed at " + cal::et_iso(now)) +
        (waive.empty() ? std::string() : "; noted for the day: " + [&] {
          std::string t;
          for(const std::string &x : waive) t += (t.empty() ? "" : ", ") + x;
          return t;
        }()) + "; reason: " + reason;
  return true;
}

std::vector<EntryGuard> ready_guards_for(bool production, const ReadyBlock &b, bool virtual_mode) {
  std::vector<EntryGuard> out;
  for(const ReadySpan &s : b.spans) {
    EntryGuard g;
    g.kind = "ready_guard";
    g.enforce = false;   // A284: readiness never blocks (owner 12/23)
    (void)production;
    (void)virtual_mode;
    g.why = s.why + " (readiness alerts only: the core keeps trading: shadow)";
    g.from = s.from;
    g.until = s.until;
    out.push_back(g);
  }
  return out;
}

std::string ready_line(const J &r) {
  if(!r.is_object()) return "no readiness run";
  const J c = r.value("counts", J::object());
  std::string s = r.value("day", "") + " " + r.value("run", "").substr(0, 2) + ":" + r.value("run", "").substr(std::min<size_t>(2, r.value("run", "").size())) +
                  " " + r.value("verdict", "?") + " (" + std::to_string(c.value("pass", 0)) + " pass, " +
                  std::to_string(c.value("warn", 0)) + " warn, " + std::to_string(c.value("fail", 0)) + " fail, " +
                  std::to_string(c.value("skip", 0)) + " skip)";
  std::string fails;
  for(const J &x : r.value("checks", J::array()))
    if(x.value("status", "") == "FAIL") fails += (fails.empty() ? "" : ", ") + x.value("name", "");
  if(!fails.empty()) s += ": " + fails;
  return s;
}

}  // namespace osa
