"""Cross-sectional factor scoring & market correlation matrix across TSE symbols."""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
from django.core.cache import cache

from portfolio.services import signals
from portfolio.services.backtester import TEST_BARS, TRAIN_BARS, TRADING_DAYS_YEAR, _load_candle_returns

FACTOR_CACHE_KEY = "quant:factor_scores:latest"
CORR_REGIME_CACHE_KEY = "quant:corr_regime:latest"

#: Computed once per market day; long enough to outlive the longest holiday.
RESULT_TTL = 14 * 86400


def compute_symbol_factors(returns: pd.Series, market_returns: pd.Series | None = None) -> dict | None:
    """Compute momentum, volatility, Sharpe, RSI, and market beta/correlation for one symbol."""
    clean = returns.dropna()
    if len(clean) < TRAIN_BARS + TEST_BARS:
        return None

    def _comp(n: int) -> float:
        tail = clean.iloc[-n:] if len(clean) >= n else clean
        return float((1.0 + tail).prod() - 1.0)

    r126 = clean.iloc[-126:] if len(clean) >= 126 else clean
    r63 = clean.iloc[-63:] if len(clean) >= 63 else clean
    vol_63 = float(r63.std(ddof=1) * math.sqrt(TRADING_DAYS_YEAR)) if len(r63) > 1 else 0.0
    std_126 = float(r126.std(ddof=1)) if len(r126) > 1 else 0.0
    sharpe_126 = (
        float((r126.mean() / std_126) * math.sqrt(TRADING_DAYS_YEAR))
        if std_126 > 0.0 and math.isfinite(std_126)
        else 0.0
    )

    prices = signals.price_index_from_returns(clean)
    rsi_series = signals.rsi(prices, window=14).dropna()
    rsi_14 = float(rsi_series.iloc[-1]) if not rsi_series.empty else 50.0

    beta_126 = 1.0
    corr_126 = 0.0
    if market_returns is not None and not market_returns.empty:
        aligned = pd.concat([r126, market_returns], axis=1, join="inner").dropna()
        if len(aligned) >= 30:
            sym_v = aligned.iloc[:, 0]
            mkt_v = aligned.iloc[:, 1]
            mkt_var = float(mkt_v.var(ddof=1))
            sym_std = float(sym_v.std(ddof=1))
            mkt_std = float(mkt_v.std(ddof=1))
            if mkt_var > 1e-12:
                beta_126 = float(sym_v.cov(mkt_v) / mkt_var)
            if sym_std > 1e-12 and mkt_std > 1e-12:
                c = float(sym_v.corr(mkt_v))
                if math.isfinite(c):
                    corr_126 = c

    return {
        "ret_21d": round(_comp(21), 6),
        "ret_63d": round(_comp(63), 6),
        "ret_126d": round(_comp(126), 6),
        "ret_252d": round(_comp(252), 6),
        "vol_63d": round(vol_63, 6),
        "sharpe_126d": round(sharpe_126, 4),
        "rsi_14": round(rsi_14, 2),
        "beta_126d": round(beta_126, 4),
        "corr_126d": round(corr_126, 4),
        "observations": int(len(clean)),
    }


def _zscore(vals: list[float]) -> np.ndarray:
    arr = np.asarray(vals, dtype=float)
    std = float(np.std(arr)) if len(arr) > 1 else 0.0
    if std <= 0.0 or not math.isfinite(std):
        return np.zeros_like(arr)
    return (arr - float(np.mean(arr))) / std


def run_factor_scoring_sweep(window_days: int = 365) -> dict:
    """Compute cross-sectional factor scores across all eligible TSE symbols and cache in Redis."""
    from django.db.models import Count
    from marketdata.models import MarketCandle

    min_obs = TRAIN_BARS + TEST_BARS
    symbols = list(
        MarketCandle.objects.filter(timeframe=MarketCandle.ADJUSTED, close_price__gt=0)
        .values("symbol")
        .annotate(n=Count("id"))
        .filter(n__gte=min_obs)
        .order_by("symbol")
        .values_list("symbol", flat=True)
    )
    if not symbols:
        return {"scored": 0, "reason": "empty_universe"}

    series_map = _load_candle_returns(symbols, window_days)
    if not series_map:
        return {"scored": 0, "reason": "no_series"}

    panel = pd.DataFrame(series_map).sort_index()
    market_returns = panel.mean(axis=1, skipna=True).dropna()

    rows = []
    for sym, ser in series_map.items():
        metrics = compute_symbol_factors(ser, market_returns=market_returns)
        if metrics is not None:
            rows.append({"symbol": sym, **metrics})

    if not rows:
        return {"scored": 0, "reason": "no_valid_rows"}

    z_mom = 0.5 * _zscore([r["ret_63d"] for r in rows]) + 0.5 * _zscore([r["ret_126d"] for r in rows])
    z_sharpe = _zscore([r["sharpe_126d"] for r in rows])
    z_vol = _zscore([r["vol_63d"] for r in rows])
    for idx, row in enumerate(rows):
        row["momentum_z"] = round(float(z_mom[idx]), 4)
        row["composite_score"] = round(float(0.45 * z_mom[idx] + 0.40 * z_sharpe[idx] - 0.15 * z_vol[idx]), 4)

    rows.sort(key=lambda r: (-r["composite_score"], r["symbol"]))
    payload = {
        "computed_at": dt.datetime.now(tz=dt.timezone.utc).isoformat(),
        "window_days": int(window_days),
        "universe_size": len(rows),
        "rows": rows,
    }
    cache.set(f"quant:factor_scores:{int(window_days)}d", payload, timeout=RESULT_TTL)
    if int(window_days) == 365:
        cache.set(FACTOR_CACHE_KEY, payload, timeout=RESULT_TTL)
    return {
        "window_days": int(window_days),
        "scored": len(rows),
        "top_symbol": rows[0]["symbol"],
        "top_score": rows[0]["composite_score"],
    }


def run_correlation_regime_sweep(top_n: int = 80, window_days: int = 365) -> dict:
    """Compute cross-sectional correlation & eigenvalue regime summary in Redis."""
    from django.db.models import Count
    from marketdata.models import MarketCandle

    min_obs = TRAIN_BARS + TEST_BARS
    symbols = list(
        MarketCandle.objects.filter(timeframe=MarketCandle.ADJUSTED, close_price__gt=0)
        .values("symbol")
        .annotate(n=Count("id"))
        .filter(n__gte=min_obs)
        .order_by("-n", "symbol")
        .values_list("symbol", flat=True)[:top_n]
    )
    if len(symbols) < 5:
        return {"symbols": len(symbols), "reason": "insufficient_universe"}

    series_map = _load_candle_returns(symbols, window_days)
    if len(series_map) < 5:
        return {"symbols": len(series_map), "reason": "insufficient_series"}

    panel = pd.DataFrame(series_map).sort_index().fillna(0.0)
    stds = panel.std(ddof=1)
    valid_cols = [c for c in panel.columns if float(stds.get(c, 0.0)) > 1e-12]
    if len(valid_cols) < 5:
        return {"symbols": len(valid_cols), "reason": "zero_variance"}

    corr = panel[valid_cols].corr().fillna(0.0).to_numpy(dtype=float)
    n = corr.shape[0]
    off_diag = corr[~np.eye(n, dtype=bool)]
    avg_corr = float(np.mean(off_diag)) if off_diag.size else 0.0
    eigvals = np.linalg.eigvalsh(corr)
    max_eig_share = float(eigvals[-1] / n) if n > 0 else 0.0

    summary = {
        "computed_at": dt.datetime.now(tz=dt.timezone.utc).isoformat(),
        "window_days": int(window_days),
        "symbols_count": int(n),
        "avg_pairwise_corr": round(avg_corr, 4),
        "absorption_ratio_pc1": round(max_eig_share, 4),
    }
    cache.set(CORR_REGIME_CACHE_KEY, summary, timeout=RESULT_TTL)
    return summary
