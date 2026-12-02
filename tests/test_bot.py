import numpy as np
import pandas as pd
import pytest

from bot.backtest import run
from bot.broker import PaperBroker
from bot.config import Config, StrategyParams
from bot.data import drop_unclosed
from bot.strategy import breakout_weights, describe, target_weights

P = StrategyParams(name="trend", lookbacks=(5, 10, 20), vol_span=10, target_vol=0.5,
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
    p = StrategyParams(name="trend", lookbacks=(5, 10), vol_span=10, target_vol=5.0, max_asset_weight=0.4,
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


def test_small_positions_still_open_in_many_coin_portfolio():
    """25 coins x 4% each: every slice is under the 5% fee threshold, but
    positions must still be opened (bug found in the 25-coin research run)."""
    b = PaperBroker(cash=10_000, fee_rate=0.0, slippage=0.0)
    syms = [f"C{i}" for i in range(25)]
    fills = b.rebalance("t0", {s: 0.04 for s in syms}, {s: 1.0 for s in syms}, threshold=0.05)
    assert len(fills) == 25
    # a 1% drift on a 4% position (25% of its size) is not traded...
    n = b.n_trades
    b.rebalance("t1", {s: 0.041 for s in syms}, {s: 1.0 for s in syms}, threshold=0.05)
    assert b.n_trades == n


def test_halted_coin_is_held_at_last_price_and_not_traded():
    idx = pd.date_range("2021-01-01", periods=5, freq="D", tz="UTC")
    closes = pd.DataFrame({"X/USD": [10.0, 10.0, np.nan, np.nan, 12.0],
                           "Y/USD": [5.0, 5.0, 5.0, 5.0, 5.0]}, index=idx)
    opens = closes.copy()
    weights = pd.DataFrame({"X/USD": [1.0, 0.0, 0.0, 0.0, 0.0], "Y/USD": 0.0}, index=idx)
    cfg = Config(starting_cash=1_000.0).with_costs(fee_rate=0.0, slippage=0.0)
    res = run("t", opens, closes, weights, cfg, threshold=0.0)
    # bought X on day 1; sell signal arrives while X is halted -> can't sell until day 4
    assert list(res.equity.round(6)) == [1000.0, 1000.0, 1000.0, 1000.0, 1200.0]
    sells = res.fills[res.fills.side == "sell"]
    assert len(sells) == 1 and sells.iloc[0]["ts"] == idx[4].isoformat()


B = StrategyParams(name="breakout", entry_days=20, exit_days=10, min_history=50)


def test_breakout_has_no_lookahead():
    _, closes = synthetic(n=400, seed=5)
    full = breakout_weights(closes, B)
    for t in (80, 150, 260, 399):
        partial = breakout_weights(closes.iloc[: t + 1], B)
        pd.testing.assert_series_equal(partial.iloc[-1], full.iloc[t], check_names=False)


def test_breakout_live_window_matches_full_history():
    """The live bot only downloads warmup+200 bars; it must reach the same
    decision as the backtest, which sees the whole history."""
    _, closes = synthetic(n=900, seed=9)
    full = breakout_weights(closes, B)
    window = B.warmup + 200
    for t in range(window, 900, 37):
        live = breakout_weights(closes.iloc[t + 1 - window: t + 1], B)
        pd.testing.assert_series_equal(live.iloc[-1], full.iloc[t], check_names=False)


def test_breakout_rules_on_a_known_path():
    idx = pd.date_range("2022-01-01", periods=8, freq="D", tz="UTC")
    c = pd.DataFrame({"X/USD": [10, 11, 12, 13, 12, 11, 9, 10.0]}, index=idx)
    p = StrategyParams(name="breakout", entry_days=2, exit_days=2, min_history=1)
    w = breakout_weights(c, p)["X/USD"].tolist()
    # in once the close beats the prior 2 closes (bar 2), out when it drops below the prior 2 (bar 5)
    assert w == [0, 0, 0.5, 0.5, 0.5, 0, 0, 0]   # 0.5 = default per-coin cap
    d = describe(c, p)
    assert d.loc["X/USD", "signal"].startswith("out, buys above")


# ------------------------------------------------------------- shorting --
def test_short_profits_when_price_falls_and_accounts_exactly():
    b = PaperBroker(cash=1_000, fee_rate=0.0, slippage=0.0)
    b.rebalance("t0", {"X": -0.5}, {"X": 100.0})          # short $500 worth
    assert b.positions["X"].qty == pytest.approx(-5.0)
    assert b.cash == pytest.approx(1_500.0)                # sale proceeds held as cash
    assert b.equity({"X": 80.0}) == pytest.approx(1_100.0)  # price -20% -> +$100
    b.rebalance("t1", {"X": 0.0}, {"X": 80.0})
    assert b.positions["X"].qty == 0 and b.cash == pytest.approx(1_100.0)
    assert b.realized_pnl == pytest.approx(100.0)


def test_flip_long_to_short_in_one_rebalance():
    b = PaperBroker(cash=1_000, fee_rate=0.001, slippage=0.0)
    b.rebalance("t0", {"X": 0.5}, {"X": 10.0})
    fills = b.rebalance("t1", {"X": -0.5}, {"X": 10.0})
    assert [f.side for f in fills] == ["sell", "sell"]       # close the long, then open the short
    assert b.positions["X"].qty < 0
    assert b.weights({"X": 10.0})["X"] == pytest.approx(-0.5, abs=0.002)


def test_borrow_cost_charged_on_shorts_only():
    b = PaperBroker(cash=1_000, fee_rate=0.0, slippage=0.0)
    b.rebalance("t0", {"X": -0.5, "Y": 0.4}, {"X": 100.0, "Y": 10.0})
    cost = b.charge_borrow({"X": 100.0, "Y": 10.0}, years=1.0, annual_rate=0.10)
    assert cost == pytest.approx(50.0)                     # 10% of the $500 short only


S = StrategyParams(name="breakout", entry_days=20, exit_days=10, min_history=50, allow_short=True)


def test_short_breakout_no_lookahead_and_live_parity():
    _, closes = synthetic(n=900, seed=11)
    full = breakout_weights(closes, S)
    assert (full < 0).any().any() and (full > 0).any().any()
    window = S.warmup + 200
    for t in range(window, 900, 41):
        pd.testing.assert_series_equal(breakout_weights(closes.iloc[: t + 1], S).iloc[-1],
                                       full.iloc[t], check_names=False)
        pd.testing.assert_series_equal(breakout_weights(closes.iloc[t + 1 - window: t + 1], S).iloc[-1],
                                       full.iloc[t], check_names=False)


def test_short_breakout_rules_on_a_known_path():
    idx = pd.date_range("2022-01-01", periods=8, freq="D", tz="UTC")
    c = pd.DataFrame({"X/USD": [10, 9, 8, 7, 8, 9, 11, 10.0]}, index=idx)
    p = StrategyParams(name="breakout", entry_days=2, exit_days=2, min_history=1, allow_short=True)
    w = breakout_weights(c, p)["X/USD"].tolist()
    # short when the close falls below the prior 2 closes (bar 2); at bar 5 the close beats the
    # prior 2 closes, which (entry == exit window here) both covers the short and goes long
    assert w == [0, 0, -0.5, -0.5, -0.5, 0.5, 0.5, 0.5]
    assert describe(c, p).loc["X/USD", "signal"].startswith("long")


def test_engine_with_shorts_matches_vectorised_returns_without_costs():
    opens, closes = synthetic(n=500, seed=13)
    w = breakout_weights(closes, S)
    cfg = Config(starting_cash=1.0).with_costs(fee_rate=0.0, slippage=0.0, short_borrow_rate=0.0)
    res = run("t", opens, closes, w, cfg, threshold=0.0)
    r = closes.pct_change().fillna(0.0)
    vec = (1 + (w.shift(1).fillna(0.0) * r).sum(axis=1)).cumprod()
    np.testing.assert_allclose(res.equity.values, vec.values, rtol=1e-9)


G = StrategyParams(name="breakout", entry_days=20, exit_days=10, min_history=50,
                   allow_short=True, short_regime_days=100)


def test_regime_shorts_only_in_downtrends_no_lookahead_and_live_parity():
    _, closes = synthetic(n=900, seed=21)
    full = breakout_weights(closes, G)
    below = closes < closes.rolling(100).mean()
    assert not ((full < 0) & ~below).any().any()            # never short above the 100-day average
    assert (full < 0).any().any()
    window = G.warmup + 200
    for t in range(window, 900, 43):
        pd.testing.assert_series_equal(breakout_weights(closes.iloc[: t + 1], G).iloc[-1],
                                       full.iloc[t], check_names=False)
        pd.testing.assert_series_equal(breakout_weights(closes.iloc[t + 1 - window: t + 1], G).iloc[-1],
                                       full.iloc[t], check_names=False)
