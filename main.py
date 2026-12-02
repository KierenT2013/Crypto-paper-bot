#!/usr/bin/env python3
"""Crypto paper-trading bot.

  python main.py backtest            # download history, backtest, write report + chart
  python main.py robustness          # parameter / fee sensitivity grid
  python main.py paper               # run the live paper trader (Ctrl+C to stop)
  python main.py paper --once        # one cycle then exit (for cron / Task Scheduler)
  python main.py status              # show the paper account and current signal
  python main.py dashboard           # refresh the status block at the top of README.md
  python main.py reset               # wipe the paper account and start over
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from itertools import product
from pathlib import Path

import pandas as pd

from bot.backtest import backtest_all, fmt_table, plot, summary_table, yearly_returns
from bot.config import load_config
from bot.data import load_universe

log = logging.getLogger("bot")


def cmd_backtest(cfg, args) -> None:
    frames = load_universe(cfg, refresh=not args.offline)
    results = backtest_all(cfg, frames)
    table = summary_table(results, cfg)
    strat = results["Strategy"]

    yearly = pd.DataFrame({n: yearly_returns(r.equity) for n, r in results.items()})
    print("\n=== Performance (fees + slippage included) ===")
    print(fmt_table(table))
    print("\n=== Calendar-year returns ===")
    print(yearly.map(lambda v: f"{v:+.1%}").to_string())
    print(f"\nStrategy trades: {strat.broker.n_trades}   fees paid: {strat.broker.fees_paid:,.2f}"
          f"   final equity: {strat.equity.iloc[-1]:,.2f} from {cfg.starting_cash:,.2f}")

    out = cfg.path("reports")
    out.mkdir(exist_ok=True)
    plot(results, cfg, out / "backtest.png")
    table.to_csv(out / "backtest_summary.csv")
    yearly.to_csv(out / "backtest_yearly.csv")
    strat.fills.to_csv(out / "backtest_trades.csv", index=False)
    pd.DataFrame({n: r.equity for n, r in results.items()}).to_csv(out / "backtest_equity.csv")
    print(f"\nWrote {out}/backtest.png, backtest_summary.csv, backtest_yearly.csv, "
          f"backtest_trades.csv, backtest_equity.csv")


def cmd_robustness(cfg, args) -> None:
    """Does the edge survive other reasonable settings and higher fees?
    A strategy that only works at one exact parameter set is curve-fitted."""
    frames = load_universe(cfg, refresh=not args.offline)
    if cfg.strategy.name == "breakout":
        variants = {f"{e}/{x} days": dict(entry_days=e, exit_days=x)
                    for e, x in ((10, 5), (15, 7), (20, 10), (25, 12), (30, 15), (40, 20), (55, 20))}
    else:
        variants = {f"{name}, vol {tv}": dict(lookbacks=lbs, target_vol=tv)
                    for (name, lbs), tv in product(
                        {"fast 5-50": (5, 10, 20, 50), "default 10-200": (10, 20, 50, 100, 200),
                         "slow 50-200": (50, 100, 150, 200)}.items(), (0.3, 0.5, 0.8))}
    rows = []
    for (label, kw), fee in product(variants.items(), (0.001, 0.004, 0.008)):
        c = cfg.with_strategy(**kw).with_costs(fee_rate=fee)
        res = backtest_all(c, frames)
        t = summary_table(res, c)
        bh = [k for k in res if k.startswith("Buy")][0]
        for seg in ("Full", "Out-of-sample"):
            s, b = t.loc[(seg, "Strategy")], t.loc[(seg, bh)]
            rows.append({"settings": label, "fee": f"{fee:.1%}", "period": seg,
                         "CAGR": s["CAGR"], "Sharpe": s["Sharpe"], "MaxDD": s["Max drawdown"],
                         "B&H CAGR": b["CAGR"], "B&H MaxDD": b["Max drawdown"]})
        log.info("done %s fee=%.3f", label, fee)
    df = pd.DataFrame(rows)
    out = cfg.path("reports")
    out.mkdir(exist_ok=True)
    df.to_csv(out / "robustness.csv", index=False)
    pd.set_option("display.width", 200)
    for seg in ("Full", "Out-of-sample"):
        print(f"\n=== {cfg.strategy.name} | {seg} ===")
        d = df[df.period == seg].drop(columns="period").copy()
        for c in ("CAGR", "MaxDD", "B&H CAGR", "B&H MaxDD"):
            d[c] = d[c].map(lambda v: f"{v:+.1%}")
        d["Sharpe"] = d["Sharpe"].map(lambda v: f"{v:.2f}")
        print(d.to_string(index=False))
    print(f"\nWrote {out / 'robustness.csv'}")


def cmd_paper(cfg, args) -> None:
    from bot.trader import PaperTrader
    trader = PaperTrader(cfg)
    if args.force:          # e.g. after switching strategy: rebalance on the current bar now
        trader.state["last_bar"] = None
    if args.once:
        for attempt in range(1, 4):       # ride out brief exchange/network hiccups
            try:
                trader.step()
                break
            except Exception as exc:
                if attempt == 3:
                    raise
                log.warning("Cycle failed (%s); retrying in %ds", exc, 30 * attempt)
                time.sleep(30 * attempt)
                trader = PaperTrader(cfg)
                if args.force:
                    trader.state["last_bar"] = None
    else:
        try:
            trader.run_forever()
        except KeyboardInterrupt:
            log.info("Stopped. State saved in %s", cfg.path(cfg.state_file))


def cmd_status(cfg, args) -> None:
    from bot.trader import PaperTrader
    print(PaperTrader(cfg).status())


def cmd_dashboard(cfg, args) -> None:
    from bot import dashboard
    from bot.trader import PaperTrader
    trader = PaperTrader(cfg)
    chart_rel = "state/equity.png"
    has_chart = dashboard.chart(trader, cfg.path(chart_rel))
    block = dashboard.render(trader, chart_rel, has_chart)
    dashboard.update_readme(cfg.path("README.md"), block)
    print(block)


def cmd_reset(cfg, args) -> None:
    files = [cfg.path(p) for p in (cfg.state_file, cfg.trades_file, cfg.equity_file)]
    existing = [f for f in files if f.exists()]
    if not existing:
        print("Nothing to reset.")
        return
    if not args.yes and input(f"Delete {', '.join(map(str, existing))}? [y/N] ").lower() != "y":
        print("Aborted.")
        return
    for f in existing:
        f.unlink()
    print("Paper account reset.")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Crypto paper-trading bot (no real orders, ever).")
    p.add_argument("-c", "--config", default=str(Path(__file__).with_name("config.toml")))
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, hlp in (("backtest", cmd_backtest, "backtest on historical data"),
                          ("robustness", cmd_robustness, "parameter and fee sensitivity grid")):
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("--offline", action="store_true", help="use cached data only")
        sp.set_defaults(fn=fn)
    sp = sub.add_parser("paper", help="run the live paper trader")
    sp.add_argument("--once", action="store_true", help="run a single cycle and exit")
    sp.add_argument("--force", action="store_true",
                    help="rebalance now even if this bar was already traded (use after changing strategy)")
    sp.set_defaults(fn=cmd_paper)
    sub.add_parser("status", help="show paper account").set_defaults(fn=cmd_status)
    sub.add_parser("dashboard", help="write the status block at the top of README.md"
                   ).set_defaults(fn=cmd_dashboard)
    sp = sub.add_parser("reset", help="delete paper account state")
    sp.add_argument("-y", "--yes", action="store_true")
    sp.set_defaults(fn=cmd_reset)

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%Y-%m-%d %H:%M:%S",
                        stream=sys.stderr)
    logging.getLogger("ccxt").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    args.fn(load_config(args.config), args)


if __name__ == "__main__":
    main()
