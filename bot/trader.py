"""Live paper trading loop.

Each cycle:
  1. download the most recent CLOSED bars for every symbol,
  2. if a new bar has closed since the last rebalance, compute target weights
     and rebalance the paper portfolio at the current ticker price
     (+ slippage + fees),
  3. mark the portfolio to market and append to the equity log,
  4. persist state atomically, so the bot can be stopped and resumed.

No orders are ever sent to an exchange.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import pandas as pd

from .broker import PaperBroker, append_csv, save_json
from .config import Config
from .data import fetch_recent, make_exchange
from .strategy import describe, latest_targets

log = logging.getLogger(__name__)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PaperTrader:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.exchange = make_exchange(cfg.exchange_id)
        self.state_path = cfg.path(cfg.state_file)
        self.state = self._load()

    # ------------------------------------------------------------ state --
    def _load(self) -> dict:
        if self.state_path.exists():
            st = json.loads(self.state_path.read_text())
            log.info("Resumed paper account from %s (last bar %s)",
                     self.state_path, st.get("last_bar"))
            return st
        log.info("New paper account with %.2f %s", self.cfg.starting_cash, self.cfg.quote)
        broker = PaperBroker(cash=self.cfg.starting_cash, fee_rate=self.cfg.costs.fee_rate,
                             slippage=self.cfg.costs.slippage)
        return {"created": utcnow(), "starting_cash": self.cfg.starting_cash,
                "last_bar": None, "broker": broker.to_dict(), "last_equity": self.cfg.starting_cash,
                "peak_equity": self.cfg.starting_cash}

    def _save(self, broker: PaperBroker) -> None:
        self.state["broker"] = broker.to_dict()
        save_json(self.state_path, self.state)

    def benchmark_symbol(self) -> str:
        return next((s for s in self.cfg.symbols if s.startswith("BTC/")), self.cfg.symbols[0])

    # ------------------------------------------------------------- data --
    def _symbols(self, broker: PaperBroker) -> list[str]:
        held = list(broker.open_positions())
        return list(dict.fromkeys([*self.cfg.symbols, *held]))

    def _closes(self, symbols: list[str]) -> pd.DataFrame:
        bars = self.cfg.strategy.warmup + 200   # extra history so the breakout in/out state is settled
        frames = {s: fetch_recent(self.exchange, s, self.cfg.timeframe, bars)["close"] for s in symbols}
        return pd.DataFrame(frames).sort_index()

    def _prices(self, symbols: list[str]) -> dict[str, float]:
        out = {}
        for s in symbols:
            t = self.exchange.fetch_ticker(s)
            px = t.get("last") or t.get("close")
            if not px and t.get("bid") and t.get("ask"):
                px = (t["bid"] + t["ask"]) / 2
            if not px:
                raise RuntimeError(f"No usable price for {s}")
            out[s] = float(px)
        return out

    # ------------------------------------------------------------- cycle --
    def _broker(self) -> PaperBroker:
        broker = PaperBroker.from_dict(self.state["broker"])
        # cost settings always come from the current config
        broker.fee_rate, broker.slippage = self.cfg.costs.fee_rate, self.cfg.costs.slippage
        return broker

    def step(self) -> list:
        broker = self._broker()
        symbols = self._symbols(broker)
        closes = self._closes(symbols)
        strat_cols = [s for s in self.cfg.symbols if s in closes.columns]
        last_bar = closes[strat_cols].dropna(how="all").index[-1].isoformat()
        prices = self._prices(symbols)

        fills = []
        if last_bar != self.state.get("last_bar"):
            targets = latest_targets(closes[strat_cols], self.cfg.strategy, self.cfg.timeframe)
            # coins removed from the config are wound down
            targets |= {s: 0.0 for s in symbols if s not in strat_cols}
            log.info("New %s bar closed at %s -> targets %s", self.cfg.timeframe, last_bar,
                     {k: round(v, 3) for k, v in targets.items()})
            fills = broker.rebalance(utcnow(), targets, prices, self.cfg.strategy.rebalance_threshold)
            for f in fills:
                log.info("PAPER %s %.6f %s @ %.2f  (notional %.2f, fee %.2f)",
                         f.side.upper(), f.qty, f.symbol, f.price, f.notional, f.fee)
            if not fills:
                log.info("No trades needed (all changes under the %.0f%% threshold)",
                         self.cfg.strategy.rebalance_threshold * 100)
            append_csv(self.cfg.path(self.cfg.trades_file), [f.__dict__ for f in fills])
            self.state["last_bar"] = last_bar
            self.state["last_targets"] = targets

        now = datetime.now(timezone.utc)
        last_charge = self.state.get("last_borrow_charge")
        if last_charge:
            years = (now - datetime.fromisoformat(last_charge)).total_seconds() / (365 * 86400)
            cost = broker.charge_borrow(prices, years, self.cfg.costs.short_borrow_rate)
            if cost > 0:
                log.info("Short borrowing cost %.2f", cost)
        self.state["last_borrow_charge"] = now.isoformat(timespec="seconds")

        eq = broker.equity(prices)
        self.state["last_equity"] = eq
        self.state["peak_equity"] = max(self.state.get("peak_equity", eq), eq)
        self.state["last_prices"] = prices
        self.state.setdefault("start_prices", prices)   # for "vs. just holding" comparisons
        self.state["last_update"] = utcnow()
        bench = self.benchmark_symbol()
        append_csv(self.cfg.path(self.cfg.equity_file), [{
            "ts": utcnow(), "equity": round(eq, 2), "cash": round(broker.cash, 2),
            "exposure": round(sum(abs(w) for w in broker.weights(prices).values()), 4),
            "bench_price": prices.get(bench)}])
        self._save(broker)
        log.info("Equity %.2f %s (%+.2f%% since start) | cash %.2f | exposure %.0f%%",
                 eq, self.cfg.quote, (eq / self.state["starting_cash"] - 1) * 100, broker.cash,
                 sum(abs(w) for w in broker.weights(prices).values()) * 100)
        return fills

    def run_forever(self) -> None:
        log.info("Paper trading %s on %s (%s bars). Ctrl+C to stop.",
                 ", ".join(self.cfg.symbols), self.cfg.exchange_id, self.cfg.timeframe)
        failures = 0
        while True:
            try:
                self.step()
                failures = 0
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # network blips should not kill a long-running bot
                failures += 1
                log.exception("Cycle failed (%d in a row): %s", failures, exc)
            delay = min(self.cfg.poll_seconds * (2 ** min(failures, 4)), 3600)
            time.sleep(delay)

    # ------------------------------------------------------------ status --
    def status(self) -> str:
        broker = self._broker()
        symbols = self._symbols(broker)
        prices = self._prices(symbols)
        eq = broker.equity(prices)
        start = self.state["starting_cash"]
        lines = [
            f"Paper account since {self.state['created']}   (exchange: {self.cfg.exchange_id})",
            f"Equity      {eq:,.2f} {self.cfg.quote}   ({(eq / start - 1):+.2%} vs {start:,.2f} start)",
            f"Cash        {broker.cash:,.2f}",
            f"Drawdown    {eq / max(self.state.get('peak_equity', eq), eq) - 1:.2%} from peak",
            f"Fees paid   {broker.fees_paid:,.2f}    trades: {broker.n_trades}",
            f"Last bar    {self.state.get('last_bar')}   last update {self.state.get('last_update')}",
            "",
            f"{'Symbol':<10}{'Qty':>14}{'Price':>12}{'Value':>12}{'Weight':>8}{'Avg cost':>12}{'Unreal.':>10}",
        ]
        w = broker.weights(prices)
        for s, p in broker.positions.items():
            if abs(p.qty) <= 1e-12:
                continue
            val = p.qty * prices[s]
            lines.append(f"{s:<10}{p.qty:>14.6f}{prices[s]:>12,.2f}{val:>12,.2f}{w[s]:>8.1%}"
                         f"{p.avg_cost:>12,.2f}{(prices[s] / p.avg_cost - 1):>+10.1%}")
        if not broker.open_positions():
            lines.append("(flat: no open positions)")
        closes = self._closes([s for s in self.cfg.symbols])
        lines += ["", f"Current signal ({self.cfg.strategy.name}, last closed bar):",
                  describe(closes, self.cfg.strategy, self.cfg.timeframe)
                  .to_string(float_format=lambda v: f"{v:,.4g}"),
                  "", "Target weights now: " + ", ".join(
                      f"{k} {v:.1%}" for k, v in latest_targets(
                          closes, self.cfg.strategy, self.cfg.timeframe).items())]
        return "\n".join(lines)
