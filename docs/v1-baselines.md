# Variant V1 baselines: buy-and-hold and random entry (task B06)

The [go/no-go gate](./plans/supply-demand-dex-backtest-plan.md) (section 6) asks two things of V1 that its own trade log cannot
answer: does it beat the 95th percentile of a random-entry baseline, and does it beat buy-and-hold on a risk-adjusted basis. A
strategy that is long ETH in a rising market makes money for reasons that have nothing to do with supply and demand zones. This
task builds both baselines so that B07 (walk-forward) and B08 (the report) can call them on each test fold. The design follows the
sister repo's [baselines](https://github.com/gitchrisqueen/trading-app/blob/master/docs/backtest-baselines.md) and
[metrics](https://github.com/gitchrisqueen/trading-app/blob/master/docs/backtest-metrics.md) documents, adapted to a spot DEX
and to the exits the first V1 run showed ([v1-trades.md](./v1-trades.md)).

Nothing here is evidence that V1 has an edge. The one run reported below is on the first walk-forward training window, in sample,
with default parameters.

| File | What it holds | Needs the framework |
|---|---|---|
| `strategies/supply_demand_v1/baselines.py` | Exit simulator, replay check, account (sizing and costs), metrics, buy-and-hold, random entry, `compare` | No (numpy and pandas) |
| `strategies/supply_demand_v1/run_baselines.py` | `fetch` (window candles and TVL) and `run` (the comparison, one JSON file and one ledger line per entry mode) | `fetch` only |
| `tests/test_baselines.py`, `tests/test_run_baselines.py` | Unit tests on synthetic price paths with known answers; run by the `unit-tests` check | No |
| `docs/results/b06/*-baselines.json` | Output of every run, named after its ledger line | No |
| `strategies/supply_demand_v1/trials/b06-baselines.jsonl` | The trial ledger lines of the runs | No |

## The exit simulator: the same exits as the framework run

The first V1 run exits through the framework, which reads the **open** of each 15m candle, not its low or high
([v1-trades.md](./v1-trades.md), "How a decision runs in the framework"). `simulate_long_exit` reproduces that on arrays:

| Rule | Simulator |
|---|---|
| First check | The open of the 15m candle after the entry candle |
| Stop | The first open at or below the stop exits at that open, so a fall that gaps fills past the stop |
| Target | The first open at or above the target exits at that open |
| Wicks | A low through the stop, or a high through the target, that opens back inside does nothing |
| Breakeven | At each 4h decision time `v1_rules.breakeven_stop` is called (not copied) with the highest 15m high closed by then and the price at that time. A move to the entry price takes effect from the next check |
| Gaps in the series | The first candle after a gap decides; the price at a decision time inside a gap is the last open before it |
| Not supported | The technical trail (`trail_mode` other than `off` is refused). It is off by default and absent from the logs replayed |

A trade with no exit before the series ends has no result (`None`). The tests pin each rule on synthetic paths (a falling path must hit
its stop; a gap fills below it; wicks do nothing; breakeven moves only when the 2R high has closed and price is above entry), and
compare the simulator with an independent candle-by-candle reference on 600 random trades over 150 random walks, with gaps.

### Replay: the strategy's own entries through the simulator

`replay_exits` feeds each logged entry (time, entry price, initial stop, target) from a trade log through the simulator and compares the
exit. A trade **reproduces** when the exit reason and the exit time are equal and the gross R differs by at most 1e-6 R. Every row is
reported; one that does not reproduce is listed with the reason and is never dropped. The simulator starts from the logged entry
price. The framework's price at a decision time can differ from the 15m open at that time by a basis point; the report lists those
entries (`entry_price_differs_from_series_open`).

Result on the B05 trade logs, in the demonstration below: **23 of 23 limit-mode trades and 22 of 22 confirmation-mode trades
reproduce**, with a largest gross R difference of 0 (exit reason, exit time and gross R all equal). One entry in each log (position 2) has
a logged price 0.01% below the 15m open; its exit still reproduces. The replay runs inside every `compare` call, so B07 gets it for
each fold. The unit test of the replay uses synthetic logs and checks that a tampered row is reported, not dropped.

## Account: sizing, costs and compounding

`run_account` trades one after another from the starting equity ($10,000), the way V1 does: notional = equity x 1% / stop distance,
capped at 1x equity (`v1_rules.position_notional`); every cost through the B03 model (`v1_rules.round_trip_costs`: pool fee on both
swaps, price impact from the cost pool's TVL at each swap, gas on both, the stop penalty on a forced exit) at multiplier 0, 1 or 2:

```
net_R(m) = gross_R - m x (round-trip cost fraction) / stop distance        profit = notional x (exit / entry - 1 - m x cost fraction)
```

The strategy's own trades go through the same function (with the exits the log recorded), so the strategy and the random runs are
accounted identically. Its mean net R at 1x differs from the log's by under 0.002 R, because the log sized from the framework's equity
(fees only). The log's figure is printed beside it (`logged_mean_net_r_1x`). Open trades and trades the cost model could not price are
left out and counted, as the run summary leaves them out.

## Buy-and-hold

Buy at the first 4h decision time that has TVL data (the window start, when the cost pool has a sample), hold, sell at the last close
of the window. Both swaps go through the cost model at the multiplier, sized at the whole equity. Marked at every 4h decision time,
the same marks the strategy's account uses, so the comparison is like for like.

| Reading | Definition |
|---|---|
| `usd` | Equity becomes `equity x (1 - c_in) / price` units; worth `units x price` at each mark; `units x last close x (1 - c_out)` after the sale |
| `asset` | The same account counted in units of the asset (value / price). Holding the asset leaves its quantity unchanged, so the only change is the two swap costs; Sharpe and Calmar are left undefined |

For the strategy, the `asset` rows are its account divided by the price at each mark: they show what V1 did against simply holding the
asset.

| Metric | Computation |
|---|---|
| Total return | last mark / first mark - 1 |
| Max drawdown | the largest fall from a running peak as a fraction of the peak; the first mark is a peak |
| Sharpe | mean / sample standard deviation (ddof 1) of the returns between 4h marks, times `sqrt(2190)` (6 marks a day, 365 days); risk-free rate 0. The sister repo uses daily returns; here the marks are the strategy's own 4h cycle |
| Annualised return | `(last / first) ** (365 / days) - 1`, compounded; `days` is the window length (365 for the demonstration, so it equals the total return) |
| Calmar | annualised return / max drawdown; undefined without a drawdown |
| Strategy account | marked to market at each 4h decision time with the open position valued at the open, costs taken at the exit |

## Random entry

For each of 1,000 seeds (the seed of run `i` is the pair `(49, i)`; the base seed 49 is fixed in `baselines.BASE_SEED`) one random
version of the strategy's run is built:

| From the strategy | How |
|---|---|
| Trade count | Each run has the same number of trades as the strategy (priced closed trades) |
| Stop distance and target in R | Each random trade takes the pair from a strategy trade drawn with replacement: stop distance as a share of the entry price, target as a multiple of the stop distance |
| Breakeven | The same rule: the stop moves to the entry price at 2R, at the next decision time |
| Sizing and costs | The account above: 1% risk, notional capped at 1x equity, the same cost model at 0x, 1x and 2x |

| Random | How |
|---|---|
| Entry time | A uniformly drawn 4h decision time of the window, filled at the open of that 15m candle (the strategy also buys at the market at a decision time) |
| One position per pair | A draw is redrawn when the entry lies inside a trade already placed or the new trade would run into one. A new entry may follow the exit tick, as in the strategy |
| Unresolved trades | A trade with no exit before the window ends is redrawn and counted, as the strategy's open trades are left out of its figures |
| Unpriced trades | A draw with no TVL sample at the entry or the exit is redrawn and counted |
| Too crowded | After 1,000 failed draws for one trade the run stops with `WindowTooCrowded`; the count is never thinned silently |

Exits use the exit simulator on the same 15m series, so stops are checked at 15m opens and fill past the stop, with the same
breakeven move.

### What the output holds, per entry mode

For 0x, 1x and 2x costs, the distribution over the seeds of the **mean net R** and of the **total return** (mean, median, 5th, 50th and 95th
percentile), the strategy's value, its **percentile** in the distribution (the share of seeds it beats, a tie counting half) and the
one-sided Monte Carlo p-value `(1 + seeds at least as good) / (seeds + 1)`. `passes_p95` is true when the strategy's mean net R at 1x is
above the 95th percentile of the random runs (the plan's gate item 2). It also holds the replay, the strategy and buy-and-hold
metrics, and diagnostics: exit mix, exposure (the share of the window in a position), cost in R per trade, the draws that were
redrawn, and the holding times below.

### Holding times

The random runs must hold for about as long as the strategy does, or they are not comparable. `holding_time` reports both: median, mean,
the two-sample Kolmogorov-Smirnov distance between the strategy's holding times and all random ones, and the 5% critical value for
the strategy's sample size (`1.36 / sqrt(n)`). It also reports the holding times of **lone** random trades, drawn without the
one-position rule, because the redraw favours short trades: a long trade is more likely to run into another. In the demonstration (below)
the random runs hold for a shorter time than the strategy, and the lone trades show how much of that gap is the redraw.

## Limits

- **One in-sample window, default parameters, one pair.** This proves nothing about an edge. B07 supplies the test folds.
- **Few trades.** With 22 or 23 trades the random-entry mean net R spans about -0.86 to 1.31 R (5th to 95th percentile, limit mode,
  1x costs). The gate needs at least 100 out-of-sample trades; the strategy is far below that.
- **The baseline tests the whole entry rule against random timing.** The Buy gate (weekly curve and daily trend), the zone, the score
  and the trigger are all part of "entry". It does not test each part. Random entries are not placed in the up-moves, but the window's
  direction helps random longs as it helps the strategy.
- **The stop distances and target R are the strategy's own, resampled.** The baseline tests entry timing and price, not the distances.
  A zone's width tracks the volatility when it formed; a random time at another volatility gets a stop that does not fit it.
- **Redraws.** A random trade still open at the end of the window is redrawn, so near the end only quick trades are drawn. The one-position
  redraw shortens holding times. Both are counted in the output (`draws`) and the second is measured (`random_single_trade_*`).
- **Exposure and holding times are reported, not matched.** The strategy holds longer than the random runs do (see the results).
- **Breakeven only.** The technical trail is refused, not approximated.
- **Cost model.** One pool's TVL with a constant-product impact approximation ([dex-cost-model.md](./dex-cost-model.md)). At the window
  start the cost pool was thin: the TVL sample for 2023-06-10 was about $0.3M and 2023-06-11 about $3.6M, so a $10,000 swap at the first
  decision time costs 6.6% to enter at 1x. Buy-and-hold pays that; the 0x rows show it without. Random trades entered on the first day
  pay it too (about 0.3% of draws).
- **The execution prices are the USDC.e proxy pool's** ([v1-trades.md](./v1-trades.md)), the same series the strategy used for fills.
- **No holdout.** By default nothing after 2024-06-10 is requested or read (`--end` may move the window, never into the final 12 months): `fetch` asks the API for the window and cuts the result to it, `run` refuses
  a candle file with a candle outside it, and both refuse an end date inside the final 12 months.
- **Two modes, one hypothesis.** The limit and confirmation runs share most of their trades, so their percentiles are not independent looks.
  Count them as one when tallying the gate across trials.
- **Drawdown and Sharpe.** Both use the 4h marks (opens), not intrabar lows, so drawdowns are understated for the strategy and for
  buy-and-hold alike; the strategy is flat about 69% of the time, which lowers its volatility and so raises its Sharpe relative to a
  position held all the time. There is no confidence interval on the strategy's own mean net R: only its percentile and p-value are given.
  The Kolmogorov-Smirnov critical value assumes independent samples, and random holds within a run are not, so read it as a rough guide.
- **Reruns.** The ledger records the code commit and the sha256 of every input and output, not the numpy or pandas version; the seeded
  random stream is only guaranteed within one numpy version. The two data files are not committed, so a rerun needs a fresh `fetch`
  and a key; compare the new files' sha256 with the ledger line before comparing numbers. `compare` raises `ValueError` for a trade
  log with no priced closed trade and `WindowTooCrowded` when a window cannot hold the trades: a caller (B07, per fold) must handle both.
- **Time.** Measured once by hand on 2026-12-03, not reproduced by CI: 1,000 seeds for each of two entry modes took about 30 seconds in total
  on a loaded host.

## Run it

`fetch` needs the framework environment ([environment.md](./environment.md)) and an API key in the environment, never in a file. `run`
needs only pandas and numpy. From the repository root:

```shell
DATA="$(mktemp -d)"
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.run_baselines fetch --data-dir "$DATA"   # prints the data dir

.venv/bin/python -m strategies.supply_demand_v1.run_baselines run --data-dir "$DATA" \
  --trade-log limit=docs/results/b05/<limit trade log>.csv \
  --trade-log confirmation=docs/results/b05/<confirmation trade log>.csv \
  --purpose "<why this run>"
```

Supply the key without leaving it in shell history (a secrets manager's run command, or an environment file you source). `TS_CACHE_PATH`
sets where the data client caches downloads. The ledger and output files are named after the current branch unless `--writer` is given:
pass `--writer b06-baselines` to append to this task's ledger file from another branch.

`run` refuses uncommitted code unless `--allow-dirty` is given (recorded), writes `docs/results/b06/<writer>-<time>-<mode>-baselines.json`
and appends one line per mode to `strategies/supply_demand_v1/trials/<writer>.jsonl`. The ledger line holds the headline numbers, the
parameters and hash, the code commit, and the sha256 of the trade log, the output file and the two data files, so a rerun on the same
files can be compared byte for byte: the same seeds give the same JSON (checked on 2026-12-03 for both modes). Use `--seeds` and
`--base-seed` to change the distribution; the defaults are 1,000 and 49.

From Python, `baselines.compare(rows, series, model)` returns the same dictionary for a list of trade-log rows, a
`baselines.PriceSeries` and a `DexCostModel`; B07 calls it on each fold's trades with the fold's candles.

## Results, measured on 2026-12-03 (not reproduced by CI)

**One in-sample window, default parameters, one pair. This is not evidence of an edge.** Window 2023-06-11 to 2024-06-10 (the first
walk-forward training window; no test fold and nothing after 2024-06-10 was read). Trade logs: the committed B05 files
`docs/results/b05/b05-decide-trades-v1-20261203T073544Z-{limit,confirmation}-trades.csv` (23 and 22 closed trades; the newest committed
logs at the time of the run). The rerun that task #70 committed later (`docs/results/b05/b05a-decision-funnel-20261203T082331Z-{limit,confirmation}-trades.csv`)
holds the same trades: every column of the B05 logs is equal, row by row (checked on 2026-12-03 after merging master), so the
demonstration was not rerun. Output: `docs/results/b06/b06-baselines-20261203T083600Z-{limit,confirmation}-baselines.json`; ledger
lines 3 and 4 of `strategies/supply_demand_v1/trials/b06-baselines.jsonl`. Lines 1 and 2 are the first run of the same code before the
output gained the holding-time, cost-per-trade and entry-price diagnostics (their numbers are the same; nothing was tuned between the
runs, which differ only in what is reported); they are kept because every run is recorded.

**Replay:** 23 of 23 (limit) and 22 of 22 (confirmation) logged exits reproduce exactly. No trade is left out.

| At 1x costs | Emulated limit | Confirmation |
|---|---|---|
| Strategy trades | 23 | 22 |
| Strategy mean net R (this account; the log says 0.632 and 0.615) | 0.633 | 0.616 |
| Random entry, mean net R: 5th, 50th, 95th percentile | -0.857, -0.060, 1.308 | -0.788, 0.005, 1.147 |
| Random entry, mean | 0.042 | 0.065 |
| Strategy percentile in the random distribution | 82.7 | 82.6 |
| Monte Carlo p-value | 0.174 | 0.175 |
| Above the 95th percentile (`passes_p95`) | no | no |
| Strategy total return (from $10,000) | 17.6% | 14.1% |
| Random entry, total return: 5th, 50th, 95th percentile | -16.4%, -0.9%, 23.6% | -15.1%, -0.5%, 22.9% |
| Strategy percentile in total return | 89.1 | 85.4 |

At 0x and 2x costs the strategy's percentile is 82.6 and 83.4 (limit) and 82.1 and 82.7 (confirmation), all below the 95th percentile.

| Buy-and-hold against the strategy, USD, over the window | 0x costs | 1x costs |
|---|---|---|
| Buy-and-hold: return, max drawdown, Sharpe, Calmar | 111.3%, 29.5%, 1.73, 3.77 | 97.2%, 29.5%, 1.58, 3.29 |
| Strategy, limit: return, max drawdown, Sharpe, Calmar | 22.8%, 7.8%, 1.99, 2.92 | 17.6%, 9.9%, 1.53, 1.78 |
| Strategy, confirmation: return, max drawdown, Sharpe, Calmar | 18.7%, 8.2%, 1.73, 2.27 | 14.1%, 10.2%, 1.31, 1.39 |

In the asset: holding the asset leaves the quantity unchanged (return -6.7% at 1x, all of it the two swap costs, of which 6.6 points are the
entry at the thin start-of-window pool). The strategy's account counted in units of the asset fell 44.4% (limit) and 46.0% (confirmation) at 1x, with
a maximum drawdown of 52.2% and 53.8%: ETH more than doubled in the window and V1 was invested about 31% of the time.

What the numbers say, and what they do not:

- **V1 did not beat the random-entry baseline's 95th percentile.** It sits near the 83rd percentile in mean net R, a p-value of about 0.17. With 23
  trades the random distribution is wide, so this is also not evidence that the entry rule is worthless: the sample cannot tell
  those two readings apart, and it is far below the gate's 100 trades.
- **V1 did not beat buy-and-hold on Sharpe or Calmar at 1x costs.** At 0x costs the limit mode's Sharpe (1.99) is above buy-and-hold's (1.73) and its Calmar
  (2.92) is below (3.77). Its drawdown (7.8% to 9.9%) is far lower, with a much lower return. The gate asks for a higher Sharpe or Calmar, or a materially
  lower drawdown with comparable return; the return is not comparable here.
- **The random runs are not harsher than the strategy on cost.** The mean cost per trade at 1x is 0.234 R for random entries and 0.217 R for the
  strategy (limit mode; 0.200 and 0.191 for confirmation).
- **Holding times are not matched.** Median 97.5 hours for the strategy against 39.8 for the random runs (limit mode; 106 against 44.5 for confirmation);
  mean 118 against 81 hours. The Kolmogorov-Smirnov distance is 0.244 (0.247), under the 5% critical value of 0.284 (0.290) for
  23 (22) trades, so 23 trades cannot show the difference as significant. Lone random trades, without the one-position redraw, have a median of 48 hours
  and a mean of 103 (54 and 114 for confirmation), so the redraw accounts for part of the gap and the rest is the strategy holding longer. The strategy's
  exposure is 31% of the window against 21% for the random runs. The strategy's winners ran to the target more often (9 of 23, 39%, against 20% of random trades),
  which takes longer.
- **Random runs placed 23,000 trades (limit) in 30,458 draws:** 7,213 were redrawn for overlap, 245 as unresolved by the window end, and none as unpriced.
