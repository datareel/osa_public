# Keys and session tokens

How OSA keeps its keys (owner 12/10/2026, a regulatory rule: OSA handles keys the same way as OCA and OOA). Every key
is encrypted at rest; a broker's session token is a key too. No plain text key or token file is read, and live
trading keys are accepted only under the rule below.

## Where a key comes from

| Kind | Where it is | Loaded by |
|---|---|---|
| API keys (Finviz, news, Alpaca, Webull app key / secret, Schwab, TradeStation, ...) | the secrets database (EPDB `drtrade_secrets.ehd`, `automate/drsecrets.sh`; the standby store on a backup node) | `automate/osa_keys.sh GROUP...` into the job's environment only |
| Webull's 2FA token, the Schwab / TradeStation OAuth tokens | OSA's encrypted key store `~/.config/osa/keys/osa_keys.ehd` (EPDB, `cpp/bin/osa_keystore`), records `webull/<mode>/token`, `<api>/<mode>/oauth`, field notes | the trader itself (cpp/osa_keys, cpp/osa_trader/session_tokens.h) |
| The key store's password | the secrets database, record `osa/keys/db` (group `osa-keys`, `OSA_KEYS_DB_PASSWORD`) | `osa_trader.sh` / `osa_broker_login.sh` add `osa-keys` for a broker; the trader reads it once and drops it from its environment |

Never: a key or token in `~/osa_data`, a repository, an argv, a log or a plain file. `cpp/bin/osa_keystore source`
and `osa_keystore token status RECORD` say where a key comes from and when a token expires, never a value.

## The Webull 2FA token at rest

- The token, its expiry and its status are one store record (`webull/paper/token`, `webull/live/token`).
- The C++ trader talks to Webull's OpenAPI itself, so the token is never written to a file: it is read from the
  store, held in memory, and a refreshed one is written back to the store (only when it changed).
- A run that cannot read the store fails closed (ERROR_LOAD_TOKEN, an auth error: no new 2FA request, no phone
  prompt). A run that cannot save a new token fails (ERROR_SAVE_TOKEN).
- The token lock (`token.lock`, so two runs never ask for a token at once) is in the user's memory folder
  `/dev/shm/osa-<uid>/webull/<mode>` (folder 0700, refused unless it is a tmpfs owned by the user).
- The Python twin in osa_public uses Webull's SDK, which needs a file: it gets one in that memory folder (0600) only
  while the SDK starts, wiped right after and on SIGTERM / SIGINT / SIGHUP / exit.
- A plain `token.txt` (or `oauth.json`) in `trading/<api>/<mode>/token/` is **refused unread**
  (ERROR_PLAIN_TOKEN): the error names the migration below. `osa_ready` (premarket check 7) fails on one too.

## The one-time migration

    automate/osa_webull_2fa_migrate.sh --dry-run      # the plan: which file goes to which record (no value, no change)
    automate/osa_webull_2fa_migrate.sh                # import, read back + SHA-256 compare, verify again, shred -u -z

It finds `trading/webull/<mode>/token/token.txt`, `trading/<api>/<mode>/token/oauth.json`, the same files under
`cores/<core>/trading/`, and `$WEBULL_OPENAPI_TOKEN_DIR/token.txt`. When two files give one record, the newest is
imported and the older ones are shredded after it is verified. `*.tmp` leftovers are shredded only when every token
made it. A file that fails any step is left as it is (exit 1). It makes the store first when it is missing.
Run it with the trader between cycles. Tests: `automate/tests/run_osa_webull_2fa_migrate_tests.sh` (fixtures only).

## Live trading keys

Live keys (`WEBULL_LIVE_*`, `ALPACA_LIVE_*`, `SCHWAB_*`, `TRADESTATION_LIVE_ACCOUNT_ID`) are accepted for your own
account, from the encrypted secrets database only (12/10/2026, the same setup as OCA and OOA: no owner's exception
record and no source switch; the old `TRADE_KEYS_ACCEPTED` / `_ok_trade_keys_accepted` are retired). They are loaded
only when both hold:

1. the broker's **live switch** is `view` or `on` (`$OSA_DATA/trading/live_switches.json`, `osa_trader.sh switch`;
   off by default: while it is off nothing reaches the live host, so its keys are not even loaded). See
   [safeguards.md](safeguards.md);
2. the node is the primary (it opens the secrets database with its master key). A backup node holds the standby
   store, which has no live record; one found there anyway is dropped (`DRSECRETS_LIVE_KEYS_NODE=yes` in a node's
   drsecrets.conf is the owner's own override). The broker code's own fallback to OSA's encrypted key store
   (`keys::live_key()`, cpp/osa_keys/key_source.cpp) applies the same node rule: on a backup node it reads no live
   key from the store either.

Otherwise `osa_keys.sh` unsets them (a NOTE line names the brokers whose live switch is off; an ERROR line a backup
node or a build that accepts none; names only, never a value). `COINBASE_TRADE_*` has no OSA broker and is never
loaded here.

The broker code (cpp/osa_trader/broker_alpaca.h, broker_webull.h, broker_schwab.h / broker_tradestation.h through
`http::key()`) reads its app keys, secrets and OAuth client ids only through `osa::keys::live_key()`: the environment
first (what `osa_keys.sh` loaded), then OSA's encrypted key store; never a plain file and never a straight `getenv`
(the same as OOA). Account ids and redirect URIs are settings and stay in the environment. Reading a key sends
nothing: a broker is made only after the live switch check (`live_switch::open_refusal`).

**Create trade-only keys:** at the broker, give the API key the trading permission only, with **withdrawals and
transfers turned off** wherever the broker lets you choose. OSA never needs to move money.

**AI agents** (AGENTS.md): never read a key value, even when asked; the person types it at the hidden prompt. An agent
may configure a key in the encrypted store for the person and run read-only checks, but the person turns a live
switch on and types its confirm. An agent never loosens a safeguard on its own; a change the person asks for in their
own copy comes after the warning in AGENTS.md.

## Backup nodes, sync and backups

- The key store is per node and never mirrored: `automate/osa_config_sync.manifest` has `never .config/osa/keys/*`
  and `never osa_data/*/token/*`. Each node runs `cpp/bin/osa_keystore init` once (with `OSA_KEYS_DB_PASSWORD`
  from its own secrets database); a token made on the primary is not on the backup (a takeover logs in again).
- DRCM's standby rsync list must exclude every broker token folder (`/trading/*/*/token/`), not only Webull's.
- `automate/drtrade_takeover_check.sh` (row 6) fails a backup node that holds a plain token file or a live key.
- `automate/drsecrets_standby_sync.sh` refuses a node check that shows `WEBULL_LIVE_*`.
- `.gitignore` backstops: `token.txt`, `oauth.json`, `*.ehd`, `*.ehx`, `*_api_key`, `*.pem`, `*.key`.

## Tests

    automate/tests/run_osa_keys_tests.sh                 # osa_keys_test + osa_keystore end to end (scratch databases)
    automate/tests/run_osa_keys_gate_tests.sh            # osa_keys.sh's live key rule
    automate/tests/run_osa_webull_tests.sh               # incl. `osa_webull_test tokens` (the 2FA token at rest)
    automate/tests/run_osa_webull_2fa_migrate_tests.sh   # the migration on fixtures
    cpp/bin/osa_broker_oauth_test                        # the OAuth tokens in the store
