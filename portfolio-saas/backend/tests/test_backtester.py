"""Tests for the continuous walk-forward strategy backtester and Codal re-parser."""
from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from marketdata.models import StrategyBacktestSnapshot
from marketdata.tasks import codal_history_backfill_tick, reparse_codal_artifacts_tick
from portfolio.services import backtester


def _synthetic_returns(n: int = 240, seed: int = 7) -> pd.Series:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01", periods=n, freq="D", tz="UTC")
    vals = 0.0005 + 0.015 * rng.standard_normal(n)
    return pd.Series(vals, index=idx)


def test_evaluate_series_returns_all_eight_strategies():
    rets = _synthetic_returns(240)
    out = backtester.evaluate_series(rets)
    names = [r["strategy_name"] for r in out]
    assert names == [
        "ma_crossover_wf",
        "rsi_mean_reversion_wf",
        "macd_momentum_wf",
        "dual_trend_rsi_wf",
        "bollinger_reversion_wf",
        "donchian_breakout_wf",
        "vol_target_momentum_wf",
        "kama_trend_wf",
    ]
    for row in out:
        assert row["observations"] == 240 - backtester.TRAIN_BARS
        assert 0.0 <= row["share_of_days_invested"] <= 1.0
        assert 0.0 <= row["win_rate"] <= 1.0
        assert row["max_drawdown"] <= 0.0


def test_evaluate_series_short_history_returns_empty():
    rets = _synthetic_returns(100)
    assert backtester.evaluate_series(rets) == []


def test_signals_have_no_lookahead():
    rets = _synthetic_returns(240)
    prices = backtester.signals.price_index_from_returns(rets)
    shocked = prices.copy()
    shocked.iloc[-1] = shocked.iloc[-1] * 10.0

    for _name, (fn, grid) in backtester.STRATEGIES.items():
        p0 = fn(prices, grid[0])
        p1 = fn(shocked, grid[0])
        pd.testing.assert_series_equal(p0.iloc[:-1], p1.iloc[:-1])


@pytest.mark.django_db
def test_run_backtest_batch_upserts_idempotently():
    rets_a = _synthetic_returns(220, seed=1)
    rets_b = _synthetic_returns(220, seed=2)
    df = pd.DataFrame({"AAA": rets_a, "BBB": rets_b})
    df.attrs["periods_per_year"] = 252.0

    with patch("portfolio.services.returns.daily_returns_matrix", return_value=(df, [])):
        n1 = backtester.run_backtest_batch(["AAA", "BBB"], 365)
        n2 = backtester.run_backtest_batch(["AAA", "BBB"], 365)

    assert n1 == 16
    assert n2 == 16
    assert StrategyBacktestSnapshot.objects.count() == 16


def test_reparse_codal_artifacts_tick_skips_when_disabled(settings):
    settings.CODAL_ENABLED = False
    assert reparse_codal_artifacts_tick() == 0


def test_reparse_codal_artifacts_tick_skips_when_queue_full(settings):
    settings.CODAL_ENABLED = True
    with patch("marketdata.tasks._queue_slots", return_value=(0, 1000)):
        assert reparse_codal_artifacts_tick() == 0


def test_codal_history_backfill_tick_is_disabled():
    assert codal_history_backfill_tick() == {
        "status": "disabled",
        "reason": "brsapi_codal_deprecated_403",
    }


@pytest.mark.django_db
def test_run_backtest_batch_loads_candle_returns_and_tags_integrity():
    import datetime as dt
    from decimal import Decimal
    from marketdata import jalali
    from marketdata.models import MarketCandle, SymbolIntegrity

    SymbolIntegrity.objects.create(symbol="FSL", passes_gate=True, reason="ok")
    SymbolIntegrity.objects.create(symbol="FAIL", passes_gate=False, reason="thin")

    start = dt.date.today() - dt.timedelta(days=180)
    rng = np.random.default_rng(11)
    candles = []
    for sym in ("FSL", "FAIL"):
        price = 1000.0
        for i in range(170):
            day = start + dt.timedelta(days=i)
            price *= 1.0 + (0.001 + 0.01 * float(rng.standard_normal()))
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

    written = backtester.run_backtest_batch(["FSL", "FAIL"], 730)
    assert written == 16
    fsl_rows = StrategyBacktestSnapshot.objects.filter(symbol="FSL")
    fail_rows = StrategyBacktestSnapshot.objects.filter(symbol="FAIL")
    assert fsl_rows.count() == 8
    assert fail_rows.count() == 8
    assert all(r.passes_integrity is True for r in fsl_rows)
    assert all(r.passes_integrity is False for r in fail_rows)


def test_brsapi_disabled_refuses_brsapi_url(settings):
    from marketdata.fetchers import RetiredEndpointError, fetch_json

    settings.BRSAPI_ENABLED = False
    with pytest.raises(RetiredEndpointError, match="BRSAPI_ENABLED=0"):
        fetch_json("https://BrsApi.ir/Api/Tsetmc/AllSymbols.php", quota_plan="tsetmc")


@pytest.mark.django_db
def test_prune_superseded_codal_and_runs_keeps_current_version(settings):
    from datetime import timedelta
    from django.utils import timezone
    from marketdata.models import (
        CodalAnnouncement,
        CodalArtifact,
        CodalCandidateFact,
        CodalExtraction,
        CodalReport,
        WorkflowRun,
    )
    from marketdata.tasks import prune_superseded_codal_and_runs

    settings.CODAL_PARSER_VERSION = "7"
    ann = CodalAnnouncement.objects.create(
        tracing_no=990001, symbol="فولاد", title="t", date_publish="1405-01-01",
    )
    rep = CodalReport.objects.create(announcement=ann, parser_version="7", status="parsed")
    art = CodalArtifact.objects.create(
        report=rep, source_url="https://codal.ir/t.html", kind="html", checksum_sha256="abc",
    )
    old_ext = CodalExtraction.objects.create(
        report=rep, artifact=art, checksum_sha256="abc", parser_version="5",
    )
    CodalCandidateFact.objects.create(extraction=old_ext, fact_code="revenue", raw_value="100")
    CodalExtraction.objects.create(
        report=rep, artifact=art, checksum_sha256="abc", parser_version="7",
    )

    old_run = WorkflowRun.objects.create(workflow="t", outcome="success")
    WorkflowRun.objects.filter(pk=old_run.pk).update(created_at=timezone.now() - timedelta(days=10))
    fresh_run = WorkflowRun.objects.create(workflow="t", outcome="success")

    res = prune_superseded_codal_and_runs(keep_days=7, batch_size=100)
    assert res["deleted_extractions"] == 1
    assert res["deleted_runs"] == 1
    assert list(CodalExtraction.objects.values_list("parser_version", flat=True)) == ["7"]
    assert CodalCandidateFact.objects.count() == 0
    assert WorkflowRun.objects.filter(pk=fresh_run.pk).exists()


@pytest.mark.django_db
def test_research_runs_once_per_market_day(monkeypatch):
    """The same closes give the same answers, so a second pass is pure waste."""
    from datetime import datetime
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from django.core.cache import cache

    from marketdata import tasks
    from marketdata.models import MarketCandle

    cache.clear()
    clock = {"hour": 4}
    monkeypatch.setattr(
        tasks.timezone, "now",
        lambda: datetime(2026, 12, 23, clock["hour"], 30, tzinfo=ZoneInfo("Asia/Tehran")),
    )

    def close(date):
        MarketCandle.objects.create(
            symbol="فولاد", timeframe=MarketCandle.ADJUSTED, date_time=date,
            open_price=Decimal(1), high_price=Decimal(1), low_price=Decimal(1), close_price=Decimal(1),
        )

    close("1405-10-01")
    runs = []
    with patch("portfolio.services.factor_scoring.run_factor_scoring_sweep",
               side_effect=lambda window_days: runs.append(window_days)):
        clock["hour"] = 14
        assert tasks.factor_scoring_sweep() == {"reason": "up_to_date"}  # market hours
        clock["hour"] = 4
        tasks.factor_scoring_sweep()
        assert tasks.factor_scoring_sweep() == {"reason": "up_to_date"}
        assert runs == [365, 730, 1095]
        close("1405-10-02")
        tasks.factor_scoring_sweep()
        assert len(runs) == 6


@pytest.mark.django_db
def test_a_backtest_pass_sends_every_chunk_once(monkeypatch):
    from django.core.cache import cache

    from marketdata import tasks
    from portfolio.services import returns

    cache.clear()
    monkeypatch.setattr(
        tasks, "_research_day",
        lambda job: None if cache.get(f"research_pass:{job}") == "1405-10-01" else "1405-10-01",
    )
    monkeypatch.setattr(tasks, "_queue_slots", lambda *a: (18, 0))
    symbols = [f"S{i:04d}" for i in range(170)]
    monkeypatch.setattr(returns, "daily_returns_matrix", lambda **kw: (pd.DataFrame(columns=symbols, index=[0]), {}))
    sent = []
    monkeypatch.setattr(tasks.run_backtest_chunk, "delay", lambda chunk, window: sent.append((chunk[0], window)))
    results = [tasks.backtest_universe_sweep() for _ in range(3)]
    assert [r["dispatched"] for r in results] == [10, 5, 0]
    assert len(sent) == len(set(sent)) == 15  # 5 chunks in each of 3 windows
