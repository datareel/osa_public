// SPDX-License-Identifier: GPL-3.0-or-later
// notify.h: the delivery of reports to the owner's phone (Pushover) and mail (CHANGELOG A56; docs/health.md
// "Delivery"). osa_prod holds no Pushover or mail key; for the reports it runs the senders the owner names in
// $OSA_PROD_DATA/etc/notify.json, the old OSA's existing ones (automate/osa_alert_push.sh: the text on stdin, the keys from
// the encrypted key store at send time; automate/osa_alert_mail.sh "subject": the body on stdin):
//
//   {"schema": "notify/1",
//    "push": ["/path/to/alert_push.sh"],
//    "mail": ["/path/to/alert_mail.sh"],
//    "trade_report": true,
//    "alerts_push": false}
//
// "alerts_push" is the switch of the FAIL alerts' phone pushes (alert_push.h, job alert_push; CHANGELOG A93): false
// when missing, so nothing goes to the phone until the owner turns it on. Those pushes use osa_prod's own sender
// (automate/osa_alert_push.sh), not the "push" program here.
// Loaded strictly (unknown keys, credential-like keys, a relative program path or a wrong kind refuse the whole file:
// nothing is sent and the reason is reported). No file = not configured (exit 2 of a send, as the old OSA's senders).
// A sender is run with execv (never a shell), the text on stdin, OSA_ALERT_PUSH_PRIORITY=0 (a report, not an alarm:
// normal priority, quiet hours kept), killed after 150 s. Exit codes as the old OSA's senders: 0 sent, 1 not sent,
// 2 not configured / off. Tests use FakeSender only.
#ifndef OSA_NOTIFY_H
#define OSA_NOTIFY_H

#include <string>
#include <vector>

namespace osa {

class Sender {
public:
  virtual ~Sender() = default;
  virtual int push(const std::string &text) = 0;
  virtual int mail(const std::string &subject, const std::string &body) = 0;
};

struct NotifyConfig {
  std::vector<std::string> push, mail;   // argv of each sender ("" = none)
  bool trade_report = true;
  bool alerts_push = false;              // the FAIL alerts to the phone (alert_push.h); off when missing
  bool configured = false;               // the file was there and loaded
  std::string error;                     // why a file that is there was refused
};
NotifyConfig load_notify(const std::string &prod_data);

// The real senders: the configured programs
class CommandSender : public Sender {
public:
  explicit CommandSender(NotifyConfig cfg, int timeout_sec = 150) : cfg_(std::move(cfg)), timeout_(timeout_sec) {}
  int push(const std::string &text) override;
  int mail(const std::string &subject, const std::string &body) override;

private:
  NotifyConfig cfg_;
  int timeout_;
};

// Tests: records every message, answers the given codes
class FakeSender : public Sender {
public:
  struct Msg {
    std::string kind, subject, text;
  };
  int push_rc = 0, mail_rc = 0;
  std::vector<Msg> sent;
  int push(const std::string &text) override {
    sent.push_back({"push", "", text});
    return push_rc;
  }
  int mail(const std::string &subject, const std::string &body) override {
    sent.push_back({"mail", subject, body});
    return mail_rc;
  }
};

// Run argv with `input` on stdin (no shell), extra environment `env` (NAME=VALUE), killed after timeout_sec: its exit
// code (1 when it could not run or was killed)
int run_with_stdin(const std::vector<std::string> &argv, const std::string &input, const std::vector<std::string> &env, int timeout_sec);

}  // namespace osa

#endif
