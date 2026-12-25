// SPDX-License-Identifier: GPL-3.0-or-later
// macro_calendar.h: the one macro events calendar (CHANGELOG D35, docs/core_settings.md "Pause on major events").
// One simple file, etc/macro_calendar.json (the reviewed copy in the repo; $OSA_PROD_DATA/etc/macro_calendar.json, when
// present, is used instead), schema macro_calendar/1:
//
//   {"schema": "macro_calendar/1",
//    "events": [{"date": "2026-12-16", "time": "14:00", "name": "FOMC decision", "major": true}, ...]}
//
// date YYYY-MM-DD, time HH:MM US Eastern wall clock, name 1-80 characters, major true / false. Loaded strictly: an
// unknown key (top level or in an event), a wrong kind, a bad date or time, or a missing field refuses the whole file
// (no event is used, the reason is reported; a refused or missing calendar never blocks trading: AGENTS rule 11).
// A core with `pause_on_major_event` takes no new entry from `pause_window_min` minutes (core.json, default 15) before
// a major event to the same number of minutes after it (exits always run). Not the old OSA's macro subsystem: no readings, no types,
// no groups, no size factors.
#ifndef OSA_MACRO_CALENDAR_H
#define OSA_MACRO_CALENDAR_H

#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

// The pause window around a major event: [event - window, event + window), window = settings.pause_window_min
// (default 15, 1 to 120 minutes)
constexpr int MACRO_PAUSE_WINDOW_MIN_DEFAULT = 15;

struct MacroEvent {
  std::string date;   // YYYY-MM-DD
  std::string time;   // HH:MM US Eastern
  std::string name;
  bool major = false;
  Ts at = 0;          // the event's time (UTC seconds)
  J to_json() const;
};

// Parse a macro_calendar/1 document. false with every reason in errors; out is then empty.
bool load_macro_calendar(const J &doc, std::vector<MacroEvent> &out, std::vector<std::string> &errors);
bool load_macro_calendar_file(const std::string &path, std::vector<MacroEvent> &out, std::vector<std::string> &errors);
// The calendar file a data root uses: $prod_data/etc/macro_calendar.json when it exists, else <repo>/etc/macro_calendar.json
std::string macro_calendar_path(const std::string &prod_data, const std::string &repo);
// The major events of one day (the pause list a day's Session gets), in time order
std::vector<MacroEvent> major_events_on(const std::vector<MacroEvent> &all, const cal::Date &day);
// The major event whose pause window (window_min minutes either side) holds t (nullptr: none)
const MacroEvent *macro_pause_at(const std::vector<MacroEvent> &major, Ts t, int window_min = MACRO_PAUSE_WINDOW_MIN_DEFAULT);
// A day's events as a JSON array (the manager records them in the day's inputs) and back (no checks beyond kinds)
J macro_events_json(const std::vector<MacroEvent> &v);
std::vector<MacroEvent> macro_events_from_json(const J &a);

}  // namespace osa

#endif
