// SPDX-License-Identifier: GPL-3.0-or-later
// osa status (A420): the numbers are the windows' own (gui_model.h), so the command and the cockpit can't disagree.
#include <cmath>
#include <cstdio>
#include <ostream>

#include "core_admin.h"
#include "calendar.h"
#include "gui_model.h"

namespace osa::admin {
using namespace osagui;

namespace {
std::string pad(const std::string &s, size_t w) { return s.size() >= w ? s : s + std::string(w - s.size(), ' '); }
std::string left(const std::string &s, size_t w) { return s.size() >= w ? s : std::string(w - s.size(), ' ') + s; }
}  // namespace

int status(const StatusOptions &o, std::ostream &out) {
  ManagerView m = read_manager(o.data, o.now);
  std::vector<std::string> problems;
  bool warn = false;
  std::string line = manager_line(m, warn);
  if(warn) problems.push_back(line);
  HaltView h = read_halt(o.data);
  if(h.on) problems.push_back(h.line);
  ReadyView r = read_ready(o.data, o.now);
  if(r.blocks_prod || r.verdict == "FAIL") problems.push_back(r.line);
  for(const std::string &f : m.flags) problems.push_back(f);
  for(const std::string &f : data_service_flags(o.data)) problems.push_back(f);
  if(!m.jobs_error.empty()) problems.push_back("jobs.json: " + m.jobs_error);

  std::vector<std::string> names = list_cores(o.data);
  if(!o.core.empty()) {
    bool found = false;
    for(const std::string &n : names) found |= n == o.core;
    if(!found) {
      out << "no core " << o.core << " (cores: " << join(names, ", ") << ")\n";
      return 2;
    }
    names = {o.core};
  }
  const std::string prod = production_core(o.data);
  std::vector<CoreCard> cards;
  for(const std::string &n : names) {
    cards.push_back(read_core_card(o.data, n, "", m));
    if(cards.back().config_bad) problems.push_back("core " + n + ": " + cards.back().config_status);
  }

  out << "OSA status " << cal::et_iso(o.now) << " ET\n" << line << "\n";
  if(!r.line.empty()) out << r.line << "\n";
  if(problems.empty()) out << "PASS: no problem found\n";
  for(const std::string &p : problems) out << "PROBLEM: " << p << "\n";

  out << "\n" << pad("core", 16) << pad("state", 10) << pad("day", 12) << left("equity", 13) << left("realized", 12) << left("open P&L", 12)
      << left("pos", 5) << left("wait", 6) << left("trips", 7) << left("W/L", 8) << "\n";
  double equity = 0, realized = 0, open = 0;
  for(const CoreCard &c : cards) {
    int held = 0, waiting = 0;
    for(const PositionRow &p : c.positions) (p.state == "waiting" ? waiting : held)++;
    std::string state = c.config_bad ? "REFUSED" : !c.enabled ? "off" : c.finished ? "done" : "on";
    out << pad(c.name + (c.name == prod ? " *" : ""), 16) << pad(state, 10) << pad(c.hold ? "hold" : c.day.empty() ? "-" : c.day, 12)
        << left(money(c.equity), 13) << left(money(c.realized), 12) << left(money(c.unrealized), 12) << left(std::to_string(held), 5)
        << left(std::to_string(waiting + static_cast<int>(c.working.size())), 6) << left(std::to_string(c.round_trips), 7)
        << left(std::to_string(c.wins) + "/" + std::to_string(c.losses), 8) << "\n";
    if(!c.has_day) continue;
    equity += c.equity;
    realized += c.realized;
    open += c.unrealized;
  }
  if(cards.size() > 1)
    out << pad("all", 38) << left(money(equity), 13) << left(money(realized), 12) << left(money(open), 12) << "\n";
  if(!prod.empty() && o.core.empty()) out << "* the production core. Realized: the day shown (hold cores: since the start).\n";

  if(!o.brief)
    for(const CoreCard &c : cards) {
      if(c.positions.empty() && c.working.empty() && c.note.empty() && c.flags.empty() && o.core.empty()) continue;
      out << "\n" << c.name << " (" << c.model << ", " << c.run_mode << ")" << (c.note.empty() ? "" : ": " + c.note) << "\n";
      for(const std::string &f : c.flags) out << "  ! " << f << "\n";
      for(const PositionRow &p : c.positions) {
        out << "  " << pad(p.symbol, 7) << pad(p.is_short ? "short" : p.state, 8) << left(std::to_string(p.shares), 8);
        if(p.shares) out << " at " << num(p.avg, 2);
        if(p.last > 0) out << ", last " << num(p.last, 2) << (p.last_at.empty() ? "" : " (" + p.last_at + ")");
        if(!std::isnan(p.open_pnl)) out << ", open " << money(p.open_pnl);
        if(p.stop > 0) out << ", stop " << num(p.stop, 2);
        out << "\n";
      }
      for(const OrderRow &w : c.working)
        out << "  " << pad(w.symbol, 7) << pad("order", 8) << left(std::to_string(w.qty), 8) << " " << w.side << " " << w.type
            << (w.stop > 0 ? " " + num(w.stop, 2) : "") << (w.stop > 0 && w.limit > 0 ? " limit" : "") << (w.limit > 0 ? " " + num(w.limit, 2) : "")
            << " (" << w.purpose << ")\n";
      if(!c.hold && c.score.have)
        for(const std::string &l : c.score.lines()) out << "  " << l << "\n";
    }
  return problems.empty() ? 0 : 1;
}

}  // namespace osa::admin
