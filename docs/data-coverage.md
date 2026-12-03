# Data coverage for the supply/demand DEX backtest

Measured on 2026-12-03 by `notebooks/supply_demand/data-smoke.ipynb` (outputs are saved in the notebook), with the gap logic in `data_tools/gap_report.py`.
A gap is a run of missing candles against a regular grid from the first to the last candle. DEX candles are raw, with no forward fill, so a gap means the
data set has no candle for that period. Figures are measured once on this date and are not reproduced by CI, which has no API key.

## Coverage

| Series | Venue | Timeframe | First candle | Last candle | Candles | Gaps | Missing candles | Gap total | Years |
|---|---|---|---|---|---|---|---|---|---|
| WETH/USDC 0.05% | Uniswap v3, Arbitrum | 4h | 2021-08-31 | 2026-12-03 | 11,435 | 5 | 84 | 14 days | 5.26 |
| WETH/USDC 0.05% | Uniswap v3, Arbitrum | 15m | 2021-08-31 | 2026-12-03 | 182,138 | 540 | 2,142 | 22 days 7.5 h | 5.26 |
| WBTC/USDC 0.05% | Uniswap v3, Arbitrum | 4h | 2022-10-24 | 2026-12-03 | 8,887 | 23 | 120 | 20 days | 4.11 |
| WBTC/USDC 0.05% | Uniswap v3, Arbitrum | 15m | 2022-10-24 | 2026-12-03 | 129,415 | 8,292 | 14,675 | 152 days 20.75 h | 4.11 |
| ETHUSDT | Binance spot | 4h | 2017-08-17 | 2026-12-03 | 20,371 | 0 | 0 | none | 9.30 |
| BTCUSDT | Binance spot | 4h | 2017-08-17 | 2026-12-03 | 20,371 | 0 | 0 | none | 9.30 |

Missing share of the grid: WETH 0.7% (4h) and 1.2% (15m); WBTC 1.3% (4h) and 10.2% (15m). The longest gap in all four DEX series is 2026-05-12 to 2026-05-24
(11 days 8 hours at 4h), the same dates for both pairs. Binance has no gaps.

## Pools

Every Uniswap v3 pool the data set lists on Arbitrum for WETH or WBTC against a USDC token (volume is USD, summed from daily candles; TVL is the pool's total value locked):

| Pool | Fee | Volume, all time | Volume, last 90 days | TVL, median of last 90 days | TVL, latest |
|---|---|---|---|---|---|
| WETH/USDC | 0.01% | $354M | $0.04M | $1.4k | $0.5k |
| WETH/USDC | 0.05% | $58.6B | $34.1M | $0.78M | $0.30M |
| WETH/USDC | 0.30% | $1.85B | $2.7M | $0.33M | $0.14M |
| WETH/USDC | 1% | $7.8M | $0.005M | $4k | $3k |
| WBTC/USDC | 0.05% | $685M | $4.0M | $83k | $70k |
| WBTC/USDC | 0.30% | $74M | $0.01M | $3.8k | $2.0k |

The 0.05% pool is the liquid one for both pairs, as the plan assumes. WBTC/USDC has no 0.01% pool in the data set, and its 1% pool could not be loaded (the API returned no daily candles, `NoJSONLData`).
Volume by calendar year for the two 0.05% pools (USD, from the 4h candles):

| Year | WETH/USDC | WBTC/USDC |
|---|---|---|
| 2021 | $4.0B | none |
| 2022 | $10.5B | $1.9M |
| 2023 | $29.2B | $183M |
| 2024 | $13.0B | $429M |
| 2025 | $1.65B | $52M |
| 2026 (to 3 Dec) | $0.22B | $19M |

## Is there enough history for the walk-forward design?

The design is a 12-month training window, 3-month test folds and a final 12-month holdout. It needs at least 27 months (2.25 years) in a series, and
more for several folds. Counting only length of history, with the last 12 months set aside as holdout and the first 12 months as the first training window:

| Series | Years of history | About how many 3-month test folds |
|---|---|---|
| WETH/USDC 0.05%, Arbitrum | 5.26 | 13 |
| WBTC/USDC 0.05%, Arbitrum | 4.11 | 8 |
| ETHUSDT and BTCUSDT, Binance | 9.30 | 29 |

So the history is long enough in every series. Three things in the data weaken that answer:

1. **Both pools trade much less now.** The holdout would be the last 12 months, which are the thinnest: WETH volume in 2025 is about 6% of 2023, and the WBTC pool's median TVL over the last 90 days is $83k.
   The plan's own threshold for adding pairs is $20M of liquidity. These pools are far below it today. Fills at the plan's assumed 3 bps price impact are not credible at that size, so the cost model (task B3) will need to read the pool's TVL.
2. **The data set only has USDC.e pools.** All seven pools the data set lists (six of them loaded, shown above) are quoted in USDC.e (the bridged token, `0xff970a61a04b1ca14834a43f5de4533ebddb5cc8`). No pool quoted in native
   Arbitrum USDC (`0xaf88d065e77c8cc2239327c5edb3a432268e5831`) was found, and trading has probably moved to those. Whether a native-USDC pool exists in the data set under another name is not checked here.
3. **The first candles of the WETH pool have implausible prices** (a 4h candle closing at 1,603 on 2021-08-31 is followed by one closing at 3,527 eight hours later, then candles near 3,400 to 3,500). The data is raw and not cleaned. The first weeks should not be used for training.

The WBTC 15-minute series misses 10.2% of its grid, so stop checks on it will often have no candle. Whether to forward-fill is a B3/B4 decision.
Binance covers 9.3 years with no gaps, which is why the plan builds zones on Binance candles.

## What could not be loaded

- Binance through the default host: `https://api.binance.com` answers HTTP 451 from the machine that ran this notebook. The full error was
  `Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms`. The notebook loaded Binance through
  `BASE_BINANCE_API_URL=https://data-api.binance.vision` (see `docs/environment.md`) and printed both hosts' ping status.
- WBTC/USDC 0.01% pool: not in the data set. WBTC/USDC 1% pool: no daily candles returned (`NoJSONLData`). Neither is a pool the plan uses.
