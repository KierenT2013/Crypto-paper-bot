"""Load config.toml into typed dataclasses."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path


@dataclass(frozen=True)
class StrategyParams:
    name: str = "breakout"           # "breakout" or "trend" (see bot/strategy.py)
    entry_days: int = 20             # breakout: buy above the highest close of this many days
    exit_days: int = 10              # breakout: sell below the lowest close of this many days
    min_history: int = 200           # breakout: days of history a coin needs before it can trade
    allow_short: bool = False        # breakout: also bet on falling prices (mirror-image rule)
    short_regime_days: int = 0       # >0: only short while the close is below its average of this many days
    lookbacks: tuple[int, ...] = (10, 20, 50, 100, 200)
    target_vol: float = 0.50
    vol_span: int = 30
    max_asset_weight: float = 0.50
    max_gross: float = 1.00
    rebalance_threshold: float = 0.05

    @property
    def warmup(self) -> int:
        """Bars needed before the strategy may take a position."""
        if self.name == "breakout":
            return max(self.entry_days, self.min_history, self.short_regime_days) + 1
        return max(max(self.lookbacks), self.vol_span) + 1


@dataclass(frozen=True)
class Costs:
    fee_rate: float = 0.0010
    slippage: float = 0.0005
    short_borrow_rate: float = 0.10  # yearly cost of borrowing coins to short, on the short value


@dataclass(frozen=True)
class Config:
    exchange_id: str = "coinbaseexchange"
    quote: str = "USD"
    timeframe: str = "1d"
    symbols: tuple[str, ...] = ("BTC/USD", "ETH/USD")
    strategy: StrategyParams = field(default_factory=StrategyParams)
    costs: Costs = field(default_factory=Costs)
    starting_cash: float = 10_000.0
    state_file: str = "state/paper_state.json"
    trades_file: str = "state/paper_trades.csv"
    equity_file: str = "state/paper_equity.csv"
    poll_seconds: int = 300
    bt_start: str = "2016-01-01"
    oos_start: str = "2023-01-01"
    cache_dir: str = "data"
    root: Path = Path(".")

    def path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p

    def with_strategy(self, **kw) -> "Config":
        return replace(self, strategy=replace(self.strategy, **kw))

    def with_costs(self, **kw) -> "Config":
        return replace(self, costs=replace(self.costs, **kw))


def _pick(cls, section: dict) -> dict:
    names = {f.name for f in fields(cls)}
    unknown = set(section) - names
    if unknown:
        raise ValueError(f"Unknown {cls.__name__} keys in config: {sorted(unknown)}")
    return dict(section)


def load_config(path: str | Path = "config.toml") -> Config:
    path = Path(path)
    with path.open("rb") as fh:
        raw = tomllib.load(fh)

    ex = raw.get("exchange", {})
    st = _pick(StrategyParams, raw.get("strategy", {}))
    if "lookbacks" in st:
        st["lookbacks"] = tuple(int(x) for x in st["lookbacks"])
    paper = raw.get("paper", {})
    bt = raw.get("backtest", {})

    return Config(
        exchange_id=ex.get("id", "coinbaseexchange"),
        quote=ex.get("quote", "USD"),
        timeframe=ex.get("timeframe", "1d"),
        symbols=tuple(raw.get("universe", {}).get("symbols", ["BTC/USD", "ETH/USD"])),
        strategy=StrategyParams(**st),
        costs=Costs(**_pick(Costs, raw.get("costs", {}))),
        starting_cash=float(paper.get("starting_cash", 10_000.0)),
        state_file=paper.get("state_file", "state/paper_state.json"),
        trades_file=paper.get("trades_file", "state/paper_trades.csv"),
        equity_file=paper.get("equity_file", "state/paper_equity.csv"),
        poll_seconds=int(paper.get("poll_seconds", 300)),
        bt_start=bt.get("start", "2016-01-01"),
        oos_start=bt.get("oos_start", "2023-01-01"),
        cache_dir=bt.get("cache_dir", "data"),
        root=path.resolve().parent,
    )
