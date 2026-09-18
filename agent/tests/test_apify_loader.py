"""Tests for the Apify (hosted Yahoo-Finance actor) US-equity OHLCV loader.

All HTTP is mocked at :func:`backtest.loaders._http.throttled_post_json` (imported
into the loader module as ``throttled_post_json``), so no test touches a live
Apify endpoint.
"""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest

from backtest.loaders.apify_loader import (
    DataLoader,
    _period_for_range,
    _resolve_key,
    _rows_to_frames,
    _to_apify_symbol,
)


# ---------------------------------------------------------------------------
# Symbol mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code, expected",
    [
        ("AAPL.US", "AAPL"),
        ("AAPL", "AAPL"),
        ("msft", "MSFT"),
        ("00700.HK", None),
        ("000001.SZ", None),
        ("BTC-USDT", None),
        ("", None),
    ],
)
def test_to_apify_symbol(code: str, expected) -> None:
    assert _to_apify_symbol(code) == expected


# ---------------------------------------------------------------------------
# Period-token selection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "start, end, expected",
    [
        ("2024-01-01", "2024-01-01", "5d"),
        ("2024-01-01", "2024-01-20", "1mo"),
        ("2024-01-01", "2024-11-01", "1y"),
        ("2015-01-01", "2024-12-31", "max"),
    ],
)
def test_period_for_range(start: str, end: str, expected: str) -> None:
    assert _period_for_range(start, end) == expected


# ---------------------------------------------------------------------------
# Key resolution / availability
# ---------------------------------------------------------------------------


def test_is_available_false_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APIFY_API_TOKEN", raising=False)
    assert DataLoader().is_available() is False


def test_is_available_false_for_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "your_apify_api_token")
    assert DataLoader().is_available() is False
    assert _resolve_key() == ""


def test_is_available_true_with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    assert DataLoader().is_available() is True


# ---------------------------------------------------------------------------
# Row parsing (flat and nested shapes)
# ---------------------------------------------------------------------------


def _flat_items() -> list[dict]:
    return [
        {"ticker": "AAPL", "Date": "2024-01-02", "Open": 187.15, "High": 188.44, "Low": 183.89, "Close": 185.64, "Volume": 82488700},
        {"ticker": "AAPL", "Date": "2024-01-03", "Open": 184.22, "High": 185.88, "Low": 183.43, "Close": 184.25, "Volume": 58414500},
        {"symbol": "MSFT", "date": "2024-01-02", "open": 370.0, "high": 372.0, "low": 368.0, "close": 371.0, "volume": 1000000},
    ]


def _nested_items() -> list[dict]:
    return [
        {
            "ticker": "AAPL",
            "history": [
                {"Date": "2024-01-02", "Open": 187.15, "High": 188.44, "Low": 183.89, "Close": 185.64, "Volume": 82488700},
                {"Date": "2024-01-03", "Open": 184.22, "High": 185.88, "Low": 183.43, "Close": 184.25, "Volume": 58414500},
            ],
        }
    ]


def test_rows_to_frames_flat_shape() -> None:
    frames = _rows_to_frames(_flat_items(), ["AAPL", "MSFT"])
    assert set(frames.keys()) == {"AAPL", "MSFT"}
    aapl = frames["AAPL"]
    assert list(aapl.columns) == ["open", "high", "low", "close", "volume"]
    assert aapl.index.name == "trade_date"
    assert len(aapl) == 2
    assert len(frames["MSFT"]) == 1


def test_rows_to_frames_nested_shape() -> None:
    frames = _rows_to_frames(_nested_items(), ["AAPL"])
    assert "AAPL" in frames
    assert len(frames["AAPL"]) == 2


def test_rows_to_frames_single_symbol_untagged_rows() -> None:
    # A batch of one symbol: rows with no ticker/symbol field still resolve.
    items = [
        {"Date": "2024-01-02", "Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 100},
    ]
    frames = _rows_to_frames(items, ["AAPL"])
    assert "AAPL" in frames


def test_rows_to_frames_unknown_ticker_dropped() -> None:
    items = [{"ticker": "TSLA", "Date": "2024-01-02", "Open": 1, "High": 2, "Low": 0.5, "Close": 1.5, "Volume": 1}]
    frames = _rows_to_frames(items, ["AAPL"])
    assert frames == {}


def test_rows_to_frames_empty_returns_empty_dict() -> None:
    assert _rows_to_frames([], ["AAPL"]) == {}


# ---------------------------------------------------------------------------
# fetch() behavior (HTTP mocked)
# ---------------------------------------------------------------------------


def test_fetch_returns_normalized_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    with patch(
        "backtest.loaders.apify_loader.throttled_post_json",
        return_value=_flat_items(),
    ) as mock_post:
        out = DataLoader().fetch(["AAPL.US", "MSFT.US"], "2024-01-01", "2024-01-05")

    assert "AAPL.US" in out
    assert "MSFT.US" in out
    df = out["AAPL.US"]
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]

    url = mock_post.call_args.args[0]
    assert url.endswith("/run-sync-get-dataset-items")
    assert "3ThU47mCoIXQUkYDh" in url
    assert mock_post.call_args.kwargs["params"] == {"token": "real-token-123"}
    body = mock_post.call_args.kwargs["json_body"]
    assert body["process"] == "gh"
    assert set(body["tickers"]) == {"AAPL", "MSFT"}
    assert body["proxy"] == {"useApifyProxy": True}


def test_fetch_without_key_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APIFY_API_TOKEN", raising=False)
    with patch("backtest.loaders.apify_loader.throttled_post_json") as mock_post:
        out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-05")
    assert out == {}
    mock_post.assert_not_called()


def test_fetch_skips_non_us_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    with patch("backtest.loaders.apify_loader.throttled_post_json") as mock_post:
        out = DataLoader().fetch(["00700.HK", "BTC-USDT"], "2024-01-01", "2024-01-05")
    assert out == {}
    mock_post.assert_not_called()


def test_fetch_run_failure_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    with patch("backtest.loaders.apify_loader.throttled_post_json", side_effect=RuntimeError("boom")):
        out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-05")
    assert out == {}


def test_fetch_empty_payload_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    with patch("backtest.loaders.apify_loader.throttled_post_json", return_value=[]):
        out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-05")
    assert out == {}


def test_fetch_rejects_bad_date_range(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    with pytest.raises(ValueError):
        DataLoader().fetch(["AAPL.US"], "2024-02-01", "2024-01-01")


def test_fetch_filters_to_requested_range(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APIFY_API_TOKEN", "real-token-123")
    items = [
        {"ticker": "AAPL", "Date": "2023-12-01", "Open": 1, "High": 2, "Low": 0.5, "Close": 1.5, "Volume": 1},
        {"ticker": "AAPL", "Date": "2024-01-02", "Open": 1, "High": 2, "Low": 0.5, "Close": 1.5, "Volume": 1},
    ]
    with patch("backtest.loaders.apify_loader.throttled_post_json", return_value=items):
        out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-05")
    assert len(out["AAPL.US"]) == 1
    assert out["AAPL.US"].index[0] == pd.Timestamp("2024-01-02")


# ---------------------------------------------------------------------------
# Registry integration
# ---------------------------------------------------------------------------


def test_loader_self_registers() -> None:
    import backtest.loaders.apify_loader  # noqa: F401  (import triggers @register)
    from backtest.loaders.registry import LOADER_REGISTRY

    assert "apify" in LOADER_REGISTRY
    cls = LOADER_REGISTRY["apify"]
    assert cls.markets == {"us_equity"}
    assert cls.requires_auth is True
