# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The e-mail news source on recorded messages only (never a mail server). tests/fixtures/news/email: 17 synthetic
messages (10 watch list alerts with an item, 3 alerts that name no ticker, 4 newsletter letters) shaped like real
ones, every ticker, name, headline and reader detail invented; expected.json holds the seen.json entry the reference
engine's e-mail source wrote for each, polled alone at the clock in cases.json (the item it made, or null;
make_goldens.sh); api_settings.json is the source's settings."""
import json
import os
import shutil
import unittest

from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.news.email import (RecordedMailBox, email_settings, mail_cashtags, mail_decode_words, mail_parse_date,
                                  mail_rules, mail_search_criteria, open_imap, poll_email)
from osa.data.news.item import parse_iso, to_line
from osa.data.news.service import osa_owns_feeds
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news/email"


def read_j(p):
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def settings():
    return email_settings(read_j(FX + "/api_settings.json"))


def iso_ts(s):
    return int(parse_iso(s))


def put(d, box, n, f):
    os.makedirs(os.path.join(d, box), exist_ok=True)
    shutil.copyfile(FX + "/" + f, os.path.join(d, box, "%d.eml" % n))


def has_op(b, prefix):
    return any(o.startswith(prefix) for o in b.ops())


def count_eml(d):
    try:
        return sum(1 for n in os.listdir(d) if n.endswith(".eml"))
    except OSError:
        return 0


class NewsEmail(unittest.TestCase):
    def test_each_message_makes_the_expected_item(self):
        items = none = 0
        for c in read_j(FX + "/expected.json")["cases"]:
            tmp = scratch("email_one")
            put(tmp + "/mail", c["mailbox"], 1, c["file"])
            item = c["item"]
            now = iso_ts(item["fetched"]) if isinstance(item, dict) else int(c["ts"]) + 60
            box = RecordedMailBox(tmp + "/mail")
            r = poll_email(settings(), box, tmp + "/news/email", now, False)
            self.assertTrue(r.ok)
            self.assertEqual(r.new_messages, 1)
            if isinstance(item, dict):
                items += 1
                self.assertEqual(len(r.items), 1, c["file"])
                got = json.loads(to_line(r.items[0]))
                for k, v in item.items():
                    self.assertEqual(got.get(k), v, c["file"] + " " + k)
            else:
                none += 1
                self.assertEqual(len(r.items), 0)
                self.assertEqual(r.no_symbol, 1)
            seen = read_j(tmp + "/news/email/seen.json")
            self.assertIn(c["message_id"], seen["seen"])
            self.assertTrue(os.path.exists(tmp + "/news/email/spool"))
            shutil.rmtree(tmp)
        self.assertEqual((items, none), (14, 3))

    def test_processed_messages_are_marked_read_and_moved(self):
        tmp = scratch("email_move")
        bz = wsb = 0
        now = 0
        for c in read_j(FX + "/expected.json")["cases"]:
            b = c["mailbox"]
            if b == "Wallstreet Bets":
                wsb += 1
                n = wsb
            else:
                bz += 1
                n = bz
            put(tmp + "/mail", b, n, c["file"])
            if isinstance(c["item"], dict):
                now = max(now, iso_ts(c["item"]["fetched"]))
        put(tmp + "/mail", "INBOX", 1, "05.eml")
        s = settings()
        s["lookback_hours"] = 120
        box = RecordedMailBox(tmp + "/mail")
        r = poll_email(s, box, tmp + "/news/email", now, False)
        self.assertTrue(r.ok)
        self.assertEqual(r.errors, [])
        for op in ("SELECT Benzinga_Alerts", "SELECT Wallstreet Bets", "SELECT INBOX", "CREATE OSA/processed_news"):
            self.assertTrue(has_op(box, op), op)
        self.assertEqual(sum(o.startswith("CREATE ") for o in box.ops()), 1)
        self.assertEqual(sum(o.startswith("MOVE ") for o in box.ops()), 3)
        self.assertEqual(len(box.seen_flags("Benzinga_Alerts")), 13)
        self.assertEqual(len(box.seen_flags("Wallstreet Bets")), 4)
        for b in ("Benzinga_Alerts", "Wallstreet Bets", "INBOX"):
            self.assertEqual(count_eml(tmp + "/mail/" + b), 0)
        self.assertEqual(count_eml(tmp + "/mail/OSA/processed_news"), 18)
        self.assertEqual(r.new_messages, 17)
        self.assertEqual(len(r.items), 15)
        again = RecordedMailBox(tmp + "/mail")
        r2 = poll_email(s, again, tmp + "/news/email", now + 120, False)
        self.assertEqual((r2.new_messages, len(r2.items)), (0, 0))
        self.assertFalse(has_op(again, "MOVE "))
        shutil.rmtree(tmp)

    def test_read_only_never_changes_the_mailbox(self):
        cases = read_j(FX + "/expected.json")["cases"]
        for mode in (0, 1):
            tmp = scratch("email_ro")
            n = 0
            now = 0
            for c in cases:
                if c["mailbox"] == "Benzinga_Alerts":
                    n += 1
                    put(tmp + "/mail", "Benzinga_Alerts", n, c["file"])
                    if isinstance(c["item"], dict):
                        now = max(now, iso_ts(c["item"]["fetched"]))
            s = settings()
            s["lookback_hours"] = 120
            if mode == 1:
                s["mark_seen"] = False
                s["processed_mailbox"] = ""
            box = RecordedMailBox(tmp + "/mail")
            r = poll_email(s, box, tmp + "/news/email", now, mode == 0)
            self.assertEqual(len(r.items), 10)
            self.assertTrue(has_op(box, "EXAMINE Benzinga_Alerts"))
            for op in ("SELECT ", "STORE ", "MOVE "):
                self.assertFalse(has_op(box, op), op)
            self.assertEqual(count_eml(tmp + "/mail/Benzinga_Alerts"), 13)
            shutil.rmtree(tmp)

    def test_search_criteria(self):
        # the fixture's rule shapes with example senders: one sender, then a sender and a List-Id
        s = settings()
        s["rules"] = [dict(s["rules"][0], senders=["alerts@example.com"]),
                      dict(s["rules"][1], senders=["noreply@example.com", "list-id:list.example.com>"])]
        rules = mail_rules(s)
        self.assertEqual(len(rules), 2)
        since = iso_ts("2026-12-12T15:00:00Z")
        self.assertEqual(mail_search_criteria(rules[0], since), 'SINCE 12-Dec-2026 FROM "alerts@example.com"')
        self.assertEqual(mail_search_criteria(rules[1], since),
                         'SINCE 12-Dec-2026 (OR FROM "noreply@example.com" HEADER List-Id "list.example.com>")')
        self.assertEqual(len(mail_rules(settings())), 2)
        self.assertEqual(mail_cashtags("buy $TSLA and $BRK.B, not $5 or $toolong"), ["TSLA", "BRK.B"])
        t = float(iso_ts("2026-12-11T12:50:39Z"))
        self.assertEqual(mail_parse_date("Fri, 11 Dec 2026 12:50:39 +0000 (UTC)"), t)
        self.assertEqual(mail_parse_date("11-Dec-2026 07:50:39 -0500"), t)
        self.assertEqual(mail_decode_words("=?UTF-8?B?TVUgKzI=?= =?UTF-8?Q?:_Micron?="), "MU +2: Micron")

    def test_feeds_owner_guard(self):
        tmp = scratch("email_owner")
        ok, why = osa_owns_feeds(tmp)
        self.assertFalse(ok)
        self.assertIn("old_osa", why)
        json_io.atomic_write(tmp + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "old_osa"}\n')
        self.assertFalse(osa_owns_feeds(tmp)[0])
        json_io.atomic_write(tmp + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}\n')
        self.assertTrue(osa_owns_feeds(tmp)[0])
        self.assertEqual(osa_owns_feeds(tmp)[0], pc.read_feeds_owner(tmp).osa())
        json_io.atomic_write(tmp + "/etc/feeds_owner.json", '{"owner": "osa_v2"}\n')
        ok, why = osa_owns_feeds(tmp)
        self.assertFalse(ok)
        self.assertIn("old_osa", why)
        conn, why = open_imap(settings(), None)
        self.assertIsNone(conn)
        self.assertIn("no user / app_password", why)
        shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
