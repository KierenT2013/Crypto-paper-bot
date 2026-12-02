"""Trading strategies (long / cash only, no leverage). Pick one in config.toml
with `[strategy] name = ...`.

breakout (default)
    Price-channel breakout, the classic "Turtle" style rule, on each coin:
      * BUY  when the daily close is above the highest close of the previous
        `entry_days` days (20),
      * SELL when the daily close is below the lowest close of the previous
        `exit_days` days (10).
    Every coin that is "in" gets an equal slice (1/N of the account).
    Won a 10-strategy comparison (see research.py): the best result on the
    2023-2026 data it was never tuned on, low turnover so it survives high
    fees, and neighbouring settings (15/7 ... 30/15) work nearly as well.

trend
    Trend-following ensemble with volatility targeting:
      1. trend score  = share of lookbacks L where close > SMA(L), 0.0 .. 1.0
      2. vol scalar   = target_vol / realised vol (EWMA, annualised), capped at 2x
      3. raw weight   = score * vol_scalar / N_active, then per-coin and gross caps
    Smoother ride, smaller drawdowns, but less return and many small trades.

Everything here is causal: the weight for bar t uses closes up to and
including bar t only. The engine executes it on the *next* bar.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import StrategyParams

MAX_VOL_SCALAR = 2.0

PERIODS_PER_YEAR = {"1m": 525_600, "5m": 105_120, "15m": 35_040, "1h": 8_760,
                    "4h": 2_190, "6h": 1_460, "12h": 730, "1d": 365}


# ------------------------------------------------------------------ shared --
def _active(closes: pd.DataFrame, warmup: int):
    act = (closes.notna().cumsum() >= warmup) & closes.notna()
    return act, act.sum(axis=1).replace(0, np.nan)


def _caps(w: pd.DataFrame, p: StrategyParams) -> pd.DataFrame:
    w = w.clip(lower=0.0, upper=p.max_asset_weight)
    gross = w.sum(axis=1)
    scale = (p.max_gross / gross).where(gross > p.max_gross, 1.0)
    return w.mul(scale, axis=0)


# ---------------------------------------------------------------- breakout --
def breakout_position(closes: pd.DataFrame, p: StrategyParams) -> pd.DataFrame:
    """1.0 while a coin is 'in' (after an entry breakout), 0.0 otherwise."""
    hi = closes.rolling(p.entry_days, min_periods=p.entry_days).max().shift(1)
    lo = closes.rolling(p.exit_days, min_periods=p.exit_days).min().shift(1)
    pos = pd.DataFrame(np.nan, index=closes.index, columns=closes.columns)
    pos[closes > hi] = 1.0
    pos[closes < lo] = 0.0
    return pos.ffill().fillna(0.0)


def breakout_weights(closes: pd.DataFrame, p: StrategyParams) -> pd.DataFrame:
    act, n = _active(closes, p.warmup)
    w = breakout_position(closes, p).where(act, 0.0).div(n, axis=0).fillna(0.0)
    return _caps(w, p)


# ------------------------------------------------------------------- trend --
def trend_score(close: pd.Series, lookbacks: tuple[int, ...]) -> pd.Series:
    votes = [(close > close.rolling(L, min_periods=L).mean()).astype(float)
             .where(close.rolling(L, min_periods=L).count() >= L) for L in lookbacks]
    # NaN until the longest lookback is available
    return pd.concat(votes, axis=1).mean(axis=1, skipna=False)


def realised_vol(close: pd.Series, span: int, periods_per_year: int) -> pd.Series:
    r = np.log(close).diff()
    return r.ewm(span=span, min_periods=span).std() * np.sqrt(periods_per_year)


def target_weights(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> pd.DataFrame:
    """Trend + volatility-targeting weights.
    closes: index = bar timestamps, columns = symbols (NaN before listing)."""
    ppy = PERIODS_PER_YEAR.get(timeframe, 365)
    raw = {}
    active = {}
    for sym in closes.columns:
        s = closes[sym].dropna()
        score = trend_score(s, p.lookbacks)
        vol = realised_vol(s, p.vol_span, ppy)
        scalar = (p.target_vol / vol).clip(upper=MAX_VOL_SCALAR)
        w = (score * scalar)
        ok = w.notna() & (np.arange(len(s)) >= p.warmup - 1)
        raw[sym] = w.where(ok).reindex(closes.index).ffill(limit=3)
        active[sym] = ok.astype(float).reindex(closes.index).ffill(limit=3).fillna(0.0) > 0

    raw = pd.DataFrame(raw, index=closes.index)
    active = pd.DataFrame(active, index=closes.index)
    n_active = active.sum(axis=1).replace(0, np.nan)
    w = raw.div(n_active, axis=0).where(active).fillna(0.0)
    return _caps(w, p)


# ---------------------------------------------------------------- dispatch --
def strategy_weights(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> pd.DataFrame:
    if p.name == "breakout":
        return breakout_weights(closes, p)
    if p.name == "trend":
        return target_weights(closes, p, timeframe)
    raise ValueError(f"Unknown strategy name {p.name!r} (use 'breakout' or 'trend')")


def latest_targets(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> dict[str, float]:
    """Weights for the most recent closed bar (used by the live paper trader)."""
    w = strategy_weights(closes, p, timeframe)
    return {k: float(v) for k, v in w.iloc[-1].items()}


def explain(p: StrategyParams) -> str:
    if p.name == "breakout":
        return (f"Buys a coin when it closes above its highest close of the previous "
                f"{p.entry_days} days, sells when it closes below its lowest close of the "
                f"previous {p.exit_days} days. Each coin that is in gets an equal share.")
    return (f"Holds more of a coin the more of its {len(p.lookbacks)} moving averages "
            f"({', '.join(map(str, p.lookbacks))} days) the price is above, less when it is volatile.")


def describe(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> pd.DataFrame:
    """Per-coin, human-readable state of the signal at the last closed bar."""
    rows = []
    if p.name == "breakout":
        pos = breakout_position(closes, p)
    for sym in closes.columns:
        s = closes[sym].dropna()
        last = s.iloc[-1] if len(s) else np.nan
        if len(s) < p.warmup:
            rows.append({"symbol": sym, "close": last, "signal": "not enough history yet"})
            continue
        if p.name == "breakout":
            if pos[sym].iloc[-1] > 0:
                txt = f"in, sells below {_px(s.tail(p.exit_days).min())}"
            else:
                txt = f"out, buys above {_px(s.tail(p.entry_days).max())}"
        else:
            sc = trend_score(s, p.lookbacks).iloc[-1]
            txt = f"{round(sc * len(p.lookbacks))}/{len(p.lookbacks)} averages up"
        rows.append({"symbol": sym, "close": last, "signal": txt})
    return pd.DataFrame(rows).set_index("symbol")


def _px(v: float) -> str:
    return f"${v:,.2f}" if v < 1000 else f"${v:,.0f}"
