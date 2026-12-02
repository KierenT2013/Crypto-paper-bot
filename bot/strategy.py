"""Trend-following ensemble with volatility targeting (long / flat only).

For every asset, at each bar close:

  1. trend score  = share of lookbacks L where close > SMA(L)        -> 0.0 .. 1.0
     (an ensemble of 10..200-bar trends: no single magic parameter)
  2. vol scalar   = target_vol / realised_vol  (EWMA, annualised), capped at 2x
     so a quiet market gets more capital and a violent one gets less
  3. raw weight   = score * vol_scalar / N_active
  4. caps         = per-asset cap, then the whole book is scaled down so that
                    gross exposure <= max_gross (no leverage by default)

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


def trend_score(close: pd.Series, lookbacks: tuple[int, ...]) -> pd.Series:
    votes = [(close > close.rolling(L, min_periods=L).mean()).astype(float)
             .where(close.rolling(L, min_periods=L).count() >= L) for L in lookbacks]
    # NaN until the longest lookback is available
    return pd.concat(votes, axis=1).mean(axis=1, skipna=False)


def realised_vol(close: pd.Series, span: int, periods_per_year: int) -> pd.Series:
    r = np.log(close).diff()
    return r.ewm(span=span, min_periods=span).std() * np.sqrt(periods_per_year)


def target_weights(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> pd.DataFrame:
    """closes: index = bar timestamps, columns = symbols (NaN before listing).
    Returns the desired portfolio weight per symbol at each bar close."""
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
    w = w.clip(lower=0.0, upper=p.max_asset_weight)
    gross = w.sum(axis=1)
    scale = (p.max_gross / gross).where(gross > p.max_gross, 1.0)
    return w.mul(scale, axis=0)


def latest_targets(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> dict[str, float]:
    """Weights for the most recent closed bar (used by the live paper trader)."""
    w = target_weights(closes, p, timeframe)
    return {k: float(v) for k, v in w.iloc[-1].items()}


def explain_latest(closes: pd.DataFrame, p: StrategyParams, timeframe: str = "1d") -> pd.DataFrame:
    """Human-readable breakdown of the current signal per asset."""
    ppy = PERIODS_PER_YEAR.get(timeframe, 365)
    rows = []
    for sym in closes.columns:
        s = closes[sym].dropna()
        if len(s) < p.warmup:
            rows.append({"symbol": sym, "close": s.iloc[-1] if len(s) else np.nan,
                         "trend_score": np.nan, "ann_vol": np.nan, "note": "not enough history"})
            continue
        above = {f">SMA{L}": bool(s.iloc[-1] > s.tail(L).mean()) for L in p.lookbacks}
        rows.append({"symbol": sym, "close": s.iloc[-1],
                     "trend_score": trend_score(s, p.lookbacks).iloc[-1],
                     "ann_vol": realised_vol(s, p.vol_span, ppy).iloc[-1], **above})
    return pd.DataFrame(rows).set_index("symbol")
