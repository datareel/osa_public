# cpp/tests/fakes

Made-up stand-ins for the cloud command line tools, used only by the `osa_keystore kms` and smart card tests
([../test_keys_cli.sh](../test_keys_cli.sh)). They send nothing anywhere and need no account: each one logs its
arguments to `$FAKE_LOG` (the tests check the database password never shows there) and keeps its "secrets" in the
scratch folder `$FAKE_STORE`. They "encrypt" by putting `FAKE` in front.

| | |
|---|---|
| Status | test data |
| Language | bash |
| Runs from | test_keys_cli.sh puts this folder first on the PATH |

## Files

| File | What it is for |
|---|---|
| aws | AWS CLI stand-in: `aws kms encrypt` / `decrypt` with `fileb://` files, base64 output |
| gcloud | Google Cloud CLI stand-in: `gcloud kms encrypt` (standard input) / `decrypt` (standard output) |
| az | Azure CLI stand-in: `az keyvault secret set --file` / `show --query value --output tsv` |
| vault | HashiCorp Vault CLI stand-in: `vault kv put PATH FIELD=-` (standard input) / `vault kv get -field=FIELD PATH` |
| pwcmd | a password manager stand-in for `--unlock-command`: prints `$FAKE_STORE/cmdpw` |
| fake_epdb | an `epdb_auth_tool` stand-in for the smart card wiring: logs its arguments and whether the PIN came on standard input |
