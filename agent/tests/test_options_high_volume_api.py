"""API tests for ``GET /options/{ticker}/high-volume``.

Deterministic by construction — ``yahoo_client.get_options`` is monkeypatched
so no network call is made. Loopback ``TestClient`` (127.0.0.1) bypasses
dev-mode auth, matching the convention in ``test_alpha_compare_api.py``.
"""

from __future__ import annotations

from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

import api_server
from backtest.loaders import yahoo_client


def _client() -> TestClient:
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def _chain(expiration_date: int, calls: list[dict], puts: list[dict]) -> dict[str, Any]:
    return {
        "underlyingSymbol": "BBAI",
        "quote": {"regularMarketPrice": 2.78},
        "expirationDates": [expiration_date, expiration_date + 604800],
        "options": [{"expirationDate": expiration_date, "calls": calls, "puts": puts}],
    }


_NEAR = _chain(
    1753387200,
    calls=[
        {"contractSymbol": "BBAI260724C00300000", "strike": 3.0, "lastPrice": 0.03,
         "bid": 0.02, "ask": 0.03, "volume": 4259, "openInterest": 1328,
         "impliedVolatility": 0.846, "inTheMoney": False},
    ],
    puts=[
        {"contractSymbol": "BBAI260724P00250000", "strike": 2.5, "lastPrice": 0.02,
         "bid": 0.01, "ask": 0.02, "volume": 220, "openInterest": 206,
         "impliedVolatility": 0.95, "inTheMoney": True},
    ],
)

_FAR = _chain(
    1753387200 + 604800,
    calls=[
        {"contractSymbol": "BBAI260731C00350000", "strike": 3.5, "lastPrice": 0.015,
         "bid": 0.01, "ask": 0.02, "volume": 531, "openInterest": 1892,
         "impliedVolatility": 0.948, "inTheMoney": False},
    ],
    puts=[],
)


def _fake_get_options(symbol: str, *, expiration: Optional[int] = None) -> dict[str, Any]:
    return _FAR if expiration == _FAR["options"][0]["expirationDate"] else _NEAR


def test_high_volume_options_sorted_by_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yahoo_client, "get_options", _fake_get_options)

    resp = _client().get("/options/bbai/high-volume?expirations=2")
    assert resp.status_code == 200
    body = resp.json()

    assert body["ticker"] == "BBAI"
    assert body["underlying_price"] == 2.78
    assert body["contract_count"] == 3
    volumes = [c["volume"] for c in body["contracts"]]
    assert volumes == sorted(volumes, reverse=True)
    assert body["contracts"][0]["contract_symbol"] == "BBAI260724C00300000"
    assert body["contracts"][0]["volume"] == 4259


def test_high_volume_options_respects_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yahoo_client, "get_options", _fake_get_options)

    resp = _client().get("/options/bbai/high-volume?expirations=2&limit=1")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["contracts"]) == 1
    assert body["contract_count"] == 3


def test_high_volume_options_blank_ticker_rejected() -> None:
    resp = _client().get("/options/%20/high-volume")
    assert resp.status_code == 400


def test_high_volume_options_upstream_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(symbol: str, *, expiration: Optional[int] = None) -> dict[str, Any]:
        raise ValueError("Yahoo options error for BBAI: not found")

    monkeypatch.setattr(yahoo_client, "get_options", _boom)

    resp = _client().get("/options/bbai/high-volume")
    assert resp.status_code == 502
