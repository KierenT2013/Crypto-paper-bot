# Crypto paper-trading bot

<!-- STATUS:START -->

## Paper account

_Updated 2026-12-02 06:53 UTC · runs automatically every day after 00:00 UTC · simulated money only, no real trades_

| | |
|---|---|
| **Balance** | **$9,999.69** |
| Profit / loss | -$0.31 (-0.00%) |
| If you'd just held BTC | +0.12% |
| Invested / cash | 12% / $8,786.48 |
| Drop from peak | -0.0% |
| Trades · fees | 1 · $1.21 |
| Started | 2026-12-02 with $10,000.00 |

### Holdings

| Coin | Value | Share | Gain |
|---|--:|--:|--:|
| SOL | $1,213.21 | 12% | +0.1% |

### Today's signal

Trend = how many of the 5 moving averages (10, 20, 50, 100, 200 days) the price is above.

| Coin | Price | Trend | Target |
|---|--:|:-:|--:|
| BTC | $59,835 | 0/5 up | 0% |
| ETH | $1,666 | 0/5 up | 0% |
| SOL | $72.29 | 2/5 up | 12% |

### Recent trades

| Date | Action | Amount | Price |
|---|---|--:|--:|
| 2026-12-02 | Buy SOL | $1,212.31 | $72.24 |

![Balance over time](state/equity.png)

How it works and the backtest results are explained below.

<!-- STATUS:END -->

A crypto trading bot that **only paper trades**. It reads public market data
from an exchange (Coinbase by default, any [ccxt](https://github.com/ccxt/ccxt)
exchange works), runs a trend-following strategy, and simulates fills with fees
and slippage. It never sends an order and needs no API keys.

## Runs by itself on GitHub

You don't need to run anything. `.github/workflows/paper-trade.yml` runs the
bot on GitHub's servers every day at about 00:07 UTC. Each run:

1. runs one paper-trading cycle (`python main.py paper --once`),
2. refreshes the status block at the top of this page (`python main.py dashboard`),
3. commits the paper account in `state/` back to the repository.

Check on it by opening this repository in the GitHub app or a browser. To run
it immediately, go to **Actions → Daily paper trade → Run workflow**. GitHub
emails you if a run fails, and the next run continues from the saved account.
GitHub can start scheduled runs late on busy days. That's harmless: the bot
always trades on the last fully closed daily candle.

## Run it on a computer instead

Requires Python 3.11+.

```bash
pip install -r requirements.txt

python main.py backtest      # download ~10 years of daily data, backtest, write reports/
python main.py robustness    # same strategy across 36 parameter/fee combinations
python main.py paper         # live paper trading (leave running; Ctrl+C to stop, state is saved)
python main.py status        # account, positions, P&L and the current signal per coin
python main.py dashboard     # refresh the status block at the top of README.md
python main.py reset         # wipe the paper account
```

The strategy trades **once a day**, after the daily candle closes (00:00 UTC).
Instead of leaving `paper` running, you can schedule a single cycle a few
minutes after midnight UTC:

```cron
5 0 * * *  cd /path/to/crypto-paper-bot && python3 main.py paper --once >> state/bot.log 2>&1
```

Paper-account files: `state/paper_state.json` (the account), `state/paper_trades.csv`
(every fill) and `state/paper_equity.csv` (equity each cycle).

## The strategy

A long-or-cash trend follower with volatility targeting, on BTC, ETH and SOL.
Trend following (time-series momentum) is one of the most widely documented
effects in crypto and other markets. It is also simple, which leaves less room
to curve-fit.

At each daily close, for each coin:

1. **Trend score.** The bot checks whether the close is above its 10, 20, 50,
   100 and 200-day moving averages. The score is the fraction that are, from
   0.0 to 1.0. Using an ensemble avoids depending on one "magic" lookback.
2. **Volatility scaling.** The bot multiplies by `target_vol / realised_vol`,
   capped at 2×. It holds more when a coin is calm and less when it is violent.
3. **Diversification.** Each coin gets a 1/N slice. There's a per-coin cap and
   the total exposure is capped at 100% (no leverage, no shorting).
4. **Execution.** The bot rebalances at the next price, skipping changes under
   5% of equity to save fees.

A coin with all five trends down gets 0%. That is how it sidestepped most of
2018, 2022 and 2026.

## Backtest results

Coinbase daily data from July 2016 to November 2026, with 0.10% fee + 0.05%
slippage on every trade. `2023-01-01` onward is reported separately as
out-of-sample. The defaults were chosen before looking at that period.

| Period | | CAGR | Sharpe | Max drawdown | Avg. exposure |
|---|---|---:|---:|---:|---:|
| Full 2016–2026 | **Strategy** | **56.5%** | **1.62** | **−38.9%** | 40% |
| | Buy & hold BTC | 54.0% | 0.98 | −83.8% | 100% |
| Out-of-sample 2023–2026 | **Strategy** | **31.2%** | **1.05** | **−28.9%** | 49% |
| | Buy & hold BTC | 38.6% | 0.93 | −53.1% | 100% |

| Year | 2018 | 2022 | 2023 | 2024 | 2025 | 2026 YTD |
|---|---:|---:|---:|---:|---:|---:|
| Strategy | −11% | −23% | +85% | +51% | +1% | +2% |
| Buy & hold BTC | −73% | −64% | +156% | +121% | −6% | −32% |

`reports/backtest.png` shows the equity curves, drawdowns and exposure.

### What these numbers do and don't mean

- **It is not a money printer.** It earns about what holding BTC earned, with
  **less than half the drawdown**. Out of sample it made *less* than holding BTC
  (31% vs 39% a year) and lost far less in the bad stretches. Its edge is risk
  control, not higher returns. In a straight bull run it lags.
- **Fees matter a lot.** Out-of-sample CAGR for the default settings is 31% at
  0.1% fees, 22% at 0.4% and 11% at 0.8%. Coinbase's retail taker fees are at
  the high end, so set `fee_rate` to what you would actually pay. If your fees
  are high, the slower `[50, 100, 150, 200]` lookbacks trade less and held up
  best in `python main.py robustness`.
- **Faster settings did worse out of sample.** The 5–50 day variant fell to
  −11% a year at 0.8% fees. That is why the defaults lean slow.
- **There is survivorship bias.** BTC, ETH and SOL were chosen in 2026, knowing
  they survived. A 2016 trader would likely have picked some coins that died.
  Adding many small coins to `symbols` is not supported by this evidence.
- **The past is not a forecast.** Ten years is only a few crypto cycles.
  Paper trade it for months before trusting it with anything real.

## Configuration (`config.toml`)

| Key | Default | Meaning |
|---|---|---|
| `exchange.id` | `coinbaseexchange` | any ccxt id: `kraken`, `binance`, `bitstamp`, `okx`, … |
| `universe.symbols` | BTC, ETH, SOL /USD | pairs as the exchange names them (e.g. `BTC/USDT` on Binance) |
| `strategy.lookbacks` | 10, 20, 50, 100, 200 | moving-average lengths in the trend ensemble |
| `strategy.target_vol` | 0.50 | higher = more exposure and bigger drawdowns (0.3 ≈ −21% max DD, 0.8 ≈ −57%) |
| `strategy.max_asset_weight` / `max_gross` | 0.5 / 1.0 | caps per coin and in total |
| `strategy.rebalance_threshold` | 0.05 | ignore weight changes smaller than this |
| `costs.fee_rate` / `costs.slippage` | 0.001 / 0.0005 | per trade, per side |
| `paper.starting_cash` | 10000 | paper account size |

Behind a proxy? Set `HTTPS_PROXY`. The bot passes it to ccxt, which doesn't
read it by default.

## Project layout

```
main.py            CLI
bot/strategy.py    the signal (causal: bar t uses data up to bar t only)
bot/broker.py      paper broker: cash, positions, fees, slippage, P&L, saved state
bot/backtest.py    bar-by-bar engine (signal at close t, fill at open t+1), metrics, chart
bot/trader.py      live paper loop
bot/data.py        ccxt download, pagination, CSV cache, drops the still-forming candle
tests/             no-look-ahead test, broker accounting, engine vs. independent calculation
```

Run the tests with `pip install pytest && python -m pytest -q`.
