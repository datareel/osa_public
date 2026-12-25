// SPDX-License-Identifier: GPL-3.0-or-later
// test_news_email: the e-mail news source against the old OSA's own results, on recorded messages only (never a mail
// server). fixtures/news/email: 17 SYNTHETIC copies (CHANGELOG A77) of the messages the old OSA read 12/11-12/14 (10
// watch list alerts with an item, 3 alerts that named no ticker, 4 newsletter letters): the same MIME layout, header
// fields, quoted-printable text and HTML parts and the same alert content the parser reads (subjects, tickers,
// article links, times, senders, List-Id), with every reader detail made fake (tracking / click / unsubscribe links
// on example.com, the newsletter's base64 link blob decoding to reader@example.com, fake watch list account suffix,
// fake Message-IDs); expected.json holds the old OSA's seen.json entry of each (the item its email API made, or null)
// with those Message-IDs; api_settings.json is the old OSA's. test_fixtures_private.sh keeps the folder that way.
#include <filesystem>
#include <fstream>

#include "json_io.h"
#include "news_email_source.h"
#include "news_feed.h"
#include "provider_chain.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static const std::string FX = std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/email";

static OJ read_oj(const std::string &p) {
  std::string t;
  read_text(p, t);
  return OJ::parse(t);
}
static OJ settings() { return email_settings(read_oj(FX + "/api_settings.json")); }
static Ts iso_ts(const std::string &s) {
  double v = 0;
  parse_iso_utc(s, v);
  return static_cast<Ts>(v);
}
static void put(const std::string &dir, const std::string &box, unsigned n, const std::string &file) {
  fs::create_directories(fs::path(dir) / box);
  fs::copy_file(FX + "/" + file, fs::path(dir) / box / (std::to_string(n) + ".eml"), fs::copy_options::overwrite_existing);
}
static bool has_op(const RecordedMailBox &b, const std::string &prefix) {
  for(const auto &o : b.ops())
    if(o.rfind(prefix, 0) == 0) return true;
  return false;
}
static int count_eml(const fs::path &d) {
  int n = 0;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(d, ec)) n += e.path().extension() == ".eml";
  return n;
}

// Each message alone, at the time the old OSA read it: the same item, key for key, as the old OSA's (its seen.json entry)
TEST(each_message_makes_old_osas_item) {
  OJ exp = read_oj(FX + "/expected.json");
  int items = 0, none = 0;
  for(const auto &c : exp["cases"]) {
    std::string tmp = osa_test::scratch("email_one");
    put(tmp + "/mail", c["mailbox"].get<std::string>(), 1, c["file"].get<std::string>());
    Ts now = c["item"].is_object() ? iso_ts(c["item"]["fetched"].get<std::string>()) : static_cast<Ts>(c["ts"].get<double>()) + 60;
    RecordedMailBox box(tmp + "/mail");
    EmailPoll r = poll_email(settings(), box, tmp + "/news/email", now, false);
    CHECK(r.ok);
    CHECK_EQ(r.new_messages, 1);
    if(c["item"].is_object()) {
      items++;
      CHECK_EQ(r.items.size(), size_t(1));
      if(r.items.size() != 1) continue;
      OJ got = OJ::parse(to_line(r.items[0]));
      for(auto it = c["item"].begin(); it != c["item"].end(); ++it) {
        bool same = got.contains(it.key()) && got[it.key()] == it.value();
        if(!same) std::cout << "  " << c["file"].get<std::string>() << " " << it.key() << ": osa_prod " << (got.contains(it.key()) ? got[it.key()].dump() : "-")
                            << " the old OSA " << it.value().dump() << "\n";
        CHECK(same);
      }
    } else {
      none++;
      CHECK_EQ(r.items.size(), size_t(0));
      CHECK_EQ(r.no_symbol, 1);
    }
    // seen.json keeps the message (its item or null), the raw message is spooled once
    OJ seen = read_oj(tmp + "/news/email/seen.json");
    CHECK(seen["seen"].contains(c["message_id"].get<std::string>()));
    CHECK(fs::exists(tmp + "/news/email/spool"));
    fs::remove_all(tmp);
  }
  CHECK_EQ(items, 14);
  CHECK_EQ(none, 3);
}

// the old OSA's processed-mail handling (mark_seen true, processed_mailbox OSA/processed_news): each rule's mailbox is
// SELECTed, every message read (with or without an item) is marked \Seen and MOVEd to OSA/processed_news (created
// once), INBOX is screened for mail the filters have not filed; the next poll finds nothing new
TEST(processed_messages_are_marked_read_and_moved) {
  OJ exp = read_oj(FX + "/expected.json");
  std::string tmp = osa_test::scratch("email_move");
  unsigned bz = 0, wsb = 0;
  Ts now = 0;
  for(const auto &c : exp["cases"]) {
    std::string b = c["mailbox"].get<std::string>();
    put(tmp + "/mail", b, b == "Wallstreet Bets" ? ++wsb : ++bz, c["file"].get<std::string>());
    if(c["item"].is_object()) now = std::max(now, iso_ts(c["item"]["fetched"].get<std::string>()));
  }
  put(tmp + "/mail", "INBOX", 1, "05.eml");   // an alert Thunderbird has not filed yet (its copy is filed too)
  OJ s = settings();
  s["lookback_hours"] = 120;   // the messages span 12/11-12/14
  RecordedMailBox box(tmp + "/mail");
  EmailPoll r = poll_email(s, box, tmp + "/news/email", now, false);
  CHECK(r.ok);
  CHECK(r.errors.empty());
  for(const auto &e : r.errors) std::cout << "  " << e.first << ": " << e.second << "\n";
  CHECK(has_op(box, "SELECT Benzinga_Alerts"));
  CHECK(has_op(box, "SELECT Wallstreet Bets"));
  CHECK(has_op(box, "SELECT INBOX"));
  CHECK(has_op(box, "CREATE OSA/processed_news"));
  int creates = 0, moves = 0;
  for(const auto &o : box.ops()) {
    creates += o.rfind("CREATE ", 0) == 0;
    moves += o.rfind("MOVE ", 0) == 0;
  }
  CHECK_EQ(creates, 1);
  CHECK_EQ(moves, 3);
  CHECK_EQ(box.seen_flags("Benzinga_Alerts").size(), size_t(13));
  CHECK_EQ(box.seen_flags("Wallstreet Bets").size(), size_t(4));
  CHECK_EQ(count_eml(fs::path(tmp) / "mail/Benzinga_Alerts"), 0);
  CHECK_EQ(count_eml(fs::path(tmp) / "mail/Wallstreet Bets"), 0);
  CHECK_EQ(count_eml(fs::path(tmp) / "mail/INBOX"), 0);
  CHECK_EQ(count_eml(fs::path(tmp) / "mail/OSA/processed_news"), 18);
  CHECK_EQ(r.new_messages, 17);   // the INBOX copy is the same Message-ID: read once
  CHECK_EQ(r.items.size(), size_t(15));   // 14 items, and the INBOX copy's item given again (the store dedupes)
  // the next poll: nothing left in the rule mailboxes
  RecordedMailBox again(tmp + "/mail");
  EmailPoll r2 = poll_email(s, again, tmp + "/news/email", now + 120, false);
  CHECK_EQ(r2.new_messages, 0);
  CHECK_EQ(r2.items.size(), size_t(0));
  CHECK(!has_op(again, "MOVE "));
  fs::remove_all(tmp);
}

// A read-only check (the old OSA `osa_news.sh check`) and settings without mark_seen / processed_mailbox never change
// the mailbox: EXAMINE only, no STORE, no MOVE; the items are the same
TEST(read_only_never_changes_the_mailbox) {
  OJ exp = read_oj(FX + "/expected.json");
  for(int mode = 0; mode < 2; mode++) {
    std::string tmp = osa_test::scratch("email_ro");
    unsigned n = 0;
    Ts now = 0;
    for(const auto &c : exp["cases"])
      if(c["mailbox"] == "Benzinga_Alerts") {
        put(tmp + "/mail", "Benzinga_Alerts", ++n, c["file"].get<std::string>());
        if(c["item"].is_object()) now = std::max(now, iso_ts(c["item"]["fetched"].get<std::string>()));
      }
    OJ s = settings();
    s["lookback_hours"] = 120;
    if(mode == 1) {
      s["mark_seen"] = false;
      s["processed_mailbox"] = "";
    }
    RecordedMailBox box(tmp + "/mail");
    EmailPoll r = poll_email(s, box, tmp + "/news/email", now, mode == 0);
    CHECK_EQ(r.items.size(), size_t(10));
    CHECK(has_op(box, "EXAMINE Benzinga_Alerts"));
    CHECK(!has_op(box, "SELECT "));
    CHECK(!has_op(box, "STORE "));
    CHECK(!has_op(box, "MOVE "));
    CHECK_EQ(count_eml(fs::path(tmp) / "mail/Benzinga_Alerts"), 13);
    fs::remove_all(tmp);
  }
}

// The search criteria the old OSA sends (one SINCE day, the senders as an OR tree, List-Id as a header search)
TEST(search_criteria_as_old_osa) {
  std::vector<MailRule> rules = mail_rules(settings());
  CHECK_EQ(rules.size(), size_t(2));
  Ts since = iso_ts("2026-12-12T15:00:00Z");
  CHECK_EQ(mail_search_criteria(rules[0], since), std::string("SINCE 12-Dec-2026 FROM \"alerts@alerts.example.com\""));
  CHECK_EQ(mail_search_criteria(rules[1], since),
           std::string("SINCE 12-Dec-2026 (OR FROM \"donotreply@letters.example.com\" HEADER List-Id \"stockmarketloop.com>\")"));
  CHECK(mail_cashtags("buy $TSLA and $BRK.B, not $5 or $toolong") == std::vector<std::string>({"TSLA", "BRK.B"}));
  CHECK(mail_parse_date("Fri, 11 Dec 2026 12:50:39 +0000 (UTC)").value() == double(iso_ts("2026-12-11T12:50:39Z")));
  CHECK(mail_parse_date("11-Dec-2026 07:50:39 -0500").value() == double(iso_ts("2026-12-11T12:50:39Z")));
  CHECK_EQ(mail_decode_words("=?UTF-8?B?TVUgKzI=?= =?UTF-8?Q?:_Micron?="), std::string("MU +2: Micron"));
}

// One poller per provider: the feeds owner is the old OSA until the owner's takeover file names osa_prod. The news services
// read the shared guard (data::read_feeds_owner, provider_chain.h): the file the takeover writes,
// {"schema": "feeds_owner/1", "owner": "osa"}, is the one that opens them; the old private spelling "osa_v2" does not
// (outside review 2026-12-15, finding 3: the news check wanted "osa_v2" and never matched the takeover's file)
TEST(feeds_owner_guard) {
  std::string tmp = osa_test::scratch("email_owner");
  std::string why;
  CHECK(!osa_owns_feeds(tmp, why));
  CHECK(why.find("old_osa") != std::string::npos);
  atomic_write(tmp + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"old_osa\"}\n");
  CHECK(!osa_owns_feeds(tmp, why));
  atomic_write(tmp + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}\n");
  CHECK(osa_owns_feeds(tmp, why));
  CHECK(osa_owns_feeds(tmp, why) == data::read_feeds_owner(tmp).osa());   // one answer with the shared guard
  atomic_write(tmp + "/etc/feeds_owner.json", "{\"owner\": \"osa_v2\"}\n");   // not a feeds_owner/1 file: the old OSA's
  CHECK(!osa_owns_feeds(tmp, why));
  CHECK(why.find("old_osa") != std::string::npos);
  // no key in the key store: no connection is tried
  NoKeys keys;
  CHECK(open_imap(settings(), keys, why) == nullptr);
  CHECK(why.find("no user / app_password") != std::string::npos);
  fs::remove_all(tmp);
}

TEST_MAIN()
