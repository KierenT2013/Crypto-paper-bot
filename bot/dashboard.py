"""Phone-friendly status page: a Markdown block at the top of README.md plus
an equity chart, so opening the repository on GitHub shows how the paper
account is doing."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .strategy import explain_latest, latest_targets

START, END = "<!-- STATUS:START -->", "<!-- STATUS:END -->"


def _money(v: float) -> str:
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def _price(v: float) -> str:
    return f"${v:,.2f}" if v < 1000 else f"${v:,.0f}"


def _coin(sym: str) -> str:
    return sym.split("/")[0]


def render(trader, chart_rel: str = "state/equity.png", has_chart: bool = False) -> str:
    cfg, st = trader.cfg, trader.state
    broker = trader._broker()
    prices = trader._prices(trader._symbols(broker))
    eq = broker.equity(prices)
    start = st["starting_cash"]
    peak = max(st.get("peak_equity", eq), eq)
    bench = trader.benchmark_symbol()
    sp = st.get("start_prices", {}).get(bench)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    since = str(st.get("created", ""))[:10]

    out = [START, "", "## Paper account", "",
           f"_Updated {now} · runs automatically every day after 00:00 UTC · "
           f"simulated money only, no real trades_", "",
           "| | |", "|---|---|",
           f"| **Balance** | **{_money(eq)}** |",
           f"| Profit / loss | {_money(eq - start)} ({eq / start - 1:+.2%}) |"]
    if sp:
        out.append(f"| If you'd just held {_coin(bench)} | {prices[bench] / sp - 1:+.2%} |")
    out += [f"| Invested / cash | {sum(broker.weights(prices).values()):.0%} / {_money(broker.cash)} |",
            f"| Drop from peak | {eq / peak - 1:.1%} |",
            f"| Trades · fees | {broker.n_trades} · {_money(broker.fees_paid)} |",
            f"| Started | {since} with {_money(start)} |", ""]

    held = [(s, p) for s, p in broker.positions.items() if p.qty > 0]
    out += ["### Holdings", ""]
    if held:
        w = broker.weights(prices)
        out += ["| Coin | Value | Share | Gain |", "|---|--:|--:|--:|"]
        out += [f"| {_coin(s)} | {_money(p.qty * prices[s])} | {w[s]:.0%} | "
                f"{prices[s] / p.avg_cost - 1:+.1%} |" for s, p in held]
    else:
        out.append("All cash: no coin is in an uptrend right now.")
    out.append("")

    closes = trader._closes(list(cfg.symbols))
    sig = explain_latest(closes, cfg.strategy, cfg.timeframe)
    tgt = latest_targets(closes, cfg.strategy, cfg.timeframe)
    n = len(cfg.strategy.lookbacks)
    out += ["### Today's signal", "",
            f"Trend = how many of the {n} moving averages "
            f"({', '.join(map(str, cfg.strategy.lookbacks))} days) the price is above.", "",
            "| Coin | Price | Trend | Target |", "|---|--:|:-:|--:|"]
    for s in cfg.symbols:
        r = sig.loc[s]
        trend = "n/a" if pd.isna(r["trend_score"]) else f"{round(r['trend_score'] * n)}/{n} up"
        out.append(f"| {_coin(s)} | {_price(prices.get(s, r['close']))} | {trend} | {tgt.get(s, 0):.0%} |")
    out.append("")

    tf = cfg.path(cfg.trades_file)
    if tf.exists() and tf.stat().st_size:
        t = pd.read_csv(tf).tail(8).iloc[::-1]
        out += ["### Recent trades", "", "| Date | Action | Amount | Price |", "|---|---|--:|--:|"]
        out += [f"| {str(r.ts)[:10]} | {r.side.capitalize()} {_coin(r.symbol)} | "
                f"{_money(r.notional)} | {_price(r.price)} |" for r in t.itertuples()]
        out.append("")

    if has_chart:
        out += [f"![Balance over time]({chart_rel})", ""]
    out += ["How it works and the backtest results are explained below.", "", END]
    return "\n".join(out)


def chart(trader, path: Path) -> bool:
    """Balance vs. just holding the benchmark coin. Needs at least 2 data points."""
    ef = trader.cfg.path(trader.cfg.equity_file)
    if not ef.exists():
        return False
    df = pd.read_csv(ef, parse_dates=["ts"])
    if len(df) < 2:
        return False
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    start = trader.state["starting_cash"]
    fig, ax = plt.subplots(figsize=(7, 3.6))
    ax.plot(df.ts, df.equity, color="#1f6feb", lw=2, label="Bot (paper)")
    if "bench_price" in df and df.bench_price.notna().any():
        b = df.bench_price.dropna()
        ax.plot(df.ts.loc[b.index], start * b / b.iloc[0], color="#e3a008", lw=1.2,
                label=f"Just holding {_coin(trader.benchmark_symbol())}")
    ax.axhline(start, color="grey", lw=0.8, ls="--")
    from matplotlib.dates import DateFormatter
    from matplotlib.ticker import FuncFormatter
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"${v:,.0f}"))
    ax.xaxis.set_major_formatter(DateFormatter("%b %d"))
    ax.grid(alpha=0.25)
    ax.legend(loc="upper left", fontsize=9)
    fig.autofmt_xdate()
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return True


def update_readme(readme: Path, block: str) -> None:
    text = readme.read_text() if readme.exists() else "# Crypto paper-trading bot\n"
    if START in text and END in text:
        text = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _: block, text, flags=re.S)
    else:  # put the status right under the title
        lines = text.split("\n", 1)
        text = lines[0] + "\n\n" + block + "\n" + (lines[1] if len(lines) > 1 else "")
    readme.write_text(text)
