"""Load proof for the V1 multi-timeframe indicators in run_backtest_inline (task B04)

Runs ``run_backtest_inline`` on the variant V1 universe (WETH/USDC and WBTC/USDC, Uniswap v3
0.05%, Arbitrum, 4h) with ``create_indicators`` from
``strategies/supply_demand_v1/framework_indicators.py`` and a ``decide_trades`` that reads the
indicators for both pairs on every cycle and places no trades. It runs twice: zones built from
the pools' own candles, and zones built from Binance spot ETHUSDT and BTCUSDT candles. Then it
cross-checks the two sources on the same decision times.

It prints counts only. It places no trades and reports no strategy result.

Needs the framework environment (docs/environment.md) and a Trading Strategy API key in the
environment as TRADING_STRATEGY_API_KEY; never put the key in a file. Binance must be reached
through BASE_BINANCE_API_URL where api.binance.com is blocked. Run from the repository root:

    TRADING_STRATEGY_API_KEY=<your key> BASE_BINANCE_API_URL=https://data-api.binance.vision \\
        .venv/bin/python scripts/sd_v1_indicator_load_proof.py --out-dir "$(mktemp -d)"

The window must end at least 12 months before today: the last 12 months are the plan's final
holdout (plan section 5) and nothing reads them here.
"""

from __future__ import annotations

import argparse
import datetime
import os
import shutil
import sys
import warnings
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from strategies.supply_demand_v1.framework_indicators import (  # noqa: E402
    INDICATOR_NAME,
    create_indicators,
    create_trading_universe,
    sd_mtf_frame,
    zones_from_json,
)

# Binance spot symbol whose candles stand in for each DEX pair's base token (plan section 4)
BINANCE_SYMBOL = {"WETH": "ETHUSDT", "WBTC": "BTCUSDT"}
HOLDOUT = pd.Timedelta(365, unit="D")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--start", default="2022-11-01", help="first decision cycle (UTC date)")
    parser.add_argument("--end", default="2025-11-30", help="last decision cycle (UTC date)")
    parser.add_argument("--history-start", default="2017-08-01",
                        help="first candle loaded; earlier candles feed the weekly curve")
    parser.add_argument("--cross-check-start", default="2022-01-01",
                        help="first decision time of the Binance-versus-DEX cross-check")
    parser.add_argument("--out-dir", required=True, help="folder for the Binance candle files")
    return parser.parse_args()


def check_window(start: pd.Timestamp, end: pd.Timestamp):
    today = pd.Timestamp(datetime.datetime.now(datetime.UTC).date())
    if end > today - HOLDOUT:
        raise SystemExit(f"--end {end.date()} is inside the last 12 months (the holdout): end on or before "
                         f"{(today - HOLDOUT).date()}")
    if start >= end:
        raise SystemExit("--start must be before --end")


def load_binance(out_dir: Path, start, end) -> dict:
    """Binance 4h candles per DEX base symbol, written to <out_dir>/<base>.parquet."""
    from tradingstrategy.timebucket import TimeBucket
    from tradeexecutor.utils.binance import create_binance_universe

    universe = create_binance_universe(list(BINANCE_SYMBOL.values()), candle_time_bucket=TimeBucket.h4,
                                       start_at=start.to_pydatetime(), end_at=end.to_pydatetime())
    df = universe.data_universe.candles.df.reset_index(drop=True)
    frames = {}
    for base, symbol in BINANCE_SYMBOL.items():
        rows = df[df.base_token_symbol == symbol.removesuffix("USDT")]
        frame = rows.set_index("timestamp")[["open", "high", "low", "close", "volume"]].sort_index()
        frame = frame[frame.index < end]
        frame.to_parquet(out_dir / f"{base}.parquet")
        frames[base] = frame
    return frames


def run(universe, client, parameters_class, start, end, label, storage_dir: Path):
    from tradeexecutor.backtest.backtest_runner import run_backtest_inline
    from tradeexecutor.strategy.pandas_trader.indicator import DiskIndicatorStorage
    from tradeexecutor.strategy.parameters import StrategyParameters

    # The framework keys its indicator cache on the universe and the parameter values, not on
    # this repository's code or on the contents of a candle file. Empty the folder first, so
    # every run recomputes its indicators and never reads a file an earlier run left behind.
    if storage_dir.exists():
        shutil.rmtree(storage_dir)
    storage_dir.mkdir(parents=True)
    reads = defaultdict(list)

    def decide_trades(input):
        for pair in input.strategy_universe.iterate_pairs():
            base = pair.base.token_symbol
            row = {column: input.indicators.get_indicator_value(INDICATOR_NAME, column=column, pair=pair,
                                                                 na_conversion=False)
                   for column in ("price", "curve", "trend", "zones")}
            reads[base].append((input.timestamp, row))
        return []

    result = run_backtest_inline(
        name=f"sd-v1-indicator-load-{label}",
        engine_version="0.5",
        decide_trades=decide_trades,
        create_indicators=create_indicators,
        client=client,
        universe=universe,
        parameters=StrategyParameters.from_class(parameters_class),
        start_at=start.to_pydatetime(),
        end_at=end.to_pydatetime(),
        max_workers=1,
        # Emptied above: a fresh cache per run, under --out-dir
        indicator_storage=DiskIndicatorStorage(storage_dir, universe_key=universe.get_cache_key()),
    )
    trades = len(list(result.state.portfolio.get_all_trades()))
    print(f"\n== {label}: run_backtest_inline finished, trades placed: {trades}")
    for base, rows in sorted(reads.items()):
        known = [r for _, r in rows if r["curve"] is not None]
        curve = Counter(r["curve"] for r in known)
        trend = Counter(r["trend"] for r in known)
        zones = [zones_from_json(r["zones"]) for r in known]
        demand = sum(1 for zs in zones for z in zs if z["zone_type"] == "demand")
        supply = sum(1 for zs in zones for z in zs if z["zone_type"] == "supply")
        print(f"{base}/USDC: cycles {len(rows)}, cycles with a row {len(known)}, "
              f"first {rows[0][0]}, last {rows[-1][0]}")
        print(f"    curve {dict(curve)}")
        print(f"    trend {dict(trend)}")
        print(f"    active 4h zones per cycle, mean: demand {demand / max(len(known), 1):.1f}, "
              f"supply {supply / max(len(known), 1):.1f}")
    return reads, trades


def cross_check(dex_candles: dict, binance: dict, start, end):
    """Curve and trend agreement between Binance-built and DEX-built indicators, same times."""
    print("\n== Cross-check: Binance-built versus DEX-built indicators")
    for base in sorted(dex_candles):
        dex = dex_candles[base]
        b = binance[base]
        rows_dex = sd_mtf_frame(dex.open, dex.high, dex.low, dex.close)
        rows_bin = sd_mtf_frame(b.open, b.high, b.low, b.close)
        first = max(pd.Timestamp(start), dex.index[0] + pd.Timedelta(days=60))
        common = rows_dex.index.intersection(rows_bin.index)
        common = common[(common >= first) & (common < end)]
        if len(common) == 0:
            print(f"{base}/USDC: no decision time where both DEX and Binance rows exist from {first} "
                  f"to {end}; check --cross-check-start and the Binance files")
            continue
        d, n = rows_dex.loc[common], rows_bin.loc[common]
        both_curve = (d.curve != "unknown") & (n.curve != "unknown")
        both_trend = (d.trend != "unknown") & (n.trend != "unknown")
        price_gap = ((d.price - n.price).abs() / n.price)
        print(f"{base}/USDC vs {BINANCE_SYMBOL[base]}: {len(common)} decision times, "
              f"{common[0]} to {common[-1]}")
        print(f"    close difference |DEX - Binance| / Binance: median {price_gap.median():.4%}, "
              f"95th percentile {price_gap.quantile(0.95):.4%}, max {price_gap.max():.2%}")
        print(f"    trend agrees {(d.trend == n.trend)[both_trend].mean():.1%} of {int(both_trend.sum())} times "
              f"both are known; known on DEX {(d.trend != 'unknown').mean():.1%}, "
              f"on Binance {(n.trend != 'unknown').mean():.1%}")
        print(f"    curve agrees {(d.curve == n.curve)[both_curve].mean():.1%} of {int(both_curve.sum())} times "
              f"both are known; known on DEX {(d.curve != 'unknown').mean():.1%}, "
              f"on Binance {(n.curve != 'unknown').mean():.1%}")
        print(f"    active 4h zones per time, mean: DEX {(d.demand_zones + d.supply_zones).mean():.1f}, "
              f"Binance {(n.demand_zones + n.supply_zones).mean():.1f}")


def main():
    args = parse_args()
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    check_window(start, end)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    warnings.simplefilter("ignore", FutureWarning)
    warnings.simplefilter("ignore", DeprecationWarning)

    from tradingstrategy.client import Client
    from tradeexecutor.strategy.cycle import CycleDuration
    from tradeexecutor.strategy.execution_context import notebook_execution_context
    from tradeexecutor.strategy.universe_model import UniverseOptions

    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment.")
    cache_path = Path(os.environ["TS_CACHE_PATH"]) if os.environ.get("TS_CACHE_PATH") else None
    client = Client.create_live_client(api_key=api_key, cache_path=cache_path, settings_path=None)
    del api_key

    history_start = pd.Timestamp(args.history_start)
    # Candles up to the last decision cycle only: nothing after --end is loaded
    options = UniverseOptions(start_at=history_start.to_pydatetime(), end_at=end.to_pydatetime())
    universe = create_trading_universe(None, client, notebook_execution_context, options)
    candles = universe.data_universe.candles.df
    print("Universe pairs:", [p.get_ticker() for p in universe.iterate_pairs()])
    print("4h candle rows:", len(candles), "last candle:", candles.timestamp.max())

    dex_candles = {}
    for pair in universe.iterate_pairs():
        rows = candles[candles.pair_id == pair.internal_id]
        dex_candles[pair.base.token_symbol] = rows.set_index("timestamp")[["open", "high", "low", "close"]].sort_index()

    binance = load_binance(out_dir, history_start, end)
    for base, frame in binance.items():
        print(f"Binance {BINANCE_SYMBOL[base]}: {len(frame)} 4h candles, {frame.index[0]} to {frame.index[-1]}")

    class DexZones:
        cycle_duration = CycleDuration.cycle_4h
        initial_cash = 10_000
        base_timeframe = "4h"

    class BinanceZones(DexZones):
        zone_candles_path = str(out_dir / "{base}.parquet")

    print(f"\nDecision window {start.date()} to {end.date()} (ends at least 12 months before today)")
    run(universe, client, DexZones, start, end, "zones from the DEX pools", out_dir / "indicators-dex")
    run(universe, client, BinanceZones, start, end, "zones from Binance spot", out_dir / "indicators-binance")
    cross_check(dex_candles, binance, pd.Timestamp(args.cross_check_start), end)


if __name__ == "__main__":
    main()
