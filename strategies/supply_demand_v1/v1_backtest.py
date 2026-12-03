"""V1 backtest through run_backtest_inline, with a trade log and a trial ledger line (task B05)

Variant V1 (docs/plans/supply-demand-dex-backtest-plan.md, section 4): long-only demand zones,
4h zones, weekly curve, daily trend, 4h decision cycle, stops and targets checked on 15m candles.
The rules are in ``v1_rules`` (pure, unit tested); this module wires them into the Trading Strategy
framework and writes the results. See docs/v1-trades.md.

Where each input comes from, per pool in ``V1Pool``:

- Signals (zones, curve, trend, the confirmation bar, ATR) from Binance spot candles
  (``signal_symbol``), through ``create_indicators`` with ``zone_candles_path``.
- Execution (fill prices, the 15m stop and target checks, the emulated-limit touch, MAE and MFE)
  from the ``price_pool`` candles. The pinned framework cannot trade the native-USDC WETH pool
  as long WETH (the data set lists it as base USDC, quote WETH, and ``open_spot`` fails on it:
  docs/v1-trades.md), so the default execution pool is the USDC.e WETH/USDC 0.05% pool, a proxy.
- Costs from the B03 model (``dex_cost_model``) with the ``cost_pool``'s fee and daily TVL: the
  native-USDC pool.

Needs the framework environment (docs/environment.md) and TRADING_STRATEGY_API_KEY in the
environment (never in a file). Run from the repository root:

    TRADING_STRATEGY_API_KEY=<key> BASE_BINANCE_API_URL=https://data-api.binance.vision \\
        .venv/bin/python -m strategies.supply_demand_v1.v1_backtest --out-dir "$(mktemp -d)" \\
        --entry-mode both --purpose "<why this run>"
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import warnings
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from . import decision_funnel, holdout, trial_ledger, v1_rules as rules
from .dex_cost_model import (
    BreakEven,
    DexCostModel,
    DexCostParams,
    LiquiditySeries,
    LiquidityUnavailable,
    TradeCosts,
    break_even_for_trades,
)
from .framework_indicators import INDICATOR_NAME, _parameters, create_indicators, zones_from_json
from .strategy_core import SupplyDemandParameters
from .types import EntryMode

REPO = Path(__file__).resolve().parents[2]
DEFAULT_LEDGER_DIR = Path(__file__).resolve().parent / "trials"
DEFAULT_LOG_DIR = REPO / "docs" / "results" / "b05"
HOLDOUT = pd.Timedelta(365, unit="D")
FAMILY = "v1-long-demand"
TVL_FLOOR_USD = 1_000.0  # samples under this are a pool that has not launched (B03a survey rule)
ROW_COLUMNS = ("price", "curve", "trend", "zones", "atr", "bar_time", "bar_open", "bar_high", "bar_low",
               "bar_close", "prev_bar_close", "curve_partial", "trend_partial")


@dataclass(frozen=True)
class V1Pool:
    """One pair V1 trades: where its signals, its fills and its costs come from."""
    name: str
    chain: str
    exchange: str
    price_pool: str  # pool contract whose candles price fills and stop checks
    cost_pool: str  # pool contract whose fee and TVL the cost model reads
    signal_symbol: str  # Binance spot symbol for zones, curve and trend
    base: str
    execution_note: str


# The only default pair (issue #48, venue decision). Pool contracts on Arbitrum.
DEFAULT_POOLS = (
    V1Pool(
        name="WETH/USDC 0.05% Arbitrum",
        chain="arbitrum",
        exchange="uniswap-v3",
        price_pool="0xc31e54c7a869b9fcbecc14363cf510d1c41fa443",  # WETH/USDC.e 0.05%, the proxy
        cost_pool="0xc6962004f452be9203591991d15f6b388e09e8d0",  # WETH/native USDC 0.05%
        signal_symbol="ETHUSDT",
        base="WETH",
        execution_note="fills and stops on the USDC.e pool (proxy); costs from the native-USDC pool",
    ),
)

V1_DEFAULTS = SupplyDemandParameters(long_only=True)


def parameters_class(entry_mode: EntryMode, zone_candles_path: str, initial_cash: float,
                     overrides: Optional[Dict[str, Any]] = None):
    """The StrategyParameters class for one run: V1 defaults plus overrides."""
    from tradeexecutor.strategy.cycle import CycleDuration

    values = {f.name: getattr(V1_DEFAULTS, f.name) for f in dataclasses.fields(SupplyDemandParameters)}
    values.update(overrides or {})
    values["entry_mode"] = EntryMode(entry_mode).value
    attrs = {k: (v.value if hasattr(v, "value") else v) for k, v in values.items()}
    attrs.update(cycle_duration=CycleDuration.cycle_4h, initial_cash=initial_cash, base_timeframe="4h",
                 zone_candles_path=zone_candles_path)
    return type("V1Parameters", (), attrs), values


def rule_parameters(parameters) -> SupplyDemandParameters:
    """The rule parameters from the framework's StrategyParameters (a dict)."""
    known = {f.name for f in dataclasses.fields(SupplyDemandParameters)}
    return _parameters({k: parameters[k] for k in known if k in parameters})


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def pair_rows(client, pools: Sequence[V1Pool]) -> pd.DataFrame:
    """The data set's pair rows for each pool's ``price_pool``, found by contract address."""
    df = client.fetch_pair_universe().to_pandas()
    rows = df[df.address.str.lower().isin([p.price_pool for p in pools])]
    missing = {p.price_pool for p in pools} - set(rows.address.str.lower())
    if missing:
        raise SystemExit(f"pools not in the data set: {sorted(missing)}")
    return rows


def pool_fee_bps(client, address: str) -> Tuple[float, int]:
    """(fee in basis points, pair id) of the cost pool, found once by contract address."""
    df = client.fetch_pair_universe().to_pandas()
    row = df[df.address.str.lower() == address]
    if len(row) != 1:
        raise SystemExit(f"cost pool {address} not found once in the data set")
    return float(row.iloc[0]["fee"]), int(row.iloc[0]["pair_id"])


def load_universe(client, pools: Sequence[V1Pool], start: pd.Timestamp, end: pd.Timestamp,
                  drop_end_candles: bool = False):
    """4h candles and 15m stop candles of the execution pools, from ``start`` to ``end`` only.

    Refuses a window that touches the final holdout before it loads anything, and refuses loaded candles that
    reach it (``holdout``). The data client returns the candles that open at ``end`` too; with
    ``drop_end_candles`` they are dropped before the universe is built (the walk-forward runner, task B07, whose
    last fold ends at the holdout start). The backtest itself never decides at ``end``."""
    holdout.check_window(start, end, "universe window")
    from tradingstrategy.timebucket import TimeBucket
    from tradeexecutor.strategy.execution_context import notebook_execution_context
    from tradeexecutor.strategy.trading_strategy_universe import TradingStrategyUniverse, load_partial_data
    from tradeexecutor.strategy.universe_model import UniverseOptions

    options = UniverseOptions(start_at=start.to_pydatetime(), end_at=end.to_pydatetime())
    dataset = load_partial_data(client, execution_context=notebook_execution_context, time_bucket=TimeBucket.h4,
                                pairs=pair_rows(client, pools), universe_options=options,
                                stop_loss_time_bucket=TimeBucket.m15, start_at=options.start_at,
                                end_at=options.end_at)
    if drop_end_candles:
        for name in ("candles", "backtest_stop_loss_candles"):
            frame = getattr(dataset, name)
            setattr(dataset, name, frame[pd.to_datetime(frame["timestamp"]) < end])
    universe = TradingStrategyUniverse.create_from_dataset(dataset, reserve_asset="USDC")
    holdout.check_times(universe.data_universe.candles.df["timestamp"], "4h candles")
    holdout.check_times(universe.backtest_stop_loss_candles.df["timestamp"], "15m candles")
    for pair in universe.iterate_pairs():
        if pair.pool_address.lower() not in {p.price_pool for p in pools}:
            raise SystemExit(f"universe holds an unexpected pool {pair.pool_address}")
        if pair.base.token_symbol not in {p.base for p in pools}:
            raise SystemExit(f"pool {pair.pool_address} has base {pair.base.token_symbol}, "
                             "not one of the pools' base tokens")
    return universe


def load_signal_candles(pools: Sequence[V1Pool], out_dir: Path, history_start: pd.Timestamp, end: pd.Timestamp):
    """Binance 4h candles per pool, closed by ``end``, written to <out_dir>/<base>.parquet."""
    holdout.check_window(history_start, end, "signal candle window")
    from tradingstrategy.timebucket import TimeBucket
    from tradeexecutor.utils.binance import create_binance_universe

    symbols = sorted({p.signal_symbol for p in pools})
    universe = create_binance_universe(symbols, candle_time_bucket=TimeBucket.h4,
                                       start_at=history_start.to_pydatetime(), end_at=end.to_pydatetime())
    df = universe.data_universe.candles.df.reset_index(drop=True)
    out = {}
    for pool in pools:
        rows = df[df.base_token_symbol == pool.signal_symbol.removesuffix("USDT")]
        frame = rows.set_index("timestamp")[["open", "high", "low", "close", "volume"]].sort_index()
        frame = frame[frame.index + pd.Timedelta(hours=4) <= end]
        holdout.check_times(frame.index, f"{pool.signal_symbol} signal candles")
        frame.to_parquet(out_dir / f"{pool.base}.parquet")
        out[pool.base] = frame
    return out


def load_liquidity(client, pair_id: int, end: pd.Timestamp) -> LiquiditySeries:
    """Daily TVL of the cost pool up to ``end``; samples under $1,000 are dropped (pool not launched)."""
    holdout.check_window(pd.Timestamp("2021-01-01"), end, "TVL window")
    from tradingstrategy.timebucket import TimeBucket
    from tradingstrategy.transport.cache import OHLCVCandleType

    tvl = client.fetch_tvl_by_pair_ids([pair_id], TimeBucket.d1, dt.datetime(2021, 1, 1), end.to_pydatetime(),
                                       query_type=OHLCVCandleType.tvl_v1)
    tvl = tvl.reset_index(drop=True).sort_values("timestamp")
    tvl = tvl[(tvl["close"] >= TVL_FLOOR_USD) & (pd.to_datetime(tvl["timestamp"]) < end)]
    holdout.check_times(tvl["timestamp"], "TVL samples")
    return LiquiditySeries([pd.Timestamp(t).to_pydatetime() for t in tvl["timestamp"]],
                           [float(v) for v in tvl["close"]])


def m15_frames(universe) -> Dict[int, pd.DataFrame]:
    df = universe.backtest_stop_loss_candles.df
    out = {}
    for pair in universe.iterate_pairs():
        rows = df[df.pair_id == pair.internal_id]
        frame = rows.set_index("timestamp")[["open", "high", "low", "close"]].sort_index()
        frame.index = pd.DatetimeIndex(frame.index)
        out[pair.internal_id] = frame[~frame.index.duplicated()]
    return out


# ---------------------------------------------------------------------------
# decide_trades
# ---------------------------------------------------------------------------

@dataclass
class Book:
    """What decide_trades remembers per position, for the trade log (in-process backtest only)."""
    entries: Dict[int, Dict[str, Any]] = dataclasses.field(default_factory=dict)
    traded: Dict[int, set] = dataclasses.field(default_factory=dict)
    skipped: Counter = dataclasses.field(default_factory=Counter)
    cycles: int = 0
    funnel: decision_funnel.Funnel = dataclasses.field(default_factory=decision_funnel.Funnel)


def read_row(indicators, pair) -> Optional[dict]:
    row = {c: indicators.get_indicator_value(INDICATOR_NAME, column=c, pair=pair, na_conversion=False)
           for c in ROW_COLUMNS}
    if row["curve"] is None:
        return None
    row["zones"] = zones_from_json(row["zones"])
    return row


def make_decide_trades(book: Book, m15: Dict[int, pd.DataFrame]):
    def decide_trades(input):
        p = rule_parameters(input.parameters)
        ts = pd.Timestamp(input.timestamp)
        pm = input.get_position_manager()
        portfolio = input.state.portfolio
        trades = []
        book.cycles += 1
        for pair in input.strategy_universe.iterate_pairs():
            candles = m15[pair.internal_id]
            position = pm.get_current_position_for_pair(pair)
            open_pos = None
            if position is not None:
                meta = book.entries[position.position_id]
                open_pos = rules.OpenPosition(meta["entry_time"], meta["entry_mid"], meta["initial_stop"],
                                              position.stop_loss)
            try:
                price = float(input.pricing_model.get_mid_price(ts.to_pydatetime(), pair))
            except Exception:  # no candle within the framework's tolerance: no decision this cycle
                book.skipped["no_price"] += 1
                book.funnel.record(ts, decision_funnel.NO_PRICE)
                continue
            row = read_row(input.indicators, pair)
            decision = rules.decide_cycle(ts, row, candles, price, portfolio.calculate_total_equity(),
                                          portfolio.get_cash(), open_pos, p, book.traded.get(pair.internal_id, set()))
            book.skipped.update(decision.skipped)
            book.funnel.record(ts, decision.reason)
            if decision.new_stop is not None and position is not None:
                pm.update_stop_loss(position, decision.new_stop)
                book.entries[position.position_id]["stop_moves"].append(
                    (ts.isoformat(), decision.stop_reason, decision.new_stop))
            if decision.plan is not None:
                plan, signal = decision.plan, decision.signal
                new = pm.open_spot(pair, plan.notional, stop_loss_pct=plan.stop_loss_pct,
                                   take_profit_pct=plan.take_profit_pct, notes=f"V1 {signal.mode.value}")
                book.traded.setdefault(pair.internal_id, set()).add(rules.zone_key(signal.zone))
                book.entries[new[0].position_id] = {
                    "entry_time": ts, "entry_mid": float(new[0].planned_mid_price), "initial_stop": plan.stop,
                    "plan": plan, "signal": signal, "stop_moves": [], "pair_id": pair.internal_id,
                }
                trades += new
        return trades

    return decide_trades


# ---------------------------------------------------------------------------
# Trade log
# ---------------------------------------------------------------------------

def exit_reason(position, meta) -> str:
    from tradeexecutor.state.trade import TradeType

    if not position.is_closed():
        return rules.EXIT_OPEN
    last = position.get_last_trade()
    if last.trade_type == TradeType.take_profit:
        return rules.EXIT_TARGET
    if last.trade_type == TradeType.stop_loss:
        moves = meta["stop_moves"]
        if moves and moves[-1][1] == "trail":
            return rules.EXIT_TRAIL
        if moves and moves[-1][1] == "breakeven":
            return rules.EXIT_BREAKEVEN
        return rules.EXIT_STOP
    return f"other:{last.trade_type.value}"


def trade_log(state, book: Book, m15: Dict[int, pd.DataFrame], costs: Dict[int, DexCostModel],
              pool_names: Dict[int, str], end: pd.Timestamp, mode: EntryMode) -> List[Dict[str, Any]]:
    out = []
    for position in sorted(state.portfolio.get_all_positions(), key=lambda p: p.position_id):
        meta = book.entries[position.position_id]
        plan, signal = meta["plan"], meta["signal"]
        first = position.get_first_trade()
        entry_mid, stop = meta["entry_mid"], meta["initial_stop"]
        reason = exit_reason(position, meta)
        if position.is_closed():
            last = position.get_last_trade()
            exit_time = pd.Timestamp(last.opened_at)
            exit_mid = float(last.planned_mid_price)
            exit_fill = float(last.executed_price)
            fees = float(first.lp_fees_paid or 0) + float(last.lp_fees_paid or 0)
        else:
            exit_time, exit_mid, exit_fill = end, float(position.last_token_price), None
            fees = float(first.lp_fees_paid or 0)
        lowest, highest = rules.excursion(m15[meta["pair_id"]], meta["entry_time"], exit_time + rules.M15)
        mae, mfe = rules.excursion_r(entry_mid, stop, lowest, highest)
        gross = rules.gross_r(entry_mid, exit_mid, stop)
        distance = (entry_mid - stop) / entry_mid
        row = {
            "pair": pool_names[meta["pair_id"]], "entry_mode": mode.value, "position_id": position.position_id,
            "zone_type": signal.zone["zone_type"], "zone_base_start": signal.zone["base_start_idx"],
            "zone_pattern": signal.zone.get("pattern"), "zone_proximal": signal.zone["proximal"],
            "zone_distal": signal.zone["distal"], "zone_prior_visits": rules.prior_visits(signal.zone),
            **{f"score_{k}": v for k, v in signal.breakdown.items()},
            "entry_time": meta["entry_time"].isoformat(), "entry_price": entry_mid,
            "entry_fill": float(first.executed_price), "initial_stop": stop, "target": plan.target,
            "target_kind": plan.target_kind, "target_r": (plan.target - entry_mid) / (entry_mid - stop),
            "notional_usd": plan.notional, "notional_capped": plan.capped, "risk_usd": plan.risk_usd,
            "stop_distance": distance, "stop_moves": json.dumps(meta["stop_moves"]),
            "exit_time": exit_time.isoformat(), "exit_price": exit_mid, "exit_fill": exit_fill,
            "exit_reason": reason, "gross_r": gross, "mae_r": mae, "mfe_r": mfe,
            "framework_lp_fees_usd": fees,
        }
        forced = reason in rules.FORCED_EXITS
        try:
            parts = rules.round_trip_costs(costs[meta["pair_id"]], meta["entry_time"].to_pydatetime(),
                                           exit_time.to_pydatetime(), plan.notional, forced)
            row.update({f"cost_{k}_usd": v * plan.notional for k, v in parts.items() if k != "total"})
            row["cost_total_fraction"] = parts["total"]
            for m in (0, 1, 2):
                row[f"net_r_{m}x"] = rules.net_r(gross, m * parts["total"], distance)
            row["c_win"] = rules.round_trip_costs(costs[meta["pair_id"]], meta["entry_time"].to_pydatetime(),
                                                  exit_time.to_pydatetime(), plan.notional, False)["total"] / distance
            row["c_loss"] = rules.round_trip_costs(costs[meta["pair_id"]], meta["entry_time"].to_pydatetime(),
                                                   exit_time.to_pydatetime(), plan.notional, True)["total"] / distance
            row["unpriced_reason"] = ""
        except LiquidityUnavailable as e:
            for m in (0, 1, 2):
                row[f"net_r_{m}x"] = None
            row["unpriced_reason"] = f"LiquidityUnavailable: {e}"
        out.append(row)
    return out


def run_summary(log: List[Dict[str, Any]], start: pd.Timestamp, end: pd.Timestamp) -> Dict[str, Any]:
    summary = rules.summarise(log, (end - start) / pd.Timedelta(days=1))
    priced = [t for t in log if t["exit_reason"] != rules.EXIT_OPEN and t.get("net_r_1x") is not None]
    if priced:
        target_r = sum(t["target_r"] for t in priced) / len(priced)
        be: BreakEven = break_even_for_trades([TradeCosts(t["c_win"], t["c_loss"]) for t in priced], target_r)
        summary["break_even"] = {"target_r": target_r, "c_win": be.c_win, "c_loss": be.c_loss,
                                 "p_break_even_1x": be.p_break_even, "p_gross": be.p_gross}
    else:
        summary["break_even"] = None
    return summary


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------

def git_state() -> Dict[str, Any]:
    def git(*args):
        return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True).stdout

    commit = git("rev-parse", "HEAD").strip()
    changed = [line[3:] for line in git("status", "--porcelain").splitlines()
               if not line[3:].startswith(("strategies/supply_demand_v1/trials/", "docs/results/"))]
    state = {"commit": commit, "dirty": bool(changed)}
    if changed:
        diff = git("diff", "HEAD")
        state.update(changes=len(changed), paths=changed[:50], dirty_sha256=hashlib.sha256(diff.encode()).hexdigest())
    return state


def check_window(start: pd.Timestamp, end: pd.Timestamp):
    """Refuse a window in the last 12 months, or one that touches the fixed holdout start (``holdout``)."""
    holdout.check_window(start, end)
    today = pd.Timestamp(dt.datetime.now(dt.UTC).date())
    if end > today - HOLDOUT:
        raise SystemExit(f"--end {end.date()} is inside the last 12 months (the final holdout)")
    if start >= end:
        raise SystemExit("--start must be before --end")


def run_one(client, universe, pools, signal_dir: Path, out_dir: Path, mode: EntryMode, start, end,
            initial_cash: float, costs, pool_names, overrides=None):
    from tradeexecutor.backtest.backtest_runner import run_backtest_inline
    from tradeexecutor.strategy.pandas_trader.indicator import DiskIndicatorStorage
    from tradeexecutor.strategy.parameters import StrategyParameters

    params_cls, values = parameters_class(mode, str(signal_dir / "{base}.parquet"), initial_cash, overrides)
    storage = out_dir / f"indicators-{mode.value}"
    if storage.exists():
        shutil.rmtree(storage)  # the framework's cache key ignores this repository's code: recompute every run
    storage.mkdir(parents=True)
    book = Book()
    m15 = m15_frames(universe)
    result = run_backtest_inline(
        name=f"sd-v1-{mode.value}", engine_version="0.5", decide_trades=make_decide_trades(book, m15),
        create_indicators=create_indicators, client=client, universe=universe,
        parameters=StrategyParameters.from_class(params_cls), start_at=start.to_pydatetime(),
        end_at=end.to_pydatetime(), max_workers=1,
        indicator_storage=DiskIndicatorStorage(storage, universe_key=universe.get_cache_key()),
    )
    log = trade_log(result.state, book, m15, costs, pool_names, end, mode)
    summary = run_summary(log, start, end)
    summary["skipped"] = dict(book.skipped)
    summary["cycles"] = book.cycles
    summary["funnel"] = book.funnel.summary()
    summary["final_equity"] = result.state.portfolio.calculate_total_equity()
    return log, summary, values


def ledger_params(values: Dict[str, Any], cost_params: DexCostParams, pools) -> Dict[str, Any]:
    out = {k: (v.value if hasattr(v, "value") else v) for k, v in values.items()}
    out["costs"] = dataclasses.asdict(cost_params)
    out["pools"] = [dataclasses.asdict(p) for p in pools]
    out["timeframes"] = {"curve": "1w", "trend": "1d", "zones": "4h", "cycle": "4h", "stops": "15m"}
    return out


def main(argv: Optional[Sequence[str]] = None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", default="2023-06-11")
    ap.add_argument("--end", default="2024-06-10")
    ap.add_argument("--history-start", default="2017-08-01", help="first Binance candle (feeds the weekly curve)")
    ap.add_argument("--entry-mode", choices=("limit", "confirmation", "both"), default="both")
    ap.add_argument("--initial-cash", type=float, default=10_000.0)
    ap.add_argument("--out-dir", required=True, help="private folder for candle files and the indicator cache")
    ap.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="trade logs and summaries (in the repo)")
    ap.add_argument("--ledger-dir", default=str(DEFAULT_LEDGER_DIR))
    ap.add_argument("--writer", default=None, help="ledger file name (default: the branch name)")
    ap.add_argument("--purpose", required=True, help="why this run (no paths, no secrets)")
    ap.add_argument("--allow-dirty", action="store_true", help="run on uncommitted code (recorded)")
    args = ap.parse_args(argv)

    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    check_window(start, end)
    git = git_state()
    if git["dirty"] and not args.allow_dirty:
        raise SystemExit(f"uncommitted changes in {git['paths']}: commit first, or pass --allow-dirty (recorded)")
    writer = args.writer or subprocess.run(["git", "-C", str(REPO), "rev-parse", "--abbrev-ref", "HEAD"],
                                           capture_output=True, text=True, check=True).stdout.strip()
    writer = "".join(c if c.isalnum() or c in "._-" else "-" for c in writer)
    ledger_path = Path(args.ledger_dir) / f"{writer}.jsonl"
    trial_ledger.verify(ledger_path)
    out_dir, log_dir = Path(args.out_dir), Path(args.log_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    warnings.simplefilter("ignore", FutureWarning)
    warnings.simplefilter("ignore", DeprecationWarning)

    from tradingstrategy.client import Client

    api_key = os.environ.get("TRADING_STRATEGY_API_KEY")
    if not api_key:
        raise SystemExit("Set TRADING_STRATEGY_API_KEY in the environment.")
    cache_path = Path(os.environ["TS_CACHE_PATH"]) if os.environ.get("TS_CACHE_PATH") else None
    client = Client.create_live_client(api_key=api_key, cache_path=cache_path, settings_path=None)
    del api_key

    pools = DEFAULT_POOLS
    modes = [EntryMode.LIMIT, EntryMode.CONFIRMATION] if args.entry_mode == "both" else [EntryMode(args.entry_mode)]
    records = {mode: {
        "time": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "family": FAMILY,
        "purpose": args.purpose, "git": git, "writer": writer, "entry_mode": mode.value,
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "pairs": [p.name for p in pools], "status": "failed", "stage": "setup",
    } for mode in modes}
    began = time.time()
    try:
        universe = load_universe(client, pools, start - pd.Timedelta(days=7), end)
        load_signal_candles(pools, out_dir, pd.Timestamp(args.history_start), end)
        costs, pool_names, cost_info, cost_params = {}, {}, {}, None
        for pair in universe.iterate_pairs():
            pool = next(p for p in pools if p.price_pool == pair.pool_address.lower())
            fee_bps, cost_pair_id = pool_fee_bps(client, pool.cost_pool)
            cost_params = DexCostParams(pool_fee_bps=fee_bps)
            costs[pair.internal_id] = DexCostModel(cost_params, load_liquidity(client, cost_pair_id, end))
            pool_names[pair.internal_id] = pool.name
            cost_info[pool.name] = {"framework_fee": float(pair.fee or 0), "cost_pool_fee_bps": fee_bps}
        print("Pools:", {p.name: p.execution_note for p in pools}, cost_info)
    except BaseException as e:
        # A run that fails before the backtest starts is still a trial: one line per requested mode
        for record in records.values():
            record["error"] = {"name": type(e).__name__, "message": trial_ledger.redact(str(e))[:500]}
            record["wall_seconds"] = round(time.time() - began, 1)
            trial_ledger.append(ledger_path, json.loads(json.dumps(record, default=str)))
        raise

    for mode in modes:
        began = time.time()
        record = records[mode]
        record["stage"] = "backtest"
        try:
            log, summary, values = run_one(client, universe, pools, out_dir, out_dir, mode, start, end,
                                           args.initial_cash, costs, pool_names)
            params = ledger_params(values, cost_params, pools)
            record.update(params=params, param_hash=trial_ledger.param_hash(params))
            stem = f"{writer}-{record['time'].replace(':', '').replace('-', '')}-{mode.value}"
            log_path = log_dir / f"{stem}-trades.csv"
            pd.DataFrame(log).to_csv(log_path, index=False)
            (log_dir / f"{stem}-summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
            record.update(status="finished", stage="done", summary=summary,
                          trade_log={"path": str(log_path.relative_to(REPO)) if log_path.is_relative_to(REPO)
                                     else log_path.name,
                                     "sha256": hashlib.sha256(log_path.read_bytes()).hexdigest()})
            print(f"\n== {mode.value}: {json.dumps(summary, indent=2, default=str)}")
        except BaseException as e:
            record["error"] = {"name": type(e).__name__, "message": trial_ledger.redact(str(e))[:500]}
            raise
        finally:
            record["wall_seconds"] = round(time.time() - began, 1)
            written = trial_ledger.append(ledger_path, json.loads(json.dumps(record, default=str)))
            print(f"ledger line {written['seq']} ({record['status']}) in {ledger_path.name}")

if __name__ == "__main__":
    main(sys.argv[1:])
