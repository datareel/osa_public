#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# test_osa_news_email.py - the news stack's email API (news_email.h, news_apis.cpp Email; 12/02/2026)
#
#   python3 cpp/osa_managers/test_osa_news_email.py        (needs cpp/bin/osa_news_apis_selftest)
#
# The MIME / header / date parts on built messages, the rules and their IMAP SEARCH criteria, and whole fetches from a
# small IMAP4rev1 server on 127.0.0.1 (plain text: the API allows it only for 127.0.0.1 with plain_local_test). The
# server records every command, so the tests check the mailbox is never changed (EXAMINE, BODY.PEEK, no STORE /
# SELECT / EXPUNGE / COPY) and that a message is downloaded once. Never touches ~/osa_data or a real mailbox.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import format_datetime
from datetime import datetime, timezone, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.path.join(REPO, "cpp", "bin", "osa_news_apis_selftest")
NOW = datetime(2026, 12, 2, 15, 0, 0, tzinfo=timezone.utc)


def driver(cmd, req, env=None):
    e = dict(os.environ)
    for k in ("OSA_GMAIL_USER", "OSA_GMAIL_APP_PASSWORD", "OSA_NEWS_ENV_FILE", "OSA_NEWS_READ_ONLY"):
        e.pop(k, None)
    e.update(env or {})
    p = subprocess.run([BIN, cmd], input=json.dumps(req), capture_output=True, text=True, env=e, timeout=60)
    if p.returncode != 0:
        raise AssertionError("driver %s failed: %s" % (cmd, p.stderr))
    return json.loads(p.stdout)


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
    """IMAP4rev1, just enough for gxsIMAPClient: CAPABILITY LOGIN EXAMINE SELECT SEARCH FETCH STORE LIST CREATE MOVE
    LOGOUT (anything else: BAD). One mailbox's messages for every name; MOVE takes them out of it."""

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
            # a literal argument {n}: read it (LOGIN with a literal password)
            m = re.search(r"\{(\d+)\}$", text)
            while m:
                c.sendall(b"+ go ahead\r\n")
                text = text[: m.start()] + '"' + f.read(int(m.group(1))).decode("latin-1") + '"'
                rest = f.readline().decode("latin-1").rstrip("\r\n")
                text += rest
                m = re.search(r"\{(\d+)\}$", text)
            tag, _, rest = text.partition(" ")
            cmd, _, args = rest.partition(" ")
            cmd = cmd.upper()
            self.commands.append(cmd + " " + (args if cmd != "LOGIN" else "***"))
            if cmd == "CAPABILITY":
                c.sendall(b"* CAPABILITY IMAP4rev1 MOVE\r\n" + tag.encode() + b" OK done\r\n")
            elif cmd == "LOGIN":
                parts = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', args)
                vals = [a or b for a, b in parts]
                if vals == [self.user, self.password]:
                    authed = True
                    c.sendall(tag.encode() + b" OK logged in\r\n")
                else:
                    c.sendall(tag.encode() + b" NO [AUTHENTICATIONFAILED] Invalid credentials\r\n")
            elif cmd in ("EXAMINE", "SELECT") and authed:
                c.sendall(b"* %d EXISTS\r\n* 0 RECENT\r\n" % len(self.messages) + tag.encode() + b" OK [READ-ONLY] done\r\n")
            elif cmd == "SEARCH" and authed:
                nums = " ".join(str(n) for n in self.search(args))
                c.sendall(("* SEARCH %s\r\n" % nums).replace(" \r", "\r").encode() + tag.encode() + b" OK done\r\n")
            elif cmd == "FETCH" and authed:
                n_s, _, what = args.partition(" ")
                if "HEADER.FIELDS (MESSAGE-ID)" in what:
                    out = b""
                    for n in (int(x) for x in n_s.split(",")):
                        h = self.header_of(self.messages[n - 1]).decode("latin-1")
                        mid = "".join(l + "\r\n" for l in h.split("\r\n") if l.lower().startswith("message-id:")) + "\r\n"
                        out += b"* %d FETCH (BODY[HEADER.FIELDS (MESSAGE-ID)] {%d}\r\n" % (n, len(mid)) + mid.encode() + b")\r\n"
                    c.sendall(out + tag.encode() + b" OK done\r\n")
                    continue
                if "," in n_s and "BODY.PEEK[]" in what:
                    out = b""
                    for n in (int(x) for x in n_s.split(",")):
                        raw = self.messages[n - 1]
                        out += b"* %d FETCH (BODY[] {%d}\r\n" % (n, len(raw)) + raw + b")\r\n"
                    c.sendall(out + tag.encode() + b" OK done\r\n")
                    continue
                n = int(n_s)
                raw = self.messages[n - 1]
                if "BODY.PEEK[HEADER]" in what and "INTERNALDATE" not in what:
                    data = self.header_of(raw)
                    item = b"BODY[HEADER]"
                elif "BODY.PEEK[]" in what:
                    data = raw
                    item = b"BODY[]"
                elif "INTERNALDATE" in what:
                    c.sendall(b'* %d FETCH (INTERNALDATE "02-Dec-2026 14:00:00 +0000")\r\n' % n + tag.encode() + b" OK done\r\n")
                    continue
                else:
                    c.sendall(tag.encode() + b" BAD not in this fake\r\n")
                    continue
                c.sendall(b"* %d FETCH (%s {%d}\r\n" % (n, item, len(data)) + data + b")\r\n" + tag.encode() + b" OK done\r\n")
            elif cmd == "STORE" and authed:
                nums, _, rest2 = args.partition(" ")
                for n in nums.split(","):
                    self.flags.setdefault(self.messages[int(n) - 1], set()).add(rest2.split("(")[-1].rstrip(")"))
                c.sendall(tag.encode() + b" OK done\r\n")
            elif cmd == "LIST" and authed:
                name = re.findall(r'"([^"]*)"', args)[-1]
                out = b'* LIST (\\HasNoChildren) "/" "%s"\r\n' % name.encode() if name in self.folders else b""
                c.sendall(out + tag.encode() + b" OK done\r\n")
            elif cmd == "CREATE" and authed:
                self.folders.add(args.strip('"'))
                c.sendall(tag.encode() + b" OK done\r\n")
            elif cmd == "MOVE" and authed:
                nums, _, target = args.partition(" ")
                ns = sorted((int(n) for n in nums.split(",")), reverse=True)
                out = b""
                for n in ns:
                    self.moved.append((self.messages.pop(n - 1), target.strip('"')))
                    out += b"* %d EXPUNGE\r\n" % n
                c.sendall(out + tag.encode() + b" OK done\r\n")
            elif cmd == "LOGOUT":
                c.sendall(b"* BYE bye\r\n" + tag.encode() + b" OK done\r\n")
                break
            else:
                c.sendall(tag.encode() + b" BAD not allowed here\r\n")
        c.close()


RULES = [
    {"name": "Briefing", "from": "alerts@briefing.example", "kind": "analyst"},
    {"name": "Wire alerts", "subject": "Press Release", "kind": "press_release"},
    {"name": "Macro letter", "from": "macro@letters.example", "symbols": ["SPY"], "publisher": "Macro Letter"},
    {"name": "Ignored", "from": "nobody@nowhere.example", "enabled": False},
    {"name": "No test"},
]


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="osa_email_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def parse(self, raw, **req):
        path = os.path.join(self.tmp, "m.eml")
        with open(path, "wb") as f:
            f.write(raw)
        req["file"] = path
        return driver("email_parse", req)

    def test_multipart_encoded_words_and_date(self):
        raw = message("Upgrade: $AAPL to Buy — price target €250", '"Briefing Desk" <Alerts@Briefing.example>',
                      text="Analyst raises (NASDAQ: AAPL) and $MSFT.\nSecond line.",
                      html="<p>ignored when there is text/plain</p>", msgid="<abc-1@briefing.example>")
        p = self.parse(raw, rules=RULES, since=NOW.timestamp())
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
        raw = message("Trading halt", "Desk <desk@wire.example>", html=html)
        p = self.parse(raw)
        self.assertEqual(p["text"], "Halt for XYZ & more\nline two\n")
        raw2 = (b"From: =?iso-8859-1?Q?Andr=E9?= <andre@x.example>\r\nSubject: =?iso-8859-1?Q?caf=E9_news?= "
                b"=?utf-8?B?4oCU?= done\r\nDate: Tue, 2 Dec 2026 09:00:00 EST\r\n"
                b"Content-Type: text/plain; charset=\"iso-8859-1\"\r\nContent-Transfer-Encoding: quoted-printable\r\n"
                b"\r\nna=EFve soft=\r\nbreak\r\n")
        p2 = self.parse(raw2)
        self.assertEqual(p2["from_name"], "André")
        self.assertEqual(p2["subject"], "café news— done")
        self.assertEqual(p2["text"], "naïve softbreak\n")
        self.assertEqual(p2["ts"], datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(p2["message_id"], "")

    def test_rule_tests_and_quoting(self):
        raw = message("Re: Fwd: Weekly macro", "Macro <macro@letters.example>", text="no tickers",
                      list_id="<macro.letters.example>")
        rules = [{"name": "re", "subject_regex": r"weekly\s+MACRO"}, {"name": "list", "list_id": "macro.letters"},
                 {"name": "both", "from": "macro@", "subject": "daily"},
                 {"name": "8bit", "subject": "café"}, {"name": "raw", "gmail_raw": "from:macro@letters.example"}]
        p = self.parse(raw, rules=rules, since=NOW.timestamp())
        # a gmail_raw rule has no test here: Gmail's own search chose the message
        self.assertEqual(p["matched"], ["re", "list", "raw"])
        # a value that cannot be a quoted string: the rule searches SINCE only ('' here) and matches locally
        self.assertEqual(p["criteria"][3], "")
        self.assertEqual(p["criteria"][4], 'SINCE 2-Dec-2026 X-GM-RAW "from:macro@letters.example"')


class SendersAndFiltersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="osa_email_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_senders_any_of(self):
        path = os.path.join(self.tmp, "m.eml")
        with open(path, "wb") as f:
            f.write(message("$TQQQ Options Flow", "WSB <donotreply@wordpress.com>", text="x",
                            list_id="<stockmarketloop.com>"))
        rules = [{"name": "a", "senders": ["nobody@x.example", "list-id:stockmarketloop.com>"]},
                 {"name": "b", "senders": ["donotreply@wordpress.com"]},
                 {"name": "c", "senders": ["alerts@benzinga.com"]},
                 {"name": "d", "senders": ["x@a.example", "y@b.example", "list-id:z.example"]}]
        p = driver("email_parse", {"file": path, "rules": rules, "since": NOW.timestamp()})
        self.assertEqual(p["matched"], ["a", "b"])
        self.assertEqual(p["criteria"][1], 'SINCE 2-Dec-2026 FROM "donotreply@wordpress.com"')
        self.assertEqual(p["criteria"][3], 'SINCE 2-Dec-2026 (OR FROM "x@a.example" (OR FROM "y@b.example" '
                                           'HEADER List-Id "z.example"))')

    def test_email_rules_from_thunderbird(self):
        tb = os.path.join(self.tmp, "msgFilterRules.dat")
        with open(tb, "w") as f:
            f.write('version="9"\nlogging="yes"\n'
                    'name="OSA"\nenabled="yes"\ntype="17"\naction="Move to folder"\n'
                    'actionValue="imap://user@imap.gmail.com/OSA"\ncondition="OR (subject,contains,OSA PROD)"\n'
                    'name="Wellstreet Bets"\nenabled="yes"\ntype="465"\naction="Move to folder"\n'
                    'actionValue="imap://user@imap.gmail.com/Wallstreet%20Bets"\n'
                    'condition="OR (all addresses,contains,donotreply@wordpress.com) OR (\\"list-id\\",contains,stockmarketloop.com>)"\n'
                    'name="Off"\nenabled="no"\ntype="17"\naction="Move to folder"\n'
                    'actionValue="imap://user@imap.gmail.com/Off"\ncondition="OR (from,contains,off.example)"\n'
                    'name="Local"\nenabled="yes"\ntype="17"\naction="Move to folder"\n'
                    'actionValue="mailbox://nobody@Local%20Folders/x"\ncondition="AND (from,contains,bank.example)"\n')
        hot = os.path.join(REPO, "cpp", "bin", "osa_news_hot")
        env = dict(os.environ, OSA_DATA=self.tmp)
        p = subprocess.run([hot, "email-rules", "--filters", tb], capture_output=True, text=True, env=env, check=True)
        self.assertEqual(json.loads(p.stdout), [{"name": "Wellstreet Bets", "mailbox": "Wallstreet Bets",
                                                 "senders": ["donotreply@wordpress.com", "list-id:stockmarketloop.com>"]}])
        self.assertIn("OSA: not senders", p.stderr)
        # --apply keeps a rule's own fields and takes the filter's senders and folder
        os.makedirs(os.path.join(self.tmp, "news", "email"))
        cfg = os.path.join(self.tmp, "news", "email", "api_settings.json")
        with open(cfg, "w") as f:
            json.dump({"enabled": True, "rules": [{"name": "Wellstreet Bets", "mailbox": "old", "publisher": "WSB",
                                                   "body_tickers": False}]}, f)
        subprocess.run([hot, "email-rules", "--filters", tb, "--apply"], capture_output=True, text=True, env=env, check=True)
        with open(cfg) as f:
            doc = json.load(f)
        self.assertTrue(doc["enabled"])
        self.assertEqual(doc["rules"], [{"name": "Wellstreet Bets", "mailbox": "Wallstreet Bets", "publisher": "WSB",
                                         "body_tickers": False,
                                         "senders": ["donotreply@wordpress.com", "list-id:stockmarketloop.com>"]}])


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="osa_email_test_")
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

    def tearDown(self):
        self.srv.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fetch(self, password="app-pass-1234", **settings):
        s = {"enabled": True, "host": "127.0.0.1", "port": self.srv.port, "plain_local_test": True, "rules": RULES,
             "timeout_sec": 10}
        s.update(settings)
        env = {"OSA_GMAIL_USER": "osa@example.com", "OSA_GMAIL_APP_PASSWORD": password}
        return driver("fetch", {"api": "email", "data": self.tmp, "settings": s, "fake_now": NOW.timestamp()}, env)

    def items(self, out):
        return {json.loads(i)["title"]: json.loads(i) for i in out["items"]}

    def test_fetch_read_only_and_items(self):
        out = self.fetch()
        self.assertIsNone(out["error"], out)
        self.assertEqual(out["available"], "")
        items = self.items(out)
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
        verbs = [c.split(" ")[0] for c in self.srv.commands]
        self.assertIn("EXAMINE", verbs)
        for bad in ("SELECT", "STORE", "EXPUNGE", "COPY", "MOVE", "UID"):
            self.assertNotIn(bad, verbs)
        for c in self.srv.commands:
            if c.startswith("FETCH"):
                self.assertIn("PEEK", c)
        # 4 messages matched a rule (m3 did not): each downloaded once; m5 has no symbol, so no item, but spooled
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")], ['EXAMINE "INBOX"'])
        bodies = [c for c in self.srv.commands if "BODY.PEEK[]" in c]
        self.assertEqual(bodies, ["FETCH 5,4,2,1 (BODY.PEEK[])"])   # one batched download
        spool = os.path.join(self.tmp, "news", "email", "spool", "2026-12-02")
        self.assertEqual(len(os.listdir(spool)), 4)
        with open(os.path.join(self.tmp, "news", "email", "seen.json")) as f:
            seen = json.load(f)["seen"]
        self.assertEqual(sorted(seen), ["m1@briefing.example", "m2@wire.example", "m4@letters.example",
                                        "m5@briefing.example"])
        self.assertIsNone(seen["m5@briefing.example"]["item"])

        # the next poll: headers only, the same items again (the store merges them: nothing new)
        self.srv.commands.clear()
        out2 = self.fetch()
        self.assertIsNone(out2["error"], out2)
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[]" in c], [])
        self.assertEqual([c for c in self.srv.commands if "BODY.PEEK[HEADER]" in c], [])   # one batched Message-ID fetch
        self.assertEqual(sorted(json.loads(i)["id"] for i in out2["items"]),
                         sorted(json.loads(i)["id"] for i in out["items"]))

    def test_rule_mailboxes(self):
        rules = [dict(RULES[0], mailbox="Benzinga_Alerts"), dict(RULES[1], mailbox="Wallstreet Bets"), RULES[2]]
        out = self.fetch(rules=rules)
        self.assertIsNone(out["error"], out)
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
        out = self.fetch(rules=[{"name": "Benzinga Alerts", "from": "alerts@benzinga.com", "format": "benzinga",
                                 "publisher": "Benzinga Alerts"}])
        self.assertIsNone(out["error"], out)
        self.assertEqual(len(out["items"]), 1)
        i = json.loads(out["items"][0])
        self.assertEqual(i["title"], "SpaceX-Tesla Merger May Be Easy")
        self.assertEqual(i["symbols"], ["TSLA", "SPCX"])
        self.assertEqual(i["url"], "https://benzinga.com/markets/a/26/12/1/x")
        self.assertEqual(i["summary"], "")             # the alert names the reader's account: never stored
        self.assertNotIn("2000", json.dumps(i))

    def test_mark_read_and_move_processed(self):
        out = self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertIsNone(out["error"], out)
        self.assertEqual(len(out["items"]), 3)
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
        # the next poll: nothing left to move, the folder is not created again
        self.srv.commands.clear()
        out2 = self.fetch(mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertIsNone(out2["error"], out2)
        self.assertEqual([c for c in self.srv.commands if c.split(" ")[0] in ("STORE", "MOVE", "CREATE")], [])

    def test_read_only_check_never_changes(self):
        s = {"enabled": True, "host": "127.0.0.1", "port": self.srv.port, "plain_local_test": True, "rules": RULES,
             "mark_seen": True, "processed_mailbox": "OSA/processed_news"}
        env = {"OSA_GMAIL_USER": "osa@example.com", "OSA_GMAIL_APP_PASSWORD": "app-pass-1234",
               "OSA_NEWS_READ_ONLY": "1"}
        out = driver("fetch", {"api": "email", "data": self.tmp, "settings": s}, env)
        self.assertIsNone(out["error"], out)
        self.assertEqual(len(out["items"]), 3)
        verbs = [c.split(" ")[0] for c in self.srv.commands]
        for bad in ("SELECT", "STORE", "MOVE", "CREATE"):
            self.assertNotIn(bad, verbs)
        self.assertEqual(len(self.srv.messages), 5)

    def test_burst_of_hundreds(self):
        self.srv.messages[:] = [message("Upgrade: $T%s to Buy" % chr(65 + i % 26) + str(i), "Briefing <alerts@briefing.example>",
                                        text="x", msgid="<burst%d@briefing.example>" % i) for i in range(260)]
        out = self.fetch(rules=[RULES[0]], mark_seen=True, processed_mailbox="OSA/processed_news")
        self.assertIsNone(out["error"], out)
        self.assertEqual(len(self.srv.moved), 260)
        self.assertEqual(len([c for c in self.srv.commands if "BODY.PEEK[]" in c]), 6)    # 50 a FETCH
        self.assertEqual(len([c for c in self.srv.commands if c.startswith("MOVE")]), 1)

    def test_inbox_screen(self):
        out = self.fetch(rules=[dict(RULES[0], mailbox="Benzinga_Alerts")])
        self.assertIsNone(out["error"], out)
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")],
                         ['EXAMINE "Benzinga_Alerts"', 'EXAMINE "INBOX"'])
        self.srv.commands.clear()
        self.fetch(rules=[dict(RULES[0], mailbox="Benzinga_Alerts")], screen_inbox=False)
        self.assertEqual([c for c in self.srv.commands if c.startswith("EXAMINE")], ['EXAMINE "Benzinga_Alerts"'])

    def test_login_refused_and_password_redacted(self):
        out = self.fetch(password="wrong-pass-9876")
        self.assertIsNotNone(out["error"])
        self.assertIn("login refused", out["error"])
        self.assertNotIn("wrong-pass-9876", json.dumps(out))
        self.assertNotIn("LOGIN osa", "\n".join(self.srv.commands))

    def test_plain_only_on_loopback_and_availability(self):
        out = self.fetch(host="localhost.example", plain_local_test=True, port=1)
        self.assertIsNotNone(out["error"])   # TLS to a name that does not resolve: refused, never plain text
        av = driver("available", {"api": "email", "data": self.tmp})
        self.assertEqual(av["available"], "disabled in its api_settings.json")
        self.assertEqual(av["kind"], "market_wide")
        av = driver("available", {"api": "email", "data": self.tmp, "settings": {"enabled": True}})
        self.assertEqual(av["available"], "no key (OSA_GMAIL_USER, OSA_GMAIL_APP_PASSWORD)")
        av = driver("available", {"api": "email", "data": self.tmp, "settings": {"enabled": True}},
                    {"OSA_GMAIL_USER": "u", "OSA_GMAIL_APP_PASSWORD": "p"})
        self.assertTrue(av["available"].startswith("no rules"), av)

    def test_names_has_email_last(self):
        p = subprocess.run([BIN, "names"], capture_output=True, text=True, check=True)
        self.assertEqual(p.stdout.split()[-1], "email")


if __name__ == "__main__":
    if not os.access(BIN, os.X_OK):
        sys.exit("ERROR - %s is not built (cmake --build cpp/build --target osa_news_apis_selftest)" % BIN)
    unittest.main(verbosity=2)
