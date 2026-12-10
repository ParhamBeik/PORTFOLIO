"""Continuous walk-forward strategy backtester over daily return series.

Reuses `portfolio.services.signals` and `daily_returns_matrix` so unit guards
and gap handling match the rest of the platform. Every position is strictly
shifted by 1 bar (`shift(1)`) to prevent lookahead bias.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from portfolio.services import signals

TRAIN_BARS = 120
TEST_BARS = 30
TRADING_DAYS_YEAR = 252.0


def _ma_signal(prices: pd.Series, params: dict) -> pd.Series:
    fast_ma = signals.moving_average(prices, params["fast"])
    slow_ma = signals.moving_average(prices, params["slow"])
    return (fast_ma > slow_ma).astype(float).shift(1).fillna(0.0)


def _rsi_signal(prices: pd.Series, params: dict) -> pd.Series:
    r = signals.rsi(prices, window=params["window"])
    # Enter when oversold, exit when overbought; carry state forward.
    sig = pd.Series(np.nan, index=prices.index, dtype=float)
    sig[r < params["oversold"]] = 1.0
    sig[r > params["overbought"]] = 0.0
    return sig.ffill().fillna(0.0).shift(1).fillna(0.0)


def _macd_signal(prices: pd.Series, params: dict) -> pd.Series:
    m = signals.macd(prices, fast=params["fast"], slow=params["slow"], signal=params["signal"])
    return (m["histogram"] > 0.0).astype(float).shift(1).fillna(0.0)


def _dual_trend_rsi_signal(prices: pd.Series, params: dict) -> pd.Series:
    trend = prices > signals.moving_average(prices, 50)
    r = signals.rsi(prices, window=14)
    pos = (trend & (r >= params["oversold"])).astype(float)
    return pos.shift(1).fillna(0.0)


def _bollinger_reversion_signal(prices: pd.Series, params: dict) -> pd.Series:
    win = int(params["window"])
    k = float(params["std"])
    mid = prices.rolling(win, min_periods=win).mean()
    sd = prices.rolling(win, min_periods=win).std(ddof=0)
    lower = mid - k * sd
    upper = mid + k * sd
    sig = pd.Series(np.nan, index=prices.index, dtype=float)
    sig[prices < lower] = 1.0
    sig[prices > upper] = 0.0
    return sig.ffill().fillna(0.0).shift(1).fillna(0.0)


def _donchian_breakout_signal(prices: pd.Series, params: dict) -> pd.Series:
    entry = int(params["entry"])
    exit_w = int(params["exit"])
    hi = prices.rolling(entry, min_periods=entry).max().shift(1)
    lo = prices.rolling(exit_w, min_periods=exit_w).min().shift(1)
    sig = pd.Series(np.nan, index=prices.index, dtype=float)
    sig[prices > hi] = 1.0
    sig[prices < lo] = 0.0
    return sig.ffill().fillna(0.0).shift(1).fillna(0.0)


def _vol_target_momentum_signal(prices: pd.Series, params: dict) -> pd.Series:
    lb = int(params["lookback"])
    mom = prices.pct_change(lb)
    rets = prices.pct_change()
    vol = rets.rolling(20, min_periods=20).std(ddof=0) * math.sqrt(TRADING_DAYS_YEAR)
    target = float(params["target_vol"])
    weight = (target / vol.replace(0.0, np.nan)).clip(lower=0.0, upper=1.0).fillna(0.0)
    pos = np.where(mom > 0.0, weight, 0.0)
    return pd.Series(pos, index=prices.index, dtype=float).shift(1).fillna(0.0)


def _kama_trend_signal(prices: pd.Series, params: dict) -> pd.Series:
    er_win = int(params["er_window"])
    fast_sc = 2.0 / (int(params["fast"]) + 1.0)
    slow_sc = 2.0 / (int(params["slow"]) + 1.0)
    change = prices.diff(er_win).abs()
    volatility = prices.diff().abs().rolling(er_win, min_periods=er_win).sum()
    er = (change / volatility.replace(0.0, np.nan)).clip(0.0, 1.0).fillna(0.0)
    sc = (er * (fast_sc - slow_sc) + slow_sc) ** 2
    vals = prices.to_numpy(dtype=float)
    sc_vals = sc.to_numpy(dtype=float)
    kama = np.copy(vals)
    for i in range(1, len(vals)):
        if math.isfinite(vals[i]) and math.isfinite(kama[i - 1]):
            kama[i] = kama[i - 1] + sc_vals[i] * (vals[i] - kama[i - 1])
    kama_s = pd.Series(kama, index=prices.index)
    return (prices > kama_s).astype(float).shift(1).fillna(0.0)


STRATEGIES: dict[str, tuple[callable, list[dict]]] = {
    "ma_crossover_wf": (
        _ma_signal,
        [
            {"fast": 10, "slow": 30},
            {"fast": 20, "slow": 50},
            {"fast": 20, "slow": 100},
            {"fast": 50, "slow": 200},
        ],
    ),
    "rsi_mean_reversion_wf": (
        _rsi_signal,
        [
            {"window": 7, "oversold": 25, "overbought": 75},
            {"window": 14, "oversold": 30, "overbought": 70},
            {"window": 14, "oversold": 35, "overbought": 65},
        ],
    ),
    "macd_momentum_wf": (
        _macd_signal,
        [
            {"fast": 8, "slow": 17, "signal": 9},
            {"fast": 12, "slow": 26, "signal": 9},
            {"fast": 16, "slow": 35, "signal": 9},
        ],
    ),
    "dual_trend_rsi_wf": (
        _dual_trend_rsi_signal,
        [
            {"oversold": 35},
            {"oversold": 45},
            {"oversold": 55},
        ],
    ),
    "bollinger_reversion_wf": (
        _bollinger_reversion_signal,
        [
            {"window": 14, "std": 1.5},
            {"window": 20, "std": 2.0},
            {"window": 20, "std": 2.5},
        ],
    ),
    "donchian_breakout_wf": (
        _donchian_breakout_signal,
        [
            {"entry": 20, "exit": 10},
            {"entry": 40, "exit": 20},
            {"entry": 55, "exit": 20},
        ],
    ),
    "vol_target_momentum_wf": (
        _vol_target_momentum_signal,
        [
            {"lookback": 20, "target_vol": 0.25},
            {"lookback": 60, "target_vol": 0.25},
            {"lookback": 120, "target_vol": 0.30},
        ],
    ),
    "kama_trend_wf": (
        _kama_trend_signal,
        [
            {"er_window": 10, "fast": 2, "slow": 30},
            {"er_window": 20, "fast": 2, "slow": 30},
            {"er_window": 20, "fast": 4, "slow": 45},
        ],
    ),
}


def _sharpe(daily_rets: pd.Series, periods_per_year: float) -> float:
    if daily_rets.empty:
        return 0.0
    std = float(daily_rets.std(ddof=0))
    if std <= 1e-12 or math.isnan(std):
        return 0.0
    return float((daily_rets.mean() / std) * math.sqrt(periods_per_year))


def _walk_forward(
    prices: pd.Series,
    returns: pd.Series,
    signal_fn,
    grid: list[dict],
    periods_per_year: float,
) -> tuple[pd.Series, dict] | None:
    """Walk forward with rolling 120-bar train / 30-bar OOS folds."""
    n = len(prices)
    if n < TRAIN_BARS + TEST_BARS:
        return None

    # Precompute shifted positions for each grid candidate once over full series.
    # Because every signal_fn uses causal indicators + `.shift(1)`, slicing
    # `[start:end]` on the precomputed position series is strictly causal.
    cand_pos = [signal_fn(prices, p) for p in grid]
    oos_positions = pd.Series(0.0, index=prices.index)
    last_params = grid[0]

    idx = TRAIN_BARS
    while idx < n:
        train_start = max(0, idx - TRAIN_BARS)
        test_end = min(n, idx + TEST_BARS)
        best_score = -float("inf")
        best_i = 0
        tr_ret = returns.iloc[train_start:idx]
        for i, pos in enumerate(cand_pos):
            score = _sharpe(tr_ret * pos.iloc[train_start:idx], periods_per_year)
            if score > best_score:
                best_score = score
                best_i = i
        oos_positions.iloc[idx:test_end] = cand_pos[best_i].iloc[idx:test_end]
        last_params = grid[best_i]
        idx = test_end

    return oos_positions.iloc[TRAIN_BARS:], last_params


def evaluate_series(
    returns: pd.Series,
    periods_per_year: float = TRADING_DAYS_YEAR,
) -> list[dict]:
    """Evaluate all walk-forward strategies on one daily return series."""
    clean_ret = returns.dropna()
    if len(clean_ret) < TRAIN_BARS + TEST_BARS:
        return []
    prices = signals.price_index_from_returns(clean_ret)
    oos_ret = clean_ret.iloc[TRAIN_BARS:]
    hold = float((1.0 + oos_ret).prod() - 1.0)

    results = []
    for name, (fn, grid) in STRATEGIES.items():
        wf = _walk_forward(prices, clean_ret, fn, grid, periods_per_year)
        if wf is None:
            continue
        pos, last_params = wf
        strat_ret = oos_ret * pos
        growth = float((1.0 + strat_ret).prod() - 1.0)
        wealth = (1.0 + strat_ret).cumprod()
        drawdown = float((wealth / wealth.cummax() - 1.0).min())
        active = strat_ret[pos > 0.0]
        win_rate = float((active > 0.0).mean()) if not active.empty else 0.0
        trades = int((pos.diff().abs() > 0.0).sum())

        results.append({
            "strategy_name": name,
            "params": last_params,
            "strategy_return": round(growth, 6),
            "buy_and_hold_return": round(hold, 6),
            "excess_return": round(growth - hold, 6),
            "sharpe_ratio": round(_sharpe(strat_ret, periods_per_year), 4),
            "max_drawdown": round(drawdown, 6),
            "win_rate": round(win_rate, 4),
            "trades": trades,
            "share_of_days_invested": round(float(pos.mean()), 4),
            "observations": int(len(oos_ret)),
        })
    return results


def _load_candle_returns(symbols: list[str], window_days: int) -> dict[str, pd.Series]:
    """Load daily simple returns directly from adjusted MarketCandle rows.

    Bypasses the strict `SymbolIntegrity` gate so research backtests cover all
    TSE symbols with >= TRAIN_BARS + TEST_BARS observations.
    """
    import datetime as dt

    from marketdata import jalali
    from marketdata.calendars import candle_close_qs

    if not symbols:
        return {}
    since_jalali = jalali.from_gregorian(
        dt.date.today() - dt.timedelta(days=int(window_days) + 45)
    )
    qs = candle_close_qs(symbols, since=since_jalali).order_by("symbol", "date_time", "-id")
    per_symbol: dict[str, dict[dt.date, float]] = {}
    for sym, date_time, close_price in qs.values_list("symbol", "date_time", "close_price"):
        day_str = str(date_time).split(" ")[0]
        greg = jalali.to_gregorian(day_str)
        if greg is None or close_price is None or float(close_price) <= 0.0:
            continue
        sym_map = per_symbol.setdefault(sym, {})
        # Ordered by -id, so first seen for a given date is deterministic latest.
        if greg not in sym_map:
            sym_map[greg] = float(close_price)

    out: dict[str, pd.Series] = {}
    min_obs = TRAIN_BARS + TEST_BARS
    for sym, date_map in per_symbol.items():
        if len(date_map) < min_obs + 1:
            continue
        dates = sorted(date_map.keys())
        closes = pd.Series(
            [date_map[d] for d in dates],
            index=pd.to_datetime(dates, utc=True),
            dtype=float,
        )
        rets = closes.pct_change().dropna()
        if len(rets) >= min_obs:
            out[sym] = rets
    return out


def run_backtest_batch(symbols: list[str], window_days: int) -> int:
    """Compute and upsert walk-forward backtests for a batch of symbols."""
    from marketdata.models import StrategyBacktestSnapshot, SymbolIntegrity
    from portfolio.services.returns import daily_returns_matrix

    if not symbols:
        return 0

    passing_set = set(
        SymbolIntegrity.objects.filter(symbol__in=symbols, passes_gate=True).values_list(
            "symbol", flat=True
        )
    )
    candle_series = _load_candle_returns(symbols, window_days)
    missing = [s for s in symbols if s not in candle_series]

    df = pd.DataFrame()
    periods_per_year = TRADING_DAYS_YEAR
    if missing:
        df, _ = daily_returns_matrix(history_days=window_days)
        if not df.empty:
            periods_per_year = float(df.attrs.get("periods_per_year") or TRADING_DAYS_YEAR)

    rows = []
    for sym in symbols:
        series = candle_series.get(sym)
        if series is None:
            if df.empty or sym not in df.columns:
                continue
            series = df[sym]
        for res in evaluate_series(series, periods_per_year=periods_per_year):
            rows.append(
                StrategyBacktestSnapshot(
                    symbol=sym,
                    strategy_name=res["strategy_name"],
                    window_days=window_days,
                    params=res["params"],
                    strategy_return=res["strategy_return"],
                    buy_and_hold_return=res["buy_and_hold_return"],
                    excess_return=res["excess_return"],
                    sharpe_ratio=res["sharpe_ratio"],
                    max_drawdown=res["max_drawdown"],
                    win_rate=res["win_rate"],
                    trades=res["trades"],
                    share_of_days_invested=res["share_of_days_invested"],
                    observations=res["observations"],
                    passes_integrity=sym in passing_set,
                )
            )
    if not rows:
        return 0

    StrategyBacktestSnapshot.objects.bulk_create(
        rows,
        update_conflicts=True,
        unique_fields=["symbol", "strategy_name", "window_days"],
        update_fields=[
            "params",
            "strategy_return",
            "buy_and_hold_return",
            "excess_return",
            "sharpe_ratio",
            "max_drawdown",
            "win_rate",
            "trades",
            "share_of_days_invested",
            "observations",
            "passes_integrity",
            "computed_at",
        ],
    )
    return len(rows)
