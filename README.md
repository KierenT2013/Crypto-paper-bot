# Crypto paper-trading bot

<!-- STATUS:START -->

## Paper account

_Updated 2026-12-02 07:06 UTC · runs automatically every day after 00:00 UTC · simulated money only, no real trades_

| | |
|---|---|
| **Balance** | **$9,998.88** |
| Profit / loss | -$1.12 (-0.01%) |
| If you'd just held BTC | -0.05% |
| Invested / cash | 0% / $9,998.88 |
| Drop from peak | -0.0% |
| Trades · fees | 2 · $2.43 |
| Started | 2026-12-02 with $10,000.00 |

### Holdings

All cash: the strategy is waiting for a coin to break out.

### Today's signal

_Strategy: breakout._ Buys a coin when it closes above its highest close of the previous 20 days, sells when it closes below its lowest close of the previous 10 days. Each coin that is in gets an equal share.

| Coin | Price | Signal | Target |
|---|--:|---|--:|
| BTC | $59,734 | out, buys above $71,370 | 0% |
| ETH | $1,664 | out, buys above $2,017 | 0% |
| SOL | $72.33 | out, buys above $81.62 | 0% |

### Recent trades

| Date | Action | Amount | Price |
|---|---|--:|--:|
| 2026-12-02 | Sell SOL | $1,213.61 | $72.31 |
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
python main.py robustness    # current strategy across neighbouring settings and fee levels
python research.py           # the 10-strategy comparison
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

## The strategy: 20/10-day breakout

A long-or-cash breakout rule on BTC, ETH and SOL. It's the classic "Turtle"
style of trend following. At each daily close, for each coin:

- **Buy** when the close is above the highest close of the previous **20** days.
- **Sell** when the close is below the lowest close of the previous **10** days.
- Each coin that is "in" gets an equal third of the account. Coins that are out
  stay in cash. No leverage, no shorting.

It trades about 45 times a year across the three coins. Orders fill at the next
price with fees and slippage. The older trend + volatility strategy is still
available: set `name = "trend"` in `config.toml`.

## How it was chosen

`research.py` compares 10 standard strategy types plus two buy-and-hold
benchmarks. The rules were fixed before running anything:

1. **Pre-declared candidates only:** trend following (3 variants), a 200-day
   filter on BTC, relative-strength rotation (top 1/2/3 coins), breakouts
   (50/20 and 20/10 days) and dip-buying (RSI-2). No parameter mining.
2. **Choose on 2016–2022, judge on 2023–2026,** which the choice never saw.
3. **Walk-forward check:** every January, switch to whichever strategy made the
   most in the previous 3 years, as someone choosing live would have.
4. **Two universes:** the 3 core coins, and 25 coins that were large on
   Coinbase at some point, including ones that later collapsed or were
   delisted (EOS, MATIC, ICP, FIL, ALGO, ...).

Full output is in `reports/research_results.txt`. What it found:

- **Breakout 20/10 was the most consistent.** On the 3 core coins it was 2nd
  in 2016–2022 by money (1st on risk-adjusted return), and **1st in the unseen
  2023–2026 period**.
- **Its neighbours work too.** Every setting from 15/7 to 30/15 made 33–48% a
  year in 2023–2026, so 20/10 isn't a lucky spike. Expect the middle of that
  range, not the top.
- **It survives fees.** It trades ~450 times in 10 years against ~2,400 for the
  old strategy. At 0.8% fees it still made 33% a year in 2023–2026; the old
  strategy made 9%.
- **Chasing the past winner failed.** The 2016–2022 champion (hold the single
  strongest coin) was among the worst in 2023–2026: 11% a year with a −56%
  drop. Switching each January to the past-3-year winner turned $10k into $172k
  on the core coins over 2019–2026; the breakout alone made about $385k.
- **More coins didn't help.** On the 25-coin universe nothing beat simply
  holding BTC in 2023–2026; the breakout made 24% a year there. So the bot
  sticks to BTC, ETH and SOL.
- **Dip-buying doesn't work here.** RSI-2 made about 0–5% a year.

## Backtest results (breakout 20/10, BTC + ETH + SOL)

Coinbase daily data from July 2016 to November 2026, with 0.10% fee + 0.05%
slippage on every trade (`python main.py backtest`).

| Period | | Yearly | Sharpe | Worst drop | Avg. invested |
|---|---|---:|---:|---:|---:|
| 2023–2026 (unseen) | **Breakout 20/10** | **+48%** | **1.36** | **−28%** | 39% |
| | Hold BTC | +39% | 0.93 | −53% | 100% |
| | Old trend strategy | +31% | 1.04 | −30% | 49% |
| Whole 2016–2026 | **Breakout 20/10** | **+99%** | **1.78** | **−44%** | 40% |
| | Hold BTC | +54% | 0.98 | −84% | 100% |

| Year | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 YTD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Breakout 20/10 | +2651% | −2% | +47% | +216% | +163% | −32% | +162% | +45% | +22% | +0% |
| Hold BTC | +1324% | −73% | +94% | +305% | +59% | −64% | +156% | +121% | −6% | −32% |

`reports/backtest.png` shows the equity curves, drawdowns and exposure.

### What these numbers do and don't mean

- **Ignore the whole-period number.** Almost all of it comes from 2017, when
  ETH rose about 100×; that won't repeat. The 2023–2026 figure (+48% a year,
  probably ~35–45% for a typical setting) is the honest estimate, and the future
  can be worse.
- **It lags in steady bull markets.** 2019, 2020 and 2024 were all well behind
  holding BTC. It earns its keep by being in cash during crashes: 2018, 2022,
  2025 and 2026.
- **Drops of 30–45% still happen.** It lost 32% in 2022.
- **Some selection bias remains.** It was picked from 10 candidates using data
  that includes the test years' neighbours. The unseen-period, neighbouring-
  settings and fee checks reduce that risk but can't remove it. The coins were
  also chosen in 2026, knowing they survived.
- **Paper trade it for months** before trusting it with anything real.

## Configuration (`config.toml`)

| Key | Default | Meaning |
|---|---|---|
| `exchange.id` | `coinbaseexchange` | any ccxt id: `kraken`, `binance`, `bitstamp`, `okx`, … |
| `universe.symbols` | BTC, ETH, SOL /USD | pairs as the exchange names them (e.g. `BTC/USDT` on Binance) |
| `strategy.name` | `breakout` | `breakout` or `trend` |
| `strategy.entry_days` / `exit_days` | 20 / 10 | breakout channel lengths |
| `strategy.lookbacks`, `target_vol` | 10–200, 0.50 | trend strategy settings |
| `strategy.max_asset_weight` / `max_gross` | 0.5 / 1.0 | caps per coin and in total |
| `strategy.rebalance_threshold` | 0.05 | skip changes under 5% of equity (or 25% of the position) |
| `costs.fee_rate` / `costs.slippage` | 0.001 / 0.0005 | per trade, per side |
| `paper.starting_cash` | 10000 | paper account size |

After changing the strategy, run `python main.py paper --once --force` to
rebalance immediately instead of at the next daily close.

Behind a proxy? Set `HTTPS_PROXY`. The bot passes it to ccxt, which doesn't
read it by default.

## Project layout

```
main.py            CLI
research.py        10-strategy comparison (python research.py)
bot/strategy.py    breakout and trend strategies (causal: bar t uses data up to bar t only)
bot/broker.py      paper broker: cash, positions, fees, slippage, P&L, saved state
bot/backtest.py    bar-by-bar engine (signal at close t, fill at open t+1), metrics, chart
bot/trader.py      live paper loop
bot/dashboard.py   status block for README.md + balance chart
bot/data.py        ccxt download, pagination, CSV cache, drops the still-forming candle
.github/workflows/paper-trade.yml  daily run on GitHub Actions
tests/             look-ahead, live-vs-backtest parity, broker accounting, engine checks
```

Run the tests with `pip install pytest && python -m pytest -q`.
