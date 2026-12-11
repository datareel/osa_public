/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// news_email.h - e-mail as a news source (12/02/2026, the owner: "Another news source is email messages"): the
// message side of the news stack's `email` API (news_apis.cpp). An IMAP mailbox (Gmail by default) is read with
// DataReel 7.5's gxsIMAPClient, the client the owner's 2007 work program (read, spool and process the messages sent
// to a group account) became; the messages that match the from / subject rules are spooled once and made into news
// items. This file has the parts that need no network: the RFC 5322 header, the MIME text (RFC 2045-2047), the
// dates, the rules and the spool / seen list. The IMAP session and the item are in news_apis.cpp (EmailApi).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "news_items.h"

namespace osan {

// One message, parsed
struct MailMessage {
  std::string message_id;        // Message-ID without < > ('' when none)
  std::string from;              // the From: header, encoded words decoded
  std::string from_name;         // its display name ('' when none)
  std::string from_addr;         // its address, lower case
  std::string subject;           // encoded words decoded
  std::string date;              // the Date: header as sent
  std::optional<double> ts;      // Date: as Unix seconds (nullopt when it does not parse)
  std::string text;              // the text: the first text/plain part, else the first text/html part as text
  std::string list_id;           // List-Id ('' when none)
};

// The header block's fields: unfolded, the first one of each name (name compared without case)
std::string mail_header(const std::string &header, const std::string &name);
// RFC 2047 encoded words (=?charset?B|Q?...?=) to UTF-8 (UTF-8, US-ASCII, ISO-8859-1 and Windows-1252; another
// charset is kept as its bytes)
std::string mail_decode_words(const std::string &text);
// A body in its transfer encoding (base64, quoted-printable, 7bit, 8bit, binary) to bytes, then charset to UTF-8
std::string mail_decode_body(const std::string &body, const std::string &encoding, const std::string &charset);
// HTML to plain text (no script / style, block tags to new lines, entities decoded)
std::string mail_html_text(const std::string &html);
// RFC 5322 Date ("Tue, 2 Dec 2026 08:15:00 -0500", obsolete zones too) or IMAP INTERNALDATE
// ("02-Dec-2026 13:15:00 +0000") as Unix seconds
std::optional<double> mail_parse_date(const std::string &text);
// The whole message (header, blank line, body; CR LF or LF)
MailMessage parse_mail(const std::string &raw);

// A rule of the email API's settings ("rules": a list of these objects). A message matches a rule when every field it
// sets matches (case is ignored): from (a substring of the From header, address or name), subject (a substring of
// the subject), subject_regex (a regular expression), list_id. Its other fields say what the item is.
struct MailRule {
  std::string name;              // shown as the item's publisher when publisher is ''
  std::string from, subject, subject_regex, list_id;
  // any one of these (12/02/2026, compiled from Thunderbird's filters by `osa_news.sh email-rules`): a From name or
  // address substring, or "list-id:<text>" for a List-Id substring
  std::vector<std::string> senders;
  std::string kind = "news";     // the item's kind (news, press_release, analyst, filing, halt ...)
  std::string publisher;         // '' = the rule's name, else the sender's display name
  std::vector<std::string> symbols;   // always added to the item's symbols (a macro letter: SPY, QQQ)
  bool cashtags = true;          // $XYZ in the subject and text
  bool exchange_tickers = true;  // "(NASDAQ: XYZ)", "NYSE: XYZ" ... (the wires' rule)
  bool subject_tickers = false;  // a bare upper case word of the subject that is a listed ticker
  bool body_tickers = true;      // the cash tags and exchange tickers of the text too (false: the subject only)
  bool enabled = true;
  // "benzinga" (12/02/2026, Benzinga's watch list alerts): the subject is "TSLA +1: headline" (the ticker, the
  // headline), the text's https://benzinga.com/quote/XYZ links are the other tickers, the first article link is the
  // url, and no text goes in the summary (the alert names the reader's portfolios and account). A message whose
  // subject has no ticker (the premarket summaries) makes no item.
  std::string format;
  std::string mailbox;           // the folder / Gmail label to search ('' = the API's "mailbox"); 12/02/2026
  std::string gmail_raw;         // Gmail only: the X-GM-RAW search (Gmail's own search words) instead of FROM / SUBJECT
};
std::vector<MailRule> mail_rules(const ojson &settings);   // settings["rules"]; a rule with no test is skipped
bool mail_rule_matches(const MailRule &rule, const MailMessage &m);
// The IMAP SEARCH criteria of a rule (since: Unix seconds; the server compares the day only). '' = it cannot be
// sent as quoted strings (8-bit or control characters): the rule then searches SINCE only and matches here.
std::string mail_search_criteria(const MailRule &rule, double since);
// $XYZ cash tags of text (1 to 5 letters, an optional .A class), in order, no repeats
std::vector<std::string> mail_cashtags(const std::string &text);

// The spool and the seen list under <news>/email: spool/YYYY-MM-DD/<sha1 of the Message-ID>.eml (the raw message,
// written once) and seen.json (each Message-ID read: its time and its item, null when it made none; kept keep_days)
class MailSpool {
 public:
  MailSpool(const std::string &news_root, int keep_days = 30);
  bool seen(const std::string &key) const;
  const ojson &item(const std::string &key) const;   // the item it made (null: none)
  void mark(const std::string &key, double ts, const ojson &item);
  void save();                                   // seen.json (atomic replace); drops keys older than keep_days
  std::string spool(const std::string &key, const std::string &raw, double ts);   // the file's path ('' = failed)
  int prune();                                   // spool days older than keep_days removed; returns days removed
  static std::string key_of(const MailMessage &m, const std::string &raw);   // Message-ID, else sha1 of the bytes
  std::string dir;
  int keep_days;
 private:
  struct Seen { double ts = 0; ojson item; };
  std::map<std::string, Seen> seen_;
  bool dirty_ = false;
};

}  // namespace osan
