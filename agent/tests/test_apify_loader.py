"""Tests for apify_loader: auth gating, symbol mapping, parsing, batch fetch.

All HTTP is mocked at :func:`backtest.loaders.apify_loader._run_actor_sync`, so
no test touches a live Apify endpoint.
"""

from unittest.mock import patch

import pandas as pd
import pytest

from backtest.loaders import apify_loader as al
from backtest.loaders.apify_loader import (
    DataLoader,
    _apify_symbol,
    _iter_rows,
    _rows_to_frame,
)


def _flat_row(ticker, date, o, h, l, c, v):
    return {"ticker": ticker, "date": date, "open": o, "high": h, "low": l, "close": c, "volume": v}


_AAPL_ROWS = [
    {"date": "2024-01-03", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 100.0},
    {"date": "2024-01-04", "open": 3.0, "high": 4.0, "low": 2.5, "close": 3.5, "volume": 200.0},
]


class TestRegistration:
    """Loader self-registers with the expected metadata."""

    def test_registered_in_registry(self):
        from backtest.loaders import registry

        registry._ensure_registered()
        assert registry.LOADER_REGISTRY.get("apify") is DataLoader

    def test_metadata(self):
        assert DataLoader.name == "apify"
        assert DataLoader.markets == {"us_equity"}
        assert DataLoader.requires_auth is True


class TestIsAvailable:
    """Availability is gated purely on APIFY_API_TOKEN presence."""

    def test_available_with_token(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        assert DataLoader().is_available() is True

    def test_unavailable_without_token(self, monkeypatch):
        monkeypatch.delenv("APIFY_API_TOKEN", raising=False)
        assert DataLoader().is_available() is False

    def test_unavailable_with_blank_token(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "   ")
        assert DataLoader().is_available() is False


class TestSymbolMapping:
    """US tickers are bare; the .US project suffix is dropped."""

    def test_strips_us_suffix(self):
        assert _apify_symbol("AAPL.US") == "AAPL"

    def test_bare_ticker_uppercased(self):
        assert _apify_symbol("msft") == "MSFT"


class TestIterRows:
    """Flattens both flat (one-row-per-item) and nested per-ticker payloads."""

    def test_flat_rows(self):
        items = [_flat_row("AAPL", "2024-01-03", 1, 2, 0.5, 1.5, 100)]
        out = list(_iter_rows(items))
        assert out == [("AAPL", items[0])]

    def test_nested_rows_under_data_key(self):
        items = [{"ticker": "AAPL", "data": _AAPL_ROWS}]
        out = list(_iter_rows(items))
        assert [t for t, _ in out] == ["AAPL", "AAPL"]
        assert [r for _, r in out] == _AAPL_ROWS

    def test_nested_rows_under_history_key(self):
        items = [{"symbol": "MSFT", "history": _AAPL_ROWS}]
        out = list(_iter_rows(items))
        assert [t for t, _ in out] == ["MSFT", "MSFT"]

    def test_skips_items_without_ticker_or_nesting(self):
        items = [{"date": "2024-01-03", "open": 1.0}]
        assert list(_iter_rows(items)) == []

    def test_non_dict_items_skipped(self):
        assert list(_iter_rows([None, 42, "x"])) == []


class TestRowsToFrame:
    """Pure parsing of extracted row dicts needs no network."""

    def test_sorts_ascending_and_typed(self):
        df = _rows_to_frame(_AAPL_ROWS)
        assert list(df.index) == [pd.Timestamp("2024-01-03"), pd.Timestamp("2024-01-04")]
        assert list(df.columns) == ["open", "high", "low", "close", "volume"]
        assert df.index.name == "trade_date"
        assert df["close"].iloc[0] == 1.5
        for col in df.columns:
            assert df[col].dtype == float

    def test_case_insensitive_field_lookup(self):
        rows = [{"Date": "2024-01-03", "Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 100}]
        df = _rows_to_frame(rows)
        assert df is not None
        assert df["close"].iloc[0] == 1.5

    def test_empty_rows_returns_none(self):
        assert _rows_to_frame([]) is None

    def test_rows_without_date_dropped(self):
        assert _rows_to_frame([{"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}]) is None

    def test_invalid_ohlc_row_dropped(self):
        rows = [
            {"date": "2024-01-03", "open": 1.0, "high": 0.5, "low": 2.0, "close": 1.5, "volume": 100.0},
        ]
        assert _rows_to_frame(rows) is None


class TestFetch:
    """End-to-end fetch with the Actor call mocked."""

    def test_fetch_batches_multiple_tickers_in_one_call(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        items = [
            _flat_row("AAPL", "2024-01-03", 1, 2, 0.5, 1.5, 100),
            _flat_row("AAPL", "2024-01-04", 3, 4, 2.5, 3.5, 200),
            _flat_row("MSFT", "2024-01-03", 10, 20, 5, 15, 1000),
        ]
        with patch.object(al, "_run_actor_sync", return_value=items) as mock_run:
            out = DataLoader().fetch(["AAPL.US", "MSFT.US"], "2024-01-01", "2024-01-31")
        assert set(out) == {"AAPL.US", "MSFT.US"}
        assert len(out["AAPL.US"]) == 2
        assert len(out["MSFT.US"]) == 1
        # One batched Actor call for both tickers, not one per symbol.
        assert mock_run.call_count == 1
        called_tickers = mock_run.call_args[0][0]
        assert set(called_tickers) == {"AAPL", "MSFT"}

    def test_nested_dataset_shape(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        items = [{"ticker": "AAPL", "data": _AAPL_ROWS}]
        with patch.object(al, "_run_actor_sync", return_value=items):
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert set(out) == {"AAPL.US"}
        assert len(out["AAPL.US"]) == 2

    def test_result_trimmed_to_requested_range(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        items = [
            _flat_row("AAPL", "2023-12-31", 9, 9, 9, 9, 9),
            _flat_row("AAPL", "2024-01-15", 1, 2, 0.5, 1.5, 100),
            _flat_row("AAPL", "2024-02-01", 9, 9, 9, 9, 9),
        ]
        with patch.object(al, "_run_actor_sync", return_value=items):
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert list(out["AAPL.US"].index) == [pd.Timestamp("2024-01-15")]

    def test_batch_failure_returns_empty(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        with patch.object(al, "_run_actor_sync", side_effect=RuntimeError("boom")):
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert out == {}

    def test_empty_dataset_symbol_omitted(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        with patch.object(al, "_run_actor_sync", return_value=[]):
            out = DataLoader().fetch(["ZZZZ.US"], "2024-01-01", "2024-01-31")
        assert out == {}

    def test_non_daily_interval_returns_empty(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        with patch.object(al, "_run_actor_sync") as mock_run:
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31", interval="5m")
        assert out == {}
        mock_run.assert_not_called()

    def test_invalid_date_range_raises(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        with pytest.raises(ValueError):
            DataLoader().fetch(["AAPL.US"], "2024-02-01", "2024-01-01")

    def test_missing_token_at_fetch_time_skips_batch(self, monkeypatch):
        monkeypatch.delenv("APIFY_API_TOKEN", raising=False)
        with patch.object(al, "_run_actor_sync") as mock_run:
            out = DataLoader().fetch(["AAPL.US"], "2024-01-01", "2024-01-31")
        assert out == {}
        mock_run.assert_not_called()

    def test_empty_codes_returns_empty_without_call(self, monkeypatch):
        monkeypatch.setenv("APIFY_API_TOKEN", "secret")
        with patch.object(al, "_run_actor_sync") as mock_run:
            out = DataLoader().fetch([], "2024-01-01", "2024-01-31")
        assert out == {}
        mock_run.assert_not_called()


class TestRunActorSyncPayload:
    """The actual HTTP call builds the documented Actor input shape."""

    def test_payload_shape(self, monkeypatch):
        monkeypatch.setenv("VIBE_TRADING_APIFY_ACTOR_ID", "someActorId")

        class _FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                return []

        captured = {}

        def _fake_post(url, params=None, json=None, timeout=None):
            captured["url"] = url
            captured["params"] = params
            captured["json"] = json
            return _FakeResponse()

        with patch.object(al.requests, "post", side_effect=_fake_post):
            al._run_actor_sync(["AAPL", "MSFT"], "2024-01-01", "2024-01-31", token="secret")

        assert captured["url"].endswith("/acts/someActorId/run-sync-get-dataset-items")
        assert captured["params"] == {"token": "secret"}
        body = captured["json"]
        assert body["process"] == "gh"
        assert body["tickers"] == ["AAPL", "MSFT"]
        assert body["start"] == "2024-01-01"
        assert body["end"] == "2024-02-01"  # exclusive end = +1 day
        assert body["interval"] == "1d"
        assert body["proxy"] == {"useApifyProxy": True}
