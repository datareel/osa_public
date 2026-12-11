# Deployment key setup

The steps to give an OSA node its keys. The rules (what is a key, the 2FA token at rest, live keys and the live switch, AI agent rule)
are in docs/keys.md; this page is the setup order and does not repeat them. **Available after branch
`release-gate-20261210-keys` is merged**: the key store (`cpp/bin/osa_keystore`), the `osa-keys` group, the token
migration and the live key rule come with it. No value is ever typed on a command line, written to a plain file,
printed or put in git; every check below prints names only.

## 1. The secrets database (every API key)

- EPDB database `~/.drsecrets/drtrade_secrets.ehd` (+ `.ehx`), settings in `~/.drsecrets/drsecrets.conf`, read by
  `automate/drsecrets.sh` and loaded into one job's environment by `automate/osa_keys.sh GROUP...`.
- How a node opens it (`DRSECRETS_KEY_SOURCE`): `master` (the primary: the database's own key file, never copied),
  `file` (an RSA slot, PEM key with an optional passphrase file) or `kms` (an RSA slot whose key exists only as KMS
  ciphertext). `drsecrets.sh unlock | lock | status`.
- One record per account; Title = the record name, the value in the EPDB column the map names
  (`automate/drsecrets.sh groups`).

| Group | Variables | Record |
|---|---|---|
| finviz | FINVIZ_AUTH_TOKEN | `finviz` |
| news | OSA_SEC_USER_AGENT, APCA_API_KEY_ID / _SECRET_KEY, MASSIVE, FINNHUB, ALPHAVANTAGE, MARKETAUX, BENZINGA, POLYGON, TIINGO, FRED keys, the alert mail account | `news/<provider>`, `alerts/gmail` |
| webull | WEBULL_PAPER_APP_KEY / _APP_SECRET / _ACCOUNT_ID (and the LIVE ones) | `webull/paper`, `webull/live` |
| alpaca-paper | OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET, one pair per dev core | `alpaca/paper/<core>` |
| databento | DATABENTO_API_KEY (level 2, in memory only) | `databento` |
| coinbase | COINBASE_API_KEY / _SECRET (view only) | `coinbase/view` |
| osa-keys | OSA_KEYS_DB_PASSWORD (the key store's password; not a live key) | `osa/keys/db` |
| upload | starts an ssh-agent with the website upload key, exports `SSH_AUTH_SOCK` and `OSA_UPLOAD_KEY` (the `.pub`) | `upload_key.enc` (fcrypt) + `upload_key.pub` |
| live only: alpaca-live, schwab, tradestation, coinbase-trade | the live broker keys | `alpaca/live`, `schwab/live`, `tradestation/app`, `coinbase/trade` |

Check: `automate/drsecrets.sh check [GROUP...]` (one line per variable: set or missing).

## 2. The key store (broker session tokens)

1. Add record `osa/keys/db` to the secrets database: a new random password, typed by the owner into the EPDB tool.
   Check: `automate/drsecrets.sh check osa-keys`.
2. Make the store once per node (it is per node and never synced):

       source automate/osa_keys.sh osa-keys && cpp/bin/osa_keystore init < /dev/null; unset OSA_KEYS_DB_PASSWORD

   (`automate/osa_webull_2fa_migrate.sh` also makes it when it is missing.)
3. Status, never a value: `cpp/bin/osa_keystore source`, `cpp/bin/osa_keystore token status webull/paper/token`.

## 3. Webull 2FA token migration (once, on each node)

Plain token files (`trading/webull/<mode>/token/token.txt`, `trading/<api>/<mode>/token/oauth.json`, the same under
`cores/<core>/`) are refused unread after the merge. Move them into the store with the trader between cycles or after
the close:

    automate/osa_webull_2fa_migrate.sh --dry-run     # the plan, no value, no change
    automate/osa_webull_2fa_migrate.sh               # import, read back + SHA-256 compare, verify, shred -u -z
    cpp/bin/osa_keystore token status webull/paper/token webull/live/token

Then `automate/osa_trader.sh check --mode paper` shows `token store webull/paper/token`, and
`automate/osa_premarket_ready.sh --no-write` check 7 passes.

## 4. The backup node

| The backup holds | It never holds |
|---|---|
| a standby secrets store (`~/.drsecrets/drtrade_secrets.ehd` rebuilt by `automate/drsecrets_standby_sync.sh`): every record a takeover needs, opened by the node's own RSA slot, `osa/keys/db` included | the live trading records (webull/live, alpaca/live, schwab/live, tradestation/app, coinbase/trade): removed before the copy |
| its own key store (`osa_keystore init` there) | the primary's key store, its tokens, or the primary's master key |
| `upload_key.enc` / `.pub` (encrypted; `osa_config_sync.manifest` `file` lines) | `drsecrets.conf`, the secrets database of the primary, `host_key.kms`, any plain key file |

1. On the primary after any change to the secrets database: `automate/drsecrets_standby_sync.sh` (dry run), then
   `--run`. It checks that each unlocked node finds the paper keys and no live key.
2. On the backup, once: `source automate/osa_keys.sh osa-keys && cpp/bin/osa_keystore init < /dev/null`.
3. `automate/drtrade_takeover_check.sh` row 6: no plain key file, no plain session token file, no live key.
4. Tokens are per node: after a takeover the trader runs its 2FA / broker login once.
5. The node's rsync list must leave out every broker token folder (`/trading/*/*/token/`).

## 5. Live keys and the live switch

Accepted from the encrypted secrets database for your own account, on the primary only, and loaded only while the
broker's live switch is `view` or `on` (docs/keys.md, "Live trading keys"; docs/safeguards.md). No owner's exception
record is needed (12/10/2026). The live switch is off by default; turning it up needs its typed confirm:

    automate/osa_trader.sh switch status                                          # every switch and the throttles
    automate/osa_trader.sh switch webull --mode live --view --confirm "LIVE WEBULL"   # reads only (no order)
    automate/osa_trader.sh switch webull --mode live --on --confirm "LIVE WEBULL"     # live orders (real money)
    automate/osa_trader.sh halt                                                    # every live switch off, no confirm

Create the broker keys **trade-only**: trading permission, withdrawals and transfers turned off wherever the broker
lets you choose.

## 6. No plaintext key files (12/10/2026)

"Nothing can stay plain text for keys." Every key comes from the secrets database through `automate/drsecrets.sh`.
The AI agents' keys are groups too: `anthropic` (`ANTHROPIC_API_KEY`, record `osa/anthropic/ai/trader`, field 3) and
`gemini` (`GEMINI_API_KEY`, record `osa/gemini/ai/trader`, field 3); `automate/osa_ai_keys.sh` loads them for the SIP,
trader and hold managers, so a core's key gate and its agent runs find the key named by `agent.key_env`.

Only the agent runs see an AI key (decided 12/11/2026). `osa_ai_keys.sh` keeps the keys in **non-exported** shell
variables and hands them to the manager program over a private pipe (`osa_ai_keys_exec`); the program takes them out of
its environment before it starts anything (`cpp/osa_managers/ai_keys.h`). The SIP runs, the trader, uploads and every
other child of a manager get no key. A job that needs one gets that one key only: an AI core's agent run
(`osa_core_agent.sh`, `osa_hold_trader.sh agent`) whose agent uses an API key (`agent.auth` `api_key`, or the `api`
backend), and an AI dev core's own manager. The agent wrappers hide it from their helper scripts and export it for the
agent program alone; the program hands it on only to the agent child that needs it (`agent_runner.h`). A logged-in
CLI agent (`agent.auth` `cli`) gets none. Checked by `automate/tests/run_osa_ai_keys_env_tests.sh` (made-up values).

Refused at run time, with the migration command (no fallback, even when the environment has the key):

| What | Where it is refused |
|---|---|
| `agent.key_file` in a core.json; the old `~/.config/osa/<key_env lower case>` (`anthropic_api_key`, `gemini_api_key`) | `osa_core keygate`, the SIP manager's dev core gate, `osa_core_agent` (cpp/osa_cores/plain_keys.h) |
| `~/.config/osa/news_keys.env` (`$OSA_NEWS_ENV`), `OSA_NEWS_ENV_FILE=1` | the news APIs (logged once), `osa_news_hot keys` |
| `~/.config/osa/secrets.env` (the old setup stand-in `drsecrets_env.sh` is gone) | `osa_setup.sh check`, the health check |
| a key name in `~/.config/osa/alerts.env` | `osa_alert_push.sh` (as `trader_switches.env`) |

The one-time move, after the close, on the workstation (the master key opens the database for writing):

    automate/osa_key_files_migrate.sh --dry-run      # the plan: each file -> record/field, names only, nothing changed
    automate/osa_key_files_migrate.sh                # import, read back + compare, back up + fix core.json, shred -u -z
    automate/osa_key_files_migrate.sh --shred-stale  # after checking them: the old copies (webull.env~, *.bak*, ...)

A record that already holds a different value is refused (the file is kept; `--overwrite` replaces it). The plain
files are never copied to the backup (`osa_config_sync.manifest` `never` lines); the takeover check fails on one.
Tests: `automate/tests/run_osa_key_files_migrate_tests.sh` (fixtures only), `run_osa_no_plain_keys_tests.sh` (the repo
scan and the refusals).

The same key setup as OOA and OCA: the environment first, then OSA's encrypted key store (`cpp/bin/osa_keystore`,
`~/.config/osa/keys/osa_keys.ehd`, `$OSA_KEYS_DB`). The store unlocks from the password at a terminal, a key file,
RSA, a smart card, an unlock command, or a KMS / vault (`osa_keystore kms setup|status|test|remove`). There is no
password file: `OSA_KEYS_PASSWORD_FILE` and `osa_keystore --password-file` are refused with a message. On the trading
nodes the choice is the environment-first rule: `automate/osa_keys.sh osa-keys` loads `OSA_KEYS_DB_PASSWORD` from
the secrets database (record `osa/keys/db`) into the job's environment, and the store reads it once and drops it, so
drsecrets keeps working with no file holding a password.

