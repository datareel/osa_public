// SPDX-License-Identifier: GPL-3.0-or-later
// prod_review.h: the daily PROD review's day checks (docs/reports.md "The PROD review"), read only:
//   * every refused entry of the day by reason: the risk gate's "refused" journal records (purpose entry) and the
//     model's "refused" decisions, each (symbol, reason) once
//   * the journal against the broker: the books rebuilt from journal.jsonl by the Session's own recovery against
//     what the broker says it holds. For virtual, the broker's state is the VirtualBroker's books the Session wrote
//     at the day's end (the journal's "snapshot" record); a live broker adapter implements BrokerStateReader with
//     its own account read (the hook), and the same reconcile_day compares.
#ifndef OSA_PROD_REVIEW_H
#define OSA_PROD_REVIEW_H

#include <map>
#include <string>

#include "json_io.h"

namespace osa {

// {reason: count} of the day's refused entries
J refused_by_reason(const std::string &day_folder);

// What each core's filters saved or cost on `day`, from the learning tables (<prod_data>/learning/refused_value_by_day.csv,
// written by osa_learn; docs/learning_db.md): {core: {saved_r, saved_n, cost_r, cost_n}}, saved_r the R the "saved"
// filters avoided (above 0), cost_r the R the "cost" filters missed, *_n their scored entries. null without the file;
// {} when it has no row of that day (the learning job runs at 20:50, after the day end's report).
J filter_values(const std::string &prod_data, const std::string &day);
// "filters: saved 3.00 R (4), cost 1.50 R (2)"
std::string filter_line(const J &core_values);

// What a broker says about one core's day
struct BrokerBooks {
  bool have = false;                        // false: no state to compare (a day in progress, no broker read)
  std::string source;                       // "virtual snapshot", a live adapter's name
  double realized = 0;                      // dollars
  int closed = -1;                          // round trips closed (-1: not known)
  int open_orders = 0;
  std::map<std::string, long long> positions;   // symbol -> shares (long > 0, short < 0)
  std::string note;
};

class BrokerStateReader {
public:
  virtual ~BrokerStateReader() = default;
  virtual BrokerBooks read(const std::string &day_folder, const std::string &core, const std::string &day) = 0;
};

// The virtual broker: the end-of-day "snapshot" record of the day's journal
class VirtualSnapshotReader : public BrokerStateReader {
public:
  BrokerBooks read(const std::string &day_folder, const std::string &core, const std::string &day) override;
};

// {ok, source, journal {realized, closed, open_orders, positions}, broker {...}, differences [text]}
J reconcile_day(const std::string &day_folder, const std::string &core, const std::string &day, BrokerStateReader &broker);

}  // namespace osa

#endif
