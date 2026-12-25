// SPDX-License-Identifier: GPL-3.0-or-later
// news_email.h: e-mail as a news source, the parts that need no network (the old OSA cpp/osa_managers/news_email.cpp,
// the reference): the RFC 5322 header, the MIME text (RFC 2045-2047), the dates, the from / subject rules, the
// IMAP search criteria and the spool / seen list. The mailbox session and the item are in sources/email.cpp.
//
// Files (the same layout as the old OSA, under the osa_prod news root $OSA_PROD_DATA/news/email):
//   api_settings.json            the rules and the mailbox settings (the old OSA's file, `osa_news.sh email-rules`)
//   spool/<UTC day>/<sha1 of the Message-ID>.eml   each message read, written once
//   seen.json                    {"seen": {message id: {"ts", "item"}}} (indent 1): a message read is never read
//                                again; its item (null when it made none) is given again on later polls
#ifndef OSA_NEWS_EMAIL_H
#define OSA_NEWS_EMAIL_H

#include <map>
#include <optional>
#include <string>
#include <vector>

#include "news_item.h"

namespace osa::news {

struct MailMessage {
  std::string message_id;   // without < >
  std::string from, from_name, from_addr;   // the From header decoded, its display name, its address (lower case)
  std::string subject, date;
  std::optional<double> ts; // Date: as UTC seconds
  std::string text;         // the first text/plain part, else the first text/html part as text
  std::string list_id;
};

std::string mail_header(const std::string &header, const std::string &name);
std::string mail_decode_words(const std::string &text);
std::string mail_decode_body(const std::string &body, const std::string &encoding, const std::string &charset);
std::string mail_html_text(const std::string &html);
std::optional<double> mail_parse_date(const std::string &text);
MailMessage parse_mail(const std::string &raw);

// One rule of api_settings.json "rules" (the old OSA MailRule: the same keys and defaults)
struct MailRule {
  std::string name, from, subject, subject_regex, list_id;
  std::vector<std::string> senders;   // a From name / address substring, or "list-id:<text>"
  std::string kind = "news", publisher;
  std::vector<std::string> symbols;
  bool cashtags = true, exchange_tickers = true, subject_tickers = false, body_tickers = true, enabled = true;
  std::string format;    // the watch list alert format (sources/email.cpp: ticker: headline; quote links; no summary)
  std::string mailbox, gmail_raw;
};
std::vector<MailRule> mail_rules(const OJ &settings);
bool mail_rule_matches(const MailRule &rule, const MailMessage &m);
std::string mail_search_criteria(const MailRule &rule, double since);
std::vector<std::string> mail_cashtags(const std::string &text);
// "(NASDAQ: ABCD)", "NYSE: XYZ" ...: the wires' exchange tickers (sources/wires.cpp)
std::vector<std::string> exchange_tickers(const std::string &text);

class MailSpool {
public:
  MailSpool(const std::string &email_dir, int keep_days = 30);
  bool seen(const std::string &key) const;
  const OJ &item(const std::string &key) const;
  void mark(const std::string &key, double ts, const OJ &item);
  bool save(double now);   // seen.json (atomic), keys older than keep_days dropped
  std::string spool(const std::string &key, const std::string &raw, double ts);
  int prune(double now);
  static std::string key_of(const MailMessage &m, const std::string &raw);
  std::string dir;
  int keep_days;

private:
  struct Seen {
    double ts = 0;
    OJ item;
  };
  std::map<std::string, Seen> seen_;
  bool dirty_ = false;
};

}  // namespace osa::news

#endif
