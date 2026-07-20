"""Read-only unusual-options-activity scanner backed by the shared Yahoo client.

Flags contracts in a single expiration's chain whose volume stands out
relative to open interest — the classic signal that new positioning (not
just closing of existing contracts) is happening today. Reuses
:func:`backtest.loaders.yahoo_client.get_options`, the same throttled client
:mod:`options_chain_tool` uses, so this never hits Yahoo un-spaced.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from backtest.loaders import yahoo_client
from src.agent.tools import BaseTool

# Contract fields we surface, mapped from Yahoo's camelCase to our snake_case.
_CONTRACT_FIELDS = (
    ("contractSymbol", "contract_symbol"),
    ("strike", "strike"),
    ("lastPrice", "last_price"),
    ("bid", "bid"),
    ("ask", "ask"),
    ("volume", "volume"),
    ("openInterest", "open_interest"),
    ("impliedVolatility", "implied_volatility"),
    ("inTheMoney", "in_the_money"),
    ("expiration", "expiration"),
)

_DEFAULT_MIN_VOLUME = 100
_DEFAULT_MIN_VOLUME_OI_RATIO = 2.0
_DEFAULT_TOP_N = 20
_MAX_TOP_N = 100


class UnusualOptionsTool(BaseTool):
    """Scan one option-chain expiration for unusually high volume vs. open interest."""

    name = "get_unusual_options_activity"
    description = (
        "Scan a US-listed underlying's option chain (one expiration) via Yahoo "
        "Finance and flag contracts with unusually high volume relative to open "
        "interest — a common signal of fresh positioning rather than closing "
        "existing contracts. Read-only. "
        'Example: get_unusual_options_activity(ticker="IBIT").'
    )
    parameters = {
        "type": "object",
        "properties": {
            "ticker": {
                "type": "string",
                "description": (
                    "US underlying symbol, e.g. 'IBIT' or 'IBIT.US' (the .US "
                    "suffix is stripped). Required."
                ),
            },
            "expiration": {
                "type": "integer",
                "description": (
                    "Optional expiration as Unix epoch seconds (one of the "
                    "values from the returned expirations list). Omit for the "
                    "nearest expiration."
                ),
            },
            "min_volume": {
                "type": "integer",
                "description": (
                    f"Minimum contract volume to be eligible (filters noise "
                    f"from thinly traded strikes). Default {_DEFAULT_MIN_VOLUME}."
                ),
            },
            "min_volume_oi_ratio": {
                "type": "number",
                "description": (
                    "Minimum volume / open-interest ratio to flag as unusual. "
                    "Contracts with zero open interest and volume >= min_volume "
                    "are always flagged (treated as an infinite ratio). Default "
                    f"{_DEFAULT_MIN_VOLUME_OI_RATIO}."
                ),
            },
            "top_n": {
                "type": "integer",
                "description": (
                    f"Max number of flagged contracts to return, ranked by "
                    f"volume/OI ratio then volume. Default {_DEFAULT_TOP_N}, "
                    f"capped at {_MAX_TOP_N}."
                ),
            },
        },
        "required": ["ticker"],
    }

    def execute(self, **kwargs: Any) -> str:
        """Return a JSON-string envelope with the flagged contracts.

        Args:
            **kwargs: ``ticker`` (str, required); optional ``expiration`` (int
                epoch seconds), ``min_volume`` (int), ``min_volume_oi_ratio``
                (float), ``top_n`` (int).

        Returns:
            A JSON string. On success:
            ``{"ok": true, "market": "us", "source": "yahoo", "data": {...}}``
            where ``data`` carries ``ticker``, ``expiration``, ``expirations``,
            ``criteria``, ``scanned_count``, ``unusual_count``, and
            ``unusual_contracts`` (each with an added ``option_type`` and
            ``volume_oi_ratio``). On failure: ``{"ok": false, "error": str}``.
        """
        ticker = str(kwargs.get("ticker") or "").strip()
        if not ticker:
            return _error("ticker is required")

        expiration = kwargs.get("expiration")
        normalized_expiration = _coerce_int(expiration)
        if expiration is not None and normalized_expiration is None:
            return _error("expiration must be Unix epoch seconds (integer)")

        min_volume = _coerce_int(kwargs.get("min_volume"))
        if min_volume is None:
            min_volume = _DEFAULT_MIN_VOLUME
        if min_volume < 0:
            return _error("min_volume must be non-negative")

        min_ratio = _coerce_float(kwargs.get("min_volume_oi_ratio"))
        if min_ratio is None:
            min_ratio = _DEFAULT_MIN_VOLUME_OI_RATIO
        if min_ratio <= 0:
            return _error("min_volume_oi_ratio must be positive")

        top_n = _coerce_int(kwargs.get("top_n"))
        if top_n is None:
            top_n = _DEFAULT_TOP_N
        if top_n <= 0:
            return _error("top_n must be positive")
        top_n = min(top_n, _MAX_TOP_N)

        try:
            result = yahoo_client.get_options(
                ticker, expiration=normalized_expiration
            )
        except Exception as exc:  # noqa: BLE001 - surface as error envelope
            return _error(f"yahoo options request failed: {exc}")

        return _success(ticker, result, min_volume=min_volume, min_ratio=min_ratio, top_n=top_n)


def _coerce_int(value: Any) -> Optional[int]:
    """Coerce a value to ``int``; ``None`` when absent/bad."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_float(value: Any) -> Optional[float]:
    """Coerce a value to ``float``; ``None`` when absent/bad."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _flag_contracts(
    raw: Any, option_type: str, *, min_volume: int, min_ratio: float
) -> List[Dict[str, Any]]:
    """Normalize a calls/puts array and pick out the unusual rows."""
    if not isinstance(raw, list):
        return []
    flagged: List[Dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        volume = entry.get("volume") or 0
        open_interest = entry.get("openInterest") or 0
        if volume < min_volume:
            continue
        if open_interest > 0:
            ratio = volume / open_interest
            if ratio < min_ratio:
                continue
        else:
            # Zero open interest with real volume is unusual by definition.
            ratio = None
        row = {our_key: entry.get(yahoo_key) for yahoo_key, our_key in _CONTRACT_FIELDS}
        row["option_type"] = option_type
        row["volume_oi_ratio"] = ratio
        flagged.append(row)
    return flagged


def _success(
    ticker: str,
    result: Dict[str, Any],
    *,
    min_volume: int,
    min_ratio: float,
    top_n: int,
) -> str:
    """Build the success envelope from a quote-chain ``result[0]`` mapping."""
    expirations = [
        epoch for epoch in (result.get("expirationDates") or []) if epoch is not None
    ]
    options = result.get("options") or []
    block = options[0] if options else {}

    calls = block.get("calls")
    puts = block.get("puts")
    scanned_count = (len(calls) if isinstance(calls, list) else 0) + (
        len(puts) if isinstance(puts, list) else 0
    )

    flagged = _flag_contracts(calls, "call", min_volume=min_volume, min_ratio=min_ratio)
    flagged += _flag_contracts(puts, "put", min_volume=min_volume, min_ratio=min_ratio)
    # Zero-OI rows carry ratio=None; rank them ahead of any finite ratio, then
    # by raw volume as the tiebreaker.
    flagged.sort(
        key=lambda row: (
            row["volume_oi_ratio"] if row["volume_oi_ratio"] is not None else float("inf"),
            row.get("volume") or 0,
        ),
        reverse=True,
    )
    flagged = flagged[:top_n]

    data = {
        "ticker": ticker,
        "expiration": block.get("expirationDate"),
        "expirations": expirations,
        "criteria": {
            "min_volume": min_volume,
            "min_volume_oi_ratio": min_ratio,
        },
        "scanned_count": scanned_count,
        "unusual_count": len(flagged),
        "unusual_contracts": flagged,
    }
    return json.dumps(
        {"ok": True, "market": "us", "source": "yahoo", "data": data},
        ensure_ascii=False,
    )


def _error(message: str) -> str:
    """Render a failure envelope as a JSON string."""
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)
