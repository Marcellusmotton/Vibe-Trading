## get_unusual_options_activity (agent tool)

----

Tool: `get_unusual_options_activity`
Backed by: `backtest.loaders.yahoo_client.get_options`
Description: Read-only agent/CLI tool that scans a US-listed underlying's
option chain (one expiration) and flags contracts whose volume stands out
relative to open interest — a common signal of fresh positioning rather than
closing of existing contracts. Built on the same data as `get_options_chain`;
use that tool instead when you want the full ladder rather than a filtered
scan.

Contracts are flagged when `volume >= min_volume` and either `open_interest
== 0` (treated as an infinite ratio — brand-new activity) or `volume /
open_interest >= min_volume_oi_ratio`. Flagged contracts are ranked by ratio
(infinite first) then by raw volume, and capped at `top_n`.

<br>
<br>

**Input parameters**

Name | Type | Required | Description
---- | ---- | -------- | -----------
ticker | str | Y | US underlying, `IBIT` or `IBIT.US` (the `.US` suffix is stripped).
expiration | int | N | Expiration as Unix epoch seconds (a value from the returned `expirations`). Omit for the nearest expiration.
min_volume | int | N | Minimum contract volume to be eligible. Default 100.
min_volume_oi_ratio | float | N | Minimum volume/open-interest ratio to flag. Default 2.0.
top_n | int | N | Max flagged contracts returned. Default 20, capped at 100.

<br>
<br>

**Output**

A JSON-string envelope.

On success:

```json
{"ok": true, "market": "us", "source": "yahoo", "data": {...}}
```

`data` fields:

Field | Type | Description
----- | ---- | -----------
ticker | str | Echoed input ticker.
expiration | int | The scanned expiration as Unix epoch seconds.
expirations | list[int] | All available expirations as Unix epoch seconds.
criteria | dict | The effective `min_volume` and `min_volume_oi_ratio` used.
scanned_count | int | Total calls + puts examined for this expiration.
unusual_count | int | Number of flagged contracts returned.
unusual_contracts | list[dict] | Flagged contracts (see fields below), ranked by ratio then volume.

Per-contract fields (snake_case): `contract_symbol`, `strike`, `last_price`,
`bid`, `ask`, `volume`, `open_interest`, `implied_volatility`, `in_the_money`,
`expiration`, plus `option_type` (`"call"` or `"put"`) and `volume_oi_ratio`
(float, or `null` when open interest is zero).

On failure:

```json
{"ok": false, "error": "<message>"}
```

Failures are returned as an envelope (never raised) — e.g. a missing/blank
`ticker`, a non-integer `expiration`, an invalid threshold, or an upstream
Yahoo request error.

<br>
<br>

**Example**

```text
get_unusual_options_activity(ticker="IBIT")
get_unusual_options_activity(ticker="IBIT", min_volume=250, min_volume_oi_ratio=3, top_n=10)
```

<br>
<br>

**Data example**

```json
{
  "ok": true, "market": "us", "source": "yahoo",
  "data": {
    "ticker": "IBIT",
    "expiration": 1718236800,
    "expirations": [1718236800, 1718841600],
    "criteria": {"min_volume": 100, "min_volume_oi_ratio": 2.0},
    "scanned_count": 84,
    "unusual_count": 1,
    "unusual_contracts": [
      {"contract_symbol": "IBIT240613C00050000", "strike": 50.0,
       "last_price": 1.20, "bid": 1.15, "ask": 1.25, "volume": 6400,
       "open_interest": 900, "implied_volatility": 0.62,
       "in_the_money": false, "expiration": 1718236800,
       "option_type": "call", "volume_oi_ratio": 7.11}
    ]
  }
}
```
