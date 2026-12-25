// SPDX-License-Identifier: GPL-3.0-or-later
// news_calendar.h: `osa_services news calendar ...`, the economic and earnings calendar (CHANGELOG A57; docs/news_service.md
// "The calendar"). The port of the old OSA's calendar job (its 05:45 / 12:45 / 18:45 cron line): the same sources, the same
// entries and the same files, byte for byte (cal_entries.h, cal_json.h and sources/cal_sources.h are the old OSA's code with
// only the HTTP seam and the key names changed; test `news_calendar` replays the old OSA's own recorded answers and compares
// every step's output and the whole output tree with the old OSA's expected files).
//
//   osa_services news calendar [fetch] [--days N] [--sources LIST] [--live] [--out DIR] [--no-macro]
//   osa_services news calendar set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear)
//                               [--symbol S] [--kind K] [--note TEXT] [--out DIR] [--no-macro]
//   osa_services news calendar show DAY [--out DIR]
//   test options of fetch / set: --now WHEN, --replay DIR (recorded answers, no network), --record DIR, --test-keys,
//                                --request-log FILE, --no-keys (replay as if the key store had no key)
//
// Fetch rules (AGENTS rule 13, docs/data_providers.md): a real fetch needs --live AND the job news_calendar enabled in the
// jobs file AND $OSA_PROD_DATA/etc/feeds_owner.json naming osa_prod (while the old OSA owns the feeds nothing is fetched: exit 2,
// status HELD). The calendar API sources run as the provider chain `calendar` (etc/providers.json; paid providers
// first, a fallback from a paid one is a FAIL with an alert); the official schedules are its supplements (no paid
// alternative). A source that fails is listed in the output and alerted once a day (var/alerts.jsonl).
//
// Files: <output root>/db/news/calendar/<day>/calendar.jsonl (append-only, the old OSA's format) and inputs/manual.jsonl
// (the output root module: the staging root until the takeover hands the old OSA's data folder over; the old OSA's data is
// refused before that). Then $OSA_PROD_DATA/etc/macro_calendar.json (macro_calendar/1, the pause on major events, A45):
// the jobs report, CPI, PPI and FOMC decision / press conference dates in the fetched window are added or moved, and
// the ones the calendar marks postponed or cancelled are taken out; every other event and every `major` flag the owner
// set is kept. Exit: 0 done, 1 every source failed (or a write failed), 2 refused, 64 bad options.
#ifndef OSA_NEWS_CALENDAR_H
#define OSA_NEWS_CALENDAR_H

#include <string>
#include <vector>

namespace osa::newscal {

int calendar_main(int argc, char **argv, const char *repo_dir);

// The macro calendar refresh (also used by the tests): reads the calendar store `cal_out` for days today..today+days
// and merges the major events into the macro calendar at `base` (a missing file: the repo copy `fallback`), writing
// `target`. Returns false with why when the base file is refused or the result would not load.
struct MacroMerge {
  int added = 0, moved = 0, removed = 0;
  bool changed = false;
  std::vector<std::string> notes;
};
bool refresh_macro_calendar(const std::string &cal_out, const std::string &base, const std::string &target,
                            const std::string &today, int days, MacroMerge &out, std::string &why);

}  // namespace osa::newscal

#endif
