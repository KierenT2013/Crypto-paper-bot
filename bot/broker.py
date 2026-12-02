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
    """Positions are signed: qty > 0 is long, qty < 0 is short (borrowed coins
    sold, as on a margin account or perpetual future). Short sale proceeds sit
    in cash, so equity = cash + sum(qty * price) holds for both sides."""
    cash: float
    fee_rate: float = 0.001
    slippage: float = 0.0005
    positions: dict[str, Position] = field(default_factory=dict)
    fees_paid: float = 0.0
    realized_pnl: float = 0.0
    n_trades: int = 0
    turnover: float = 0.0
    borrow_paid: float = 0.0

    # ---- valuation -------------------------------------------------------
    def open_positions(self) -> dict[str, Position]:
        return {s: p for s, p in self.positions.items() if abs(p.qty) > EPS}

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + sum(p.qty * prices[s] for s, p in self.open_positions().items())

    def weights(self, prices: dict[str, float]) -> dict[str, float]:
        """Signed weights: negative = short."""
        eq = self.equity(prices)
        return {s: (p.qty * prices[s] / eq if eq > 0 else 0.0)
                for s, p in self.open_positions().items()}

    def charge_borrow(self, prices: dict[str, float], years: float, annual_rate: float) -> float:
        """Cost of borrowing the coins that are sold short, pro rata for `years`."""
        short_value = sum(-p.qty * prices[s] for s, p in self.open_positions().items()
                          if p.qty < 0 and s in prices)
        cost = short_value * annual_rate * max(years, 0.0)
        self.cash -= cost
        self.borrow_paid += cost
        self.realized_pnl -= cost
        return cost

    # ---- order execution -------------------------------------------------
    def _trade(self, ts: str, sym: str, qty: float, price: float, tw: float) -> Fill | None:
        """qty > 0 buys, qty < 0 sells. Handles opening, adding, reducing,
        closing and flipping long <-> short, with average cost and realised P&L."""
        if abs(qty) <= EPS:
            return None
        px = price * (1 + self.slippage) if qty > 0 else price * (1 - self.slippage)
        notional = abs(qty) * px
        fee = notional * self.fee_rate
        pos = self.positions.setdefault(sym, Position())
        pnl = -fee
        if abs(pos.qty) > EPS and (qty > 0) != (pos.qty > 0):        # reducing / closing / flipping
            closing = min(abs(qty), abs(pos.qty))
            pnl += (px - pos.avg_cost) * closing * (1 if pos.qty > 0 else -1)
            new_qty = pos.qty + qty
            if abs(new_qty) <= EPS:
                pos.qty, pos.avg_cost = 0.0, 0.0
            elif (new_qty > 0) == (pos.qty > 0):
                pos.qty = new_qty
            else:                                                    # flipped side
                pos.qty, pos.avg_cost = new_qty, px
        else:                                                        # opening / adding
            new_qty = pos.qty + qty
            pos.avg_cost = (pos.avg_cost * abs(pos.qty) + px * abs(qty)) / abs(new_qty)
            pos.qty = new_qty
        self.cash -= qty * px + fee
        self.fees_paid += fee
        self.realized_pnl += pnl
        self.n_trades += 1
        self.turnover += notional
        return Fill(ts, sym, "buy" if qty > 0 else "sell", abs(qty), px, notional, fee, pnl, tw)

    def rebalance(self, ts: str, targets: dict[str, float], prices: dict[str, float],
                  threshold: float = 0.0, rel_threshold: float = 0.25) -> list[Fill]:
        """Move the book toward `targets` (symbol -> signed fraction of equity;
        negative = short).

        * A change is skipped (fee control) when it is smaller than BOTH
          `threshold` of equity and `rel_threshold` of the position's own size,
          so small positions in a many-coin portfolio can still be opened and
          adjusted. A target of 0 always closes the whole position.
        * Orders that shrink positions run first, then new shorts, then new
          longs; new longs are limited to the cash available (no leverage).
        * Symbols without a price are left untouched.
        """
        held = set(self.open_positions())
        missing = held - set(prices)
        if missing:
            raise KeyError(f"No price for held position(s): {sorted(missing)}")
        eq = self.equity(prices)
        if eq <= 0:
            return []
        syms = [s for s in sorted(set(targets) | held) if s in prices and prices[s] > 0]

        orders = []                     # (priority, symbol, signed qty, target weight)
        for s in syms:
            tw = float(targets.get(s, 0.0))
            q = self.positions.get(s, Position()).qty
            cur_val = q * prices[s]
            if tw == 0.0:
                if abs(q) <= EPS:
                    continue
                d = -q                                              # always close fully
            else:
                delta = tw * eq - cur_val
                if abs(delta) < min(threshold * eq, rel_threshold * max(abs(tw) * eq, abs(cur_val))):
                    continue
                d = delta / prices[s]
            if abs(q) > EPS and (d > 0) != (q > 0):                # shrink part first
                red = (1 if d > 0 else -1) * min(abs(d), abs(q))
                orders.append((0, s, red, tw))
                d -= red
            if abs(d) > EPS:
                orders.append((1 if d < 0 else 2, s, d, tw))

        fills = []
        for prio, s, q, tw in sorted(orders, key=lambda o: o[0]):
            if prio == 2:                                           # new long: cash-limited
                px = prices[s] * (1 + self.slippage)
                q = min(q, max(self.cash, 0.0) / (px * (1 + self.fee_rate)))
                if q * px <= 1e-8:
                    continue
            if f := self._trade(ts, s, q, prices[s], tw):
                fills.append(f)
        return fills

    # ---- persistence ------------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        d["positions"] = {s: asdict(p) for s, p in self.open_positions().items()}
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
