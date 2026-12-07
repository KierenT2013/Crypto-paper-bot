#!/usr/bin/env python3
"""Export everything the Claude dashboard shows into one JSON file.

  python export_dashboard.py            # writes dashboard/data.json

Sections: meta, account, equity, positions, signals, trades, backtest_summary,
backtest_yearly, backtest_equity, compare. Each is a list of row objects.
Live prices come from the exchange; everything else from state/ and reports/.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from bot.config import load_config
from bot.strategy import breakout_position, latest_targets
from bot.trader import PaperTrader

ROOT = Path(__file__).resolve().parent


def coin(sym: str) -> str:
    return sym.split("/")[0]


def r(v, nd=4):
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return None
    return round(float(v), nd)


def main() -> None:
    cfg = load_config(ROOT / "config.toml")
    trader = PaperTrader(cfg)
    st = trader.state
    broker = trader._broker()
    prices = trader._prices(trader._symbols(broker))
    eq = broker.equity(prices)
    start = st["starting_cash"]
    bench = trader.benchmark_symbol()
    sp = st.get("start_prices", {}).get(bench)
    w = broker.weights(prices)
    now = datetime.now(timezone.utc)
    p = cfg.strategy

    account = [{
        "strategy": f"Breakout {p.entry_days}/{p.exit_days}" if p.name == "breakout" else "Trend",
        "shorts": ("only in downtrends" if p.short_regime_days else "on") if p.allow_short else "off",
        "balance": r(eq, 2), "start_cash": r(start, 2), "pnl": r(eq - start, 2),
        "pnl_pct": r(eq / start - 1, 5),
        "btc_pct": r(prices[bench] / sp - 1, 5) if sp else None,
        "cash": r(broker.cash, 2),
        "invested_pct": r(sum(abs(v) for v in w.values()), 4),
        "drawdown_pct": r(eq / max(st.get("peak_equity", eq), eq) - 1, 5),
        "trades": broker.n_trades, "fees": r(broker.fees_paid + broker.borrow_paid, 2),
        "started": str(st.get("created", ""))[:10],
        "last_bar": str(st.get("last_bar", ""))[:10],
    }]

    ef = cfg.path(cfg.equity_file)
    equity = []
    if ef.exists():
        e = pd.read_csv(ef, parse_dates=["ts"])
        # same BTC starting price as the "Holding BTC instead" figure
        b0 = sp or (e["bench_price"].dropna().iloc[0] if e["bench_price"].notna().any() else None)
        for row in e.itertuples():
            equity.append({"time": row.ts.isoformat(), "balance": r(row.equity, 2),
                           "btc_hold": r(start * row.bench_price / b0, 2) if b0 and pd.notna(row.bench_price) else None,
                           "invested_pct": r(row.exposure, 4), "live": False})

    # Final point at live prices, so the chart ends where the summary cards are.
    if equity and sp:
        equity.append({"time": now.isoformat(timespec="seconds"), "balance": r(eq, 2),
                       "btc_hold": r(start * prices[bench] / sp, 2),
                       "invested_pct": r(sum(abs(v) for v in w.values()), 4), "live": True})

    positions = []
    for s, pos in broker.open_positions().items():
        positions.append({"coin": coin(s), "side": "Long" if pos.qty > 0 else "Short",
                          "value": r(abs(pos.qty) * prices[s], 2), "share_pct": r(abs(w[s]), 4),
                          "gain_pct": r((prices[s] / pos.avg_cost - 1) * (1 if pos.qty > 0 else -1), 5),
                          "qty": r(abs(pos.qty), 8), "avg_cost": r(pos.avg_cost, 4), "price": r(prices[s], 4)})

    closes = trader._closes(list(cfg.symbols))
    tgt = latest_targets(closes, p, cfg.timeframe)
    state = breakout_position(closes, p).iloc[-1] if p.name == "breakout" else None
    signals = []
    for s in cfg.symbols:
        c = closes[s].dropna()
        px = prices.get(s, float(c.iloc[-1]))
        buy_above = float(c.tail(p.entry_days).max())
        sell_below = float(c.tail(p.exit_days).min())
        st_now = 0 if state is None else int(state[s])
        if st_now > 0:
            status, trigger, gap = "Holding", sell_below, px / sell_below - 1
        elif st_now < 0:
            status, trigger, gap = "Short", float(c.tail(p.exit_days).max()), float(c.tail(p.exit_days).max()) / px - 1
        else:
            status, trigger, gap = "Waiting", buy_above, buy_above / px - 1
        signals.append({"coin": coin(s), "price": r(px, 4), "status": status, "trigger": r(trigger, 4),
                        "gap_pct": r(gap, 5), "buy_above": r(buy_above, 4), "sell_below": r(sell_below, 4),
                        "target_pct": r(tgt.get(s, 0.0), 4), "last_close": str(c.index[-1].date())})

    tf = cfg.path(cfg.trades_file)
    trades = []
    if tf.exists() and tf.stat().st_size:
        t = pd.read_csv(tf).iloc[::-1].head(100)
        for i, row in enumerate(t.itertuples()):
            trades.append({"id": i, "time": str(row.ts), "date": str(row.ts)[:10],
                           "action": row.side.capitalize(), "coin": coin(row.symbol),
                           "amount": r(row.notional, 2), "price": r(row.price, 4), "fee": r(row.fee, 2),
                           "pnl": r(row.realized_pnl, 2)})

    rep = ROOT / "reports"
    summ = pd.read_csv(rep / "backtest_summary.csv", index_col=[0, 1])
    backtest_summary = []
    for label, period in (("Full", "Jul 2016 – Nov 2026"), ("In-sample", "2016 – 2022"),
                          ("Out-of-sample", "2023 – 2026 (unseen)")):
        sr, br = summ.loc[(label, "Strategy")], summ.loc[(label, "Buy & hold BTC")]
        backtest_summary.append({"period": period, "bot_yearly": r(sr["CAGR"]), "bot_drop": r(sr["Max drawdown"]),
                                 "bot_sharpe": r(sr["Sharpe"], 2), "btc_yearly": r(br["CAGR"]),
                                 "btc_drop": r(br["Max drawdown"]), "btc_sharpe": r(br["Sharpe"], 2)})

    y = pd.read_csv(rep / "backtest_yearly.csv", index_col=0)
    be = pd.read_csv(rep / "backtest_equity.csv", index_col=0, parse_dates=True)
    last_day = be.index[-1]

    def year_label(yr: int) -> str:     # a year the backtest data doesn't finish is marked as partial
        if yr == last_day.year and (last_day.month, last_day.day) != (12, 31):
            return f"{yr} (to {last_day.strftime('%b')} {last_day.day})"
        return str(yr)

    backtest_yearly = [{"year": year_label(int(idx)), "bot": r(row["Strategy"]), "btc": r(row["Buy & hold BTC"])}
                       for idx, row in y.iterrows()]

    wk = be.resample("W").last().dropna(how="all")
    backtest_equity = [{"date": d.strftime("%Y-%m-%d"), "bot": r(row["Strategy"], 0),
                        "btc": r(row["Buy & hold BTC"], 0)} for d, row in wk.iterrows()]

    cmp = pd.read_csv(rep / "research_adaptive.csv")
    compare = [{k: (r(v) if isinstance(v, float) else v) for k, v in row.items()} for row in cmp.to_dict("records")]

    out = {
        "meta": [{"generated": now.isoformat(timespec="seconds"), "prices_at": now.strftime("%Y-%m-%d %H:%M UTC")}],
        "account": account, "equity": equity, "positions": positions, "signals": signals,
        "trades": trades, "backtest_summary": backtest_summary, "backtest_yearly": backtest_yearly,
        "backtest_equity": backtest_equity, "compare": compare,
    }
    path = ROOT / "dashboard" / "data.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(out, separators=(",", ":")))
    print(f"Wrote {path} ({path.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
