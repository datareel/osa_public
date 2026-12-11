# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news stack's email API (osa_news/mail.py, apis/email_imap.py; DEV twin of osa_prod
cpp/osa_managers/test_osa_news_email.py, 12/02/2026).

The MIME / header / date parts on built messages, the rules and their IMAP SEARCH criteria, and whole fetches from a
small IMAP4rev1 server on 127.0.0.1 (plain text: the API allows it only for 127.0.0.1 with plain_local_test). The
server records every command, so the tests check the mailbox is never changed (EXAMINE, BODY.PEEK, no STORE / SELECT /
MOVE / CREATE) unless DEV owns the mailbox (OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX=1 and the primary_download flag), and that
a message is downloaded once. Never touches ~/osa_data, a real mailbox or the network beyond 127.0.0.1.

    cd python/osa_news && python3 -m unittest tests.test_email
"""

import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import format_datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name>
from fakes import secrets, temp_data  # noqa: E402

from osa_news import apis, mail  # noqa: E402
from osa_news.apis.email_imap import EmailNews, dev_owns_mailbox  # noqa: E402
from osa_news.apis.framework import BASE_DEFAULTS, ApiError  # noqa: E402

NOW = datetime(2026, 12, 2, 15, 0, 0, tzinfo=timezone.utc)
CLEAN_ENV = ('OSA_GMAIL_USER', 'OSA_GMAIL_APP_PASSWORD', 'OSA_NEWS_ENV_FILE', 'OSA_NEWS_READ_ONLY',
             'OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX', 'OSA_FLAGS_DIR')


def message(subject, sender, text=None, html=None, when=NOW - timedelta(hours=1), msgid=None, list_id=None):
    if text is not None and html is not None:
        m = MIMEMultipart("alternative")
        m.attach(MIMEText(text, "plain", "utf-8"))
        m.attach(MIMEText(html, "html", "utf-8"))
    elif html is not None:
        m = MIMEText(html, "html", "utf-8")
    else:
        m = MIMEText(text or "", "plain", "utf-8")
    m["Subject"] = Header(subject, "utf-8") if any(ord(c) > 127 for c in subject) else subject
    m["From"] = sender
    m["To"] = "osa@example.com"
    m["Date"] = format_datetime(when.astimezone(timezone(timedelta(hours=-5))))
    m["Message-ID"] = msgid or "<%s@test.example>" % abs(hash((subject, sender)))
    if list_id:
        m["List-Id"] = list_id
    return m.as_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


class FakeIMAP:
    """IMAP4rev1, just enough for imaplib: CAPABILITY LOGIN EXAMINE SELECT SEARCH FETCH STORE LIST CREATE MOVE LOGOUT
    (anything else: BAD). One mailbox's messages for every name; MOVE takes them out of it. (prod's fake, with
    SELECT answering READ-WRITE: imaplib refuses a SELECT answered READ-ONLY.)"""

    def __init__(self, messages, user="osa@example.com", password="app-pass-1234"):
        self.messages = messages      # list of raw bytes, message n = messages[n-1]
        self.user, self.password = user, password
        self.commands = []
        self.folders = set()
        self.moved = []          # (raw, target)
        self.flags = {}          # raw -> set of flags
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.session, args=(c,), daemon=True).start()

    @staticmethod
    def header_of(raw):
        i = raw.find(b"\r\n\r\n")
        return raw[: i + 4]

    def search(self, args):
        words = re.findall(r'"[^"]*"|\S+', args)
        out = []
        for n, raw in enumerate(self.messages, 1):
            hdr = self.header_of(raw).decode("latin-1").lower()
            ok, i = True, 0
            while i < len(words):
                w = words[i].upper()
                if w == "SINCE":
                    i += 2
                    continue
                if w in ("FROM", "SUBJECT", "X-GM-RAW"):
                    v = words[i + 1].strip('"').lower()
                    if w == "X-GM-RAW":
                        v = v.split(":", 1)[-1]
                    field = {"FROM": "from:", "SUBJECT": "subject:"}.get(w)
                    lines = [l for l in hdr.split("\r\n") if field is None or l.startswith(field)]
                    if not any(v in l for l in lines):
                        ok = False
                    i += 2
                    continue
                i += 1
            if ok:
                out.append(n)
        return out

    def session(self, c):
        f = c.makefile("rb")
        c.sendall(b"* OK fake IMAP ready\r\n")
        authed = False
        while True:
            line = f.readline()
            if not line:
                break
            text = line.decode("latin-1").rstrip("\r\n")
            m = re.search(r"\{(\d+)\}$", text)          # a literal argument {n}
            while m:
                c.sendall(b"+ go ahead\r\n")
                text = text[: m.start()] + '"' + f.read(int(m.group(1))).decode("latin-1") + '"'
                text += f.readline().decode("latin-1").rstrip("\r\n")
                m = re.search(r"\{(\d+)\}$", text)
            tag, _, rest = text.partition(" ")
            cmd, _, args = rest.partition(" ")
            cmd = cmd.upper()
            self.commands.append(cmd + " " + (args if cmd != "LOGIN" else "***"))
            t = tag.encode()
            if cmd == "CAPABILITY":
                c.sendall(b"* CAPABILITY IMAP4rev1 MOVE\r\n" + t + b" OK done\r\n")
            elif cmd == "LOGIN":
                parts = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', args)
                vals = [a or b for a, b in parts]
                if vals == [self.user, self.password]:
                    authed = True
                    c.sendall(t + b" OK logged in\r\n")
                else:
                    c.sendall(t + b" NO [AUTHENTICATIONFAILED] Invalid credentials\r\n")
            elif cmd in ("EXAMINE", "SELECT") and authed:
                code = b"READ-ONLY" if cmd == "EXAMINE" else b"READ-WRITE"
                c.sendall(b"* %d EXISTS\r\n* 0 RECENT\r\n" % len(self.messages) + t + b" OK [" + code + b"] done\r\n")
            elif cmd == "SEARCH" and authed:
                nums = " ".join(str(n) for n in self.search(args))
                c.sendall(("* SEARCH %s\r\n" % nums).replace(" \r", "\r").encode() + t + b" OK done\r\n")
            elif cmd == "FETCH" and authed:
                n_s, _, what = args.partition(" ")
                ns = [int(x) for x in n_s.split(",")]
                out = b""
                for n in ns:
                    raw = self.messages[n - 1]
                    if "HEADER.FIELDS (MESSAGE-ID)" in what:
                        h = self.header_of(raw).decode("latin-1")
                        data = ("".join(l + "\r\n" for l in h.split("\r\n") if l.lower().startswith("message-id:"))
                                + "\r\n").encode()
                        item = b"BODY[HEADER.FIELDS (MESSAGE-ID)]"
                    elif "BODY.PEEK[HEADER]" in what:
                        data, item = self.header_of(raw), b"BODY[HEADER]"
                    elif "BODY.PEEK[]" in what:
                        data, item = raw, b"BODY[]"
                    elif "INTERNALDATE" in what:
                        out += b'* %d FETCH (INTERNALDATE "02-Dec-2026 14:00:00 +0000")\r\n' % n
                        continue
                    else:
                        out = None
                        break
                    out += b"* %d FETCH (%s {%d}\r\n" % (n, item, len(data)) + data + b")\r\n"
                c.sendall((out + t + b" OK done\r\n") if out is not None else t + b" BAD not in this fake\r\n")
            elif cmd == "STORE" and authed:
                nums, _, rest2 = args.partition(" ")
                for n in nums.split(","):
                    self.flags.setdefault(self.messages[int(n) - 1], set()).add(rest2.split("(")[-1].rstrip(")"))
                c.sendall(t + b" OK done\r\n")
            elif cmd == "LIST" and authed:
                name = re.findall(r'"([^"]*)"', args)[-1]
                out = b'* LIST (\\HasNoChildren) "/" "%s"\r\n' % name.encode() if name in self.folders else b""
                c.sendall(out + t + b" OK done\r\n")
            elif cmd == "CREATE" and authed:
                self.folders.add(args.strip('"'))
                c.sendall(t + b" OK done\r\n")
            elif cmd == "MOVE" and authed:
                nums, _, target = args.partition(" ")
                out = b""
                for n in sorted((int(n) for n in nums.split(",")), reverse=True):
                    self.moved.append((self.messages.pop(n - 1), target.strip('"')))
                    out += b"* %d EXPUNGE\r\n" % n
                c.sendall(out + t + b" OK done\r\n")
            elif cmd == "LOGOUT":
                c.sendall(b"* BYE bye\r\n" + t + b" OK done\r\n")
                break
            else:
                c.sendall(t + b" BAD not allowed here\r\n")
        c.close()


RULES = [
    {"name": "Briefing", "from": "alerts@briefing.example", "kind": "analyst"},
    {"name": "Wire alerts", "subject": "Press Release", "kind": "press_release"},
    {"name": "Macro letter", "from": "macro@letters.example", "symbols": ["SPY"], "publisher": "Macro Letter"},
    {"name": "Ignored", "from": "nobody@nowhere.example", "enabled": False},
    {"name": "No test"},
]


def parse(raw, rules=(), since=NOW.timestamp()):
    """What prod's `osa_news_apis_selftest email_parse` answers."""
    m = mail.parse_mail(raw)
    out = m.as_dict()
    out['cashtags'] = mail.mail_cashtags(m.subject + "\n" + m.text)
    rs = mail.mail_rules({'rules': list(rules)})
    out['matched'] = [r.name for r in rs if mail.mail_rule_matches(r, m)]
    out['criteria'] = [mail.mail_search_criteria(r, since) for r in rs]
    return out


class ParseTests(unittest.TestCase):
    def test_multipart_encoded_words_and_date(self):
        raw = message("Upgrade: $AAPL to Buy — price target €250", '"Briefing Desk" <Alerts@Briefing.example>',
                      text="Analyst raises (NASDAQ: AAPL) and $MSFT.\nSecond line.",
                      html="<p>ignored when there is text/plain</p>", msgid="<abc-1@briefing.example>")
        p = parse(raw, rules=RULES)
        self.assertEqual(p["subject"], "Upgrade: $AAPL to Buy — price target €250")
        self.assertEqual(p["from_name"], "Briefing Desk")
        self.assertEqual(p["from_addr"], "alerts@briefing.example")
        self.assertEqual(p["message_id"], "abc-1@briefing.example")
        self.assertEqual(p["ts"], (NOW - timedelta(hours=1)).timestamp())
        self.assertIn("Analyst raises (NASDAQ: AAPL) and $MSFT.", p["text"])
        self.assertNotIn("ignored", p["text"])
        self.assertEqual(p["cashtags"], ["AAPL", "MSFT"])
        self.assertEqual(p["matched"], ["Briefing"])
        self.assertEqual(p["criteria"][0], 'SINCE 2-Dec-2026 FROM "alerts@briefing.example"')
        self.assertEqual(p["criteria"][1], 'SINCE 2-Dec-2026 SUBJECT "Press Release"')
        self.assertEqual(len(p["criteria"]), 3)   # the disabled rule and the rule with no test are dropped

    def test_html_only_and_latin1_quoted_printable(self):
        html = ("<html><head><style>p{color:red}</style><title>t</title></head><body><p>Halt for <b>XYZ</b>"
                "&nbsp;&amp; more</p><script>var x=1;</script><div>line&nbsp;two</div></body></html>")
        p = parse(message("Trading halt", "Desk <desk@wire.example>", html=html))
        self.assertEqual(p["text"], "Halt for XYZ & more\nline two\n")
        raw2 = (b"From: =?iso-8859-1?Q?Andr=E9?= <andre@x.example>\r\nSubject: =?iso-8859-1?Q?caf=E9_news?= "
                b"=?utf-8?B?4oCU?= done\r\nDate: Tue, 2 Dec 2026 09:00:00 EST\r\n"
                b"Content-Type: text/plain; charset=\"iso-8859-1\"\r\nContent-Transfer-Encoding: quoted-printable\r\n"
                b"\r\nna=EFve soft=\r\nbreak\r\n")
        p2 = parse(raw2)
        self.assertEqual(p2["from_name"], "André")
        self.assertEqual(p2["subject"], "café news— done")
        self.assertEqual(p2["text"], "naïve softbreak\n")
        self.assertEqual(p2["ts"], datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(p2["message_id"], "")

    def test_dates(self):
        self.assertEqual(mail.mail_parse_date("02-Dec-2026 13:15:00 +0000"),
                         datetime(2026, 12, 2, 13, 15, tzinfo=timezone.utc).timestamp())
        self.assertEqual(mail.mail_parse_date("2 Dec 26 08:15 -0500 (EST)"),
                         datetime(2026, 12, 2, 13, 15, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(mail.mail_parse_date("yesterday"))
        self.assertIsNone(mail.mail_parse_date(""))

    def test_rule_tests_and_quoting(self):
        raw = message("Re: Fwd: Weekly macro", "Macro <macro@letters.example>", text="no tickers",
                      list_id="<macro.letters.example>")
        rules = [{"name": "re", "subject_regex": r"weekly\s+MACRO"}, {"name": "list", "list_id": "macro.letters"},
                 {"name": "both", "from": "macro@", "subject": "daily"},
                 {"name": "8bit", "subject": "café"}, {"name": "raw", "gmail_raw": "from:macro@letters.example"}]
        p = parse(raw, rules=rules)
        # a gmail_raw rule has no test here: Gmail's own search chose the message
        self.assertEqual(p["matched"], ["re", "list", "raw"])
        # a value that cannot be a quoted string: the rule searches SINCE only ('' here) and matches locally
        self.assertEqual(p["criteria"][3], "")
        self.assertEqual(p["criteria"][4], 'SINCE 2-Dec-2026 X-GM-RAW "from:macro@letters.example"')

    def test_senders_any_of(self):
        raw = message("$TQQQ Options Flow", "WSB <donotreply@wordpress.com>", text="x", list_id="<stockmarketloop.com>")
        rules = [{"name": "a", "senders": ["nobody@x.example", "list-id:stockmarketloop.com>"]},
                 {"name": "b", "senders": ["donotreply@wordpress.com"]},
                 {"name": "c", "senders": ["alerts@benzinga.com"]},
                 {"name": "d", "senders": ["x@a.example", "y@b.example", "list-id:z.example"]}]
        p = parse(raw, rules=rules)
        self.assertEqual(p["matched"], ["a", "b"])
        self.assertEqual(p["criteria"][1], 'SINCE 2-Dec-2026 FROM "donotreply@wordpress.com"')
        self.assertEqual(p["criteria"][3], 'SINCE 2-Dec-2026 (OR FROM "x@a.example" (OR FROM "y@b.example" '
                                           'HEADER List-Id "z.example"))')


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_data()
        self.msgs = [
            message("Upgrade: $AAPL to Buy", "Briefing <alerts@briefing.example>", text="Raised on services.",
                    msgid="<m1@briefing.example>"),
            message("Acme Corp Press Release: results", "Wire <news@wire.example>",
                    text="Acme Corp (NASDAQ: ACME) reported revenue.", msgid="<m2@wire.example>"),
            message("Unrelated", "Friend <friend@example.com>", text="$TSLA lunch?", msgid="<m3@example.com>"),
            message("Fed minutes recap", "Macro <macro@letters.example>", text="Rates steady.",
                    msgid="<m4@letters.example>"),
            message("Morning note", "Briefing <alerts@briefing.example>", text="No names today.",
                    msgid="<m5@briefing.example>"),
        ]
        self.srv = FakeIMAP(self.msgs)
        self.env = mock.patch.dict(os.environ, {})
        self.env.start()
        for k in CLEAN_ENV:
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        self.srv.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def api(self, password="app-pass-1234", **settings):
        s = dict(BASE_DEFAULTS, **EmailNews.DEFAULTS)
        s.update({"enabled": True, "host": "127.0.0.1", "port": self.srv.port, "plain_local_test": True,
                  "rules": RULES, "timeout_sec": 10})
        s.update(settings)
        return EmailNews(settings=s, secrets=secrets(OSA_GMAIL_USER="osa@example.com", OSA_GMAIL_APP_PASSWORD=password),
                         data=self.tmp, clock=lambda: NOW)

    def fetch(self, password="app-pass-1234", **settings):
        return self.api(password, **settings).fetch()

    def own(self):
        os.environ["OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX"] = "1"

    def verbs(self):
        return [c.split(" ")[0] for c in self.srv.commands]

    def assert_read_only(self):
        for bad in ("SELECT", "STORE", "EXPUNGE", "COPY", "MOVE", "CREATE", "UID"):
            self.assertNotIn(bad, self.verbs())
        for c in self.srv.commands:
            if c.startswith("FETCH") and "BODY" in c:
                self.assertIn("PEEK", c)

    def test_fetch_read_only_and_items(self):
        res = self.fetch()
        self.assertEqual(res.errors, [])
        items = {i["title"]: i for i in res.items}
        self.assertEqual(sorted(items), ["Acme Corp Press Release: results", "Fed minutes recap", "Upgrade: $AAPL to Buy"])
        a = items["Upgrade: $AAPL to Buy"]
        self.assertEqual(a["symbols"], ["AAPL"])
        self.assertEqual(a["api"], "email")
        self.assertEqual(a["kind"], "analyst")
        self.assertEqual(a["publisher"], "Briefing")
        self.assertEqual(a["time"], "2026-12-02T14:00:00Z")
        self.assertEqual(a["extra"]["email"], {"from": "alerts@briefing.example", "rule": "Briefing",
                                               "message_id": "m1@briefing.example"})
        self.assertEqual(items["Acme Corp Press Release: results"]["symbols"], ["ACME"])
        self.assertEqual(items["Acme Corp Press Release: results"]["kind"], "press_release")
        self.assertEqual(items["Fed minutes recap"]["symbols"], ["SPY"])
        self.assertEqual(items["Fed minutes recap"]["publisher"], "Macro Letter")
        self.assertIn("EXAMINE", self.verbs())
        self.assert_read_only()
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")], ['EXAMINE "INBOX"'])
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[]" in c], ["FETCH 5,4,2,1 (BODY.PEEK[])"])
        # DEV does not own the mailbox: its own spool, never prod's <news>/email
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "news", "email")))
        dev = os.path.join(self.tmp, "var", "osa_news_email_dev")
        self.assertEqual(len(os.listdir(os.path.join(dev, "spool", "2026-12-02"))), 4)
        with open(os.path.join(dev, "seen.json")) as f:
            seen = json.load(f)["seen"]
        self.assertEqual(sorted(seen), ["m1@briefing.example", "m2@wire.example", "m4@letters.example",
                                        "m5@briefing.example"])
        self.assertIsNone(seen["m5@briefing.example"]["item"])
        # the next poll: one batched Message-ID fetch, no download, the same items again
        self.srv.commands.clear()
        res2 = self.fetch()
        self.assertEqual(res2.errors, [])
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[]" in c], [])
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[HEADER]" in c], [])
        self.assertEqual(sorted(i["id"] for i in res2.items), sorted(i["id"] for i in res.items))

    def test_rule_mailboxes(self):
        rules = [dict(RULES[0], mailbox="Benzinga_Alerts"), dict(RULES[1], mailbox="Wallstreet Bets"), RULES[2]]
        self.assertEqual(self.fetch(rules=rules).errors, [])
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")],
                         ['EXAMINE "Benzinga_Alerts"', 'EXAMINE "Wallstreet Bets"', 'EXAMINE "INBOX"'])

    def test_benzinga_format(self):
        body = ("BENZINGA Real-Time Alert SpaceX-Tesla Merger May Be Easy ( https://benzinga.com/markets/a/26/12/1/x ) "
                "Portfolios EV, Account: xxxx2000 Tickers TSLA ( https://benzinga.com/quote/TSLA ) "
                "SPCX ( https://benzinga.com/quote/SPCX ) Read more")
        self.srv.messages[:] = [
            message("TSLA +1: SpaceX-Tesla Merger May Be Easy", "Benzinga <alerts@benzinga.com>", text=body,
                    msgid="<b1@benzinga.com>"),
            message("PreMarket Summary On Your Watchlist, EV", "Benzinga <alerts@benzinga.com>", text=body,
                    msgid="<b2@benzinga.com>"),
        ]
        res = self.fetch(rules=[{"name": "Benzinga Alerts", "from": "alerts@benzinga.com", "format": "benzinga",
                                 "publisher": "Benzinga Alerts"}])
        self.assertEqual(res.errors, [])
        self.assertEqual(len(res.items), 1)
        i = res.items[0]
        self.assertEqual(i["title"], "SpaceX-Tesla Merger May Be Easy")
        self.assertEqual(i["symbols"], ["TSLA", "SPCX"])
        self.assertEqual(i["url"], "https://benzinga.com/markets/a/26/12/1/x")
        self.assertEqual(i["summary"], "")             # the alert names the reader's account: never stored
        self.assertNotIn("2000", json.dumps(i))

    def test_dev_never_changes_the_mailbox_by_default(self):
        # prod's settings (shared api_settings.json) ask to mark read and move: DEV still only reads
        res = self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertEqual(res.errors, [])
        self.assertEqual(len(res.items), 3)
        self.assert_read_only()
        self.assertEqual(len(self.srv.messages), 5)
        self.assertEqual(self.srv.flags, {})
        # the env flag but prod runs the primary download: still read only
        self.own()
        os.makedirs(os.path.join(self.tmp, "flags"))
        with open(os.path.join(self.tmp, "flags", "primary_download"), "w") as f:
            f.write("# who downloads\nosa_prod\n")
        self.srv.commands.clear()
        self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assert_read_only()
        self.assertEqual(len(self.srv.messages), 5)
        self.assertFalse(dev_owns_mailbox(self.tmp)[0])

    def test_owner_marks_read_and_moves_processed(self):
        self.own()
        os.makedirs(os.path.join(self.tmp, "flags"))
        with open(os.path.join(self.tmp, "flags", "primary_download"), "w") as f:
            f.write("osa_public\n")
        self.assertTrue(dev_owns_mailbox(self.tmp)[0])
        res = self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertEqual(res.errors, [])
        self.assertEqual(len(res.items), 3)
        cmds = self.srv.commands
        self.assertIn('SELECT "INBOX"', cmds)
        self.assertNotIn("EXAMINE", " ".join(cmds))
        stores = [c for c in cmds if c.startswith("STORE")]
        self.assertEqual(len(stores), 1)
        self.assertIn("+FLAGS.SILENT (\\Seen)", stores[0])
        self.assertIn('CREATE "OSA/processed_news"', cmds)
        # the 4 messages a rule took (m5 too: processed, no symbol) moved; the unrelated m3 stays, unread
        self.assertEqual(sorted(t for _, t in self.srv.moved), ["OSA/processed_news"] * 4)
        self.assertEqual(len(self.srv.messages), 1)
        self.assertIn(b"m3@example.com", self.srv.messages[0])
        self.assertNotIn(self.srv.messages[0], self.srv.flags)
        for raw, _ in self.srv.moved:
            self.assertEqual(self.srv.flags[raw], {"\\Seen"})
        # the owner keeps prod's spool folder
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "news", "email", "seen.json")))
        # the next poll: nothing left to move, the folder is not created again
        self.srv.commands.clear()
        self.assertEqual(self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news").errors, [])
        self.assertEqual([c for c in self.srv.commands if c.split(" ")[0] in ("STORE", "MOVE", "CREATE")], [])

    def test_read_only_check_never_changes(self):
        self.own()
        os.environ["OSA_NEWS_READ_ONLY"] = "1"
        res = self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertEqual(len(res.items), 3)
        self.assert_read_only()
        self.assertEqual(len(self.srv.messages), 5)

    def test_burst_of_hundreds(self):
        self.own()
        self.srv.messages[:] = [message("Upgrade: $T%s to Buy" % chr(65 + i % 26) + str(i),
                                        "Briefing <alerts@briefing.example>", text="x",
                                        msgid="<burst%d@briefing.example>" % i) for i in range(260)]
        res = self.fetch(rules=[RULES[0]], mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertEqual(res.errors, [])
        self.assertEqual(len(self.srv.moved), 260)
        self.assertEqual(len([c for c in self.srv.commands if "BODY.PEEK[]" in c]), 6)    # 50 a FETCH
        self.assertEqual(len([c for c in self.srv.commands if "MESSAGE-ID" in c]), 2)     # 200 a FETCH
        self.assertEqual(len([c for c in self.srv.commands if c.startswith("MOVE")]), 1)

    def test_max_messages_cap(self):
        self.srv.messages[:] = [message("Upgrade: $AB%s to Buy" % chr(65 + i), "Briefing <alerts@briefing.example>",
                                        text="x", msgid="<cap%d@briefing.example>" % i) for i in range(5)]
        res = self.fetch(rules=[RULES[0]], max_messages=2)
        self.assertEqual(len(res.items), 2)
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[]" in c], ["FETCH 5,4 (BODY.PEEK[])"])
        self.srv.commands.clear()
        res = self.fetch(rules=[RULES[0]], max_messages=2)              # the next poll: the next two, plus the seen
        self.assertEqual(len(res.items), 4)
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[]" in c], ["FETCH 3,2 (BODY.PEEK[])"])

    def test_inbox_screen(self):
        self.assertEqual(self.fetch(rules=[dict(RULES[0], mailbox="Benzinga_Alerts")]).errors, [])
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")],
                         ['EXAMINE "Benzinga_Alerts"', 'EXAMINE "INBOX"'])
        self.srv.commands.clear()
        self.fetch(rules=[dict(RULES[0], mailbox="Benzinga_Alerts")], screen_inbox=False)
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")], ['EXAMINE "Benzinga_Alerts"'])

    def test_login_refused_and_password_redacted(self):
        with self.assertRaises(ApiError) as cm:
            self.fetch(password="wrong pass 9876")
        self.assertIn("login refused", str(cm.exception))
        self.assertNotIn("wrong", str(cm.exception))
        self.assertNotIn("LOGIN osa", "\n".join(self.srv.commands))

    def test_plain_only_on_loopback(self):
        # 127.0.0.2 is not 127.0.0.1 / localhost: TLS (refused here), never plain text, never a login
        with self.assertRaises(ApiError):
            self.fetch(host="127.0.0.2", timeout_sec=2)
        self.assertNotIn("LOGIN", self.verbs())

    def test_availability_and_registry(self):
        data = temp_data()
        try:
            a = apis.get("email", data=data, secrets=secrets())
            self.assertEqual(a.available(), "disabled in its api_settings.json")
            self.assertEqual(a.KIND, "market_wide")
            s = dict(a.settings, enabled=True)
            self.assertEqual(EmailNews(settings=s, secrets=secrets(), data=data).available(),
                             "no key (OSA_GMAIL_USER, OSA_GMAIL_APP_PASSWORD)")
            b = EmailNews(settings=s, secrets=secrets(OSA_GMAIL_USER="u", OSA_GMAIL_APP_PASSWORD="p"), data=data)
            self.assertTrue(b.available().startswith("no rules"), b.available())
            self.assertEqual(apis.NEWS_API_NAMES[-1], "email")
            # plain_local_test cannot come from the settings file
            os.makedirs(os.path.join(data, "news", "email"))
            with open(os.path.join(data, "news", "email", "api_settings.json"), "w") as f:
                json.dump({"plain_local_test": True, "rules": RULES}, f)
            self.assertNotIn("plain_local_test", apis.get("email", data=data).settings)
        finally:
            shutil.rmtree(data, ignore_errors=True)


class EmailRulesTests(unittest.TestCase):
    FILTERS = ('version="9"\nlogging="yes"\n'
               'name="OSA"\nenabled="yes"\ntype="17"\naction="Move to folder"\n'
               'actionValue="imap://someone@imap.gmail.com/OSA"\ncondition="OR (subject,contains,OSA PROD)"\n'
               'name="Wellstreet Bets"\nenabled="yes"\ntype="465"\naction="Move to folder"\n'
               'actionValue="imap://someone@imap.gmail.com/Wallstreet%20Bets"\n'
               'condition="OR (all addresses,contains,donotreply@wordpress.com) OR (\\"list-id\\",contains,stockmarketloop.com>)"\n'
               'name="Off"\nenabled="no"\ntype="17"\naction="Move to folder"\n'
               'actionValue="imap://someone@imap.gmail.com/Off"\ncondition="OR (from,contains,off.example)"\n'
               'name="Local"\nenabled="yes"\ntype="17"\naction="Move to folder"\n'
               'actionValue="mailbox://nobody@Local%20Folders/x"\ncondition="AND (from,contains,bank.example)"\n')
    WSB = {"name": "Wellstreet Bets", "mailbox": "Wallstreet Bets",
           "senders": ["donotreply@wordpress.com", "list-id:stockmarketloop.com>"]}

    def setUp(self):
        self.tmp = temp_data()
        self.env = mock.patch.dict(os.environ, {"OSA_DATA": self.tmp, "OSAvar": os.path.join(self.tmp, "var")})
        self.env.start()
        for k in CLEAN_ENV + ("OSA_CORE_MAIN_DATA", "OSAdata"):
            os.environ.pop(k, None)
        self.tb = os.path.join(self.tmp, "msgFilterRules.dat")
        with open(self.tb, "w") as f:
            f.write(self.FILTERS)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_compile(self):
        from osa_news.email_rules import compile_rules
        rules, notes = compile_rules(self.FILTERS)
        self.assertEqual(rules, [self.WSB])
        self.assertTrue(any(n.startswith("OSA: not senders") for n in notes), notes)
        rules, notes = compile_rules(self.FILTERS, ["Local"])
        self.assertEqual(rules, [])
        self.assertEqual(notes, ["Local: not a folder of the Gmail account"])

    def test_default_filters_file(self):
        from osa_news.email_rules import default_filters_file
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".thunderbird"))
        self.assertEqual(default_filters_file(home), "")
        with open(os.path.join(home, ".thunderbird", "profiles.ini"), "w") as f:
            f.write("[Profile0]\nName=default\nIsRelative=1\nPath=abcd.default\nDefault=1\n")
        self.assertEqual(default_filters_file(home), os.path.join(home, ".thunderbird", "abcd.default", "ImapMail",
                                                                  "imap.gmail.com", "msgFilterRules.dat"))

    def cli(self, *args):
        import contextlib
        import io
        from osa_news import cli
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["email-rules", "--filters", self.tb] + list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_cli_dry_run_and_apply_only_when_dev_owns(self):
        rc, out, err = self.cli()
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), [self.WSB])
        self.assertIn("OSA: not senders", err)
        cfg = os.path.join(self.tmp, "news", "email", "api_settings.json")
        os.makedirs(os.path.dirname(cfg))
        prod = {"enabled": True, "rules": [{"name": "Wellstreet Bets", "mailbox": "old", "publisher": "WSB",
                                            "body_tickers": False}]}
        with open(cfg, "w") as f:
            json.dump(prod, f)
        # prod's settings file: DEV does not write it
        rc, out, err = self.cli("--apply")
        self.assertEqual(rc, 1)
        self.assertIn("not written", err)
        with open(cfg) as f:
            self.assertEqual(json.load(f), prod)
        # DEV owns the mailbox: --apply keeps a rule's own fields and takes the filter's senders and folder
        os.environ["OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX"] = "1"
        rc, out, err = self.cli("--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("1 rules updated, 0 added", out)
        with open(cfg) as f:
            doc = json.load(f)
        self.assertTrue(doc["enabled"])
        self.assertEqual(doc["rules"], [{"name": "Wellstreet Bets", "mailbox": "Wallstreet Bets", "publisher": "WSB",
                                         "body_tickers": False, "senders": self.WSB["senders"]}])


class SpoolTests(unittest.TestCase):
    def test_files_are_owner_only(self):
        """W3 (follow-up review): the spool and seen.json are 0600 from the start, the day folder 0700, whatever the
        umask; a leftover temp file of the same name is replaced, never written through."""
        d = tempfile.mkdtemp(prefix="osa_email_spool_")
        old_mask = os.umask(0o022)
        try:
            sp = mail.MailSpool(d, keep_days=30, clock=lambda: NOW)
            path = sp.spool("m@x", b"raw m", NOW.timestamp())
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
            sp.mark("m@x", NOW.timestamp(), None)
            sp.save()
            self.assertEqual(os.stat(os.path.join(d, "seen.json")).st_mode & 0o777, 0o600)
            target = os.path.join(d, "elsewhere")
            os.symlink(target, os.path.join(d, "x.eml.tmp.%d" % os.getpid()))
            self.assertTrue(mail._write_atomic(os.path.join(d, "x.eml"), b"y"))
            self.assertFalse(os.path.exists(target))
            self.assertEqual(os.stat(os.path.join(d, "x.eml")).st_mode & 0o777, 0o600)
        finally:
            os.umask(old_mask)
            shutil.rmtree(d, ignore_errors=True)

    def test_prune_and_keep_days(self):
        d = tempfile.mkdtemp(prefix="osa_email_spool_")
        try:
            sp = mail.MailSpool(d, keep_days=30, clock=lambda: NOW)
            old = (NOW - timedelta(days=40)).timestamp()
            sp.spool("a@x", b"raw a", old)
            sp.spool("b@x", b"raw b", NOW.timestamp())
            self.assertEqual(sp.spool("b@x", b"other", NOW.timestamp()), sp.spool("b@x", b"raw b", NOW.timestamp()))
            sp.mark("a@x", old, None)
            sp.mark("b@x", NOW.timestamp(), {"id": "x"})
            sp.save()
            self.assertEqual(sp.prune(), 1)
            again = mail.MailSpool(d, keep_days=30, clock=lambda: NOW)
            self.assertFalse(again.seen("a@x"))
            self.assertEqual(again.item("b@x"), {"id": "x"})
            self.assertEqual(os.listdir(os.path.join(d, "spool")), ["2026-12-02"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
