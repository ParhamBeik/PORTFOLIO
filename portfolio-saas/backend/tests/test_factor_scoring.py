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


def test_compute_symbol_factors_handles_constant_series_without_warning():
    import warnings
    import pandas as pd

    idx = pd.date_range("2025-01-01", periods=180, freq="D", tz="UTC")
    flat = pd.Series(0.0, index=idx)
    mkt = pd.Series(np.linspace(-0.01, 0.01, 180), index=idx)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        res = factor_scoring.compute_symbol_factors(flat, market_returns=mkt)
    assert res is not None
    assert res["corr_126d"] == 0.0
    assert not any("invalid value encountered" in str(w.message) for w in caught)


@pytest.mark.django_db
def test_run_correlation_regime_sweep_caches_eigen_summary():
    start = dt.date.today() - dt.timedelta(days=180)
    rng = np.random.default_rng(7)
    candles = []
    for sym in ("S1", "S2", "S3", "S4", "S5"):
        price = 1000.0
        for i in range(170):
            day = start + dt.timedelta(days=i)
            price *= 1.0 + 0.001 + 0.015 * float(rng.standard_normal())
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

    res = factor_scoring.run_correlation_regime_sweep(top_n=10, window_days=180)
    assert res["symbols_count"] == 5
    assert 0.0 <= res["absorption_ratio_pc1"] <= 1.0
    cached = cache.get(factor_scoring.CORR_REGIME_CACHE_KEY)
    assert cached is not None
    assert cached["symbols_count"] == 5
