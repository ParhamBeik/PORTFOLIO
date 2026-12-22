"""Tests for Wave A: Direct TSETMC archive cutover, Codal reparse guard, and TGJU commodity snapshot."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.utils import timezone

from marketdata.models import (
    ArchiveFetchState,
    CodalAnnouncement,
    CodalArtifact,
    CodalReport,
    DailyStockHistory,
    MarketCandle,
    RealLegalHistory,
    ShareholderRecord,
    StockSymbolMetadata,
    StockTransactionTick,
)
from marketdata.sources import tsetmc_direct


SAMPLE_DAILY_ROWS = [
    {
        "dEven": 20261208,
        "hEven": 123000,
        "priceFirst": 10000.0,
        "priceMax": 10500.0,
        "priceMin": 9800.0,
        "pClosing": 10200.0,
        "pDrCotVal": 10300.0,
        "priceYesterday": 10000.0,
        "zTotTran": 1500,
        "qTotTran5J": 500000,
        "qTotCap": 5100000000,
    },
    {
        "dEven": 20261209,
        "hEven": 123000,
        "priceFirst": 5100.0,
        "priceMax": 5300.0,
        "priceMin": 5000.0,
        "pClosing": 5200.0,
        "pDrCotVal": 5250.0,
        "priceYesterday": 5100.0,
        "zTotTran": 1800,
        "qTotTran5J": 1000000,
        "qTotCap": 5200000000,
    },
]

SAMPLE_SHARE_CHANGES = [
    {
        "dEven": 20261209,
        "numberOfShareOld": 1000000,
        "numberOfShareNew": 2000000,
    }
]


def test_build_adjusted_candles_scales_pre_split_rows():
    res = tsetmc_direct.build_adjusted_candles(SAMPLE_DAILY_ROWS, SAMPLE_SHARE_CHANGES)
    candles = res["candle_daily_adjusted"]
    assert len(candles) == 2
    # Pre-split day (20261208 < 20261209) scaled by 0.5x price, 2x volume
    assert candles[0]["close"] == pytest.approx(5100.0)
    assert candles[0]["open"] == pytest.approx(5000.0)
    assert candles[0]["volume"] == 1000000
    # Post-split day unchanged
    assert candles[1]["close"] == pytest.approx(5200.0)
    assert candles[1]["volume"] == 1000000


def test_adapt_trade_ticks_drops_canceled_and_formats_time():
    rows = [
        {"nTran": 1, "hEven": 90512, "pTran": 5200.0, "qTitTran": 100, "canceled": 0},
        {"nTran": 2, "hEven": 90515, "pTran": 5200.0, "qTitTran": 200, "canceled": 1},
    ]
    adapted = tsetmc_direct.adapt_trade_ticks(rows)
    assert adapted == [{"row": 1, "time": "09:05:12", "price": 5200.0, "volume": 100}]


@pytest.mark.django_db
def test_archive_routes_all_six_endpoints_to_tsetmc_direct(settings):
    from marketdata import archive

    cache.clear()
    settings.TSETMC_DIRECT_ENABLED = True
    settings.BRSAPI_ENABLED = False

    StockSymbolMetadata.objects.create(ins_code=35425587644337450, l18="فملی")

    client_type_rows = [
        {
            "recDate": 20261208,
            "buy_I_Count": 100,
            "buy_N_Count": 5,
            "sell_I_Count": 90,
            "sell_N_Count": 10,
            "buy_I_Volume": 300000,
            "buy_N_Volume": 200000,
            "sell_I_Volume": 250000,
            "sell_N_Volume": 250000,
            "buy_I_Value": 3000000000,
            "buy_N_Value": 2000000000,
            "sell_I_Value": 2500000000,
            "sell_N_Value": 2500000000,
        }
    ]
    shareholder_rows = [
        {
            "shareHolderShareID": 9901,
            "shareHolderName": "ایمیدرو",
            "numberOfShares": 5000000,
            "perOfShares": 12.5,
            "changeAmount": 0,
        }
    ]
    tick_rows = [
        {"nTran": 1, "hEven": 93000, "pTran": 5200.0, "qTitTran": 1000000, "canceled": 0}
    ]

    with (
        patch.object(tsetmc_direct, "fetch_daily_history", return_value=SAMPLE_DAILY_ROWS) as m_daily,
        patch.object(tsetmc_direct, "fetch_client_type_history", return_value=client_type_rows),
        patch.object(tsetmc_direct, "fetch_share_changes", return_value=SAMPLE_SHARE_CHANGES),
        patch.object(tsetmc_direct, "fetch_shareholders", return_value=shareholder_rows),
        patch.object(tsetmc_direct, "fetch_trade_history", return_value=tick_rows),
    ):
        for ep in (
            ArchiveFetchState.Endpoint.STOCK_HISTORY_UNADJUSTED,
            ArchiveFetchState.Endpoint.STOCK_HISTORY_ADJUSTED,
            ArchiveFetchState.Endpoint.STOCK_CANDLE_UNADJUSTED,
            ArchiveFetchState.Endpoint.STOCK_CANDLE_ADJUSTED,
            ArchiveFetchState.Endpoint.SHAREHOLDER_RECORDS,
            ArchiveFetchState.Endpoint.STOCK_TRANSACTION_TICKS,
        ):
            state = ArchiveFetchState.objects.create(
                symbol="فملی", endpoint=ep, target_window_days=90
            )
            archive._fetch_and_ingest(state)

    # Daily history was cached across unadj history + unadj candle + adj candle (1 HTTP call)
    assert m_daily.call_count == 1
    assert DailyStockHistory.objects.filter(symbol="فملی").count() == 2
    assert RealLegalHistory.objects.filter(symbol="فملی").count() == 1
    assert MarketCandle.objects.filter(symbol="فملی", timeframe="1d_unadj").count() == 2
    assert MarketCandle.objects.filter(symbol="فملی", timeframe="1d_adj").count() == 2
    assert ShareholderRecord.objects.filter(symbol="فملی").count() == 1
    assert StockTransactionTick.objects.filter(symbol="فملی").count() == 1


@pytest.mark.django_db
def test_reparse_codal_does_not_loop_current_version_needs_review(settings):
    from marketdata import tasks

    settings.CODAL_ENABLED = True
    settings.CODAL_PARSER_VERSION = "7"

    ann = CodalAnnouncement.objects.create(
        tracing_no=880001, symbol="فولاد", title="t", date_publish="1405-09-01"
    )
    rep = CodalReport.objects.create(
        announcement=ann, parser_version="7", status=CodalReport.Status.NEEDS_REVIEW
    )
    CodalReport.objects.filter(pk=rep.pk).update(updated_at=timezone.now() - timedelta(days=2))
    CodalArtifact.objects.create(
        report=rep,
        source_url="https://codal.ir/a.html",
        kind=CodalArtifact.Kind.HTML,
        fetch_status=CodalArtifact.FetchStatus.STORED,
    )

    with patch.object(tasks, "_queue_slots", return_value=(10, 0)), patch.object(
        tasks, "_dispatch_codal_ids", return_value=0
    ) as m_disp:
        dispatched = tasks.reparse_codal_artifacts_tick()

    assert dispatched == 0
    assert m_disp.call_count == 0


def test_commodity_snapshot_uses_tgju_when_brsapi_disabled(settings):
    from marketdata import tasks
    from marketdata.sources import tgju

    settings.BRSAPI_ENABLED = False
    settings.TGJU_ENABLED = True
    sample = [{"symbol": "IR_GOLD_18K", "price": "45000000", "unit": "ریال"}]
    with patch.object(tgju, "live_rows", return_value=sample):
        rows = tasks._market_snapshot_payload("commodity", "commodity", "")
    assert rows == [{"symbol": "IR_GOLD_18K", "price": "45000000", "unit": "ریال"}]


@pytest.mark.django_db
def test_missing_ins_code_is_a_failure_and_keeps_the_stored_counts(settings):
    """An empty result used to read as "nothing owed" and stamp the state complete."""
    from marketdata import archive

    settings.TSETMC_DIRECT_ENABLED = True
    settings.BRSAPI_ENABLED = False
    state = ArchiveFetchState.objects.create(
        symbol="بدون‌کد", endpoint=ArchiveFetchState.Endpoint.STOCK_CANDLE_ADJUSTED,
        target_window_days=90, stored_rows=1200, expected_rows=1200,
    )

    archive.run_archive_state(state.pk)

    state.refresh_from_db()
    assert not state.verified_complete
    assert state.consecutive_failures == 1
    assert "No ins_code" in state.last_error
    assert state.last_success_at is None
    assert state.stored_rows == 1200


@pytest.mark.django_db
@pytest.mark.parametrize("recent_symbols, alerts", [(10, False), (4, True), (0, True)])
def test_lost_stock_coverage_alerts_even_while_other_prices_flow(recent_symbols, alerts):
    from marketdata.jalali import days_ago
    from marketdata.tasks import operational_health_check

    for age, symbols in ((20, 10), (3, recent_symbols)):
        for i in range(symbols):
            DailyStockHistory.objects.create(symbol=f"S{i}", date=days_ago(age))

    with patch("config.observability.notify") as notify:
        operational_health_check()

    fired = {call.args[0]: call.args[1] for call in notify.call_args_list}
    assert ("stock-history-coverage-drop" in fired) is alerts
    if alerts:
        assert fired["stock-history-coverage-drop"]["recent"] == recent_symbols
        assert fired["stock-history-coverage-drop"]["baseline"] == 10
