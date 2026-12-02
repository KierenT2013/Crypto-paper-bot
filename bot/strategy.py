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
    w = w.clip(lower=-p.max_asset_weight, upper=p.max_asset_weight)
    gross = w.abs().sum(axis=1)
    scale = (p.max_gross / gross).where(gross > p.max_gross, 1.0)
    return w.mul(scale, axis=0)


# ---------------------------------------------------------------- breakout --
def _latch(on: pd.DataFrame, off: pd.DataFrame) -> pd.DataFrame:
    pos = pd.DataFrame(np.nan, index=on.index, columns=on.columns)
    pos[on] = 1.0
    pos[off] = 0.0
    return pos.ffill().fillna(0.0)


def _channels(closes: pd.DataFrame, n: int):
    r = closes.rolling(n, min_periods=n)
    return r.max().shift(1), r.min().shift(1)        # previous n closes, excluding today


def breakout_position(closes: pd.DataFrame, p: StrategyParams) -> pd.DataFrame:
    """+1 while long, -1 while short (if allowed), 0 when out.

    Long:  in when close > highest of previous entry_days, out when close < lowest of previous exit_days.
    Short: in when close < lowest of previous entry_days, out when close > highest of previous exit_days.
    The two can never be on together: a short entry is also a long exit, and vice versa."""
    hi_e, lo_e = _channels(closes, p.entry_days)
    hi_x, lo_x = _channels(closes, p.exit_days)
    pos = _latch(closes > hi_e, closes < lo_x)
    if p.allow_short:
        short = _latch(closes < lo_e, closes > hi_x)
        if p.short_regime_days:
            short = short.where(downtrend(closes, p.short_regime_days), 0.0)
        pos = pos - short
    return pos


def downtrend(closes: pd.DataFrame, days: int) -> pd.DataFrame:
    """True while the close is below its `days`-day average (long-term downtrend)."""
    return closes < closes.rolling(days, min_periods=days).mean()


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
        txt = (f"Buys a coin when it closes above its highest close of the previous "
               f"{p.entry_days} days, sells when it closes below its lowest close of the "
               f"previous {p.exit_days} days.")
        if p.allow_short:
            txt += (f" Shorts (bets on a fall) when it closes below its lowest close of the previous "
                    f"{p.entry_days} days, buys back above its highest close of the previous {p.exit_days}")
            txt += (f", but only while the coin is below its {p.short_regime_days}-day average."
                    if p.short_regime_days else ".")
        return txt + " Each coin in a trade gets an equal share."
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
            state = pos[sym].iloc[-1]
            if state > 0:
                txt = f"long, sells below {_px(s.tail(p.exit_days).min())}"
            elif state < 0:
                txt = f"short, buys back above {_px(s.tail(p.exit_days).max())}"
            else:
                txt = f"out, buys above {_px(s.tail(p.entry_days).max())}"
                if p.allow_short:
                    if p.short_regime_days and not (s.iloc[-1] < s.tail(p.short_regime_days).mean()):
                        txt += f" (no shorts: above its {p.short_regime_days}-day average)"
                    else:
                        txt += f" or shorts below {_px(s.tail(p.entry_days).min())}"
        else:
            sc = trend_score(s, p.lookbacks).iloc[-1]
            txt = f"{round(sc * len(p.lookbacks))}/{len(p.lookbacks)} averages up"
        rows.append({"symbol": sym, "close": last, "signal": txt})
    return pd.DataFrame(rows).set_index("symbol")


def _px(v: float) -> str:
    return f"${v:,.2f}" if v < 1000 else f"${v:,.0f}"
