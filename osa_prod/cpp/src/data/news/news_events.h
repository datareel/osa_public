// SPDX-License-Identifier: GPL-3.0-or-later
// news_events.h: the two kinds of bus event that are not made from a news item (A475; the old OSA
// python/osa_events/osa_event.py, the same files and line format):
//   macro_due    the macro calendar's releases (CPI, PPI, jobs, Fed) at their time, each once: kind "macro"
//   send_event   what the owner types: kind manual (or any word), with or without symbols, to every core
// The bus only delivers. An event is information for the cores that wake on it, never a rule or a refusal.
#ifndef OSA_NEWS_EVENTS_H
#define OSA_NEWS_EVENTS_H

#include <string>
#include <vector>

#include "macro_calendar.h"
#include "types.h"

namespace osa::news {

struct BusEvent {
  std::string kind = "manual";
  std::vector<std::string> symbols;
  std::string rating, title, source = "owner", by = "owner";
};
// one line on <root>/news/bus/events.jsonl, then the wake file; the event's id, "" when it could not be written
std::string send_event(const std::string &root, const BusEvent &e, Ts now, std::string *why = nullptr);

// Sends every event of `all` whose time passed less than window_min ago and that was not sent yet (state
// <root>/news/bus/macro_sent.json, 60 days kept, saved after each event). Returns the titles sent
std::vector<std::string> macro_due(const std::string &root, const std::vector<MacroEvent> &all, Ts now, int window_min = 10);

// `osa_services news event --text "..." [--symbols A,B] [--kind K] [--rating R] [--no-pick] | event list [--day D]`
int event_main(int argc, char **argv);

}  // namespace osa::news

#endif
