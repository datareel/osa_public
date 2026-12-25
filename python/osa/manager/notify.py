# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""notify: the delivery of reports (push and mail). The engine holds no push or mail key and makes no network call of
its own; it hands each message to the senders the owner names in $OSA_PUBLIC_DATA/etc/notify.json:

  {"schema": "notify/1",
   "push": ["/abs/path/to/push_sender"],
   "mail": ["/abs/path/to/mail_sender"],
   "trade_report": true,
   "alerts_push": false}

"alerts_push" is the switch of the FAIL alerts' phone pushes (osa/manager/alert_push.py, `osa alerts push`): false
when missing. In the twin those pushes go to the outbox too (kind "alert_push"), never to a network.
Loaded strictly (unknown keys, credential-like keys, a relative program path or a wrong kind refuse the whole file:
nothing is sent and the reason is reported). No file = not configured. Exit codes as the senders': 0 sent, 1 not
sent, 2 not configured / off.

The public twin makes no network call and starts no process: OutboxSender appends each message as one JSON line to
$OSA_PUBLIC_DATA/var/notify_outbox.jsonl, for any delivery program the user runs on their own. The configured
sender programs are checked and reported but never run here. Tests use FakeSender."""
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io

OUTBOX = "var/notify_outbox.jsonl"


def _credential_key(k):
    k = k.lower()
    return any(w in k for w in ("key", "secret", "token", "password", "passwd", "user"))


@dataclass
class NotifyConfig:
    push: list = field(default_factory=list)   # argv of each sender (empty = none)
    mail: list = field(default_factory=list)
    trade_report: bool = True
    alerts_push: bool = False                  # the FAIL alerts to the phone (alert_push.py); off when missing
    configured: bool = False                   # the file was there and loaded
    error: str = ""                            # why a file that is there was refused


def _argv_of(j, k):
    """-> (argv, err)."""
    if k not in j:
        return [], ""
    a = j[k]
    if not isinstance(a, list) or len(a) > 16:
        return [], "etc/notify.json: %s must be a list (the program, then its words)" % k
    out = []
    for w in a:
        if not isinstance(w, str):
            return [], "etc/notify.json: %s: every word is text" % k
        out.append(w)
    if out and (not out[0] or out[0][0] != "/"):
        return [], "etc/notify.json: %s: the program needs an absolute path" % k
    return out, ""


def load_notify(prod_data):
    c = NotifyConfig()
    p = os.path.join(prod_data, "etc", "notify.json") if prod_data else ""
    if not prod_data or not os.path.exists(p):
        return c
    j, why = json_io.read_json(p)
    if j is None or not isinstance(j, dict):
        c.error = "etc/notify.json: " + (why or "not a JSON object")
        return c
    for k in j:
        if _credential_key(k):
            c.error = "etc/notify.json: %s: keys never go in a file (the senders read the key store)" % k
            return c
        if k not in ("schema", "push", "mail", "trade_report", "alerts_push", "note"):
            c.error = "etc/notify.json: unknown key " + k
            return c
    if j.get("schema") != "notify/1":
        c.error = "etc/notify.json: needs schema notify/1"
        return c
    if "trade_report" in j and not isinstance(j["trade_report"], bool):
        c.error = "etc/notify.json: trade_report must be true or false"
        return c
    if "alerts_push" in j and not isinstance(j["alerts_push"], bool):
        c.error = "etc/notify.json: alerts_push must be true or false"
        return c
    n = NotifyConfig()
    for k in ("push", "mail"):
        argv, err = _argv_of(j, k)
        if err:
            c.error = err
            return c
        setattr(n, k, argv)
    n.trade_report = j.get("trade_report", True)
    n.alerts_push = j.get("alerts_push", False)
    n.configured = True
    return n


class Sender:
    def push(self, text):
        raise NotImplementedError

    def mail(self, subject, body):
        raise NotImplementedError


class OutboxSender(Sender):
    """The public twin's sender: one JSON line per message in <prod_data>/var/notify_outbox.jsonl; a channel with no
    configured program is "not configured" (2), as with the real senders."""

    def __init__(self, cfg, prod_data, clock=None):
        self._cfg = cfg
        self._path = os.path.join(prod_data, OUTBOX) if prod_data else ""
        self._clock = clock

    def path(self):
        return self._path

    def _put(self, kind, subject, text):
        if not self._path:
            return 2
        import time as _time
        now = self._clock() if self._clock else int(_time.time())
        rec = {"time": cal.et_iso(now), "kind": kind, "subject": subject, "text": text}
        ok, _ = json_io.append_jsonl(self._path, rec)
        return 0 if ok else 1

    def push(self, text):
        if not self._cfg.push:
            return 2
        return self._put("push", "", text)

    def mail(self, subject, body):
        if not self._cfg.mail:
            return 2
        return self._put("mail", subject, body)


class FakeSender(Sender):
    """Tests: records every message, answers the given codes."""

    def __init__(self, push_rc=0, mail_rc=0):
        self.push_rc = push_rc
        self.mail_rc = mail_rc
        self.sent = []   # (kind, subject, text)

    def push(self, text):
        self.sent.append(("push", "", text))
        return self.push_rc

    def mail(self, subject, body):
        self.sent.append(("mail", subject, body))
        return self.mail_rc
