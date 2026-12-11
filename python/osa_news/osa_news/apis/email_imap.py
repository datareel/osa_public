# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
email: the messages of an IMAP mailbox (Gmail by default) that match the from / subject / senders rules of its
api_settings.json (DEV twin of osa_prod news_apis.cpp Email, 12/02/2026; the message side is ../mail.py). Market wide,
off by default (enabled false) until the key and the rules are set. Python's imaplib over TLS (the server's
certificate checked); plain text only to 127.0.0.1 / localhost with plain_local_test (the tests' fake server; a
setting the settings file cannot set: load_settings drops unknown keys).

Each poll: log in (OSA_GMAIL_USER, OSA_GMAIL_APP_PASSWORD: drsecrets alerts/gmail; the app password's spaces are
dropped), open each rule's mailbox (and INBOX with screen_inbox), SEARCH each rule (SINCE the lookback day plus FROM /
SUBJECT / the senders' OR tree, or Gmail's X-GM-RAW), fetch every found message's Message-ID in one FETCH per 200,
download the new ones 50 a FETCH (at most max_messages a poll, newest first; always BODY.PEEK), spool each once
(<spool>/spool/YYYY-MM-DD/<sha1>.eml) with its item in <spool>/seen.json, so a message is downloaded once and its item
given again on later polls (the store merges it). A message with no symbol is spooled but makes no item.

DEV NEVER COMPETES WITH PROD FOR THE MAILBOX. Prod (osa_prod) owns the shared mailbox: with mark_seen /
processed_mailbox it marks each processed message read and MOVEs it to OSA/processed_news, so a message DEV moved or
marked would be lost to prod's news. Here those two settings are honored only when DEV owns the mailbox:
OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX=1 in the environment AND flags/primary_download (the data flags) not naming another
repo. Otherwise DEV opens every mailbox read only (EXAMINE, BODY.PEEK: nothing marked read, moved or created) and
keeps its own spool / seen list in $OSAvar/osa_news_email_dev, never prod's <news>/email. OSA_NEWS_READ_ONLY=1
(`osa_news.sh check`) is always read only, as in prod.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import datetime
import imaplib
import json
import logging
import os
import re
import ssl

from .. import paths
from ..items import make_item
from ..mail import (MailMessage, MailRule, MailSpool, mail_cashtags, mail_parse_date, mail_rule_matches, mail_rules,
                    mail_search_criteria, parse_mail)
from .framework import ApiError, NewsApi
from .wires import tickers_in

log = logging.getLogger('osa_news.apis')

imaplib.Commands.setdefault('MOVE', ('SELECTED',))          # RFC 6851 (Python 3.11+ already has it)

OWNER_ENV = 'OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX'
THIS_REPO = 'osa_public'

_PREFIXES = re.compile(r'^\s*(?:(?:re|fw|fwd|aw)\s*:\s*)+', re.IGNORECASE)
_COMMON = {'A', 'I', 'AI', 'AM', 'AN', 'ARE', 'AT', 'BE', 'BIG', 'CEO', 'CFO', 'EPS', 'ETF', 'FDA', 'FED', 'FOR', 'GDP',
           'IPO', 'IT', 'NEW', 'NOW', 'ON', 'ONE', 'OR', 'PM', 'SEC', 'SO', 'THE', 'TOP', 'UK', 'UP', 'US', 'USA', 'ALL',
           'CAN', 'HAS', 'OUT', 'TV', 'EU', 'CPI', 'PPI'}
_WORD = re.compile(r'(?<![A-Za-z0-9$.])([A-Z]{1,5})(?![A-Za-z0-9])')
_BZ_HEAD = re.compile(r'^([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)(?:\s*[+-]\d+)?:\s*(.+)$')
_BZ_QUOTE = re.compile(r'benzinga\.com/quote/([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)\b')
_BZ_LINK = re.compile(r'(https://(?:www\.)?benzinga\.com/(?!quote/)[^\s)>\]"]+)')
_LEADING_NUM = re.compile(rb'^\s*(\d+)')


def strip_prefixes(subject: str) -> str:
    """Re: / Fwd: / Fw: / AW: dropped."""
    return _PREFIXES.sub('', subject or '').strip()


def quote_mailbox(name: str):
    """A mailbox name as an IMAP quoted string, None when it cannot be one (8-bit or control characters)."""
    if any(ord(c) < 0x20 or ord(c) >= 0x7F for c in name):
        return None
    return '"' + name.replace('\\', '\\\\').replace('"', '\\"') + '"'


def flags_dir(data=None) -> str:
    """The data flags folder (automate/osa_data_flags.sh osa_flags_dir)."""
    if os.environ.get('OSA_FLAGS_DIR'):
        return os.environ['OSA_FLAGS_DIR']
    return os.path.join(data or paths.data_dir(), 'flags')


def dev_owns_mailbox(data=None, env=None) -> tuple:
    """(True, why) when DEV may change the shared mailbox (mark read, move, create the processed folder): the explicit
    OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX=1 and flags/primary_download naming no other repo (no flag file: allowed, as
    osa_data_flags.sh). (False, why) otherwise: DEV reads it read only."""
    env = os.environ if env is None else env
    if env.get(OWNER_ENV) != '1':
        return False, f"DEV reads the mailbox read only (prod owns it; {OWNER_ENV}=1 to let DEV own it)"
    path = os.path.join(flags_dir(data), 'primary_download')
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            words = [w for line in handle for w in line.split('#', 1)[0].replace(',', ' ').split()]
    except OSError:
        return True, f"{OWNER_ENV}=1 and no primary_download flag"
    who = words[0] if words else ''
    if who and who != THIS_REPO:
        return False, f"{OWNER_ENV}=1 but {who} runs the primary download ({path}): DEV reads the mailbox read only"
    return True, f"{OWNER_ENV}=1 and primary_download {who or 'empty'}"


def _num_of(head: bytes):
    m = _LEADING_NUM.match(head or b'')
    return int(m.group(1)) if m else None


def _literals(data, item: bytes) -> dict:
    """{message number: the literal} of a FETCH answer whose head names `item` (BODY[...])."""
    out = {}
    for part in data or []:
        if isinstance(part, tuple) and len(part) >= 2 and item in (part[0] or b''):
            n = _num_of(part[0])
            if n is not None:
                out[n] = part[1] if isinstance(part[1], bytes) else b''
    return out


class EmailNews(NewsApi):
    NAME = 'email'
    TITLE = 'E-mail (IMAP, Gmail by default): the messages of the from / subject rules'
    KIND = 'market_wide'
    KEYS = ('OSA_GMAIL_USER', 'OSA_GMAIL_APP_PASSWORD')
    # the order of prod's Email::defaults() (the settings dump is compared with prod's)
    DEFAULTS = {'enabled': False, 'poll_sec': 120, 'slow_poll_sec': 900, 'host': 'imap.gmail.com', 'port': 993,
                'mailbox': 'INBOX', 'timeout_sec': 30, 'lookback_hours': 48, 'max_messages': 2000, 'keep_days': 30,
                'screen_inbox': True, 'mark_seen': False, 'processed_mailbox': '', 'rules': []}
    DOC = ('Needs OSA_GMAIL_USER and OSA_GMAIL_APP_PASSWORD (a Gmail app password; drsecrets alerts/gmail) and '
           '"rules" in its api_settings.json: [{"name", "from", "subject", "kind", "symbols"}]. '
           'mark_seen / processed_mailbox: each processed message is marked read and moved (else read only). '
           'DEV: read only unless OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX=1 (docs/automation/osa_news_email.md).')

    def configured(self) -> str:
        if not mail_rules(self.settings):
            return 'no rules in its api_settings.json (rules: [{"name", "from", "subject" ...}])'
        return ''

    def secret_values(self) -> list:
        out = super().secret_values()
        return out + [v.replace(' ', '') for v in out if ' ' in v]

    # ---- settings ----
    def _str(self, key: str, default: str) -> str:
        v = self.settings.get(key)
        return v if isinstance(v, str) else default

    def _num(self, key: str, default: float) -> float:
        v = self.settings.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default

    def _bool(self, key: str, default: bool) -> bool:
        v = self.settings.get(key)
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return v != 0
        return default

    def spool_dir(self, owner: bool) -> str:
        """Prod's <news>/email when DEV owns the mailbox, else DEV's own $OSAvar/osa_news_email_dev."""
        if owner:
            return paths.api_dir(self.NAME, self.data)
        return os.path.join(paths.var_dir(self.data), 'osa_news_email_dev')

    # ---- symbols ----
    def listed(self) -> set:
        """The listed tickers (the SEC company_tickers.json the sec API keeps; never fetched here)."""
        out = set()
        try:
            with open(os.path.join(paths.sec_root(self.data), 'company_tickers.json'), encoding='utf-8') as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            return out
        rows = doc.values() if isinstance(doc, dict) else doc if isinstance(doc, list) else []
        for r in rows:
            if isinstance(r, dict) and isinstance(r.get('ticker'), str):
                out.add(r['ticker'].upper())
        return out

    @staticmethod
    def symbols_of(rule: MailRule, m: MailMessage, listed: set) -> list:
        out = []

        def add(s):
            u = s.upper()
            if u not in out:
                out.append(u)
        for s in rule.symbols:
            add(s)
        subject = strip_prefixes(m.subject)
        texts = [subject] + ([m.text] if rule.body_tickers else [])
        for t in texts:
            if rule.exchange_tickers:
                for s in tickers_in(t):
                    add(s)
            if rule.cashtags:
                for s in mail_cashtags(t):
                    add(s)
        if rule.subject_tickers and listed:
            for g in _WORD.finditer(subject):
                if g.group(1) not in _COMMON and g.group(1) in listed:
                    add(g.group(1))
        return out

    # ---- the poll ----
    def fetch_market(self, res, since):
        try:
            self._poll(res, since)
        except (imaplib.IMAP4.error, OSError, EOFError) as error:
            raise ApiError(self.redact(f"email: {type(error).__name__}: {error}")) from None

    def _connect(self, host: str, port: int, timeout: float, plain: bool):
        try:
            if plain:
                try:
                    return imaplib.IMAP4(host, port, timeout=timeout)
                except TypeError:                     # Python < 3.9: no timeout argument
                    return imaplib.IMAP4(host, port)
            ctx = ssl.create_default_context()
            try:
                return imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=timeout)
            except TypeError:
                return imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
        except (OSError, imaplib.IMAP4.error, EOFError) as error:
            raise ApiError(self.redact(f"email: connect {host}:{port}: {error}")) from None

    def _after_processing(self, c, res, box: str, nums: list, processed: str) -> None:
        """The messages of `box` this poll read and processed: \\Seen, then MOVE to `processed` (created once)."""
        mset = ','.join(str(n) for n in nums)
        res.requests += 1
        if self._bool('mark_seen', False):
            typ, data = c.store(mset, '+FLAGS.SILENT', '(\\Seen)')
            if typ != 'OK':
                res.errors.append((box, f"mark read: {data}"))
        if not processed:
            return
        q = quote_mailbox(processed)
        if q is None:
            res.errors.append((box, f"processed_mailbox cannot be sent as a quoted name: {processed}"))
            return
        if not self._created:
            res.requests += 1
            typ, data = c.list('""', q)
            names = [d for d in (data or []) if d]
            if typ == 'OK' and not names:
                typ, data = c.create(q)
                if typ != 'OK':
                    res.errors.append((box, f"create {processed}: {data}"))
                    return
            self._created = True
        caps = {str(x).upper() for x in (c.capabilities or ())}
        if 'MOVE' not in caps:                  # the list from before the login may be the pre-login one: ask again
            typ, data = c.capability()
            if typ == 'OK' and data and data[0]:
                caps = {w.upper() for w in data[0].decode('ascii', 'replace').split()}
        if 'MOVE' not in caps:
            res.errors.append((box, f"the server has no MOVE (RFC 6851): the messages stay in {box}"))
            return
        res.requests += 1
        typ, data = c._simple_command('MOVE', mset, q)
        if typ != 'OK':
            res.errors.append((box, f"move to {processed}: {data}"))

    def _poll(self, res, since) -> None:
        rules = mail_rules(self.settings)
        if not rules:
            return
        now = self.clock().timestamp()
        since_ts = since.timestamp() if isinstance(since, datetime.datetime) else float(since)
        host = self._str('host', 'imap.gmail.com')
        port = int(self._num('port', 993))
        mailbox = self._str('mailbox', 'INBOX')
        processed = self._str('processed_mailbox', '')
        read_only = os.environ.get('OSA_NEWS_READ_ONLY') == '1'
        wants_changes = self._bool('mark_seen', False) or bool(processed)
        owner, why = dev_owns_mailbox(self.data)
        if wants_changes and not owner and not read_only:
            log.info("email: %s: mark_seen / processed_mailbox not applied", why)
        changes = owner and not read_only and wants_changes
        if not changes:
            processed = ''
        self._created = False
        spool = MailSpool(self.spool_dir(owner), int(self._num('keep_days', 30)), clock=self.clock)
        plain = self._bool('plain_local_test', False) and host in ('127.0.0.1', 'localhost')
        # (the stack counts this connection as the first request)
        c = self._connect(host, port, self._num('timeout_sec', 30), plain)
        password = self.secrets.get('OSA_GMAIL_APP_PASSWORD').replace(' ', '')
        try:
            c.login(self.secrets.get('OSA_GMAIL_USER'), password)
        except (imaplib.IMAP4.error, OSError, EOFError) as error:
            try:
                c.shutdown()
            except (OSError, imaplib.IMAP4.error):
                pass
            raise ApiError('email: login refused: ' + self.redact(error)) from None
        try:
            self._boxes(c, res, rules, spool, mailbox, processed, changes, since_ts, now)
        finally:
            try:
                c.logout()
            except (imaplib.IMAP4.error, OSError, EOFError):
                pass
        spool.save()
        spool.prune()

    def _boxes(self, c, res, rules, spool, mailbox, processed, changes, since_ts, now) -> None:
        listed_set, listed_loaded = set(), False
        max_messages = int(max(1.0, self._num('max_messages', 2000)))
        done = new_messages = no_symbol = 0
        boxes = []                              # each rule's mailbox (Thunderbird's filters move mail into folders)
        for r in rules:
            b = r.mailbox or mailbox
            if b not in boxes:
                boxes.append(b)
        # every rule also looks in INBOX for its senders, so mail Thunderbird has not filed yet is read too
        screen = self._bool('screen_inbox', True)
        if screen and 'INBOX' not in boxes:
            boxes.append('INBOX')
        for box in boxes:
            if self.cancel:
                break
            res.requests += 1
            # read only (EXAMINE) unless the processed messages are marked read or moved (and DEV owns the mailbox)
            change = changes and box != processed
            q = quote_mailbox(box)
            if q is None:
                res.errors.append((box, 'the mailbox name cannot be sent as a quoted name'))
                continue
            typ, data = c.select(q, readonly=not change)
            if typ != 'OK':
                res.errors.append((box, f"{'select' if change else 'examine'}: {data}"))
                continue
            found = {}                          # message number -> the rules that found it
            for i, rule in enumerate(rules):
                if self.cancel:
                    break
                if (rule.mailbox or mailbox) != box and not (screen and box == 'INBOX'):
                    continue
                criteria = mail_search_criteria(rule, since_ts) or mail_search_criteria(MailRule(), since_ts)
                res.requests += 1
                try:
                    typ, data = c.search(None, criteria)
                except imaplib.IMAP4.abort:
                    raise
                except imaplib.IMAP4.error as error:
                    typ, data = 'BAD', [str(error).encode()]
                if typ != 'OK':
                    res.errors.append((rule.name, f"search: {data}"))
                    continue
                for n in b' '.join(d for d in (data or []) if d).split():
                    if n.isdigit():
                        found.setdefault(int(n), []).append(i)
            order = sorted(found, reverse=True)             # newest first
            # every found message's Message-ID in a few FETCH commands (one round trip per 200): a message already
            # seen is not read again
            ids = {}
            for i in range(0, len(order), 200):
                if self.cancel:
                    break
                mset = ','.join(str(n) for n in order[i:i + 200])
                res.requests += 1
                typ, data = c.fetch(mset, '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])')
                if typ != 'OK':
                    break
                for n, v in _literals(data, b'BODY[HEADER.FIELDS (MESSAGE-ID)]').items():
                    ids[n] = parse_mail(v + b'\r\n').message_id
            # the new messages (not seen, up to the poll's cap) in batches of 50 a FETCH
            bodies = {}
            want, n_new = [], done
            for n in order:
                known = ids.get(n)
                if known and spool.seen(known):
                    continue
                if n_new >= max_messages:
                    break
                n_new += 1
                want.append(n)
            for i in range(0, len(want), 50):
                if self.cancel:
                    break
                mset = ','.join(str(n) for n in want[i:i + 50])
                res.requests += 1
                typ, data = c.fetch(mset, '(BODY.PEEK[])')
                if typ != 'OK':
                    break                           # the rest one at a time below
                bodies.update(_literals(data, b'BODY[]'))
            handled = []                            # read and processed now or before: marked read / moved below
            for n in order:
                if self.cancel:
                    break
                if n in ids:
                    hm_id = ids[n]
                else:
                    typ, data = c.fetch(str(n), '(BODY.PEEK[HEADER])')
                    got = _literals(data, b'BODY[HEADER]') if typ == 'OK' else {}
                    if n not in got:
                        res.errors.append((f"message {n}", f"header: {data}"))
                        continue
                    hm_id = parse_mail(got[n] + b'\r\n').message_id
                if hm_id and spool.seen(hm_id):
                    item = spool.item(hm_id)
                    if isinstance(item, dict):
                        res.items.append(item)
                    handled.append(n)
                    continue
                if done >= max_messages:
                    continue                        # the downloads of one poll (seen ones are not downloaded)
                done += 1
                raw = bodies.pop(n, None)
                if raw is None:
                    res.requests += 1
                    typ, data = c.fetch(str(n), '(BODY.PEEK[])')
                    raw = (_literals(data, b'BODY[]') if typ == 'OK' else {}).get(n)
                    if raw is None:
                        res.errors.append((f"message {n}", f"fetch: {data}"))
                        continue
                m = parse_mail(raw)
                key = MailSpool.key_of(m, raw)
                if spool.seen(key):
                    item = spool.item(key)
                    if isinstance(item, dict):
                        res.items.append(item)
                    handled.append(n)
                    continue
                rule = next((rules[i] for i in found[n] if rules[i].gmail_raw or mail_rule_matches(rules[i], m)), None)
                if rule is None:
                    continue    # the server's search is wider than the rule (a word, not a substring): not this one
                ts = m.ts or 0
                if not ts:
                    typ, data = c.fetch(str(n), '(INTERNALDATE)')
                    if typ == 'OK':
                        mm = re.search(rb'INTERNALDATE "([^"]+)"', b' '.join(d for d in data if isinstance(d, bytes)))
                        if mm:
                            ts = mail_parse_date(mm.group(1).decode('ascii', 'replace')) or 0
                if not ts:
                    ts = now
                new_messages += 1
                spool.spool(key, raw, ts)
                if rule.subject_tickers and not listed_loaded:
                    listed_set, listed_loaded = self.listed(), True
                symbols = self.symbols_of(rule, m, listed_set)
                extra = {'email': {'from': m.from_addr, 'rule': rule.name}}
                if m.message_id:
                    extra['email']['message_id'] = m.message_id
                title, summary, url = strip_prefixes(m.subject), m.text, ''
                if rule.format == 'benzinga':
                    # "TSLA +1: headline": the subject's ticker, the quote links' tickers, the first article link;
                    # no text in the summary (the alert names the reader's portfolios and account)
                    g = _BZ_HEAD.match(title)
                    symbols = []
                    if g:
                        symbols.append(g.group(1))
                        title = g.group(2).strip()
                        for qm in _BZ_QUOTE.finditer(m.text):
                            if qm.group(1) not in symbols:
                                symbols.append(qm.group(1))
                        lm = _BZ_LINK.search(m.text)
                        if lm:
                            url = lm.group(1)
                    summary = ''
                publisher = rule.publisher or m.from_name or m.from_addr
                item = make_item('email', title, datetime.datetime.fromtimestamp(ts, datetime.timezone.utc), symbols,
                                 url=url, summary=summary, publisher=publisher, kind=rule.kind, extra=extra)
                if item:
                    res.items.append(item)
                else:
                    no_symbol += 1
                spool.mark(key, ts, item)
                handled.append(n)
            if change and handled:
                spool.save()                        # the items first: a message moved away is never read again
                self._after_processing(c, res, box, handled, processed)
        if no_symbol:
            log.info("email: %d of %d new messages named no symbol (spooled, no item): give their rule \"symbols\"",
                     no_symbol, new_messages)


API = EmailNews
