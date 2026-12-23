"""Adjusted share prices: one closing rule, dividends included, one base."""
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command

from marketdata import adjustment, archive
from marketdata.models import (
    ArchiveFetchState,
    DailyStockHistory,
    MarketCandle,
    MarketInstrument,
    StockSymbolMetadata,
)
from marketdata.sources import tsetmc_direct


def exchange_row(deven, last, official, reference, volume=1000):
    return {
        "dEven": deven, "hEven": 123000, "priceFirst": last, "priceMax": last, "priceMin": last,
        "pDrCotVal": last, "pClosing": official, "priceYesterday": reference,
        "zTotTran": 5, "qTotTran5J": volume, "qTotCap": 1,
    }


# 1405-09-15 .. 09-18. A 200 rial dividend (1,000 -> 800) opens the third day.
DIVIDEND = [
    exchange_row(20261206, 990, 1000, 1000),
    exchange_row(20261207, 1010, 1000, 1000),
    exchange_row(20261208, 808, 800, 800),
    exchange_row(20261209, 820, 810, 800),
]


def store(symbol, rows, adjusted):
    """Raw history as the exchange tells it, adjusted candles as given."""
    for rec, close in zip(rows, adjusted):
        day = tsetmc_direct._deven_to_jalali(rec["dEven"])
        DailyStockHistory.objects.create(
            symbol=symbol, date=day, pf=rec["priceFirst"], pmax=rec["priceMax"],
            pmin=rec["priceMin"], pl=rec["pDrCotVal"], pc=rec["pClosing"],
            py=rec["priceYesterday"], tvol=rec["qTotTran5J"],
        )
        if close is not None:
            MarketCandle.objects.create(
                symbol=symbol, timeframe="1d_adj", date_time=day, open_price=close,
                high_price=close, low_price=close, close_price=close, volume=1000,
            )


def closes(symbol, timeframe="1d_adj"):
    return [float(v) for v in MarketCandle.objects.filter(
        symbol=symbol, timeframe=timeframe,
    ).order_by("date_time").values_list("close_price", flat=True)]


def test_a_dividend_is_adjusted_and_the_close_is_the_last_trade():
    candles = tsetmc_direct.build_adjusted_candles(DIVIDEND)["candle_daily_adjusted"]
    assert [c["close"] for c in candles] == [792, 808, 808, 820]
    raw = tsetmc_direct.adapt_candles_unadjusted(DIVIDEND)["candle_daily"]
    assert [c["close"] for c in raw] == [990, 1010, 808, 820]


def test_an_untraded_day_carries_the_reference_forward():
    # The reference moves on a day with no trade; skipping it would lose the dividend.
    rows = [DIVIDEND[1], exchange_row(20261208, 1010, 800, 800, volume=0),
            exchange_row(20261209, 820, 810, 800)]
    candles = tsetmc_direct.build_adjusted_candles(rows)["candle_daily_adjusted"]
    assert [c["close"] for c in candles] == [808, 820]


def test_a_block_line_keeps_raw_prices():
    candles = tsetmc_direct.build_adjusted_candles(DIVIDEND, secondary_line=True)
    assert [c["close"] for c in candles["candle_daily_adjusted"]] == [990, 1010, 808, 820]


@pytest.mark.django_db
def test_stale_base_is_found_repaired_and_stays_repaired():
    store("نمونه", DIVIDEND, [990, 1010, 808, 820])  # never re-based after the dividend
    changes = adjustment.stale_candles("نمونه")
    assert len(changes) == 2
    adjustment.rebase(changes)
    assert closes("نمونه") == [792, 808, 808, 820]
    assert adjustment.stale_candles("نمونه") == []


@pytest.mark.django_db
def test_days_before_the_reference_is_reliable_move_as_one_block():
    # The old provider's 1394 raise (100 -> 50) is absent from the reference price.
    old = [exchange_row(20150401, 100, 100, 100), exchange_row(20150402, 50, 50, 100)]
    store("قدیم", [*old, *DIVIDEND], [50, 50, 990, 1010, 808, 820])
    adjustment.rebase(adjustment.stale_candles("قدیم"))
    assert closes("قدیم") == [40, 40, 792, 808, 808, 820]
    assert adjustment.stale_candles("قدیم") == []


@pytest.mark.django_db
def test_a_cheap_share_is_not_rescaled_again_on_every_run():
    # 0.4 rial off is the old provider's rounding, although it is 1% of 40 rial.
    old = [exchange_row(20150401, 100, 100, 100)]
    new = [exchange_row(20261206, 40, 40, 40)]
    store("ارزان", [*old, *new], [100, 40.4])
    assert adjustment.stale_candles("ارزان") == []


@pytest.mark.django_db
def test_nothing_is_rebased_until_the_raw_history_has_the_newest_day():
    # The candle lane saw the dividend first; its rows are already right.
    store("نمونه", DIVIDEND, [792, 808, 808, 820])
    DailyStockHistory.objects.filter(symbol="نمونه", date__gte="1405-09-17").delete()
    assert adjustment.stale_candles("نمونه") == []


@pytest.mark.django_db
def test_block_lines_are_left_alone():
    MarketInstrument.objects.create(source="tsetmc", symbol="نمونه", category="stock")
    store("نمونه2", DIVIDEND, [990, 1010, 808, 820])
    assert adjustment.stale_candles("نمونه2") == []


@pytest.mark.django_db
@pytest.mark.parametrize("enabled, first", [(False, 990), (True, 792)])
def test_archive_rebases_old_rows_only_when_switched_on(settings, enabled, first):
    settings.TSETMC_DIRECT_ENABLED = True
    settings.ADJUSTED_CANDLE_REBASE = enabled
    StockSymbolMetadata.objects.create(ins_code=1, l18="نمونه")
    # Ten later days push the old rows out of the ten-row refresh window.
    later = [exchange_row(20261210 + i, 820, 810, 810) for i in range(10)]
    store("نمونه", [*DIVIDEND, *later], [990, 1010, 808, 820])
    state = ArchiveFetchState.objects.create(
        symbol="نمونه", endpoint=ArchiveFetchState.Endpoint.STOCK_CANDLE_ADJUSTED)
    with patch.object(archive, "_tsetmc_daily_rows", return_value=[*DIVIDEND, *later]):
        archive._fetch_and_ingest(state)
    assert closes("نمونه")[0] == first
    assert len(closes("نمونه")) == 14


@pytest.mark.django_db
def test_command_reads_only_by_default_then_applies_and_restores(tmp_path):
    store("نمونه", DIVIDEND, [990, 1010, 808, 820])
    backup = str(tmp_path / "originals.csv.gz")

    def run(*args):
        out = StringIO()
        call_command("rebuild_adjusted_candles", *args, stdout=out)
        return out.getvalue()

    assert "2 row(s) of 1 symbol(s) would change" in run()
    assert closes("نمونه") == [990, 1010, 808, 820]
    with pytest.raises(CommandError):
        run("--apply")
    run("--apply", "--backup", backup)
    assert closes("نمونه") == [792, 808, 808, 820]
    with pytest.raises(CommandError):
        run("--apply", "--backup", backup)
    assert "2 row(s) restored" in run("--restore", backup)
    assert closes("نمونه") == [990, 1010, 808, 820]


@pytest.mark.django_db
def test_price_check_counts_matches_and_never_hides_a_dead_source(settings):
    from marketdata.management.commands import check_price_sources as check
    from marketdata.sources.http import SourceUnreachable

    MarketInstrument.objects.create(
        source="tsetmc", symbol="نمونه", category="stock", eligible=True)
    StockSymbolMetadata.objects.create(ins_code=1, l18="نمونه")
    store("نمونه", DIVIDEND, [990, 1010, 808, 820])
    down = SourceUnreachable("down", origin="x")
    out = StringIO()
    with (
        patch.object(tsetmc_direct, "fetch_daily_history", return_value=DIVIDEND),
        patch.object(tsetmc_direct, "fetch_index_closes", side_effect=down),
        patch.object(check, "fetch", side_effect=down),
    ):
        call_command("check_price_sources", "--json", stdout=out)
    import json

    result = json.loads(out.getvalue())
    assert (result["stock raw"]["compared"], result["stock raw"]["matched"]) == (4, 4)
    # Three day-to-day moves; the one across the dividend is the false cliff.
    assert (result["stock adjusted"]["compared"], result["stock adjusted"]["matched"]) == (3, 2)
    assert result["index"]["not_checked"] == ["down"]
    assert result["currency"]["not_checked"] == ["down"]
