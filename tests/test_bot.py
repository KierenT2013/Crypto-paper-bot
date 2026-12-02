import numpy as np
import pandas as pd
import pytest

from bot.backtest import run
from bot.broker import PaperBroker
from bot.config import Config, StrategyParams
from bot.data import drop_unclosed
from bot.strategy import target_weights

P = StrategyParams(lookbacks=(5, 10, 20), vol_span=10, target_vol=0.5,
                   max_asset_weight=1.0, max_gross=1.0, rebalance_threshold=0.0)


def synthetic(n=300, seed=0, symbols=("BTC/USD", "ETH/USD")):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC")
    closes = pd.DataFrame({s: 100 * np.exp(np.cumsum(rng.normal(0.001, 0.03, n))) for s in symbols},
                          index=idx)
    opens = closes.shift(1).fillna(closes.iloc[0])
    return opens, closes


def test_strategy_has_no_lookahead():
    """Weight at bar t must not change when future bars are appended."""
    _, closes = synthetic()
    full = target_weights(closes, P)
    for t in (60, 120, 250, 299):
        partial = target_weights(closes.iloc[: t + 1], P)
        pd.testing.assert_series_equal(partial.iloc[-1], full.iloc[t], check_names=False)


def test_weights_respect_caps():
    _, closes = synthetic(symbols=("A/USD", "B/USD", "C/USD"))
    p = StrategyParams(lookbacks=(5, 10), vol_span=10, target_vol=5.0, max_asset_weight=0.4,
                       max_gross=1.0)
    w = target_weights(closes, p)
    assert (w >= 0).all().all()
    assert (w <= 0.4 + 1e-12).all().all()
    assert (w.sum(axis=1) <= 1.0 + 1e-9).all()


def test_flat_before_warmup_and_for_unlisted_coin():
    _, closes = synthetic()
    closes.loc[closes.index[:150], "ETH/USD"] = np.nan        # ETH "lists" on day 150
    w = target_weights(closes, P)
    assert (w.iloc[: P.warmup - 1] == 0).all().all()
    assert (w["ETH/USD"].iloc[: 150 + P.warmup - 1] == 0).all()


def test_broker_round_trip_costs_exactly_fees_and_slippage():
    b = PaperBroker(cash=10_000, fee_rate=0.001, slippage=0.0005)
    b.rebalance("t0", {"BTC/USD": 1.0}, {"BTC/USD": 100.0})
    b.rebalance("t1", {"BTC/USD": 0.0}, {"BTC/USD": 100.0})
    assert b.positions["BTC/USD"].qty == 0
    buy_notional = 10_000 / 1.001
    qty = buy_notional / 100.05
    sell_net = qty * 99.95 * (1 - 0.001)
    assert b.cash == pytest.approx(sell_net, rel=1e-12)
    assert b.cash < 10_000
    assert b.realized_pnl == pytest.approx(b.cash - 10_000, rel=1e-9)


def test_broker_never_goes_negative_cash_and_respects_threshold():
    b = PaperBroker(cash=1_000, fee_rate=0.01, slippage=0.0)
    b.rebalance("t0", {"A": 0.6, "B": 0.6}, {"A": 10.0, "B": 20.0})   # asks for 120%
    assert b.cash >= -1e-9
    before = b.n_trades
    w = b.weights({"A": 10.0, "B": 20.0})
    b.rebalance("t1", {s: v + 0.01 for s, v in w.items()}, {"A": 10.0, "B": 20.0}, threshold=0.05)
    assert b.n_trades == before                                        # small change skipped


def test_broker_state_roundtrip():
    b = PaperBroker(cash=5_000)
    b.rebalance("t0", {"A": 0.5}, {"A": 10.0})
    b2 = PaperBroker.from_dict(b.to_dict())
    assert b2.equity({"A": 12.0}) == pytest.approx(b.equity({"A": 12.0}))


def test_engine_trades_next_open_not_same_close():
    """A signal on bar t's close must be filled at bar t+1's open."""
    idx = pd.date_range("2021-01-01", periods=4, freq="D", tz="UTC")
    closes = pd.DataFrame({"X/USD": [100.0, 100.0, 200.0, 200.0]}, index=idx)
    opens = pd.DataFrame({"X/USD": [100.0, 150.0, 150.0, 200.0]}, index=idx)
    weights = pd.DataFrame({"X/USD": [1.0, 1.0, 1.0, 1.0]}, index=idx)
    cfg = Config(starting_cash=1_000.0).with_costs(fee_rate=0.0, slippage=0.0)
    res = run("t", opens, closes, weights, cfg, threshold=0.0)
    first = res.fills.iloc[0]
    assert first["ts"] == idx[1].isoformat() and first["price"] == 150.0


def test_engine_matches_vectorised_returns_without_costs():
    """With zero costs and continuous rebalancing, equity must equal the
    textbook compounding of w[t-1] * r[t] (open == previous close)."""
    opens, closes = synthetic(n=400, seed=3)
    w = target_weights(closes, P)
    cfg = Config(starting_cash=1.0).with_costs(fee_rate=0.0, slippage=0.0)
    res = run("t", opens, closes, w, cfg, threshold=0.0)
    r = closes.pct_change().fillna(0.0)
    vec = (1 + (w.shift(1).fillna(0.0) * r).sum(axis=1)).cumprod()
    np.testing.assert_allclose(res.equity.values, vec.values, rtol=1e-9)


def test_drop_unclosed_handles_any_datetime_resolution():
    for unit in ("ns", "us", "ms"):
        idx = pd.DatetimeIndex(["2026-01-01", "2026-01-02", "2026-01-03"], tz="UTC").as_unit(unit)
        df = pd.DataFrame({"close": [1.0, 2.0, 3.0]}, index=idx)
        now = int(pd.Timestamp("2026-01-03 12:00", tz="UTC").timestamp() * 1000)
        out = drop_unclosed(df, 86_400_000, now)
        assert list(out["close"]) == [1.0, 2.0]   # the 01-03 bar is still forming


def test_csv_log_keeps_one_consistent_header(tmp_path):
    from bot.broker import append_csv
    f = tmp_path / "log.csv"
    append_csv(f, [{"ts": 1, "equity": 10.0}])
    append_csv(f, [{"ts": 2, "equity": 11.0, "surprise": "x"}])   # extra key must not break it
    assert pd.read_csv(f).columns.tolist() == ["ts", "equity"]
    assert len(pd.read_csv(f)) == 2


def test_readme_status_block_is_replaced_not_duplicated(tmp_path):
    from bot.dashboard import END, START, update_readme
    r = tmp_path / "README.md"
    r.write_text("# Title\n\nDocs here.\n")
    update_readme(r, f"{START}\none\n{END}")
    update_readme(r, f"{START}\ntwo\n{END}")
    text = r.read_text()
    assert text.count(START) == 1 and "two" in text and "one" not in text and "Docs here." in text
