"""Unit tests for direct TSETMC endpoint mappings and payload parsers."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from marketdata.sources import tsetmc_direct
from marketdata.sources.http import SourceResponseError


def test_tsetmc_endpoints_include_all_nine_verified_paths():
    expected = {
        "instrument_info",
        "closing_price_info",
        "daily_history",
        "best_limits",
        "trade_last",
        "market_watch",
        "client_type",
        "shareholders",
        "share_change",
    }
    assert set(tsetmc_direct.ENDPOINTS) == expected
    assert tsetmc_direct.ENDPOINTS["trade_last"] == "/api/Trade/GetTrade/{ins_code}"


def test_tsetmc_fetch_helpers_parse_live_shapes(settings):
    settings.TSETMC_DIRECT_ENABLED = True
    payloads = {
        "daily_history": {"closingPriceDaily": [{"dEven": 20261201, "pClosing": 1234}]},
        "trade_last": {"trade": [{"nTran": 1, "hEven": 101500, "pTran": 1234}]},
        "client_type": {"clientType": [{"buy_I_Volume": 100}]},
        "shareholders": {"shareHolder": [{"shareHolderName": "Test"}]},
        "share_change": {"instrumentShareChange": [{"numberOfShareNew": 2000}]},
    }

    def fake_fetch(url, **kwargs):
        for name, tpl in tsetmc_direct.ENDPOINTS.items():
            if tpl.format(ins_code="123") in url:
                return payloads[name]
        raise AssertionError(f"Unexpected url: {url}")

    with patch("marketdata.sources.tsetmc_direct.fetch", side_effect=fake_fetch):
        assert len(tsetmc_direct.fetch_daily_history("123")) == 1
        assert len(tsetmc_direct.fetch_intraday_trades("123")) == 1
        assert len(tsetmc_direct.fetch_client_type("123")) == 1
        assert len(tsetmc_direct.fetch_shareholders("123")) == 1
        assert len(tsetmc_direct.fetch_share_changes("123")) == 1


def test_tsetmc_fetch_raises_when_disabled(settings):
    settings.TSETMC_DIRECT_ENABLED = False
    settings.IRAN_EGRESS_PROXY = ""
    with pytest.raises(SourceResponseError):
        tsetmc_direct.fetch_client_type("123")
