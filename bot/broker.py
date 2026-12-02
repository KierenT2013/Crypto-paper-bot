"""Simulated (paper) broker: cash, positions, fees, slippage, P&L.

The backtester and the live paper trader both use this class, so a
strategy behaves the same way in both. It never talks to an exchange.
"""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

EPS = 1e-12


@dataclass
class Fill:
    ts: str
    symbol: str
    side: str          # "buy" | "sell"
    qty: float
    price: float       # fill price after slippage
    notional: float
    fee: float
    realized_pnl: float
    target_weight: float


@dataclass
class Position:
    qty: float = 0.0
    avg_cost: float = 0.0   # average fill price incl. slippage (fees tracked separately)


@dataclass
class PaperBroker:
    cash: float
    fee_rate: float = 0.001
    slippage: float = 0.0005
    positions: dict[str, Position] = field(default_factory=dict)
    fees_paid: float = 0.0
    realized_pnl: float = 0.0
    n_trades: int = 0
    turnover: float = 0.0

    # ---- valuation -------------------------------------------------------
    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + sum(p.qty * prices[s] for s, p in self.positions.items() if p.qty > EPS)

    def weights(self, prices: dict[str, float]) -> dict[str, float]:
        eq = self.equity(prices)
        return {s: (p.qty * prices[s] / eq if eq > 0 else 0.0)
                for s, p in self.positions.items() if p.qty > EPS}

    # ---- order execution -------------------------------------------------
    def _buy(self, ts: str, sym: str, notional: float, price: float, tw: float) -> Fill | None:
        notional = min(notional, self.cash / (1 + self.fee_rate))
        if notional <= 1e-8:
            return None
        px = price * (1 + self.slippage)
        qty = notional / px
        fee = notional * self.fee_rate
        pos = self.positions.setdefault(sym, Position())
        pos.avg_cost = (pos.avg_cost * pos.qty + px * qty) / (pos.qty + qty)
        pos.qty += qty
        self.cash -= notional + fee
        self.fees_paid += fee
        self.realized_pnl -= fee
        self.n_trades += 1
        self.turnover += notional
        return Fill(ts, sym, "buy", qty, px, notional, fee, -fee, tw)

    def _sell(self, ts: str, sym: str, qty: float, price: float, tw: float) -> Fill | None:
        pos = self.positions.get(sym)
        if pos is None or pos.qty <= EPS:
            return None
        qty = min(qty, pos.qty)
        px = price * (1 - self.slippage)
        notional = qty * px
        fee = notional * self.fee_rate
        pnl = (px - pos.avg_cost) * qty - fee
        pos.qty -= qty
        if pos.qty <= EPS:
            pos.qty, pos.avg_cost = 0.0, 0.0
        self.cash += notional - fee
        self.fees_paid += fee
        self.realized_pnl += pnl
        self.n_trades += 1
        self.turnover += notional
        return Fill(ts, sym, "sell", qty, px, notional, fee, pnl, tw)

    def rebalance(self, ts: str, targets: dict[str, float], prices: dict[str, float],
                  threshold: float = 0.0, rel_threshold: float = 0.25) -> list[Fill]:
        """Move the book toward `targets` (symbol -> fraction of equity).

        * A change is skipped (fee control) when it is smaller than BOTH
          `threshold` of equity and `rel_threshold` of the position's own size,
          so small positions in a many-coin portfolio can still be opened and
          adjusted. A target of 0 always closes the whole position.
        * Sells run before buys so the cash is there to fund them.
        * Symbols without a price are left untouched.
        """
        held = {s for s, p in self.positions.items() if p.qty > EPS}
        missing = held - set(prices)
        if missing:
            raise KeyError(f"No price for held position(s): {sorted(missing)}")
        eq = self.equity(prices)
        if eq <= 0:
            return []
        syms = [s for s in sorted(set(targets) | held) if s in prices and prices[s] > 0]

        sells, buys = [], []
        for s in syms:
            tw = max(0.0, targets.get(s, 0.0))
            cur_val = self.positions.get(s, Position()).qty * prices[s]
            delta = tw * eq - cur_val
            if tw == 0.0 and cur_val > 0:
                sells.append((s, self.positions[s].qty, tw))
            elif abs(delta) < min(threshold * eq, rel_threshold * max(tw * eq, cur_val)):
                continue
            elif delta < 0:
                sells.append((s, -delta / prices[s], tw))
            elif delta > 0:
                buys.append((s, delta, tw))

        fills = [f for s, q, tw in sells if (f := self._sell(ts, s, q, prices[s], tw))]
        fills += [f for s, n, tw in buys if (f := self._buy(ts, s, n, prices[s], tw))]
        return fills

    # ---- persistence ------------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        d["positions"] = {s: asdict(p) for s, p in self.positions.items() if p.qty > EPS}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "PaperBroker":
        d = dict(d)
        d["positions"] = {s: Position(**p) for s, p in d.get("positions", {}).items()}
        return cls(**d)


def save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str))
    tmp.replace(path)      # atomic: a crash never leaves a half-written state file


def append_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    if new:
        fieldnames = list(rows[0].keys())
    else:  # keep the existing header so the file stays one consistent table
        with path.open(newline="") as fh:
            fieldnames = next(csv.reader(fh))
    with path.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)
