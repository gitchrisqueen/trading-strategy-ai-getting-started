# Supply/demand DEX backtest plan

Reviewed at `master` = `3b83cb3` (merge of PR #40, 2026-01-05). Plan written 2026-12-02.

Related plan and rulebook from the sister trading-app repo:

- [Strategy alignment plan](https://github.com/gitchrisqueen/trading-app/blob/docs/strategy-alignment-plan/docs/plans/strategy-alignment-plan.md)
- [Strategy rules from the diagrams](https://github.com/gitchrisqueen/trading-app/blob/docs/strategy-alignment-plan/wiki/StrategyRulesFromDiagrams.md)

"Rulebook" below means those two files.

## 1. Status and summary

`strategies/supply_demand_v1` was never validated. It was not run on DEX markets. It was not run on any real data in a way that gives a usable result.

What the earlier results were:

- Positive results came from synthetic data only. See PR #13, #14 and #16, whose descriptions mention synthetic price series. PR #17 then added a real historical futures data loader.
- On 2026-01-01 the work moved to Binance USDT-M perpetual futures (PR #15, PR #18). The README now says the strategy is not intended for spot-only markets.
- Real-data runs filled almost no orders:
  - PR #24 reports 76 orders placed and 0 filled for BTC, and a run of 185 placed and 0 filled.
  - PR #29 quotes a pre-fix state of 32,077 orders placed and 10 filled (`orders_placed = 32077`, `filled = 10`). Its own result is 257 orders placed.
  - PR #32 reports 79 orders placed and 0 filled.
  - PR #40, the last PR, reports 0 orders placed.
- `WINDOW_PROVENANCE_AND_FUNNEL.md` reports 327 orders placed and 13 filled in total across the symbols in that run.
- The Trading Strategy framework path was never built. `create_strategy_universe`, `create_indicators` and `decide_trades` raise `NotImplementedError`.

So "it did not work on DEX" is not a market verdict. It is untested. No run produced a sample large enough to judge.

Two further points:

- On cost alone, the 15-minute version is very unlikely to work on a DEX (section 3).
- A long-only variant on 4-hour zones is the one worth a proper backtest (section 4).

Nothing in this plan is a claim that the strategy has an edge. The backtest exists to find out.

## 2. Known defects in the current backtester and strategy

Line numbers are at `3b83cb3`. `csv_backtest_adapter.py` changed afterwards (PR #59), so its line numbers after about line 730 have shifted; the function names still locate each defect. The first three invalidate any number the backtester gives. Fix or avoid them before trusting a result.

| # | Defect | Where |
|---|---|---|
| 1 | Curve and trend gating never runs in the backtester. The adapter passes lowercase strings (`"low"`, `"equilibrium"`, `"high"`, `"up"`). `should_allow_trade` compares uppercase strings (`"LOW"`, `"HIGH"`, `"EQ"`, `"UP"`). Nothing matches, so it falls through to `# Default: allow trade`. The funnel report shows `rejected_curve: 0` and `rejected_trend: 0`. | `strategy.py:1206-1274`; enum values at `types.py:19-30`; `enum_to_string` at `csv_backtest_adapter.py:106-117`; call at `csv_backtest_adapter.py:1653-1660`; funnel at `WINDOW_PROVENANCE_AND_FUNNEL.md:205-235` |
| 2 | Freshness uses future data. `precompute_zone_freshness` counts every candle that overlaps the zone from creation to the end of the dataset. The score then reads that count. It also counts candles, not visits. | `zone_freshness_precompute.py:76-92`; used at `csv_backtest_adapter.py:1092`; scored at `strategy.py:1307-1311` |
| 3 | Higher-timeframe bars are used before they close. The mapping picks the HTF or ITF candle whose open time is at or before the lower-timeframe time. The data timestamps are open times, so an unfinished 4h or 1h bar feeds curve, trend and HTF zones. | `csv_backtest_adapter.py:280-338`; timestamps parsed at `data_tools/binance_usdm_ohlcv.py:258-272` |
| 4 | The framework path is not implemented. | `strategy_core.py:224,249,283`; `strategy.py:367,392,426`; `decide_trades_adapter.py:192` |
| 5 | The minimum setup score is 6.0. The rulebook default is 8. | `strategy.py:69` |
| 6 | Leg-out strength scores a percentage return (10% = 2 points, 5% = 1 point). On 15-minute BTC and ETH candles this almost always scores 0. The rulebook default uses ATR. | `strategy.py:74-75,1324-1326` |
| 7 | Position size has no notional or leverage cap. A 0.4% stop gives 5x notional at 2% risk. Spot cannot do that. | `strategy_core.py:1372-1411` |
| 8 | `entry_mode: confirmation` is parsed but never read, so only limit entries run. | `strategy.py:100`; `csv_backtest_adapter.py:2521` |

## 3. Why 15-minute zones do not fit DEX costs

An AMM has no resting limit orders. Stops and targets are market swaps sent by the executor when its price feed crosses the level. The fill can be worse than the trigger. Each swap pays a pool fee, price impact and gas. A forced stop swap in a fast market is the worst case.

Break-even win rate for a fixed target of R, with the stop at -1R and costs in R units:

```
p_be = (1 + c_loss) / (R - c_win + 1 + c_loss)
c    = round-trip cost % / stop distance %
```

Assumptions. These are assumptions, not measurements. Task B3 measures them.

- DEX majors on a 0.05% pool: 5 bps pool fee plus 3 bps price impact and slippage per swap. A winner pays 16 bps round trip. A loser pays 26 bps, which adds 10 bps for a forced stop swap.
- The repo's own Binance-futures cost model: 15 bps per side, 30 bps round trip.
- 0.30% pool (most alts): winners pay about 70 bps and losers about 80 bps round trip.
- Typical stop distance for ETH and BTC: 0.4% on 15m zones, 2% on 4h zones, 4% on 1d zones. The repo has no zone-width data, so these widths are assumptions.

| Case | Stop | c_win | c_loss | Break-even WR at 3R | at 2R | Gross break-even at 3R |
|---|---|---|---|---|---|---|
| Repo as configured: 15m, Binance cost model | 0.4% | 0.75R | 0.75R | 43.8% | 58.3% | 25% |
| 15m on DEX majors | 0.4% | 0.40R | 0.65R | 38.8% | 50.8% | 25% |
| **4h on DEX majors** | 2.0% | 0.08R | 0.13R | **27.9%** | 37.0% | 25% |
| 1d on DEX majors | 4.0% | 0.04R | 0.065R | 26.5% | 35.2% | 25% |
| 4h, 0.30% pool | 2.0% | 0.35R | 0.40R | 34.6% | 45.9% | 25% |

At 15m, costs take 40% to 75% of each winner's R. The win rates in `TEST_RESULTS.md` (28.57% and 36.36% on two symbols; this plan has not confirmed their data source) would lose money. At 4h and above on 0.05% majors, costs fall below 10% of R, so the strategy's own edge decides the result.

Sizing also fits spot at 4h. A 1% risk on a 2% stop is 0.5x equity notional. At 15m, 2% risk on a 0.4% stop needs 5x.

Gas on Arbitrum is said to be under about $0.05 per swap by one review site. That is not verified. The B3 cost model takes gas as a parameter.

## 4. Variants

### V1: long-only demand zones

- Pairs: WETH/USDC and WBTC/USDC on Uniswap v3, 0.05% pools, Arbitrum.
- Timeframes: weekly for the curve, daily for the trend, 4h for zones. These are the Weekly-trader timeframes in the strategy doc. The decision cycle is 4h. Stops and targets are checked on a finer 15m bucket.
- Zones: built from Binance spot ETHUSDT and BTCUSDT candles for longer history, and cross-checked against DEX candles from 2022 on.
- Rules: demand zones only. Buy where the decision matrix says Buy. Use the rulebook scoring with the fixes in B2.
- Entry: a market swap on the next cycle after price reaches the zone. Two modes are compared:
  - Emulated limit. A 15m low reaches the proximal line while the close stays above distal. Buy on the next cycle.
  - Confirmation. Buy on a 4h close back above the proximal line after a touch.
- Stop: beyond the distal line, by max(0.1 x ATR, 0.2%).
- Target: the opposing zone if it is 3R or more from the fill. Otherwise a fixed 3R.
- Breakeven: move the stop to entry at 2R.
- Risk: 1% of equity per trade. Notional is capped at 1x equity. One position per pair.

Failure modes to measure:

- Too few trades.
- Long-only loses in bear markets unless the curve and trend gates keep it out.
- The market-swap entry fills above proximal, which cuts realized R.
- A price feed that lags can gap a stop through distal.
- The zone edge may be small or absent. The plan cites no published figure for it.

### V2: robustness check

Same as V1 on the Monthly-trader timeframes: monthly curve, weekly trend, daily zones. Costs are negligible. It makes very few trades. Use it to check V1's signal, not as a deployable strategy.

### V3: shorts, only if V1 passes

Add supply-zone shorts through the framework's `open_short` (Aave v3 through 1delta, leverage 1). This adds borrow APR, liquidation risk and extra swaps. With about 0.1R of borrow cost over a multi-day hold, the break-even win rate at 3R is about 30%. That is an assumption.

Not planned: anything on 15m or 1h zones, alt pairs on 0.30% pools, and perpetuals through GMX or Lighter.

## 5. Backtest design

- **Engine.** Use `run_backtest_inline` in the Trading Strategy framework. Do not use the custom CSV backtester for results. Reuse only its pure zone functions, after B2 fixes them.
- **Indicators.** `create_indicators` builds the zones, curve and trend. Higher-timeframe values use closed bars only. Shift each higher-timeframe series by one bar. A test truncates the future and checks that no decision changes.
- **Cost model.** Pool fee from pair data. Price impact from pool liquidity. Gas as a parameter. A stop-slippage penalty. Sweep costs at 0x, 1x and 2x. Report the break-even win rate for every run.
- **Baselines.**
  - Buy-and-hold for each pair, in USD and in the asset.
  - Random entry with the same trade count, stop and target in R, sizing and holding-time distribution. Use 1,000 seeds.
- **Validation.**
  - Anchored walk-forward: 12-month train, 3-month test.
  - A final holdout of the last 12 months, untouched until the go/no-go report.
  - A ledger of every parameter set tried, with its result. The count of sets tried goes in the report.
- **Data.** Trading Strategy API for DEX candles. Binance public klines for longer history.

## 6. Go/no-go for live

All of these are required. All are out-of-sample and net of costs. Results must hold at 1x costs and stay at or above 0R at 2x costs.

1. Expectancy above 0R, with the 95% bootstrap lower bound above 0.
2. Above the 95th percentile of the random-entry baseline.
3. Long-only beats buy-and-hold on a risk-adjusted basis. That means a higher Sharpe or Calmar ratio over the same window and pairs, or a materially lower drawdown with comparable return.
4. At least 100 out-of-sample trades. This is the minimum. If 4h zones on two pairs cannot reach it, add WETH and WBTC pools on Base and Ethereum, or other 0.05% pairs with at least $20M in liquidity. Do not lower the gate.
5. Max drawdown of 20% or less at 1% risk.
6. No single year carries the result.

If any item fails, the answer is no-go and the strategy does not go live.

## 7. Live readiness (owner's decision only)

This section applies only if section 6 passes and the owner decides to go on. No agent starts live trading.

- A new dedicated hot wallet. Never a personal wallet. Its balance is capped at the pilot size. The key is kept in a password manager and injected as an environment variable, never stored in the repo.
- Routing restricted to the named pools.
- A slippage limit on every swap.
- A daily loss limit and a maximum number of open positions.
- A kill switch that stops the executor and closes positions.
- An RPC endpoint for the chain.
- Pilot capital: an amount the owner chooses, in USDC, plus a little ETH for gas.
- Alerts on every trade and every failed transaction.
- Consider a vault (for example Lagoon or Safe) so the executor can trade but not withdraw.
- Run on a mainnet fork or at tiny size first.

## 8. What the owner must supply

- For backtests: a free Trading Strategy API key. Sign up at https://tradingstrategy.ai/trading-view/api. The sign-up page offers a free API key for a newsletter sign-up. The key is needed from B1, for any run that downloads data. The manual notebook workflow (`.github/workflows/notebooks.yml`) passes it as the `TRADING_STRATEGY_API_KEY` secret. The pull-request check (`unit-tests`) needs no key.
- For live: the items in section 7.

## 9. Tasks

One issue and one PR per task. A task starts when the tasks it depends on are merged.

| ID | Issue | Task | Depends on |
|---|---|---|---|
| B0 | #43 | Mark the earlier results as not valid. Notice at the top of the strategy README. No code change. | none |
| B1 | #44 | Reproducible environment. Replace the `../trade-executor` path dependency with a pinned version, or document the sibling checkout. Smoke notebook that loads the DEX and Binance data and prints date ranges and gap counts. | API key (#42) |
| B2 | #45 | Rulebook-correct pure functions in `strategy_core.py`, with a no-lookahead test. | none |
| B3 | #46 | DEX cost model with a 0x, 1x, 2x sweep and break-even win rate per run. | B1 |
| B4 | #47 | `create_indicators` for multi-timeframe zones with closed-bar alignment. | B1, B2 |
| B5 | #48 | `decide_trades` for V1, with a trade log. | B3, B4 |
| B6 | #49 | Baselines: buy-and-hold and random entry (1,000 seeds). | B5 |
| B7 | #50 | Walk-forward runner with a final holdout and a ledger of parameter sets. | B5 |
| B8 | #51 | Go/no-go report for V1, with V2 as a robustness check. | B6, B7 |
| B9 | #52 | Only if B8 passes: V3 shorts. | B8 |
| B10 | #53 | Only if B8 passes and the owner decides: live readiness. | B8 |

Further variants may be added from a separate research pass. Any new variant goes through the same B5 to B8 harness and the same go/no-go gate.

## 10. Amendment, 2026-12-03: which pools carry V1 (task B03b)

This section amends sections 4 and 6 and leaves the earlier text as it was. Evidence: the cost model ([PR #62](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/pull/62)) and the venue survey ([PR #65](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/pull/65)); the universe itself is in [dex-universe.md](../dex-universe.md). It was written before any V1 result existed, and no strategy result is reported in it.

- **V1 is tested on the native-USDC WETH/USDC 0.05% pool on Arbitrum** (pool contract `0xC6962004f452bE9203591991D15f6b388e09E8D0`). Signals come from Binance spot ETHUSDT, as section 4 says. The pools the plan first named were the bridged-USDC (USDC.e) pools, whose median TVL fell to $0.68M in 2026 (WETH) and $0.10M (WBTC); the data set also holds the native-USDC pool, which an earlier lookup by symbol missed.
- **WBTC is dropped from the DEX track.** No Uniswap v3 pool for BTC in the data set meets the plan's own liquidity floor and history criteria: not among the pools of 0.05% or less with a dollar stablecoin on one side (dex-universe.md), and not in any fee tier the venue survey covered. This holds under both TVL queries, on Arbitrum, Base and Ethereum mainnet, but it rests on the data set's TVL series: the mainnet series is unresolved (`v1` ends 2024-12-08, `v2` is sparse), so mainnet pools fail on history or sparse samples, not on measured depth. A corrected mainnet series would reopen the question of WBTC and of mainnet WETH, by a new dated amendment.
- **Any further pair for the 100-trade gate (section 6, item 4) comes only from the universe file this task commits**, `strategies/supply_demand_v1/dex_universe.json`, which was fixed from liquidity alone. That file holds one pool, the one above, so there is no pair to add. The pools section 6 names as sources do not qualify: Base WETH/USDC 0.05% has a worst-year median TVL of $86k, and Ethereum mainnet WETH/USDC 0.05% fails the history criterion because the data set's mainnet TVL series is too short under one query and too sparse under the other (see dex-universe.md). A pair is added later only by a new dated amendment that applies the same criteria and is written before any result for that pair exists.
- **The 100-trade gate is unchanged.** If WETH alone does not reach 100 out-of-sample trades, the answer is that the gate was not reached, not a lower gate.
