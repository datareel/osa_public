// SPDX-License-Identifier: GPL-3.0-or-later
// alert_push.h: `osa alerts push`, the FAIL alerts of the one alert path ($OSA_PROD_DATA/var/alerts.jsonl,
// alerts.h) pushed to the owner's phone (Pushover), as the old OSA pushes its FAILs (CHANGELOG A93; docs/health.md
// "Phone alerts"). The manager job `alert_push` runs it every minute; the manager itself makes no network call
// (alerts.h), so the delivery is this separate run that reads the file from where the last run stopped.
//
// What is pushed (the severity filter):
//   every alert of level "error" (a FAIL): provider_fallback:<service> from a paid primary and provider_down:<service>
//   (the feed fallback; news: every paid source down, on the free backup), provider_failed:news:<source> (one paid
//   news source failed while the others answered), feeds_paid_disabled:<chain> (etc/feeds.json left a chain without a
//   paid provider), feed_probe:<day> (the daily feed check), ready_fail:<day> (readiness), stop_failed, audit
//   write failures ... A new FAIL kind is pushed with no change here: the filter is the level, not a list of kinds.
//   the warnings that a part of OSA has stopped working (A412): job_fail_streak:<job>, service_stale:<service>,
//   core_all_refused:<core>, jobs_missed, live:<core>:<what> (a broker problem) and trade_report:not_sent,
//   job_check:<job> and list_stale:<list> (`osa jobs check`, A419), at normal
//   priority (no alarm at night). Any other WARN stays in the file.
//   the scorecard's red alerts (red_day, red_days_3, red_week, review_core): written to the file for the PROD core
//   only (daily_report.cpp), each pushed (red_day, level info, at normal priority).
// De-duplication and throttle (the old OSA's osa_alert.sh defaults, CHANGELOG A93):
//   a key pushed in the last 30 minutes is quiet (logged, not pushed); at most 10 pushes an hour, the rest are
//   counted and the next push says how many were held back (no push within the hour: one summary push names them as
//   soon as there is room, A413); an alert older than 120 minutes when read is logged, not pushed (a manager that was
//   down does not empty a backlog onto the phone); a send that failed (exit 1) is tried again after 1, 2, 4, 8, 16 and
//   32 minutes (A413: a short network outage lost the alert after 3 tries in 3 minutes), then given up (logged).
// The message (the old OSA's style, title "OSA" set by the sender): "OSA <host>: <LABEL> <HH:MM>: <alert text>", at most
// 250 characters. Priority 1 (an alarm, past the phone's quiet hours, as the old OSA's alert pushes), 0 for red_day.
// The switch: etc/notify.json "alerts_push" (notify.h), false when missing. Off: every alert that would be pushed is
// logged "would push" and the read position still moves on (nothing piles up for the day it is turned on). The
// takeover turns it on (automate/osa_takeover.sh step 5); --undo puts the file back.
// The sender: automate/osa_alert_push.sh (the text on stdin, OSA_ALERT_PUSH_PRIORITY; it reads the key record
// alerts/pushover through drsecrets.sh at send time, so no key ever reaches this program). Exit codes as the old OSA's
// sender: 0 sent, 1 not sent, 2 not configured (no key record): logged as an error, not retried.
// Files: the read position and the de-dup state $OSA_PROD_DATA/var/alert_push/state.json (flock'ed: one run at a
// time); the log $OSA_PROD_DATA/logs/alert_push.log.
//   osa alerts push [--print] [--now YYYY-MM-DDTHH:MM | UNIX]
//   --print: what this run would push, nothing sent or recorded
// Exit: 0 done (sent, would push or nothing new), 1 a send failed / not configured / etc/notify.json refused,
// 3 another run holds the lock, 64 bad options.
#ifndef OSA_ALERT_PUSH_H
#define OSA_ALERT_PUSH_H

#include <iosfwd>
#include <string>
#include <vector>

#include "json_io.h"
#include "notify.h"
#include "types.h"

namespace osa {

constexpr int kAlertPushQuietMin = 30;     // a key pushed this recently is quiet (osa_alert.sh --quiet default)
constexpr int kAlertPushMaxPerHour = 10;   // pushes in any 60 minutes; the rest are held back and counted
constexpr int kAlertPushMaxAgeMin = 120;   // older alerts are logged, not pushed
constexpr int kAlertPushTries = 7;         // a failed send is tried this many times in all, over about an hour (A413)
constexpr int kAlertPushMaxChars = 250;    // Pushover text, as the old OSA's sender cuts it

// The phone sender (the text on stdin, the priority in OSA_ALERT_PUSH_PRIORITY); 0 sent, 1 not sent, 2 not configured
class AlertSender {
public:
  virtual ~AlertSender() = default;
  virtual int push(const std::string &text, int priority) = 0;
};

// automate/osa_alert_push.sh of the repo (run with execv, no shell; killed after timeout_sec)
class ScriptAlertSender : public AlertSender {
public:
  ScriptAlertSender(std::string program, std::string prod_data, int timeout_sec = 60)
      : program_(std::move(program)), prod_data_(std::move(prod_data)), timeout_(timeout_sec) {}
  int push(const std::string &text, int priority) override;

private:
  std::string program_, prod_data_;
  int timeout_;
};

// Tests: records every push, answers rc
class FakeAlertSender : public AlertSender {
public:
  struct Msg {
    std::string text;
    int priority;
  };
  int rc = 0;
  std::vector<Msg> sent;
  int push(const std::string &text, int priority) override {
    sent.push_back({text, priority});
    return rc;
  }
};

// the severity filter: true for an alert that goes to the phone
bool alert_pushable(const J &rec);
// "OSA <host>: <LABEL> <HH:MM>: <text>" (<= kAlertPushMaxChars, printable ASCII on one line)
std::string alert_push_text(const J &rec, const std::string &host);
int alert_push_priority(const J &rec);

struct AlertPushOptions {
  std::string prod_data;
  Ts now = 0;
  bool print_only = false;
  std::string host;   // "" = this machine's short name
};

int run_alert_push(const AlertPushOptions &o, const NotifyConfig &nc, AlertSender &sender, std::ostream &out);

}  // namespace osa

#endif
