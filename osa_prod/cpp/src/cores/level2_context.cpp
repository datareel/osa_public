// SPDX-License-Identifier: GPL-3.0-or-later
// level2_context.cpp - the Level 2 section of an AI core's context (level2_context.h)
#include "level2_context.h"

#include <mutex>

#include "calendar.h"
#include "level2_book.h"

namespace osa::level2 {

namespace {
std::mutex mu;
std::string g_prod_data;
Ts g_now = 0;
int g_max_age = 120;
Level2File g_file;
}  // namespace

void publish(const std::string &prod_data, Ts now, int max_age_sec) {
  std::lock_guard<std::mutex> lk(mu);
  g_prod_data = prod_data;
  g_now = now;
  g_max_age = max_age_sec;
  if(now > 0 && !prod_data.empty()) g_file.set_path(level2_day_path(prod_data, cal::to_et(now).date));
}

J context_for(const std::vector<std::string> &symbols) {
  std::lock_guard<std::mutex> lk(mu);
  if(g_now <= 0 || g_prod_data.empty()) return J{{"missing", "level2 not published by the manager"}};
  if(symbols.empty()) return J{{"missing", "no symbols asked"}};
  J syms = J::object();
  int known = 0;
  for(const auto &s : symbols) {
    BookRead b = g_file.latest(s, g_now, g_max_age);
    if(b.known) known++;
    syms[s] = book_read_json(b);
  }
  J out = J{{"as_of", cal::et_iso(g_now).substr(0, 19)}, {"max_age_sec", g_max_age}, {"symbols", syms}};
  if(!known) out["note"] = "no fresh Level 2 book for these symbols";
  return out;
}

}  // namespace osa::level2
