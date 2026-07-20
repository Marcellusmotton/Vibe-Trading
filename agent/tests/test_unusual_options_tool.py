"""Tests for the get_unusual_options_activity tool.

All HTTP is mocked at ``yahoo_client.get_options`` (the client function the tool
imports), so no test ever reaches a live Yahoo endpoint.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from src.tools import unusual_options_tool as uo


def _contract(**overrides) -> dict:
    base = {
        "contractSymbol": "IBIT250101C00050000",
        "strike": 50.0,
        "lastPrice": 2.5,
        "bid": 2.4,
        "ask": 2.6,
        "volume": 100,
        "openInterest": 100,
        "impliedVolatility": 0.55,
        "inTheMoney": False,
        "expiration": 1750000000,
    }
    base.update(overrides)
    return base


def _sample_result(*, calls=None, puts=None) -> dict:
    return {
        "expirationDates": [1750000000, 1750604800],
        "strikes": [45.0, 50.0, 55.0],
        "options": [
            {
                "expirationDate": 1750000000,
                "calls": calls if calls is not None else [],
                "puts": puts if puts is not None else [],
            }
        ],
    }


class TestUnusualOptionsSuccess:
    """Happy-path envelope shape, ranking, and filtering."""

    def test_flags_high_volume_oi_ratio_contract(self):
        calls = [
            _contract(contractSymbol="UNUSUAL_CALL", volume=1000, openInterest=100),
            _contract(contractSymbol="NORMAL_CALL", volume=120, openInterest=1000),
        ]
        with patch.object(uo.yahoo_client, "get_options", return_value=_sample_result(calls=calls)):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT")

        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["market"] == "us"
        assert payload["source"] == "yahoo"

        data = payload["data"]
        assert data["ticker"] == "IBIT"
        assert data["expiration"] == 1750000000
        assert data["expirations"] == [1750000000, 1750604800]
        assert data["scanned_count"] == 2
        assert data["unusual_count"] == 1

        flagged = data["unusual_contracts"][0]
        assert flagged["contract_symbol"] == "UNUSUAL_CALL"
        assert flagged["option_type"] == "call"
        assert flagged["volume_oi_ratio"] == 10.0

    def test_zero_open_interest_is_flagged_as_infinite_ratio(self):
        calls = [_contract(contractSymbol="NEW_CALL", volume=500, openInterest=0)]
        with patch.object(uo.yahoo_client, "get_options", return_value=_sample_result(calls=calls)):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT")

        payload = json.loads(out)
        flagged = payload["data"]["unusual_contracts"][0]
        assert flagged["contract_symbol"] == "NEW_CALL"
        assert flagged["volume_oi_ratio"] is None

    def test_below_min_volume_ratio_is_not_flagged(self):
        calls = [_contract(volume=150, openInterest=100)]  # ratio 1.5 < default 2.0
        with patch.object(uo.yahoo_client, "get_options", return_value=_sample_result(calls=calls)):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT")
        payload = json.loads(out)
        assert payload["data"]["unusual_count"] == 0
        assert payload["data"]["scanned_count"] == 1

    def test_below_min_volume_is_excluded_even_with_high_ratio(self):
        calls = [_contract(volume=50, openInterest=1)]  # ratio 50 but volume < default 100
        with patch.object(uo.yahoo_client, "get_options", return_value=_sample_result(calls=calls)):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT")
        payload = json.loads(out)
        assert payload["data"]["unusual_count"] == 0

    def test_results_ranked_and_capped_by_top_n(self):
        calls = [
            _contract(contractSymbol=f"C{i}", volume=200 * (i + 1), openInterest=10)
            for i in range(5)
        ]
        with patch.object(uo.yahoo_client, "get_options", return_value=_sample_result(calls=calls)):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT", top_n=2)
        payload = json.loads(out)
        contracts = payload["data"]["unusual_contracts"]
        assert len(contracts) == 2
        # Highest volume (and thus ratio) first.
        assert contracts[0]["contract_symbol"] == "C4"
        assert contracts[1]["contract_symbol"] == "C3"

    def test_custom_thresholds_respected(self):
        calls = [_contract(volume=120, openInterest=100)]  # ratio 1.2
        with patch.object(uo.yahoo_client, "get_options", return_value=_sample_result(calls=calls)):
            out = uo.UnusualOptionsTool().execute(
                ticker="IBIT", min_volume=100, min_volume_oi_ratio=1.1
            )
        payload = json.loads(out)
        assert payload["data"]["unusual_count"] == 1
        assert payload["data"]["criteria"] == {"min_volume": 100, "min_volume_oi_ratio": 1.1}

    def test_explicit_expiration_passed_through(self):
        with patch.object(
            uo.yahoo_client, "get_options", return_value=_sample_result()
        ) as mock_get:
            uo.UnusualOptionsTool().execute(ticker="IBIT", expiration="1750000000")
        _, kwargs = mock_get.call_args
        assert kwargs["expiration"] == 1750000000

    def test_empty_chain_is_ok_with_zero_unusual(self):
        with patch.object(uo.yahoo_client, "get_options", return_value={}):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT")
        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["data"]["unusual_contracts"] == []
        assert payload["data"]["scanned_count"] == 0
        assert payload["data"]["expiration"] is None


class TestUnusualOptionsErrors:
    """Error envelopes: missing ticker, bad params, upstream failure."""

    def test_missing_ticker_returns_error_envelope(self):
        out = uo.UnusualOptionsTool().execute(ticker="  ")
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "required" in payload["error"]

    def test_bad_expiration_returns_error_envelope(self):
        out = uo.UnusualOptionsTool().execute(ticker="IBIT", expiration="not-an-int")
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "epoch" in payload["error"]

    def test_negative_min_volume_returns_error_envelope(self):
        out = uo.UnusualOptionsTool().execute(ticker="IBIT", min_volume=-5)
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "min_volume" in payload["error"]

    def test_non_positive_ratio_returns_error_envelope(self):
        out = uo.UnusualOptionsTool().execute(ticker="IBIT", min_volume_oi_ratio=0)
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "min_volume_oi_ratio" in payload["error"]

    def test_non_positive_top_n_returns_error_envelope(self):
        out = uo.UnusualOptionsTool().execute(ticker="IBIT", top_n=0)
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "top_n" in payload["error"]

    def test_upstream_failure_becomes_error_envelope(self):
        with patch.object(
            uo.yahoo_client,
            "get_options",
            side_effect=RuntimeError("HTTP 429 banned"),
        ):
            out = uo.UnusualOptionsTool().execute(ticker="IBIT")
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "yahoo options request failed" in payload["error"]
        assert "429" in payload["error"]
