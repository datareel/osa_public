# Webull OpenAPI notes for OSA SIP

Key points from the Webull OpenAPI documentation (https://developer.webull.com/apis/llms.txt) and the
official Python SDK (`webull-openapi-python-sdk` 3.0.4 on PyPI), read 2026-10-21. These notes are for the
OSA SIP Webull broker module (see `sip_trader_design.md`). Check the docs changelog before relying on
anything here: https://developer.webull.com/apis/docs/changelog.md

## Credentials

- **App Key** and **App Secret** per application. Generated on webull.com: avatar menu > Developer Tool >
  OpenAPI Management > API Keys Management > Generate Key. **Reset Key** rotates them; the old key stops
  working at once.
- The App Key is sent in the `x-app-key` header. The App Secret is never sent; it only signs requests.
- Production keys need an application review (1 to 2 business days). A brokerage account must be open first.
- **Paper trading = the sandbox.** On Developer Tool > My Application, "Using OpenAPI service in Paper
  Trading" > apply for the Sandbox Trading API. Approved automatically in minutes. **Sandbox keys are separate
  from production keys** and sandbox data does not sync to production.
- Individuals don't need an IP whitelist (institutions only).

## Hosts

| Service | Production | Sandbox (paper) |
|---|---|---|
| Trading + market data HTTP | `api.webull.com` | `api.sandbox.webull.com` |
| Trade events (gRPC) | `events-api.webull.com` | `events-api.sandbox.webull.com` |
| Market data streaming (MQTT) | `data-api.webull.com` | `data-api.sandbox.webull.com` |

Region id for US accounts: `"us"`. HTTPS only.

## Request signing (the SDK does this for you)

Headers: `x-app-key`, `x-timestamp` (UTC `YYYY-MM-DDThh:mm:ssZ`), `x-signature`,
`x-signature-algorithm` (`HMAC-SHA1`), `x-signature-version` (`1.0`), `x-signature-nonce` (new random
string per request), `x-version` (`v3`), and `x-access-token` when 2FA is on.

1. Merge the query parameters and the signing headers (`x-app-key`, `x-signature-algorithm`,
   `x-signature-version`, `x-signature-nonce`, `x-timestamp`, `host`) into one list, sort by name, join
   as `k1=v1&k2=v2` (str1).
2. With a body: str2 = upper case hex MD5 of the exact body bytes. The body must be compact JSON
   (`json.dumps(body, separators=(",", ":"))`) and sent with `data=`, not `json=`.
3. str3 = `path&str1&str2` (or `path&str1` without a body). URL-encode str3.
4. signature = base64(HMAC-SHA1(key = app_secret + "&", encoded str3)).

Worked example in the docs ends in `kvlS6opdZDhEBo5jq40nHYXaLvM=`; use it as a unit test if we ever sign
by hand. `INVALID_TOKEN` errors are usually a signature mismatch (body hashed differs from body sent).

## Token (2FA)

- Only needed when 2FA is enabled on the application. Sandbox tokens are valid by default.
- First call creates a token in state `PENDING` and Webull texts a code; the user confirms it in the Webull
  App (Menu > Messages > OpenAPI Notifications > Check Now). The SDK polls every 5 s for up to 300 s.
- States: `PENDING`, `NORMAL` (usable), `EXPIRED` (not verified in 5 minutes), `INVALID` (unused for 15
  days in a row). Keep the token and reuse it; a daily run keeps it alive.
- **SDK token file:** `token.txt` in `custom dir` > `$WEBULL_OPENAPI_TOKEN_DIR` > `./conf` (relative to the
  working directory). Always set the directory explicitly (`api_client.set_token_dir(...)` or the env var)
  so the token never lands inside the repository.
- So a cron job can't do the first verification by itself: run once by hand, approve on the phone, then cron
  reuses the stored token.

## Python SDK

```bash
pip3 install --upgrade webull-openapi-python-sdk     # Python 3.8 - 3.14, Apache-2.0
```

```python
from webull.core.client import ApiClient
from webull.trade.trade_client import TradeClient

api_client = ApiClient(app_key, app_secret, "us")          # also: timeout, auto_retry, max_retry_num
api_client.add_endpoint("us", "api.sandbox.webull.com")    # api.webull.com for live
api_client.set_token_dir(token_dir)
trade = TradeClient(api_client)

trade.account_v2.get_account_list()                 # -> account_id
trade.account_v2.get_account_balance(account_id)
trade.account_v2.get_account_position(account_id)
trade.order_v3.preview_order(account_id, orders)
trade.order_v3.place_order(account_id, orders, client_combo_order_id=None)
trade.order_v3.replace_order(account_id, [{"client_order_id": ..., "quantity": ..., "limit_price": ...}])
trade.order_v3.cancel_order(account_id, client_order_id)
trade.order_v3.get_order_detail(account_id, client_order_id)
trade.order_v3.get_order_open(account_id)
trade.order_v3.get_order_history(account_id)
trade.order_v3.get_order_executions(account_id, client_order_id=..., start_date=..., end_date=...)
```

Found when wiring it up (SDK 3.0.4):
- `TradeClient(api_client)` **contacts the host** (`GET /openapi/config`, and the 2FA token flow) as soon as
  it is constructed, so build it only when a command needs the broker.
- The SDK signs with `HMAC-SHA256` (header `x-signature-algorithm`), not the `HMAC-SHA1` in the docs.
- Unless its loggers are marked configured (`api._stream_logger_set = api._file_logger_set = True` before
  `TradeClient(...)`), it adds a stdout handler and writes `webull_trade_sdk.log` **in the working
  directory**, logging full request headers including the app key and signature.
- Its dependencies pin `paho-mqtt<2` (source build, needs setuptools in the venv) and `protobuf<6`.

Every call returns a `requests`-style response: check `res.status_code == 200`, then `res.json()`.
Real-time order status: `webull.trade.trade_events_client.TradeEventsClient` (gRPC, `ORDER_STATUS_CHANGED`).
Samples ship inside the wheel under `samples/trade/` (`trade_client_v3.py`, `trade_event_client.py`).

## Stock orders (`POST /trading/orders/place`, body `account_id` + `new_orders[]`)

| Field | Values |
|---|---|
| `client_order_id` | ours, max 32 chars, unique per account (`uuid4().hex` fits exactly) |
| `combo_type` | `NORMAL`; brackets: `MASTER` + `STOP_PROFIT` + `STOP_LOSS`; also `OTO`, `OCO`, `OTOCO` (stocks only) |
| `instrument_type` / `market` | `EQUITY` / `US` |
| `side` | `BUY`, `SELL`, `SHORT` |
| `order_type` | `MARKET`, `LIMIT`, `STOP_LOSS`, `STOP_LOSS_LIMIT`, `TRAILING_STOP_LOSS` |
| `time_in_force` | `DAY`, `GTC` (about 60 days), `IOC`, `FOK`, `GTD` + `expire_date` |
| `support_trading_session` | `CORE` (9:30-16:00 ET), `ALL` (pre + after hours), `NIGHT` |
| `entrust_type` | `QTY` (shares) or `AMOUNT` (dollars, `total_cash_amount`) |
| prices / qty | strings: `limit_price`, `stop_price`, `quantity` |

- Fractional shares: `MARKET` only, quantity up to 1, order value at least $5.
- Trailing stop: `trailing_type` `AMOUNT`/`PERCENTAGE`, `trailing_stop_step`; `DAY` only.
- Response: `order_id` + `client_order_id` (NORMAL), or `combo_order_id` + `client_combo_order_id`.
- Errors: 401 `UNAUTHORIZED`, 403 (missing headers / permissions), 417 business rejects (e.g.
  `OPENAPI_NO_NIGHT_TRADING_TIME`, buying power, market closed), 500 `SYSTEM_ERROR`. Body has
  `error_code` + `message`.
- Order statuses: `SUBMITTED`, `PENDING`, `PARTIAL_FILLED`, `FILLED`, `CANCELLED`, `FAILED`. The open
  orders list can lag; use order detail by `client_order_id` for the latest state.
- Cancel and replace go by `client_order_id`.

## Rate limits (Trading API)

| Endpoint | Limit |
|---|---|
| Account list | 10 / 30 s |
| Account balance, positions | 2 / 2 s |
| Order history, open orders, order detail | 2 / 2 s |
| Preview order | 150 / 10 s |
| Place, replace, cancel | 600 / 60 s |
| Batch place | 150 / 60 s |
| Instruments | 60 / 60 s |

The query endpoints (2 per 2 s) are the tight ones: poll order status slowly or use the gRPC events.

## Fees and support

No extra charge for API trading; fees match the Webull App. Market data for OpenAPI is a separate
subscription. Trading API support: trading.api@webull-us.com.
