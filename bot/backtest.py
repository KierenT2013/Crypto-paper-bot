"""Bar-by-bar backtester built on the same PaperBroker the live bot uses.

Timing (no look-ahead):
  * weights are computed from bar t's close,
  * orders fill at bar t+1's OPEN, with slippage and fees,
  * equity is marked at every bar close.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .broker import PaperBroker
from .config import Config
from .strategy import PERIODS_PER_YEAR, strategy_weights


@dataclass
class BacktestResult:
    name: str
    equity: pd.Series         # marked at each bar close
    exposure: pd.Series       # gross weight at each bar close
    fills: pd.DataFrame
    broker: PaperBroker


def align(frames: dict[str, pd.DataFrame], col: str) -> pd.DataFrame:
    # Zero-volume bars are exchange placeholders (trading halts, delistings):
    # there was no real price to trade at, so treat them as missing.
    df = pd.DataFrame({s: f[col].where(f["volume"] > 0) for s, f in frames.items()}).sort_index()
    # bridge short exchange outages only; never fill before a coin is listed
    return df.ffill(limit=3)


def run(name: str, opens: pd.DataFrame, closes: pd.DataFrame, weights: pd.DataFrame,
        cfg: Config, threshold: float | None = None, start: str | None = None) -> BacktestResult:
    threshold = cfg.strategy.rebalance_threshold if threshold is None else threshold
    broker = PaperBroker(cash=cfg.starting_cash, fee_rate=cfg.costs.fee_rate,
                         slippage=cfg.costs.slippage)
    idx = closes.index if start is None else closes.index[closes.index >= pd.Timestamp(start, tz="UTC")]
    ppy = PERIODS_PER_YEAR.get(cfg.timeframe, 365)
    eq, expo, fills = [], [], []
    pending: dict[str, float] | None = None

    last: dict[str, float] = {}
    for ts in idx:
        o = {s: float(v) for s, v in opens.loc[ts].items() if pd.notna(v) and v > 0}
        c = {s: float(v) for s, v in closes.loc[ts].items() if pd.notna(v) and v > 0}
        # A held coin with no price today (halted / delisted) can't be traded:
        # it is valued at its last real price and left alone.
        stuck = {s: last[s] for s in broker.open_positions() if s not in c}
        if pending is not None:
            px = o | {s: c[s] for s in c if s not in o}
            tgt = dict(pending)
            if stuck:
                w_now = broker.weights(px | stuck)
                tgt |= {s: w_now[s] for s in stuck}
            fills += broker.rebalance(ts.isoformat(), tgt, px | stuck, threshold)
        last.update(c)
        broker.charge_borrow(c | stuck, 1 / ppy, cfg.costs.short_borrow_rate)
        e = broker.equity(c | stuck)
        eq.append(e)
        expo.append(sum(abs(v) for v in broker.weights(c | stuck).values()))
        pending = {s: float(w) for s, w in weights.loc[ts].items() if s in c}

    fdf = pd.DataFrame([f.__dict__ for f in fills])
    return BacktestResult(name, pd.Series(eq, idx), pd.Series(expo, idx), fdf, broker)


# ---------------------------------------------------------------- metrics --
def metrics(equity: pd.Series, ppy: int = 365, exposure: pd.Series | None = None) -> dict:
    equity = equity.dropna()
    if len(equity) < 3:
        return {}
    r = equity.pct_change().dropna()
    years = len(r) / ppy
    total = equity.iloc[-1] / equity.iloc[0] - 1
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if years > 0 else np.nan
    vol = r.std() * np.sqrt(ppy)
    sharpe = r.mean() / r.std() * np.sqrt(ppy) if r.std() > 0 else np.nan
    downside = r[r < 0].std() * np.sqrt(ppy)
    sortino = r.mean() * ppy / downside if downside > 0 else np.nan
    dd = equity / equity.cummax() - 1
    mdd = dd.min()
    out = {
        "Total return": total, "CAGR": cagr, "Volatility": vol, "Sharpe": sharpe,
        "Sortino": sortino, "Max drawdown": mdd,
        "Calmar": cagr / abs(mdd) if mdd < 0 else np.nan,
        "Worst day": r.min(),
    }
    if exposure is not None:
        out["Avg exposure"] = exposure.loc[equity.index].mean()
    return out


def yearly_returns(equity: pd.Series) -> pd.Series:
    y = equity.resample("YE").last()
    first = equity.iloc[0]
    return y.pct_change().fillna(y.iloc[0] / first - 1).rename(lambda t: t.year)


# ---------------------------------------------------------------- driver --
def backtest_all(cfg: Config, frames: dict[str, pd.DataFrame]) -> dict[str, BacktestResult]:
    opens, closes = align(frames, "open"), align(frames, "close")
    weights = strategy_weights(closes, cfg.strategy, cfg.timeframe)
    # Start trading once the first asset has finished its warm-up.
    first_trade = closes.index[_warm(closes, cfg)][0]

    results = {"Strategy": run("Strategy", opens, closes, weights, cfg, start=str(first_trade))}

    btc = next((s for s in closes.columns if s.startswith("BTC/")), closes.columns[0])
    bh = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    bh[btc] = 1.0
    results[f"Buy & hold {btc.split('/')[0]}"] = run(
        "B&H", opens, closes, bh, cfg, threshold=0.5, start=str(first_trade))

    listed = closes.notna()
    ew = listed.div(listed.sum(axis=1), axis=0).fillna(0.0)
    results["Equal-weight hold"] = run("EW", opens, closes, ew, cfg, threshold=0.10,
                                       start=str(first_trade))
    return results


def _warm(closes: pd.DataFrame, cfg: Config) -> pd.Series:
    counts = closes.notna().cumsum()
    return (counts >= cfg.strategy.warmup).any(axis=1)


def summary_table(results: dict[str, BacktestResult], cfg: Config) -> pd.DataFrame:
    ppy = PERIODS_PER_YEAR.get(cfg.timeframe, 365)
    oos = pd.Timestamp(cfg.oos_start, tz="UTC")
    rows = {}
    for name, res in results.items():
        e = res.equity
        for label, seg in (("Full", e), ("In-sample", e[e.index < oos]),
                           ("Out-of-sample", e[e.index >= oos])):
            m = metrics(seg, ppy, res.exposure)
            if m:
                rows[(label, name)] = m
    return pd.DataFrame(rows).T


def fmt_table(df: pd.DataFrame) -> str:
    pct = ["Total return", "CAGR", "Volatility", "Max drawdown", "Worst day", "Avg exposure"]
    out = df.copy().astype(object)
    for c in out.columns:
        if c in pct:
            out[c] = df[c].map(lambda v: f"{v:,.1%}" if pd.notna(v) else "-")
        else:
            out[c] = df[c].map(lambda v: f"{v:.2f}" if pd.notna(v) else "-")
    return out.to_string()


def plot(results: dict[str, BacktestResult], cfg: Config, path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(11, 9), sharex=True,
                                        gridspec_kw={"height_ratios": [3, 1.3, 1]})
    colors = {"Strategy": "#1f6feb"}
    for name, res in results.items():
        kw = dict(lw=1.8 if name == "Strategy" else 1.0, color=colors.get(name),
                  alpha=1.0 if name == "Strategy" else 0.75)
        ax1.plot(res.equity.index, res.equity.values, label=name, **kw)
        dd = res.equity / res.equity.cummax() - 1
        ax2.plot(dd.index, dd.values * 100, **kw)
    s = results["Strategy"]
    ax3.fill_between(s.exposure.index, s.exposure.values * 100, step="post", color="#1f6feb", alpha=0.35)
    oos = pd.Timestamp(cfg.oos_start, tz="UTC")
    for ax in (ax1, ax2, ax3):
        ax.axvline(oos, color="grey", ls="--", lw=0.8)
        ax.grid(alpha=0.25)
    ax1.set_yscale("log")
    ax1.set_ylabel("Equity (USD, log)")
    ax1.legend(loc="upper left")
    ax1.set_title(f"Backtest '{cfg.strategy.name}' on {', '.join(s.split('/')[0] for s in cfg.symbols)}  |  fee {cfg.costs.fee_rate:.2%} + "
                  f"slippage {cfg.costs.slippage:.2%} per trade  |  dashed line = out-of-sample start")
    ax2.set_ylabel("Drawdown %")
    ax3.set_ylabel("Invested %\n(long + short)")
    ax3.set_ylim(0, 105)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)
