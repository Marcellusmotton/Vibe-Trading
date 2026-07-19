"""Apify-backed loader: US-equity daily OHLCV via a hosted Yahoo Finance actor.

This loader drives an Apify Actor that wraps ``yfinance`` behind Apify's
managed proxy pool, so it can serve as a US-equity fallback when direct
Yahoo/yfinance access from this process is IP-banned or otherwise blocked.
It calls the Actor's ``run-sync-get-dataset-items`` endpoint, which starts
the run and blocks until it finishes (or the platform's sync timeout is hit),
returning the dataset items directly in the HTTP response body — no separate
poll-for-completion loop is needed, unlike a raw ``runs`` + ``datasets`` call.

  POST https://api.apify.com/v2/acts/{actorId}/run-sync-get-dataset-items
      ?token={APIFY_API_TOKEN}

Actor input mirrors its historical-data ("gh") mode: ``tickers`` (bare
symbols), an explicit ``start``/``end`` date window (used instead of the
Actor's relative ``period`` shorthand so an arbitrary backtest range can be
requested precisely), ``interval``, and ``proxy.useApifyProxy``. Only daily
bars (``1D``) are supported.

Auth: set ``APIFY_API_TOKEN`` in the environment. The target Actor ID
defaults to the public Yahoo Finance actor this loader was built against, and
can be overridden with ``VIBE_TRADING_APIFY_ACTOR_ID`` to point at a
compatible fork.

Dataset items are parsed defensively since the Actor's exact item shape is
not part of any stable contract: each item may be either one row (identified
by a ``ticker``/``symbol`` field) or one per-ticker document nesting its rows
under a ``data``/``history``/``prices``/``quotes`` list. Field lookups are
case-insensitive so ``Open``/``open``, ``Date``/``date``, etc. all match.
"""

from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

from backtest.loaders.base import (
    loader_cache_get,
    loader_cache_put,
    positive_env_float,
    retry_with_budget,
    validate_date_range,
    validate_ohlc,
)
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

_AUTH_ENV = "APIFY_API_TOKEN"
_ACTOR_ID_ENV = "VIBE_TRADING_APIFY_ACTOR_ID"
_DEFAULT_ACTOR_ID = "3ThU47mCoIXQUkYDh"

_API_BASE = "https://api.apify.com/v2"

_TIMEOUT_ENV = "VIBE_TRADING_APIFY_TIMEOUT"
_DEFAULT_TIMEOUT_S = 120.0

_HTTP_TIMEOUT_S = 150.0

_OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]

# Alternate keys accepted for each normalized field, checked case-insensitively.
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "trade_date", "timestamp", "datetime"),
    "ticker": ("ticker", "symbol", "code"),
    "open": ("open",),
    "high": ("high",),
    "low": ("low",),
    "close": ("close",),
    "volume": ("volume",),
}

# Keys that, when present on an item, hold a nested list of per-row records for
# one ticker rather than being a row themselves.
_NESTED_ROW_KEYS = ("data", "history", "prices", "quotes", "rows")


def _api_token() -> str:
    """Return the Apify API token from the environment, stripped (``""`` if unset)."""
    return os.getenv(_AUTH_ENV, "").strip()


def _actor_id() -> str:
    """Return the configured Actor ID, honoring the env override."""
    return os.getenv(_ACTOR_ID_ENV, "").strip() or _DEFAULT_ACTOR_ID


def _timeout_s() -> float:
    """Resolve the wall-clock budget for one batch run, honoring the env override."""
    return positive_env_float(_TIMEOUT_ENV, _DEFAULT_TIMEOUT_S)


def _apify_symbol(code: str) -> str:
    """Translate a project symbol into the bare ticker this Actor expects.

    Args:
        code: Project-side symbol, e.g. ``AAPL`` or ``AAPL.US``.

    Returns:
        The bare ticker (``.US`` suffix stripped, upper-cased).
    """
    cleaned = code.strip().upper()
    if cleaned.endswith(".US"):
        cleaned = cleaned[: -len(".US")]
    return cleaned


def _exclusive_end(end_date: str) -> str:
    """Convert the project-inclusive end date to the Actor's exclusive end."""
    return (pd.Timestamp(end_date).normalize() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")


def _lookup(item: dict, field: str) -> Any:
    """Case-insensitively look up one of ``field``'s aliases in ``item``."""
    if not isinstance(item, dict):
        return None
    lowered = {str(key).lower(): value for key, value in item.items()}
    for alias in _FIELD_ALIASES[field]:
        if alias in lowered:
            return lowered[alias]
    return None


def _row_ticker(item: dict) -> Optional[str]:
    value = _lookup(item, "ticker")
    return str(value).strip().upper() if value else None


def _iter_rows(items: List[Any]):
    """Yield ``(ticker, row_dict)`` pairs, flattening any per-ticker nesting.

    Handles both a flat list of one-row-per-item records (each carrying its
    own ``ticker``/``symbol``) and a list of per-ticker documents whose rows
    live under a nested ``data``/``history``/``prices``/``quotes`` list.
    """
    for item in items:
        if not isinstance(item, dict):
            continue
        ticker = _row_ticker(item)
        nested = None
        for key in _NESTED_ROW_KEYS:
            candidate = item.get(key)
            if isinstance(candidate, list):
                nested = candidate
                break
        if nested is not None:
            for sub_item in nested:
                if not isinstance(sub_item, dict):
                    continue
                row_ticker = _row_ticker(sub_item) or ticker
                if row_ticker:
                    yield row_ticker, sub_item
            continue
        if ticker:
            yield ticker, item


def _rows_to_frame(rows: List[dict]) -> Optional[pd.DataFrame]:
    """Convert one ticker's row dicts into the normalized OHLCV frame."""
    parsed = []
    for row in rows:
        date = _lookup(row, "date")
        if date is None:
            continue
        parsed.append(
            {
                "trade_date": date,
                "open": _lookup(row, "open"),
                "high": _lookup(row, "high"),
                "low": _lookup(row, "low"),
                "close": _lookup(row, "close"),
                "volume": _lookup(row, "volume"),
            }
        )
    if not parsed:
        return None

    frame = pd.DataFrame(parsed)
    index = pd.DatetimeIndex(pd.to_datetime(frame["trade_date"], utc=True, errors="coerce"))
    if getattr(index, "tz", None) is not None:
        index = index.tz_convert(None)
    frame = frame.drop(columns=["trade_date"])
    frame.index = index.normalize()
    frame.index.name = "trade_date"

    frame = frame.apply(pd.to_numeric, errors="coerce")
    frame = frame.astype("float64")
    frame["volume"] = frame["volume"].fillna(0.0)
    frame = frame.loc[:, _OHLCV_COLUMNS].sort_index()
    frame = frame[~frame.index.duplicated(keep="last")]
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    frame = validate_ohlc(frame)
    return frame if not frame.empty else None


def _run_actor_sync(
    tickers: List[str], start_date: str, end_date: str, *, token: str,
) -> Any:
    """Run the Actor synchronously and return its raw dataset items.

    Args:
        tickers: Bare tickers to request in one batched call.
        start_date: Inclusive start date, ``YYYY-MM-DD``.
        end_date: Inclusive end date, ``YYYY-MM-DD`` (converted to the
            Actor's exclusive end before the call).
        token: Resolved Apify API token.

    Returns:
        The decoded JSON body — normally a list of dataset items.

    Raises:
        requests.RequestException: Propagated for the caller's retry policy.
    """
    url = f"{_API_BASE}/acts/{_actor_id()}/run-sync-get-dataset-items"
    payload = {
        "process": "gh",
        "tickers": tickers,
        "start": start_date,
        "end": _exclusive_end(end_date),
        "interval": "1d",
        "rounding": "max",
        "storecsv": "no",
        "delay": 3,
        "proxy": {"useApifyProxy": True},
    }
    response = requests.post(
        url,
        params={"token": token},
        json=payload,
        timeout=_HTTP_TIMEOUT_S,
    )
    response.raise_for_status()
    return response.json()


@register
class DataLoader:
    """Apify-hosted Yahoo Finance Actor loader for US-equity OHLCV (key-gated)."""

    name = "apify"
    markets = {"us_equity"}
    requires_auth = True

    def __init__(self) -> None:
        pass

    def is_available(self) -> bool:
        """Available when ``APIFY_API_TOKEN`` is set to a non-empty value."""
        return bool(_api_token())

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch daily OHLCV bars for every symbol in one batched Actor run.

        Unlike the per-symbol REST loaders, this fetches every requested
        ticker in a single Actor call (the Actor accepts a ``tickers`` array
        natively), then splits the result back out per symbol. Cached
        symbols are served without touching the network at all; only the
        symbols still missing from the cache are sent to the Actor.

        Args:
            codes: Project symbols (e.g. ``["AAPL", "MSFT.US"]``).
            start_date: Inclusive start date, ``YYYY-MM-DD``.
            end_date: Inclusive end date, ``YYYY-MM-DD``.
            interval: Bar size; only ``"1D"`` is supported (others skipped).
            fields: Ignored — the Actor returns a fixed OHLCV schema.

        Returns:
            Mapping ``{symbol: DataFrame(trade_date, open, high, low, close,
            volume)}`` for every symbol that returned non-empty data.

        Raises:
            ValueError: If ``start_date`` > ``end_date`` (via
                :func:`validate_date_range`).
        """
        del fields
        validate_date_range(start_date, end_date)

        if interval != "1D":
            logger.warning("apify only supports 1D bars; got interval=%r", interval)
            return {}

        if not codes:
            return {}

        token = _api_token()
        if not token:
            logger.warning("apify fetch skipped: %s not set", _AUTH_ENV)
            return {}

        symbol_groups: Dict[str, List[str]] = defaultdict(list)
        for code in codes:
            symbol_groups[_apify_symbol(code)].append(code)

        results: Dict[str, pd.DataFrame] = {}
        pending: List[str] = []
        for ticker in symbol_groups:
            cached = loader_cache_get(
                source=self.name,
                symbol=ticker,
                timeframe=interval,
                start_date=start_date,
                end_date=end_date,
                fields=None,
            )
            if cached is not None:
                for original_code in symbol_groups[ticker]:
                    results[original_code] = cached.copy()
            else:
                pending.append(ticker)

        if not pending:
            return results

        try:
            deadline = time.monotonic() + _timeout_s()
            items = retry_with_budget(
                lambda: _run_actor_sync(pending, start_date, end_date, token=token),
                transient=(requests.RequestException,),
                deadline=deadline,
                label=f"apify actor fetch for {pending}",
            )
        except Exception as exc:
            logger.warning("apify batch fetch failed for %s: %s", pending, exc)
            return results

        rows_by_ticker: Dict[str, List[dict]] = defaultdict(list)
        if isinstance(items, list):
            for ticker, row in _iter_rows(items):
                rows_by_ticker[ticker].append(row)

        for ticker in pending:
            try:
                frame = _rows_to_frame(rows_by_ticker.get(ticker, []))
                if frame is None or frame.empty:
                    continue
                # Actor windows are best-effort; trim to the exact requested range.
                frame = frame.loc[
                    (frame.index >= pd.Timestamp(start_date))
                    & (frame.index <= pd.Timestamp(end_date))
                ]
                if frame.empty:
                    continue
                loader_cache_put(
                    source=self.name,
                    symbol=ticker,
                    timeframe=interval,
                    start_date=start_date,
                    end_date=end_date,
                    fields=None,
                    frame=frame,
                )
                for original_code in symbol_groups[ticker]:
                    results[original_code] = frame.copy()
            except Exception as exc:
                logger.warning("apify failed to parse result for %s: %s", ticker, exc)

        return results
