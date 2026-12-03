# Variant V1 walk-forward: the pre-registered design and the runner (task B07)

The [plan](./plans/supply-demand-dex-backtest-plan.md) judges variant V1 only on out-of-sample results (sections 5 and 6, as
amended in section 10). This task builds the machine that produces those results and commits, before any test fold is read,
exactly what will be run and how it will be scored. **It contains no out-of-sample result.** The one run of the design is task
B08 ([#51](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/issues/51)), which writes the go/no-go report.

The design was fixed in the issue comment
["Design fixed for this task before any test fold is read"](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/issues/50#issuecomment-7373005919)
and is committed as `strategies/supply_demand_v1/walk_forward_prereg.json`. The runner reads its configuration from that
file and records the file's sha256 in every ledger line and in the run summary. The sha256 of the committed file is also pinned
in code (`walk_forward.PREREG_SHA256`) and in a unit test:

    995d94893764715e053dd7e60e301f804647126fd0a736c38923e94484b8c288  strategies/supply_demand_v1/walk_forward_prereg.json

A pre-registered run refuses a file with any other bytes, so the design cannot change without a commit that also changes the
pinned hash, which review and the test see.

**Amendment history.** All three versions were written in this pull request before any test fold was read. None changes the
folds, the holdout, the parameter sets, the selection rule or the statistics of the issue comment; each adds how the result is
judged, which the issue comment does not say. Reviewers asked for these additions; the readings of plan items 3 and 6 are the
B07 builder's (the plan leaves their computation open), posted on issue #50
([comment](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/issues/50#issuecomment-7374382571)) so the owner can
change them before B08 runs. On 2026-12-03 the owner accepted them as written, together with the selected, pooled primary
series and the file at `995d9489...`. He answered in the project chat, and his answer is passed on, with his words, in
[this comment](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/issues/50#issuecomment-7391980101). Changing a
reading now needs a new owner decision and a pull request that changes the file, `PREREG_SHA256`, the test's `PINNED` and this
table together, before B08 runs.

| sha256 | Commit | What changed |
|---|---|---|
| `c7fd75e6a1bce20b324118336f03334914eee79e289b70d7e4dd489eeed9414f` | `eaaab66` | First version: the issue comment's design |
| `d1762dd90e0a770f4dc85c21752a24501d9c8ec4b5cc49aca2ff670c057a7552` | `b3e383b` | Added the primary series (selected, pooled), the gate list with rules for items 1, 2, 4 and 5 (3 and 6 without a rule) and the `open_at_end` sensitivity |
| `995d94893764715e053dd7e60e301f804647126fd0a736c38923e94484b8c288` | `d8c375c` | Rules for gate items 3 and 6 |

| File | What it holds | Needs the framework |
|---|---|---|
| `strategies/supply_demand_v1/walk_forward_prereg.json` | The pre-registration: folds, holdout, the two parameter sets, the selection rule, the statistics and their seeds | No |
| `strategies/supply_demand_v1/walk_forward_demo.json` | The demonstration configuration (inside the window already seen; a mechanics check) | No |
| `strategies/supply_demand_v1/holdout.py` | The holdout lock: the start date 2025-12-03 and the checks, no override | No |
| `strategies/supply_demand_v1/walk_forward.py` | Configuration checks, the selection rule, the statistics, the run loop and its ledger lines | No |
| `strategies/supply_demand_v1/run_walk_forward.py` | The command: the B05 backtest (`v1_backtest.run_one`) and the price series for the baselines | Yes (imports it inside functions) |
| `docs/results/walk-forward/<run id>/` | Per backtest, the trade log and summary; per run, `walk-forward-summary.json` | No |
| `tests/test_walk_forward.py` | Unit tests on synthetic data and a fake backtester, run by the `unit-tests` check | No |

## The design (pre-registered)

Dates are UTC calendar days and both ends of a range are inclusive. In code a window is half-open, `[start, end)`: the fold
"2024-06-11 to 2024-09-10" runs from 2024-06-11 00:00 to 2024-09-11 00:00.

**Windows.** The priced window starts 2023-06-11, the first usable liquidity sample of the cost pool
([dex-venue-survey.md](./dex-venue-survey.md)). The final holdout starts 2025-12-03 and is refused by every window (below).
Folds are anchored: training always starts 2023-06-11 and ends where the test fold starts.

| Fold | Training | Test | Note |
|---|---|---|---|
| 1 | 2023-06-11 to 2024-06-10 | 2024-06-11 to 2024-09-10 | |
| 2 | 2023-06-11 to 2024-09-10 | 2024-09-11 to 2024-12-10 | |
| 3 | 2023-06-11 to 2024-12-10 | 2024-12-11 to 2025-03-10 | |
| 4 | 2023-06-11 to 2025-03-10 | 2025-03-11 to 2025-06-10 | |
| 5 | 2023-06-11 to 2025-06-10 | 2025-06-11 to 2025-09-10 | |
| 6 | 2023-06-11 to 2025-09-10 | 2025-09-11 to 2025-12-02 | short (83 days); counted in the out-of-sample totals |

**Parameter sets: two, and no more.** Entry mode `limit` and entry mode `confirmation`, every other parameter at the V1 default
(`v1_backtest.V1_DEFAULTS`, [v1-trades.md](./v1-trades.md)). These are the two modes the plan compares.

**Selection per fold.** On the fold's training window only: the mode with the higher mean net R at 1x costs. If either mode has
fewer than 10 training trades, or the two means are equal, the fold uses `limit`. "Training trades" are the priced closed trades
(the trades the mean rests on): a trade the cost model could not price, or one still open at the end, is not counted.

**Series reported.** The selected walk-forward series (each fold's test run in its selected mode) and each mode held fixed over
every fold. All three come from the same backtests: every fold runs both modes on its training window and both modes on its test
window, so each fold is four backtests and the real run is 24. All 24 are in the ledger, and the count of parameter sets tried
(2) is read from it.

**The primary series and the gate.** The go/no-go gate (plan section 6) is judged on the selected series, pooled over every
fold (`primary` in the file). The fixed-mode series, the per-fold and per-year figures and the `open_at_end` sensitivity are
descriptive and cannot pass the gate. The file restates each gate item with the rule the runner applies, and the summary's `gate`
lists each item as `pass`, `fail` or `not_computed` (an input is missing, for example the baselines could not run):

| Item (plan section 6) | Rule fixed here |
|---|---|
| 1. Expectancy above 0R, 95% bootstrap lower bound above 0, at 1x; at or above 0R at 2x | pooled mean net R at 1x > 0, its bootstrap low > 0, and pooled mean net R at 2x >= 0 |
| 2. Above the 95th percentile of random entry | pooled `passes_p95` (mean net R at 1x above the random runs' 95th percentile) |
| 3. Beats buy-and-hold on a risk-adjusted basis | at 1x over the pooled span, in USD: Sharpe above buy-and-hold's, or Calmar above, or max drawdown at most half of buy-and-hold's with total return at least half of it (at least equal when buy-and-hold's is zero or negative). An undefined figure does not count |
| 4. At least 100 out-of-sample trades | pooled priced closed trades >= 100 |
| 5. Max drawdown 20% or less at 1% risk | pooled strategy max drawdown at 1x costs <= 0.20 |
| 6. No single year carries the result | for every calendar year (of entry) with a priced trade: without that year's trades, at least one trade remains, pooled mean net R at 1x > 0 and its bootstrap low > 0. Fewer than two such years fails |

The plan does not define items 3 and 6 as computations; the rules above are readings fixed before any fold was read ("materially
lower" as at most half, "comparable" as at least half, "carries" as item 1 failing without that year).

**Numbers produced for B08** (in `walk-forward-summary.json`, for each of the three series):

| Figure | Per fold | Per year | Pooled |
|---|---|---|---|
| Trade count, win rate (net R at 1x above 0), mean net R at 0x, 1x and 2x, exits by reason | yes | yes | yes |
| Decision funnel (reasons in total and by month, [v1-trades.md](./v1-trades.md)) | yes | yes | yes |
| 95% bootstrap interval of mean net R, at 0x, 1x and 2x | yes | yes | yes |
| Random-entry percentile of mean net R (1,000 seeds, base seed 49), p-value, passes the 95th percentile | yes | no | yes |
| Buy-and-hold over the same span, in USD and in the asset, at 0x, 1x and 2x | yes | no | yes |
| Strategy equity metrics at 1% risk: max drawdown, Sharpe, Calmar, at 0x, 1x and 2x | yes | no | yes |
| `open_at_end` sensitivity: mean net R with trades open at the window's end marked at the end price (descriptive) | yes | yes | yes |
| Trade count, mean net R and the bootstrap interval at 1x with each calendar year left out | no | no | yes |
| The gate items above, on the primary series | no | no | yes |

## How each number is computed

- **Trade statistics** come from `v1_rules.summarise` (the B05 run summary) on the test trade logs, plus the mean net R at 0x.
  Net figures use priced closed trades only; trades open at the end of a fold (`open_at_end`) and unpriced trades are counted and
  left out, never filled; their counts (`open_at_end`, `unpriced`) sit beside every mean. A year is the calendar year of the
  entry time; a year's funnel is the decisions in that year.
- **The `open_at_end` sensitivity.** Dropping trades still open at a fold's end keeps short trades and loses long ones, which can
  bias the mean either way. The trade log already prices an open trade at the fold-end price with the cost model (not charged as a
  stop), so each stats block also reports the mean net R with those trades included (`open_at_end_sensitivity`). It is
  descriptive only.
- **Pooled drawdown is stitched.** Each fold's backtest starts flat at $10,000, but the pooled account in `baselines.compare`
  replays every fold's trades one after another from one $10,000 and compounds them, so the pooled drawdown and Sharpe are those of
  that stitched account.
- **Bootstrap.** 10,000 resamples with replacement of the per-trade net R, each the size of the sample, from
  `numpy.random.default_rng(50)`; the interval is the 2.5th and 97.5th percentiles of the resampled means (percentile method,
  numpy's linear interpolation). The same seed is used for every figure, so each is reproducible on its own. With no trade the
  interval is empty (`null`), never zero; with one trade it is that trade's value.
- **Random entry, buy-and-hold and drawdown** come from `baselines.compare` (task B06, [v1-baselines.md](./v1-baselines.md)) on
  the 15m candles of the execution pool inside the span, with the cost model as of the span's end. Its account sizes each trade at
  1% risk and compounds, so its max drawdown is the drawdown at 1% risk. Pooled, the span is the whole out-of-sample period
  (2024-06-11 to 2025-12-02) and the trades are all folds' trades; the account compounds across folds.
- **An entry at a decision time with no 15m candle.** The pool's 15m candles leave out a quarter hour with no
  swap. The framework prices an entry at decision time T with the open of the 4h candle at T, the first swap in
  [T, T + 4h). When the 15m candle at T is missing, the replay places the entry on the first 15m candle after T
  inside that 4h candle, whose open is that price (`PriceSeries.entry_index_of`). It keeps T's 4h decision times
  for breakeven and lists the trade in `strategy.entries_moved` and `replay.entries_moved`, with a warning. No
  15m candle in [T, T + 4h), or a T off the 4h grid, is still an error. Exit times still need an exact candle
  (`index_of`). Found in B08's first run (issue #51): one entry, 2025-06-18 08:00.
- **When the baselines cannot run.** Each block has a `status`: `ok`; `no_trades` (no priced closed trade: there is no trade count
  or stop distance for random entries to copy, so no random run); `too_crowded` (`WindowTooCrowded`: the span cannot hold that many
  random trades); `value_error` or another exception's name, with its message. In every case buy-and-hold, and the strategy's own
  account when it has trades, are still computed, and the fold stays in the report. Pooled figures include every fold (the block
  `includes` lists the folds, those with no priced trade, and the short ones); a fold whose own baselines failed does not change
  the pooled baselines, which are computed once on the whole span.

## The holdout lock

`holdout.HOLDOUT_START` is 2025-12-03 00:00 UTC. `holdout.check_window` refuses any window whose end is after it or whose start
is on or after it; `holdout.check_times` refuses loaded data with a timestamp on or after it. They are called:

- when a configuration is checked (every fold's training and test window), and again before each backtest;
- in the data path of the backtest: `v1_backtest.check_window` (also used by `run_baselines`), `load_universe` (before loading,
  and on the 4h and 15m candles it loaded), `load_signal_candles` and `load_liquidity`. Before this task the backtest refused only
  the last 365 days counted from the day of the run, which would have reached into the holdout as the calendar moved on.

No flag, environment variable or argument moves the date; a configuration whose `holdout_start` differs is refused. The data
client returns the candles that open at a window's end too, so the runner drops them before the universe is built
(`load_universe(..., drop_end_candles=True)`), requests the signal candles and the TVL up to one second before the end, and refuses
any loaded data at or after the end. So no strategy code sees anything on or after 2025-12-03 in the last fold. Two further rules
keep the honest numbers the only ones:

- A configuration of kind `pre-registered` must be the committed file itself with the pinned sha256, and runs only on committed
  code (no `--allow-dirty`). A configuration of kind `demo` must end before 2024-06-10, the end of the window B05 already read.
- A second run is refused unless `--rerun-reason` is given when any ledger file holds a `started` line for the same file bytes,
  or for the same configuration `name` and `kind` whatever the bytes. The reason and the earlier runs are recorded in the new run's
  `started` line. A run that is killed leaves its `started` line, so it cannot be repeated silently.

## The trial ledger

The runner writes to `strategies/supply_demand_v1/trials/<writer>.jsonl` (the writer defaults to the branch name), with the
B05 format ([v1-trades.md](./v1-trades.md)). For one run:

1. a `started` line (family `v1-walk-forward`, role `run`) with the run id, the configuration path and sha256, and any rerun
   reason;
2. one line per backtest (family `v1-long-demand`, as B05): role `train` or `test`, the fold, the window, the entry mode, the full
   parameters and `param_hash`, the status, the run summary and the trade log's path and sha256; a test line says whether its
   mode was selected. A backtest that fails is recorded as `failed` with the error, and the run stops;
3. a `finished` (or `failed`) line with the number of backtests, the count of parameter sets tried, and the summary file's path
   and sha256.

The count of parameter sets tried is the number of distinct `param_hash` values among the run's backtest lines
(`walk_forward.count_parameter_sets`), and also across every backtest line of the family in all ledger files. The hashes do not
include the window, so the B05 runs of the same mode carry the same hash.

## Run it

Needs the framework environment ([environment.md](./environment.md)) and an API key in the environment, never in a file: supply it
with a secrets manager's run command or a prompt that does not save shell history, in place of the `<your key>` placeholder.
Optional: `TS_CACHE_PATH` sets where the data client caches downloads, so a retry does not download everything again. From the
repository root, on committed code.

**The demonstration** (a mechanics check inside the window already seen; not a result):

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.run_walk_forward \
  --config strategies/supply_demand_v1/walk_forward_demo.json --out-dir "$(mktemp -d)" \
  --purpose "<why this run>"
```

**The pre-registered run (task B08 only, once):**

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.run_walk_forward \
  --config strategies/supply_demand_v1/walk_forward_prereg.json --out-dir <a folder kept until B08 is merged> \
  --purpose "B08: the one out-of-sample run of the design pre-registered in B07"
```

Use a folder that survives a failure for `--out-dir` (and, if you like, `TS_CACHE_PATH`), so a retry reuses the downloads. An
agent whose runs are killed after a fixed time should start the command in the background (for example with
`systemd-run --user` or `nohup`, writing a log) and check the ledger and the log, not wait on it.

Then commit the ledger file (`strategies/supply_demand_v1/trials/<branch>.jsonl`) and the new folder in
`docs/results/walk-forward/`. `--out-dir` holds the Binance candle files and the indicator cache.

**How long.** The real run is 24 backtests, on training windows of 12 to 27 months and test windows of 3 months, then the
statistics. On the machine used for the demonstration (8 shared cores) a backtest took 47 to 69 seconds for 3 to 9 months, B05's
took 64 to 98 seconds for 12 months, and the demonstration's statistics (3 series, 1,000 random seeds per span) took under 40
seconds. Estimate, not measured: 30 to 60 minutes in all. Progress: each backtest appends one line to the ledger file as it ends;
a run with no new line for 15 minutes is worth checking (the first backtest of a cold cache downloads data first, and after
the 24th backtest the statistics run without writing a line until the run's `finished` line).

### If the run stops or fails

There is no resume: a retry runs all 24 backtests again.

1. What is left: the `started` line and one line per finished backtest in the ledger (a backtest that raised has a `failed` line,
   and the run a `failed` line; a killed process has neither), and the files written so far in
   `docs/results/walk-forward/<run id>/`.
2. Commit them as they are. Never delete or edit a ledger line or a partial folder.
3. Do not read the partial test-fold files before deciding to retry. A retry is legitimate only for a failure of the machinery
   (network, data API, host, a code error), not because of any figure. Give the cause as `--rerun-reason`; it is recorded in the
   new run's `started` line, and B08's report quotes it with the earlier run id. Example: "data API returned HTTP 503 during
   backtest 17; no fold file was opened".
4. A code fix before the retry goes through a pull request like any other change, with the failure in its description.
5. Use the same `--out-dir` (or a `TS_CACHE_PATH`) for the retry to reuse the downloads; `"$(mktemp -d)"` starts empty.

## Limits

- **Too few trades for the gate.** V1 traded 1.83 to 1.92 times a month in sample, so the 17.7 months of test folds (540 days)
  should give about 32 to 34 out-of-sample trades in a mode at that rate; the issue comment's own estimate is roughly 29. Either
  is far below the gate's minimum of 100 (plan section 6, item 4, unchanged by the amendment). The report will say the gate was
  not reached, whatever the other figures show.
- **The training data is the development data.** Fold 1 trains on 2023-06-11 to 2024-06-10, the window B05 and B05a studied while
  V1 was built, and every later fold's training includes it. The count of parameter sets tried (2) covers this design only, not
  the choices made before it.
- **The selection step is close to a coin flip.** Two parameter sets, compared on a few dozen training trades whose mean net R has
  a wide interval: which mode wins a fold says little about which is better. The fixed-mode series are reported beside the
  selected one for that reason.
- **The random-entry baseline is not matched on exposure or holding time** (reviewer note on
  [PR #71](https://github.com/gitchrisqueen/trading-strategy-ai-getting-started/pull/71)): it copies the trade count, stop
  distances and target R, not how long the strategy is in the market. See [v1-baselines.md](./v1-baselines.md).
- **Execution prices come from a proxy pool**, the USDC.e WETH/USDC 0.05% pool, while costs come from the native-USDC pool
  ([v1-trades.md](./v1-trades.md)). The difference between the two pools' prices was not measured.
- **Each window is its own backtest.** A test fold starts flat with $10,000 and forgets which zones were bought before it (the "one
  trade per zone" rule resets), and a position still open when a fold ends is left out of every figure as `open_at_end`, so a
  trade that would cross a fold boundary is lost (the `open_at_end` sensitivity shows how much that matters). The indicators still
  read the full Binance history from 2017, closed bars only.
- **One pair.** WETH/USDC on Arbitrum only (plan section 10). The pooled figures are for that one pair.
- **Long trends can stop V1 for months** (task B05a, [v1-trades.md](./v1-trades.md)): a fold with no trade is a likely outcome,
  and is reported as such.

## Demonstration, measured on 2026-12-03 (not reproduced by CI)

**A mechanics check, not a result.** Every window lies inside 2023-06-11 to 2024-06-09, the in-sample window B05 already read
(its end, 2024-06-10 00:00, is exclusive), with default parameters except the entry mode. Nothing after that was loaded; no test
fold of the pre-registration and nothing in the final holdout was read. Configuration `walk_forward_demo.json`: six months of
training, then two test folds, 2023-12-11 to 2024-03-10 and 2024-03-11 to 2024-06-09 (labelled short). Ledger
`strategies/supply_demand_v1/trials/b07-walk-forward.jsonl`; outputs in `docs/results/walk-forward/<run id>/`.

| Ledger lines | Run | Code commit (branch) | Configuration sha256 | What happened |
|---|---|---|---|---|
| 1 to 3 | `v1-walk-forward-demo-20261203T091357Z` | `ff3f468` | `b2487465...` | Stopped at its first backtest: the framework refuses a backtest whose end is after the universe's load end, and that version loaded the universe to one second before the end. Fixed in `105ac61`: load to the end and drop the candles that open there |
| 4 to 13 | `v1-walk-forward-demo-20261203T091640Z` | `5826d4b` | `b2487465...` | Finished; `--rerun-reason` recorded in line 4 |
| 14 to 23 | `v1-walk-forward-demo-20261203T093650Z` | `b3e383b` | `f6ee43a6...` | Finished after review round 1 added the gate check, the `open_at_end` sensitivity and the leave-one-year-out figures (configuration gained `primary` and `gate`); reason recorded in line 14 |

The two finished runs gave the same trades and the same figures, digit for digit. The figures below are from the last run.

What it shows works:

- **Order and ledger.** Per fold, both modes on training, the selection, then both modes on the test fold: 8 backtests, one line
  each, between a `started` and a `finished` line. Parameter sets tried, read from the ledger: 2 in this run and 2 across every
  ledger file of the family; the hashes (`8b001e85...` limit, `e45e37c2...` confirmation) are those of the B05 runs. A backtest
  took 47 to 62 seconds and the whole run 7 minutes 41 seconds.
- **Selection.** Fold 1: 13 training trades in each mode, mean net R at 1x 0.164 (limit) against -0.016 (confirmation): limit.
  Fold 2: 23 and 22 trades, 0.632 against 0.615: limit.
- **Consistency with B05.** Fold 2's training window is B05's window up to 2024-03-10, and every B05 trade opened before March
  2024: it gave 23 limit and 22 confirmation trades, as B05 did. Training plus test of fold 1 add up to the same counts (13 + 10,
  13 + 9).
- **A fold with no trade.** Fold 2's test window (March to June 2024) had no entry in either mode (the curve said Wait; B05a). It
  is reported with 0 trades, an empty bootstrap interval, baselines status `no_trades`, buy-and-hold still computed (-4.8% at 1x),
  and its 546 decisions in the funnel.
- **The gate on the primary series** (selected, pooled): item 1 `fail` (bootstrap low -0.343), item 2 `fail` (94.7th
  percentile), item 3 `undefined`, item 4 `fail` (10 trades), item 5 `pass` (drawdown 3.9%), item 6 `undefined`. Items 3 and 6
  had no rule when this run was made; their rules were added afterwards (amendment history above), and the demonstration was not
  run again for them.
- **Sensitivities.** No trade was open at a fold's end, so the `open_at_end` figure equals the closed-trade mean. Leaving 2023 out
  leaves 6 trades with mean net R at 1x 2.214; leaving 2024 out leaves 4 with -0.214.

| Series | Trades (fold 1 + 2) | Win rate | Mean net R at 1x | 95% bootstrap interval at 1x | Random-entry percentile at 1x | Max drawdown at 1% risk, 1x |
|---|---|---|---|---|---|---|
| Selected (limit both folds) | 10 + 0 | 50% | 1.243 | -0.343 to 2.851 | 94.7 | 3.9% |
| Limit held | 10 + 0 | 50% | 1.243 | -0.343 to 2.851 | 94.7 | 3.9% |
| Confirmation held | 9 + 0 | 55.6% | 1.527 | -0.167 to 3.221 | 96.8 | 3.5% |

Buy-and-hold over the same span (2023-12-11 to 2024-06-09), in USD at 1x: +57.1%. These numbers are in sample, from ten trades
or fewer: they say the machine produces every figure, nothing about an edge.
