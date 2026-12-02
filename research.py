#!/usr/bin/env python3
"""Strategy shoot-out: which well-known approach would have made the most money,
judged honestly?

Rules, fixed before running anything:
  * a short, pre-declared list of standard strategy families (no parameter mining)
  * pick the winner on 2016-2022 only, then judge it on 2023-2026, which it never saw
  * also run a walk-forward test: every January, switch to whichever strategy made
    the most money over the previous 3 years, as someone choosing live would have
  * test on the 3 core coins AND on a broad 25-coin universe that includes coins
    that later crashed or were delisted (reduces "we picked the winners" bias)
  * same fees, slippage and next-bar execution as the live bot, no leverage

  python research.py            # downloads data (cached in data/), prints tables
  python research.py --offline  # cached data only
"""
from __future__ import annotations

import argparse
import logging
import warnings

import numpy as np
import pandas as pd

from bot.backtest import align, metrics, run
from bot.config import load_config
from bot.data import load_universe
from bot.strategy import breakout_weights, target_weights

warnings.filterwarnings("ignore", category=RuntimeWarning)
log = logging.getLogger("research")

CORE = ["BTC/USD", "ETH/USD", "SOL/USD"]
# Coins that were large and liquid on Coinbase at some point, chosen by that rule,
# not by how they did. Several collapsed (EOS, ICP, FIL, ALGO, DASH, XTZ, BCH, ETC, DOT).
BROAD = CORE + ["LTC/USD", "BCH/USD", "ETC/USD", "XLM/USD", "LINK/USD", "ADA/USD", "DOGE/USD",
                "AVAX/USD", "DOT/USD", "XRP/USD", "ZEC/USD", "UNI/USD", "AAVE/USD", "ATOM/USD",
                "MATIC/USD", "ALGO/USD", "FIL/USD", "EOS/USD", "XTZ/USD", "DASH/USD", "ICP/USD",
                "NEAR/USD"]
WARM = 201


# ----------------------------------------------------------- building blocks --
def active(closes: pd.DataFrame, warm: int = WARM):
    act = (closes.notna().cumsum() >= warm) & closes.notna()
    return act, act.sum(axis=1).replace(0, np.nan)


def sma(c: pd.DataFrame, n: int) -> pd.DataFrame:
    return c.rolling(n, min_periods=n).mean()


def every(w: pd.DataFrame, days: int) -> pd.DataFrame:
    """Only change the portfolio every `days` bars (causal: carry forward)."""
    keep = np.arange(len(w)) % days == 0
    return w.where(pd.Series(keep, index=w.index), np.nan).ffill().fillna(0.0)


# ------------------------------------------------------------- strategies --
def s_trend_vt(c, cfg, target_vol=0.5, cap=0.5):
    p = cfg.with_strategy(name="trend", target_vol=target_vol, max_asset_weight=cap).strategy
    return target_weights(c, p)


def s_trend_equal(c, cfg, lookbacks=(10, 20, 50, 100, 200)):
    act, n = active(c)
    score = sum((c > sma(c, L)).astype(float) for L in lookbacks) / len(lookbacks)
    return score.where(act, 0.0).div(n, axis=0).fillna(0.0)


def s_btc_sma(c, cfg, n=200):
    w = pd.DataFrame(0.0, index=c.index, columns=c.columns)
    b = c["BTC/USD"]
    w["BTC/USD"] = ((b > sma(c[["BTC/USD"]], n)["BTC/USD"]) & (c[["BTC/USD"]].notna().cumsum()["BTC/USD"] >= n)).astype(float)
    return w


def s_rotation(c, cfg, k=1, moms=(30, 60, 90), filt=50, rebalance_days=7):
    """Relative-strength rotation ("dual momentum"): hold the k strongest coins,
    but only those that are themselves in an uptrend; otherwise cash."""
    act, _ = active(c)
    mom = sum(c / c.shift(L) - 1 for L in moms) / len(moms)
    ok = act & (mom > 0) & (c > sma(c, filt))
    rank = mom.where(ok).rank(axis=1, ascending=False, method="first")
    w = (rank <= k).astype(float) / k
    return every(w, rebalance_days)


def s_donchian(c, cfg, entry=50, exit_=20):
    """Breakout: buy a new `entry`-day high, sell a new `exit_`-day low.
    Uses the live bot's implementation, so what is tested is what trades."""
    p = cfg.with_strategy(name="breakout", entry_days=entry, exit_days=exit_).strategy
    return breakout_weights(c, p)


def s_rsi2(c, cfg):
    """Short-term mean reversion (Connors RSI-2) inside a long-term uptrend."""
    act, n = active(c)
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    rsi = 100 - 100 / (1 + up / dn)
    pos = pd.DataFrame(np.nan, index=c.index, columns=c.columns)
    pos[(c > sma(c, 200)) & (rsi < 10)] = 1.0
    pos[(c > sma(c, 5)) | (c < sma(c, 200))] = 0.0
    pos = pos.ffill().fillna(0.0)
    return pos.where(act, 0.0).div(n, axis=0).fillna(0.0)


def s_hold_btc(c, cfg):
    w = pd.DataFrame(0.0, index=c.index, columns=c.columns)
    w["BTC/USD"] = (c["BTC/USD"].notna()).astype(float)
    return w


def s_hold_equal(c, cfg):
    act = c.notna()
    return act.div(act.sum(axis=1), axis=0).fillna(0.0)


CANDIDATES = {
    "Trend + vol sizing (current bot)":   (s_trend_vt, {}),
    "Trend + vol sizing, aggressive":     (s_trend_vt, {"target_vol": 1.0, "cap": 1.0}),
    "Trend, equal size":                  (s_trend_equal, {}),
    "BTC only when > 200-day avg":        (s_btc_sma, {}),
    "Rotation: strongest 1 coin":         (s_rotation, {"k": 1}),
    "Rotation: strongest 2 coins":        (s_rotation, {"k": 2}),
    "Rotation: strongest 3 coins":        (s_rotation, {"k": 3}),
    "Breakout 50/20 day":                 (s_donchian, {}),
    "Breakout 20/10 day":                 (s_donchian, {"entry": 20, "exit_": 10}),
    "Dip-buying (RSI-2)":                 (s_rsi2, {}),
}
BENCHMARKS = {
    "Benchmark: hold BTC":                (s_hold_btc, {}),
    "Benchmark: hold all coins equally":  (s_hold_equal, {}),
}


# ------------------------------------------------------------------ driver --
def evaluate(universe: list[str], cfg, frames_all, start: str):
    frames = {s: frames_all[s] for s in universe if s in frames_all and len(frames_all[s])}
    opens, closes = align(frames, "open"), align(frames, "close")
    curves = {}
    for name, (fn, kw) in {**CANDIDATES, **BENCHMARKS}.items():
        w = fn(closes, cfg, **kw).reindex(columns=closes.columns).fillna(0.0)
        thr = 0.10 if name.startswith("Benchmark") else cfg.strategy.rebalance_threshold
        curves[name] = run(name, opens, closes, w, cfg, threshold=thr, start=start).equity
        log.info(f"  {name:<36} final ${curves[name].iloc[-1]:,.0f}")
    return pd.DataFrame(curves)


def seg_metrics(eq: pd.DataFrame, a: str | None, b: str | None) -> pd.DataFrame:
    s = eq.loc[a:b] if (a or b) else eq
    rows = {}
    for col in s.columns:
        m = metrics(s[col])
        rows[col] = {"$10k became": 10_000 * s[col].iloc[-1] / s[col].iloc[0],
                     "Yearly": m["CAGR"], "Worst drop": m["Max drawdown"], "Sharpe": m["Sharpe"]}
    return pd.DataFrame(rows).T


def walk_forward(eq: pd.DataFrame, lookback_years: int = 3, first_year: int = 2019) -> pd.Series:
    """Each January pick the candidate with the highest return over the previous
    `lookback_years`, hold it for the year. Returns yearly returns of that choice."""
    cands = [c for c in eq.columns if not c.startswith("Benchmark")]
    y = eq.resample("YE").last()
    y.loc[eq.index[0] - pd.Timedelta(days=1)] = eq.iloc[0]
    y = y.sort_index()
    yr = y.pct_change().dropna()
    yr.index = yr.index.year
    picks, rets = {}, {}
    for year in yr.index:
        if year < first_year:
            continue
        past = yr.loc[year - lookback_years: year - 1, cands]
        if len(past) < lookback_years:
            continue
        best = (1 + past).prod().idxmax()
        picks[year], rets[year] = best, yr.loc[year, best]
    return pd.DataFrame({"picked": pd.Series(picks), "return": pd.Series(rets)})


def show(title: str, df: pd.DataFrame, sort: str = "$10k became") -> None:
    d = df.sort_values(sort, ascending=False).copy()
    d["$10k became"] = d["$10k became"].map(lambda v: f"${v:,.0f}")
    for col in ("Yearly", "Worst drop"):
        d[col] = d[col].map(lambda v: f"{v:+.0%}")
    d["Sharpe"] = d["Sharpe"].map(lambda v: f"{v:.2f}")
    print(f"\n=== {title} ===")
    print(d.to_string())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("ccxt").setLevel(logging.WARNING)
    pd.set_option("display.width", 200)

    cfg = load_config("config.toml")
    cfg_all = cfg.__class__(**{**cfg.__dict__, "symbols": tuple(BROAD)})
    frames = load_universe(cfg_all, refresh=not args.offline)
    start, is_end, oos = "2016-07-20", "2022-12-31", "2023-01-01"

    out = {}
    for label, uni in (("3 core coins", CORE), ("25 coins incl. losers", BROAD)):
        log.info("Universe: %s", label)
        eq = evaluate(uni, cfg, frames, start)
        out[label] = eq
        show(f"{label} | 2016-2022 (used to choose)", seg_metrics(eq, None, is_end))
        show(f"{label} | 2023-2026 (never seen when choosing)", seg_metrics(eq, oos, None))
        show(f"{label} | whole period", seg_metrics(eq, None, None))
        wf = walk_forward(eq)
        total = (1 + wf["return"]).prod()
        print(f"\n--- {label} | walk-forward: each January switch to the past-3-year winner ---")
        print(wf.assign(**{"return": wf["return"].map(lambda v: f"{v:+.0%}")}).to_string())
        print(f"Compounded {wf.index.min()}-{wf.index.max()}: $10k -> ${10_000 * total:,.0f}")
        yearly = eq.resample("YE").last().pct_change()
        yearly.iloc[0] = eq.resample("YE").last().iloc[0] / eq.iloc[0] - 1
        yearly.index = yearly.index.year
        yearly.T.map(lambda v: f"{v:+.0%}").to_csv(f"reports/research_yearly_{len(uni)}coins.csv")
        eq.to_csv(f"reports/research_equity_{len(uni)}coins.csv")
    return out


if __name__ == "__main__":
    main()
