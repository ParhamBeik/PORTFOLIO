"""Direct TSETMC, for when an Iranian egress exists.

**Status: written, wired, and NOT verified against the live origin.** Every
other module in this package was built against payloads captured from the
production VPS. This one could not be: `cdn.tsetmc.com` dropped the SYN from
the retired Frankfurt VPS and, measured 2026-10-05, still times out from the
Iranian one, so nothing here has ever seen a real response.

That is why `TSETMC_DIRECT_ENABLED` defaults to 0 and why
`manage.py check_egress --verify-tsetmc` exists. The command probes each
endpoint below and reports what actually came back, so the switch is flipped on
evidence rather than on the confidence of this docstring. Treat the response
shapes as hypotheses until that command passes.

What this buys once it works, none of which BrsApi sells at any price:

  * **The order book** (`BestLimits`). BrsApi exposes depth only on its live
    per-symbol call and never historically. The Q7 "walks from the lower limit
    to the upper limit" model needs queue sizes at each price level, and this
    is the only route to them.
  * **Unmetered intraday ticks.** The tick backfill is the single largest
    consumer of the ~10,000/day TSETMC wallet; at one metered request per
    symbol-day it was projected at roughly two years to complete. Unmetered,
    the bound becomes politeness and disk.
  * **Adjusted and unadjusted closes from one origin**, rather than two
    separate metered endpoints that have historically disagreed.

`insCode` is TSETMC's own instrument id, not the Persian symbol. It is stable
across renames -- which is precisely why symbol-keyed history breaks when a
company is renamed and this does not -- so `StockSymbolMetadata` should carry
it before this lane is switched on.
"""
from datetime import date as _date
import logging

from django.conf import settings

from .. import jalali
from ..adjustment import REFERENCE_RELIABLE_FROM, adjustment_factors
from .http import SourceResponseError, fetch, iran_egress_proxy

logger = logging.getLogger(__name__)

ORIGIN = "tsetmc"

# TSETMC's CDN refuses or misbehaves without a browser-shaped Referer on some
# paths. Harmless when unnecessary, so it is sent unconditionally.
HEADERS = {"Referer": "https://main.tsetmc.com/"}

#: path template -> what one call is expected to return. Kept as data so
#: `check_egress` can iterate it rather than duplicating the list.
ENDPOINTS = {
    "instrument_info": "/api/Instrument/GetInstrumentInfo/{ins_code}",
    "closing_price_info": "/api/ClosingPrice/GetClosingPriceInfo/{ins_code}",
    "daily_history": "/api/ClosingPrice/GetClosingPriceDailyList/{ins_code}/0",
    "best_limits": "/api/BestLimits/{ins_code}",
    "trade_last": "/api/Trade/GetTrade/{ins_code}",
    "market_watch": "/api/ClosingPrice/GetMarketWatch",
    "client_type": "/api/ClientType/GetClientType/{ins_code}/1/0",
    "shareholders": "/api/Shareholder/GetInstrumentShareHolderLast/{ins_code}",
    "share_change": "/api/Instrument/GetInstrumentShareChange/{ins_code}",
}

CLIENT_TYPE_HISTORY_PATH = "/api/ClientType/GetClientTypeHistory/{ins_code}"
INDEX_HISTORY_PATH = "/api/Index/GetIndexB2History/{ins_code}"
#: The overall index (TEDPIX).
OVERALL_INDEX_CODE = "32097828799138957"
TRADE_HISTORY_PATH = "/api/Trade/GetTradeHistory/{ins_code}/{date_int}/true"


def _get(path, *, timeout=(5, 30)):
    proxy = iran_egress_proxy()
    if not proxy and not getattr(settings, "TSETMC_DIRECT_ENABLED", False):
        # Fail loudly and immediately rather than spending a connect timeout
        # discovering the network is wrong. The Codal subsystem learned this the
        # expensive way: ~583 doomed connects and ~20,000 no-op runs in one day.
        raise SourceResponseError(
            "Direct TSETMC is disabled and no IRAN_EGRESS_PROXY is set. "
            "Run `manage.py check_egress` for the current reachability picture.",
            origin=ORIGIN,
        )
    url = f"{settings.TSETMC_DIRECT_BASE_URL.rstrip('/')}{path}"
    return fetch(url, origin=ORIGIN, headers=HEADERS, proxy=proxy, timeout=timeout)


def fetch_endpoint(name, ins_code="", **kwargs):
    """One named endpoint, for probing and for the callers below."""
    try:
        template = ENDPOINTS[name]
    except KeyError:
        raise ValueError(f"Unknown TSETMC endpoint {name!r}.") from None
    return _get(template.format(ins_code=ins_code, **kwargs))


def fetch_daily_history(ins_code):
    """Full unadjusted daily history for one instrument.

    Live TSETMC returns `{"closingPriceDaily": [...]}` (or `closingPriceDailyList`
    on older mirrors) with per-row `dEven` (Gregorian yyyymmdd as an int),
    `pClosing`, `pDrCotVal`, `priceMin`, `priceMax`, `priceYesterday`,
    `zTotTran`, `qTotTran5J`, `qTotCap`.
    """
    payload = fetch_endpoint("daily_history", ins_code)
    rows = None
    if isinstance(payload, dict):
        rows = payload.get("closingPriceDaily")
        if rows is None:
            rows = payload.get("closingPriceDailyList")
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC daily history for {ins_code} had no closingPriceDaily.",
            origin=ORIGIN,
        )
    return rows


def fetch_best_limits(ins_code):
    """Order-book depth: the thing BrsApi cannot sell us historically.

    Expected `{"bestLimits": [{"number", "qTitMeDem", "zOrdMeDem", "pMeDem",
    "pMeOf", "zOrdMeOf", "qTitMeOf"}, ...]}` -- five bid and five ask levels
    with queue counts and volumes at each.
    """
    payload = fetch_endpoint("best_limits", ins_code)
    rows = payload.get("bestLimits") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC best limits for {ins_code} had no bestLimits.", origin=ORIGIN
        )
    return rows


def fetch_intraday_trades(ins_code):
    """Tick-by-tick trades for the current session.

    Live TSETMC returns `{"trade": [...]}` (or `tradeTop` on legacy mirrors).
    """
    payload = fetch_endpoint("trade_last", ins_code)
    rows = None
    if isinstance(payload, dict):
        rows = payload.get("trade")
        if rows is None:
            rows = payload.get("tradeTop")
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC trades for {ins_code} had no trade list.", origin=ORIGIN
        )
    return rows


def fetch_client_type(ins_code):
    """Real/legal (retail vs institutional) buy/sell flows for one instrument."""
    payload = fetch_endpoint("client_type", ins_code)
    rows = payload.get("clientType") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC client type for {ins_code} had no clientType.", origin=ORIGIN
        )
    return rows


def fetch_shareholders(ins_code):
    """Major institutional/individual shareholders for one instrument."""
    payload = fetch_endpoint("shareholders", ins_code)
    rows = payload.get("shareHolder") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC shareholders for {ins_code} had no shareHolder.", origin=ORIGIN
        )
    return rows


def fetch_share_changes(ins_code):
    """Historical capital increases / share-count changes for price adjustment."""
    payload = fetch_endpoint("share_change", ins_code)
    rows = payload.get("instrumentShareChange") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC share change for {ins_code} had no instrumentShareChange.",
            origin=ORIGIN,
        )
    return rows


def fetch_client_type_history(ins_code):
    """Full historical daily real/legal (retail vs institutional) series."""
    payload = _get(CLIENT_TYPE_HISTORY_PATH.format(ins_code=ins_code))
    rows = payload.get("clientType") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC client type history for {ins_code} had no clientType.",
            origin=ORIGIN,
        )
    return rows


def fetch_trade_history(ins_code, jalali_date):
    """Tick-by-tick historical trades for one Jalali trading day."""
    greg = jalali.to_gregorian(jalali_date)
    if greg is None:
        raise SourceResponseError(
            f"Invalid Jalali date {jalali_date!r} for TSETMC trade history.",
            origin=ORIGIN,
        )
    date_int = greg.strftime("%Y%m%d")
    payload = _get(TRADE_HISTORY_PATH.format(ins_code=ins_code, date_int=date_int))
    rows = payload.get("tradeHistory") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError(
            f"TSETMC trade history for {ins_code} on {jalali_date} had no tradeHistory.",
            origin=ORIGIN,
        )
    return rows


def fetch_index_closes(ins_code=OVERALL_INDEX_CODE) -> dict:
    """`{jalali day: closing index value}`, whole history."""
    payload = _get(INDEX_HISTORY_PATH.format(ins_code=ins_code))
    rows = payload.get("indexB2") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise SourceResponseError("TSETMC index history had no indexB2.", origin=ORIGIN)
    return {
        day: float(row["xNivInuClMresIbs"])
        for row in rows
        if (day := _deven_to_jalali(row.get("dEven"))) and row.get("xNivInuClMresIbs")
    }


# ------------------------------------------------------------------ adapters

def _deven_to_jalali(deven) -> str:
    """Convert TSETMC Gregorian YYYYMMDD integer into normalized YYYY-MM-DD Jalali."""
    try:
        n = int(deven)
    except (TypeError, ValueError):
        return ""
    if n < 19900101 or n > 21001231:
        return ""
    year, rem = divmod(n, 10000)
    month, day = divmod(rem, 100)
    try:
        return jalali.from_gregorian(_date(year, month, day))
    except ValueError:
        return ""


def _format_heven(heven) -> str:
    """Convert TSETMC HHMMSS integer into HH:MM:SS string."""
    try:
        n = int(heven or 0)
    except (TypeError, ValueError):
        return "00:00:00"
    if n < 0 or n >= 240000:
        return "00:00:00"
    s = f"{n:06d}"
    hh, mm, ss = int(s[:2]), int(s[2:4]), int(s[4:6])
    if mm >= 60 or ss >= 60:
        return "00:00:00"
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def adapt_daily_history(rows: list[dict]) -> list[dict]:
    """Adapt TSETMC closingPriceDaily rows to ingest_daily_history payload shape."""
    out = []
    for rec in rows or []:
        jdate = _deven_to_jalali(rec.get("dEven"))
        if not jdate:
            continue
        pc = rec.get("pClosing") or 0
        pl = rec.get("pDrCotVal") or 0
        py = rec.get("priceYesterday") or 0
        pcc = pc - py if py else 0
        plc = pl - py if py else 0
        out.append({
            "date": jdate,
            "time": _format_heven(rec.get("hEven")),
            "pmin": rec.get("priceMin") or 0,
            "pmax": rec.get("priceMax") or 0,
            "py": py,
            "pf": rec.get("priceFirst") or 0,
            "pl": pl,
            "plc": plc,
            "pc": pc,
            "pcc": pcc,
            "tno": int(rec.get("zTotTran") or 0),
            "tvol": int(rec.get("qTotTran5J") or 0),
            "tval": int(rec.get("qTotCap") or 0),
        })
    return out


def adapt_real_legal(rows: list[dict]) -> list[dict]:
    """Adapt TSETMC GetClientTypeHistory rows to ingest_real_legal payload shape."""
    out = []
    for rec in rows or []:
        jdate = _deven_to_jalali(rec.get("recDate"))
        if not jdate:
            continue
        out.append({
            "date": jdate,
            "Buy_CountI": int(rec.get("buy_I_Count") or 0),
            "Buy_CountN": int(rec.get("buy_N_Count") or 0),
            "Sell_CountI": int(rec.get("sell_I_Count") or 0),
            "Sell_CountN": int(rec.get("sell_N_Count") or 0),
            "Buy_I_Volume": int(rec.get("buy_I_Volume") or 0),
            "Buy_N_Volume": int(rec.get("buy_N_Volume") or 0),
            "Sell_I_Volume": int(rec.get("sell_I_Volume") or 0),
            "Sell_N_Volume": int(rec.get("sell_N_Volume") or 0),
            "Buy_I_Value": int(rec.get("buy_I_Value") or 0),
            "Buy_N_Value": int(rec.get("buy_N_Value") or 0),
            "Sell_I_Value": int(rec.get("sell_I_Value") or 0),
            "Sell_N_Value": int(rec.get("sell_N_Value") or 0),
        })
    return out


def _candles(daily_rows, factors=None) -> list[dict]:
    """Traded days as candles, closing on the LAST TRADE (`pDrCotVal`).

    `pClosing` is the exchange's volume-weighted official close. Every candle
    from the supplier closes on the last trade, so using the other
    one here changed the closing rule for the days fetched 2026-12-10 to 12-15.
    """
    candles = []
    for rec in daily_rows or []:
        vol = int(rec.get("qTotTran5J") or 0)
        jdate = _deven_to_jalali(rec.get("dEven"))
        close = rec.get("pDrCotVal") or rec.get("pClosing") or 0
        if vol <= 0 or not jdate or close <= 0:
            continue
        op = rec.get("priceFirst") or close
        hi = max(rec.get("priceMax") or 0, op, close)
        lo = min(rec.get("priceMin") or close, op, close)
        if factors is not None:
            factor = factors.get(jdate, 1.0)
            op, hi, lo, close = (round(value * factor, 2) for value in (op, hi, lo, close))
        candles.append({
            "date": jdate, "open": op, "high": hi, "low": lo,
            "close": close, "volume": vol,
        })
    return candles


def adapt_candles_unadjusted(daily_rows: list[dict]) -> dict:
    """Adapt TSETMC closingPriceDaily rows to unadjusted Candlestick.php shape."""
    return {"candle_daily": _candles(daily_rows)}


def build_adjusted_candles(daily_rows: list[dict], *, symbol="", known_days=(), find_hidden=None,
                           secondary_line=False) -> dict:
    """Adjusted candles from the exchange's own reference prices.

    See `marketdata.adjustment` for the rule. Volume stays as traded: an
    adjustment rescales prices, not the shares that changed hands. A block or
    odd-lot board follows the main line's reference, so its prices stay raw.

    Days before `REFERENCE_RELIABLE_FROM` are left out: the reference price misses
    capital raises there, and no adjusted price is better than a false halving.
    The raw days are stored either way. `known_days` are `adjustment.stored_days`,
    used only for days this download left out. `find_hidden` is
    `adjustment.hidden_steps`; a step it returns is reported and not applied,
    so a day nobody holds cannot turn a market move into a dividend.
    """
    days = {day: (close, reference) for day, close, reference in known_days}
    for rec in daily_rows or []:
        if rec.get("pClosing") and (day := _deven_to_jalali(rec.get("dEven"))):
            days[day] = (rec["pClosing"], rec.get("priceYesterday"))
    history = [(day, *prices) for day, prices in days.items()]
    hidden = find_hidden(history) if find_hidden and not secondary_line else []
    for before, after in hidden:
        logger.warning("%s: no adjustment applied, a session is missing between %s and %s",
                       symbol, before, after)
    factors = {} if secondary_line else adjustment_factors(history, hidden)
    candles = _candles(daily_rows, factors)
    if not secondary_line:
        candles = [row for row in candles if row["date"] >= REFERENCE_RELIABLE_FROM]
    return {"candle_daily_adjusted": candles}


def adapt_shareholders(rows: list[dict]) -> list[dict]:
    """Adapt TSETMC GetInstrumentShareHolderLast rows to ingest_shareholders shape."""
    out = []
    for idx, rec in enumerate(rows or []):
        sh_id = rec.get("shareHolderShareID") or rec.get("shareHolderID")
        name = (rec.get("shareHolderName") or "").strip()
        if not sh_id:
            if not name:
                continue
            sh_id = f"name_{idx}_{abs(hash(name)) % 1000000}"
        out.append({
            "id": str(sh_id),
            "name": name,
            "volume": int(rec.get("numberOfShares") or 0),
            "percent": float(rec.get("perOfShares") or 0.0),
            "change": int(rec.get("changeAmount") or 0),
        })
    return out


def adapt_trade_ticks(rows: list[dict]) -> list[dict]:
    """Adapt TSETMC GetTradeHistory rows to ingest_transactions shape."""
    out = []
    for rec in rows or []:
        if rec.get("canceled") == 1:
            continue
        price = rec.get("pTran")
        vol = rec.get("qTitTran")
        ntran = rec.get("nTran")
        if ntran is None or not price or not vol or price <= 0 or vol <= 0:
            continue
        out.append({
            "row": int(ntran),
            "time": _format_heven(rec.get("hEven")),
            "price": price,
            "volume": int(vol),
        })
    return out


def adapt_instrument_info(ins_code, payload: dict) -> dict | None:
    """Adapt TSETMC GetInstrumentInfo response to ingest_symbol_metadata shape."""
    info = (payload or {}).get("instrumentInfo") if isinstance(payload, dict) else None
    if not isinstance(info, dict):
        return None
    sector = info.get("sector") or {}
    eps_info = info.get("eps") or {}
    return {
        "id": int(ins_code),
        "l18": (info.get("lVal18AFC") or info.get("lVal18") or "").strip(),
        "l30": (info.get("lVal30") or "").strip(),
        "isin": (info.get("cIsin") or "").strip(),
        "cs": (sector.get("lSecVal") or "").strip(),
        "eps": eps_info.get("estimatedEPS"),
        "z": info.get("zTitad"),
    }
