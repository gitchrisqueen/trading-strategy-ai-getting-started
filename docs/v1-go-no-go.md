# Variant V1 go/no-go: the out-of-sample walk-forward (task B08)

**Verdict: no-go. V1 does not go live.** On the pre-registered judged series (selected, pooled over six test folds,
WETH/USDC on Arbitrum), V1 fails four of the six items of [plan](./plans/supply-demand-dex-backtest-plan.md) section 6:
1, 2, 4 and 6. It passes 3 and 5. The plan requires all six.

**Why.** There were 24 priced out-of-sample trades, against a minimum of 100. Mean net R at 1x costs was 0.340, and its
95% bootstrap interval, -0.558 to 1.380, includes zero. That mean sits at the 90.3rd percentile of random entry, below
the 95th. With 2025 left out, the result has a 95% lower bound of -0.733 R. With 2024 left out, the mean is 0.032 R.
These figures do not show an edge that can be told apart from random entry. The sample is too small to confirm an edge
or to rule one out: no-go means the gate was not met, not that V1 is proven to lose.

**What would make the DEX track worth reopening.** Both of these are needed:

1. A source of at least 100 out-of-sample trades. The pair must come from a new, dated amendment that applies the plan's
   liquidity floor ($20M) and history criteria before any result for that pair exists (plan section 10). At this run's
   rate, WETH alone would need 540 x 100 / 24 = 2,250 days of test folds (about 6.2 years). The amendment names one
   candidate: a corrected Ethereum-mainnet TVL series, which could qualify mainnet WETH or WBTC pools.
2. On that larger sample, items 1, 2 and 6 must pass: the bootstrap lower bound above 0, above the random-entry 95th
   percentile, and no single year carrying the result.

The gate was not lowered. The final holdout (2025-12-03 onward) was **not run and not read**: running it is the
repository owner's decision, and no agent may make it. Variant V2 (the robustness check, plan section 4) was **not run**.
This was decided before any fold was read.

All figures below come from run `v1-walk-forward-20261203T220142Z`. Its summary is
[`walk-forward-summary.json`](./results/walk-forward/v1-walk-forward-20261203T220142Z/walk-forward-summary.json)
(sha256 `d790c0f336b4b317ed5b3d37706ae18fdd4e0b1e412f3062a008c414ac8dcdf8`, recorded in ledger line 52). Key paths
such as `series.selected.pooled.stats` refer to that file. The design, the selection rule and how each number is
computed are in [v1-walk-forward.md](./v1-walk-forward.md). This report changes none of them.

## The gate (plan section 6), on the selected series pooled

The rules are those fixed in `strategies/supply_demand_v1/walk_forward_prereg.json` (sha256 `995d9489...`). The owner
accepted the readings of items 3 and 6, and the judged series, before the run
([issue #50 comment](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/issues/50#issuecomment-7391980101)).
Source: the summary's `gate` list.

| Item | Rule | Number | Result |
|---|---|---|---|
| 1. Expectancy | mean net R at 1x > 0, its bootstrap low > 0, mean net R at 2x >= 0 | 1x mean 0.340, low -0.558; 2x mean 0.250 | **fail** |
| 2. Random entry | mean net R at 1x above the random runs' 95th percentile | 90.3rd percentile (95th = 0.512 R) | **fail** |
| 3. Buy-and-hold, risk-adjusted | at 1x in USD: Sharpe above, or Calmar above, or half the drawdown with half the return | Sharpe 0.650 vs 0.157; Calmar 0.569 vs -0.196 | pass |
| 4. Trade count | priced closed out-of-sample trades >= 100 | 24 | **fail** |
| 5. Drawdown | pooled max drawdown at 1% risk, 1x costs, <= 20% | 9.2% | pass |
| 6. No single year | with each year left out: >= 1 trade, mean net R at 1x > 0, bootstrap low > 0 | 2024 out: 15 trades, 0.032, low -0.910; 2025 out: 9 trades, 0.851, low -0.733 | **fail** |

Every item was computed; none is `not_computed`. The plan's separate liquidity floor ($20M) bears only on which pairs
may be added for item 4. The one pool that meets it is the pool tested here (plan section 10).

**Item 3 passed in a falling market, so read it with care.** Buy-and-hold lost 18.3% in USD over the span, with a 65.2%
drawdown. V1 holds a position at only 1,127 of 3,240 decision times (34.8%;
`series.selected.pooled.funnel.total.position_open`). Low exposure in a falling market beats holding on Sharpe and
Calmar without any entry skill. Item 2 is a separate test, and its random runs are not matched on exposure (see Limits).

The 34.8% counts every decision time with a position open, including the 2 trades still open at a fold's end. The
summary's `series.selected.pooled.baselines.detail.strategy.exposure`, 28.2%, is the share of the span held by the 24
priced closed trades only.

## Trade count against the gate

| | Count | Source |
|---|---|---|
| Entries in the selected series | 26 | `series.selected.pooled.funnel.total.entered` |
| Still open at a fold's end (left out of every net figure) | 2 (folds 1 and 6) | `...pooled.stats.open_at_end` |
| Unpriced | 0 | `...pooled.stats.unpriced` |
| Priced closed trades: the gate's count | 24 = 26 - 2 - 0 | `...pooled.stats.priced` |
| Gate minimum | 100 | plan section 6, item 4 |

The rate was 1.35 trades a month over 540 days, against 1.83 to 1.92 in sample. The pre-run estimate of 32 to 34
([v1-walk-forward.md](./v1-walk-forward.md), Limits) was too high. Fold 6 had no closed trade.

## Selection per fold

The rule, fixed before the run: use the mode with the higher training mean net R at 1x. If either mode has fewer than 10
priced training trades, use `limit`. **`limit` won every fold**, so the selected series is the `limit` series trade
for trade. Source: `selection`.

| Fold | Training window | Limit: trades, mean net R 1x | Confirmation: trades, mean net R 1x | Selected |
|---|---|---|---|---|
| 1 | 2023-06-11 to 2024-06-10 | 23, 0.632 | 22, 0.615 | limit |
| 2 | 2023-06-11 to 2024-09-10 | 25, 0.525 | 25, 0.398 | limit |
| 3 | 2023-06-11 to 2024-12-10 | 27, 0.862 | 27, 0.709 | limit |
| 4 | 2023-06-11 to 2025-03-10 | 33, 0.595 | 33, 0.493 | limit |
| 5 | 2023-06-11 to 2025-06-10 | 41, 0.447 | 41, 0.366 | limit |
| 6 | 2023-06-11 to 2025-09-10 | 43, 0.529 | 43, 0.452 | limit |

Training means were 0.45 to 0.86 R. The test-fold mean was 0.340 R. Every training window contains the development data
(see Limits).

## Metrics by fold (selected series = limit)

Test windows are UTC calendar days with both ends inclusive. "Trades" means priced closed trades. The 95% interval is
the bootstrap interval of mean net R at 1x. Returns and drawdowns are in USD at 1% risk and 1x costs. Buy-and-hold is
the USD account over the same fold. Source: `series.selected.folds[]`.

| Fold | Test window | Trades (+ open) | Win rate | Mean net R 0x / 1x / 2x | 95% interval, 1x | Random-entry pct, 1x | Return | Max DD | Buy-and-hold |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 2024-06-11 to 2024-09-10 | 2 (+1) | 0% | -0.661 / -0.708 / -0.755 | -1.305 to -0.111 | 74.2 | -1.4% | 2.9% | -35.0% |
| 2 | 2024-09-11 to 2024-12-10 | 6 | 33.3% | 1.669 / 1.543 / 1.418 | -0.775 to 4.243 | 94.8 | 9.5% | 6.1% | 51.8% |
| 3 | 2024-12-11 to 2025-03-10 | 6 | 0% | -0.431 / -0.475 / -0.520 | -0.794 to -0.158 | 84.1 | -2.8% | 5.3% | -48.8% |
| 4 | 2025-03-11 to 2025-06-10 | 8 | 25.0% | -0.040 / -0.156 / -0.271 | -1.304 to 1.300 | 39.0 | -1.4% | 4.4% | 50.8% |
| 5 | 2025-06-11 to 2025-09-10 | 2 | 50.0% | 2.254 / 2.201 / 2.149 | -1.443 to 5.846 | 45.9 | 4.3% | 1.7% | 54.2% |
| 6 (short, 83 days) | 2025-09-11 to 2025-12-02 | 0 (+1) | n/a | n/a | empty | not run (`no_trades`) | n/a | n/a | -31.1% |
| **Pooled** | 2024-06-11 to 2025-12-02 | **24 (+2)** | 20.8% | 0.429 / 0.340 / 0.250 | -0.558 to 1.380 | 90.3 | 7.9% | 9.2% | -18.3% |

Trades across folds: 2 + 6 + 6 + 8 + 2 + 0 = 24. Open: 1 + 1 = 2. Pooled exits: 11 stops, 8 breakeven stops and 5
targets (24). Five targets out of 24 trades gives the 20.8% win rate. With both open trades marked at their fold-end
price, the mean net R at 1x is 0.417 over 26 trades. This is descriptive only
(`...pooled.stats.open_at_end_sensitivity`).

The confirmation series, held fixed, is descriptive (source `series.confirmation`). Its folds 3, 4 and 6 have the same
trades as limit.

| Fold | 1 | 2 | 3 | 4 | 5 | 6 | Pooled |
|---|---|---|---|---|---|---|---|
| Trades (+ open) | 3 (+1) | 6 | 6 | 8 | 2 | 0 (+1) | 25 (+2) |
| Mean net R, 1x | -1.194 | 1.132 | -0.475 | -0.156 | 2.225 | n/a | 0.142 (interval -0.658 to 1.062) |
| Random-entry percentile, 1x | 18.2 | 90.1 | 84.1 | 39.0 | 45.0 | not run | 83.0 |

## Metrics by year (calendar year of entry)

Source: `series.<name>.years`. A year's days are the test-fold days that fall in it: 204 + 336 = 540.

| Series | Year | Trades (+ open) | Win rate | Mean net R 0x / 1x / 2x | 95% interval, 1x |
|---|---|---|---|---|---|
| Selected | 2024 | 9 (+1) | 22.2% | 0.953 / 0.851 / 0.750 | -0.733 to 2.840 |
| Selected | 2025 | 15 (+1) | 20.0% | 0.115 / 0.032 / -0.050 | -0.910 to 1.204 |
| Confirmation | 2024 | 10 (+1) | 20.0% | 0.401 / 0.303 / 0.204 | -0.973 to 1.950 |
| Confirmation | 2025 | 15 (+1) | 20.0% | 0.117 / 0.036 / -0.046 | -0.905 to 1.205 |

Check: (9 x 0.851 + 15 x 0.032) / 24 = 0.340, the pooled mean. 2025 has 15 of the 24 trades and a mean near zero, and
2025 at 2x is below zero. Fold 2 (late 2024) alone adds 6 x 1.543 = 9.26 R, more than the pooled total of
24 x 0.340 = 8.15 R; the other folds together lose R.

## Costs at 0x, 1x and 2x

The selected series, pooled. Sources: `...pooled.stats.mean_net_r`, `...pooled.bootstrap`,
`...pooled.baselines.strategy.usd`, `...pooled.baselines.buy_and_hold.usd` and
`...pooled.baselines.random_entry_percentile`.

| Costs | Mean net R | 95% interval | Random-entry pct | Return | Max DD | Sharpe | Calmar | Buy-and-hold: return, max DD, Sharpe |
|---|---|---|---|---|---|---|---|---|
| 0x | 0.429 | -0.459 to 1.464 | 90.4 | 10.1% | 8.4% | 0.819 | 0.801 | -18.2%, 65.2%, 0.159 |
| 1x | 0.340 | -0.558 to 1.380 | 90.3 | 7.9% | 9.2% | 0.650 | 0.569 | -18.3%, 65.2%, 0.157 |
| 2x | 0.250 | -0.655 to 1.300 | 90.3 | 5.7% | 10.3% | 0.484 | 0.374 | -18.5%, 65.2%, 0.156 |

Costs take about 0.09 R a trade at 1x (0.429 - 0.340 = 0.089). The lower bound is below zero even at 0x costs, so the
failure of item 1 is not a cost problem.

## Baselines

Source: `series.selected.pooled.baselines`. The designs follow the sister repo's
[baselines](https://github.com/gitchrisqueen/trading-app/blob/master/docs/backtest-baselines.md) and
[metrics](https://github.com/gitchrisqueen/trading-app/blob/master/docs/backtest-metrics.md), adapted to a spot DEX in
[v1-baselines.md](./v1-baselines.md).

- **Random entry** (1,000 seeds, base seed 49, the same trade count, stop distances and target R): V1's mean net R at
  1x is at the **90.3rd percentile**, with p-value 0.098. The random runs' 95th percentile is 0.512 R. At 24 trades the
  random means span -0.77 to 0.51 R (5th to 95th percentile; `warnings`).
- **Buy-and-hold**: in at 2024-06-11 00:00 at 3,666.13 and out at the close of the last 15m candle before 2025-12-03
  00:00, at 2,998.60. In USD at 1x: -18.3%, max drawdown 65.2%, Sharpe 0.157, Calmar -0.196. Counted in the asset: -0.15%
  at 1x, which is the two swap costs.
- **Replay check**: the exit simulator reproduced 24 of 24 trades (`replay`).

## `entries_moved`

Selected (limit) series: **0** (`series.selected.pooled.baselines.strategy.entries_moved`). Confirmation series: **1**,
in fold 5. The entry at decision time 2025-06-18 08:00 had no 15m candle and was placed at 09:15, the first 15m candle
in that 4h candle (`series.confirmation.pooled.baselines.strategy.entries_moved`). This is the trade that stopped run 1
(below). It does not touch the judged series.

## Decision funnel

The selected series, pooled, over 3,240 decision times: 6 a day for 540 days. Source: `...pooled.funnel.total`.
Reasons are defined in [v1-trades.md](./v1-trades.md).

| Reason | Decisions |
|---|---|
| `position_open`: a position is open; V1 only manages its stop | 1,127 |
| `curve_high`: table Wait, High in the weekly curve | 711 |
| `curve_unknown`: table Wait, no fresh weekly supply above or demand below | 666 |
| `no_trigger`: no demand zone's entry trigger fired | 357 |
| `equilibrium_downtrend`: table Wait, Equilibrium with a downtrend | 219 |
| `score_below_minimum` | 118 |
| `zone_already_traded` | 16 |
| `entered` | 26 |
| **Total** | 1,127 + 711 + 666 + 357 + 219 + 118 + 16 + 26 = 3,240 |

## Parameter sets tried

2 in this run, and 2 across every ledger file of the family (`parameter_sets_tried`). The hashes are `8b001e85...` for
limit and `e45e37c2...` for confirmation, the same as B05's. This count covers this design only, not the choices made
while V1 was built. The ledger follows the sister repo's
[trial ledger](https://github.com/gitchrisqueen/trading-app/blob/master/docs/eval-trials.md).

## Limits

- **Small sample.** 24 trades: the interval of the mean is about 1.9 R wide. One year has 9 trades. Per-fold intervals
  rest on 2 to 8 trades. Fold 6 has none.
- **The bootstrap treats trades as independent.** Trades in one fold share one market path and may be correlated, so
  the intervals may be too narrow. This cannot rescue item 1: its lower bound is already below zero.
- **Proxy pool.** Fills, stops and targets use the USDC.e WETH/USDC 0.05% pool's prices. Costs come from the native-USDC
  pool. The price difference between the two pools was not measured ([v1-trades.md](./v1-trades.md)).
- **Training overlaps the development data.** Every fold's training includes 2023-06-11 to 2024-06-10, the window where
  V1 was built and studied (B05, B05a). That overlap favours the training means: 0.45 to 0.86 R in training against
  0.340 R in the test folds.
- **Random entry is not matched on exposure or holding time.** It copies the trade count, the stop distances and the
  target R, not the time in the market ([v1-baselines.md](./v1-baselines.md)). Here the random runs held a position for
  20.2% of the span on average, against the strategy's 28.2% (`...pooled.baselines.detail.random_entry.exposure`).
- **Candle gaps where nothing was swapped.** The pool's 15m series skips quarter hours with no swap. One confirmation
  entry was moved for this reason (above). Drawdown and Sharpe use 4h marks, not intrabar lows, so both understate the
  drawdown, for the strategy and for buy-and-hold alike.
- **One pair, one market path.** WETH/USDC on Arbitrum only, over 18 months in which ETH fell from 3,666 to 2,999 with a
  65% drawdown.
- **Fold boundaries.** Each fold starts flat. A trade open at a fold's end is left out (2 trades; the sensitivity is
  above).

## The two runs

Both runs used the same configuration (sha256 `995d9489...`), the same command and the same data caches. Both wrote to
the ledger [`strategies/supply_demand_v1/trials/b08-go-no-go.jsonl`](../strategies/supply_demand_v1/trials/b08-go-no-go.jsonl).

| | Run 1 | Run 2 |
|---|---|---|
| Run id | `v1-walk-forward-20261203T210455Z` | `v1-walk-forward-20261203T220142Z` |
| Code commit | `bf2988d` | `d9ad869` (master `fb862d5` merged in) |
| Ledger lines | 1 (`started`), 2 to 25 (24 backtests), 26 (`failed`) | 27 (`started`, rerun reason), 28 to 51 (24 backtests), 52 (`finished`) |
| Started to last line | 21:04:55Z to 21:38:18Z (33 min 23 s) | 22:01:42Z to 22:33:09Z (31 min 27 s) |
| Backtest wall time | 51.4 to 114.1 s each, 1,901.1 s in all | 57.1 to 98.1 s each, 1,760.3 s in all |
| Results folder | [`v1-walk-forward-20261203T210455Z/`](./results/walk-forward/v1-walk-forward-20261203T210455Z/) (48 files, no summary) | [`v1-walk-forward-20261203T220142Z/`](./results/walk-forward/v1-walk-forward-20261203T220142Z/) (48 files and the summary) |

**Run 1 failed in the statistics step**, after all 24 backtests had finished:
`KeyError: '2025-06-18T08:00:00 is not in the price series'`. The baseline replay looked up each entry on the 15m price
series. One confirmation-mode entry was at a 4h decision time with no 15m candle, because no swap happened in that
quarter hour. The framework had priced it from the 4h candle's open, which is the first swap in that 4h candle. No summary
was written, and nothing was retried before the fix
([issue #51 note](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/issues/51#issuecomment-7393123195)).
The fix went through its own reviewed pull request,
[#73](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/pull/73) (`fb862d5`). The replay now places
such an entry on the first 15m candle inside its 4h candle and counts it in `entries_moved`. The fix was chosen to
match the framework's fill, not for its effect on any figure.

**Run 2 is the one reported.** Its rerun reason, recorded in ledger line 27:

> Run 20261203T210455Z stopped in the statistics step: KeyError, entry at 2025-06-18 08:00 had no 15m candle. Fixed in
> PR #73 (fb862d5): replay places such an entry on the first 15m candle of its 4h candle and counts it in entries_moved.

Line 27 also lists run 1 under `previous_runs`. The 48 per-backtest files (24 trade logs and 24 summaries) of the two
runs are **byte-identical**: they have the same sha256 file by file. The fix changed only the statistics step, and run
2 adds the summary. There was exactly one rerun.

## Not run

- **The final holdout** (2025-12-03 onward). Every window ends at or before 2025-12-03 00:00, and the holdout lock
  refuses any loaded data at or after it. The last 15m candle any figure uses opens at 2025-12-02 23:45. Issue #51's line "the holdout is run once" is superseded: no agent reads
  the holdout, and running it needs the repository owner's decision.
- **Variant V2.** It was not run. This was decided before any fold was read, so the report has no robustness check from
  V2.

## Reproduce

On the code at the commit that adds this report, with the framework environment ([environment.md](./environment.md)),
and with an API key supplied by a secrets manager's run command (never typed into the shell, where history keeps it).
Both B08 runs took about 32 minutes. Set the optional `TS_CACHE_PATH` to a folder for the data client's downloads.

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.run_walk_forward \
  --config strategies/supply_demand_v1/walk_forward_prereg.json --out-dir <a folder outside the repo> \
  --purpose "<why>" --rerun-reason "<why another run>"
```

Keep `--out-dir` (candle files and the indicator cache) outside the checkout. The runner refuses to start on uncommitted
changes anywhere except `strategies/supply_demand_v1/trials/` and `docs/results/` (`v1_backtest.git_state`). The trade
logs and the summary go to `docs/results/walk-forward/<run id>/` unless `--log-dir` says otherwise.

The ledger already holds two runs of this configuration, so the runner refuses a new run unless `--rerun-reason` is
given. The ledger file defaults to the branch name (`--writer` sets it). Every file in
`strategies/supply_demand_v1/trials/` counts toward the trials tried, so commit the new ledger file there whatever its
name. Compare the new trade logs' sha256 with ledger lines 28 to 51 before comparing figures. The data caches are not
committed, and the data provider may revise its history, so a mismatch can come from changed data as well as changed
code. A run of this design is an extra trial, and it counts as one.
