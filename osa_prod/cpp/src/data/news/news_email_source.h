// SPDX-License-Identifier: GPL-3.0-or-later
// news_email_source.h: the e-mail news source (the old OSA news_apis.cpp Email, 12/02/2026): the messages of an IMAP
// mailbox (Gmail) that match the from / subject rules of $OSA_PROD_DATA/news/email/api_settings.json become news
// items in the store. the old OSA's rules (compiled from Thunderbird's filters): a news vendor's watch list alerts
// (their own mailbox, the alert format) and a newsletter list (its own mailbox, the subject's tickers only); every
// rule also screens INBOX for mail the filters have not filed yet.
//
// One poll (poll_email, the old OSA's fetch_market step for step):
//   1. each rule's mailbox (and INBOX when screen_inbox) is opened: EXAMINE (read only), or SELECT when the
//      processed messages are marked read (mark_seen) or moved (processed_mailbox), never for a read-only check
//   2. each rule's IMAP SEARCH (SINCE the lookback day, its FROM / SUBJECT / List-Id); the Message-IDs of the found
//      messages; a message already in seen.json is not downloaded again (its item is given again: the store merges it)
//   3. each new message (newest first, at most max_messages a poll) is spooled once, its first matching rule makes
//      the item (make_item "email": the subject's title, the rule's or the sender's publisher, the symbols from the
//      rule, cash tags and exchange tickers, extra.email {from, rule, message_id}; the alert format: "TSLA +1:
//      headline", the quote links' tickers, the first article link, no summary), and seen.json keeps it
//   4. seen.json is saved first, then the handled messages are marked \Seen and moved (MOVE, RFC 6851) to
//      processed_mailbox ("OSA/processed_news", created once if missing), so a moved message is never lost
//
// The mailbox is behind MailBox: ImapMailBox (sources/email.cpp, DataReel's gxsIMAPClient, TLS with the peer
// verified; built only for `osa_services news poll --source email --live` with the job news_source_email enabled and
// the feeds owner osa_prod) or RecordedMailBox (tests: a folder of recorded messages, never the network).
#ifndef OSA_NEWS_EMAIL_SOURCE_H
#define OSA_NEWS_EMAIL_SOURCE_H

#include <map>
#include <memory>
#include <string>
#include <vector>

#include "news_email.h"
#include "news_fetch_live.h"
#include "news_store.h"

namespace osa::news {

class MailBox {
public:
  virtual ~MailBox() = default;
  virtual bool open(const std::string &box, bool change, std::string &err) = 0;   // SELECT (change) or EXAMINE
  virtual bool search(const std::string &criteria, std::vector<unsigned> &nums, std::string &err) = 0;
  virtual std::map<unsigned, std::string> message_ids(const std::vector<unsigned> &nums) = 0;   // n -> Message-ID
  virtual std::map<unsigned, std::string> fetch(const std::vector<unsigned> &nums) = 0;         // n -> the raw message
  virtual bool message(unsigned n, std::string &raw, std::string &err) = 0;
  virtual bool internal_date(unsigned n, std::string &date) = 0;
  virtual bool mark_seen(const std::vector<unsigned> &nums, std::string &err) = 0;
  virtual bool ensure_mailbox(const std::string &name, std::string &err) = 0;
  virtual bool move(const std::vector<unsigned> &nums, const std::string &to, std::string &err) = 0;
  virtual void close() {}
};

// Recorded messages: <dir>/<mailbox>/<n>.eml (n = the message number). SEARCH is modelled as the server does it for
// the criteria osa_prod sends: SINCE the day (the Date header), any of the FROM / HEADER List-Id strings, every SUBJECT
// string (case-insensitive substrings). Every command is logged in ops(); STORE and MOVE change the folder the way
// the server does (a moved message leaves the mailbox).
class RecordedMailBox : public MailBox {
public:
  explicit RecordedMailBox(std::string dir) : dir_(std::move(dir)) {}
  bool open(const std::string &box, bool change, std::string &err) override;
  bool search(const std::string &criteria, std::vector<unsigned> &nums, std::string &err) override;
  std::map<unsigned, std::string> message_ids(const std::vector<unsigned> &nums) override;
  std::map<unsigned, std::string> fetch(const std::vector<unsigned> &nums) override;
  bool message(unsigned n, std::string &raw, std::string &err) override;
  bool internal_date(unsigned, std::string &) override { return false; }
  bool mark_seen(const std::vector<unsigned> &nums, std::string &err) override;
  bool ensure_mailbox(const std::string &name, std::string &err) override;
  bool move(const std::vector<unsigned> &nums, const std::string &to, std::string &err) override;
  const std::vector<std::string> &ops() const { return ops_; }
  std::vector<unsigned> seen_flags(const std::string &box) const;   // messages marked \Seen

private:
  std::string path(unsigned n) const;
  std::string dir_, box_;
  bool change_ = false;
  std::vector<std::string> ops_;
  std::map<std::string, std::vector<unsigned>> seen_;
};

struct EmailPoll {
  bool ok = true;
  std::string error;                                     // a failure of the whole poll (no login, no rules)
  std::vector<Item> items;                               // new and seen-before items (the store dedupes)
  std::vector<std::pair<std::string, std::string>> errors;   // (where, what): partial failures
  int requests = 0, new_messages = 0, no_symbol = 0;
};

// One poll over `box` with the settings (api_settings.json) at now; read_only: never mark or move (a check)
EmailPoll poll_email(const OJ &settings, MailBox &box, const std::string &email_dir, Ts now, bool read_only);

// The poll's items into the store (A116). A processed message is marked read and moved out of the searched mailboxes,
// so a poll whose store write fails would lose its items: they are kept in <email_dir>/pending.jsonl (store lines)
// and added again first by the next poll; the file is removed once a store write succeeds.
AddStats store_email_items(Store &store, const std::string &email_dir, const std::vector<Item> &items, Ts now);

// The email source's defaults (the old OSA Email::defaults) merged under the settings file's keys
OJ email_settings(const OJ &file);

// The live IMAP mailbox (sources/email.cpp): the user and app password from the key store record
// "alerts/gmail" (fields user and app_password, the variables OSA_GMAIL_USER and OSA_GMAIL_APP_PASSWORD in
// etc/key_map.json; never printed). nullptr with why when it cannot
// connect or log in.
std::unique_ptr<MailBox> open_imap(const OJ &settings, KeyReader &keys, std::string &why);

// The feeds owner, through the shared guard data::read_feeds_owner (provider_chain.h): only when
// $OSA_PROD_DATA/etc/feeds_owner.json is {"schema": "feeds_owner/1", "owner": "osa"} (the takeover's file) may osa_prod call a
// provider; missing, unreadable, malformed or the old OSA (the default) refuses every osa_prod fetch.
bool osa_owns_feeds(const std::string &prod_data, std::string &why);

}  // namespace osa::news

#endif
