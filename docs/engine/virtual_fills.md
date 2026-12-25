# Virtual fills

How the virtual cores' orders fill (`cpp/src/broker`, CHANGELOG A435). A core trading through a broker takes its fills
from the broker and uses none of this.

Python twin: [Brokers](../brokers.md).

The setting is `etc/virtual_fills.json` under `$OSA_PROD_DATA`, else the repo's copy. It is a list of changes, each with
the time it starts (US Eastern). A bar fills under the last change that started by the bar's time, and each hold step
keeps the rules it used, so an old day always gives its own result. To change the fills, add an entry with a later
time; never edit an old one. The SIP cores read the file when a day starts (or the manager restarts), the hold cores at
each step. A file that cannot be read is refused with a note, and the simple rules apply.

| Mode | Limit order | Market and stop orders | Size |
|---|---|---|---|
| `simple` (before the first entry) | fills when touched | the open, or the stop price | always fills in full |
| `realistic` | fills when the bar opens at or beyond it, or trades a tick through it | pay a half spread and slippage | an entry waits for volume; a large exit gets a worse price |

| Key | Default | Meaning |
|---|---|---|
| `half_spread_bps` | 5 | half the bid / ask spread, regular session |
| `half_spread_ext_bps` | 20 | the same, pre and post-market |
| `min_half_spread` | 0.005 | dollars: a spread is at least one cent |
| `slippage_bps` | 2 | market and stop orders, on top of the spread |
| `participation_pct` | 10 | an entry fills once this part of the volume traded at its price covers the order |
| `impact_bps`, `impact_max_bps` | 10, 100 | an exit larger than that part of the bar's volume pays this much per multiple of it, up to the maximum |
| `order_delay_sec` | 0 (75 from 2026-12-25 04:00) | either mode: an order fills only on a bar or quote that starts this many seconds or more after its date (the end of the minute it was decided on), so no fill uses a price from before the order was written; the day cores only, the hold cores use 0 |

An exit always fills. An exit checked against a quote fills at the bid or ask with nothing added. An order is never
filled in part. Results made under the realistic rules carry `"fills": "realistic"` (a SIP day's journal snapshot, a hold
core's daily equity record), which marks the change date.
