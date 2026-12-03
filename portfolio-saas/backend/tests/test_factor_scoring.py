"""Tests for cross-sectional factor scoring & market beta calculation."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import numpy as np
import pytest
from django.core.cache import cache

from marketdata import jalali
from marketdata.models import MarketCandle
from portfolio.services import factor_scoring


@pytest.mark.django_db
def test_run_factor_scoring_sweep_caches_ranked_universe():
    start = dt.date.today() - dt.timedelta(days=180)
    rng = np.random.default_rng(42)
    candles = []
    for sym, drift in (("FAST", 0.004), ("SLOW", -0.001)):
        price = 1000.0
        for i in range(170):
            day = start + dt.timedelta(days=i)
            price *= 1.0 + drift + 0.01 * float(rng.standard_normal())
            candles.append(
                MarketCandle(
                    symbol=sym,
                    timeframe=MarketCandle.ADJUSTED,
                    date_time=jalali.from_gregorian(day),
                    open_price=Decimal(str(round(price, 2))),
                    high_price=Decimal(str(round(price, 2))),
                    low_price=Decimal(str(round(price, 2))),
                    close_price=Decimal(str(round(price, 2))),
                    volume=100,
                )
            )
    MarketCandle.objects.bulk_create(candles)

    res = factor_scoring.run_factor_scoring_sweep(window_days=365)
    assert res["scored"] == 2
    assert res["top_symbol"] == "FAST"

    cached = cache.get(factor_scoring.FACTOR_CACHE_KEY)
    assert cached is not None
    assert cached["universe_size"] == 2
    assert cached["rows"][0]["symbol"] == "FAST"
    assert "beta_126d" in cached["rows"][0]
    assert "composite_score" in cached["rows"][0]
