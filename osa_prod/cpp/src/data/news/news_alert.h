// SPDX-License-Identifier: GPL-3.0-or-later
// news_alert.h: the news service's alerts, appended to $OSA_PROD_DATA/var/alerts.jsonl as
//   {"time": "<US Eastern ISO>", "key": "...", "level": "info|warning|error", "text": "..."}
// with a daily cap per key (a key raised more than cap times in one US Eastern day is counted, not written again).
// The record shape is the one of cpp/src/manager/alerts (being built in another branch), so the two merge into one
// helper; until then this is the news service's own. The count-then-append runs under a lock (json_io with_lock),
// so two processes never both write the last allowed alert.
#ifndef OSA_NEWS_ALERT_H
#define OSA_NEWS_ALERT_H

#include <string>

#include "types.h"

namespace osa::news {

std::string alerts_path(const std::string &prod_data);
// true when the alert was written; false when the key already reached cap today (or the file cannot be written)
bool raise_alert(const std::string &prod_data, Ts now, const std::string &key, const std::string &level, const std::string &text,
                 int daily_cap = 3);
// how many times key was written on the US Eastern day of now
int alerts_today(const std::string &prod_data, Ts now, const std::string &key);

}  // namespace osa::news

#endif
