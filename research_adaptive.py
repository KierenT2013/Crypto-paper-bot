#!/usr/bin/env python3
"""Can the bot adapt to the market and make more money? An honest test.

Every approach below only uses information available at the time it decides
(walk-forward). Approaches are fixed up front; we choose on 2016-2022 and
confirm on 2023-2026, which played no part in the choice.

  1. Regime switch: allow shorts only while a coin is below its 200-day average
     (long-term downtrend); variants also restrict longs to uptrends.
  2. Self-tuning: every 30 days switch to the setup (of 12) with the best
     result over the trailing 180 or 365 days, after costs.
  3. Blend: hold the average position of 4 channel lengths, no switching.

Daily candles, BTC + ETH + SOL, 0.1% fee + 0.05% slippage per trade, 10%/yr
borrowing cost on shorts. Uses the bot's own breakout code.

  python research_adaptive.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from bot.backtest import align
from bot.config import StrategyParams, load_config
from bot.data import load_universe
from bot.strategy import _active, _caps, breakout_position

COST, BORROW, PPY = 0.0015, 0.10, 365
CHANNELS = [(15, 7), (20, 10), (30, 15), (55, 20)]
START = "2016-07-20"


def gated_weights(closes, entry, exit_, mode):
    """mode: 'long' | 'short' | 'gated_short' (shorts only below SMA200)
    | 'gated_both' (longs only above SMA200, shorts only below)."""
    p = StrategyParams(name="breakout", entry_days=entry, exit_days=exit_,
                       allow_short=mode != "long",
                       short_regime_days=200 if mode in ("gated_short", "gated_both") else 0)
    pos = breakout_position(closes, p)          # the bot's own code, incl. the downtrend rule
    up = closes > closes.rolling(200, min_periods=200).mean()
    if mode == "gated_both":
        pos = pos.where(~((pos > 0) & ~up), 0.0)
    act, n = _active(closes, p.warmup)
    return _caps(pos.where(act, 0.0).div(n, axis=0).fillna(0.0), p)


def net_returns(w, r):
    gross = (w.shift(1).fillna(0.0) * r).sum(axis=1)
    turnover = w.diff().abs().sum(axis=1).fillna(0.0)
    borrow = (-w.clip(upper=0)).shift(1).fillna(0.0).sum(axis=1) * BORROW / PPY
    return gross - turnover * COST - borrow


def self_tuning(cands: dict, r, lookback: int, every: int = 30):
    """Every `every` days pick the candidate with the best trailing `lookback`-day
    net return (known at that moment) and hold its positions until the next pick."""
    rets = pd.DataFrame({k: net_returns(w, r) for k, w in cands.items()})
    trailing = (1 + rets).rolling(lookback, min_periods=lookback).apply(np.prod, raw=True)
    names = list(cands)
    idx = r.index
    pick = pd.Series(index=idx, dtype=object)
    current = "20/10 long"
    for i, ts in enumerate(idx):
        if i % every == 0 and i > 0 and trailing.iloc[i - 1].notna().all():
            current = trailing.iloc[i - 1].idxmax()        # decided with data up to yesterday
        pick.iloc[i] = current
    w = sum(cands[k].where(pick.eq(k), 0.0) for k in names)
    return w, pick


def stats(ret, a=None, b=None):
    s = ret.loc[a:b]
    eq = (1 + s).cumprod()
    yrs = len(s) / PPY
    return (eq.iloc[-1] ** (1 / yrs) - 1, (eq / eq.cummax() - 1).min())


def main():
    cfg = load_config("config.toml")
    frames = load_universe(cfg, refresh=False)
    closes = align(frames, "close")
    r = closes.pct_change().fillna(0.0)

    cands = {}
    for e, x in CHANNELS:
        for mode, lab in (("long", "long"), ("short", "+shorts"), ("gated_short", "+shorts in downtrends")):
            cands[f"{e}/{x} {lab}"] = gated_weights(closes, e, x, mode)

    tests = {
        "20/10 long-only": cands["20/10 long"],
        "20/10 + shorts always": cands["20/10 +shorts"],
        "Regime: 20/10 + shorts only in downtrends": cands["20/10 +shorts in downtrends"],
        "Regime: longs only in uptrends, shorts only in downtrends": gated_weights(closes, 20, 10, "gated_both"),
        "Blend of 4 channel lengths, long-only": sum(cands[f"{e}/{x} long"] for e, x in CHANNELS) / 4,
        "Blend of 4, shorts only in downtrends":
            sum(cands[f"{e}/{x} +shorts in downtrends"] for e, x in CHANNELS) / 4,
    }
    picks = {}
    for lb in (180, 365):
        w, pick = self_tuning(cands, r, lb)
        tests[f"Self-tuning: best of 12 over last {lb} days"] = w
        picks[lb] = pick

    end = closes.index[-1]
    rows = []
    for name, w in tests.items():
        ret = net_returns(w, r).loc[START:]
        rows.append({"approach": name,
                     **{lab: "{:+.0%} / {:.0%}".format(*stats(ret, a, b)) for lab, a, b in (
                         ("2016-22 (choose)", None, "2022-12-31"),
                         ("2023-26 (unseen)", "2023-01-01", None),
                         ("last 12 months", end - pd.DateOffset(months=12), None))},
                     "trades/yr": int((w.diff().abs() > 1e-9).sum(axis=1).loc[START:].sum()
                                      / (len(w.loc[START:]) / PPY))})
    numeric = []
    for name, w in tests.items():
        ret = net_returns(w, r).loc[START:]
        row = {"approach": name}
        for key, a, b in (("choose", None, "2022-12-31"), ("unseen", "2023-01-01", None),
                          ("last12", end - pd.DateOffset(months=12), None)):
            row[f"{key}_yearly"], row[f"{key}_drop"] = stats(ret, a, b)
        numeric.append(row)
    btc = closes["BTC/USD"].pct_change().fillna(0.0).loc[START:]
    rows.append({"approach": "Hold BTC", **{lab: "{:+.0%} / {:.0%}".format(*stats(btc, a, b)) for lab, a, b in (
        ("2016-22 (choose)", None, "2022-12-31"), ("2023-26 (unseen)", "2023-01-01", None),
        ("last 12 months", end - pd.DateOffset(months=12), None))}, "trades/yr": 0})
    row = {"approach": "Hold BTC"}
    for key, a, b in (("choose", None, "2022-12-31"), ("unseen", "2023-01-01", None),
                      ("last12", end - pd.DateOffset(months=12), None)):
        row[f"{key}_yearly"], row[f"{key}_drop"] = stats(btc, a, b)
    numeric.append(row)
    pd.DataFrame(numeric).to_csv("reports/research_adaptive.csv", index=False)
    pd.set_option("display.width", 220)
    pd.set_option("display.max_colwidth", 60)
    print("Yearly return / worst drop, after fees, slippage and borrowing costs\n")
    print(pd.DataFrame(rows).set_index("approach").to_string())
    for lb, pick in picks.items():
        chg = pick[pick.ne(pick.shift())].loc[START:]
        print(f"\nSelf-tuning ({lb} days) switched {len(chg) - 1} times; last picks:")
        print(chg.tail(6).to_string())


if __name__ == "__main__":
    main()
