// SPDX-License-Identifier: GPL-3.0-or-later
// trade_report.h: `osa report trades`, the trade and P/L report to the owner's phone and mail (CHANGELOG A56;
// docs/reports.md "The trade report"). The port of the old OSA's osa_trade_report (its */5 cron line), reading osa_prod's
// journals instead of the old OSA's ledgers:
//   every core's day journals (<data>/cores/<name>/<day>/journal.jsonl) and the hold cores' journal
//   (<data>/cores/<name>/hold/journal.jsonl): fills ("type": "fill"), labelled with the core's run_mode (VIRTUAL,
//   PAPER, LIVE). A close is a fill that leaves the symbol flat: its round trip's realized P/L.
//
// The schedule (US Eastern, the one calendar; the manager runs the job every 5 minutes, the program decides):
//   trading day: 04:00 05:00 06:00 07:00 08:00, every 15 minutes 08:30-10:30, then hourly 11:00 to the close (16:00,
//   or 13:00 on an early close). A slot is sent once, by the first run in the 10 minutes after it.
//   Outside that (after the close, overnight, weekends, holidays): a report only when there is a fill no report has
//   carried yet.
// The cursor ($OSA_PROD_DATA/var/trade_report/state.json): the last slot sent and every fill already carried (core, day,
// order id, time, side, shares, price): a fill is sent once, and a restart (of this job or of the manager, whose
// replay writes the same fills again) sends nothing twice. It is written only after a sender answered 0. The first
// run with no cursor outside a slot records the fills so far and sends nothing (an install in the evening does not
// send the whole day as new trades).
//
//   osa report trades [--send] [--force] [--why] [--now YYYY-MM-DDTHH:MM | UNIX]
//   without --send: a dry run (prints the decision, the push line and the mail; nothing sent or recorded)
// Senders: etc/notify.json (manager/notify.h): a short push and a detailed mail. "trade_report": false stops the sends.
// Exit: 0 sent or nothing due, 1 every sender failed, 2 no sender configured, 3 another run is active, 64 bad options.
#ifndef OSA_TRADE_REPORT_H
#define OSA_TRADE_REPORT_H

#include <iosfwd>
#include <map>
#include <string>
#include <vector>

#include "notify.h"
#include "types.h"

namespace osa {

struct TradeDecision {
  bool trading = false, scheduled_period = false;
  int close = 960;
  int slot = -1;                  // the slot (minute of the day) this run would send, -1 none
  std::string slot_key, window;   // "YYYY-MM-DD HH:MM", the schedule part's name
};
TradeDecision decide_trade_report(Ts now);

struct TradeReportOptions {
  std::string prod_data;
  Ts now = 0;
  bool send = false, force = false, why_only = false;
  int lookback_days = 3;          // day journals this far back are read for fills not carried yet
  std::string state_path;         // "" = <prod_data>/var/trade_report/state.json
};

// One run: reads the journals and the cursor, decides, builds the push line and the mail, sends through `sender`
// when --send, records the cursor. Prints what it did to `out`. Returns the exit code.
int run_trade_report(const TradeReportOptions &o, Sender &sender, std::ostream &out);

}  // namespace osa

#endif
