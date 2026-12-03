# DEX cost model and cost sweep

Task B03 of the [supply/demand DEX backtest plan](./plans/supply-demand-dex-backtest-plan.md) (section 3, 5 and 9). It prices what a swap costs on a
Uniswap v3 pool and turns that into the break-even win rate of the plan. It runs no strategy and says nothing about whether the strategy has an edge.

Code: `strategies/supply_demand_v1/dex_cost_model.py` (the model; standard library only, so the `unit-tests` job tests it without the framework) and
`strategies/supply_demand_v1/dex_cost_sweep.py` (the sweep and the capacity report). Tests: `tests/test_dex_cost_model.py`, `tests/test_dex_cost_sweep.py`.
The old CSV backtester keeps its own `fees_bps` and `slippage_bps`; this module does not change it.

## What it computes

On an AMM there are no resting orders. The entry, the stop and the target are market swaps. Each swap costs:

| Part | Source |
|---|---|
| Pool fee | The pair's `fee` field, in basis points (`pool_fee_fraction`). No default: a missing fee is an error. |
| Price impact | Pool TVL as it was known at that time. See the approximation below. |
| Gas | `gas_usd` per swap, divided by the swap size. Default $0.05, an assumption from the plan (not verified). |
| Stop-slippage penalty | `stop_slippage_penalty`, added only to a forced stop swap. Default 10 bps, an assumption (the plan's 26 bps loser minus 16 bps winner). |
| Cost multiplier | `cost_multiplier` scales all four, for the sweep at 0x, 1x and 2x. |

A round trip is an entry swap plus an exit swap. The exit is sized at the entry notional, a simplification (the real exit differs by the trade's gain or
loss, at most about R times the stop distance). A winner exits by target, a loser by a forced stop, and the cost of each is divided by the stop distance to
give `c_win` and `c_loss` in R. The break-even win rate is the plan's formula:

```
p_be = (1 + c_loss) / (R - c_win + 1 + c_loss)        c = round-trip cost % / stop distance %
```

`break_even_for_trades` applies it to a run: the mean `c_win` and `c_loss` over the run's trades. A result above 100% means no win rate breaks even.
The unit tests check the formula against every row of the plan's section 3 table (the 3R and 2R columns and the gross 25%).

## What the data gives, and the approximation

The framework gives pool TVL as a **daily** series (`liquidity=True` in `load_partial_data`): one USD value per sample, with open, high, low and close equal.
It gives no tick data and no in-range liquidity. Uniswap v3 liquidity is concentrated in price ranges, so impact from TVL is an approximation:

- The model treats the pool as constant-product with half the TVL on the quote side. A buy of `S` dollars then moves the average price by `2 S / TVL`.
- `concentration_factor` multiplies that depth, to credit liquidity concentrated near the price. **The default is 1: a no-concentration-credit baseline, not a strict bound.**
  TVL includes out-of-range single-sided positions that add no depth at the current price, and the model prices one pool, with no routing across fee tiers or
  other venues, so real cost can be above or below it. Any other value is an assumption. The data cannot tell us the true factor, so the sweep prints 1, 10 and 50 side by side. The values 10 and 50 are
  sensitivity points, not estimates.
- The TVL is for the bridged-USDC (USDC.e) pools, which are the pools the plan's symbol lookup returned (`docs/data-coverage.md`). Trading moved to native-USDC pools, so
  these pools' TVL understates the liquidity a real swap would find. Correction (2026-12-03, task B03b): this note first said the data set lists only USDC.e pools.
  It also lists native-USDC pools, found by token address; see [dex-venue-survey.md](./dex-venue-survey.md).

## Liquidity as it was at each time (no lookahead)

`LiquiditySeries.at(t)` returns the latest sample that was **complete** at `t`: a sample stamped day D is usable from D plus one day, never during D
(we do not know when in the day it was taken). It returns nothing, and the model raises `LiquidityUnavailable`, when there is no earlier sample or the
sample's stamp is more than `max_staleness` (default 7 days, an assumption) before `t`. It never uses a later value and never applies today's value to the past.
Tests cover each case, including a series whose future is replaced by a different path (the answer at `t` does not change).

## Run the sweep

Needs the framework environment (`docs/environment.md`) and a Trading Strategy API key in the environment. Run from the repository root:

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.dex_cost_sweep
```

Options: `--equity-usd`, `--stop-distance`, `--target-r`, `--gas-usd`, `--stop-penalty`, `--concentration`, `--max-staleness-days`, `--sweep-period`
and `--capacity-period`. The reference trade is 1% risk on `--equity-usd` (default $10,000, an assumption) with a 2% stop (the plan's 4h figure, an assumption),
so a $5,000 swap each way, priced at every 4h bar close. The key is read from the environment and never printed or written. CI does not run the sweep
(it has no key); the unit tests cover the same functions on synthetic data.

## Results, measured on 2026-12-03 (not reproduced by CI)

A later run reads newer data, so the 2026 rows will drift.

**Which pools these rows are.** The "WETH/USDC 0.05%" and "WBTC/USDC 0.05%" rows below are the Arbitrum **USDC.e** pools (bridged USDC), the ones the symbol lookup returned. They are not the
native-USDC pools. The native-USDC WETH/USDC 0.05% pool has a median TVL of $23.0M to $77.3M in each calendar year of its window and a break-even of 27.5% to 28.9% at 1x and factor 1
([dex-venue-survey.md](./dex-venue-survey.md)). The numbers in this section are unchanged and still describe the USDC.e pools.

Break-even win rate at 3R (gross 25.0%), reference trade $5,000, 2% stop, default assumptions, 7-day staleness. "Usable" is the share of 4h bars that had a
liquidity sample; the rest are skipped and counted, never filled. The 2026 rows and the 2025 rows include the plan's final 12-month holdout window
(2025-12-03 to 2026-12-03); these are liquidity and cost statistics only, not strategy results.

Median pool TVL in the year's usable bars, and break-even at 1x and 2x costs, by concentration factor:

| Pool | Year | Usable bars | Median TVL | 1x, factor 1 | 2x, factor 1 | 1x, factor 10 | 2x, factor 10 | 1x, factor 50 | 2x, factor 50 |
|---|---|---|---|---|---|---|---|---|---|
| WETH/USDC 0.05% | 2023 | 159 of 2190 | $28.5M | 28.2% | 31.3% | 27.3% | 29.5% | 27.2% | 29.4% |
| WETH/USDC 0.05% | 2024 | 344 of 2196 | $12.9M | 30.5% | 35.8% | 27.5% | 30.0% | 27.3% | 29.4% |
| WETH/USDC 0.05% | 2025 | 1748 of 2177 | $2.48M | 40.8% | 56.3% | 28.6% | 32.0% | 27.5% | 29.9% |
| WETH/USDC 0.05% | 2026 | 1951 of 1951 | $0.68M | 65.2% | 104.5% | 31.0% | 36.8% | 27.9% | 30.8% |
| WBTC/USDC 0.05% | 2023 | 159 of 2190 | $0.83M | 71.3% | 116.4% | 31.6% | 38.0% | 28.1% | 31.1% |
| WBTC/USDC 0.05% | 2024 | 344 of 2196 | $0.41M | 110.3% | 193.4% | 35.5% | 45.7% | 28.8% | 32.6% |
| WBTC/USDC 0.05% | 2025 | 1748 of 2177 | $0.12M | 232.6% | 435.1% | 47.7% | 69.9% | 31.3% | 37.4% |
| WBTC/USDC 0.05% | 2026 | 1950 of 1950 | $0.10M | 271.9% | 512.8% | 51.7% | 77.7% | 32.1% | 39.0% |

At 0x costs the figure is 25.0% in every row. The plan's own assumed 4h row (16 and 26 bps round trip, 2% stop) is 27.9% at 3R.

Largest swap a pool takes within a price-impact budget (median of the quarter's usable bars; the `--capacity-period quarter` default prints every quarter).
Selected quarters, factor 1 (multiply by the factor for the others):

| Pool | Quarter | Median TVL | Max swap at 3 bps | Max swap at 20 bps |
|---|---|---|---|---|
| WETH/USDC 0.05% | 2023-Q4 | $35.9M | $5,383 | $35,888 |
| WETH/USDC 0.05% | 2024-Q4 | $4.28M | $643 | $4,284 |
| WETH/USDC 0.05% | 2025-Q4 | $1.47M | $221 | $1,474 |
| WETH/USDC 0.05% | 2026-Q3 | $0.65M | $97.4 | $649 |
| WBTC/USDC 0.05% | 2023-Q4 | $0.88M | $131 | $875 |
| WBTC/USDC 0.05% | 2025-Q4 | $0.11M | $16.0 | $106 |
| WBTC/USDC 0.05% | 2026-Q3 | $0.11M | $15.9 | $106 |

## What this shows, and its limits

- **TVL history is short and patchy.** The TVL series starts on 2023-08-28 for each of these USDC.e pools (the survey found other start dates for other pools), though WETH price candles start in 2021. Before that date no trade can be
  priced, and the model refuses rather than backfilling: all of 2021 and 2022 are unusable. After that the series has gaps (one of 136 days), so only 159 of
  2190 bars in 2023 and 344 of 2196 in 2024 have a sample no older than 7 days. With a 30-day limit the usable bars are 385 and 1306
  (`--max-staleness-days 30`). The 2025 and 2026 break-even figures hardly change (WETH 2025 at 1x and factor 1: 40.8% becomes 40.0%); the 2023 and
  2024 figures do (WBTC 2023: 71.3% becomes 80.7%), because the extra bars come from other days.
- **Recent liquidity in these pools is thin, because liquidity moved to native-USDC pools.** The same WETH/USDC.e pool's median TVL falls from $28.5M (2023) to
  $0.68M (2026). That is what a move to native-USDC pools looks like, not the market thinning (`docs/data-coverage.md`, point 2 of the history section).
  These figures describe USDC.e pools that are no longer where trading happens. Correction (2026-12-03, task B03b): this paragraph first said that the pair listing has no Arbitrum
  Uniswap v3 WETH pool quoted in native USDC and that a native-USDC pool's TVL could not be read. That was wrong: the listing has the native-USDC WETH pools with USDC as the base token,
  so a base/quote symbol lookup missed them, and a lookup by token address reads their TVL ([dex-venue-survey.md](./dex-venue-survey.md)). There is still no WBTC pool against native USDC on Arbitrum.
  In 2026 the WETH/USDC.e pool's median TVL is $0.68M and the WBTC/USDC.e pool's is $0.10M. The reference $5,000 swap is 0.7% of the WETH pool's TVL and 4.8%
  of the WBTC pool's. At the baseline (factor 1) the break-even win rate is 65.2% at 1x costs and not reachable at 2x for WETH in 2026, and above 100% for WBTC in 2024 and later
  at 1x. The next step this paragraph named, finding and pricing native-USDC pools, was done in the venue survey; adding tick data is still open.
- **Out of scope:** MEV and sandwich cost, aggregator routing, and the delay between a 4h bar close and the swap are not modelled. Arbitrum gas is mostly L1 data cost, so $0.05 is the
  figure to vary first (`--gas-usd`).
- **The answer depends on a number the data does not hold.** The break-even rate in 2026 ranges from 65.2% to 27.9% for WETH, and from 271.9% to 32.1% for WBTC, across
  factors 1 to 50. Resolving it needs in-range liquidity (tick data from the pool, or measured swap fills), which this task does not have.
- Gas, the stop penalty, the reference equity, the stop distance, the 7-day staleness and the capacity budgets are assumptions. Nothing here is a claim that the strategy has an edge.
