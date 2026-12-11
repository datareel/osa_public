# E-mail as an OSA news source, and OSA news for OCA and OOA

Added 12/02/2026 (personal: "Another news source is email messages ... We can use the imap client to gmail messages based
on the from and subject filters and process the news items for OSA, also need OCA and OOA to be able to read the OSA
news database for their initial input for news").

| | |
|---|---|
| Status | production code, **off by default** (`enabled: false`) until the Gmail key and the rules are set |
| Code | cpp/osa_managers/news_email.{h,cpp} (messages, MIME, rules, spool), news_apis.cpp `Email` (the IMAP session) |
| Client | DataReel 7.5 `gxsIMAPClient` (cpp/3plibs/datareel include/gxsimap.h), the 2007 spool program's client |
| Tests | `python3 cpp/osa_managers/test_osa_news_email.py`, `python3 cpp/osa_news_hot/test_osa_news_feed.py`, `automate/tests/run_osa_news_selftests.sh` |

## How it works

`email` is one more API of the news manager's stack (market wide, like `wires` and `sec`). Each poll (`poll_sec`, 120 s;
`slow_poll_sec` outside the market) it:

1. connects to `host`:`port` (imap.gmail.com:993, TLS, the server's certificate checked) and logs in with
   `OSA_GMAIL_USER` / `OSA_GMAIL_APP_PASSWORD`;
2. opens each rule's mailbox and runs its search (`SINCE` the lookback day, plus `FROM` / `SUBJECT`, or the rule's
   Gmail `X-GM-RAW` words); every fetch is `BODY.PEEK`. With `mark_seen` / `processed_mailbox` set (personal 12/02: "mark
   the message as read and move to the OSA folder under a subfolder named processed_news") the mailbox is opened with
   SELECT, and after the poll's items are kept every message it read and processed (an item or not) is marked \Seen and
   moved (IMAP MOVE) to `processed_mailbox`, which is created the first time. Without them it is EXAMINE (read only).
   `osa_news.sh check` is always read only;
3. downloads each new message once (the Message-ID is in `<news>/email/seen.json`), spools the raw message to
   `<news>/email/spool/YYYY-MM-DD/<sha1>.eml` (kept `keep_days`, 30), checks the rule's tests on the parsed message;
4. makes a normal news item: title = the subject (Re: / Fwd: dropped), summary = the text (text/plain, else the HTML as
   text), time = the Date header, publisher = the rule's `publisher`, else the sender's name, `api` = `email`, the
   rule's `kind`, and `extra.email` = {from, rule, message_id};
5. symbols: the rule's `symbols`, then `(NASDAQ: XYZ)` style tickers (the wires' rule) and `$XYZ` cash tags of the
   subject and text, and with `subject_tickers` a bare upper case word of the subject that is a listed ticker (the SEC
   list the `sec` API keeps). **A message with no symbol makes no item** (every OSA news item needs one): it is spooled
   and counted in the manager log; give its rule `"symbols"` (a macro letter: `["SPY"]`).

From there the item is like any other: the store (`news/store/<day>/news.jsonl`, `by_symbol`), osa_ingest,
osa_news_db, the hot list and its ratings. **So an e-mail item can rate hot and wake the trader** like a wire item.

## Setup

1. Gmail: turn on 2-step verification and make an **app password** (Google Account, Security, App passwords), and
   check IMAP is on (Gmail settings, Forwarding and POP/IMAP). The client has no OAuth, so the app password is what
   it logs in with.
2. The app password is the one the alert mail already uses: EPDB record `alerts/gmail` (user name = the Gmail
   address, password = the app password; spaces are dropped). `automate/drsecrets.sh` maps it into the news group as `OSA_GMAIL_USER` (field
   2) and `OSA_GMAIL_APP_PASSWORD` (field 3). Check: `automate/drsecrets.sh check news` (names only).
3. A Gmail filter that labels the wanted mail (say `OSA-News`) keeps the search small; then `"mailbox": "OSA-News"`.
4. `$OSA_DATA/news/email/api_settings.json` (or `automate/osa_news.sh apis --init` writes the defaults):

```json
{
  "enabled": true,
  "mailbox": "INBOX",
  "rules": [
    {"name": "Briefing upgrades", "from": "alerts@example.com", "subject": "Upgrade", "kind": "analyst"},
    {"name": "Macro letter", "from": "letter@example.com", "symbols": ["SPY"], "publisher": "Macro Letter"},
    {"name": "Halts", "gmail_raw": "label:osa-news subject:halt", "kind": "halt"}
  ]
}
```

Rule fields: `name`, `senders` (any one of: a From name or address substring, or `list-id:<text>`; what
`osa_news.sh email-rules` writes), `mailbox` (the folder / Gmail label to search; Thunderbird's filters move mail out of INBOX),
`format` (`benzinga`: Benzinga's watch list alerts, "TSLA +1: headline"; the subject's ticker and the alert's quote
links are the symbols, the article link the url, and no body text is stored because the alert names your account), `from` (a substring of the From name or address), `subject` (a substring), `subject_regex`,
`list_id`, `gmail_raw` (Gmail's own search words instead of from / subject), `kind` (news, press_release, analyst,
filing, halt ...), `publisher`, `symbols`, `cashtags` (true), `exchange_tickers` (true), `subject_tickers` (false),
`body_tickers` (true: tickers from the text too; false: the subject only), `enabled` (true). A rule with no test is
ignored (it would take every message). Other settings: `screen_inbox` (true: every rule also searches INBOX, so mail Thunderbird has not filed yet,
because it is not running, is read and moved too), `mark_seen` (false), `processed_mailbox` ("" = no move; the author's: `OSA/processed_news`), `host`, `port`, `timeout_sec` (30), `lookback_hours` (48),
`max_messages` (2000 downloads a poll, newest first, 50 a FETCH; a burst of hundreds goes through in one poll), `keep_days` (30).

5. Try it without storing: `automate/osa_news.sh check --api email` (one read, nothing stored; the messages it reads
   are marked seen with their items kept, so the manager's next poll still stores them), then restart the news
   manager (outside market hours) to pick up the new build.

### Compiling the rules from Thunderbird's filters

    automate/osa_news.sh email-rules [--filters FILE] [--only "Benzinga Alerts,Wellstreet Bets"] [--apply]

reads the Gmail account's `msgFilterRules.dat` (default: the default profile in ~/.thunderbird/profiles.ini) and
makes one rule per enabled "Move to folder" filter of that account: its name, its folder as `mailbox`, and its
from / all addresses / List-Id values as `senders` (subject and body tests are reported and skipped). It prints them;
`--apply` writes them into `news/email/api_settings.json`, where a rule of the same name keeps its own fields
(`format`, `publisher`, `kind`, `symbols` ...) and takes the filter's senders and folder. So: change the filter in
Thunderbird, then `email-rules --only NAME --apply`. Keep the rule names equal to the filter names.

### The rules from the author's Thunderbird filters (12/02/2026)

the author's Thunderbird profile (Gmail account filters, `ImapMail/imap.gmail.com/msgFilterRules.dat`) moves the news
mail into folders. The news ones and their rules (a read-only dry run on 12/02: 531 Benzinga items and 6 options flow
items over 7 days, about 100 Benzinga alerts a day; a poll with nothing new took about 11 seconds, key loading included):

`api_settings.json` for these: `{"enabled": true, "mark_seen": true, "processed_mailbox": "OSA/processed_news",
"rules": [...]}` with:

```json
[{"name": "Benzinga Alerts", "mailbox": "Benzinga_Alerts", "senders": ["alerts@benzinga.com"], "format": "benzinga",
  "publisher": "Benzinga Alerts"},
 {"name": "Wellstreet Bets", "mailbox": "Wallstreet Bets",
  "senders": ["donotreply@wordpress.com", "list-id:stockmarketloop.com>"], "publisher": "Wallstreet Bets",
  "body_tickers": false}]
```

Not used: the OSA and OCA folders (our own alert mail: reading it back would loop), Coinbase and Webull (account
mail), and the other folders (bills, orders).

## OSA news for OCA and OOA (read only)

`automate/osa_news.sh feed` reads the store's day files without the store lock and prints the items as JSON lines,
oldest first (the store's own bytes; the last line of an id is the item):

    automate/osa_news.sh feed [--since T | --hours H] [--symbols A,B] [--apis A,B] [--kinds K,K] [--cursor FILE] [--limit N]

Without `--cursor`: the items of the last 24 hours (or since T). With `--cursor FILE` (the reader's own file): only
lines appended since the reader's last run, so a new item or a newer version of one (a symbol added, a new API);
the first run takes the last 24 hours. A line still being written is left for the next run.

- OCA: `automate/oca_run.sh osa_news` (oca_prod `automate/oca_osa_news.sh`): the crypto-linked listings (COIN, MSTR,
  the spot ETFs, the miners, HOOD, CRCL ...) and SPY / QQQ into `$OCA_DATA/var/oca_osa_news/items/YYYY-MM-DD.jsonl`.
  `OCA_OSA_NEWS_SYMBOLS` in etc/oca.env changes the list.
- OOA: `automate/ooa_osa_news.sh --symbols <the engine's underlyings>` (ooa_prod) into
  `$OOA_DATA/news/osa/items/YYYY-MM-DD.jsonl`; default SPY, QQQ, IWM, DIA.

Both only read OSA's data and write their own roots. Scheduling them (the OCA news manager's job list; OOA next to its
engine) and using the items in their decisions are separate steps.
