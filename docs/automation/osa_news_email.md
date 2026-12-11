# E-mail as an OSA news source, and OSA news for OCA and OOA (DEV)

The DEV (osa_public, Python) twin of osa_prod's `docs/automation/osa_news_email.md` (prod merges 86c2d0f, 429841a,
a9384b1, ab12080, 12/02/2026: "Another news source is email messages ... We can use the imap client to gmail messages
based on the from and subject filters and process the news items for OSA, also need OCA and OOA to be able to read the
OSA news database for their initial input for news").

| | |
|---|---|
| Status | DEV code, **off by default** (`enabled: false`) until the Gmail key and the rules are set; **read only in DEV** (below) |
| Code | python/osa_news/osa_news/mail.py (messages, MIME, rules, spool; prod news_email.{h,cpp}), apis/email_imap.py `EmailNews` (the IMAP session; prod news_apis.cpp `Email`), feed.py and email_rules.py (prod news_ops.h `feed`, `email-rules`) |
| Client | Python's `imaplib` over TLS (`ssl.create_default_context()`: the certificate checked); prod uses DataReel 7.5 `gxsIMAPClient` |
| Tests | `cd python/osa_news && python3 -m unittest tests.test_email tests.test_feed` (a fake IMAP server on 127.0.0.1; never a real mailbox) |

## DEV never competes with PROD for the mailbox

Prod's news manager owns the shared mailbox. With `mark_seen` / `processed_mailbox` in the email API's settings it
marks every message it processed read and **moves** it (IMAP MOVE) to `OSA/processed_news`. A message DEV marked or
moved first would be lost to prod's news, so in DEV:

- the mailbox is opened with **EXAMINE** (read only) and every fetch is `BODY.PEEK`: nothing is marked read, moved,
  or created, even though `$OSA_DATA/news/email/api_settings.json` (shared with prod) asks for it;
- DEV keeps its own spool and seen list in `$OSAvar/osa_news_email_dev` (spool/YYYY-MM-DD/<sha1>.eml, seen.json),
  never prod's `<news>/email`;
- `osa_news.sh email-rules --apply` does not write the shared settings file;
- DEV sees only what prod has not moved yet, so DEV's email items lag or miss what prod already filed.

DEV **owns** the mailbox (the settings' `mark_seen` / `processed_mailbox` are applied, the spool is `<news>/email`,
`email-rules --apply` writes) only when both hold:

1. `OSA_NEWS_EMAIL_DEV_OWNS_MAILBOX=1` in the environment of the DEV job (an explicit choice; never set by a wrapper), and
2. the data flag `flags/primary_download` (automate/osa_data_flags.sh; `$OSA_FLAGS_DIR` or the main data root's
   `flags/`) does not name another repo (no flag file: allowed, as the data flags do).

That is for a node where DEV runs the news download instead of prod (flags/primary_download = osa_public, prod's news
manager stopped). `osa_news.sh check` (`OSA_NEWS_READ_ONLY=1`) is always read only, as in prod. Plain IMAP (no TLS) is
only for the tests: `plain_local_test` with host 127.0.0.1 / localhost, and it cannot come from the settings file
(unknown settings are dropped).

## How it works

`email` is one more API of the news stack (market wide, like `wires` and `sec`), last in the registry. Each poll
(`poll_sec`, 120 s; `slow_poll_sec` 900 outside the market) it:

1. connects to `host`:`port` (imap.gmail.com:993, TLS) and logs in with `OSA_GMAIL_USER` / `OSA_GMAIL_APP_PASSWORD`
   (the app password's spaces are dropped);
2. opens each rule's mailbox (and INBOX with `screen_inbox`) and runs each rule's search: `SINCE` the lookback day,
   plus `FROM` / `SUBJECT`, the senders as an `OR` tree (`FROM "x"`, `HEADER List-Id "y"`), or the rule's Gmail
   `X-GM-RAW` words. A value that cannot be an IMAP quoted string (8-bit or control characters) searches `SINCE` only
   and the rule is matched locally;
3. fetches every found message's Message-ID (one FETCH per 200) and downloads the new ones 50 a FETCH, newest first,
   at most `max_messages` (2000) a poll; a message already in the seen list is not downloaded again and its item is
   given again (the store merges it: nothing new);
4. spools each new message once and checks the rule's tests on the parsed message (the server's search is wider: a
   word, not a substring);
5. makes a normal news item: title = the subject (Re: / Fwd: dropped), summary = the text (text/plain, else the HTML as
   text), time = the Date header (else the INTERNALDATE, else now), publisher = the rule's `publisher`, else the
   sender's name, `api` = `email`, the rule's `kind`, and `extra.email` = {from, rule, message_id};
6. symbols: the rule's `symbols`, then `(NASDAQ: XYZ)` style tickers (the wires' rule) and `$XYZ` cash tags of the
   subject and text, and with `subject_tickers` a bare upper case word of the subject that is a listed ticker (the SEC
   list the `sec` API keeps). **A message with no symbol makes no item**: it is spooled and counted in the log; give
   its rule `"symbols"` (a macro letter: `["SPY"]`);
7. (owner only) after the items are kept, every message it read and processed (an item or not) is marked \Seen and
   moved to `processed_mailbox`, created the first time.

From there the item is like any other: the store, the hot list and its ratings.

## Setup

1. Gmail: 2-step verification on, an **app password**, IMAP on. The client has no OAuth.
2. The key is the one the alert mail already uses: EPDB record `alerts/gmail` (user name = the Gmail address,
   password = the app password). `automate/drsecrets.sh` maps it into the news group as `OSA_GMAIL_USER` (field 2) and
   `OSA_GMAIL_APP_PASSWORD` (field 3), as prod. Check: `automate/drsecrets.sh check news` (names only).
3. `$OSA_DATA/news/email/api_settings.json` (prod's file; DEV reads it): `{"enabled": true, "rules": [...]}`.

Rule fields: `name`, `senders` (any one of: a From name or address substring, or `list-id:<text>`), `mailbox` (the
folder / Gmail label), `format` (`benzinga`: Benzinga's watch list alerts, "TSLA +1: headline"; the subject's ticker
and the alert's quote links are the symbols, the article link the url, and no body text is stored because the alert
names the account), `from`, `subject`, `subject_regex`, `list_id`, `gmail_raw`, `kind`, `publisher`, `symbols`,
`cashtags` (true), `exchange_tickers` (true), `subject_tickers` (false), `body_tickers` (true), `enabled` (true). A rule
with no test is ignored. Other settings: `screen_inbox` (true), `mark_seen` (false), `processed_mailbox` (""), `host`,
`port`, `timeout_sec` (30), `lookback_hours` (48), `max_messages` (2000), `keep_days` (30).

4. Try it: `automate/osa_news.sh check --api email` (read only, nothing stored).

### Compiling the rules from Thunderbird's filters

    automate/osa_news.sh email-rules [--filters FILE] [--only "Benzinga Alerts,Wellstreet Bets"] [--apply]

reads the Gmail account's `msgFilterRules.dat` (default: the default profile in ~/.thunderbird/profiles.ini) and
makes one rule per enabled "Move to folder" filter of that account: its name, its folder as `mailbox`, and its
from / all addresses / List-Id values as `senders` (subject and body tests are noted and skipped). It prints them;
`--apply` merges them into `news/email/api_settings.json` (a rule of the same name keeps its own fields and takes the
filter's senders and folder) - in DEV only when DEV owns the mailbox; otherwise run it from prod.

## OSA news for OCA and OOA (read only)

    automate/osa_news.sh feed [--since T | --hours H] [--symbols A,B] [--apis A,B] [--kinds K,K] [--cursor FILE] [--limit N]

reads the store's day files without the store lock and prints the items as JSON lines, oldest first (the store's own
lines; the last line of an id is the item). Without `--cursor`: the items of the last 24 hours (or since T). With
`--cursor FILE` (the reader's own file): only lines appended since the reader's last run, so a new item or a newer
version of one; the first run takes the last 24 hours. A line still being written is left for the next run. It only
reads, so it is safe from DEV against prod's database. The OCA / OOA readers themselves are in their own repos.

## Not ported

- prod's C++ `osa_news_apis_selftest email_parse` driver: DEV tests call mail.py directly.
- the C++ parity of the email API (tests/test_manager_cpp_apis.py compares `available()` and the settings with prod's
  `osa_news_apis_selftest` when it is built; the email API's defaults are in prod's order for that).
