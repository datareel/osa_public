# OSA API keys: the encrypted secrets database only

design rule 2026-11-03: "The token should be from the EPDB"; "Nothing is in plain text".

Every OSA job takes its API keys from the encrypted secrets database (the EPDB `~/.drsecrets/drtrade_secrets.ehd`,
read by `automate/drsecrets.sh`: the master key on the workstation, an encrypted per-node RSA key slot on each backup node, unlocked from the workstation; the backup nodes hold a standby store without the live-trading keys, see osa_prod docs/standby_nodes.md) into its own
environment, through one loader:

    . ~/git/osa_public/automate/osa_keys.sh                 # the SIP run's groups: finviz news
    . ~/git/osa_public/automate/osa_keys.sh finviz webull   # these groups

A core may read several key databases, in order (personal: "The EPDB should be able to read from multiple databases per
core if needed"): its manifest's `"keys"` list,

    "keys": [{"db": "personal_keys", "groups": ["webull"]},
             {"db": "/home/me/.drsecrets/drtrade_secrets.ehd", "dir": "/home/me/.drsecrets"}]

(`db`: a name = `<dir>/<name>.ehd`, or a path; `dir`: a drsecrets folder with its own drsecrets.conf and key source,
default this host's; `groups`: the groups it gives, default all). A variable comes from the first database that has
it, so a dev core can use its own account's keys for one source and the shared database for the rest; no list =
this host's one database (production today). `python/osa_sip/osa_sip/keys_plan.py --core NAME GROUPS` prints the plan
(names and paths only). A core without broker accounts (OSA_CORE_NO_BROKER) gets no Webull keys, and only the
production core may hold the live ones: a dev core's load drops WEBULL_LIVE_* whatever its databases hold. This
public source loads a live trading key only behind its gates (see "Live trading keys" below).

No key file is read. When a database can't be read, the loader prints an `ERROR - osa_keys:` line naming the
groups (never a value) and the keys stay unset: that source fails loudly and the job uses a source that needs no
key (Finviz: the Nasdaq screener / the universe it has; Alpaca: the Finviz quote store, then Yahoo). Keys never go
to a file (snapshots, settings records and run inputs drop them: `config.settings_record`), an argv or a log.

| Group | Variables | Loaded by |
|---|---|---|
| finviz | FINVIZ_AUTH_TOKEN | the SIP manager's runs (`FINVIZ_AUTH` = osa_keys.sh), the cron lines, osa_patterns.sh, osa_news.sh, osa_news_manager.sh |
| news | APCA_API_KEY_ID, APCA_API_SECRET_KEY, OSA_SEC_USER_AGENT, MASSIVE / FINNHUB / ALPHAVANTAGE / MARKETAUX (BENZINGA / POLYGON / TIINGO when added) | the SIP runs, osa_market_keys.sh (the APCA pair only), the news scripts |
| webull | WEBULL_PAPER_* / WEBULL_LIVE_* (app key, secret, account id) | osa_trader.sh, osa_manual_trade_gui.sh |
| upload | the upload ssh key (ssh-agent) | osa_upload.sh |
| alpaca-paper | OSA_CORE_&lt;NAME&gt;_ALPACA_PAPER_KEY_ID / _SECRET, one pair per record titled `alpaca/paper/<name>` | a dev core's paper trader (Alpaca PAPER, paper-api.alpaca.markets); the core gets only its own pair |

Alpaca PAPER accounts (one per dev core; production trades on Webull): an EPDB record per account, titled
`alpaca/paper/<core name>`, the Key ID in the Username field and the Secret Key in the Password field (Website
`https://paper-api.alpaca.markets` is a note only). `drsecrets.sh` maps every such record to
`OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID` / `_SECRET` (NAME = the core name in capitals, other characters `_`:
`alpaca/paper/news_trader` -> `OSA_CORE_NEWS_TRADER_ALPACA_PAPER_KEY_ID`). `osa_keys.sh` then keeps only the loading
core's own pair: the production core, a core without broker accounts and an unknown core keep none. They are
separate from the market data pair (APCA_API_KEY_ID / APCA_API_SECRET_KEY, record `news/alpaca`), which never trades.
`drsecrets.sh check alpaca-paper` lists the records found (names only).

`osa_news` reads keys from the environment only (`OSA_NEWS_ENV_FILE=1` reads a KEY=value file, for a dev box
without the database). The C++ fetchers (`cpp/osa_fetch`) read the environment only.

Checks: `osa_ctl check` and the SIP process check have a row per group (finviz, news, webull paper) that the keys
load through osa_keys.sh in a clean, cron-like environment (keys_check.py: names only). Tests:
`automate/tests/run_osa_keys_tests.sh` (a stub database tool: one database, two with an override, a missing one, a
dev core without the live keys, a core without broker accounts).

A key rotation reaches the paper fast worker: the trader manager restarts it when the database file's mtime changes
(an EPDB record update rewrites it), as it did for webull.env.

The trader's other on / off settings are not secrets: `~/.config/osa/trader_switches.env`
(`automate/osa_trader_switches.sh`: read as text, only `OSA_*` names with a plain value; a file holding a key is
refused). Live trading is not one of them any more (12/10/2026): `OSA_WEBULL_LIVE` and the compile-time
`LIVE_ENABLED` are gone; the per-broker live switch in the data folder decides (`automate/osa_trader.sh switch`,
[../safeguards.md](../safeguards.md)).

## Session tokens: OSA's encrypted key store

A broker's session token is a key, so it is encrypted at rest (the same way as OCA and OOA): Webull's 2FA token and
the Schwab / TradeStation OAuth tokens live only in OSA's encrypted key store, an EPDB database
`~/.config/osa/keys/osa_keys.ehd` (`$OSA_KEYS_DB`; folder mode 700) managed by `python3 -m osa_sip.keys`
(osa_prod: `cpp/bin/osa_keystore`), records `webull/<mode>/token` and `<api>/<mode>/oauth`, field notes. Its
password comes from the secrets database (group `osa-keys`, record `osa/keys/db`, `OSA_KEYS_DB_PASSWORD`, read once
and dropped from the environment), or a key file, RSA key, smart card, KMS / vault / command, or the
terminal. No password file: `OSA_KEYS_PASSWORD_FILE` and `--password-file` are refused with a message (OSA keeps
no password in a plain file, the same rule as OOA). `python3 -m osa_sip.keys token status RECORD` shows a token's expiry and status, never its value.

- Webull's SDK needs a file: it gets one only while `TradeClient` starts, in the user's memory folder
  `/dev/shm/osa-<uid>/webull/<mode>` (0700, the file 0600, refused unless a tmpfs), wiped right after and on
  SIGTERM / SIGINT / SIGHUP / exit; the refreshed token is written back to the store.
- A store that can't be read fails closed (ERROR_LOAD_TOKEN: no new 2FA request).
- A plain `token.txt` / `oauth.json` left in `trading/<api>/<mode>/token/` is refused unread (ERROR_PLAIN_TOKEN),
  naming the one-time migration: `automate/osa_webull_2fa_migrate.sh --dry-run`, then without `--dry-run` (import,
  read back and compare by SHA-256, verify, `shred -u -z`; a file that fails a step is left as it is).
- The store is per node and never synced (`osa_config_sync.manifest`: `never .config/osa/keys/*`, no token folder).

Tests: `automate/tests/run_osa_key_store_tests.sh` (the store CLI on a scratch database with made-up cloud CLIs, the
Webull token at rest with a fake SDK, the OAuth tokens), `automate/tests/run_osa_webull_2fa_migrate_tests.sh`
(fixtures only).

## Live trading keys

Live keys (`WEBULL_LIVE_*`, `ALPACA_LIVE_*`, `SCHWAB_*`, `TRADESTATION_LIVE_ACCOUNT_ID`) for **your own account**
are accepted (12/10/2026, the same setup as OCA and OOA: no source switch and no owner's exception record), from the
encrypted secrets database only, and kept only when:

1. the node is the primary (it opens the secrets database with its master key; a backup node's store holds no live
   record, and one found there is dropped with an `ERROR - osa_keys:` line, names only), and
2. that broker's **live switch** is `view` or `on` (`$OSA_DATA/trading/live_switches.json`, off by default). While it
   is off the keys are not even loaded (`NOTE - osa_keys: the live switch is off for webull ...`) and nothing reaches
   the live host.

`COINBASE_TRADE_*` has no OSA broker switch and is never loaded. Create every key **trade-only**: withdrawals and
transfers off wherever the broker lets you choose. An AI agent never reads a key value (AGENTS.md rule 2); the person
types it at the hidden prompt. A plain text key or token file is not read (see the warnings in AGENTS.md rule 4 for a
change to that in your own copy).

The broker code reads its keys (app keys and secrets, OAuth client ids and secrets) only through
`keys.key_source.live_key()`: the environment first (what `osa_keys.sh` loaded), then OSA's encrypted key store; never
`os.environ` directly and never a plain file (`broker/apis/oauth_http.py` `key()`, used by the Webull, Alpaca, Schwab
and TradeStation brokers; the same as the C++ brokers and OOA). Account ids and redirect URIs are settings and stay in
the environment.

## Old plain-text files

The OSA code no longer reads any plain-text key file ("Nothing can stay plain text for keys", 12/10/2026). The AI
agents' keys are drsecrets groups too: `anthropic` (`ANTHROPIC_API_KEY`, record `osa/anthropic/ai/trader`) and `gemini`
(`GEMINI_API_KEY`, record `osa/gemini/ai/trader`); a core's `agent.key_env` names the variable. A plaintext key file is
refused with the migration command, even when the environment has the key: a core's `agent.key_file`, an old
`~/.config/osa/<key_env lower case>` file (the key gate, `cores/plain_keys.py`), the old news dev key file
(`osa_news.secrets`, logged once), a key name in `alerts.env` (`osa_alert_push.sh`). The one-time move:

    automate/osa_key_files_migrate.sh --dry-run      # the plan: each file -> record/field, names only, nothing changed
    automate/osa_key_files_migrate.sh                # import, read back + compare, back up + fix core.json, shred -u -z
    automate/osa_key_files_migrate.sh --shred-stale  # after checking them: old copies (*.env~, *.bak*, ...)

Tests: `automate/tests/run_osa_key_files_migrate_tests.sh` (fixtures only), `run_osa_no_plain_keys_tests.sh` (a repo
scan for plaintext key paths and the runtime refusals). The site's own inventory of old files and their removal is kept
outside the distribution.
