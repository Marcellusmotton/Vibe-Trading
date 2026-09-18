"""Apify loader: US-equity daily OHLCV via a hosted Yahoo-Finance actor (key-gated).

Runs the community Apify actor (default ID ``3ThU47mCoIXQUkYDh``, a hosted
wrapper around ``yfinance``) through Apify's synchronous run endpoint:

  POST https://api.apify.com/v2/acts/{actorId}/run-sync-get-dataset-items?token={KEY}

The actor's own input takes a ``period``/``interval`` pair (mirroring
``yfinance.Ticker.history()``) rather than an explicit date range, so this
loader picks the smallest period token that covers the requested
``start_date``/``end_date`` and filters the returned rows client-side.

A token is required; it is read from the ``APIFY_API_TOKEN`` environment
variable and is never hard-coded. This is a third-party community actor, so
its exact dataset item shape is not a documented, stable contract — the row
parser below is intentionally lenient about field-name casing and about
whether rows arrive flat (one item per bar) or nested (one item per ticker
with an embedded list of bars).
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

import pandas as pd

from backtest.loaders._http import resolve_min_interval, throttled_post_json
from backtest.loaders.base import (
    loader_cache_get,
    loader_cache_put,
    positive_env_float,
    validate_date_range,
    validate_ohlc,
)
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

_ACTOR_ID_ENV = "VIBE_TRADING_APIFY_ACTOR_ID"
_DEFAULT_ACTOR_ID = "3ThU47mCoIXQUkYDh"
_BASE_URL = "https://api.apify.com/v2/acts"

_HOST_KEY = "apify"
_MIN_INTERVAL_ENV = "VIBE_TRADING_APIFY_MIN_INTERVAL"
_DEFAULT_MIN_INTERVAL = 0.5
_TIMEOUT_ENV = "VIBE_TRADING_APIFY_TIMEOUT"
_DEFAULT_TIMEOUT = 120.0

_AUTH_ENV = "APIFY_API_TOKEN"
_KEY_PLACEHOLDERS = {"", "your_apify_api_token", "changeme", "xxx"}

_OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]
_INTERVAL_MAP = {"1D": "1d", "1H": "1h", "4H": "1h"}

# Ordered smallest-first; the loop below picks the first token whose span
# covers the requested range (plus a little slack for weekends/holidays).
_PERIOD_TOKENS = [
    (5, "5d"),
    (30, "1mo"),
    (90, "3mo"),
    (180, "6mo"),
    (365, "1y"),
    (730, "2y"),
    (1825, "5y"),
    (3650, "10y"),
]

# Keys the flexible row parser checks, in priority order, per logical field.
_TICKER_KEYS = ("ticker", "Ticker", "symbol", "Symbol")
_DATE_KEYS = ("Date", "date", "Datetime", "datetime", "index")
_FIELD_KEYS = {
    "open": ("Open", "open"),
    "high": ("High", "high"),
    "low": ("Low", "low"),
    "close": ("Close", "close"),
    "volume": ("Volume", "volume"),
}
# Nested-shape keys: one dataset item per ticker with an embedded row list.
_NESTED_LIST_KEYS = ("history", "data", "rows", "prices", "result", "results")


def _resolve_key() -> str:
    """Return the configured Apify API token, or an empty string when unset."""
    key = os.getenv(_AUTH_ENV, "").strip()
    return "" if key.lower() in _KEY_PLACEHOLDERS else key


def _resolve_actor_id() -> str:
    """Return the configured actor ID, defaulting to the known Yahoo-Finance actor."""
    actor_id = os.getenv(_ACTOR_ID_ENV, "").strip()
    return actor_id or _DEFAULT_ACTOR_ID


def _to_apify_symbol(code: str) -> Optional[str]:
    """Map a project symbol to a bare US-equity ticker, or ``None`` when unsupported.

    Args:
        code: Project symbol such as ``AAPL.US`` or ``AAPL``.

    Returns:
        The upper-cased bare ticker, or ``None`` for symbols that are clearly
        not US equities (HK/A-share suffix, crypto pair).
    """
    upper = code.strip().upper()
    if not upper:
        return None
    if upper.endswith(".US"):
        upper = upper[:-3]
    if "." in upper or "-" in upper:
        return None
    if not upper.isalnum():
        return None
    return upper


def _to_apify_interval(interval: str) -> str:
    normalized = str(interval or "1D").strip()
    return _INTERVAL_MAP.get(normalized, normalized.lower())


def _period_for_range(start_date: str, end_date: str) -> str:
    """Pick the smallest actor ``period`` token that covers [start_date, end_date]."""
    span_days = (pd.Timestamp(end_date) - pd.Timestamp(start_date)).days
    # A little slack beyond the raw calendar span for weekends/holidays.
    span_days = max(span_days + 5, 1)
    for max_days, token in _PERIOD_TOKENS:
        if span_days <= max_days:
            return token
    return "max"


def _first_present(row: dict, keys: tuple) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _iter_flat_rows(items: List[Any]):
    """Yield ``(ticker_or_none, row_dict)`` pairs from a raw dataset payload.

    Each dataset item is either a single bar (optionally tagged with a ticker
    field) or a per-ticker record wrapping a nested list of bars under one of
    ``_NESTED_LIST_KEYS``. Items that match neither shape are skipped.
    """
    for item in items:
        if not isinstance(item, dict):
            continue
        nested = next((item[key] for key in _NESTED_LIST_KEYS if isinstance(item.get(key), list)), None)
        if nested is not None:
            ticker = _first_present(item, _TICKER_KEYS)
            for sub_row in nested:
                if isinstance(sub_row, dict):
                    yield ticker, sub_row
            continue
        yield _first_present(item, _TICKER_KEYS), item


def _rows_to_frames(items: List[Any], symbols: List[str]) -> Dict[str, pd.DataFrame]:
    """Group and normalize dataset rows into one OHLCV frame per requested symbol.

    Args:
        items: Raw dataset items returned by the actor run.
        symbols: Apify-mapped ticker symbols requested in this batch.

    Returns:
        Mapping of ticker to a normalized OHLCV DataFrame (unfiltered by date;
        the caller slices to the requested range). Tickers with no parsed rows
        are omitted.
    """
    symbol_set = {s.upper() for s in symbols}
    single_symbol = symbols[0] if len(symbols) == 1 else None
    per_symbol: Dict[str, List[dict]] = {s: [] for s in symbols}

    for ticker, row in _iter_flat_rows(items):
        date = _first_present(row, _DATE_KEYS)
        if date is None:
            continue
        resolved = ticker.strip().upper() if isinstance(ticker, str) and ticker.strip() else single_symbol
        if resolved is None or resolved not in symbol_set:
            continue
        parsed = {"trade_date": date}
        for field, keys in _FIELD_KEYS.items():
            parsed[field] = _first_present(row, keys)
        per_symbol[resolved].append(parsed)

    frames: Dict[str, pd.DataFrame] = {}
    for symbol, rows in per_symbol.items():
        if not rows:
            continue
        frame = pd.DataFrame(rows)
        index = pd.DatetimeIndex(pd.to_datetime(frame["trade_date"], utc=True, errors="coerce"))
        if getattr(index, "tz", None) is not None:
            index = index.tz_convert(None)
        frame = frame.drop(columns=["trade_date"])
        frame.index = index.normalize()
        frame.index.name = "trade_date"
        frame = frame.apply(pd.to_numeric, errors="coerce").astype("float64")
        frame["volume"] = frame["volume"].fillna(0.0)
        frame = frame.loc[:, _OHLCV_COLUMNS].sort_index()
        frame = frame.dropna(subset=["open", "high", "low", "close"])
        frame = validate_ohlc(frame)
        if not frame.empty:
            frames[symbol] = frame
    return frames


@register
class DataLoader:
    """Fetch US-equity daily OHLCV bars from a hosted Apify Yahoo-Finance actor."""

    name = "apify"
    markets = {"us_equity"}
    requires_auth = True

    def __init__(self) -> None:
        """Initialize the loader (no network or SDK touched at construction)."""
        pass

    def is_available(self) -> bool:
        """Return whether a usable Apify API token is configured."""
        return bool(_resolve_key())

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch OHLCV history keyed by the original project symbols.

        All resolvable symbols are batched into a single actor run (the actor
        accepts a ``tickers`` array), matching how the actor is meant to be
        called; one run failing never aborts a caller with no other pending
        source, but a run that succeeds always yields whatever tickers it
        returned usable rows for.

        Args:
            codes: Project symbols such as ``AAPL.US`` or ``MSFT``.
            start_date: Inclusive start date in ``YYYY-MM-DD`` format.
            end_date: Inclusive end date in ``YYYY-MM-DD`` format.
            interval: Backtest interval; mapped to the actor's yfinance-style
                interval string.
            fields: Ignored; included for interface compatibility.

        Returns:
            Mapping of input symbol to a normalized OHLCV DataFrame. Symbols
            with no usable data are omitted.

        Raises:
            ValueError: If ``start_date`` > ``end_date`` or dates are unparseable.
        """
        del fields
        validate_date_range(start_date, end_date)

        key = _resolve_key()
        if not key:
            logger.warning("apify skipped: %s not configured", _AUTH_ENV)
            return {}

        symbol_to_codes: Dict[str, List[str]] = {}
        for code in codes:
            symbol = _to_apify_symbol(code)
            if symbol is not None:
                symbol_to_codes.setdefault(symbol, []).append(code)
        if not symbol_to_codes:
            return {}

        symbols = list(symbol_to_codes.keys())
        result: Dict[str, pd.DataFrame] = {}
        pending: List[str] = []
        for symbol in symbols:
            cached = loader_cache_get(
                source=self.name,
                symbol=symbol,
                timeframe=interval,
                start_date=start_date,
                end_date=end_date,
                fields=None,
            )
            if cached is not None:
                for code in symbol_to_codes[symbol]:
                    result[code] = cached.copy()
            else:
                pending.append(symbol)

        if pending:
            try:
                frames = self._fetch_batch(pending, start_date, end_date, interval, key)
            except Exception as exc:  # noqa: BLE001 - a bad run must not kill the caller
                logger.warning("apify batch fetch failed for %s: %s", pending, exc)
                frames = {}

            for symbol in pending:
                frame = frames.get(symbol)
                if frame is None or frame.empty:
                    continue
                sliced = frame.loc[start_date:end_date]
                if sliced.empty:
                    continue
                loader_cache_put(
                    source=self.name,
                    symbol=symbol,
                    timeframe=interval,
                    start_date=start_date,
                    end_date=end_date,
                    fields=None,
                    frame=sliced,
                )
                for code in symbol_to_codes[symbol]:
                    result[code] = sliced.copy()
        return result

    def _fetch_batch(
        self,
        symbols: List[str],
        start_date: str,
        end_date: str,
        interval: str,
        key: str,
    ) -> Dict[str, pd.DataFrame]:
        """Run the actor once for every pending symbol and parse its dataset."""
        url = f"{_BASE_URL}/{_resolve_actor_id()}/run-sync-get-dataset-items"
        payload = throttled_post_json(
            url,
            host_key=_HOST_KEY,
            min_interval=resolve_min_interval(_MIN_INTERVAL_ENV, _DEFAULT_MIN_INTERVAL),
            params={"token": key},
            json_body={
                "process": "gh",
                "tickers": symbols,
                "period": _period_for_range(start_date, end_date),
                "interval": _to_apify_interval(interval),
                "rounding": "max",
                "storecsv": "no",
                "delay": 1,
                "proxy": {"useApifyProxy": True},
            },
            timeout=positive_env_float(_TIMEOUT_ENV, _DEFAULT_TIMEOUT),
        )
        if not isinstance(payload, list) or not payload:
            return {}
        return _rows_to_frames(payload, symbols)
