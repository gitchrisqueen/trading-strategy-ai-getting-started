# Multi-timeframe indicators for variant V1 (task B04)

The indicator layer gives the supply/demand rules of variant V1 (weekly curve, daily trend, 4h zones, 4h decision cycle; plan
section 4 in `docs/plans/supply-demand-dex-backtest-plan.md`) their inputs at each decision time, built from closed bars only.
Nothing here is a trade rule or a result: `decide_trades` for V1 is task B05.

| File | What it holds | Needs the framework |
|---|---|---|
| `strategies/supply_demand_v1/mtf_indicators.py` | Resampling, closed-bar alignment, zones, curve and trend per decision time | No |
| `strategies/supply_demand_v1/framework_indicators.py` | `create_indicators`, `create_trading_universe` and the rows the framework reads | Only `create_indicators` and `create_trading_universe` |
| `tests/test_mtf_indicators.py`, `tests/test_framework_indicators.py` | No-lookahead and alignment tests (run by the `unit-tests` check) | No |
| `scripts/sd_v1_indicator_load_proof.py` | Loads the indicators in `run_backtest_inline` for both pairs and cross-checks Binance against DEX candles | Yes |

## Timeframes and boundaries

The layer builds three series from 4h (or 1h) candles: 4h bars for the zones, daily bars for the trend and weekly bars for the curve.
These boundary rules are implementation choices, not rules of the strategy source:

- Candle timestamps are open times in UTC. A candle that opens at t closes at t plus its timeframe.
- A day is a UTC calendar day.
- A week starts on Monday 00:00 UTC (ISO weeks, the same start as Binance's weekly candles).
- 4h bars start at 00:00, 04:00, ..., 20:00 UTC.

A higher-timeframe bar takes the open of its first candle, the high and low over its candles, the close of its last candle and the
summed volume.

## The closed-bar rule

At decision time T, a bar of any timeframe is read only when its close time is at or before T. The bar that contains T is still
forming and is never read. This is the plan's "shift each higher-timeframe series by one bar". Examples: at Wednesday 12:00 UTC the
trend reads Tuesday's daily bar and the curve reads the week that ended on the Monday before; at Monday 00:00 the week that just ended
becomes visible.

The current price at T is the close of the last base candle that has closed by T (spec section 12 item 6). The layer always passes it to
the curve, so the curve never falls back to the close of a weekly bar (which would be the forming week's close, a lookahead, if that bar
had not closed).

The trend is `trend_direction_itf` on the daily bars. It finds its pivots and confirms them with the same `pivot_len`, the strategy
parameter, so the two cannot differ. The layer does not call `classify_trend`, which trusts the pivot list its caller passes.

## Gaps

Missing candles are not filled. A higher-timeframe bar is built from the candles that exist inside it, and a bar with none does not
exist; its neighbours become adjacent bars for the rule functions. Each bar records how many candles it had (`candles`, `expected`,
`complete`). During a gap the price stays the last close before it. On the DEX pools this concerns 5 (WETH/USDC) and 23 (WBTC/USDC)
4h gaps (`docs/data-coverage.md`).

## What each indicator means

At each decision time, per pair:

| Value | Meaning |
|---|---|
| `price` | Close of the last closed base candle |
| `zones` | Every active 4h zone, supply and demand (not invalidated), with its lines, base, leg-out, ATR at the base and its visits (`freshness_touches`). V1 trades the demand zones; the supply zones stay because the curve and the opposing-zone target need them. |
| `curve` | `high`, `equilibrium`, `low` or `unknown`: price between the nearest fresh weekly supply and demand proximal lines (spec section 6). `unknown` without both. |
| `curve_supply_proximal`, `curve_demand_proximal` | The weekly lines the curve used |
| `trend` | `up`, `down`, `sideways` or `unknown` from the last two confirmed daily pivot highs and lows (spec section 7) |
| `demand_zones`, `supply_zones`, `fresh_demand_zones`, `fresh_supply_zones` | Counts of active 4h zones, and of those with no visit yet |

The rule functions are the B02 functions in `strategy_core.py`. Zones as of each 4h bar come from `ZoneTimeline`, which scans the series
once and gives, at every bar, the same zones as `find_active_zones` would as of that bar; a test checks this field by field at every bar.

## In the framework

`create_indicators` registers one per-pair OHLCV indicator, `sd_mtf`. The framework indexes it by candle open time and, at a decision
cycle stamped ts, `get_indicator_value` reads the row at ts minus one candle. So the row at open time k holds the indicators as of k plus
one candle, and the decision at ts sees the indicators as of ts. The `zones` column is a JSON string; read it with
`get_indicator_value("sd_mtf", column="zones", pair=pair, na_conversion=False)` and `zones_from_json`.

Zones come from the pool's own candles by default. Set the strategy parameter `zone_candles_path` to a parquet file of 4h candles (a
`{base}` placeholder becomes the pair's base token symbol) to build every value from those candles instead, for example Binance spot
ETHUSDT for WETH/USDC as the plan proposes for longer history.

## Run the load proof

Needs the framework environment (`docs/environment.md`) and an API key in the environment, never in a file. From the repository root:

```shell
TRADING_STRATEGY_API_KEY=<your key> \
BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python scripts/sd_v1_indicator_load_proof.py --out-dir "$(mktemp -d)"
```

It runs `run_backtest_inline` for WETH/USDC and WBTC/USDC twice (zones from the pools, then from Binance), with a `decide_trades` that
reads the indicators of both pairs every cycle and places no trades, and prints what it read. Then it compares Binance-built and
DEX-built indicators on the same decision times. The default window is 2022-11-01 to 2025-11-30. The script refuses an end date inside
the last 12 months, the plan's final holdout.

`--out-dir` gets the Binance candle files and the framework's indicator cache (`indicators-dex/`, `indicators-binance/`). The script
empties both cache folders at the start of each run, so a run after a code or data change always recomputes. Use a private folder,
such as the `mktemp -d` above, not a fixed path in a shared directory. With the data already cached, one full run took 492 seconds (about 8
minutes) on a busy 8-core machine on 2026-12-03 (a first run also downloads the DEX and Binance candles); each of the two backtests prints its
summary when it finishes.
