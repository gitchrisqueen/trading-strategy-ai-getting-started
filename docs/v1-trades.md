# Variant V1 trades: decide_trades, the trade log and the backtest (task B05)

Variant V1 of the [supply/demand DEX backtest plan](./plans/supply-demand-dex-backtest-plan.md) (section 4) buys demand zones
where the decision table says Buy: weekly curve, daily trend, 4h zones, a 4h decision cycle, stops and targets checked on 15m
candles. This task turns the indicator rows of B04 ([mtf-indicators.md](./mtf-indicators.md)) into trades in
`run_backtest_inline`, prices every trade with the B03 cost model ([dex-cost-model.md](./dex-cost-model.md)) and writes a trade
log for the baselines (B06), the walk-forward runner (B07) and the go/no-go report (B08).

Nothing here is evidence that the strategy has an edge. The one run reported below is in-sample, on one 12-month window, with
default parameters.

| File | What it holds | Needs the framework |
|---|---|---|
| `strategies/supply_demand_v1/v1_rules.py` | Every V1 rule as a pure function: long-only screen, both entry triggers, score, stop, target, size and cap, breakeven, technical trail, R accounting | No |
| `strategies/supply_demand_v1/trial_ledger.py` | The append-only trial ledger | No |
| `strategies/supply_demand_v1/decision_funnel.py` | The decision funnel: one reason per 4h decision, counted by month (task B05a) | No |
| `strategies/supply_demand_v1/stop_overshoot.py` | Where each stop exit filled, and the 1m sensitivity (task B05a) | Its run command only |
| `strategies/supply_demand_v1/v1_backtest.py` | Universe, `decide_trades`, the trade log, the run command | Yes (imports it inside functions) |
| `strategies/supply_demand_v1/trials/*.jsonl` | One ledger file per writer: one line per backtest run | No |
| `docs/results/b05/` | Trade log (CSV) and summary (JSON) of every run, named after its ledger line | No |
| `tests/test_v1_rules.py`, `tests/test_v1_no_lookahead.py`, `tests/test_partial_data_flags.py`, `tests/test_trial_ledger.py`, `tests/test_decision_funnel.py`, `tests/test_stop_overshoot.py` | Unit tests, run by the `unit-tests` check | No |

## The rules

Spec means the sister repo's [strategy spec](https://github.com/gitchrisqueen/trading-app/blob/master/wiki/TradingStrategyDoc_text_only.md);
"reading" marks a choice where the sources are silent.

| Rule | V1 | Source |
|---|---|---|
| Side | Demand zones only. A supply zone is never bought or sold (`long_only`) | Plan section 4 |
| Gate | `decide_entry` on the curve, the trend and the zone type: only a Buy cell trades | Spec section 8 (image5) |
| Score | Freshness, strength, time and profit zone; at least `min_setup_score` (8) | Spec section 9 |
| Freshness | Visits before the current one (the zone's count at T less the visit that brought price in) | Reading |
| Profit zone | Reward from the proximal line to the nearest fresh 4h supply proximal above it; risk from the proximal line to the buffered stop | Spec section 9 |
| Emulated limit entry | A 15m candle of the cycle that just closed has low at or below proximal and close above distal, and no 15m close in that cycle is at or below distal. Market buy at the next decision time | Plan section 4; the "whole cycle" condition is a reading |
| Confirmation entry | The 4h bar that closed at T closes above proximal, and either its low reached proximal or the bar before closed at or below proximal (and above distal). Only the first close back above counts. Market buy at T | Plan section 4, spec 12 item 38 |
| One trade per zone, one position per pair | A zone that was bought is not bought again; no entry while the pair has a position | Plan section 4; `max_attempts_per_zone` 1 |
| Stop | Distal minus max(`stop_buffer_atr` 0.1 x ATR(14) of the 4h bars at T, `stop_buffer_pct` 0.2% of distal) | Spec 12 item 19 for the ATR term; plan section 4 for 0.2% (a DEX has no tick) |
| Target | The nearest fresh 4h supply proximal above the fill if it is 3R or more away, else the fill plus 3R | Plan section 4 |
| Breakeven | Once a 15m high since entry reaches 2R, the stop moves to the entry price at the next decision time, if price is then above entry | Plan section 4, spec 11.3 Plan #1, item 26 (no fee offset) and item 37 |
| Trailing stop | `trail_mode` "off" by default. "technical": the stop moves under the highest demand zone formed after entry that lies below price, by the same buffer; only up | Spec 11.4; which zone counts is a reading |
| Size | Notional = equity x `risk_pct` (1%) / stop distance, capped at `max_notional_equity` (1x) equity and at cash | Spec 11.5 and section 13; plan section 4 |

Parameter values changed in `SupplyDemandParameters`: `risk_pct` 0.02 to 0.01 (spec section 13 default; the earlier code's
value is gone) and `stop_buffer_pct` 0.001 to 0.002 (plan section 4); new `stop_buffer_atr` 0.1 (spec section 13),
`max_notional_equity` 1.0 (plan section 4) and `trail_mode` "off" (spec 11.4). The CSV backtester (`strategy.py`,
`csv_backtest_adapter.py`) has its own parameter class and is unchanged.

## How a decision runs in the framework

At each 4h decision time T, `decide_trades` (in `v1_backtest.py`) reads the `sd_mtf` row as of T (closed bars only), the 15m
candles of the execution pool that closed by T, and the pool's price at T (`get_mid_price`: the open of the 4h candle that opens
at T). It calls `v1_rules.decide_cycle`, which returns either one entry or one stop move, then:

- an entry becomes `open_spot(pair, notional, stop_loss_pct=stop / price, take_profit_pct=target / price)`. The framework sets
  the stop and target from the same mid price, so they land on the planned levels;
- a stop move becomes `update_stop_loss(position, new_stop)`.

The framework then checks the stop and the target every 15 minutes between cycles (`stop_loss_time_bucket` 15m). Its check reads
the open of the 15m candle at each tick (the pool's mid price at that moment), not the candle's low or high. So:

- a stop or target that a 15m wick crosses and leaves within the same candle does not trigger;
- a stop triggers at the first 15m open at or below it, and the exit swap is priced at that open. When price falls fast, the exit
  is below the stop: in the smoke run a trade with a 1.5% stop exited at -2.2R gross, because the 15m candle from 20:00 to 20:15
  on 2023-06-14 opened above the stop at 1728.88 and the next one opened at 1686.37, under the stop at 1716.56. The plan lists
  this ("a price feed that lags can gap a stop through distal") as a failure mode to measure; the trade log's `gross_r` and
  `mae_r` show it per trade;
- across a gap in the 15m series (`docs/data-coverage.md`) the framework reads the last open before the gap (within its default
  two-day tolerance), so no trigger fires during the gap, and the first candle after it decides. A stop that the price crossed
  during the gap fills at that first open.

The breakeven move happens only at decision times, so it can lag the 2R touch by up to 4 hours.

## Where prices come from: a proxy pool for execution

Signals come from Binance spot ETHUSDT 4h candles, as the plan says (`zone_candles_path`). Costs come from the native-USDC pool
WETH/USDC 0.05% on Arbitrum (pool contract `0xC6962004f452bE9203591991D15f6b388e09E8D0`), the one pool the venue survey selected
([dex-venue-survey.md](./dex-venue-survey.md)).

**Fills, stops and targets do not come from that pool.** The data set lists it with the quote token as base (base USDC, quote
WETH); its 4h candles price USDC near 1.0 and carry the WETH rate in `exchange_rate`. The pinned framework (`trade-executor` at
the commit in [environment.md](./environment.md)) cannot trade it as long WETH with USDC as the reserve. Checked on 2026-12-03 with a
one-cycle backtest on that pool, reserve native USDC: the universe loads (pair "USDC-WETH", reserve USDC, candle close 1.0004 and
`exchange_rate` 1919.83 at 2023-07-02 00:00), and `open_spot` then fails with `pricing_model failed to get buy price ... No
intermediate pair configured for <WETH ...>`: the framework treats WETH as the quote token it must route to, and even a filled trade
would buy USDC, not WETH.

So execution uses the correctly oriented **USDC.e** WETH/USDC 0.05% pool on Arbitrum (pool contract
`0xC31E54c7a869B9FcBEcc14363CF510d1c41fa443`), the same fee tier with candles from 2021, as a price proxy. Its 4h candles price the
fills and its 15m candles run the stop and target checks, the emulated-limit touch and the MAE and MFE. The two pools trade the
same asset pair against two forms of USDC, so their prices should be close, but this task did not measure the difference: the
execution prices are a proxy's, not the native pool's. Every cost (fee, price impact from TVL, gas, stop penalty) comes from the
native pool. `V1Pool` in `v1_backtest.py` names the three sources for each pair; `DEFAULT_POOLS` holds the one default entry, and a
later task (#66) may add pairs.

## Which layer charges which cost

The framework applies its own fee in a backtest: it fills a buy at mid x (1 + fee) and a sell at mid x (1 - fee), with the fee of
the execution pool (0.05%), and its equity (used for sizing) includes that fee and nothing else. The trade log does not use
those fills for R. It measures **gross R from mid prices** (the `planned_mid_price` of the opening and closing trades) and charges
**every** cost once through the B03 model, at multipliers 0x, 1x and 2x:

```
net_R(m) = gross_R - m x (pool fee x 2 + price impact in + price impact out + gas x 2 / notional + stop penalty if a stop) / stop distance
```

So the pool fee is counted once in net R. The framework's fee appears only in the framework's equity (so sizes after a trade are
those of an equity net of fees, not of impact, gas or the penalty) and in the log's `framework_lp_fees_usd`, for reconciliation.
The exit swap is sized at the entry notional, the B03 simplification.

One trade by hand, the first trade of the smoke run (`docs/results/b05/b05-decide-trades-v1-20261203T073258Z-limit-trades.csv`,
row 1):

| Item | Value | Check |
|---|---|---|
| Entry mid, fill | 1742.2445, 1743.1156 | 1742.2445 x 1.0005 = 1743.1156 |
| Exit mid, fill | 1686.3659, 1685.5227 | 1686.3659 x 0.9995 = 1685.5227 |
| Initial stop, notional | 1716.5600, $6,783.25 | stop distance (1742.2445 - 1716.56) / 1742.2445 = 1.474% |
| Gross R | -2.1756 | (1686.3659 - 1742.2445) / 25.6845 |
| Framework LP fees | $6.67 | 0.0005 x $6,783.25 in + 0.0005 x $6,562.41 out (3.8915 WETH x 1686.3659) |
| Cost model pool fee | $6.78 | 0.0005 x $6,783.25 x 2 (exit sized at the entry notional) |
| Net R at 1x | -2.6299 | the log's value, with impact $31.76, gas $0.10 and the stop penalty $6.78 |

A unit test (`test_hand_reconciled_trade_pool_fee_counted_once`) checks the same arithmetic on round numbers.

## Trades the cost model cannot price

The cost model refuses a trade when no TVL sample of the cost pool is usable at the entry or the exit (`LiquidityUnavailable`:
no sample, or the latest is more than 7 days old). Such a trade keeps its gross R, gets no net R (`net_r_*` empty,
`unpriced_reason` set), is counted in the summary's `unpriced`, and is left out of every net figure. No later or made-up value is
used. TVL samples under $1,000 are dropped as a pool that has not launched (the venue survey's rule).

## Decisions that rest on partial data

The B04 indicator layer keeps a daily or weekly bar built from a series with missing candles and marks it incomplete. This task
flags each decision that rests on such a bar: `zones[].partial` (a bar from the zone's leg-in to the decision time), `curve_partial`
(a bar of the weekly zones the curve used, from leg-in to the decision) and `trend_partial` (a daily bar from the older confirmed
pivot, less `pivot_len`, or the ATR window, to the decision). **An entry that rests on a flagged bar is not taken: the screen counts
it as `partial_data` and waits.** Stop moves on an open position are not blocked. With Binance candles as the signal source (no
gaps, `docs/data-coverage.md`) the flag can only fire on the first, partial week or day of the series; the run reports the count.
Tests: `tests/test_partial_data_flags.py` and `test_screen_waits_when_a_decision_rests_on_partial_data`.

## No lookahead

`tests/test_v1_no_lookahead.py` decides at chosen times three ways: on the full data, on data cut at T (4h candles closed by T,
15m candles opened before T) and on data whose future was replaced by a different path. The entry (zone, stop, target, size), the
stop move and every skip reason must be the same, in both entry modes, with and without an open position. The scenario must
contain entries, or the test fails, so it cannot pass on a run that never trades.

## The trade log

One row per position, in `docs/results/b05/<writer>-<time>-<mode>-trades.csv`; the summary is the `-summary.json` beside it.

| Column | Meaning |
|---|---|
| `pair`, `entry_mode`, `position_id` | |
| `zone_type`, `zone_base_start`, `zone_pattern`, `zone_proximal`, `zone_distal`, `zone_prior_visits` | The zone the trade came from |
| `score_freshness`, `score_strength`, `score_time`, `score_profit_zone`, `score_total` | The odds-enhancer breakdown |
| `entry_time`, `entry_price`, `entry_fill` | Decision time, mid price, the framework's fill (with its fee) |
| `initial_stop`, `target`, `target_kind`, `target_r` | `target_kind` is `opposing_zone` or `fixed_r` |
| `notional_usd`, `notional_capped`, `risk_usd`, `stop_distance` | Size; `notional_capped` when the 1x cap or the cash bound applied |
| `stop_moves` | Each stop move: time, `breakeven` or `trail`, new stop |
| `exit_time`, `exit_price`, `exit_fill`, `exit_reason` | `target`, `stop`, `breakeven_stop`, `trailing_stop`, or `open_at_end` (marked to the last price, left out of the summary) |
| `gross_r`, `mae_r`, `mfe_r` | From mid prices; MAE and MFE from the 15m lows and highs from entry to exit |
| `framework_lp_fees_usd` | The framework's fee on both fills |
| `cost_pool_fee_usd`, `cost_price_impact_usd`, `cost_gas_usd`, `cost_stop_penalty_usd`, `cost_total_fraction` | The B03 costs at 1x |
| `net_r_0x`, `net_r_1x`, `net_r_2x` | Net R at each cost multiplier |
| `c_win`, `c_loss`, `unpriced_reason` | Round-trip cost in R as a target exit and as a stop exit (for the break-even win rate); why a trade could not be priced |

The summary holds the trade count, trades per month, the exit counts, mean gross R, mean net R at 1x and 2x, the win rate (share
of priced closed trades with net R at 1x above 0), the B03 break-even win rate for the run (the plan's formula with the run's mean
`c_win`, `c_loss` and mean target R; V1's targets vary per trade, so this is an approximation), the unpriced count, and the count
of each reason a zone was not bought (`skipped`: one count per zone whose trigger fired; `table_not_buy` counts every demand zone of a
decision the table stopped), and the decision funnel (`funnel`, task B05a below).

## The trial ledger

Every run is one line in `strategies/supply_demand_v1/trials/<writer>.jsonl` (the writer defaults to the branch name), following
the sister repo's [trial ledger](https://github.com/gitchrisqueen/trading-app/blob/master/docs/eval-trials.md) in a minimal form:
time, family (`v1-long-demand`), purpose, the code commit (and, when run with `--allow-dirty`, the changed paths and a hash of the
diff), the full parameters with `param_hash` (it ignores the window), the pairs, the window, the entry mode, the status, the
summary and the trade log's path and sha256. Each line carries the sha256 of the line before it, so an edited, removed or
reordered line fails `trial_ledger.verify`; a test verifies the committed files. A record that holds a local path is refused, and
error messages are redacted. A run that fails, before or during the backtest, is recorded as `failed`. Not yet: a `started`
line before the run (a killed process leaves no line), repeat detection and amend records; B07 adds them. Never edit or delete a
line; commit the file with the run's outputs.

## Run the backtest

Needs the framework environment ([environment.md](./environment.md)) and an API key in the environment, never in a file. The run
command refuses uncommitted code (outside the ledger and `docs/results/b05`) unless `--allow-dirty` is given, and refuses an end
date inside the last 12 months (the final holdout). From the repository root:

```shell
TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m strategies.supply_demand_v1.v1_backtest --out-dir "$(mktemp -d)" \
  --entry-mode both --purpose "<why this run>"
```

Defaults: window 2023-06-11 to 2024-06-10 (the first walk-forward training window; nothing after it is loaded), $10,000 initial
cash, Binance history from 2017-08-01 for the weekly curve. `--out-dir` holds the Binance candle files and the indicator cache, which
is emptied at the start of each run. Then commit the ledger file and the new files in `docs/results/b05/`.

## Results, measured on 2026-12-03 (not reproduced by CI)

**One in-sample window with default parameters. This is not evidence of an edge.** The window, 2023-06-11 to 2024-06-10, is the
first walk-forward training window; no test fold and nothing in the final 12 months was read. Every parameter is a default
(none was tuned or chosen after seeing a result). One pair, WETH/USDC, with execution prices from the USDC.e proxy pool and costs
from the native-USDC pool (above). Ledger lines 3 and 4 of `strategies/supply_demand_v1/trials/b05-decide-trades-v1.jsonl`, code
commit `8a5451d`; trade logs `docs/results/b05/b05-decide-trades-v1-20261203T073544Z-{limit,confirmation}-trades.csv`.

| | Emulated limit | Confirmation |
|---|---|---|
| Closed trades | 23 | 22 |
| Trades per month | 1.92 | 1.83 |
| Exits: target, stop, breakeven stop | 9, 12, 2 | 8, 12, 2 |
| Win rate (net R at 1x above 0) | 39.1% | 36.4% |
| Mean R, gross | 0.850 | 0.807 |
| Mean net R at 1x | 0.632 | 0.615 |
| Mean net R at 2x | 0.413 | 0.423 |
| Break-even win rate at 1x (B03 formula, mean target R) | 12.1% (target 9.18R) | 13.7% (target 7.76R) |
| Trades the cost model could not price | 0 | 0 |
| Entries skipped for partial data | 0 | 0 |
| Positions open at the end | 0 | 0 |
| Framework equity at the end (from $10,000; fee only) | $12,115 | $11,722 |

What the numbers say, and what they do not:

- **Too few trades to judge.** About 23 trades a year on one pair. The go/no-go gate (plan section 6) needs at least 100
  out-of-sample trades; at this rate the walk-forward test folds before the holdout would give well under 100. No trade opened after
  February 2024 in either mode: the decision table said Wait at every decision from 2024-03-01 on (task B05a, below).
- **Stops gap through.** 10 of the 12 stop exits in each mode realised worse than -1.05R gross (worst -3.28R, limit mode), because the
  framework checks stops at 15m opens (above). Task B05a measured where that comes from (below): not from gaps in the 15m series. The mean stop exit is -1.49R gross (limit) and -1.36R (confirmation), not -1R.
- **The break-even win rate is not the plan's 3R figure.** Targets at the opposing zone are often far (mean planned target 9.18R
  and 7.76R), so the formula, fed the mean target, gives a low break-even rate. Realised target exits averaged 4.3R gross. Treat
  the break-even figure as indicative only.
- Costs took about 0.2R per trade at 1x (mean gross minus mean net at 1x), with the native pool's TVL.
- The smoke run (ledger line 2, 2023-06-11 to 2023-08-01, limit mode) is a subset of this window and is kept only because every
  run is recorded; it is not a separate result.

## Task B05a: the decision funnel, the missing entries after February 2024 and the stop overshoot

Measured on 2026-12-03, not reproduced by CI. Same window (2023-06-11 to 2024-06-10), same default parameters, same pair and pools as
the B05 results above. Nothing after 2024-06-10 was loaded.

### The decision funnel

Every 4h decision (one pair at one decision time) now gets exactly one reason in the run summary (`funnel`): the gate that stopped it,
or `entered`. `v1_rules.decide_cycle` names the reason and `decision_funnel.py` counts it, in total and by month. The reasons follow the
code path, in this order:

| Reason | Meaning |
|---|---|
| `no_price` | The framework had no price for the pair at T |
| `position_open` | The pair has a position; V1 only manages its stop |
| `no_indicator_row` | No indicator row, or no curve, at T |
| `no_demand_zone` | No active 4h demand zone |
| `curve_unknown` | Table Wait: no fresh weekly supply above price or no fresh weekly demand below it (spec section 6) |
| `trend_unknown` | Table Wait: the daily trend is unknown |
| `curve_high` | Table Wait: High in the curve, where demand is never bought |
| `equilibrium_downtrend` | Table Wait: Equilibrium with a downtrend |
| `no_trigger` | No demand zone's entry trigger fired |
| `zone_already_traded` | The zone that triggered was bought before |
| `no_opposing_supply` | Score under the minimum with no fresh 4h supply zone above the zone (the opposing-zone filter: the profit zone scores 0, so the other three enhancers give at most 7 against 8) |
| `score_below_minimum` | Score under the minimum with an opposing zone |
| `partial_data` | A bar the decision rests on was built from partial data |
| `fill_at_or_below_stop`, `no_size` | The signal could not be planned at the price at T |
| `entered` | A trade was opened |

When several zones trigger, the decision takes the reason of the zone that got furthest. The cost model is not a gate: a trade it
cannot price is still taken and counted in `unpriced`. A test checks that the reasons add up to the decisions, in total and by month,
and that every decision of a long synthetic run has exactly one reason.

**The funnel only observes.** A frozen copy of the B05 screen in `tests/test_decision_funnel.py` gives the same signals as the new
one on synthetic data, and the rerun with the funnel (ledger `strategies/supply_demand_v1/trials/b05a-decision-funnel.jsonl`,
lines 1 and 2, code commit `5ee7ca4`) wrote trade logs byte-for-byte equal to B05's (sha256 `f5802c24...` limit, `5cab535e...`
confirmation; a unit test compares the two ledgers). No trade and no number of the B05 results changed. The rerun's files are
`docs/results/b05/b05a-decision-funnel-20261203T082331Z-*`; the B05 files are kept.

Funnel, emulated limit entry (2,190 decisions, 23 entries):

| Month | `position_open` | `curve_unknown` | `curve_high` | `equilibrium_downtrend` | `no_trigger` | `zone_already_traded` | `score_below_minimum` | `entered` | Decisions |
|---|---|---|---|---|---|---|---|---|---|
| 2023-06 | 42 | 0 | 56 | 0 | 17 | 0 | 3 | 2 | 120 |
| 2023-07 | 105 | 0 | 11 | 0 | 55 | 0 | 9 | 6 | 186 |
| 2023-08 | 61 | 0 | 22 | 11 | 65 | 2 | 22 | 3 | 186 |
| 2023-09 | 0 | 0 | 180 | 0 | 0 | 0 | 0 | 0 | 180 |
| 2023-10 | 52 | 0 | 67 | 0 | 50 | 0 | 16 | 1 | 186 |
| 2023-11 | 138 | 0 | 30 | 0 | 11 | 0 | 0 | 1 | 180 |
| 2023-12 | 108 | 0 | 0 | 0 | 61 | 0 | 13 | 4 | 186 |
| 2024-01 | 54 | 0 | 8 | 36 | 68 | 0 | 17 | 3 | 186 |
| 2024-02 | 106 | 0 | 3 | 18 | 41 | 0 | 3 | 3 | 174 |
| 2024-03 | 0 | 84 | 102 | 0 | 0 | 0 | 0 | 0 | 186 |
| 2024-04 | 0 | 180 | 0 | 0 | 0 | 0 | 0 | 0 | 180 |
| 2024-05 | 0 | 102 | 84 | 0 | 0 | 0 | 0 | 0 | 186 |
| 2024-06 | 0 | 54 | 0 | 0 | 0 | 0 | 0 | 0 | 54 |
| **Total** | **666** | **420** | **563** | **65** | **368** | **2** | **83** | **23** | **2,190** |

Confirmation entry (2,190 decisions, 22 entries): `position_open` 649, `curve_unknown` 420, `curve_high` 579,
`equilibrium_downtrend` 65, `no_trigger` 414, `zone_already_traded` 2, `score_below_minimum` 39, `entered` 22. From March 2024 on its
months are the same as the limit table's. Every other reason (`no_price`, `no_indicator_row`, `no_demand_zone`, `trend_unknown`,
`no_opposing_supply`, `partial_data`, `fill_at_or_below_stop`, `no_size`) is 0 in both modes. The opposing-zone filter removed no
setup in this window: every zone that triggered and scored under 8 had a fresh supply zone above it.

### Why no trade opened after February 2024: the rules, not a defect

The last position closed on 2024-02-29 (in both modes). From 2024-03-01 to the end of the window, all 606 decisions in each mode
(186 + 180 + 186 + 54) are a Wait from the decision table: `curve_high` 186 and `curve_unknown` 420. No position was open, every row
had demand zones (33 to 34 fresh ones on average each month), no price was missing and no flag was stuck. The weekly curve explains it
(indicator rows of the run; prices are Binance 4h closes):

- Until 2024-02-28 the curve read the 2021 weekly supply zone (proximal 3,828.27, base week 2021-11-08) above price and the weekly
  demand zone at 2,289.79 below it. Its upper third starts at 3,315.44. ETH rose through it on 2024-02-28 (price 3,348.39): **High
  in the curve**, where the table never buys demand.
- In the week of 2024-03-11 price traded into that supply zone (high 4,093.92 on 2024-03-12). From the next decision after that weekly bar
  closed (2024-03-17 20:00) the zone counts a visit and is no longer fresh. No other fresh weekly supply zone was above price, so the
  curve is **unknown** (spec section 6: no fallback to a zone that is not fresh), which is Wait.
- On 2024-05-12 a new weekly supply zone (proximal 3,136.41, base week 2024-04-01) became the nearest fresh supply above price. With
  demand at 2,289.79 the range's upper third starts at 2,854.20; May's lowest 4h close was 2,869.71, so the curve read **High**
  until price traded into the new zone in the week of 2024-05-20 and it, too, stopped being fresh (**unknown** again from 2024-05-26).

So a long-only variant waited through the rally to new highs because the spec's curve has no fresh supply to measure against, or puts
price in the top third. That is the rules working as written. No fix and no defect rerun was made. Whether a curve with no supply
above price should read High (the practitioner's "price discovery") instead of unknown is a question for the rulebook, not a bug;
both readings give Wait for a demand zone. The same rule kept September 2023 out (180 `curve_high`): the nearest fresh weekly demand
below price was a 2018 zone at 124.50, so price sat in the top third of a range of 124.50 to 1,830.28. These are facts for the B07
walk-forward and the B08 report: in a long trend the variant can stop trading for months.

### The stop overshoot: 15-minute checks, not gaps

`stop_overshoot.py` takes each exit at the initial stop (12 per mode) and finds the 15m candle whose open triggered it. Overshoot is
the stop minus the fill, in R (so a stop exit's gross R is -1 minus the overshoot). Output:
`docs/results/b05/b05a-stop-overshoot.csv` (one row per stop exit) and `.json` (the summaries).

| | Emulated limit | Confirmation |
|---|---|---|
| Stop exits | 12 | 12 |
| Overshoot above 0.05R (exit worse than -1.05R) | 10 | 10 |
| Overshoot, min / median / mean / max (R) | 0.029 / 0.241 / 0.492 / 2.284 | 0.029 / 0.290 / 0.364 / 1.176 |
| Trigger candle equals the logged exit time | 12 | 12 |
| 15m candles missing just before the trigger | 0 in all 12 | 0 in all 12 |
| The candle before traded through the stop (low at or under it, open above it) | 12 | 12 |
| **Sensitivity**: overshoot at the first 1m open under the stop, median / mean (R) | 0.067 / 0.282 | 0.107 / 0.199 |
| **Sensitivity**: total overshoot, 15m to 1m (R) | 5.90 to 3.39 | 4.37 to 2.38 |
| **Sensitivity**: share of the overshoot that the 1m check removes | 42.6% | 45.5% |
| **Sensitivity**: exits still worse than -1.05R at 1m | 6 | 7 |

- **None of the overshoot comes from gaps in the 15m series.** No trigger candle followed a missing 15m candle. In every case price
  went through the stop inside the previous 15m candle, and the fill waited for the next open.
- **About 43% to 45% of it comes from checking only every 15 minutes.** On the same pool's 1m candles (the data set has 1m and 5m
  candles for the proxy pool), filling at the first 1m open at or under the stop cuts the mean stop exit from -1.49R to -1.28R
  (limit) and from -1.36R to -1.20R (confirmation).
- **The rest is real price movement through the stop between two 1m opens.** No 1m candle was missing before any 1m fill. The worst
  case (limit, entry 2023-07-20 16:00) had a stop 0.50% under entry, and price fell from above the stop to 1.97R under it within one
  minute; a tight stop on a 4h zone turns a small move into a large R.
- At 1m the overshoot is larger than at 15m for 2 limit and 3 confirmation exits: a 1m open dipped under the stop and price recovered
  by the next 15m open.

The sensitivity is not a backtest and is not in the trial ledger: it re-prices only these 24 exits. It does not find trades that
exited at the target or at breakeven but whose price touched a 1m open under the stop earlier; with a 1m check some of those would have
been stop exits too, so it understates what a finer check would cost on winners. The stop rule is unchanged.

### Reviewer notes from B05 closed here

- The count of setups removed by the opposing-zone filter is in the output: `no_opposing_supply`, in the funnel and in `skipped`
  (0 in this window). The B05 summaries counted those setups under `score_below_minimum`; in this window the two are the same, because
  every low score had an opposing zone.
- `pool_fee_bps` in `v1_backtest.py` is annotated as returning `(fee in basis points, pair id)`, which is what it returns.

Run the overshoot analysis from the repository root (needs the framework environment and the key in the environment):

```shell
TRADING_STRATEGY_API_KEY=<your key> .venv/bin/python -m strategies.supply_demand_v1.stop_overshoot \
  --trades docs/results/b05/b05a-decision-funnel-20261203T082331Z-limit-trades.csv \
           docs/results/b05/b05a-decision-funnel-20261203T082331Z-confirmation-trades.csv \
  --out docs/results/b05/b05a-stop-overshoot.csv
```
